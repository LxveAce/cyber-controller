"""Offline accessory references for M5Stack Cardputer hosts."""

from dataclasses import dataclass

from .board_sources import BoardLink, board_references


@dataclass(frozen=True)
class ExpansionCard:
    name: str
    description: str
    source: BoardLink
    licence: BoardLink


@dataclass(frozen=True)
class ExpansionReference:
    card: ExpansionCard | None = None
    host_links: tuple[BoardLink, ...] = ()
    mismatch: str = ""


def _card(
    name: str, description: str, repository: str, commit: str, licence: str, credit: str
) -> ExpansionCard:
    root = f"https://github.com/valleytechsolutions/{repository}"
    return ExpansionCard(
        name,
        description,
        BoardLink(f"{name} project", f"{root}/tree/{commit}", credit),
        BoardLink(licence, f"{root}/blob/{commit}/LICENSE", credit),
    )


_PALPACK = _card(
    "PALPack",
    "The PALPack expansion board adds radio and GPS options to the Cardputer ADV.",
    "PALPack",
    "bd19cf0d2848e7c1b2eb7a1006023b215c34d370",
    "CERN-OHL-S-2.0",
    "Valleytech Custom Solutions (Your Pal Kal)",
)
_V1 = _card(
    "CardConverter V1",
    "The original CardConverter is a breakout adapter for the Cardputer ADV.",
    "CardConverter",
    "560548d80a0b06f56f3e4aad2c0be9474f077011",
    "CC BY-NC-SA 4.0",
    "Kal",
)
_V2 = _card(
    "CardConverter V2",
    "CardConverter V2 is an expansion adapter for the Cardputer ADV and Cardputer Zero.",
    "CardConverter-V2",
    "bbc936aef3825bd9cc087c377103debb0a2c2447",
    "Custom noncommercial v1",
    "Valleytech Custom Solutions",
)
_ADV = ("cardputer adv", "cardputer-adv")
_ZERO = ("cardputer zero", "cardputerzero")
_ACCESSORIES = {
    "palpack": {"": (_PALPACK, _ADV)},
    "cardconverter": {"1": (_V1, _ADV), "2": (_V2, _ADV + _ZERO)},
}


def expansion_reference(
    accessory: str, host: str, host_revision: str, accessory_revision: str = ""
) -> ExpansionReference:
    """Look up PALPack without a revision, or CardConverter with revision 1 or 2."""
    revisions = _ACCESSORIES.get(accessory.strip().lower()) if accessory.isascii() else None
    if revisions is None:
        return ExpansionReference(mismatch="No record for this accessory.")
    revision = accessory_revision.strip().lower()
    revision = {"v1": "1", "v2": "2"}.get(revision, revision)
    if revision not in revisions:
        if not revision:
            return ExpansionReference(mismatch="Enter CardConverter revision 1 or 2.")
        return ExpansionReference(mismatch="No record matches this accessory revision.")

    board = board_references("M5Stack", host, host_revision)
    if board.mismatch:
        return ExpansionReference(mismatch=board.mismatch)
    card, hosts = revisions[revision]
    if host.strip().lower() not in hosts:
        return ExpansionReference(mismatch="The accessory source does not list this host.")
    return ExpansionReference(card, board.links)
