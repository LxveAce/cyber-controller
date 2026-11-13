"""A small modal dialog drawn by Windows itself, with no toolkit.

A dialog is a list of rows, laid out from top to bottom, and one line of buttons under them.
That is all the two dialogs of the Windows build need: the interface chooser and the access
gate's unlock prompt. Each text is measured in the dialog's own font when the dialog is made,
so the layout holds at any scaling.

    pressed = run("Title", [Text("A question."), Edit("answer"),
                            Button("no", "Cancel", cancel=True),
                            Button("yes", "OK", default=True)], on_press)

``on_press(dialog, id)`` is called for every button. It reads and changes the dialog through
the :class:`Dialog` it is given and ends it with ``dialog.close(id)``. ``run`` returns the id the
dialog was closed with, or None when it was closed by its close box or by Esc with no button
that cancels.

Windows only. Every function of user32 and gdi32 that is called here has its argument types and
its return type declared: a wrong one is a crash of the process and not an exception.
"""

from __future__ import annotations

import ctypes
import struct
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Sequence

# ── rows ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Text:
    """Words that wrap. *heading* is the bold line at the top. *id* lets the words be changed
    later, and then *lines* says how much room is kept for them."""

    words: str
    heading: bool = False
    id: str = ""
    lines: int = 0


@dataclass(frozen=True)
class Edit:
    """A field for one line. *password* shows dots for what is typed."""

    id: str
    password: bool = False


@dataclass(frozen=True)
class Radio:
    """One of several choices. Exactly one of a dialog's choices is on. *about* says what the
    choice is, on the lines under its name. It is part of the choice's own label, so a screen
    reader says it with the choice, and no other control stands between two choices: Windows
    moves the arrow keys through a group one control after the other."""

    id: str
    words: str
    on: bool = False
    about: str = ""


@dataclass(frozen=True)
class Status:
    """A line in the warning colour, empty until it is set. Room is kept for *lines*."""

    id: str
    lines: int = 3


@dataclass(frozen=True)
class Button:
    """A button in the line at the bottom. *default* is pressed by Enter and *cancel* by Esc
    and by the close box. *left* puts it at the left end, apart from the others."""

    id: str
    words: str
    default: bool = False
    cancel: bool = False
    left: bool = False


Row = Text | Edit | Radio | Status | Button

# ── Win32 ─────────────────────────────────────────────────────────────────────

LRESULT = ctypes.c_ssize_t
INT_PTR = ctypes.c_ssize_t
DLGPROC = ctypes.WINFUNCTYPE(INT_PTR, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                             wintypes.LPARAM)

WM_DESTROY, WM_CLOSE, WM_SETFONT, WM_GETFONT = 0x0002, 0x0010, 0x0030, 0x0031
WM_INITDIALOG, WM_COMMAND, WM_NEXTDLGCTL, WM_CTLCOLORSTATIC = 0x0110, 0x0111, 0x0028, 0x0138
BM_GETCHECK, BM_SETCHECK, BN_CLICKED = 0x00F0, 0x00F1, 0
WS_CHILD, WS_VISIBLE, WS_TABSTOP, WS_GROUP = 0x40000000, 0x10000000, 0x00010000, 0x00020000
WS_POPUP, WS_CAPTION, WS_SYSMENU = 0x80000000, 0x00C00000, 0x00080000
WS_EX_CLIENTEDGE = 0x00000200
DS_SETFONT, DS_MODALFRAME, DS_SETFOREGROUND = 0x40, 0x80, 0x200
ES_AUTOHSCROLL, ES_PASSWORD = 0x0080, 0x0020
BS_PUSHBUTTON, BS_DEFPUSHBUTTON, BS_AUTORADIOBUTTON = 0x0, 0x1, 0x9
BS_TOP, BS_MULTILINE = 0x0400, 0x2000
SS_NOPREFIX = 0x80
DT_WORDBREAK, DT_CALCRECT, DT_NOPREFIX = 0x0010, 0x0400, 0x0800
SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
SPI_GETWORKAREA = 0x0030
COLOR_3DFACE = 15
GWL_STYLE, GWL_EXSTYLE = -16, -20
IDOK, IDCANCEL = 1, 2
_FIRST_ID = 100
#: The warning colour, as 0x00BBGGRR. Dark red, readable on the dialog's grey.
_WARNING = 0x001C2BC4

# Sizes in dialog units, which grow with the dialog's font (Microsoft's layout guidance).
_MARGIN, _GAP, _NEAR = 7, 7, 3
_FIELD_HEIGHT, _BUTTON_WIDTH, _BUTTON_HEIGHT, _CHOICE_HEIGHT = 14, 50, 14, 10
#: How far the words of a choice stand in from its left edge, past the round mark.
_CHOICE_MARK = 12
_FONT, _POINTS = "Segoe UI", 9


class _LOGFONTW(ctypes.Structure):
    _fields_ = [("lfHeight", wintypes.LONG), ("lfWidth", wintypes.LONG),
                ("lfEscapement", wintypes.LONG), ("lfOrientation", wintypes.LONG),
                ("lfWeight", wintypes.LONG), ("lfItalic", wintypes.BYTE),
                ("lfUnderline", wintypes.BYTE), ("lfStrikeOut", wintypes.BYTE),
                ("lfCharSet", wintypes.BYTE), ("lfOutPrecision", wintypes.BYTE),
                ("lfClipPrecision", wintypes.BYTE), ("lfQuality", wintypes.BYTE),
                ("lfPitchAndFamily", wintypes.BYTE), ("lfFaceName", wintypes.WCHAR * 32)]


def _libraries():
    """user32, gdi32 and kernel32 as this module's own handles, so that the types declared here
    are not shared with any other caller of the same functions."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    h, rect = wintypes.HWND, ctypes.POINTER(wintypes.RECT)
    declared = {
        user: {
            "DialogBoxIndirectParamW": (INT_PTR, (wintypes.HINSTANCE, ctypes.c_void_p, h, DLGPROC,
                                                  wintypes.LPARAM)),
            "EndDialog": (wintypes.BOOL, (h, INT_PTR)),
            "CreateWindowExW": (h, (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                    wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, h, wintypes.HMENU, wintypes.HINSTANCE,
                                    wintypes.LPVOID)),
            "SendMessageW": (LRESULT, (h, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)),
            "GetWindowTextLengthW": (ctypes.c_int, (h,)),
            "GetWindowTextW": (ctypes.c_int, (h, wintypes.LPWSTR, ctypes.c_int)),
            "SetWindowTextW": (wintypes.BOOL, (h, wintypes.LPCWSTR)),
            "MapDialogRect": (wintypes.BOOL, (h, rect)),
            "GetDC": (wintypes.HDC, (h,)),
            "ReleaseDC": (ctypes.c_int, (h, wintypes.HDC)),
            "DrawTextW": (ctypes.c_int, (wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, rect,
                                         wintypes.UINT)),
            "SetWindowPos": (wintypes.BOOL, (h, h, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                             ctypes.c_int, wintypes.UINT)),
            "AdjustWindowRectEx": (wintypes.BOOL, (rect, wintypes.DWORD, wintypes.BOOL,
                                                   wintypes.DWORD)),
            "GetWindowLongW": (wintypes.LONG, (h, ctypes.c_int)),
            "SystemParametersInfoW": (wintypes.BOOL, (wintypes.UINT, wintypes.UINT,
                                                      wintypes.LPVOID, wintypes.UINT)),
            "GetSysColorBrush": (wintypes.HBRUSH, (ctypes.c_int,)),
            "GetSysColor": (wintypes.DWORD, (ctypes.c_int,)),
        },
        gdi: {
            "SelectObject": (wintypes.HGDIOBJ, (wintypes.HDC, wintypes.HGDIOBJ)),
            "GetObjectW": (ctypes.c_int, (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID)),
            "CreateFontIndirectW": (wintypes.HFONT, (ctypes.POINTER(_LOGFONTW),)),
            "DeleteObject": (wintypes.BOOL, (wintypes.HGDIOBJ,)),
            "SetTextColor": (wintypes.COLORREF, (wintypes.HDC, wintypes.COLORREF)),
            "SetBkColor": (wintypes.COLORREF, (wintypes.HDC, wintypes.COLORREF)),
        },
        kernel: {
            "GetModuleHandleW": (wintypes.HMODULE, (wintypes.LPCWSTR,)),
        },
    }
    for library, functions in declared.items():
        for name, (result, arguments) in functions.items():
            function = getattr(library, name)
            function.restype, function.argtypes = result, arguments
    return user, gdi, kernel


def _per_monitor(user):
    """Make the windows this thread is about to create sharp at the scaling of their monitor.
    Returns what puts the thread back as it was. On a Windows that has no such call the
    system scales the dialog as a picture, which is blurred and still right."""
    try:
        aware = user.SetThreadDpiAwarenessContext
    except AttributeError:
        return lambda: None
    aware.restype, aware.argtypes = ctypes.c_void_p, (ctypes.c_void_p,)
    before = aware(ctypes.c_void_p(-4))         # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    return (lambda: aware(ctypes.c_void_p(before))) if before else (lambda: None)


def _template(title: str) -> ctypes.Array:
    """A dialog with no controls in it. They are made when the dialog is, once the dialog's
    font is there to measure their words with. Its size here is replaced then too."""
    wide = lambda words: (words + "\0").encode("utf-16-le")    # noqa: E731
    style = DS_SETFONT | DS_MODALFRAME | DS_SETFOREGROUND | WS_POPUP | WS_CAPTION | WS_SYSMENU
    head = struct.pack("<IIHhhhh", style, 0, 0, 0, 0, 200, 100)
    # No menu, the dialog class, the title, then the font that DS_SETFONT asks for.
    body = b"\0\0" + b"\0\0" + wide(title) + struct.pack("<H", _POINTS) + wide(_FONT)
    return ctypes.create_string_buffer(head + body)


class Dialog:
    """A dialog that is on the screen, as the function that answers its buttons sees it."""

    def __init__(self, user, window: int, controls: dict[str, int]) -> None:
        self._user, self._window, self._controls = user, window, controls
        self.closed_with: str | None = None

    def text(self, id: str) -> str:
        """What is in the field *id*."""
        control = self._controls[id]
        length = self._user.GetWindowTextLengthW(control)
        buffer = ctypes.create_unicode_buffer(length + 1)
        self._user.GetWindowTextW(control, buffer, length + 1)
        return buffer.value

    def set(self, id: str, words: str) -> None:
        self._user.SetWindowTextW(self._controls[id], words)

    def clear(self, id: str) -> None:
        self.set(id, "")

    def on(self, id: str) -> bool:
        """Whether the choice *id* is the one that is on."""
        return self._user.SendMessageW(self._controls[id], BM_GETCHECK, 0, 0) == 1

    def focus(self, id: str) -> None:
        self._user.SendMessageW(self._window, WM_NEXTDLGCTL, self._controls[id], 1)

    def close(self, id: str | None) -> None:
        """End the dialog. ``run`` returns *id*."""
        self.closed_with = id
        self._user.EndDialog(self._window, 1)


def _build(user, gdi, kernel, window: int, rows: Sequence[Row], width: int):
    """Make the controls of *rows* in the dialog *window*, each where it goes, and give the
    dialog the size they need. Returns the controls by id, the ids of the buttons by their
    number, the control the warning colour is for, the bold font to delete at the end, and the
    control to start in."""
    font = user.SendMessageW(window, WM_GETFONT, 0, 0)
    described = _LOGFONTW()
    gdi.GetObjectW(font, ctypes.sizeof(described), ctypes.byref(described))
    described.lfWeight = 700
    bold = gdi.CreateFontIndirectW(ctypes.byref(described))
    instance = kernel.GetModuleHandleW(None)

    def pixels(x: int, y: int) -> tuple[int, int]:
        box = wintypes.RECT(0, 0, x, y)
        user.MapDialogRect(window, ctypes.byref(box))
        return box.right, box.bottom

    margin, gap = pixels(_MARGIN, _GAP)
    near = pixels(0, _NEAR)[1]
    inner, field_height = pixels(width - 2 * _MARGIN, _FIELD_HEIGHT)
    button_width, button_height = pixels(_BUTTON_WIDTH, _BUTTON_HEIGHT)
    mark, choice_height = pixels(_CHOICE_MARK, _CHOICE_HEIGHT)
    surface = user.GetDC(window)

    def size_of(words: str, wide: int, with_font) -> tuple[int, int]:
        """How wide and how tall *words* are when they wrap at *wide* pixels, in their font."""
        before = gdi.SelectObject(surface, with_font)
        box = wintypes.RECT(0, 0, wide, 0)
        user.DrawTextW(surface, words or "X", -1, ctypes.byref(box),
                       DT_CALCRECT | DT_WORDBREAK | DT_NOPREFIX)
        gdi.SelectObject(surface, before)
        return box.right, box.bottom

    controls: dict[str, int] = {}
    names: dict[int, str] = {}
    numbers = iter(range(_FIRST_ID, _FIRST_ID + len(rows) + 1))
    warning = start = 0

    def make(kind: str, words: str, style: int, x: int, y: int, wide: int, tall: int, *,
             number: int | None = None, with_font=font, edge: bool = False) -> int:
        number = next(numbers) if number is None else number
        made = user.CreateWindowExW(WS_EX_CLIENTEDGE if edge else 0, kind, words,
                                    WS_CHILD | WS_VISIBLE | style, x, y, wide, tall, window,
                                    wintypes.HMENU(number), instance, None)
        if not made:
            raise ctypes.WinError(ctypes.get_last_error())
        user.SendMessageW(made, WM_SETFONT, with_font, 1)
        return made

    y = margin
    first_choice = True
    for position, row in enumerate(rows):
        if isinstance(row, Text):
            shown = bold if row.heading else font
            # Words that are set later get the room that was asked for them.
            tall = (size_of("X", inner, shown)[1] * row.lines if row.lines
                    else size_of(row.words, inner, shown)[1])
            made = make("STATIC", row.words, SS_NOPREFIX, margin, y, inner, tall, with_font=shown)
            if row.id:
                controls[row.id] = made
            # Words right above a field are its label, and stand close to it.
            labels = isinstance(rows[position + 1] if position + 1 < len(rows) else None, Edit)
            y += tall + (gap if row.heading else near if labels else 2 * near)
        elif isinstance(row, Status):
            tall = size_of("X", inner, font)[1] * row.lines
            warning = controls[row.id] = make("STATIC", "", SS_NOPREFIX, margin, y, inner, tall)
            y += tall + near
        elif isinstance(row, Edit):
            style = WS_TABSTOP | ES_AUTOHSCROLL | (ES_PASSWORD if row.password else 0)
            made = controls[row.id] = make("EDIT", "", style, margin, y, inner, field_height,
                                           edge=True)
            start = start or made
            y += field_height + gap
        elif isinstance(row, Radio):
            # The first choice opens the group, and the arrow keys move inside it. Tab stops at
            # the choice that is on.
            style = BS_AUTORADIOBUTTON | BS_MULTILINE | BS_TOP | (
                WS_GROUP if first_choice else 0) | (WS_TABSTOP if row.on else 0)
            words = row.words + ("\n" + row.about if row.about else "")
            tall = max(choice_height, size_of(words, inner - mark, font)[1])
            made = controls[row.id] = make("BUTTON", _as_given(words), style, margin, y, inner,
                                           tall)
            user.SendMessageW(made, BM_SETCHECK, 1 if row.on else 0, 0)
            start = start or (made if row.on else 0)
            first_choice = False
            y += tall + gap

    # The buttons, in one line and in the order they were given: those at the left from the
    # left edge, each as wide as its words, and the others up against the right edge.
    buttons = [row for row in rows if isinstance(row, Button)]
    at_right = [button for button in buttons if not button.left]
    y += gap - near
    x_left = margin
    x_right = margin + inner - len(at_right) * button_width - max(0, len(at_right) - 1) * 2 * near
    for position, button in enumerate(buttons):
        number = IDOK if button.default else IDCANCEL if button.cancel else next(numbers)
        style = WS_TABSTOP | (BS_DEFPUSHBUTTON if button.default else BS_PUSHBUTTON) | (
            WS_GROUP if position == 0 else 0)
        wide = (max(button_width, size_of(button.words, 10 ** 4, font)[0] + 4 * near)
                if button.left else button_width)
        x = x_left if button.left else x_right
        made = make("BUTTON", _as_given(button.words), style, x, y, wide, button_height,
                    number=number)
        controls[button.id], names[number] = made, button.id
        if button.left:
            x_left += wide + 2 * near
        else:
            x_right += button_width + 2 * near
        if button.default:
            start = start or made
    user.ReleaseDC(window, surface)
    if buttons:
        y += button_height
    _resize(user, window, margin + inner + margin, y + margin)
    return controls, names, warning, bold, start


def _as_given(words: str) -> str:
    """*words* for a button, so that they are shown as they are. Windows reads an ampersand in
    a button's words as "underline the next letter"."""
    return words.replace("&", "&&")


def _resize(user, window: int, wide: int, tall: int) -> None:
    """Give the dialog an inside of *wide* by *tall* pixels, in the middle of the work area."""
    frame = wintypes.RECT(0, 0, wide, tall)
    user.AdjustWindowRectEx(ctypes.byref(frame),
                            user.GetWindowLongW(window, GWL_STYLE) & 0xFFFFFFFF, False,
                            user.GetWindowLongW(window, GWL_EXSTYLE) & 0xFFFFFFFF)
    wide, tall = frame.right - frame.left, frame.bottom - frame.top
    area = wintypes.RECT()
    if not user.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(area), 0):
        area = wintypes.RECT(0, 0, wide, tall)
    x = area.left + max(0, (area.right - area.left - wide) // 2)
    y = area.top + max(0, (area.bottom - area.top - tall) // 2)
    user.SetWindowPos(window, None, x, y, wide, tall, SWP_NOZORDER | SWP_NOACTIVATE)


def run(title: str, rows: Sequence[Row], on_press: Callable[[Dialog, str], None], *,
        width: int = 230) -> str | None:
    """Show the dialog and wait for it. Returns the id it was closed with, or None.

    *width* is in dialog units. What ``on_press`` raises is raised here, after the dialog is
    gone: an error inside it must not leave a dialog on the screen that nothing answers.
    """
    if sum(1 for row in rows if isinstance(row, Button) and row.default) > 1:
        raise ValueError("a dialog has one default button")
    if sum(1 for row in rows if isinstance(row, Button) and row.cancel) > 1:
        raise ValueError("a dialog has one button that cancels")
    if any(isinstance(row, Radio) for row in rows) and (
            sum(1 for row in rows if isinstance(row, Radio) and row.on) != 1):
        raise ValueError("exactly one choice of a dialog is on")
    user, gdi, kernel = _libraries()
    state: dict = {"dialog": None, "names": {}, "warning": 0, "bold": 0, "error": None}

    def fail(error: BaseException, window: int) -> None:
        state["error"] = state["error"] or error
        user.EndDialog(window, 0)

    def procedure(window, message, w_param, l_param) -> int:
        try:
            if message == WM_INITDIALOG:
                controls, names, warning, bold, start = _build(user, gdi, kernel, window, rows,
                                                               width)
                state.update(dialog=Dialog(user, window, controls), names=names,
                             warning=warning, bold=bold)
                if start:
                    user.SendMessageW(window, WM_NEXTDLGCTL, start, 1)
                return 0                    # the focus was set here, not by the system
            if message == WM_COMMAND and (w_param >> 16) & 0xFFFF == BN_CLICKED:
                number, dialog = w_param & 0xFFFF, state["dialog"]
                if dialog is None:
                    return 0
                if number in state["names"]:
                    on_press(dialog, state["names"][number])
                    return 1
                if number == IDCANCEL:      # Esc, and no button of this dialog cancels
                    dialog.close(None)
                    return 1
                return 0
            if message == WM_CLOSE:
                cancel = next((name for number, name in state["names"].items()
                               if number == IDCANCEL), None)
                dialog = state["dialog"]
                if cancel is not None and dialog is not None:
                    on_press(dialog, cancel)
                elif dialog is not None:
                    dialog.close(None)
                else:
                    user.EndDialog(window, 0)
                return 1
            if message == WM_CTLCOLORSTATIC and state["warning"] and l_param == state["warning"]:
                gdi.SetTextColor(w_param, _WARNING)
                gdi.SetBkColor(w_param, user.GetSysColor(COLOR_3DFACE))
                return user.GetSysColorBrush(COLOR_3DFACE) or 0
            if message == WM_DESTROY and state["bold"]:
                gdi.DeleteObject(state["bold"])
                state["bold"] = 0
        except BaseException as error:  # noqa: BLE001 (nothing may escape into Windows' own call)
            fail(error, window)
            return 1
        return 0

    callback = DLGPROC(procedure)
    restore = _per_monitor(user)
    try:
        ended = user.DialogBoxIndirectParamW(kernel.GetModuleHandleW(None), _template(title), None,
                                             callback, 0)
    finally:
        restore()
    if state["error"] is not None:
        raise state["error"]
    if ended == -1 or state["dialog"] is None:
        raise ctypes.WinError(ctypes.get_last_error())
    return state["dialog"].closed_with
