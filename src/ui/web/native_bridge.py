"""File and folder picker settings for the desktop QWebChannel bridge. Keep the titles, filters and
fallback rules independent of Qt so they can be tested headlessly without PyQtWebEngine.
desktop_qt passes them to QFileDialog. Browsers use a text field instead.
"""
from __future__ import annotations

import os

from src.core import local_paths

# Qt selects the first filter by default. Keep All files for unusual extensions.
NATIVE_OPEN_PICKERS: dict[str, tuple[str, str]] = {
    "receiver_program": ("Select receiver program", "Programs (*.exe);;All files (*)" if os.name == "nt" else "All files (*)"),
    "firmware": ("Select firmware image", "Firmware (*.bin *.zip *.uf2 *.hex);;All files (*)"),
    "wordlist": ("Select wordlist", "Wordlists (*.txt *.lst *.dic *.gz);;All files (*)"),
    "os_image": ("Select OS image", "Disk images (*.img *.iso *.gz *.xz *.zip);;All files (*)"),
    "capture": ("Select capture", "Captures (*.pcap *.pcapng *.cap *.hc22000);;All files (*)"),
    "wardrive": ("Select WiGLE CSV", "WiGLE CSV (*.csv);;All files (*)"),
}

# Unknown picker kinds mustn't raise inside a Qt slot.
_DEFAULT_OPEN = ("Select file", "All files (*)")


def open_picker_spec(kind: str) -> tuple[str, str]:
    """Return (dialog_title, file_filter). Fall back to "All files" for an empty or unknown kind so
    a typo in the page can't crash the native slot.
    """
    return NATIVE_OPEN_PICKERS.get(kind, _DEFAULT_OPEN)


def is_known_kind(kind: str) -> bool:
    """True if *kind* has a dedicated spec (vs. falling back to the generic picker)."""
    return kind in NATIVE_OPEN_PICKERS


NATIVE_FOLDER_PICKERS: dict[str, str] = {
    "firmware_vault": "Select firmware vault folder",
}

_DEFAULT_FOLDER = "Select folder"


def folder_picker_title(kind: str) -> str:
    """Use a generic folder title for an empty or unknown kind."""
    return NATIVE_FOLDER_PICKERS.get(kind, _DEFAULT_FOLDER)


def folder_picker_start(current: str) -> str:
    """Accept only a full path on a local drive. Otherwise return '' and let the dialog choose.
    Check the page's text before passing it to the dialog. Its filesystem lookup on Windows
    could connect to a remote share or open a device.
    """
    text = current.strip()
    if not text:
        return ""
    path = os.path.expanduser(text)
    # A dialog can truncate at a NUL and expose a device name that the full path hid.
    if "\0" in path or local_paths.refusal(path, folder=True):
        return ""
    return path


def picked_folder(path: str) -> str:
    """Return '' on cancellation. Use native separators so picking the saved folder again compares
    equal as text, even when Qt returns C:/x on Windows.
    """
    return os.path.normpath(path) if path else ""
