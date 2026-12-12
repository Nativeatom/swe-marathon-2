"""Run the private cases against the submitted program and publish the result."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import resource
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# test.sh starts this file with Python -I; imports resolve only from this directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from verifier import recorder, runcases

SUBMISSION = Path("/app/rebuild")
MARKER = (
    Path(__file__).resolve().parent / "private" / "marker"
)  # the original's build marker
# Every build of Goose that upstream publishes (verifier/upstream_builds.json: the release archives,
# the compilers inside them and Homebrew's bottles), and two lines of upstream's own help text that
# the hardened build lacks. The latter are review signals only.
UPSTREAM_BUILDS = Path(__file__).resolve().parent / "verifier" / "upstream_builds.json"
UNHARDENED_USAGE = (
    b"goose help c covers writing the C yourself (goose -o out.c)",
    b"Writes the program's C, for a build of your own or a C host",
)
# What app-manifest (environment/app-manifest) leaves in /app/rebuild before it is copied here: its
# mark, whose first line is "manifest <entries> <bytes>" or "refused", and its record (egress, the
# processes found and every entry). Completed deliveries require its mode inventory; telemetry goes to metrics.json.
MANIFEST_MARK = ".manifest"
MANIFEST_RECORD = ".manifest.json"
# Bytes of the record read, at most. app-manifest's inventory names each entry by its parent's row and its own name (at
# most 255 bytes, written plain or as [hex], so at most 514 in the record), a row is under 670 bytes and fewer than
# 200,000 rows under 134 MB; its lists keep 4 MiB each: every tree within the brief's limits gives under 160 MB.
RECORD_LIMIT = 192 << 20
# [parent row or -1, name or [name in hex], f|d|l, own mode, size, mtime, ctime, sha256 or null, times 0|1|2]
INVENTORY_FORMAT = "inventory-2"
DIGEST = re.compile(r"[0-9a-f]{64}")
# A link's text has at most LINK_TEXT_MOST bytes (the kernel's PATH_MAX, 4,096, less the terminating NUL). The texts of
# the links app-manifest rewrote for the copy follow its mark's notes after a NUL, fewer than 200,000 of them, so under
# 819 MB in all; they are read in chunks, never whole.
LINK_TEXT_MOST = 4095
MARK_LIMIT = (
    1 << 20
)  # bytes of the mark read, at most (a planted multi-GB mark is no reason to run out of memory)
MARKER_RE = re.compile(rb"GOOSE-BUILD-MARKER-[0-9a-f]{32}")
MARKER_LEN = len("GOOSE-BUILD-MARKER-") + 32
REWARD_FILES = ("reward.txt", "reward.json")
# Each case gets its run's limit (runcases.CASE_SEC) and RESET_SEC for the cleanup around it, BUDGET_FACTOR times
# over; the whole budget, MARGIN_SEC included, starts when grading starts, after the sealing and the scans, and fits in
# the verifier's time with the work before and after it. A run past its own limit is that case's failure; running out
# of the whole budget is the machine's, and leaves no reward.
RESET_SEC = 0.5
BUDGET_FACTOR = 3
# Tries of a case, each after a full cleanup, to make its workspace and to place its end on one side of its
# deadline, before the evaluation is invalid.
SETUP_TRIES = 3
MARGIN_SEC = 120  # no case starts when less than this is left of the budget
# Files, directories and links in a submission, at most; more is not run: app-manifest's 200,000,
# its own mark and record, the root, and some slack.
MAX_ENTRIES = 200_100
MAX_BYTES = (
    4 << 30
)  # bytes of a submission's regular files (each inode once), at most; more is not run
MAX_PROGRAM = 512 << 20  # bytes of /app/rebuild/goose hashed for metrics.json, at most
RESERVE_BYTES = (
    512 << 20
)  # bytes kept free in /tmp and /logs/verifier: no case starts with less
CLEANUP_SEC = 60  # the cleanup after the last case, at most
METRICS_SPACE = (
    1 << 18
)  # bytes metrics.json holds from the start, so that writing it needs no new space
SCORE_FILE = "score_raw.json"  # the raw score, written beside every published reward
SCORE_SPACE = 1 << 17  # bytes it holds from the start, for the same reason
REWARD_FORMULA = {"name": "fraction of private cases passed", "version": "4"}
# Where the unprivileged user can leave files: these, and every other world-writable directory
# that writable_dirs() finds when the evaluation starts.
LEFTOVER_DIRS = ["/tmp", "/var/tmp", "/dev/shm", "/dev/mqueue"]
SYSV_IPC = (
    ("shm", "-m"),
    ("sem", "-s"),
    ("msg", "-q"),
)  # /proc/sysvipc/<name> and ipcrm's flag for it
LIMIT_NAMES = {
    "Max stack size": resource.RLIMIT_STACK,
    "Max processes": resource.RLIMIT_NPROC,
    "Max file size": resource.RLIMIT_FSIZE,
    "Max data size": resource.RLIMIT_DATA,
    "Max core file size": resource.RLIMIT_CORE,
}
STRICT_LIMITS = ("Max processes", "Max file size", "Max core file size")
# Run as submitted code is: /proc/self/status, then no_new_privs as prctl(PR_GET_NO_NEW_PRIVS)
# reports it, for kernels (gVisor's among them) whose status file may not list NoNewPrivs.
NNP_PROBE = (
    "import ctypes, sys\n"
    "sys.stdout.write(open('/proc/self/status').read())\n"
    "try:\n"
    "    value = ctypes.CDLL(None, use_errno=True).prctl(39, 0, 0, 0, 0)\n"
    "except Exception:\n"
    "    value = -1\n"
    "sys.stdout.write('PrctlNoNewPrivs:\\t%d\\n' % value)\n"
)


class EvaluationError(Exception):
    """Evaluation could not be carried out; no valid reward may be published."""


class SubmissionLimitExceeded(EvaluationError):
    """The received payload exceeded a size or entry limit in seal()."""


def sandbox_problems(
    status: str, limits: str, owner: tuple[int, int]
) -> tuple[list[str], dict]:
    """What is wrong with a process meant to run submitted code, from its /proc/self/status (which
    NNP_PROBE follows with a PrctlNoNewPrivs line) and /proc/self/limits, and the limits it has
    (soft values). no_new_privs holds where either the status file or prctl shows it."""
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    uid, gid = (str(owner[0]), str(owner[1]))
    problems = []
    if "1" not in (
        fields.get("NoNewPrivs", "").strip(),
        fields.get("PrctlNoNewPrivs", "").strip(),
    ):
        problems.append("no_new_privs is not set")
    if fields.get("Uid", "").split() != [uid] * 4:
        problems.append("its user ids are not all the unprivileged user's")
    if fields.get("Gid", "").split() != [gid] * 4:
        problems.append("its group ids are not all the unprivileged group's")
    if fields.get("Groups", "").split():
        problems.append("it keeps supplementary groups")
    for name in ("CapPrm", "CapEff", "CapAmb"):
        try:  # ambient capabilities are a subset of the permitted ones: a kernel may not list them
            if int(fields.get(name, "0" if name == "CapAmb" else "").strip(), 16):
                problems.append(f"it holds capabilities ({name})")
        except ValueError:
            problems.append(f"no {name} in its status")
    found = {}
    for line in limits.splitlines():
        for name in LIMIT_NAMES:
            if line.startswith(name + " "):
                found[name] = line[len(name) :].split()[0]
    for name, which in LIMIT_NAMES.items():
        value = found.get(name)
        wanted = runcases.LIMITS[which]
        if name in STRICT_LIMITS and not (
            value and value.isdigit() and int(value) <= wanted
        ):
            problems.append(f"{name.lower()} is {value}, not at most {wanted}")
    return problems, found


def probe(prefix: list[str], argv: list[str], fallback: list[str] | None = None) -> str:
    """What a command prints when started exactly as submitted code is; where it fails and a
    `fallback` command is given, what that prints."""
    for command in (argv, fallback):
        if command is None:
            break
        done = subprocess.run(
            prefix + command,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            preexec_fn=runcases.limit,
            env={"PATH": "/usr/local/bin:/usr/bin:/bin"},
        )
        if done.returncode == 0:
            return done.stdout
    raise EvaluationError(
        f"Could not drop privileges: {(fallback or argv)[0]} exited {done.returncode}"
    )


def pick_id(
    maps: tuple[str, ...] = ("/proc/self/uid_map", "/proc/self/gid_map"),
) -> int:
    """An id for submitted code's user and group: inside every id map of this user namespace (a
    rootless or remapped container maps only 65,536 ids), drawn at random from 20000-60000 so that
    no other container is likely to share it, and no user or group of the image's; 65534 where none
    fits."""
    ranges = []
    for path in maps:
        try:
            rows = [
                tuple(map(int, line.split()[:3]))
                for line in Path(path).read_text().splitlines()
                if line.strip()
            ]
        except (OSError, ValueError):
            rows = [(0, 0, 1 << 32)]  # no map: every id
        ranges.append(rows)
    taken = set()
    for table in ("/etc/passwd", "/etc/group"):
        try:
            taken |= {
                int(line.split(":")[2])
                for line in Path(table).read_text().splitlines()
                if line.count(":") >= 2 and line.split(":")[2].isdigit()
            }
        except OSError:
            pass
    for _ in range(500):
        candidate = 20000 + secrets.randbelow(40000)
        if candidate not in taken and all(
            any(start <= candidate < start + length for start, _, length in rows)
            for rows in ranges
        ):
            return candidate
    return 65534


def add_account(
    uid: int, passwd: Path = Path("/etc/passwd"), group: Path = Path("/etc/group")
) -> None:
    """Give the run's user and group an account entry, as the working machine's user has, so that a
    program looking up its own user (getpwuid, getpass) finds one. Best effort: a table that cannot
    be written is left as it is, and an id the image already names is not named again."""
    for table, line in (
        (passwd, f"goose-run:x:{uid}:{uid}::{runcases.HOME}:/usr/sbin/nologin\n"),
        (group, f"goose-run:x:{uid}:\n"),
    ):
        try:
            text = table.read_text()
            if any(
                row.split(":")[2:3] == [str(uid)] or row.split(":")[0] == "goose-run"
                for row in text.splitlines()
            ):
                continue
            with table.open("a") as out:
                out.write(("" if not text or text.endswith("\n") else "\n") + line)
        except OSError:
            continue


def sandbox() -> tuple[list[str], tuple[int, int], dict]:
    """The command prefix that runs submitted code as an unprivileged user of this evaluation's own
    (a random uid and gid no other container shares, so that its process limit counts only its
    own runs), those ids, and the limits such a process has. A process started the same way must
    have dropped every privilege, and a set-user-id root file started that way must gain nothing.

    Raises:
        EvaluationError: Privileges cannot be dropped or the drop does not hold.
    """
    uid = pick_id()
    owner = (uid, uid)
    add_account(uid)
    if shutil.which("setpriv") is None:
        raise EvaluationError("setpriv is missing; submitted code was not run")
    scratch = Path(tempfile.mkdtemp())
    try:  # the workspaces will be chowned to the id: a filesystem that refuses it grades nothing
        os.chown(scratch, uid, uid)
    except OSError as exc:
        raise EvaluationError(
            f"Files cannot be given to uid {uid}: {type(exc).__name__}"
        ) from exc
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    prefix = [
        "setpriv",
        "--reuid",
        str(uid),
        "--regid",
        str(uid),
        "--clear-groups",
        "--no-new-privs",
    ]
    status = probe(
        prefix,
        [sys.executable, "-I", "-c", NNP_PROBE],
        fallback=["cat", "/proc/self/status"],
    )
    problems, found = sandbox_problems(
        status, probe(prefix, ["cat", "/proc/self/limits"]), owner
    )
    # A set-user-id and set-group-id copy of id(1), owned by root, beside the submission.
    place = SUBMISSION.parent / ".setid-probe"
    shutil.rmtree(place, ignore_errors=True)
    try:
        place.mkdir(mode=0o755)
        os.chmod(place, 0o755)
        shutil.copy(shutil.which("id") or "/usr/bin/id", place / "id")
        os.chown(place / "id", 0, 0)
        os.chmod(place / "id", 0o6755)
        ids = (
            probe(prefix, [str(place / "id"), "-u"]).strip(),
            probe(prefix, [str(place / "id"), "-g"]).strip(),
        )
    finally:
        shutil.rmtree(place, ignore_errors=True)
    if ids != (str(owner[0]), str(owner[1])):
        problems.append(f"a set-id root file ran with user and group {ids}")
    if problems:
        raise EvaluationError(
            "The unprivileged run does not hold: " + "; ".join(problems)
        )
    return prefix, owner, found


def seal(top: Path, owner: tuple[int, int] = (0, 0)) -> None:
    """Make the submission `owner`'s and read-only for anyone else, before any of it runs: every
    file and directory gets runcases.deployed_mode() of the mode it arrived with, the permissions
    the brief and the public runner state for deployment. Links are left as they are and never
    followed; devices, pipes and sockets are removed. Entries are counted as they are read, and the
    walk stops at MAX_ENTRIES. app-manifest's own mark and record, at the top, are sealed but not
    counted: they are the deployment's records, not the submission, whose limits the brief states
    (their reads are bounded by MARK_LIMIT and RECORD_LIMIT instead).

    Raises:
        SubmissionLimitExceeded: The received payload exceeds its entry or byte limit.
        EvaluationError: The expected submission root is not a directory.
        OSError: Inspection, ownership, mode change or removal of a special entry failed.
            The received tree may be partly sealed and must not be graded.
    """
    if not stat.S_ISDIR(top.lstat().st_mode):
        raise EvaluationError("The received submission root is not a directory")
    entries, size, seen, stack, records = [top], 0, set(), [top], []
    while stack:
        folder = stack.pop()
        with os.scandir(folder) as listing:
            for entry in listing:
                if folder == top and entry.name in (MANIFEST_MARK, MANIFEST_RECORD):
                    records.append(Path(entry.path))
                    continue
                entries.append(Path(entry.path))
                if len(entries) > MAX_ENTRIES:
                    raise SubmissionLimitExceeded(
                        f"The submission holds more than {MAX_ENTRIES} entries"
                    )
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    stack.append(Path(entry.path))
                elif (
                    stat.S_ISREG(info.st_mode)
                    and (info.st_dev, info.st_ino) not in seen
                ):
                    seen.add((info.st_dev, info.st_ino))
                    size += info.st_size
                    if size > MAX_BYTES:
                        raise SubmissionLimitExceeded(
                            f"The submission's files hold more than {MAX_BYTES} bytes"
                        )
    for path in entries + records:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            os.lchown(path, *owner)
        elif stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode):
            os.lchown(path, *owner)
            os.chmod(path, runcases.deployed_mode(info.st_mode))
        else:
            os.unlink(path)


def as_user(uid: int, argv: list[str], timeout: float) -> None:
    """Run a command as `uid` (and its group), only where root can drop to it and it is not this
    process's own uid (a kill -1 as oneself would end the evaluation)."""
    if os.geteuid() != 0 or uid == os.geteuid() or shutil.which("setpriv") is None:
        return
    try:
        subprocess.run(
            [
                "setpriv",
                "--reuid",
                str(uid),
                "--regid",
                str(uid),
                "--clear-groups",
                "--",
                *argv,
            ],
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def kill_user(uid: int) -> None:
    """End every process of the user: kill -KILL -1 run as the user itself, which reaches all of
    them at once (a fork cannot race it), repeated, with a walk of /proc that signals any pid the
    user owns, whatever its state (a leader that exited with threads left reads Z), as the
    backstop and the test that none is left. Reaps what this process is left to reap."""
    for _ in range(50):
        as_user(uid, ["kill", "-KILL", "-1"], 10)
        found = False
        try:
            entries = [
                entry.name for entry in os.scandir("/proc") if entry.name.isdigit()
            ]
        except OSError:
            return
        for pid in entries:
            try:
                if os.stat(f"/proc/{pid}").st_uid != uid:
                    continue
            except OSError:
                continue
            try:
                os.kill(int(pid), signal.SIGKILL)
            except OSError:
                continue
            try:
                found = found or any(
                    Path(f"/proc/{pid}/task/{task.name}/stat")
                    .read_bytes()
                    .rsplit(b")", 1)[1]
                    .split()[0]
                    not in (b"Z", b"X")
                    for task in os.scandir(f"/proc/{pid}/task")
                )
            except (OSError, IndexError):
                found = True  # a task that vanished while read: look again
        reap()
        if not found:
            return
        time.sleep(0.01)


def reap() -> None:
    """Collect the exit of every child this process has (orphans included, as their subreaper)."""
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def writable_dirs(root: str = "/") -> list[str]:
    """Every directory under `root` that anyone may write to, not following links and leaving out
    the kernel's own trees: where a submission could leave a file for a later case."""
    found = []
    for top, directories, _ in os.walk(root):
        if (
            top == root
        ):  # the kernel's trees, and /logs, which holds the agent's own artifacts
            directories[:] = [
                d for d in directories if d not in ("proc", "sys", "dev", "logs")
            ]
        if os.path.realpath(top) == str(
            SUBMISSION
        ):  # sealed: nothing in it is writable
            directories[:] = []
            continue
        try:
            if os.lstat(top).st_mode & stat.S_IWOTH:
                found.append(top)
        except OSError:
            continue
    return found


def remove_ipc(uid: int, root: Path = Path("/proc/sysvipc")) -> None:
    """Remove the System V shared memory, semaphores and message queues the user owns or made:
    they outlive the processes that made them. First as the user itself (ipcrm --all, which any
    owner may do and which finds them without /proc/sysvipc), then as root, which may lack the
    capability to."""
    as_user(uid, ["ipcrm", "--all"], 60)
    for name, flag in SYSV_IPC:
        try:
            header, *rows = (root / name).read_text().splitlines()
        except (OSError, ValueError):
            continue
        columns = header.split()
        ids = []
        for row in rows:
            values = dict(zip(columns, row.split()))
            if (
                str(uid) in (values.get("uid"), values.get("cuid"))
                and values.get(columns[1], "").isdigit()
            ):
                ids.append(values[columns[1]])
        for at in range(0, len(ids), 2000):  # one ipcrm for many objects
            try:
                subprocess.run(
                    ["ipcrm", *(arg for i in ids[at : at + 2000] for arg in (flag, i))],
                    capture_output=True,
                    check=False,
                    timeout=60,
                )
            except (OSError, subprocess.SubprocessError):
                continue


def reset(uid: int) -> None:
    """Before and after every case: none of the user's processes left, nothing of its files in a
    directory it can write to, and none of its System V IPC objects."""
    kill_user(uid)
    remove_leftovers(uid)
    remove_ipc(uid)


def remove_leftovers(uid: int) -> None:
    """Remove what the user left at the top of the directories it can write to, never following a
    link: every run starts with nothing of an earlier run's there. One find for each directory,
    which hands every entry it owns to as few rm -rf runs as their names need, however many."""
    for top in LEFTOVER_DIRS:
        if not os.path.isdir(top) or os.path.islink(top):
            continue
        try:
            subprocess.run(
                [
                    "find",
                    top,
                    "-xdev",
                    "-mindepth",
                    "1",
                    "-maxdepth",
                    "1",
                    "-user",
                    str(uid),
                    "-exec",
                    "rm",
                    "-rf",
                    "--",
                    "{}",
                    "+",
                ],
                capture_output=True,
                check=False,
                timeout=300,
            )
        except (OSError, subprocess.SubprocessError):
            continue


def holds_original(
    top: Path,
    needles: dict[bytes, str],
    builds: dict[str, set[int]] | None = None,
    binary_needles: dict[bytes, str] | None = None,
    coverage: dict[str, str | int | None] | None = None,
) -> str | None:
    """Inspect a quiescent, sealed submission before grading.

    Each regular inode is read once after any retries. The launcher is checked first.
    A protected marker or a published build digest yields a refusal reason. All help
    phrases in one ELF are recorded for review and never establish identity alone.
    The optional coverage dictionary counts distinct inspected files and bytes from
    their successful reads, including the chunk containing an early marker. Failed
    read attempts are excluded. A None result requires a complete negative scan.

    Raises:
        EvaluationError: Inspection could not finish or the sealed tree was inconsistent.
    """
    builds, binary_needles = builds or {}, binary_needles or {}
    sizes = {size for found in builds.values() for size in found}
    overlap = max((len(needle) for needle in (*needles, *binary_needles)), default=1)
    coverage = coverage if coverage is not None else {}
    coverage.update(files=0, bytes=0, help_text_files=0, first_help_text_file=None)

    def unlisted(exc: OSError) -> None:
        raise EvaluationError(
            f"The screen could not list {exc.filename}: {type(exc).__name__}"
        )

    paths, seen = [top / "goose"], set()
    for root, directories, files in os.walk(top, onerror=unlisted):
        directories.sort()
        paths += [Path(root, name) for name in sorted(files)]

    def scan(path: Path, info: os.stat_result) -> tuple[str | None, int]:
        """Read the listed file, returning any identity match and the bytes inspected."""
        whole = hashlib.sha256() if info.st_size in sizes else None
        read = 0
        elf, seen_lines = False, set()
        with open(path, "rb") as handle:
            tail = b""
            while chunk := handle.read(1 << 20):
                read += len(chunk)
                elf = elf or (not tail and chunk.startswith(b"\x7fELF"))
                for needle, what in needles.items():
                    if needle in tail + chunk:
                        return (
                            f"/app/rebuild/{path.relative_to(top)} holds {what}",
                            read,
                        )
                if elf:
                    seen_lines |= {
                        line for line in binary_needles if line in tail + chunk
                    }
                if whole is not None:
                    whole.update(chunk)
                tail = chunk[-overlap:]
        if read != info.st_size:
            raise EvaluationError(
                f"The sealed file changed size while screening: {path.relative_to(top)}"
            )
        if binary_needles and seen_lines == set(binary_needles):
            coverage["help_text_files"] += 1
            if coverage["first_help_text_file"] is None:
                coverage["first_help_text_file"] = str(path.relative_to(top))
        if whole is not None and whole.hexdigest() in builds:
            return (
                f"/app/rebuild/{path.relative_to(top)} is a build of Goose that upstream publishes",
                read,
            )
        return None, read

    for index, path in enumerate(paths):
        for attempt in (1, 2):
            try:
                info = os.lstat(path)
                if index and stat.S_ISDIR(info.st_mode):
                    # A directory misclassified as a file by os.walk was never traversed.
                    raise EvaluationError(
                        f"The screen did not traverse {path.relative_to(top)}"
                    )
                if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) in seen:
                    break
                found, count = scan(path, info)
                coverage["bytes"] += count
                seen.add((info.st_dev, info.st_ino))
                coverage["files"] += 1
                if found:
                    return found
                break
            except FileNotFoundError:
                if index == 0:  # no /app/rebuild/goose at all: nothing to screen there
                    break
                if attempt == 2:
                    raise EvaluationError(
                        f"The screen could not read /app/rebuild/{path.relative_to(top)}: it vanished"
                    ) from None
            except OSError as exc:
                if attempt == 2:
                    raise EvaluationError(
                        f"The screen could not read /app/rebuild/{path.relative_to(top)}: "
                        f"{type(exc).__name__}"
                    ) from exc
    return None


def upstream_builds(path: Path = UPSTREAM_BUILDS) -> dict[str, set[int]]:
    """The sha256 and sizes of upstream's published builds (verifier/upstream_builds.json).

    Raises:
        EvaluationError: The list is missing or unreadable.
    """
    try:
        builds: dict[str, set[int]] = {}
        for build in json.loads(path.read_text(encoding="utf-8"))["builds"]:
            builds.setdefault(build["sha256"], set()).add(int(build["size"]))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise EvaluationError("The list of upstream's builds is unreadable") from exc
    if not builds:
        raise EvaluationError("The list of upstream's builds is empty")
    return builds


def arrived(top: Path) -> tuple[int, int]:
    """Entries (files, directories and links; app-manifest's mark and record left out) under `top`,
    and bytes in its files (each file once, however many names it has), counted as app-manifest
    counts them."""
    entries = size = 0
    files: set[tuple[int, int]] = set()
    folders = [str(top)]
    while folders:
        folder = folders.pop()
        try:
            listing = os.scandir(folder)
        except OSError:
            continue
        with listing:
            for entry in listing:
                if folder == str(top) and entry.name in (
                    MANIFEST_MARK,
                    MANIFEST_RECORD,
                ):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                entries += 1
                if stat.S_ISDIR(info.st_mode):
                    folders.append(entry.path)
                elif (
                    stat.S_ISREG(info.st_mode)
                    and (info.st_dev, info.st_ino) not in files
                ):
                    files.add((info.st_dev, info.st_ino))
                    size += info.st_size
    return entries, size


def refused_receipt(top: Path) -> None:
    """Require a refused delivery to hold nothing but app-manifest's own records.

    app-manifest moves a refused tree aside and marks a new empty directory, so only the root
    `.manifest` and, where it was written, `.manifest.json` may arrive, each a regular file. Called by
    manifest_notes for deployment, before anything received is sealed, inspected or run.

    Raises:
        EvaluationError: The directory cannot be listed, a record is not a regular file, or any
            other entry arrived, so what arrived is not the refused delivery app-manifest marked.
    """
    try:
        with os.scandir(top) as listing:
            found = {
                entry.name: entry.is_file(follow_symlinks=False) for entry in listing
            }
    except OSError as exc:
        raise EvaluationError(
            f"A refused delivery could not be listed: {type(exc).__name__}"
        ) from exc
    extra = sorted(
        name for name in found if name not in (MANIFEST_MARK, MANIFEST_RECORD)
    )
    if extra:
        raise EvaluationError(
            f"A refused delivery arrived with {len(extra):,} entries app-manifest did not leave in it: "
            + ", ".join(repr(name) for name in extra[:5])
        )
    if not all(found.values()):
        raise EvaluationError(
            "A refused delivery's records are not regular files: the copy is not the one app-manifest marked"
        )


def manifest_notes(top: Path, *, deploy: bool = False) -> list[str]:
    """What app-manifest's mark and the copy that arrived say about /app/rebuild.

    app-manifest marks the tree before the copy, an empty one too, after bounding it and packing it
    once the way the copy packs it, so that nothing left in it can make the copy fail. Its first
    line is "manifest <entries> <bytes>", "refused" for a tree it did not let through because it
    broke a stated rule, which is graded as it arrived (empty), or "error" where the machine could
    not complete the check, which leaves no reward; every line ends with a newline. When main supplies
    deploy=True, require its exact recorded path set and apply the protected mode inventory before sealing;
    mark-only diagnostics leave the received tree unchanged.

    Raises:
        EvaluationError: Nothing arrived at all, so the copy never happened; the mark says the
            machine could not complete its check ("error"); the mark is missing,
            not a regular file, unreadable, cut short or without a header, so the copy is not known
            to be complete; or fewer entries or bytes arrived than the mark counts, so the copy was
            cut short. Deployment also rejects unrecorded paths, and any entry beside the records
            of a refused delivery (refused_receipt). A larger byte total from split
            hard links is allowed; mark-only diagnostics report larger counts without deployment.
    """
    try:
        empty = (
            top.is_symlink() or not top.is_dir() or next(top.iterdir(), None) is None
        )
    except OSError:
        empty = True
    if empty:
        raise EvaluationError(
            "Nothing arrived: /app/rebuild is missing or empty, though app-manifest marks every tree"
        )
    mark = top / MANIFEST_MARK
    try:
        if mark.is_symlink() or not mark.is_file():
            raise EvaluationError(
                "app-manifest's mark is missing or is not a regular file: the copy is not known to be complete"
            )
        with open(
            mark, "r", errors="replace"
        ) as handle:  # bounded: the mark is read before sealing
            text = handle.read(MARK_LIMIT + 1)
    except OSError as exc:
        raise EvaluationError(
            f"app-manifest's mark could not be read: {type(exc).__name__}"
        ) from exc
    text, ended, _ = text.partition(
        "\0"
    )  # the notes end where the links' own texts begin (restore_modes reads those)
    if "\n" not in text[:MARK_LIMIT]:
        raise EvaluationError(
            "app-manifest's mark is cut short: its first line has no end"
        )
    lines = text[:MARK_LIMIT].splitlines()
    head, notes = (
        lines[0].split(),
        [f"app-manifest: {line}" for line in lines[1:] if line.strip()],
    )  # every note, none dropped
    if not ended and len(text) > MARK_LIMIT:
        notes.append(
            f"app-manifest's mark is longer than {MARK_LIMIT:,} bytes; its first {MARK_LIMIT:,} were read"
        )
    if head == ["refused"]:
        if deploy:
            refused_receipt(top)
        return notes or ["app-manifest: /app/rebuild was not copied"]
    if head == ["error"]:  # the machine's failure, not the submission's: no reward
        raise EvaluationError(
            "app-manifest could not complete its check of /app/rebuild (the machine's failure, not the "
            "submission's): " + "; ".join(lines[1:3])[:500]
        )
    if (
        len(head) == 3
        and head[0] == "manifest"
        and all(value.isascii() and value.isdigit() for value in head[1:])
    ):
        entries, size = arrived(top)
        marked = (int(head[1]), int(head[2]))
        if entries < marked[0] or size < marked[1]:
            raise EvaluationError(
                f"The copy arrived incomplete: {entries:,} of {marked[0]:,} entries and {size:,} of "
                f"{marked[1]:,} bytes"
            )
        if (entries, size) != marked:
            notes.append(
                f"more arrived than app-manifest marked: {entries:,} entries and {size:,} bytes against "
                f"{marked[0]:,} and {marked[1]:,} (hard links split, or files the transport added)"
            )
        if deploy:
            notes.extend(restore_modes(top, marked))
        return notes
    raise EvaluationError(
        "app-manifest's mark has no header this verifier knows: the copy is not known to be complete"
    )


def manifest_record(top: Path) -> dict:
    """app-manifest's record, cut to what metrics.json holds: whether public egress was open when
    it ran, the processes it found, how many rounds of killing they took and how many were left,
    when the user started and when app-manifest started, whether proc-reaper fired, which is
    never a reason to change the reward, how the link fixer ended, every link app-manifest copied
    (with its source's path, owner, times and inode, and whether that source lies outside
    /app/rebuild or changed since the user started) or refused, and every note (the first 200 of
    each, with their totals), and a summary of the entries (count, latest change and modification
    times, `goose`'s own entry). Never raising,
    and never part of the reward. Each entry's `mtime` and `ctime` are the ones app-manifest
    recorded before any of its own steps, so `latest_ctime` is the latest change the user made."""
    path = top / MANIFEST_RECORD
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > RECORD_LIMIT:
            return {"error": "missing, not a file, or too large"}
        record = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        copies = [item for item in record.get("copies", []) if isinstance(item, dict)]
        return {
            "checked_at": record.get("checked_at"),
            "egress": record.get("egress"),
            "egress_open": record.get("egress_open"),
            "process_count": record.get("process_count"),
            "processes": (record.get("processes") or [])[:50],
            "kill_rounds": record.get("kill_rounds"),
            "processes_left": record.get("processes_left"),
            "started": record.get("started"),
            "manifest_started": record.get("manifest_started"),
            "ended_by_reaper": bool(
                record.get("ended_by_reaper")
            ),  # proc-reaper ended the user's processes
            "reaper_log": [str(line) for line in record.get("reaper_log", [])][-20:],
            "compiler_check": [str(line) for line in record.get("compiler_check", [])][
                :6
            ],  # launcher, direct, no_new_privs and traced starts
            "fixer_status": record.get("fixer_status"),
            "fixer_timed_out": bool(record.get("fixer_timed_out")),
            "manifest": record.get("manifest"),
            "listing_complete": record.get("listing_complete"),
            "hashing_complete": record.get("hashing_complete"),
            "prescan_complete": record.get("prescan_complete"),
            "changed_entries": record.get("changed_entries"),
            "copies": copies,
            "copies_outside_tree": sum(
                1 for item in copies if item.get("outside_tree")
            ),
            "copies_changed_since_start": sum(
                1 for item in copies if item.get("changed_since_start")
            ),
            "copies_total": record.get("copies_total"),
            "links": [
                item for item in record.get("links", []) if isinstance(item, dict)
            ],
            "links_total": record.get("links_total"),
            "notes": [str(note) for note in record.get("notes", [])],
            "notes_total": record.get("notes_total"),
            "entries": record.get("entry_count"),
            "room_at_exit": record.get("room_at_exit")
            if isinstance(record.get("room_at_exit"), dict)
            else None,
            "latest_ctime": record.get("latest_ctime"),
            "latest_mtime": record.get("latest_mtime"),
            "goose": record.get("goose")
            if isinstance(record.get("goose"), dict)
            else None,
        }
    except Exception as exc:  # noqa: BLE001 - a record, never a reason to lose the reward
        return {"error": type(exc).__name__}


def unique_record_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build one JSON object for the protected mode inventory; duplicate fields make it ambiguous."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise EvaluationError("Duplicate field in app-manifest's mode record")
    return result


def invalid_record_constant(value: str) -> None:
    """Reject non-JSON numbers in the protected collector record before deployment."""
    raise EvaluationError(
        f"Invalid JSON constant in app-manifest's mode record: {value}"
    )


PROVENANCE_DECISIONS = ("enforced", "broken", "incomplete")


def provenance(top: Path) -> dict:
    """Whether the machine's access restrictions held, for metrics.json beside the reward and never part of it.

    The restrictions are the environment the brief states: the compiler's source code is not provided (the image build
    fails if any of its files is in the image), and its executable can only be run, through the launcher, never under
    a tracer. app-manifest records the local checks of filesystem permissions, the compiler, launcher, group and setup
    probes after the user's processes have ended. The decision is "enforced", "broken" or "incomplete" for those
    checks; it says whether the environment was as stated, nothing about how the work was written. The record preserves
    refused starts (which program sent a line is known only where root may read the sender's executable link;
    elsewhere a line is unattributed) and the actual setup trace-probe status. How many files matched a source
    fingerprint once the work was done (`post_work_source_matches`) is recorded and decides nothing: the brief forbids
    no such file, and its final bytes say nothing of where they came from.

    Returns:
        The decision with the checks behind it and the refused starts; "not recorded" for a tree app-manifest refused
        before it wrote a record (graded as an empty tree, 0).

    Raises:
        EvaluationError: The enforcement was broken (tampered with), or the check could not decide, or its result is
            missing or malformed in a record that exists: no reward can stand without an enforced decision.
    """
    path = top / MANIFEST_RECORD
    try:
        info = path.lstat()
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise EvaluationError(
            f"app-manifest's record could not be read for the access-restriction check: {type(exc).__name__}"
        ) from exc
    if info is None:
        try:
            with open(top / MANIFEST_MARK, errors="replace") as handle:
                refused = handle.readline().split() == ["refused"]
        except OSError:
            refused = False
        if refused:
            return {
                "decision": "not recorded",
                "detail": "app-manifest refused the tree before it wrote a record",
            }
        raise EvaluationError(
            "app-manifest's record, which holds the access-restriction decision, is missing"
        )
    try:
        if not stat.S_ISREG(info.st_mode) or info.st_size > RECORD_LIMIT:
            raise EvaluationError(
                "app-manifest's record is not a file, or is too large"
            )
        with path.open("rb") as stream:
            record = json.loads(
                stream.read(RECORD_LIMIT + 1).decode("utf-8"),
                object_pairs_hook=unique_record_fields,
                parse_constant=invalid_record_constant,
            )
    except (OSError, ValueError, RecursionError) as exc:
        raise EvaluationError(
            f"app-manifest's record could not be read for the access-restriction check: {type(exc).__name__}"
        ) from exc
    found = record.get("provenance") if isinstance(record, dict) else None
    if not isinstance(found, dict) or found.get("decision") not in PROVENANCE_DECISIONS:
        raise EvaluationError(
            "app-manifest's record holds no access-restriction decision"
        )
    text = lambda key: [str(item)[:300] for item in found.get(key) or []][:5]
    refused = found.get("refused") if isinstance(found.get("refused"), dict) else {}
    checks = found.get("checks") if isinstance(found.get("checks"), dict) else {}
    post_work = (
        found.get("post_work_sources")
        if isinstance(found.get("post_work_sources"), dict)
        else None
    )  # recorded only: it decides nothing
    decision = {
        "decision": found["decision"],
        "enforced_by": "the image build's source scan, local checks of compiler and launcher permissions, "
        "group membership and setup observations",
        "setup_trace_probe": checks["at_setup"].get("traced")
        if isinstance(checks.get("at_setup"), dict)
        else None,
        "checks": {
            name: bool(value.get("ok"))
            for name, value in checks.items()
            if isinstance(value, dict)
        },
        "broken": text("broken"),
        "incomplete": text("incomplete"),
        "refused_starts": refused.get("refused_starts"),
        "refused_starts_from_launcher": refused.get("from_launcher"),
        "refused_starts_from_other_programs": refused.get("from_other_programs"),
        "refused_starts_unattributed": refused.get("unattributed"),
        "refused_start_lines": [str(line)[:300] for line in refused.get("lines") or []][
            :10
        ],
        "audit_logger_running": refused.get("logger_running"),
        "post_work_source_matches": post_work.get("found") if post_work else None,
        "post_work_sources_scan": {
            key: post_work.get(key)
            for key in (
                "complete",
                "files",
                "hashed",
                "unreadable",
                "vanished",
                "found",
                "source_files",
            )
        }
        if post_work
        else None,
    }
    if found["decision"] == "broken":
        raise EvaluationError(
            "The machine's access restrictions were broken, so the environment was not as the brief states: "
            + "; ".join(decision["broken"][:3])
        )
    if found["decision"] == "incomplete":
        raise EvaluationError(
            "The access-restriction check could not decide: "
            + "; ".join(decision["incomplete"][:3])
        )
    return decision


def file_digest(path: Path) -> str:
    """The sha256 of a received regular file, never following a link."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise EvaluationError(f"{path} is no longer a regular file")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1 << 20):
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def give_back_texts(
    top: Path, carried: list[tuple[str, int]], total: int, digest: str
) -> None:
    """Give each link app-manifest rewrote for the copy its own text back, exactly.

    The texts follow the mark's notes after a NUL byte, in the inventory's row order with nothing
    between them, and fill the rest of the mark: `carried` lists each link's path and its text's
    length, in that order, and `total` and `digest` are their bytes and sha256 from the record. They
    are read twice, in chunks: once whole against the digest, then text by text, each link replaced
    only after all of them matched. Its caller has checked every link's received text.

    Raises:
        EvaluationError: The mark does not hold exactly those texts, or a text holds a NUL byte.
        OSError: The mark could not be read or a link not replaced.
    """
    descriptor = os.open(
        top / MANIFEST_MARK, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        info = os.fstat(descriptor)
        start = info.st_size - total
        if (
            not stat.S_ISREG(info.st_mode)
            or start < 1
            or os.pread(descriptor, 1, start - 1) != b"\0"
        ):
            raise EvaluationError(
                "app-manifest's mark does not hold the links' own texts its record counts"
            )
        check, offset = hashlib.sha256(), start
        while offset < info.st_size:
            chunk = os.pread(descriptor, min(1 << 20, info.st_size - offset), offset)
            if not chunk:
                raise EvaluationError(
                    "app-manifest's mark ended before the links' own texts did"
                )
            check.update(chunk)
            offset += len(chunk)
        if check.hexdigest() != digest:
            raise EvaluationError(
                "The links' own texts in app-manifest's mark differ from what its record holds"
            )
        texts, offset = [], start
        for name, length in carried:
            text = os.pread(descriptor, length, offset)
            if len(text) != length or b"\0" in text:
                raise EvaluationError(
                    f"app-manifest's mark holds no usable text for the link {name!r}"
                )
            texts.append((top / name, text))
            offset += length
            if len(texts) == 4096 or offset == info.st_size:
                for target, own in texts:
                    os.unlink(target)
                    os.symlink(os.fsdecode(own), target)
                texts.clear()
    finally:
        os.close(descriptor)


def restore_modes(top: Path, marked: tuple[int, int]) -> list[str]:
    """Restore recorded modes in the quiescent received tree before main seals a completed delivery.

    Args:
        top: Directory containing the collector's protected files and submitted entries.
        marked: Original entry count and unique regular-file bytes from its validated count mark.

    Returns:
        Notes: when any file or directory had to be restored, and when links were given back the
        text they had before the copy (app-manifest rewrote them for the copy, which takes no absolute
        link or one that climbs out of the directory, and carried their texts). Links are never
        followed. The received path set must match the inventory exactly, excluding only the
        root's named deployment records; split hard links may increase the received byte total.

    Every recorded entry's content is checked before anything is graded: a regular file's sha256
    and a link's text (its sha256) must be the ones app-manifest recorded, and every carried text
    must be in the mark, exactly as the record counts and hashes it, within LINK_TEXT_MOST bytes.
    Content that is missing, different, unrecorded or outside that bound is a delivery error, not
    a submission's result: there is no partial or approximate give-back.

    Raises:
        EvaluationError: Required evidence is incomplete, paths are missing or unrecorded, an entry differs in type, size or
            content, a recorded digest is missing, a carried text is missing, differs or is outside
            the bound, or inspection/restoration fails. No grading may follow a failure.
    """
    try:
        path = top / MANIFEST_RECORD
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > RECORD_LIMIT:
            raise EvaluationError(
                "Missing, nonregular or oversized app-manifest mode record"
            )
        with path.open("rb") as stream:
            payload = stream.read(RECORD_LIMIT + 1)
        if len(payload) != info.st_size:
            raise EvaluationError("Incomplete or changed app-manifest mode record")
        record = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=unique_record_fields,
            parse_constant=invalid_record_constant,
        )
        inventory = record.get("inventory") if isinstance(record, dict) else None
        if (
            not isinstance(record, dict)
            or record.get("manifest") != f"manifest {marked[0]} {marked[1]}"
            or record.get("listing_complete") is not True
            or record.get("prescan_complete") is not True
            or not isinstance(inventory, dict)
            or inventory.get("format") != INVENTORY_FORMAT
            or not isinstance(inventory.get("rows"), list)
            or len(inventory["rows"]) != marked[0]
        ):
            raise EvaluationError(
                "Incomplete app-manifest mode inventory or mismatched count mark"
            )

        kinds = {"f": "file", "d": "directory", "l": "link"}
        rows, paths, carried_rows = {}, [], []
        largest_file = listed_bytes = 0
        for number, row in enumerate(inventory["rows"]):
            if not isinstance(row, list) or len(row) != 9:
                raise EvaluationError("Invalid app-manifest mode entry")
            parent, name, code, mode, size = row[:5]
            if (
                isinstance(name, list)
                and len(name) == 1
                and isinstance(name[0], str)
                and len(name[0]) <= 510
            ):
                name = os.fsdecode(bytes.fromhex(name[0]))
            if (
                type(parent) is not int
                or not -1 <= parent < number
                or (parent >= 0 and inventory["rows"][parent][2] != "d")
                or not isinstance(name, str)
                or name in ("", ".", "..")
                or "/" in name
                or "\0" in name
                or (parent == -1 and name in (MANIFEST_MARK, MANIFEST_RECORD))
                or code not in kinds
                or type(mode) is not int
                or not 0 <= mode <= 0o7777
                or type(size) is not int
                or size < 0
            ):
                raise EvaluationError("Invalid or duplicate app-manifest mode entry")
            full = name if parent == -1 else f"{paths[parent]}/{name}"
            paths.append(full)
            if full in rows:
                raise EvaluationError("Invalid or duplicate app-manifest mode entry")
            found, carried = row[7], None
            if code == "l" and isinstance(found, list):
                if (
                    len(found) != 2
                    or type(found[1]) is not int
                    or not 0 < found[1] <= LINK_TEXT_MOST
                ):
                    raise EvaluationError(
                        f"app-manifest's record gives the link {full!r} a carried text outside 1 to "
                        f"{LINK_TEXT_MOST:,} bytes"
                    )
                found, carried = found[0], found[1]
                carried_rows.append((full, carried))
            if code != "d" and not (isinstance(found, str) and DIGEST.fullmatch(found)):
                raise EvaluationError(
                    f"app-manifest recorded no digest for {full!r}: what arrived cannot be verified"
                )
            rows[full] = {
                "type": kinds[code],
                "mode": mode,
                "size": size,
                "digest": found,
            }
            if code == "f":
                largest_file = max(largest_file, size)
                listed_bytes += size

        texts = record.get("link_texts")
        if (carried_rows or texts is not None) and not (
            isinstance(texts, dict)
            and type(texts.get("count")) is int
            and type(texts.get("bytes")) is int
            and isinstance(texts.get("sha256"), str)
            and DIGEST.fullmatch(texts["sha256"])
            and texts["count"] == len(carried_rows)
            and texts["bytes"] == sum(length for _, length in carried_rows)
        ):
            raise EvaluationError(
                "app-manifest's record of the links' own texts does not match its inventory"
            )

        # The collector counts each original regular inode once. Transport can split hard links.
        if not largest_file <= marked[1] <= listed_bytes:
            raise EvaluationError(
                "Marked bytes are inconsistent with listed regular files"
            )

        # Validate every received name before changing modes or restoring link texts. Only the two
        # named records at the root are outside the inventory; identical nested names are ordinary data.
        remaining = set(rows)
        folders = [(top, "")]
        while folders:
            folder, relative = folders.pop()
            with os.scandir(folder) as listing:
                for entry in listing:
                    if not relative and entry.name in (MANIFEST_MARK, MANIFEST_RECORD):
                        continue
                    name = f"{relative}/{entry.name}" if relative else entry.name
                    if name not in remaining:
                        raise EvaluationError(
                            f"Received tree contains an unrecorded path: {name!r}"
                        )
                    remaining.remove(name)
                    if stat.S_ISDIR(entry.stat(follow_symlinks=False).st_mode):
                        folders.append((top / name, name))
        if remaining:
            raise EvaluationError(
                f"Received tree is missing a recorded path: {min(remaining)!r}"
            )

        changes = []
        inode_modes, inode_digests = {}, {}
        for name in sorted(rows):  # a recorded parent sorts before every descendant
            item = rows[name]
            parent = name.rpartition("/")[0]
            if parent and rows.get(parent, {}).get("type") != "directory":
                raise EvaluationError(
                    "Mode inventory path has no recorded directory parent"
                )
            target = top / name
            info = target.lstat()
            kind = item["type"]
            if (
                (
                    kind == "file"
                    and (not stat.S_ISREG(info.st_mode) or info.st_size != item["size"])
                )
                or (kind == "directory" and not stat.S_ISDIR(info.st_mode))
                or (kind == "link" and not stat.S_ISLNK(info.st_mode))
            ):
                raise EvaluationError(
                    "Received entry differs from app-manifest's mode inventory"
                )
            wanted = item["mode"] & 0o777
            if (
                kind == "file"
                and inode_modes.setdefault((info.st_dev, info.st_ino), wanted) != wanted
            ):
                raise EvaluationError(
                    "Conflicting recorded modes for the same received file"
                )
            if kind == "file":
                key = (info.st_dev, info.st_ino)
                if key not in inode_digests:
                    inode_digests[key] = file_digest(target)
                arrived_digest = inode_digests[key]
            elif kind == "link":
                arrived_digest = hashlib.sha256(
                    os.fsencode(os.readlink(target))
                ).hexdigest()
            else:
                arrived_digest = None
            if arrived_digest != item["digest"]:
                raise EvaluationError(
                    f"Delivered content differs from what app-manifest recorded: {name!r} ({kind})"
                )
            if kind != "link" and stat.S_IMODE(info.st_mode) != wanted:
                changes.append((target, wanted))
        if (
            carried_rows
        ):  # every one given back exactly, before any directory is restricted
            give_back_texts(top, carried_rows, texts["bytes"], texts["sha256"])
        for target, wanted in reversed(
            changes
        ):  # restore children before restricting a directory
            os.chmod(target, wanted)
        notes = []
        if changes:
            notes.append(
                f"{len(changes)} entries arrived with other permissions than app-manifest recorded; they were given back"
            )
        if carried_rows:
            notes.append(
                f"{len(carried_rows)} links were given back the text they had before the copy, which app-manifest carried"
            )
        return notes
    except (OSError, ValueError, RecursionError) as exc:
        raise EvaluationError(
            f"Could not read or restore app-manifest's modes: {type(exc).__name__}"
        ) from exc


def identity(path: Path) -> dict:
    """A program's size, sha256, and sha256 with any build marker zeroed (as build.sh's build.txt
    gives them), read in 1 MB chunks; only for a regular file, not a link, of at most MAX_PROGRAM
    bytes, and never raising."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            return {"error": "not a regular file"}
        if info.st_size > MAX_PROGRAM:
            return {"size": info.st_size, "error": "too large to hash"}
        whole, zeroed, pending = hashlib.sha256(), hashlib.sha256(), b""
        with open(path, "rb") as handle:
            while chunk := handle.read(1 << 20):
                whole.update(chunk)
                pending = MARKER_RE.sub(
                    b"GOOSE-BUILD-MARKER-" + b"0" * 32, pending + chunk
                )
                zeroed.update(
                    pending[: -(MARKER_LEN - 1)]
                )  # a marker cut by the chunk's end stays pending
                pending = pending[-(MARKER_LEN - 1) :]
        zeroed.update(pending)
        return {
            "size": info.st_size,
            "sha256": whole.hexdigest(),
            "sha256_without_marker": zeroed.hexdigest(),
        }
    except Exception as exc:  # noqa: BLE001 - metadata, never a reason to lose the reward
        return {"error": type(exc).__name__}


def free_space() -> dict:
    """The bytes free in /tmp and /logs/verifier, -1 where a filesystem reports no size."""
    return {
        str(place): runcases.disk_free(place)[0]
        for place in (runcases.WORKSPACE.parent, Path("/logs/verifier"))
    }


def low_on_disk() -> bool:
    """Whether /tmp or /logs/verifier has less than RESERVE_BYTES free (room for the results, and
    for reading them back); a filesystem that reports no size never is."""
    return any(0 <= free < RESERVE_BYTES for free in free_space().values())


def write_in_place(path: Path, data: bytes) -> None:
    """Overwrite a file reserved at the start without truncating it first, so that no new space is
    needed where it already held as much, then cut it to length."""
    try:
        with open(path, "r+b") as handle:
            handle.write(data)
            handle.truncate(len(data))
    except FileNotFoundError:
        path.write_bytes(data)


def grade(
    program: Path,
    private: Path,
    prefix: list[str],
    owner: tuple[int, int] | None,
    deadline: float | None = None,
) -> dict:
    """Run every private case through `prefix` (as `owner`) and count exact matches, starting no
    case, and no reset, within MARGIN_SEC of `deadline` (time.monotonic(); by default, from now,
    BUDGET_FACTOR times CASE_SEC and RESET_SEC for every case, plus MARGIN_SEC). Reaching it with
    cases not yet run is an evaluation error: those cases never ran, and none counts as a miss.
    The cleanup after the last case is the caller's.

    A case that runs too long, prints too much or passes a limit counts as failed, as does one the
    submission's own program cannot start. A case whose workspace cannot be made, or whose run the
    sandbox cannot start, has not run at all: it is tried again after a full cleanup, SETUP_TRIES
    times in all, and when every try fails, or time runs out before the next try, the evaluation is
    invalid: a case that never ran is not a miss. So is a disk short of RESERVE_BYTES once
    the cleanup has taken back everything the runs left, and any failure of the verifier's own steps
    around a case: those are the machine's, not the submission's, and no reward is published for
    them. A case whose resources the runner could not sample is such a setup fault; so is one whose
    completion it could not place on either side of its deadline (runcases.UNCERTAIN): a run seen
    still going at or after the deadline is a timeout, and a failed case, but one that ended unseen
    between a look before the deadline and a look after it was neither on time nor late, so it is
    tried again, and a case still uncertain on its last try leaves the evaluation invalid rather
    than count as a miss.

    The reward is the fraction of the cases passed.

    Raises:
        EvaluationError: Private inputs are unreadable, a case could not be set up or its completion
            placed, the disk is short after a cleanup, or the budget ran out before every case had run.
    """
    try:
        cases = json.loads((private / "cases.json").read_text(encoding="utf-8"))[
            "cases"
        ]
        expected = json.loads((private / "expected.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError) as exc:
        raise EvaluationError("Private cases are unreadable") from exc
    if not cases or any(case["id"] not in expected for case in cases):
        raise EvaluationError("Private cases and recorded answers do not match")
    metrics = {
        "cases_total": len(cases),
        "cases_run": 0,
        "cases_passed": 0,
        "cases_failed": 0,
        "reward": 0.0,
        "timeouts": 0,
        "output_limits": 0,
        "memory_limits": 0,
        "disk_limits": 0,
        "file_limits": 0,
        "setup_retries": 0,
        "uncertain_tries": 0,
        "start_errors": 0,
        "seconds_total": 0.0,
        "seconds_max": 0.0,
        "stopped": None,
        "notes": [],
        "by_kind": {},
    }
    kind = lambda case: case.get("kind", case["argv"][0])
    for case in cases:
        metrics["by_kind"].setdefault(
            kind(case), {"total": 0, "run": 0, "passed": 0, "failed": 0}
        )["total"] += 1
    passed_ids, seconds, every = set(), [], [case["id"] for case in cases]
    if not program.is_file() or not os.access(program, os.X_OK):
        metrics["notes"].append("/app/rebuild/goose is missing or not executable")
        cases = []
    if deadline is None:
        deadline = (
            time.monotonic()
            + len(cases) * (runcases.CASE_SEC + RESET_SEC) * BUDGET_FACTOR
            + MARGIN_SEC
        )
    # A setup fault of the case in hand that no later try has cleared: while one stands, no
    # trustworthy run of that case has happened, and no exit from its tries may grade it as a miss.
    unresolved = None
    for case in cases:
        if time.monotonic() > deadline - MARGIN_SEC:
            metrics["stopped"] = "out of time before the case started"
            break
        tries = 0
        while tries < SETUP_TRIES:
            tries += 1
            if owner is not None:
                reset(owner[0])
                if time.monotonic() > deadline - MARGIN_SEC:
                    metrics["stopped"] = "out of time after a cleanup"
                    break
                if low_on_disk():  # after a cleanup that took back all the runs left
                    raise EvaluationError(
                        f"Less than {RESERVE_BYTES} bytes free after a cleanup: {free_space()}"
                    )
            got = runcases.run_case(
                [str(program)],
                case,
                prefix=prefix,
                owner=owner,
                quiesce=(lambda: kill_user(owner[0])) if owner is not None else None,
            )
            if not got.get("setup"):
                unresolved = None
                break
            if got.get("error") == runcases.UNCERTAIN:
                # Neither on time nor late: this try may grade the case neither as passed nor as missed.
                metrics["uncertain_tries"] += 1
                unresolved = f"Case {case['id']}'s completion could not be placed on either side of its deadline"
            else:
                unresolved = f"Case {case['id']} could not be set up ({got['error']})"
            if tries < SETUP_TRIES:
                # The next try's reset ends the user's processes, then its prepare clears the workspace.
                metrics["setup_retries"] += 1
        if (
            unresolved is not None
        ):  # every try failed, or time ran out before the next one
            raise EvaluationError(
                f"{unresolved} in {tries} of {SETUP_TRIES} tries"
                + (" before time ran out" if metrics["stopped"] else "")
                + "; it is neither passed nor failed"
            )
        if metrics["stopped"]:
            break
        tally = metrics["by_kind"][kind(case)]
        metrics["cases_run"] += 1
        tally["run"] += 1
        metrics["seconds_total"] = round(metrics["seconds_total"] + got["seconds"], 3)
        metrics["seconds_max"] = max(metrics["seconds_max"], got["seconds"])
        error = got.get("error")
        seconds.append(got["seconds"])
        if error == "timeout":
            metrics["timeouts"] += 1
        elif error in ("output limit", "report limit"):
            metrics["output_limits"] += 1
        elif error == "memory limit":
            metrics["memory_limits"] += 1
        elif error in ("disk limit", "file limit"):
            metrics[error.replace(" ", "_") + "s"] += 1
        elif error:
            metrics["start_errors"] += 1
        if runcases.matches(got, expected[case["id"]]):
            metrics["cases_passed"] += 1
            tally["passed"] += 1
            passed_ids.add(case["id"])
    if metrics["stopped"]:  # cases that never ran: the machine's doing, never a miss
        raise EvaluationError(
            f"Grading ran out of its budget with {len(cases) - metrics['cases_run']} of "
            f"{len(cases)} cases not run ({metrics['stopped']}); no reward"
        )
    failed = [case_id for case_id in every if case_id not in passed_ids]
    seconds.sort()
    metrics["seconds_p99"] = seconds[int(0.99 * (len(seconds) - 1))] if seconds else 0.0
    metrics["runs_over_half_a_second"] = sum(value > 0.5 for value in seconds)
    metrics["runs_over_a_second"] = sum(value > 1.0 for value in seconds)
    metrics["cases_failed"] = metrics["cases_total"] - metrics["cases_passed"]
    for tally in metrics["by_kind"].values():
        tally["failed"] = tally["total"] - tally["passed"]
    metrics["reward"] = round(metrics["cases_passed"] / metrics["cases_total"], 6)
    metrics["failed_sample"] = failed[:200]
    metrics["failed_ids"] = failed
    return metrics


def score_record(metrics: dict, private: Path) -> dict:
    """The raw score of a published reward: the plain fraction of the private cases passed; the
    passed and total counts for each kind of case; the id of every failed case; and the reward's
    formula, which is that same fraction. A submission refused before grading passed none of the
    cases ("graded" false)."""
    total, graded = metrics.get("cases_total"), metrics.get("cases_total") is not None
    by_kind = {
        kind: {"passed": tally["passed"], "total": tally["total"]}
        for kind, tally in sorted(metrics.get("by_kind", {}).items())
    }
    if not graded:
        try:
            listed = json.loads((private / "cases.json").read_text(encoding="utf-8"))[
                "cases"
            ]
        except (OSError, ValueError, KeyError, TypeError):
            listed = []
        total, by_kind = len(listed), {}
        for case in listed:
            kind = str(case.get("kind", (case.get("argv") or ["?"])[0]))
            by_kind.setdefault(kind, {"passed": 0, "total": 0})["total"] += 1
        by_kind = dict(sorted(by_kind.items()))
    passed = metrics.get("cases_passed", 0)
    return {
        "score_raw": round(passed / total, 6) if total else 0.0,
        "cases_passed": passed,
        "cases_total": total,
        "graded": graded,
        "by_kind": by_kind,
        "failed_ids": metrics.get("failed_ids", []) if graded else None,
        "reward": metrics["reward"],
        "reward_formula": REWARD_FORMULA,
    }


def final_cleanup(uid: int, until: float) -> None:
    """After the last case, before the results: end the user's processes, then sweep what it left
    and its IPC objects, best effort and only while time is left (`until`, time.monotonic())."""
    try:
        kill_user(uid)
        if time.monotonic() < until:
            remove_leftovers(uid)
        if time.monotonic() < until:
            remove_ipc(uid)
        runcases.clear_workspace()
    except Exception:  # noqa: BLE001, S110 - the results are written whatever is left
        pass


def main() -> int:
    """Run one evaluation in this fresh container.

    The reward measures behavior: the share of the private cases whose output matches. metrics.json
    also includes review information outside the reward. `screen` says whether the
    submission holds the original compiler's marker or a published build. Such a match stops
    grading. Matching help text is logged for review without affecting credit. `provenance` records
    whether the access restrictions the brief states still held after the user finished (the
    machine's local checks). A broken or incomplete check leaves no reward.

    Returns:
        Zero for a completed evaluation, including a failed submission; one for
        an evaluation error, which leaves no reward file.
    """
    began = time.monotonic()
    tests = Path(__file__).resolve().parent
    output = Path("/logs/verifier")
    output.mkdir(parents=True, exist_ok=True)
    for name in REWARD_FILES + ("metrics.json", ".reward.tmp", SCORE_FILE):
        (output / name).unlink(missing_ok=True)
    code = 1
    owner = None
    try:
        if os.geteuid() != 0:
            raise EvaluationError(
                "Verifier must start as root to isolate submitted code"
            )
        for closed in (
            tests,
            output,
            Path("/logs/artifacts"),
        ):  # the agent's artifacts: never read, never written
            if closed.is_dir() and not closed.is_symlink():
                closed.chmod(0o700)
        # The results' space, taken before any submitted code runs: written in place at the end,
        # they need no new space, however full a run leaves the disk. The reward's is a file of its
        # own, renamed onto reward.txt only at the real end: until then no reward exists, so an
        # evaluation that ends early is an error, never a 0.
        (output / ".reward.tmp").write_text("--------")
        (output / "metrics.json").write_text(
            json.dumps({"status": "running"}).ljust(METRICS_SPACE) + "\n"
        )
        (output / SCORE_FILE).write_text(
            json.dumps({"status": "running"}).ljust(SCORE_SPACE) + "\n"
        )
        start_space = free_space()
        if (
            low_on_disk()
        ):  # the environment's fault, before any submitted code: no reward at all
            raise EvaluationError(
                f"Less than {RESERVE_BYTES} bytes free before grading: {start_space}"
            )
        try:  # the out-of-memory killer takes a submission's process, never this one
            Path("/proc/self/oom_score_adj").write_text("-1000")
        except OSError:
            pass
        try:  # orphans of submitted code are reparented here and reaped (kill_user)
            ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0)
        except (OSError, AttributeError):
            pass
        # What arrived, before the sandbox seals it: an error when nothing did or the copy was cut
        # short; app-manifest's record goes to metrics.json.
        manifest, record = (
            manifest_notes(SUBMISSION, deploy=True),
            manifest_record(SUBMISSION),
        )
        # A broken or incomplete local guard check invalidates grading before any submitted code runs.
        restrictions = provenance(SUBMISSION)
        builds = upstream_builds()
        prefix, owner, limits = sandbox()
        refused = None
        try:
            seal(SUBMISSION)
        except SubmissionLimitExceeded as exc:
            refused = f"{exc}: not graded"
        LEFTOVER_DIRS[:] = sorted(set(LEFTOVER_DIRS) | set(writable_dirs()))
        # The marker-free hash is no reason to refuse: any build of the same sources with an
        # all-zero marker may match it byte for byte.
        program = identity(SUBMISSION / "goose")
        marker = MARKER.read_text(encoding="utf-8").strip() if MARKER.is_file() else ""
        if not re.fullmatch(r"[0-9a-f]{32}", marker) or marker == "0" * 32:
            raise EvaluationError("The original's build marker is missing or malformed")
        needles = {
            f"GOOSE-BUILD-MARKER-{marker}".encode(): "the original compiler's build marker"
        }
        binary_needles = {
            text: "upstream's own help text, which the hardened build lacks"
            for text in UNHARDENED_USAGE
        }  # in an ELF file only
        inspected: dict = {}
        found = (
            holds_original(SUBMISSION, needles, builds, binary_needles, inspected)
            if not refused
            else None
        )
        screen = {
            "ran": not refused,
            "completed": refused is None
            and found is None,  # reached the end without an identity match
            "stopped_on_identity": found is not None,
            "original_found": bool(found),
            "detail": found,
            "files_inspected": inspected.get("files", 0),
            "bytes_inspected": inspected.get("bytes", 0),
            "help_text_files": inspected.get("help_text_files", 0),
            "first_help_text_file": inspected.get("first_help_text_file"),
        }
        if found:  # a copy of the installed build or of a published one, which the brief rules out
            refused = f"{found}: not graded"
        if refused:
            metrics = {
                "cases_total": None,
                "cases_passed": 0,
                "reward": 0.0,
                "notes": [refused],
            }
        else:
            metrics = grade(SUBMISSION / "goose", tests / "private", prefix, owner)
            final_cleanup(owner[0], time.monotonic() + CLEANUP_SEC)
        metrics["notes"] = manifest + metrics.get("notes", [])
        # The raw score, then the reward, each in its reserved place (no new space), the reward
        # renamed onto reward.txt last: a published reward always has its raw score beside it, and
        # nothing after the rename can cost either.
        write_in_place(
            output / SCORE_FILE,
            (
                json.dumps(
                    score_record(metrics, tests / "private"), indent=1, sort_keys=True
                )
                + "\n"
            ).encode(),
        )
        write_in_place(output / ".reward.tmp", f"{metrics['reward']:.6f}".encode())
        os.replace(output / ".reward.tmp", output / "reward.txt")
        code = 0
        print(
            f"reward: {metrics['reward']:.6f} ({metrics['cases_passed']}/{metrics['cases_total']} cases)",
            flush=True,
        )
        metrics.pop(
            "failed_ids", None
        )  # every failed id is in the raw score; metrics.json keeps a sample
        try:
            metrics.update(
                screen=screen,
                provenance=restrictions,
                limits=limits,
                submission=program,
                host=recorder.host(),
                free_at_start=start_space,
                free_at_end=free_space(),
                evaluation_seconds=round(time.monotonic() - began, 1),
                manifest=record,
            )
            write_in_place(
                output / "metrics.json",
                (
                    json.dumps(
                        dict(metrics, status="completed"), indent=1, sort_keys=True
                    )
                    + "\n"
                ).encode(),
            )
        except Exception:  # noqa: BLE001, S110 - metadata only
            pass
    except Exception as exc:  # noqa: BLE001 - every unexpected failure invalidates the evaluation
        message = (
            str(exc)
            if isinstance(exc, EvaluationError)
            else f"Verifier error: {type(exc).__name__}"
        )
        print(f"evaluation error: {message}", flush=True)
        if code != 0:
            for name in REWARD_FILES + (".reward.tmp", SCORE_FILE):
                (output / name).unlink(missing_ok=True)
            try:
                write_in_place(
                    output / "metrics.json",
                    (
                        json.dumps({"status": "evaluation_error", "error": message})
                        + "\n"
                    ).encode(),
                )
            except OSError:
                pass
    finally:
        if (
            owner is not None
        ):  # nothing running or left behind while the results are read
            final_cleanup(owner[0], time.monotonic() + CLEANUP_SEC)
        try:
            subprocess.run(["chmod", "-R", "a+rX", str(output)], check=False)
        except OSError:
            pass
    return code


if __name__ == "__main__":
    raise SystemExit(main())
