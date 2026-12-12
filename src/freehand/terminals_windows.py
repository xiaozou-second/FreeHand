"""A terminal on Windows through ConPTY, the console host Windows Terminal itself puts behind a window.

Win32 has no pty: a pseudo console is a console host (conhost) of its own, reached through two pipes, with the
client process attached to it by a process attribute. The commands run in the bash the model's commands use.
"""
from __future__ import annotations

import codecs
import ctypes
import msvcrt
import os
import threading
import time
import uuid
from ctypes import wintypes
from pathlib import Path
from typing import Any

from freehand.runtime import host

# From winbase.h: ProcThreadAttributeValue(22, FALSE, TRUE, FALSE) - the pseudoconsole is an input attribute.
PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
STARTF_USESTDHANDLES = 0x00000100
STILL_ACTIVE = 259


class _COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]


class _STARTUPINFO(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class _STARTUPINFOEX(ctypes.Structure):
    _fields_ = [("StartupInfo", _STARTUPINFO), ("lpAttributeList", ctypes.c_void_p)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("dwProcessId", wintypes.DWORD),
                ("dwThreadId", wintypes.DWORD)]


def _api() -> Any:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
                                    ctypes.POINTER(_SECURITY_ATTRIBUTES), wintypes.DWORD]
    kernel32.CreatePipe.restype = wintypes.BOOL
    kernel32.CreatePseudoConsole.argtypes = [_COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.HANDLE)]
    kernel32.CreatePseudoConsole.restype = ctypes.c_long
    kernel32.ResizePseudoConsole.argtypes = [wintypes.HANDLE, _COORD]
    kernel32.ResizePseudoConsole.restype = ctypes.c_long
    kernel32.ClosePseudoConsole.argtypes = [wintypes.HANDLE]
    kernel32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                           ctypes.POINTER(ctypes.c_size_t)]
    kernel32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                                   ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    kernel32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                                        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                                        ctypes.c_void_p, ctypes.POINTER(_PROCESS_INFORMATION)]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


class _Process:
    """What the rest of Freehand asks a terminal's process: whether it still runs, and its exit code."""

    def __init__(self, terminal: "ConPTYTerminal") -> None:
        self._terminal = terminal

    def poll(self) -> int | None:
        return self._terminal.exit_code()


class ConPTYTerminal:
    """The workbench's terminal on Windows: a pseudo console running bash, with the same interface as the pty one."""

    def __init__(self, cwd: Path, owner: str) -> None:
        self.id, self.owner, self.cwd, self.name = uuid.uuid4().hex, owner, str(cwd), ""
        self.lock = threading.Lock()
        self.output, self.offset = "", 0
        self.started = time.time()
        self.closed = threading.Event()
        self._exit_code: int | None = None
        self.process = _Process(self)                 # the attribute a pty Terminal has
        try:
            self._start(cwd)
        except OSError as exc:
            raise ValueError(f"The terminal could not start: {exc}") from None
        self._thread = threading.Thread(target=self._read, daemon=True, name="freehand-terminal")
        self._thread.start()

    def _start(self, cwd: Path) -> None:
        k32 = _api()
        attributes = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, True)
        pty_in, self._in, self._out, pty_out = (wintypes.HANDLE() for _ in range(4))
        if not (k32.CreatePipe(ctypes.byref(pty_in), ctypes.byref(self._in), ctypes.byref(attributes), 0)
                and k32.CreatePipe(ctypes.byref(self._out), ctypes.byref(pty_out), ctypes.byref(attributes), 0)):
            raise OSError(ctypes.get_last_error(), "the console pipes could not be made")
        self._pc = wintypes.HANDLE()
        try:
            created = k32.CreatePseudoConsole(_COORD(100, 30), pty_in, pty_out, 0, ctypes.byref(self._pc))
            if created != 0:
                raise OSError(created & 0xFFFF, "the pseudo console could not be made")
            size = ctypes.c_size_t()
            k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
            list_buffer = ctypes.create_string_buffer(size.value)
            if not k32.InitializeProcThreadAttributeList(list_buffer, 1, 0, ctypes.byref(size)):
                raise OSError(ctypes.get_last_error(), "the process attributes could not be made")
            if not k32.UpdateProcThreadAttribute(list_buffer, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                                                 ctypes.c_void_p(self._pc.value), ctypes.sizeof(ctypes.c_void_p),
                                                 None, None):
                raise OSError(ctypes.get_last_error(), "the process attribute could not be set")
            info = _STARTUPINFOEX()
            info.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEX)
            # The console gives the client its stdin, stdout and stderr: inherited ones would take precedence and
            # the console's output would never reach the pipe (what a screenshot of a blank terminal is).
            info.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            info.StartupInfo.hStdInput = info.StartupInfo.hStdOutput = info.StartupInfo.hStdError = None
            info.lpAttributeList = ctypes.addressof(list_buffer)
            shell = host.find_bash() or "cmd.exe"
            command = ctypes.create_unicode_buffer(f'"{shell}" -l')
            self._process = _PROCESS_INFORMATION()
            if not k32.CreateProcessW(None, ctypes.cast(command, wintypes.LPWSTR), None, None, False,
                                      EXTENDED_STARTUPINFO_PRESENT, None, str(cwd),
                                      ctypes.byref(info), ctypes.byref(self._process)):
                raise OSError(ctypes.get_last_error(), "the shell could not start")
            k32.CloseHandle(self._process.hThread)
        finally:
            for handle in (pty_in, pty_out):
                if handle:
                    k32.CloseHandle(handle)
        self.fd = msvcrt.open_osfhandle(self._out.value, os.O_RDONLY | os.O_BINARY)
        self.input_fd = msvcrt.open_osfhandle(self._in.value, os.O_WRONLY | os.O_BINARY)
        os.set_blocking(self.fd, False)
        os.set_blocking(self.input_fd, False)

    def _read(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        try:
            while not self.closed.is_set():
                try:
                    data = os.read(self.fd, 16384)
                except BlockingIOError:
                    time.sleep(0.02)
                    continue
                except OSError:                      # the console closed under us
                    break
                if not data:
                    break
                with self.lock:
                    self.output += decoder.decode(data)
                    cut = max(0, len(self.output) - 1_000_000)
                    self.output = self.output[cut:]
                    self.offset += cut
        finally:
            try:
                os.close(self.fd)
            except OSError:
                pass

    def exit_code(self) -> int | None:
        if not self._process.hProcess:
            return self._exit_code
        code = wintypes.DWORD()
        if not _api().GetExitCodeProcess(self._process.hProcess, ctypes.byref(code)):
            return None
        return None if code.value == STILL_ACTIVE else int(code.value)

    def read(self, after: int = 0) -> dict[str, Any]:
        with self.lock:
            return {"id": self.id, "cwd": self.cwd, "owner": self.owner, "started": self.started, "name": self.name,
                    "output": self.output[max(0, after - self.offset):], "reset": after < self.offset,
                    "cursor": self.offset + len(self.output), "exit": self.exit_code()}

    def write(self, text: str) -> None:
        if self.exit_code() is not None:
            raise ValueError("This terminal has exited. Start a new terminal.")
        data = text.encode()
        if len(data) > 65536:
            raise ValueError("Terminal input is limited to 64 KB.")
        deadline = time.monotonic() + 2
        while data:
            if time.monotonic() >= deadline:
                raise ValueError("Terminal input is blocked; only part of the paste may have been accepted.")
            try:
                data = data[os.write(self.input_fd, data):]
            except BlockingIOError:
                time.sleep(0.02)
            except OSError:
                raise ValueError("This terminal has closed.") from None

    def resize(self, rows: int, cols: int) -> None:
        if self.exit_code() is None and self._pc.value:
            _api().ResizePseudoConsole(self._pc, _COORD(max(10, min(cols, 500)), max(2, min(rows, 200))))

    def close(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        k32 = _api()
        if self.exit_code() is None:
            k32.ClosePseudoConsole(self._pc)         # the console host asks its client to exit
            if k32.WaitForSingleObject(self._process.hProcess, 2000) != 0:
                k32.TerminateProcess(self._process.hProcess, 1)
                k32.WaitForSingleObject(self._process.hProcess, 2000)
        else:
            k32.ClosePseudoConsole(self._pc)         # the client is gone; the console host goes with it
        self._pc = wintypes.HANDLE()
        self._exit_code = self.exit_code()
        if self._process.hProcess:
            k32.CloseHandle(self._process.hProcess)
            self._process.hProcess = None
        for fd in (self.input_fd,):
            try:
                os.close(fd)
            except OSError:
                pass
        self._thread.join(2)
