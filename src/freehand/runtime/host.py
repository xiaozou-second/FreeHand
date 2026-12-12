"""What a host makes different about running a command: the shell, stopping a process tree, and file locks.

The runtime is copied into benchmark containers that have a system python3 and nothing else, so this is standard
library only and must import on Python 3.9.
"""
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import IO, Any

WINDOWS = os.name == "nt"

# Git for Windows installs bash outside PATH when only the cmd wrapper (git.exe) is used.
_GIT_BASH = (r"%ProgramFiles%\Git\bin\bash.exe", r"%ProgramFiles%\Git\usr\bin\bash.exe",
             r"%ProgramFiles(x86)%\Git\bin\bash.exe", r"%LocalAppData%\Programs\Git\bin\bash.exe")
# WSL's launcher sits in System32: it is a bash, but in another file system, where a Windows workdir does not exist.
_WSL_LAUNCHERS = ("\\windows\\system32\\bash.exe", "\\windows\\sysnative\\bash.exe")


def find_bash() -> str | None:
    """The bash that runs the model's commands, or None when this host has no POSIX shell."""
    found = shutil.which("bash")
    if found and not (WINDOWS and found.lower().endswith(_WSL_LAUNCHERS)):
        return found
    if WINDOWS:
        for pattern in _GIT_BASH:
            path = os.path.expandvars(pattern)
            if "%" not in path and Path(path).is_file():
                return path
    return shutil.which("sh")


def shell_path(path: Path | str) -> str:
    """*path* as the shell reads it: on Windows bash gets C:/dir/file, a path with backslashes loses them."""
    text = str(path)
    return text.replace("\\", "/") if WINDOWS else text


def shell_argv(command: str) -> list[str]:
    """The argv of a command as the bash tool describes it. `-l` keeps the profile a person's shell would load."""
    return [find_bash() or "bash", "-lc", command]


def new_group() -> dict[str, Any]:
    """Popen kwargs that put a command in a group of its own, so that stopping it stops what it started."""
    if WINDOWS:
        # A new process group also keeps the console's own Ctrl-C from reaching the command: the harness stops it.
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def detach() -> dict[str, Any]:
    """Popen kwargs for a process that outlives the one that started it: its own session on POSIX, no console on
    Windows (closing the console, or Ctrl-C in it, ends every process still attached to it)."""
    if WINDOWS:
        return {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _console_break(pid: int) -> bool:
    """CTRL_BREAK_EVENT to a process group: the closest thing a Windows console process has to SIGTERM."""
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)      # type: ignore[attr-defined]
        return bool(kernel32.GenerateConsoleCtrlEvent(1, pid))        # 1 = CTRL_BREAK_EVENT
    except Exception:  # noqa: BLE001  (no console attached, no such group: the caller force-kills instead)
        return False


def kill_tree(proc: subprocess.Popen, graceful: bool = False) -> None:
    """Stop *proc* and everything it started; *graceful* asks it to exit first where the host can ask."""
    if proc.poll() is not None:
        return
    if not WINDOWS:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGTERM if graceful else signal.SIGKILL)
        return
    if graceful and _console_break(proc.pid):
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def write_text(path: Path, text: str) -> None:
    """Text Freehand writes as LF whatever the host: what the model reads back through bash is then the same
    everywhere, and a line ending is not something the transcript should pick up from the machine."""
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def lock(stream: IO[Any], exclusive: bool = True, blocking: bool = True) -> bool:
    """A cross-process lock on an open file. Windows byte-range locks are exclusive only, so *exclusive* is
    ignored there; False means the lock is held elsewhere and *blocking* is off."""
    if WINDOWS:
        import msvcrt
        while True:
            try:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                if not blocking:
                    return False
                time.sleep(0.05)
    import fcntl
    while True:
        try:
            fcntl.flock(stream, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | (0 if blocking else fcntl.LOCK_NB))
            return True
        except OSError:
            if not blocking:
                return False
            time.sleep(0.05)


def unlock(stream: IO[Any]) -> None:
    """Release a lock taken by lock(); a stream closed first has already released it."""
    if WINDOWS:
        import msvcrt
        with contextlib.suppress(OSError, ValueError):
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl
    with contextlib.suppress(OSError, ValueError):
        fcntl.flock(stream, fcntl.LOCK_UN)


def locked(path: Path) -> bool:
    """Whether another Freehand process holds *path* (best effort: a host without locks says no)."""
    try:
        with path.open("r") as stream:
            if not lock(stream, blocking=False):
                return True
            unlock(stream)
    except (ImportError, OSError, ValueError):
        return False
    return False


if __name__ == "__main__":                                   # `python host.py`: what this host offers
    print(f"host: {sys.platform}")
    print(f"bash: {find_bash() or 'not found'}")
    print(f"locks: {'msvcrt' if WINDOWS else 'flock'}")
