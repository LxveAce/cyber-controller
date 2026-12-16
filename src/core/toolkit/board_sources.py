"""Offline Cardputer revision lookup. The guide pins its board library separately."""

from dataclasses import dataclass


@dataclass(frozen=True)
class BoardLink:
    label: str
    url: str
    attribution: str


@dataclass(frozen=True)
class BoardReferences:
    links: tuple[BoardLink, ...] = ()
    mismatch: str = ""


_CREDIT = "Kal (Your Pal Kal) / Valleytech Solutions"
_GUIDE = BoardLink(
    "BWM Technical Reference Guide (catalogue source)",
    "https://github.com/valleytechsolutions/BWM-Technical-Reference-Guide/blob/"
    "8262dee69f1f2175eecc481ca49598b6163dff73/data/library-source.json",
    f"{_CREDIT}. App code under MIT. Original guide material under CC BY 4.0.",
)
_PINOUTS = (
    "https://github.com/valleytechsolutions/black-wire-pinouts/blob/"
    "c74040348e3dfbc0fb4f99bc94ddc41c3194fdea/boards/m5stack/"
)


def _pinout(board: str, revision: str, record: str) -> BoardLink:
    return BoardLink(
        f"Black Wire Pinouts for M5Stack {board} ({revision})",
        f"{_PINOUTS}{record}/README.md",
        f"{_CREDIT}. Original catalogue under CC BY 4.0. Manufacturer artwork excluded.",
    )


_V11 = _pinout("Cardputer v1.1", "K132-V11", "esp32-s3/cardputer-v1-1--084cf66d")
_ADV = {"k132-adv": _pinout("Cardputer-Adv", "K132-Adv", "esp32-s3/cardputer-adv--52772803")}
_ZERO = {
    revision.lower(): _pinout(
        "CardputerZero", revision, "raspberry-pi-cm0/cardputerzero--f53c0029"
    )
    for revision in ("C154-V1", "C154", "C154-B", "C155", "C155-B")
}
_M5STACK = {
    "cardputer": {
        "k132": _pinout("Cardputer", "K132", "source-collection/cardputer--dc0288bf"),
        "k132-v11": _V11,
    },
    "cardputer v1.1": {"k132-v11": _V11},
    "cardputer-adv": _ADV,
    "cardputer adv": _ADV,
    "cardputerzero": _ZERO,
    "cardputer zero": _ZERO,
}


def _key(text: str) -> str:
    return text.strip().lower() if text.isascii() else ""


def board_references(manufacturer: str, board: str, revision: str) -> BoardReferences:
    """Match a board and its printed revision code without guessing from a partial name."""
    if _key(manufacturer) != "m5stack":
        return BoardReferences(mismatch="No records for this manufacturer.")
    revisions = _M5STACK.get(_key(board))
    if revisions is None:
        return BoardReferences(mismatch="No record for this board.")
    if not revision.strip():
        return BoardReferences(mismatch="Enter the revision printed on the board.")
    link = revisions.get(_key(revision))
    if link is None:
        return BoardReferences(mismatch="No record matches this board and revision.")
    return BoardReferences(links=(link, _GUIDE))
