"""Job progress for a page at this computer and one on another device."""

import re

from flask_socketio import SocketIO

from src.core.redaction import Known, redact
from src.ui.web.crack_file_api import HERE

ELSEWHERE = "made-elsewhere"

# The report masker reads "connect" as a board command and "pass" as a password label.
# A pre-flash failure can itself contain an esptool diagnosis.
_PHRASES = (
    re.compile(r"^(Pre-flash backup did not pass: )"),  # FlashEngine._do_flash
    re.compile(r"^\[backup\] WARNING: could NOT detect flash size.*"
               r"(, or pass an explicit size\.)\Z"),  # FlashEngine._assumed_4mb
    re.compile(r"\b(Failed to connect to ESP(?:8266|32(?:-?[A-Z][0-9]+)?): )"),  # esptool
)
_PATH_START = re.compile(r"\\|(?<!\w)/\S|%[25]")


class ToolLines:
    def __init__(self, known: Known):
        self.known = known

    def _redact(self, text: str) -> str:
        # The report keeps paths relative to home. Mask paths before a home or user
        # name splits them and leaves the filename visible.
        if _PATH_START.search(text):
            text = redact(text, Known()).text
        return redact(text, self.known).text

    def masked(self, line: str) -> str:
        if line.startswith("$ "):
            return "$ [withheld]"
        kept = ""
        for phrase in _PHRASES:
            match = phrase.search(line)
            if not match:
                continue
            start, end = match.span(1)
            if start:
                # If the first character belongs to a password, splitting here
                # would expose the rest of its value.
                before = self._redact(line[:start + 1])
                if not before.endswith(match[1][0]):
                    break
                kept += before[:-1]
            kept += match[1]
            line = line[end:]
        return kept + self._redact(line)

    def tell(self, socketio: SocketIO, event: str, payload: dict) -> None:
        message = payload.get("message")
        here = elsewhere = payload
        if isinstance(message, str):
            safe = self.masked(message)
            here = {**payload, "masked": safe}
            elsewhere = {**here, "message": safe}
        socketio.emit(event, here, to=HERE)
        socketio.emit(event, elsewhere, to=ELSEWHERE)
