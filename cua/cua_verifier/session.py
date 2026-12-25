"""Shared ComputerSession protocol, zoom cropping, and credential-scrubbed bash execution."""

from __future__ import annotations

import asyncio
import io
import json
import math
import os
import pwd
import re
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol, runtime_checkable

from PIL import Image
from pydantic_ai.computer_use import (
    Click,
    ComputerToolAction,
    Drag,
    MouseMove,
    Point,
    Region,
    Scroll,
    Zoom,
)

MODEL_IMAGE_MAX_LONG_EDGE = 1568
MODEL_IMAGE_MAX_PIXELS = 1_150_000

_SECRET_ENV_RE = re.compile(
    r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|LOGFIRE", re.IGNORECASE
)
_SAFE_LABEL_RE = re.compile(r"[^a-zA-Z0-9_-]+")
MAX_BASH_OUTPUT_BYTES = 10_000
_MAX_JUDGED_COMMAND_CHARS = 2_000
USER_ENV_PASSTHROUGH = ("DISPLAY", "LANG", "LC_ALL", "TZ")
USER_PATH = "/usr/local/bin:/usr/bin:/bin"


def parse_blocked_patterns(
    entries: list[str] | tuple[str, ...],
) -> list[tuple[str, str]]:
    """Parse ``REGEX[::MESSAGE]`` bash block-pattern specs into ``(pattern, message)`` pairs.

    Args:
        entries: Raw CLI or stage-script ``--block-pattern`` strings. Entries
            without ``::`` receive a default policy refusal message.

    Returns:
        List of ``(regex_pattern, refusal_message)`` tuples in input order.
    """
    out: list[tuple[str, str]] = []
    for item in entries:
        if "::" in item:
            pat, msg = item.split("::", 1)
            out.append((pat, msg))
        else:
            out.append((item, "blocked by verifier bash policy"))
    return out


class SessionDeadError(RuntimeError):
    """Raised when the underlying browser or X11 display session has died."""


@dataclass(slots=True)
class BatchActionResult:
    """Outcome of running one ordered batch of ComputerToolActions."""

    summary: str
    screenshot_png: bytes
    screenshot_path: Path
    performed: int
    error: str | None = None
    events: list[str] = field(default_factory=list)
    extra_images: list[tuple[str, bytes]] = field(default_factory=list)


@runtime_checkable
class ComputerSession(Protocol):
    """Unified screen driver implemented by BrowserSession (web) and DesktopSession (X11)."""

    @property
    def size(self) -> tuple[int, int]: ...

    @property
    def step_count(self) -> int: ...

    @property
    def screenshot_paths(self) -> list[Path]: ...

    @property
    def named_shots(self) -> dict[str, list[Path]]: ...

    async def screenshot(self, label: str = "screenshot") -> tuple[bytes, Path]: ...

    async def save_named_shot(
        self, criterion_id: str, label: str
    ) -> tuple[bytes, Path]: ...

    async def execute(self, actions: list[ComputerToolAction]) -> BatchActionResult: ...

    def format_action_log(self, max_chars: int = 120_000) -> str: ...


_MAX_SLUG_CHARS = 80


def sanitize_slug(text: str) -> str:
    """A file-name-safe form of a label, at most 80 characters: a shot's name is built from two
    of these, and a longer label from the model would pass the file system's 255-byte limit."""
    slug = _SAFE_LABEL_RE.sub("_", text.strip().lower()).strip("_")
    return slug[:_MAX_SLUG_CHARS].rstrip("_") or "shot"


def format_action_entries(
    entries: list[dict[str, object]], max_chars: int = 120_000
) -> str:
    """Format JSONL action entries bounded to the trailing `max_chars` characters."""
    text = "\n".join(json.dumps(entry) for entry in entries)
    if len(text) > max_chars:
        cut = text[-max_chars:]
        nl = cut.find("\n")
        if nl != -1:
            cut = cut[nl + 1 :]
        return f"[... {len(text) - len(cut)} earlier chars omitted]\n{cut}"
    return text


def crop_zoom(
    png_bytes: bytes,
    region: Region,
    fit_size: tuple[int, int],
) -> bytes:
    """Crop `region` from `png_bytes` and scale proportionally to fit within `fit_size`."""
    with Image.open(io.BytesIO(png_bytes)) as img:
        w, h = img.size
        left = max(0, min(region.left, w - 1))
        top = max(0, min(region.top, h - 1))
        right = max(left + 1, min(region.right, w))
        bottom = max(top + 1, min(region.bottom, h))
        cropped = img.crop((left, top, right, bottom))

        cw, ch = cropped.size
        fw, fh = fit_size
        scale = min(fw / cw, fh / ch)
        if scale > 1.0:
            new_size = (max(1, round(cw * scale)), max(1, round(ch * scale)))
            cropped = cropped.resize(new_size, Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        cropped.save(buf, format="PNG")
        return buf.getvalue()


def fit_model_image_size(size: tuple[int, int]) -> tuple[int, int]:
    """Fit `size` inside vision-API downscaling limits so model coordinates stay aligned."""
    w, h = size
    long_edge = max(w, h)
    total = w * h
    scale = min(
        1.0,
        MODEL_IMAGE_MAX_LONG_EDGE / long_edge
        if long_edge > MODEL_IMAGE_MAX_LONG_EDGE
        else 1.0,
        math.sqrt(MODEL_IMAGE_MAX_PIXELS / total)
        if total > MODEL_IMAGE_MAX_PIXELS
        else 1.0,
    )
    if scale >= 1.0:
        return (w, h)
    return (max(1, int(w * scale)), max(1, int(h * scale)))


def scale_png_for_model(
    png_bytes: bytes,
    target_size: tuple[int, int] | None = None,
) -> bytes:
    """Resize `png_bytes` to `target_size` (or proportionally into model limits if omitted)."""
    with Image.open(io.BytesIO(png_bytes)) as img:
        desired = (
            target_size if target_size is not None else fit_model_image_size(img.size)
        )
        if img.size == desired:
            return png_bytes
        resized = img.resize(desired, Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        resized.save(buf, format="PNG")
        return buf.getvalue()


def scale_action_to_screen(
    action: ComputerToolAction,
    model_size: tuple[int, int],
    screen_size: tuple[int, int],
) -> ComputerToolAction:
    """Map coordinates on an action from model-image pixels back to native screen pixels."""
    if model_size == screen_size:
        return action
    mw, mh = model_size
    sw, sh = screen_size

    def _pt(x: int, y: int) -> tuple[int, int]:
        return (
            max(0, min(sw - 1, round(x * sw / mw))),
            max(0, min(sh - 1, round(y * sh / mh))),
        )

    if isinstance(action, Click):
        if action.x is None or action.y is None:
            return action
        sx, sy = _pt(action.x, action.y)
        return replace(action, x=sx, y=sy)
    if isinstance(action, MouseMove):
        sx, sy = _pt(action.x, action.y)
        return replace(action, x=sx, y=sy)
    if isinstance(action, Drag):
        path = tuple(
            Point(x=sx, y=sy) for sx, sy in (_pt(p.x, p.y) for p in action.path)
        )
        return replace(action, path=path)
    if isinstance(action, Scroll):
        if action.x is None or action.y is None:
            return action
        sx, sy = _pt(action.x, action.y)
        return replace(action, x=sx, y=sy)
    if isinstance(action, Zoom):
        r = action.region
        left = max(0, min(sw - 1, round(r.left * sw / mw)))
        top = max(0, min(sh - 1, round(r.top * sh / mh)))
        right = max(left + 1, min(sw, round(r.right * sw / mw)))
        bottom = max(top + 1, min(sh, round(r.bottom * sh / mh)))
        return replace(
            action, region=Region(left=left, top=top, right=right, bottom=bottom)
        )
    return action


def clip_middle(text: str, max_chars: int) -> str:
    """Bound `text` to about `max_chars`, keeping its head and tail around an omission marker."""
    if len(text) <= max_chars:
        return text
    head = max_chars * 2 // 3
    tail = max_chars - head
    omitted = len(text) - head - tail
    return (
        f"{text[:head]}\n[... {omitted} chars omitted ...]\n{text[len(text) - tail :]}"
    )


def clean_subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of os.environ with API keys and tokens stripped."""
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV_RE.search(k)}
    if extra:
        env.update(extra)
    return env


@dataclass
class BashPolicy:
    """Guardrails for the opt-in explorer bash tool."""

    enabled: bool = False
    cwd: str | None = None
    default_timeout_s: float = 30.0
    extra_env: dict[str, str] = field(default_factory=dict)
    blocked_patterns: list[tuple[str, str]] = field(default_factory=list)
    validator: Callable[[str, str | None], str | None] | None = None
    # Commands matching any of these regexes (re.search) have their captured output recorded
    # in the timeline, so the judge reads what they printed and not only their exit code.
    judge_output_patterns: list[str] = field(default_factory=list)
    judge_output_max_chars: int = 4000
    user: str | None = None
    runner: Callable[[str, float], Awaitable[BashResult]] | None = None

    def __post_init__(self) -> None:
        for pattern in self.judge_output_patterns:
            re.compile(pattern)
        if self.judge_output_max_chars < 1:
            raise ValueError("BashPolicy.judge_output_max_chars must be >= 1")

    def user_problem(self) -> str | None:
        """Why commands cannot run as `user` here, or None when they can (or no user is set)."""
        if self.user is None:
            return None
        if os.geteuid() != 0:
            return "bash user needs the verifier to run as root"
        if shutil.which("setpriv") is None:
            return "bash user needs setpriv (util-linux)"
        try:
            pwd.getpwnam(self.user)
        except KeyError:
            return f"bash user {self.user!r} does not exist"
        return None

    def check(self, command: str, cwd: str | None = None) -> str | None:
        if not self.enabled:
            return "bash tool is disabled for this task"
        for pattern, message in self.blocked_patterns:
            if re.search(pattern, command):
                return message
        if self.validator is not None:
            return self.validator(command, cwd)
        return None

    def judge_sees_output(self, command: str) -> bool:
        """True when this command's output is recorded as evidence for the judge.

        The judge must be able to read the whole command next to its output, so a command too
        long to show in full is never judge-visible.
        """
        if len(command) > _MAX_JUDGED_COMMAND_CHARS:
            return False
        return any(re.search(p, command) for p in self.judge_output_patterns)


@dataclass(slots=True)
class BashResult:
    stdout: str
    stderr: str
    return_code: int
    refused: bool = False
    truncated: bool = False

    def format_observation(self) -> str:
        if self.refused:
            return f"bash refused (exit_code={self.return_code}): {self.stderr.strip()}"
        parts = [
            f"bash exit_code={self.return_code}",
            "--- stdout ---",
            self.stdout.rstrip() or "(empty)",
            "--- stderr ---",
            self.stderr.rstrip() or "(empty)",
        ]
        if self.truncated:
            parts.append("[output truncated]")
        return "\n".join(parts)

    def format_for_judge(self, max_chars: int) -> str:
        """What the command printed, bounded to `max_chars`; empty when it printed nothing."""
        text = self.stdout.rstrip()
        if self.stderr.strip():
            text += "\n--- stderr ---\n" + self.stderr.rstrip()
        if self.truncated:
            text += "\n[output truncated]"
        return clip_middle(text.lstrip("\n"), max_chars)


def user_command(user: str, command: str) -> tuple[list[str], dict[str, str], str]:
    """argv, environment and working directory that run `command` as `user`.

    The command gets the account's own uid and gid, no supplementary groups, no way to
    regain privileges (no-new-privs), and an environment built from scratch: none of the
    verifier's variables except the display and locale.
    """
    account = pwd.getpwnam(user)
    argv = [
        "setpriv",
        f"--reuid={account.pw_uid}",
        f"--regid={account.pw_gid}",
        "--clear-groups",
        "--no-new-privs",
        "/bin/sh",
        "-c",
        command,
    ]
    env = {
        "PATH": USER_PATH,
        "HOME": account.pw_dir,
        "USER": account.pw_name,
        "LOGNAME": account.pw_name,
    }
    env.update({k: os.environ[k] for k in USER_ENV_PASSTHROUGH if k in os.environ})
    cwd = account.pw_dir if Path(account.pw_dir).is_dir() else "/"
    return argv, env, cwd


def truncate_bash_output(
    raw_out: bytes, raw_err: bytes, return_code: int
) -> BashResult:
    """Decode raw bash output streams and enforce the per-stream byte cap.

    Args:
        raw_out: Raw stdout bytes captured from a shell command.
        raw_err: Raw stderr bytes captured from a shell command.
        return_code: Process exit code returned by the command.

    Returns:
        A ``BashResult`` with UTF-8 decoded streams capped at
        ``MAX_BASH_OUTPUT_BYTES`` bytes each and ``truncated=True`` when either
        stream exceeded that cap.
    """
    truncated = (
        len(raw_out) > MAX_BASH_OUTPUT_BYTES or len(raw_err) > MAX_BASH_OUTPUT_BYTES
    )
    return BashResult(
        stdout=raw_out[:MAX_BASH_OUTPUT_BYTES].decode("utf-8", errors="replace"),
        stderr=raw_err[:MAX_BASH_OUTPUT_BYTES].decode("utf-8", errors="replace"),
        return_code=return_code,
        truncated=truncated,
    )


async def run_guarded_bash(
    command: str,
    policy: BashPolicy,
    *,
    timeout_s: float | None = None,
    cwd: str | None = None,
) -> BashResult:
    """Run a shell command under ``policy`` with scrubbed credentials and bounded output.

    Args:
        command: Shell command string to execute.
        policy: Guardrails controlling allow/block patterns, optional privilege
            drop (`user`), custom isolated `runner`, and default timeout.
        timeout_s: Optional timeout override in seconds; defaults to
            ``policy.default_timeout_s``.
        cwd: Optional working directory override; defaults to ``policy.cwd``.

    Returns:
        Captured command output and exit code, or a refused ``BashResult``
        (exit code 126) when blocked by ``policy.check``.

    Raises:
        ValueError: ``policy.runner`` is combined with host-side ``user``,
            ``cwd``, or ``extra_env`` settings.
        RuntimeError: ``policy.user`` is set but cannot be used on this host.
    """
    effective_cwd = cwd or policy.cwd
    refusal = policy.check(command, effective_cwd)
    if refusal is not None:
        return BashResult(stdout="", stderr=refusal, return_code=126, refused=True)

    limit = timeout_s if timeout_s is not None else policy.default_timeout_s
    if policy.runner is not None:
        if policy.user is not None or effective_cwd or policy.extra_env:
            raise ValueError(
                "Isolated runner manages its own user, directory and environment"
            )
        return await policy.runner(command, limit)

    if policy.user is not None:
        problem = policy.user_problem()
        if problem is not None:
            raise RuntimeError(problem)
        argv, env, home = user_command(policy.user, command)
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=effective_cwd or home,
            env={**env, **policy.extra_env},
        )
    else:
        proc = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=effective_cwd,
            env=clean_subprocess_env(policy.extra_env),
        )
    try:
        raw_out, raw_err = await asyncio.wait_for(proc.communicate(), timeout=limit)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return BashResult(
            stdout="",
            stderr=f"Command timed out after {limit:.1f}s",
            return_code=124,
        )

    return truncate_bash_output(
        raw_out,
        raw_err,
        proc.returncode if proc.returncode is not None else -1,
    )
