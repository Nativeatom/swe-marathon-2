"""Isolated offline Docker reference desktop and frozen task staging."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata as importlib_metadata
import os
import re
import subprocess
import sys
import tarfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Protocol
from uuid import uuid4

# Copy only runtime task inputs — never author checks, scripts or credentials.
TASK_INPUTS = ("instruction.md", "task.toml", "tests", "environment", "solution")
DEFAULT_PYTHON_IMAGE = "python:3.13-slim"
_PYTHON_FALLBACK_IMAGES = (DEFAULT_PYTHON_IMAGE, "python:3.12-slim")
PYTHON_IMAGE_UNAVAILABLE_MSG = (
    "Isolated Docker Python runtime unavailable "
    "(pull python:3.13-slim or set TASK_QA_PYTHON_IMAGE)"
)
_PYTEST_PACKAGES = (
    "pytest",
    "pluggy",
    "iniconfig",
    "packaging",
    "pygments",
)

# Tools expected inside calibration desktop images so image checks and nested X displays run faithfully.
DESKTOP_TOOL_PACKAGES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("imagemagick", ("identify", "compare", "import")),
    ("xserver-xephyr", ("Xephyr",)),
)

DISPLAY = ":99"
DISPLAY_WIDTH = 1680
DISPLAY_HEIGHT = 950
DISPLAY_START = (
    f"Xvfb {DISPLAY} -screen 0 {DISPLAY_WIDTH}x{DISPLAY_HEIGHT}x24 "
    "-nolisten tcp >/tmp/display.log 2>&1 </dev/null &"
)
CAPTURE = (
    'python3 -c "from PIL import ImageGrab; import sys; '
    "ImageGrab.grab().save(sys.stdout.buffer,'PNG')\" "
    "2>/dev/null || import -window root png:-"
)


class DesktopExec(Protocol):
    """Async shell executor bound to one isolated reference desktop container."""

    async def __call__(self, command: str, limit: int = 12000) -> tuple[int, bytes]: ...


class PythonExec(Protocol):
    """Async Python snippet executor bound to one isolated audit container."""

    async def __call__(
        self,
        code: str,
        *,
        probe_id: int,
        timeout_s: int = 20,
        limit: int = 12_000,
    ) -> tuple[int, str, str]: ...


def is_valid_png(data: bytes) -> bool:
    """Return True when ``data`` has a complete PNG header and IEND trailer."""
    return data.startswith(b"\x89PNG\r\n\x1a\n") and data.endswith(b"IEND\xaeB`\x82")


def _docker_isolated_run_cmd(
    image: str,
    *,
    entrypoint: str,
    cmd: list[str],
    extra: list[str] | None = None,
) -> list[str]:
    """Build a ``docker run`` invocation with offline, no-pull, no-new-privileges defaults."""
    return [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--security-opt=no-new-privileges",
        *(extra or ()),
        "--entrypoint",
        entrypoint,
        image,
        *cmd,
    ]


def iter_task_files(task: Path, roots: tuple[str, ...] = TASK_INPUTS) -> list[Path]:
    """Return regular task files in deterministic order, rejecting top-level symlinks."""
    files: list[Path] = []
    for name in roots:
        root = task / name
        if root.is_symlink():
            raise ValueError(f"Unexpected symlink: {name}")
        if not root.exists():
            continue
        candidates = sorted(root.rglob("*")) if root.is_dir() else [root]
        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            if "__pycache__" not in path.relative_to(task).parts:
                files.append(path)
    return files


def _hash_files(task: Path, files: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(task).as_posix().encode() + b"\0")
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()[:16]


def digest_paths(task: Path, roots: tuple[str, ...] = TASK_INPUTS) -> str:
    """Hash the selected task roots deterministically."""
    return _hash_files(task, iter_task_files(task, roots))


def shared_exec_digest(task: Path) -> str:
    """Hash shared runtime execution files (launchers, helpers, context, fixtures, solution).

    Excludes individual session TOMLs under tests/cua/sessions/ so editing one session
    does not invalidate unrelated sessions, while editing any launcher, reset script,
    helper, fixture, context or solution invalidates all affected caches.
    """
    files = []
    for path in iter_task_files(
        task, ("task.toml", "tests", "environment", "solution")
    ):
        rel = path.relative_to(task).parts
        if rel[:3] == ("tests", "cua", "sessions") and path.suffix == ".toml":
            continue
        files.append(path)
    return _hash_files(task, files)


def write_snapshot(task: Path, target: Path) -> Path:
    """Pack regular runtime task files into a tar file safe for parallel container reads."""
    with tarfile.open(target, mode="w") as archive:
        for path in iter_task_files(task):
            archive.add(path, path.relative_to(task).as_posix(), recursive=False)
    return target


def _inspect_image_id(image: str) -> str | None:
    """Return a local Docker image's sha256 digest, or None if unavailable."""
    try:
        result = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", "--", image],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    digest = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        return None
    return digest


def resolve_python_image(preferred: str | None = None) -> str | None:
    """Resolve an already-local Docker image digest for isolated Python execution."""
    if preferred:
        if re.fullmatch(r"sha256:[0-9a-f]{64}", preferred):
            return preferred
        return _inspect_image_id(preferred)
    override = os.environ.get("TASK_QA_PYTHON_IMAGE", "").strip()
    candidates = (override,) if override else _PYTHON_FALLBACK_IMAGES
    for candidate in candidates:
        digest = _inspect_image_id(candidate)
        if digest is not None:
            return digest
    return None


def _pytest_site_mounts() -> list[str]:
    """Build read-only bind mounts for pure-Python pytest packages from the host venv."""
    mounts: list[str] = []
    seen: set[str] = set()
    for pkg in _PYTEST_PACKAGES:
        try:
            dist = importlib_metadata.distribution(pkg)
        except importlib_metadata.PackageNotFoundError:
            continue
        for rel in dist.files or ():
            top = rel.parts[0]
            if top == ".." or top in seen:
                continue
            src = dist.locate_file(top).resolve()
            if src.exists():
                seen.add(top)
                mounts.extend(["-v", f"{src}:/opt/pytest-site/{top}:ro"])
    return mounts


def run_isolated_pytest(
    task: Path,
    test_files: list[Path],
    *,
    image: str,
    timeout_s: int = 120,
) -> subprocess.CompletedProcess[str]:
    """Run pytest inside a --network=none container with /task mounted read-only."""
    resolved_task = task.resolve()
    container_tests = [
        "/task/" + p.resolve().relative_to(resolved_task).as_posix() for p in test_files
    ]
    mounts = ["-v", f"{resolved_task}:/task:ro", *_pytest_site_mounts()]
    runner_script = (
        'if python3 -B -c "import pytest" 2>/dev/null; then '
        '  exec python3 -B -m pytest "$@"; '
        "elif [ -d /opt/pytest-site ]; then "
        '  PYTHONPATH="${PYTHONPATH:+$PYTHONPATH:}/opt/pytest-site" exec python3 -B -m pytest "$@"; '
        "else "
        "  echo \"ModuleNotFoundError: No module named 'pytest'\" >&2; exit 1; "
        "fi"
    )
    cmd = _docker_isolated_run_cmd(
        image,
        entrypoint="/bin/sh",
        extra=[
            "--pids-limit=256",
            "--memory=2g",
            "--cpus=2",
            *mounts,
            "-w",
            "/task",
            "-e",
            "PYTHONPATH=/task/tests:/task",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            "-e",
            "HOME=/tmp",
            "-e",
            "TMPDIR=/tmp",
        ],
        cmd=[
            "-c",
            runner_script,
            "_",
            "-q",
            "--tb=short",
            "-o",
            "cache_dir=/tmp/pytest_cache",
            *container_tests,
        ],
    )
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )


def _overlay_tag(base_digest: str) -> str:
    """Deterministic cache tag for the tool-augmented calibration desktop overlay."""
    spec = ",".join(f"{pkg}:{'+'.join(bins)}" for pkg, bins in DESKTOP_TOOL_PACKAGES)
    key = hashlib.sha256(f"{base_digest}\0{spec}".encode()).hexdigest()[:16]
    return f"cua-qa-desktop:{key}"


def _probe_desktop_tools(base_digest: str) -> tuple[list[str], bool]:
    """Check which required desktop tool packages are missing and whether apt-get exists."""
    bins = [b for _, group in DESKTOP_TOOL_PACKAGES for b in group]
    probe = (
        "command -v apt-get >/dev/null 2>&1 && echo APT=1 || echo APT=0; "
        + "; ".join(f"command -v {b} >/dev/null 2>&1 || echo MISSING={b}" for b in bins)
    )
    try:
        result = subprocess.run(
            _docker_isolated_run_cmd(
                base_digest, entrypoint="/bin/sh", cmd=["-c", probe]
            ),
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return [], False
    if result.returncode != 0:
        return [], False
    lines = {line.strip() for line in result.stdout.splitlines() if line.strip()}
    has_apt = "APT=1" in lines
    missing_bins = {
        line.removeprefix("MISSING=") for line in lines if line.startswith("MISSING=")
    }
    missing_packages = [
        pkg
        for pkg, group in DESKTOP_TOOL_PACKAGES
        if any(binary in missing_bins for binary in group)
    ]
    return missing_packages, has_apt


def _inspect_image_meta(base_digest: str) -> tuple[str | None, str] | None:
    """Return ``(platform, user)`` metadata for a local Docker image digest, or ``None`` on failure."""
    try:
        result = subprocess.run(
            [
                "docker",
                "image",
                "inspect",
                "--format",
                "{{.Os}}|{{.Architecture}}|{{.Variant}}|{{if .Config}}{{.Config.User}}{{end}}",
                "--",
                base_digest,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    parts = result.stdout.strip().split("|", 3)
    if len(parts) != 4:
        return None
    os_name, arch, variant, user = (p.strip() for p in parts)
    platform = (
        "/".join(p for p in (os_name, arch, variant) if p) if os_name and arch else None
    )
    return platform, user


def _build_desktop_overlay(
    base_digest: str, overlay_tag: str, packages: list[str]
) -> str | None:
    """Build a cached apt overlay adding missing desktop tools; returns None on failure."""
    meta = _inspect_image_meta(base_digest)
    if meta is None:
        return None
    platform, orig_user = meta
    base_tag = f"cua-qa-base:{overlay_tag.split(':', 1)[1]}-{uuid4().hex[:8]}"
    dockerfile_lines = [
        f"FROM {base_tag}",
        "USER root",
        (
            "RUN DEBIAN_FRONTEND=noninteractive apt-get update "
            f"&& apt-get install -y --no-install-recommends {' '.join(packages)} "
            "&& rm -rf /var/lib/apt/lists/*"
        ),
    ]
    if "\n" in orig_user or "\r" in orig_user:
        return None
    if orig_user and orig_user != "root":
        dockerfile_lines.append(f"USER {orig_user}")
    dockerfile = "\n".join(dockerfile_lines) + "\n"

    try:
        subprocess.run(
            ["docker", "tag", base_digest, base_tag],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    try:
        cmd = ["docker", "build", "--pull=false"]
        if platform:
            cmd.extend(["--platform", platform])
        cmd.extend(["-t", overlay_tag, "-"])
        build = subprocess.run(
            cmd,
            input=dockerfile,
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if build.returncode != 0:
            return None
        return _inspect_image_id(overlay_tag)
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        try:
            subprocess.run(
                ["docker", "rmi", base_tag],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
        except (OSError, subprocess.SubprocessError):
            pass


def ensure_desktop_image(image: str) -> str:
    """Resolve a local reference image and ensure imagemagick/xserver-xephyr when missing.

    Uses a deterministic cached overlay tag when packages are added, leaves images that
    already have all tools untouched, and falls back safely when offline or non-Debian.
    """
    base_digest = _inspect_image_id(image)
    if base_digest is None:
        raise ValueError(
            "Reference image unavailable. Check Docker and the local image name."
        )
    overlay_tag = _overlay_tag(base_digest)
    cached = _inspect_image_id(overlay_tag)
    if cached is not None:
        return cached
    missing_packages, has_apt = _probe_desktop_tools(base_digest)
    if not missing_packages:
        return base_digest
    if not has_apt:
        print(
            f"Warning: {', '.join(missing_packages)} missing and apt-get unavailable; using base image.",
            file=sys.stderr,
        )
        return base_digest
    print(
        f"Preparing calibration desktop overlay ({', '.join(missing_packages)}) · {overlay_tag}",
        file=sys.stderr,
    )
    overlay_digest = _build_desktop_overlay(base_digest, overlay_tag, missing_packages)
    if overlay_digest is None:
        print(
            f"Warning: could not build desktop overlay for {', '.join(missing_packages)}; using base image.",
            file=sys.stderr,
        )
        return base_digest
    return overlay_digest


def _start_container(name: str, archive_path: Path, image: str) -> None:
    subprocess.run(
        _docker_isolated_run_cmd(
            image,
            entrypoint="/bin/bash",
            extra=[
                "--name",
                name,
                "--pids-limit=512",
                "--memory=6g",
                "--cpus=4",
                "--shm-size=512m",
                "--detach",
                "-w",
                "/task",
                "-e",
                f"DISPLAY={DISPLAY}",
            ],
            cmd=["-c", "exec sleep 15000"],
        ),
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=30,
    )
    with archive_path.open("rb") as stream:
        subprocess.run(
            ["docker", "exec", "-i", name, "tar", "-xf", "-"],
            stdin=stream,
            check=True,
            timeout=120,
        )


def _stop_container(name: str) -> None:
    subprocess.run(
        ["docker", "rm", "-f", name],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )


async def _read_bounded(stream: asyncio.StreamReader | None, limit: int) -> bytes:
    if stream is None:
        return b""
    data = bytearray()
    while chunk := await stream.read(65536):
        if len(data) < limit:
            data.extend(chunk[: limit - len(data)])
    return bytes(data)


@asynccontextmanager
async def desktop(archive_path: Path, image: str) -> AsyncIterator[DesktopExec]:
    """Run one fresh, disconnected container with /task staged and no host mounts."""
    name = "cua-qa-" + uuid4().hex
    try:
        await asyncio.to_thread(_start_container, name, archive_path, image)

        async def execute(command: str, limit: int = 12000) -> tuple[int, bytes]:
            if "\x00" in command:
                return 2, b"Command cannot contain NUL bytes.\n"
            process = await asyncio.create_subprocess_exec(
                "docker",
                "exec",
                name,
                "timeout",
                "60",
                "bash",
                "-c",
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                async with asyncio.timeout(70):
                    data = await _read_bounded(process.stdout, limit)
                    return await process.wait(), data
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()

        yield execute
    finally:
        await asyncio.to_thread(_stop_container, name)


def _start_python_container(name: str, task: Path, image: str) -> None:
    subprocess.run(
        _docker_isolated_run_cmd(
            image,
            entrypoint="/bin/sh",
            extra=[
                "--name",
                name,
                "--pids-limit=256",
                "--memory=2g",
                "--cpus=2",
                "--tmpfs",
                "/work:rw,mode=1777",
                "--detach",
                "-v",
                f"{task.resolve()}:/task:ro",
                "-w",
                "/work",
                "-e",
                "PYTHONPATH=/task/tests:/task",
                "-e",
                "TASK_DIR=/task",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                "-e",
                "HOME=/work",
                "-e",
                "TMPDIR=/work",
            ],
            cmd=["-c", "exec sleep 15000"],
        ),
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=30,
    )


@asynccontextmanager
async def python_sandbox(task: Path, image: str) -> AsyncIterator[PythonExec]:
    """Run one long-lived --network=none container with /task:ro and writable /work."""
    name = "cua-qa-py-" + uuid4().hex
    try:
        await asyncio.to_thread(_start_python_container, name, task.resolve(), image)

        async def exec_python(
            code: str,
            *,
            probe_id: int,
            timeout_s: int = 20,
            limit: int = 12_000,
        ) -> tuple[int, str, str]:
            probe_dir = f"/work/probe-{probe_id}"
            shell_cmd = (
                'mkdir -p "$1" && cd "$1" && '
                "if command -v timeout >/dev/null 2>&1; then "
                '  exec timeout "$2" python3 -B -; '
                "else "
                "  exec python3 -B -; "
                "fi"
            )
            proc = await asyncio.create_subprocess_exec(
                "docker",
                "exec",
                "-i",
                "-e",
                f"HOME={probe_dir}",
                "-e",
                f"TMPDIR={probe_dir}",
                name,
                "/bin/sh",
                "-c",
                shell_cmd,
                "_",
                probe_dir,
                str(timeout_s),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            timed_out = False
            out_bytes = b""
            err_bytes = b""
            try:
                async with asyncio.timeout(timeout_s + 5):
                    assert proc.stdin is not None
                    proc.stdin.write(code.encode("utf-8"))
                    await proc.stdin.drain()
                    proc.stdin.close()
                    out_bytes, err_bytes = await asyncio.gather(
                        _read_bounded(proc.stdout, limit),
                        _read_bounded(proc.stderr, limit),
                    )
                    rc = await proc.wait()
            except TimeoutError:
                timed_out = True
                proc.kill()
                await proc.wait()
                rc = 124
            stdout = out_bytes.decode(errors="replace")
            stderr = err_bytes.decode(errors="replace")
            if timed_out or rc == 124:
                note = f"[timed out after {timeout_s}s]"
                stderr = f"{stderr}\n{note}".strip()
                rc = 124
            return rc, stdout, stderr

        yield exec_python
    finally:
        await asyncio.to_thread(_stop_container, name)
