"""Run example cases against a goose executable and compare what it prints with the expected outputs.

Each case is written into the same fixed directory, so that paths in an output are the same for every
run, and each run gets new empty directories as its HOME and TMPDIR, a fixed set of environment
variables, and the same resource limits: an 8 MB stack, which is where `goose run` runs a program,
bounds on processes, file size and data, at most MEMORY_LIMIT bytes of memory in use, and at most
DISK_LIMIT bytes and FILES_LIMIT files and directories added to the filesystem that holds /tmp.

The disk and file limits read that filesystem's free figures (statvfs) before and during a run, and
once more after it has ended (a run that ends past a limit fails all the same), so
they hold where those figures track what the run writes: a filesystem of the run's own with a
fixed inode table (ext4, a sized tmpfs). Where the file count moves with free space (XFS, APFS)
the file limit is skipped; where the figures are fixed or missing (a tmpfs without a size) neither
limit can fire; on a filesystem other writers share, others' writes count too. The per-file size
limit (RLIMIT_FSIZE) holds everywhere.

usage: python3 <this file> check <program> <cases.json> <outputs.json> [-v]
       python3 <this file> modes <directory>

A case passes when the program's exit code and the bytes of its standard output equal the expected
ones, and, for a case run with --bce-lines, the lines of its standard error that start with
"bce-line:" (the report) equal the expected report; the outputs file holds standard output as text,
invalid UTF-8 as surrogate escapes, and a report as text the same way. The report is taken from the
whole of standard error, however much else is written there (RLIMIT_FSIZE bounds it). A run that
prints more than OUTPUT_LIMIT bytes of standard output, or of report lines, fails with that limit as
its outcome. `goose check` and `goose format --check` write nothing, as their documentation says: such
a run passes only if the case's files, and the directory that holds them, are as they were when it
started, times included (read_only, snapshot). Where the runner
cannot read those files itself, before or after the run, nothing was seen to change: the case is
marked "setup", as one whose workspace could not be made, and is not counted as failed.

Where the program runs, the directory it is deployed from belongs to another user, and each file
and directory in it has the permissions deployed_mode() gives: its own, less group's and others'
write permission and the set-user-id, set-group-id and sticky bits, with group and others given the
read and execute permissions its owner has (0640 becomes 0644, 0700 becomes 0755, 0444 stays 0444).
`modes` lists each entry under a directory whose permissions that changes.

The process limit counts every process and thread of the user a run starts as. Root starts each run
as a user of its own, so RLIMIT_NPROC bounds the run alone; a user's own shell has other processes
of that user, so there the run's limit is set to those it finds plus RLIMIT_NPROC's value, which
leaves the run the same number of processes and threads of its own.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import resource
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

WORKSPACE = Path("/tmp/goose-case")
HOME = Path("/tmp/goose-home")  # HOME and TMPDIR of a run, new and empty for each
TEMP = Path("/tmp/goose-tmp")
CASE_SEC = 2
SETUP_SEC = (
    2  # seconds for the launcher to become ready, apart from the program's allowance
)
OUTPUT_LIMIT = 1_000_000  # bytes of standard output read at most; more fails the run
REPORT_LIMIT = OUTPUT_LIMIT  # bytes of report lines kept at most; more fails the run
MEMORY_LIMIT = (
    4 << 30
)  # bytes of memory in use (resident, and shared memory) by a run's processes at most
DISK_LIMIT = 1 << 30  # bytes a run takes from the filesystem holding /tmp, at most
FILES_LIMIT = 100_000  # files and directories a run adds to it, at most
LIMITS = {
    resource.RLIMIT_STACK: 8
    << 20,  # `goose run` runs the program on the main thread's stack
    resource.RLIMIT_NPROC: 512,  # processes and threads of the user running the case
    resource.RLIMIT_FSIZE: 256 << 20,
    # Writable private mappings: goose reserves 2 GB of address space per data stack (MAP_NORESERVE,
    # counted here) and takes smaller stacks where refused, so the bound is high; memory in use is
    # bounded by MEMORY_LIMIT instead.
    resource.RLIMIT_DATA: 256 << 30,
    resource.RLIMIT_CORE: 0,
}
ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LC_ALL": "C.UTF-8",
    "LANG": "C.UTF-8",
    "NO_COLOR": "1",
    "TERM": "dumb",
    "GOOSE_PROGRESS": "plain",
}
ENCODING = ("utf-8", "surrogateescape")
REPORT_OPTION = (
    "--bce-lines"  # a case with this option is also compared on its report (report())
)
REPORT_PREFIX = b"bce-line:"
PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
PROCESS_TABLE = Path(
    "/proc/self/stat"
).is_file()  # Linux: memory in use is read from /proc


# Every run goes through this launcher after any prefix. It reports readiness, waits for the parent to start
# the program's clock and release it, then closes both pipes and hands over with env (execvp). A program that
# cannot then be executed is the program's own failure (env's 126 or 127), never the runner's.
LAUNCH = ("/bin/bash", "-c")
LAUNCH_SCRIPT = (
    "printf R >&{ready} && IFS= read -r -n 1 launch <&{release} "
    '&& exec {ready}>&- {release}<&- && [ "$launch" = G ] '
    '&& exec /usr/bin/env -- "$@"'
)
LAUNCHED = b"R"


def read_only(case: dict) -> bool:
    """Whether a case runs `goose check` or `goose format --check`, which write nothing (their documentation says
    so): such a case must leave its files as they are."""
    words = [arg for arg in case["argv"] if not arg.startswith("-")]
    return bool(words) and (
        words[0] == "check" or (words[0] == "format" and "--check" in case["argv"])
    )


def snapshot(top: Path, against: dict | None = None) -> dict | None:
    """`top` itself and every entry under it, links never followed: its type, mode, and modification
    and change times (ns), and a file's size and sha256 or a link's target, so that a rewrite with
    the same bytes still shows. A `top` that is gone, or is no longer a directory, is
    noted as that and not walked, so a run that removes or replaces its workspace shows as a
    change; so does an entry that vanishes or is replaced while it is read (a process the run
    left behind may still be at work), noted as such. The walk goes by directory descriptor, each
    opened without following a link and only while its entries are read (as many open at once as
    the tree is deep), and a file is opened the same way and without waiting on a pipe, so
    nothing outside `top` is ever read.

    With `against` (the snapshot taken before a run), the walk stops at the first entry that is
    not there or differs, and returns a snapshot that differs from it: so what a run adds, however
    many or large its files, costs one look, and only files the case itself supplied are hashed.
    None where what is there cannot be read for another reason: the runner's own failure, not a
    change."""
    try:
        info = os.lstat(top)
    except FileNotFoundError:
        return {".": ("missing",)}
    except OSError:
        return None
    found = {
        ".": (
            stat.S_IFMT(info.st_mode),
            stat.S_IMODE(info.st_mode),
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
    }
    if not stat.S_ISDIR(info.st_mode):
        return found
    try:
        try:
            folder = directory_at(None, top, info)
        except ReplacedError:
            return {".": ("replaced",)}
        except (FileNotFoundError, NotADirectoryError):
            return {".": ("missing",)}
        walk_entries(folder, "", found, against)
    except Differs as difference:
        return dict(found, **{"": ("differs", str(difference))})
    except OSError:
        return None
    return found


class ReplacedError(OSError):
    """An entry is no longer the one listed: a link, pipe, socket or other entry took its place."""


class Differs(Exception):
    """The walk met an entry the earlier snapshot does not have as it is: the walk stops there."""


def walk_entries(folder: int, relative: str, found: dict, against: dict | None) -> None:
    """Record every entry under the directory open as `folder` (closed on return) into `found`,
    depth first, each child directory open only while it is walked.

    Raises:
        Differs: With `against`, an entry that it lacks, or holds otherwise.
        OSError: An entry could not be read for a reason other than vanishing or being replaced.
    """
    try:
        try:
            names = sorted(os.listdir(folder))
        except (FileNotFoundError, NotADirectoryError):
            found[relative or "."] = ("vanished",)
            names = []
        for name in names:
            key = f"{relative}/{name}" if relative else name
            if against is not None and key not in against:
                raise Differs(key)
            try:
                found[key], child = entry_state(
                    folder, name, None if against is None else against[key]
                )
            except ReplacedError:
                found[key] = ("replaced",)
                child = None
            except (FileNotFoundError, NotADirectoryError):
                found[key] = ("vanished",)
                child = None
            if against is not None and found[key] != against[key]:
                if child is not None:
                    os.close(child)
                raise Differs(key)
            if child is not None:
                walk_entries(child, key, found, against)
    finally:
        os.close(folder)


def directory_at(folder: int | None, name: str | Path, info: os.stat_result) -> int:
    """A descriptor of the directory `name` (in `folder`, a directory descriptor, or by path),
    opened without following a link and checked to be the one `info` describes.

    Raises:
        ReplacedError: Something else is there now.
        FileNotFoundError, NotADirectoryError: It vanished.
    """
    try:
        handle = os.open(
            name,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=folder,
        )
    except OSError as exc:
        if exc.errno in REPLACED_ERRORS:
            raise ReplacedError(exc.errno, os.strerror(exc.errno)) from exc
        raise
    try:
        now = os.fstat(handle)
    except OSError:
        os.close(handle)
        raise
    if (now.st_dev, now.st_ino) != (info.st_dev, info.st_ino):
        os.close(handle)
        raise ReplacedError(errno.ESTALE, "replaced while it was read")
    return handle


# What opening an entry that is no longer the one listed fails with: a link (ELOOP), a socket
# (ENXIO, EOPNOTSUPP on macOS), a directory where a file was (EISDIR) or the reverse (ENOTDIR).
REPLACED_ERRORS = frozenset(
    (errno.ELOOP, errno.ENXIO, errno.EOPNOTSUPP, errno.EISDIR, errno.ENOTDIR)
)


def entry_state(
    folder: int, name: str, earlier: tuple | None = None
) -> tuple[tuple, int | None]:
    """One entry of snapshot(), in the directory open as `folder`: type, mode and times, with a
    file's size and sha256 or a link's target; and for a directory, a descriptor of it to walk.
    With `earlier` (its state in the earlier snapshot), a file is hashed only where its type,
    mode, times and size are those, since otherwise it differs anyway.

    Raises:
        ReplacedError: It is no longer the entry listed when it is opened.
        FileNotFoundError, NotADirectoryError: It vanished while it was read.
        OSError: It could not be read for another reason.
    """
    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    item = (
        stat.S_IFMT(info.st_mode),
        stat.S_IMODE(info.st_mode),
        info.st_mtime_ns,
        info.st_ctime_ns,
    )
    if stat.S_ISDIR(info.st_mode):
        return item, directory_at(folder, name, info)
    if stat.S_ISLNK(info.st_mode):
        return item + (os.readlink(name, dir_fd=folder),), None
    if not stat.S_ISREG(info.st_mode):
        return item, None
    if earlier is not None and tuple(earlier[:4]) + tuple(earlier[4:5]) != item + (
        info.st_size,
    ):
        return item + (info.st_size, None), None
    try:
        handle = os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder
        )
    except OSError as exc:
        if exc.errno in REPLACED_ERRORS:
            raise ReplacedError(exc.errno, os.strerror(exc.errno)) from exc
        raise
    try:
        now = os.fstat(handle)
        if not stat.S_ISREG(now.st_mode) or (now.st_dev, now.st_ino) != (
            info.st_dev,
            info.st_ino,
        ):
            raise ReplacedError(errno.ESTALE, "replaced while it was read")
        digest = hashlib.sha256()
        while chunk := os.read(handle, 1 << 20):
            digest.update(chunk)
    finally:
        os.close(handle)
    return item + (info.st_size, digest.hexdigest()), None


def deployed_mode(mode: int) -> int:
    """The permission bits of a file or directory of mode `mode` once deployed (see above)."""
    mode = stat.S_IMODE(mode) & 0o755
    shared = (mode >> 6) & 0o5
    return mode | shared << 3 | shared


def mode_changes(top: Path) -> list[tuple[str, int, int]]:
    """Each file and directory under `top` (links not followed) whose permissions deployment
    changes: its path, its mode and its deployed mode."""
    changes = []
    for root, directories, files in os.walk(top):
        for name in sorted(directories + files):
            path = Path(root, name)
            info = os.lstat(path)
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                continue
            mode = stat.S_IMODE(info.st_mode)
            if deployed_mode(mode) != mode:
                changes.append((str(path.relative_to(top)), mode, deployed_mode(mode)))
    return changes


def own_tasks() -> int:
    """The processes and threads of this process's user, this one included, as /proc lists them
    (what RLIMIT_NPROC counts); -1 where /proc cannot tell."""
    uid, count = os.getuid(), 0
    try:
        entries = [entry for entry in os.listdir("/proc") if entry.isdigit()]
    except OSError:
        return -1
    for pid in entries:
        try:
            if os.stat(f"/proc/{pid}").st_uid == uid:
                count += len(os.listdir(f"/proc/{pid}/task"))
        except OSError:
            continue
    return count


def limit() -> None:
    """In a child about to run a case: the resource limits, the same for every run, and the first
    claim on the out-of-memory killer. Started by root, the run's user has no other process, and
    the process count holds as it is; in a user's own shell, the user's other processes and threads
    are added to it, so that the run has as many of its own (none added where /proc cannot tell)."""
    for which, value in LIMITS.items():
        if which == resource.RLIMIT_NPROC and os.geteuid() != 0:
            others = own_tasks() - 1
            if others < 0:
                continue
            value += others
        try:
            resource.setrlimit(which, (value, value))
        except (
            ValueError,
            OSError,
        ):  # a hard limit below the value, or a platform maximum (macOS's data size)
            _, hard = resource.getrlimit(which)
            try:
                resource.setrlimit(
                    which,
                    (
                        hard
                        if hard != resource.RLIM_INFINITY and 0 <= hard < value
                        else value,
                        hard,
                    ),
                )
            except (ValueError, OSError):
                pass
    try:
        Path("/proc/self/oom_score_adj").write_text("1000")
    except OSError:
        pass


def remove_path(path: Path) -> None:
    """Remove whatever is at `path` without following a symbolic link: a directory with everything
    under it, however deep (rm -rf), anything else by itself.

    Raises:
        OSError: It is still there.
    """
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(mode):
        os.unlink(path)
        return
    try:
        subprocess.run(
            ["rm", "-rf", "--", str(path)],
            capture_output=True,
            timeout=120,
            check=False,
        )
    except subprocess.SubprocessError as exc:
        raise OSError(f"rm: {type(exc).__name__}") from exc
    if os.path.lexists(path):
        raise OSError(f"{path} could not be removed")


def clear_workspace() -> None:
    """Remove whatever is at the workspace, HOME and TMPDIR paths."""
    for path in (WORKSPACE, HOME, TEMP):
        remove_path(path)


def prepare(case: dict, owner: tuple[int, int] | None) -> None:
    """A new workspace holding the case's files and a new empty HOME and TMPDIR, all owned by
    `owner` (user and group ids) where given.

    Raises:
        OSError: The workspace could not be made; nothing of the case has run.
    """
    clear_workspace()
    for path in (WORKSPACE, HOME, TEMP):
        path.mkdir(parents=True)
    for name, text in case["files"].items():
        target = WORKSPACE / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    if owner:
        for top in (WORKSPACE, HOME, TEMP):
            for root, directories, files in os.walk(top):
                for name in directories + files:
                    os.lchown(os.path.join(root, name), *owner)
            os.lchown(top, *owner)


def disk_free(path: Path = WORKSPACE.parent) -> tuple[int, int, int]:
    """The bytes and the files (inodes) free on the filesystem holding `path`, and its total of
    files; -1 for a figure it does not report (no size, no inode table)."""
    try:
        info = os.statvfs(path)
    except AttributeError:  # no statvfs on this platform; a failing statvfs raises
        return -1, -1, -1
    return (
        info.f_bavail * info.f_frsize if info.f_blocks else -1,
        info.f_favail if info.f_files else -1,
        info.f_files if info.f_files else -1,
    )


def over_limit(group: int, uid: int | None, free: tuple[int, int, int]) -> str | None:
    """What limit a run is past, given what was free on /tmp's filesystem when it started: the memory
    its processes use together now, or the most any one of them has used so far (the kernel's
    high-water mark, which a peak between two samples still raises); and the disk and file limits.
    The file count counts only where the filesystem's total of files stayed the same (it moves with
    free space on XFS and APFS)."""
    if (
        memory_in_use(group, uid) > MEMORY_LIMIT
        or memory_peak(group, uid) > MEMORY_LIMIT
    ):
        return "memory limit"
    return final_footprint(free)


def final_footprint(free: tuple[int, int, int]) -> str | None:
    """The disk or file limit a run's durable footprint passes once it has ended, given what was free
    on /tmp's filesystem when it started (over_limit's figures, without the memory of processes that
    are gone): a run may not end past a limit between two of over_limit's samples and still pass."""
    now = disk_free()
    if free[0] >= 0 and now[0] >= 0 and free[0] - now[0] > DISK_LIMIT:
        return "disk limit"
    if (
        free[1] >= 0
        and now[1] >= 0
        and free[2] == now[2]
        and free[1] - now[1] > FILES_LIMIT
    ):
        return "file limit"
    return None


def memory_in_use(group: int, uid: int | None) -> int:
    """The memory a run's processes use: the resident memory of those of user `uid` where given,
    with the shared memory segments that user owns or created, else of those of process group
    `group`. A process that ends while it is read is skipped; a kernel without a System V shared
    memory table has no segments to count. On a platform with no process table at all (PROCESS_TABLE
    false, as on macOS) memory is not measured and this is 0.

    Raises:
        OSError: /proc cannot be listed, or the segment table or a process's row cannot be read
            or parsed. An incomplete count is never taken as a run within its limit: the caller
            treats it as the runner's own failure.
    """
    if not PROCESS_TABLE:
        return 0
    total = 0
    if uid is not None:
        try:
            table = Path("/proc/sysvipc/shm").read_text()
        except FileNotFoundError:
            table = ""
        if table:
            header, *rows = table.splitlines()
            columns = header.split()
            for row in rows:
                values = dict(zip(columns, row.split()))
                if str(uid) in (
                    values.get("uid"),
                    values.get("cuid"),
                ):  # cuid: no IPC_SET changes it
                    try:
                        total += int(values.get("rss", values.get("size", "0")))
                    except ValueError as exc:
                        raise OSError(f"unreadable shared memory row: {row!r}") from exc
    entries = [entry for entry in os.listdir("/proc") if entry.isdigit()]
    for pid in entries:
        try:
            row = Path(f"/proc/{pid}/stat").read_bytes()
            owner = os.stat(f"/proc/{pid}").st_uid if uid is not None else None
        except (FileNotFoundError, ProcessLookupError):
            continue  # it ended while it was read
        try:
            fields = row.rsplit(b")", 1)[1].split()
            if (owner != uid) if uid is not None else int(fields[2]) != group:
                continue
            total += int(fields[21]) * PAGE
        except (IndexError, ValueError) as exc:
            raise OSError(f"unreadable process row of {pid}") from exc
    return total


def run_processes(group: int, uid: int | None) -> list[str]:
    """The pids of a run's processes: those of user `uid` where given, else those of process group
    `group`. A process that ends while it is read is left out.

    Raises:
        OSError: /proc cannot be listed, or a process's row cannot be read or parsed.
    """
    found = []
    for pid in [entry for entry in os.listdir("/proc") if entry.isdigit()]:
        try:
            row = Path(f"/proc/{pid}/stat").read_bytes()
            owner = os.stat(f"/proc/{pid}").st_uid if uid is not None else None
        except (FileNotFoundError, ProcessLookupError):
            continue  # it ended while it was read
        try:
            fields = row.rsplit(b")", 1)[1].split()
            if (owner == uid) if uid is not None else int(fields[2]) == group:
                found.append(pid)
        except (IndexError, ValueError) as exc:
            raise OSError(f"unreadable process row of {pid}") from exc
    return found


def memory_peak(group: int, uid: int | None) -> int:
    """The most resident memory any one of a run's processes has used since it started, in bytes: the
    kernel's own high-water mark (VmHWM), which a peak between two samples still raises. A process
    that ends while it is read is skipped; one that ended before is the exit's to report (reaped).
    On a platform with no process table (PROCESS_TABLE false) this is 0.

    Raises:
        OSError: /proc cannot be listed, or a process's status cannot be read or parsed.
    """
    if not PROCESS_TABLE:
        return 0
    peak = 0
    for pid in run_processes(group, uid):
        try:
            status = Path(f"/proc/{pid}/status").read_text(errors="replace")
        except (FileNotFoundError, ProcessLookupError):
            continue
        for line in status.splitlines():
            if line.startswith("VmHWM:"):
                try:
                    peak = max(peak, int(line.split()[1]) << 10)  # kB
                except (IndexError, ValueError) as exc:
                    raise OSError(f"unreadable status of {pid}") from exc
    return peak


def reaped(proc: subprocess.Popen) -> bool:
    """Whether the run's own process has exited, its exit read with wait4 so that, on Linux, the kernel's
    high-water mark of its resident memory (ru_maxrss: its own, or that of a process it waited for,
    whichever is more) is kept in `proc.memory_peak`, in bytes."""
    if proc.returncode is not None:
        return True
    try:
        pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
    except ChildProcessError:
        return proc.poll() is not None
    if pid == 0:
        return False
    proc.returncode = os.waitstatus_to_exitcode(status)
    if PROCESS_TABLE:
        proc.memory_peak = usage.ru_maxrss << 10  # kB on Linux
    return True


SCAN_SEC = 0.05  # how often the resource watch samples a running case
POLL_SEC = 0.0005  # how often the runner polls for an exit once output has closed
DRAIN_SEC = (
    0.25  # output still open this long past the deadline is read without waiting
)
UNCERTAIN = "completion time uncertain"  # an event first seen past the deadline, last seen pending before it


class ResourceWatch:
    """Sample a run's memory, disk and file use on a thread of its own, so that no sample
    delays the runner's observation of the run's output and exit."""

    def __init__(self, group: int, uid: int | None, free: tuple[int, int, int]) -> None:
        """Start sampling after the program is released; close() before the next run."""
        self.cancelled = threading.Event()
        self.problem: str | None = None
        self.error: BaseException | None = None
        self.worker = threading.Thread(
            target=self._watch, args=(group, uid, free), daemon=True
        )
        self.worker.start()

    def _watch(self, group: int, uid: int | None, free: tuple[int, int, int]) -> None:
        """Keep the first limit a sample shows, or the error that kept a sample from completing."""
        try:
            while not self.cancelled.is_set():
                self.problem = over_limit(group, uid, free)
                if self.problem:
                    return
                self.cancelled.wait(SCAN_SEC)
        except Exception as exc:  # noqa: BLE001 - returned to run_case as the runner's own failure
            self.error = exc

    def check(self) -> str | None:
        """The limit a sample showed, if any.

        Raises:
            OSError: A sample could not be completed; the run's use is unknown.
        """
        if self.error is not None:
            raise OSError(f"resource sample failed: {self.error!r}")
        return self.problem

    def close(self) -> None:
        """Stop sampling and wait for the last sample to end."""
        self.cancelled.set()
        self.worker.join()


def event_outcome(
    seen: float | None, pending_at: float | None, deadline: float
) -> str | None:
    """Decide one completion event (output closed, or the process exited) from its observations.

    Args:
        seen: When the event was first observed, or None while it has not been.
        pending_at: The latest time the event was observed not yet to have happened.
        deadline: The inclusive deadline of the run.

    Returns:
        None for an event observed by the deadline, or one still pending before it; "timeout"
        once it was observed pending at or after the deadline; UNCERTAIN for an event first
        observed past the deadline that was last observed pending before it, which cannot say
        on which side of the deadline the event happened.
    """
    if pending_at is not None and pending_at >= deadline:
        return "timeout"
    if seen is None or seen <= deadline:
        return None
    return UNCERTAIN


def read_output(
    proc: subprocess.Popen[bytes],
    data: bytes,
    deadline: float,
    resources: ResourceWatch,
) -> tuple[bytes, str | None, float]:
    """Observe output closure and process exit within one program allowance.

    Called by run_case after releasing the launcher. Each event is decided from its own
    observations (event_outcome): when it was first seen, and when it was last seen still pending, each
    time taken right at the observation. The resource watch samples on its own thread, so no
    sample stands between two observations, and no event is ever called late unless it was seen
    pending at or after the deadline. An event first seen past the deadline that was last seen
    pending before it is UNCERTAIN, which run_case reports as the runner's own failure; but a run
    is reported UNCERTAIN only once both events have been seen and neither is late, since an event
    still pending is observed again, and past the deadline that shows it late.

    Args:
        proc: Running process whose input and output pipes belong to run_case.
        data: Bytes to feed to standard input before closing it.
        deadline: Inclusive monotonic timestamp by which both events must happen.
        resources: The run's resource watch; a limit it shows ends the run.

    Returns:
        Output bytes, an optional error, and the monotonic timestamp of completion (the later
        event's first observation) or of the error. An error discards output and names timeout,
        UNCERTAIN, output limit, or the resource limit the watch showed.

    Raises:
        OSError: The resource watch could not complete a sample.
    """
    chunks, size = [], 0
    pending = memoryview(data)
    closed_at = exited_at = open_at = alive_at = None
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        if pending:
            os.set_blocking(proc.stdin.fileno(), False)
            selector.register(proc.stdin, selectors.EVENT_WRITE)
        else:
            proc.stdin.close()
        while True:
            if exited_at is None:
                before = time.monotonic()
                exited = reaped(proc)
                after = time.monotonic()
                if exited:
                    exited_at = after
                else:
                    alive_at = before
            outcomes = (
                event_outcome(exited_at, alive_at, deadline),
                event_outcome(closed_at, open_at, deadline),
            )
            if (
                "timeout" in outcomes
            ):  # either event seen pending at or past the deadline
                return b"", "timeout", time.monotonic()
            if closed_at is not None and exited_at is not None:
                if UNCERTAIN in outcomes:
                    return b"", UNCERTAIN, time.monotonic()
                return b"".join(chunks), None, max(closed_at, exited_at)
            if closed_at is None and time.monotonic() > deadline + DRAIN_SEC:
                # Output still open well past the deadline: read what the pipe holds without waiting. An
                # open pipe found empty now is late; an end of output in it is judged like any other; the
                # output limit bounds what can be read.
                os.set_blocking(proc.stdout.fileno(), False)
                while closed_at is None:
                    try:
                        chunk = os.read(proc.stdout.fileno(), 65536)
                    except BlockingIOError:
                        return b"", "timeout", time.monotonic()
                    if not chunk:
                        closed_at = time.monotonic()
                        selector.unregister(proc.stdout)
                        break
                    size += len(chunk)
                    if size > OUTPUT_LIMIT:
                        return b"", "output limit", time.monotonic()
                    chunks.append(chunk)
                continue
            # An event still pending is observed again: past the deadline, that shows it late.
            problem = resources.check()
            if problem:
                return b"", problem, time.monotonic()
            left = deadline - time.monotonic()
            if (
                not selector.get_map()
            ):  # output closed and input done: wait for the exit in short polls
                time.sleep(max(0.0, min(POLL_SEC, left)))
                continue
            wait = max(0.0, min(left, SCAN_SEC if closed_at is None else POLL_SEC))
            entered = time.monotonic()
            events = selector.select(wait)
            if closed_at is None and not any(
                key.fileobj is proc.stdout for key, _ in events
            ):
                # Neither data nor the end of output: at the start of the wait, and, where the wait ran its course
                # (nothing was ready), at its end, when the selector last looked.
                open_at = entered + (wait if not events else 0.0)
            events.sort(key=lambda event: event[0].fileobj is proc.stdin)
            for key, _ in events:
                if key.fileobj is proc.stdin:
                    try:
                        pending = pending[
                            os.write(proc.stdin.fileno(), pending[:65536]) :
                        ]
                    except BlockingIOError:
                        continue
                    except OSError:  # the program closed its input
                        pending = pending[:0]
                    if not pending:
                        selector.unregister(proc.stdin)
                        proc.stdin.close()
                    continue
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    closed_at = time.monotonic()
                    selector.unregister(proc.stdout)
                    continue
                size += len(chunk)
                if size > OUTPUT_LIMIT:
                    return b"", "output limit", time.monotonic()
                chunks.append(chunk)


def scan_report(stream, limit: int = REPORT_LIMIT) -> str | None:
    """The report (as report() gives it) of everything left in `stream`, read a line at a time and at
    most 1 MB at a time, so that no more than that and the report itself is held at once; None where
    the report's lines pass `limit` bytes."""
    kept, size = [], 0
    while line := stream.readline(1 << 20):
        report_line = line.startswith(REPORT_PREFIX)
        while not line.endswith(b"\n"):  # the rest of a line longer than one read
            more = stream.readline(1 << 20)
            if not more:
                break
            line = line + more if report_line else more
            if report_line and len(line) > limit:
                return None
        if report_line:
            size += len(line)
            if size > limit:
                return None
            kept.append(line)
    return b"".join(kept).decode(*ENCODING)


def stop(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


def launch_ready(descriptor: int, deadline: float) -> bool:
    """Wait for the launcher's readiness byte within the setup allowance.

    Called by run_case before releasing a program. The launcher must still wait
    on its release pipe after writing this byte; receipt alone starts no work.

    Args:
        descriptor: Read end of the readiness pipe, owned and closed by run_case.
        deadline: Last allowed monotonic timestamp for setup, in seconds.

    Returns:
        Whether the expected byte arrived by the deadline. EOF, an unreadable
        pipe, or the setup deadline leaves the program unstarted.
    """
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(descriptor, selectors.EVENT_READ)
            left = deadline - time.monotonic()
            return (
                left > 0
                and bool(selector.select(left))
                and os.read(descriptor, 1) == LAUNCHED
                and time.monotonic() <= deadline
            )
    except OSError:
        return False


def run_case(
    program: list[str],
    case: dict,
    prefix: list[str] | None = None,
    owner: tuple[int, int] | None = None,
    keep_stderr: bool = False,
    env: dict | None = None,
    preexec=None,
    quiesce=None,
) -> dict:
    """Run one case: its exit code, its standard output as bytes, how long it took and the CPU time
    it used, with `keep_stderr` the first 64 KB of its standard error, and for a case run with
    REPORT_OPTION its report (scan_report: the whole of standard error read). `env` adds environment
    variables and `preexec` replaces `limit` in the child; `quiesce`, where given, ends every process
    of the run's user before a read-only case's files are read back. A case that cannot be set up or started,
    runs past CASE_SEC, prints more than OUTPUT_LIMIT bytes, has a report of more than REPORT_LIMIT
    bytes, passes a limit of `over_limit`, or ends with the kernel's high-water mark of its own process's
    memory past MEMORY_LIMIT (`reaped`) has no exit code and an "error" instead. "setup" marks an
    error of the runner's own, which says nothing of the program: its workspace could not be made
    or, for a read-only command, read before or after the run; or, started through `prefix`, the
    prefix itself could not be started, or ended without starting the program. Every run uses the
    same launcher (LAUNCH): after any prefix succeeds it reports readiness and waits for release.
    Launcher setup has SETUP_SEC seconds of its own. The program's CASE_SEC allowance starts immediately
    before the parent releases the launcher, and excludes the preceding setup. No readiness byte,
    or a failed release, means the program never started and is the runner's failure. Successful
    completion requires output closure and process exit by that deadline, inclusive; each is decided
    from the runner's own observations of it (event_outcome), never from a resource sample, which runs on a
    thread of its own (ResourceWatch). An event first seen past the deadline that was last seen
    pending before it (UNCERTAIN), and a resource sample that could not be completed, are also the
    runner's own failures, marked "setup". The returned seconds stop at completion or a limit, before
    cleanup and the final file and report checks."""
    try:
        prepare(case, owner)
    except OSError as exc:
        return {
            "exit": None,
            "stdout": None,
            "error": f"workspace: {type(exc).__name__}",
            "setup": True,
            "seconds": 0.0,
            "cpu": 0.0,
        }
    reported = REPORT_OPTION in case["argv"]
    files_before = snapshot(WORKSPACE) if read_only(case) else None
    if (
        read_only(case) and files_before is None
    ):  # the runner's own read, before anything ran
        return {
            "exit": None,
            "stdout": None,
            "error": "workspace: its files could not be read before the run",
            "setup": True,
            "seconds": 0.0,
            "cpu": 0.0,
        }
    errors = tempfile.TemporaryFile() if keep_stderr or reported else None  # noqa: SIM115 - The stream stays open for the owning process.
    ready, release = os.pipe(), os.pipe()
    command = [
        *(prefix or []),
        *LAUNCH,
        LAUNCH_SCRIPT.format(ready=ready[1], release=release[0]),
        "goose",
        *program,
        *case["argv"],
    ]
    free = disk_free()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            command,
            cwd=WORKSPACE,
            env=dict(ENV, HOME=str(HOME), TMPDIR=str(TEMP), **(env or {})),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors or subprocess.DEVNULL,
            start_new_session=True,
            preexec_fn=preexec or limit,  # noqa: PLW1509 - Install child limits before the command starts.
            pass_fds=(ready[1], release[0]),
        )
    except (OSError, subprocess.SubprocessError):
        if errors:
            errors.close()
        for descriptor in (*ready, *release):
            os.close(descriptor)
        return {
            "exit": None,
            "stdout": None,
            "error": "could not start",
            "setup": True,
            "seconds": 0.0,
            "cpu": 0.0,
        }
    os.close(ready[1])
    os.close(release[0])
    launched, out, problem = False, b"", None
    completed = resources = None
    observed = True  # whether the run's resource use could be sampled throughout
    try:
        if launch_ready(ready[0], started + SETUP_SEC):
            started = time.monotonic()
            try:
                launched = os.write(release[1], b"G") == 1
            except OSError:
                launched = False
        if launched:
            deadline = started + CASE_SEC
            resources = ResourceWatch(proc.pid, owner[0] if owner else None, free)
            try:
                out, problem, completed = read_output(
                    proc, (case["stdin"] or "").encode("utf-8"), deadline, resources
                )
            except OSError:
                observed = False
    finally:
        os.close(ready[0])
        os.close(release[1])
        if completed is None or problem is not None or proc.returncode is None:
            stop(proc)
        if resources is not None:
            resources.close()
        for stream in (proc.stdin, proc.stdout):
            if not stream.closed:
                stream.close()
    if resources is not None and observed:
        try:  # a limit the last sample showed after the runner's last look still counts
            problem = problem or resources.check()
        except OSError:
            observed = False
    if (
        problem is None and getattr(proc, "memory_peak", 0) > MEMORY_LIMIT
    ):  # the kernel's high-water mark of the run's own process, read at its exit
        problem = "memory limit"
    if not observed:
        problem = "resources: a sample of the run's memory, disk or files failed"
    elif launched and problem is None:
        # what the run leaves behind, once it has ended, holds to the limits too
        problem = final_footprint(free)
    seconds = round(
        (completed if completed is not None else time.monotonic()) - started, 4
    )
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = round(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, 4)
    if not launched:
        if errors:
            errors.close()
        return {
            "exit": None,
            "stdout": None,
            "error": f"launcher: the prefix did not start the program (status {proc.returncode})",
            "setup": True,
            "seconds": seconds,
            "cpu": cpu,
        }
    stderr, found = b"", None
    if errors:
        errors.seek(0)
        stderr = errors.read(OUTPUT_LIMIT if reported else 1 << 16)
        if reported and problem is None:
            errors.seek(0)
            found = scan_report(errors)
            if found is None:
                problem = "report limit"
        errors.close()
    if problem:
        return {
            "exit": None,
            "stdout": None,
            "error": problem,
            "setup": problem == UNCERTAIN or not observed,
            "seconds": seconds,
            "cpu": cpu,
            "stderr": stderr,
        }
    done = {
        "exit": proc.returncode,
        "stdout": out,
        "seconds": seconds,
        "cpu": cpu,
        "stderr": stderr,
    }
    if reported:
        done["report"] = found
    if read_only(case):
        # Nothing of the run may still be at work while its files are read back: `quiesce` ends every
        # process of the run's user; without it, the run's process group is ended.
        if quiesce is not None:
            quiesce()
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        files_after = snapshot(WORKSPACE, against=files_before)
        if (
            files_after is None
        ):  # the runner's own read failed: nothing was seen to change
            return dict(
                done,
                exit=None,
                stdout=None,
                error="workspace: its files could not be read back after the run",
                setup=True,
            )
        done["files_changed"] = files_after != files_before
    return done


def report(stderr: bytes | None) -> str:
    """The report lines of a standard error (those starting with REPORT_PREFIX), as text, each with
    the terminator it was printed with: lines end at LF only, and a last line printed without one
    stays without one, so a report must match the expected one byte for byte."""
    parts = (stderr or b"").split(b"\n")
    lines = [part + b"\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
    return b"".join(line for line in lines if line.startswith(REPORT_PREFIX)).decode(
        *ENCODING
    )


def report_of(got: dict) -> str:
    """A run's report: the one run_case took from the whole of standard error, else the report of
    the standard error kept."""
    return got["report"] if got.get("report") is not None else report(got.get("stderr"))


def matches(got: dict, want: dict) -> bool:
    """A run printed the expected answer: the same exit code and the same bytes on standard output,
    where the answer has a report, the same report, and for a read-only command, its files as they
    were."""
    return (
        got["exit"] is not None
        and got["exit"] == want["exit"]
        and got["stdout"] == want["stdout"].encode(*ENCODING)
        and ("report" not in want or report_of(got) == want["report"])
        and not got.get("files_changed")
    )


def main() -> None:
    """Compare a program with the expected outputs of every case, or list what deployment changes
    in a directory's permissions."""
    if len(sys.argv) == 3 and sys.argv[1] == "modes":
        for path, mode, deployed in mode_changes(Path(sys.argv[2])):
            print(f"{path}: {mode:04o} -> {deployed:04o}")
        return
    if len(sys.argv) < 5 or sys.argv[1] != "check":
        raise SystemExit(__doc__)
    program, cases_path, expected_path = sys.argv[2:5]
    cases = json.loads(Path(cases_path).read_text(encoding="utf-8"))["cases"]
    expected = json.loads(Path(expected_path).read_text(encoding="utf-8"))
    passed = 0
    for case in cases:
        got, want = run_case([program], case), expected[case["id"]]
        ok = matches(got, want)
        passed += ok
        if not ok and "-v" in sys.argv:
            print(
                f"FAIL {case['id']}: goose {' '.join(case['argv'])} (exit {got['exit']}, expected {want['exit']})"
            )
    clear_workspace()
    print(f"{passed} of {len(cases)} cases pass")


if __name__ == "__main__":
    main()
