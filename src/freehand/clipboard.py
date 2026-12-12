"""The clipboard on Windows: what Win32 offers, and the DIB a program puts there as PNG.

macOS and Linux are reached through a program that already exists (osascript, wl-paste, xclip, pbcopy, wl-copy); on
Windows there is none, and starting PowerShell for it costs more than the calls below. Nothing here runs on another
host: every function answers as it would if the clipboard were empty.
"""
from __future__ import annotations

import os
import struct
import zlib

WINDOWS = os.name == "nt"

CF_DIB = 8
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def _api():
    import ctypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.restype = ctypes.c_bool
    user32.CloseClipboard.restype = ctypes.c_bool
    user32.EmptyClipboard.restype = ctypes.c_bool
    user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
    user32.IsClipboardFormatAvailable.restype = ctypes.c_bool
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool
    kernel32.GlobalSize.argtypes = [ctypes.c_void_p]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p
    return user32, kernel32


def copy_text(text: str) -> bool:
    """Put *text* on the clipboard; False where this host has none, or another program holds it."""
    if not WINDOWS:
        return False
    import ctypes
    user32, kernel32 = _api()
    data = text.encode("utf-16-le") + b"\x00\x00"
    if not user32.OpenClipboard(None):
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return False
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            kernel32.GlobalFree(handle)
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
            return False
        return True                           # the clipboard owns the memory now
    finally:
        user32.CloseClipboard()


def image() -> bytes | None:
    """The bitmap on the clipboard as PNG, or None (no bitmap, or one in a layout this does not read)."""
    if not WINDOWS:
        return None
    user32, kernel32 = _api()
    if not user32.IsClipboardFormatAvailable(CF_DIB) or not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(CF_DIB)
        ptr = kernel32.GlobalLock(handle) if handle else None
        if not ptr:
            return None
        try:
            import ctypes
            data = ctypes.string_at(ptr, kernel32.GlobalSize(handle))
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()
    return dib_to_png(data)


def dib_to_png(dib: bytes) -> bytes | None:
    """A clipboard DIB as PNG: bottom-up 24- or 32-bit pixels, the layouts a screenshot leaves behind."""
    if len(dib) < 40:
        return None
    size, width, height, _planes, bits, compression = struct.unpack_from("<IiiHHI", dib, 0)
    if size < 40 or width <= 0 or height == 0 or bits not in (24, 32) or compression not in (0, 3):
        return None
    offset, masks = size, None
    if compression == 3:                      # BI_BITFIELDS: the three channel masks follow the header
        if len(dib) < size + 12:
            return None
        masks = struct.unpack_from("<III", dib, offset)
        offset += 12
        if masks != (0x00FF0000, 0x0000FF00, 0x000000FF):
            return None
    top_down, height = height < 0, abs(height)
    step = bits // 8
    stride = ((width * bits + 31) // 32) * 4
    if len(dib) < offset + stride * height:
        return None
    rows = bytearray()
    for y in range(height):
        start = offset + (y if top_down else height - 1 - y) * stride
        line = bytearray(b"\x00")
        for x in range(width):
            b, g, r = dib[start + x * step:start + x * step + 3]
            line += bytes((r, g, b, 255))     # a screenshot's alpha is 0: what was pasted is opaque
        rows += line
    return _png(width, height, rows)


def _png(width: int, height: int, rows: bytes) -> bytes:
    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
            + chunk(b"IEND", b""))
