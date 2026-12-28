"""The values that are let through to a Qt call that reads markup, one entry per call.

Read by ``tests/test_qt_text_is_never_markup.py``. An entry is the file, the function around
the call and the source text of the value, and why it is let through. It is matched by those
three and not by line, and an entry that matches no call fails, so the list only shrinks.

``APP_OWN`` is a value the app makes itself: its own words and numbers. Every other reason is a
debt: text that came from outside, shown raw in a file that no launch reaches.

The reasons are a guide to what whoever mends a call would have to trace, read by hand, and
they can be wrong. They are not what keeps text from outside off a window a person can open:
the test fails when a launch reaches any file that holds an entry, whatever its reason.
"""

APP_OWN = "the app's own words"
_NOT_YET = "not yet: no launch reaches it; "
KINDS = {
    "AIR": _NOT_YET + "from the air",
    "BOARD": _NOT_YET + "from a board, a port or a drive",
    "ERROR": _NOT_YET + "an error's text",
    "FILE": _NOT_YET + "a file's",
    "REPLY": _NOT_YET + "a reply from the network",
    "TYPED": _NOT_YET + "what the person typed or chose",
    "TOOL": _NOT_YET + "a tool's output",
}
AIR, BOARD, ERROR, FILE, REPLY, TYPED, TOOL = (KINDS[kind] for kind in KINDS)

KNOWN: list[tuple[str, str, str, str]] = []
