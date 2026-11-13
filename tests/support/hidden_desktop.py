"""A Windows desktop that is never shown, and the means to drive a dialog on it.

A window belongs to the desktop of the thread that made it, and only the desktop the user is
on is ever drawn. A thread that has joined a desktop made here can make real windows, find
them, type into them and press their buttons, and nobody sees any of it. A message cannot
cross from one desktop to another, so whatever drives a window has to be on its desktop too.

    with HiddenDesktop() as desk:
        dialog = desk.start(lambda: win32_dialog.run(...))      # a thread on the desktop
        window = desk.call(lambda: find_window("Title"))        # another, for the driver
        ...
        assert dialog.result() == "ok"

Windows only. Nothing here touches the desktop the user is on.
"""
from __future__ import annotations

import ctypes
import itertools
import os
import struct
import threading
import time
import zlib
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable

_NUMBER = itertools.count(1)
_GENERIC_ALL = 0x10000000
_UOI_NAME = 2
WM_SETTEXT, WM_GETTEXT, WM_GETTEXTLENGTH = 0x000C, 0x000D, 0x000E
WM_COMMAND, WM_CLOSE = 0x0111, 0x0010
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
BM_GETCHECK, BM_CLICK, BM_GETSTATE = 0x00F0, 0x00F5, 0x00F2
EM_GETPASSWORDCHAR = 0x00D2
VK_TAB, VK_RETURN, VK_ESCAPE, VK_DOWN, VK_UP = 0x09, 0x0D, 0x1B, 0x28, 0x26
GWL_STYLE = -16
LRESULT = ctypes.c_ssize_t
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT)]


def _user32():
    user = ctypes.WinDLL("user32", use_last_error=True)
    h = wintypes.HWND
    for name, result, arguments in [
        ("CreateDesktopW", wintypes.HANDLE, (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID,
                                             wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID)),
        ("CloseDesktop", wintypes.BOOL, (wintypes.HANDLE,)),
        ("SetThreadDesktop", wintypes.BOOL, (wintypes.HANDLE,)),
        ("GetThreadDesktop", wintypes.HANDLE, (wintypes.DWORD,)),
        ("GetUserObjectInformationW", wintypes.BOOL, (wintypes.HANDLE, ctypes.c_int,
                                                      wintypes.LPVOID, wintypes.DWORD,
                                                      ctypes.POINTER(wintypes.DWORD))),
        ("EnumDesktopWindows", wintypes.BOOL, (wintypes.HANDLE, _ENUM, wintypes.LPARAM)),
        ("EnumChildWindows", wintypes.BOOL, (h, _ENUM, wintypes.LPARAM)),
        ("GetClassNameW", ctypes.c_int, (h, wintypes.LPWSTR, ctypes.c_int)),
        ("GetDlgCtrlID", ctypes.c_int, (h,)),
        ("GetWindowRect", wintypes.BOOL, (h, ctypes.POINTER(wintypes.RECT))),
        ("GetClientRect", wintypes.BOOL, (h, ctypes.POINTER(wintypes.RECT))),
        ("GetWindowLongW", wintypes.LONG, (h, ctypes.c_int)),
        ("IsWindowVisible", wintypes.BOOL, (h,)),
        ("IsWindow", wintypes.BOOL, (h,)),
        ("SendMessageW", LRESULT, (h, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)),
        ("SendMessageTimeoutW", LRESULT, (h, wintypes.UINT, wintypes.WPARAM, wintypes.LPVOID,
                                          wintypes.UINT, wintypes.UINT,
                                          ctypes.POINTER(ctypes.c_size_t))),
        ("PostMessageW", wintypes.BOOL, (h, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)),
        ("GetWindowThreadProcessId", wintypes.DWORD, (h, ctypes.POINTER(wintypes.DWORD))),
        ("GetGUIThreadInfo", wintypes.BOOL, (wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO))),
    ]:
        function = getattr(user, name)
        function.restype, function.argtypes = result, arguments
    return user


_USER = _user32() if os.name == "nt" else None
_KERNEL = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
if _KERNEL is not None:
    _KERNEL.GetCurrentThreadId.restype = wintypes.DWORD


def desktop_of_this_thread() -> str:
    """The name of the desktop the calling thread makes its windows on. The one the user sees
    is called Default."""
    handle = _USER.GetThreadDesktop(_KERNEL.GetCurrentThreadId())
    name = ctypes.create_unicode_buffer(256)
    needed = wintypes.DWORD()
    if not _USER.GetUserObjectInformationW(handle, _UOI_NAME, name, ctypes.sizeof(name),
                                           ctypes.byref(needed)):
        raise ctypes.WinError(ctypes.get_last_error())
    return name.value


def this_thread_is_off_screen() -> bool:
    return desktop_of_this_thread().startswith("cc-test-")


class Started:
    """Work that runs on a thread of the desktop. ``result()`` waits for it."""

    def __init__(self, thread: threading.Thread, box: dict) -> None:
        self._thread, self._box = thread, box

    def done(self) -> bool:
        return not self._thread.is_alive()

    def result(self, seconds: float = 10.0):
        self._thread.join(seconds)
        if self._thread.is_alive():
            raise AssertionError("the work on the hidden desktop did not end")
        if "error" in self._box:
            raise self._box["error"]
        return self._box.get("value")


class HiddenDesktop:
    def __init__(self) -> None:
        self.name = f"cc-test-{os.getpid()}-{next(_NUMBER)}"
        self.handle = _USER.CreateDesktopW(self.name, None, None, 0, _GENERIC_ALL, None)
        self._made_here = True
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    @classmethod
    def adopt(cls, handle, name: str) -> "HiddenDesktop":
        """A hidden desktop that something else made and will close, such as the one
        ``scripts/smoke_web.py`` starts the app on. Threads started here join it."""
        adopted = cls.__new__(cls)
        adopted.name, adopted.handle, adopted._made_here = name, handle, False
        return adopted

    def __enter__(self) -> "HiddenDesktop":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        # Windows keeps the desktop until the last thread that joined it has ended.
        if self._made_here:
            _USER.CloseDesktop(self.handle)

    def start(self, work: Callable[[], object]) -> Started:
        """Run *work* on a new thread that has joined this desktop. A thread that cannot join
        runs nothing: its windows would be on the screen."""
        box: dict = {}

        def joined() -> None:
            try:
                if not _USER.SetThreadDesktop(self.handle):
                    raise ctypes.WinError(ctypes.get_last_error())
                if desktop_of_this_thread() != self.name:
                    raise AssertionError("the thread is not on the hidden desktop")
                box["value"] = work()
            except BaseException as error:  # noqa: BLE001 (handed to the test that waits)
                box["error"] = error

        thread = threading.Thread(target=joined, name=self.name, daemon=True)
        thread.start()
        return Started(thread, box)

    def call(self, work: Callable[[], object], seconds: float = 10.0):
        """Run *work* on the desktop and give what it returns."""
        return self.start(work).result(seconds)

    def windows(self) -> list[int]:
        """The top-level windows of this desktop."""
        found: list[int] = []

        def look(window, _unused) -> bool:
            found.append(window)
            return True

        _USER.EnumDesktopWindows(self.handle, _ENUM(look), 0)
        return found

    def find(self, title: str, seconds: float = 5.0) -> int:
        """The window of this desktop with *title*, waited for. Call it on the desktop."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            for window in self.windows():
                if text_of(window) == title:
                    return window
            time.sleep(0.02)
        raise AssertionError(f"no window titled {title!r} on the hidden desktop: "
                             f"{[text_of(window) for window in self.windows()]}")


@dataclass(frozen=True)
class Control:
    window: int
    kind: str           # the window class: Static, Edit, Button
    words: str
    number: int         # its control id
    shown: bool
    left: int
    top: int
    right: int
    bottom: int
    style: int


def text_of(window: int) -> str:
    """What a window or a control says. For a field, what is typed in it."""
    length = _USER.SendMessageW(window, WM_GETTEXTLENGTH, 0, 0)
    buffer = ctypes.create_unicode_buffer(length + 1)
    _USER.SendMessageW(window, WM_GETTEXT, length + 1, ctypes.addressof(buffer))
    return buffer.value


def controls_of(window: int) -> list[Control]:
    """The controls of a dialog, in the order they were made, which is the tab order."""
    found: list[Control] = []

    def look(child, _unused) -> bool:
        kind = ctypes.create_unicode_buffer(64)
        _USER.GetClassNameW(child, kind, 64)
        box = wintypes.RECT()
        _USER.GetWindowRect(child, ctypes.byref(box))
        found.append(Control(child, kind.value, text_of(child), _USER.GetDlgCtrlID(child),
                             bool(_USER.IsWindowVisible(child)), box.left, box.top, box.right,
                             box.bottom, _USER.GetWindowLongW(child, GWL_STYLE) & 0xFFFFFFFF))
        return True

    _USER.EnumChildWindows(window, _ENUM(look), 0)
    return found


def type_into(control: Control, words: str) -> None:
    buffer = ctypes.create_unicode_buffer(words)
    _USER.SendMessageW(control.window, WM_SETTEXT, 0, ctypes.addressof(buffer))


def press(dialog: int, control: Control) -> None:
    """Press a button of *dialog*, as a click on it does."""
    _USER.PostMessageW(dialog, WM_COMMAND, control.number & 0xFFFF, control.window)


def key(window: int, code: int) -> None:
    """A key pressed and let go while *window* has the keyboard."""
    _USER.PostMessageW(window, WM_KEYDOWN, code, 0)
    _USER.PostMessageW(window, WM_KEYUP, code, 0xC0000001)


def give_keyboard(dialog: int, control: Control) -> None:
    """Put the keyboard on *control*, as a click on it or a press of Tab does."""
    _USER.SendMessageW(dialog, 0x0028, control.window, 1)          # WM_NEXTDLGCTL


def close_box(dialog: int) -> None:
    _USER.PostMessageW(dialog, WM_CLOSE, 0, 0)


def is_on(control: Control) -> bool:
    """Whether a choice is the one that is on."""
    return _USER.SendMessageW(control.window, BM_GETCHECK, 0, 0) == 1


def hides_what_is_typed(control: Control) -> bool:
    return _USER.SendMessageW(control.window, EM_GETPASSWORDCHAR, 0, 0) != 0


def colour_of_words(dialog: int, control: Control) -> int:
    """The colour *dialog* gives the words of a text control, as 0x00BBGGRR. It asks the dialog
    the way the control does before it draws itself."""
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    handle = ctypes.c_void_p
    gdi.CreateCompatibleDC.restype, gdi.CreateCompatibleDC.argtypes = handle, (handle,)
    gdi.GetTextColor.restype, gdi.GetTextColor.argtypes = wintypes.DWORD, (handle,)
    gdi.DeleteDC.restype, gdi.DeleteDC.argtypes = wintypes.BOOL, (handle,)
    surface = gdi.CreateCompatibleDC(None)
    try:
        _USER.SendMessageW(dialog, 0x0138, surface, control.window)      # WM_CTLCOLORSTATIC
        return gdi.GetTextColor(surface)
    finally:
        gdi.DeleteDC(surface)


def focused_in(dialog: int) -> int:
    """The control of *dialog* that has the keyboard, or 0."""
    info = _GUITHREADINFO(cbSize=ctypes.sizeof(_GUITHREADINFO))
    thread = _USER.GetWindowThreadProcessId(dialog, None)
    if not _USER.GetGUIThreadInfo(thread, ctypes.byref(info)):
        return 0
    return info.hwndFocus or 0


def inside_of(window: int) -> tuple[int, int]:
    """How wide and how tall the inside of a window is, in pixels."""
    box = wintypes.RECT()
    _USER.GetClientRect(window, ctypes.byref(box))
    return box.right, box.bottom


def is_there(window: int) -> bool:
    return bool(_USER.IsWindow(window))


def wait_until(true: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if true():
            return
        time.sleep(0.02)
    raise AssertionError("it did not happen in time")


class Driven:
    """A dialog that runs on a hidden desktop, as the thread that drives it sees it.

    *work* shows the dialog and returns when it is closed. It runs on a thread of *desk*, and
    every look at the dialog and every key and click is done on another thread of *desk*.
    """

    def __init__(self, desk: HiddenDesktop, work: Callable[[], object], title: str) -> None:
        self.desk = desk
        self.running = desk.start(work)
        try:
            self.window = desk.call(lambda: desk.find(title))
        except AssertionError:
            self.running.result(1)          # why it never appeared, if the dialog said so
            raise

    def do(self, work):
        return self.desk.call(work)

    def controls(self) -> list[Control]:
        return self.do(lambda: controls_of(self.window))

    def control(self, words: str = "", kind: str = "", at: int = 0) -> Control:
        found = [control for control in self.controls()
                 if (not words or control.words == words) and (not kind or control.kind == kind)]
        return found[at]

    def has(self, words: str) -> bool:
        return any(control.words == words for control in self.controls())

    def press(self, words: str) -> None:
        button = self.control(words, "Button")
        self.do(lambda: press(self.window, button))

    def type(self, words: str, at: int = 0) -> None:
        field = self.control(kind="Edit", at=at)
        self.do(lambda: type_into(field, words))

    def key(self, code: int) -> None:
        self.do(lambda: key(focused_in(self.window) or self.window, code))

    def click(self, words: str) -> None:
        """Press a button the way a mouse does: the keyboard goes to the button first."""
        button = self.control(words, "Button")
        self.do(lambda: (give_keyboard(self.window, button), press(self.window, button)))

    def close_box(self) -> None:
        self.do(lambda: close_box(self.window))

    def focused(self) -> Control | None:
        at = self.do(lambda: focused_in(self.window))
        return next((control for control in self.controls() if control.window == at), None)

    def result(self, seconds: float = 10.0):
        return self.running.result(seconds)

    def gone(self) -> bool:
        return not self.do(lambda: is_there(self.window))

    def picture(self, file) -> tuple[int, int]:
        return self.do(lambda: picture_of(self.window, file))


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def picture_of(window: int, file) -> tuple[int, int]:
    """Have *window* draw itself into a PNG at *file*, and give its width and height. The window
    is asked to paint into memory, so this works where nothing is ever put on a screen. Call it
    on the window's desktop."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    handle = ctypes.c_void_p
    user.GetWindowDC.restype, user.GetWindowDC.argtypes = handle, (wintypes.HWND,)
    user.ReleaseDC.restype, user.ReleaseDC.argtypes = ctypes.c_int, (wintypes.HWND, handle)
    user.PrintWindow.restype, user.PrintWindow.argtypes = wintypes.BOOL, (wintypes.HWND, handle,
                                                                          wintypes.UINT)
    gdi.CreateCompatibleDC.restype, gdi.CreateCompatibleDC.argtypes = handle, (handle,)
    gdi.CreateCompatibleBitmap.restype = handle
    gdi.CreateCompatibleBitmap.argtypes = (handle, ctypes.c_int, ctypes.c_int)
    gdi.SelectObject.restype, gdi.SelectObject.argtypes = handle, (handle, handle)
    gdi.GetDIBits.restype = ctypes.c_int
    gdi.GetDIBits.argtypes = (handle, handle, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                              ctypes.c_void_p, wintypes.UINT)
    gdi.DeleteObject.restype, gdi.DeleteObject.argtypes = wintypes.BOOL, (handle,)
    gdi.DeleteDC.restype, gdi.DeleteDC.argtypes = wintypes.BOOL, (handle,)

    box = wintypes.RECT()
    _USER.GetWindowRect(window, ctypes.byref(box))
    wide, tall = box.right - box.left, box.bottom - box.top
    shown = user.GetWindowDC(window)
    memory = gdi.CreateCompatibleDC(shown)
    bitmap = gdi.CreateCompatibleBitmap(shown, wide, tall)
    before = gdi.SelectObject(memory, bitmap)
    try:
        if not user.PrintWindow(window, memory, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        header = _BITMAPINFOHEADER(biSize=ctypes.sizeof(_BITMAPINFOHEADER), biWidth=wide,
                                   biHeight=-tall, biPlanes=1, biBitCount=32)
        pixels = ctypes.create_string_buffer(wide * tall * 4)
        gdi.SelectObject(memory, before)
        if gdi.GetDIBits(memory, bitmap, 0, tall, pixels, ctypes.byref(header), 0) != tall:
            raise OSError("the window's picture could not be read")
    finally:
        gdi.SelectObject(memory, before)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(window, shown)

    bgra = pixels.raw
    lines = []
    for row in range(tall):
        line = bgra[row * wide * 4:(row + 1) * wide * 4]
        rgb = bytearray(wide * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = line[2::4], line[1::4], line[0::4]
        lines.append(b"\0" + bytes(rgb))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", wide, tall, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"".join(lines))) + chunk(b"IEND", b""))
    with open(file, "wb") as out:
        out.write(png)
    return wide, tall
