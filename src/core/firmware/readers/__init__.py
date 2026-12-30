"""Structural checks for firmware files."""


class ImageError(ValueError):
    """A broken format rule at a byte offset in the file."""

    def __init__(self, rule: str, offset: int | None, message: str):
        super().__init__(message)
        self.rule = rule
        self.offset = offset
