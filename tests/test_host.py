"""What a host makes different: the shell, a command's process tree, file locks, and LF text."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from freehand.runtime import host


def test_shell_path_is_one_the_shell_reads():
    assert host.shell_path("/tmp/a b/c.txt") == "/tmp/a b/c.txt"
    if os.name == "nt":
        assert host.shell_path(Path(r"C:\Users\me\a b\x.txt")) == "C:/Users/me/a b/x.txt"
        assert "\\" not in host.shell_path(Path(r"C:\Users\me"))
    else:
        assert host.shell_path(Path(r"C:\Users\me")) == r"C:\Users\me"


def test_write_text_is_lf_whatever_the_host(tmp_path):
    path = tmp_path / "a.md"
    host.write_text(path, "one\ntwo\n")
    assert path.read_bytes() == b"one\ntwo\n"


def test_find_bash_is_a_shell_that_runs_a_command():
    bash = host.find_bash()
    assert bash, "every host Freehand runs on has a POSIX shell"
    assert Path(bash).name.lower().startswith(("bash", "sh"))
    out = subprocess.run(host.shell_argv("echo $((6 * 7))"), capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and out.stdout.strip() == "42"


@pytest.mark.skipif(os.name != "nt", reason="the fallback is for a Windows install whose bash is off PATH")
def test_find_bash_falls_back_to_the_git_install_folder(tmp_path, monkeypatch):
    fake = tmp_path / "Git" / "bin"
    fake.mkdir(parents=True)
    (fake / "bash.exe").write_bytes(b"")                 # a file where the installer would have put it
    monkeypatch.setattr(host.shutil, "which", lambda name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    assert host.find_bash() == str(fake / "bash.exe")


def test_a_command_is_stopped_with_what_it_started(tmp_path):
    """The bash tool's timeout and Ctrl-C path: the command and its children are gone, not just the parent."""
    marker = tmp_path / "still-running"
    command = f"bash -c 'while true; do touch {host.shell_path(marker)}; sleep 0.1; done'"
    proc = subprocess.Popen(host.shell_argv(command), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            **host.new_group())
    try:
        end = time.time() + 20
        while not marker.exists() and time.time() < end:
            time.sleep(0.05)
        assert marker.exists(), "the command did not start"
        host.kill_tree(proc, graceful=True)
        proc.wait(10)
    finally:
        host.kill_tree(proc)
        if proc.poll() is None:
            proc.kill()
    marker.unlink(missing_ok=True)
    time.sleep(0.6)                                       # a child of the command would touch it again
    assert not marker.exists()


def test_a_lock_is_held_across_processes(tmp_path):
    path = tmp_path / "session.lock"
    path.touch()
    holder = subprocess.Popen([sys.executable, "-c",
                               "import sys, time\n"
                               "from pathlib import Path\n"
                               f"sys.path.insert(0, {str(Path(host.__file__).parent)!r})\n"
                               "from host import lock\n"
                               f"f = open({str(path)!r}, 'a+')\n"
                               "print('held' if lock(f, blocking=False) else 'busy', flush=True)\n"
                               "time.sleep(30)\n"], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        with open(path, "a+") as f:
            assert host.lock(f, blocking=False) is False        # the other process holds it
        holder.kill()
        holder.wait(10)
        end = time.time() + 5                                  # a killed process lets go as it is torn down
        while True:
            with open(path, "a+") as f:
                free = host.lock(f, blocking=False)
                if free:
                    host.unlock(f)
            if free or time.time() > end:
                break
            time.sleep(0.05)
        assert free                                           # released with the process
    finally:
        if holder.poll() is None:
            holder.kill()


def test_a_second_handle_in_the_same_process_waits_too(tmp_path):
    """A lock belongs to the open file, not the process: two turns in one process cannot hold the same one."""
    path = tmp_path / "config.lock"
    path.touch()
    with open(path, "a+") as one:
        assert host.lock(one, blocking=False) is True
        with open(path, "a+") as two:
            assert host.lock(two, blocking=False) is False
        host.unlock(one)
        with open(path, "a+") as three:
            assert host.lock(three, blocking=False) is True
            host.unlock(three)


def test_locked_reports_another_process_only(tmp_path):
    path = tmp_path / "session.lock"
    path.touch()
    assert host.locked(path) is False
    held = threading.Event()
    release = threading.Event()

    def hold():
        with open(path, "a+") as f:
            host.lock(f)
            held.set()
            release.wait(10)
            host.unlock(f)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    try:
        held.wait(10)
        assert host.locked(path) is True
    finally:
        release.set()
        thread.join(10)
    assert host.locked(path) is False


def test_detach_is_a_session_of_its_own_or_a_process_without_a_console():
    """What the background server outlives the app with; a Windows console is only reachable from outside."""
    if os.name == "nt":
        assert host.detach() == {"creationflags": subprocess.DETACHED_PROCESS
                                                | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        assert host.detach() == {"start_new_session": True}


@pytest.mark.skipif(os.name == "nt", reason="a session of its own is what POSIX has")
def test_a_detached_process_has_a_session_of_its_own():
    proc = subprocess.run([sys.executable, "-c", "import os; print(os.getsid(0))"], capture_output=True,
                          text=True, timeout=60, **host.detach())
    assert int(proc.stdout) != os.getsid(0)
