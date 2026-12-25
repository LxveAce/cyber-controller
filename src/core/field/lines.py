from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Line:
    ord: int
    text: str | None
    raw: bytes | None = None
    ended: bool = True

    def __post_init__(self):
        if (self.text is None) == (self.raw is None):
            raise ValueError("a line needs exactly one of text or raw bytes")
        if not self.ended and self.text is not None:
            raise ValueError("a torn line must keep its raw bytes")
