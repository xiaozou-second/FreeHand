"""The Windows clipboard: text out, and the bitmap a screenshot leaves there, as PNG. No image library is used."""
from __future__ import annotations

import os
import struct
import zlib

import pytest

from freehand import clipboard


def png_pixels(png: bytes) -> tuple[int, int, list[bytes]]:
    """Width, height and the RGBA rows of a PNG this module wrote (one filter byte per row, filter 0)."""
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width = height = 0
    compressed = b""
    at = 8
    while at < len(png):
        size = int.from_bytes(png[at:at + 4], "big")
        kind, payload = png[at + 4:at + 8], png[at + 8:at + 8 + size]
        assert int.from_bytes(png[at + 8 + size:at + 12 + size], "big") == zlib.crc32(kind + payload)
        if kind == b"IHDR":
            width, height = int.from_bytes(payload[:4], "big"), int.from_bytes(payload[4:8], "big")
        elif kind == b"IDAT":
            compressed += payload
        at += 12 + size
    raw = zlib.decompress(compressed)
    step = width * 4 + 1
    return width, height, [raw[y * step + 1:(y + 1) * step] for y in range(height)]


def dib(rows: list[bytes], width: int, height: int, bits: int = 24, *, top_down=False, compression=0,
        masks: bytes = b"") -> bytes:
    """A BITMAPINFOHEADER and its pixels, as the clipboard holds them: rows padded to four bytes, bottom-up unless
    *top_down*."""
    stride = ((width * bits + 31) // 32) * 4
    header = struct.pack("<IiiHHIIiiII", 40, width, -height if top_down else height, 1, bits, compression,
                         stride * height, 0, 0, 0, 0)
    body = b"".join(row + b"\x00" * (stride - len(row))
                    for row in (rows if top_down else list(reversed(rows))))
    return header + masks + body


def test_a_screenshot_becomes_a_png_of_the_same_pixels():
    red, green = bytes((0, 0, 255)), bytes((0, 255, 0))          # 24-bit pixels are BGR
    png = clipboard.dib_to_png(dib([red + green, green + red], 2, 2))
    width, height, rows = png_pixels(png)
    assert (width, height) == (2, 2)
    assert rows == [bytes((255, 0, 0, 255, 0, 255, 0, 255)),          # bottom-up: the DIB's last row comes first
                    bytes((0, 255, 0, 255, 255, 0, 0, 255))]


def test_a_top_down_32_bit_bitmap_keeps_its_rows_and_is_opaque():
    # a screenshot leaves alpha at 0; what was pasted must not become fully transparent
    top = bytes((255, 0, 0, 0)) + bytes((0, 0, 255, 0))             # BGRA: blue, then red
    width, height, rows = png_pixels(clipboard.dib_to_png(
        dib([top], 2, 1, bits=32, top_down=True, compression=3, masks=struct.pack("<III", 0xFF0000, 0xFF00, 0xFF))))
    assert (width, height) == (2, 1)
    assert rows == [bytes((0, 0, 255, 255, 255, 0, 0, 255))]


@pytest.mark.parametrize("data", [
    b"",                                                          # nothing
    b"\x28" + b"\x00" * 20,                                       # truncated header
    dib([bytes(54)], 1, 1, bits=8),                               # a palette layout: not a screenshot
    dib([bytes(6)], 1, 1)[:42],                                   # fewer pixels than the header promises
    dib([bytes(6)], 1, 1, compression=4),                         # BI_JPEG
])
def test_a_layout_this_does_not_read_is_no_image(data):
    assert clipboard.dib_to_png(data) is None


@pytest.mark.skipif(os.name != "nt", reason="Win32 owns the clipboard on Windows")
def test_text_put_on_the_windows_clipboard_is_the_text_read_back():
    import ctypes
    if not clipboard.copy_text("Freehand ✓ 中文"):
        pytest.skip("this session has no clipboard to open")
    user32, kernel32 = clipboard._api()
    assert user32.OpenClipboard(None)
    try:
        handle = user32.GetClipboardData(clipboard.CF_UNICODETEXT)
        assert handle
        pointer = kernel32.GlobalLock(handle)
        try:
            assert ctypes.wstring_at(pointer) == "Freehand ✓ 中文"
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def put_dib(source: bytes) -> None:
    """Put *source* on the clipboard as a bitmap; skips the test where this session has no clipboard."""
    import ctypes
    user32, kernel32 = clipboard._api()
    if not user32.OpenClipboard(None):
        pytest.skip("this session has no clipboard to open")
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(clipboard.GMEM_MOVEABLE, len(source))
        assert handle, "clipboard memory"
        pointer = kernel32.GlobalLock(handle)
        assert pointer
        try:
            ctypes.memmove(pointer, source, len(source))
        finally:
            kernel32.GlobalUnlock(handle)
        assert user32.SetClipboardData(clipboard.CF_DIB, handle)
    finally:
        user32.CloseClipboard()


@pytest.mark.skipif(os.name != "nt", reason="Win32 owns the clipboard on Windows")
def test_the_bitmap_on_the_windows_clipboard_is_read_as_png():
    source = dib([bytes((0, 0, 255)) + bytes((0, 255, 0))], 2, 1)
    put_dib(source)
    assert clipboard.image() == clipboard.dib_to_png(source)
    from freehand import inputs                    # the interface's own paste path, whatever host it thinks it is on
    assert inputs.clipboard_image() == clipboard.dib_to_png(source)


@pytest.mark.skipif(os.name != "nt", reason="Win32 owns the clipboard on Windows")
def test_the_terminals_copy_puts_the_text_on_the_clipboard():
    import ctypes
    from freehand import tui

    class Output:
        raw: list[str] = []

        def write_raw(self, text: str) -> None:
            self.raw.append(text)

        def flush(self) -> None:
            pass

    out = Output()
    tui.copy_to_clipboard("copied ✓", out)
    if out.raw:                                    # no clipboard to open: the terminal itself was asked
        pytest.skip("this session has no clipboard to open")
    user32, kernel32 = clipboard._api()
    assert user32.OpenClipboard(None)
    try:
        pointer = kernel32.GlobalLock(user32.GetClipboardData(clipboard.CF_UNICODETEXT))
        try:
            assert ctypes.wstring_at(pointer) == "copied ✓"
        finally:
            kernel32.GlobalUnlock(pointer)
    finally:
        user32.CloseClipboard()
