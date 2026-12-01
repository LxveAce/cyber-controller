"""How a board's ESP-IDF console splits the line it reads into words."""

from __future__ import annotations


def console_words(line: str) -> list[str] | None:
    """The words of *line* as the board's console splits them (esp_console_split_argv, as
    ESP-IDF's esp_console.h documents it): at spaces; a word in double quotes keeps its spaces
    and loses its quotes; a backslash before a backslash, a quote or a space stands for that
    character. None for a line that documentation does not say how it splits: a quote left
    open, a quote inside a word, any other backslash."""
    words: list[str] = []
    word: str | None = None
    quoted = False
    at = 0
    while at < len(line):
        char = line[at]
        if char == "\\":
            if line[at + 1:at + 2] not in ("\\", '"', " "):
                return None
            word = (word or "") + line[at + 1]
            at += 2
            continue
        if quoted and char == '"':
            if line[at + 1:at + 2] not in ("", " "):
                return None
            words.append(word)
            word, quoted = None, False
        elif quoted:
            word += char
        elif char == '"':
            if word is not None:
                return None
            word, quoted = "", True
        elif char == " ":
            if word is not None:
                words.append(word)
            word = None
        else:
            word = (word or "") + char
        at += 1
    if quoted:
        return None
    return words if word is None else words + [word]
