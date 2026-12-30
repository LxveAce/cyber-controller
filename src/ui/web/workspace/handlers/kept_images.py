"""Show drive downloads and review one local deletion at a time."""

import re
from dataclasses import dataclass
from typing import Annotated

from src.core.firmware import kept_images as kept
from src.core.firmware import outcome
from src.core.redaction import Known, redact

from ..kit.commands import ERASES, Key, Need, Offer, Paged, Panel, Refused, Shown, Sift, Subject
from ..kit.listing import listed

panel = Panel("os-images", "kept-images", "Kept images")
MENU = ("Tools", "Devices", "OS images")
LOCAL = (Need("local", "Use this computer with remote access off."),)
USE = {"current": "Kept for reuse", "older": "Older file, not used"}


@dataclass(frozen=True)
class Browse:
    sift: Sift | None


@dataclass(frozen=True)
class Selection:
    ref: Annotated[Key, re.compile("[a-f0-9]{64}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Row:
    id: str
    name: str
    use: str
    source: str
    firmware: str
    release: str
    size: Annotated[int, Shown(unit="B")]
    fetched: Annotated[str, Shown(label="Fetched or modified (local)")]
    sha256: Annotated[str, Shown(label="Recorded SHA-256")]
    delete: Offer


@dataclass(frozen=True)
class ListResult:
    images: Annotated[Paged[Row], Shown(label="Kept images", empty="")]
    total_bytes: Annotated[int, Shown(label="Total", unit="B")]
    notice: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class Change:
    message: str


def _row(image, known):
    name = redact(image.name, known).text
    release = redact(image.release, known).text if image.release else "Unknown"
    return Row(image.ref, name, USE[image.use], image.source, image.firmware, release,
               image.size, image.fetched, image.sha256, delete.offer(ref=image.ref, label="Delete"))


def _notice(found):
    count = len(found.images)
    if not count and not (found.skipped or found.busy):
        return "No kept images."
    size = found.total_bytes
    scaled = f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB"
    text = f"{scaled} in {count} {'image' if count == 1 else 'images'}."
    if found.skipped:
        what = "entry" if found.skipped == 1 else "entries"
        text += f" Skipped {found.skipped} unsafe, incomplete or unreadable {what}."
    if found.busy:
        what = "entry" if found.busy == 1 else "entries"
        text += f" Left out {found.busy} busy {what}. Refresh kept images to check again."
    return text


@panel.query("os-images.kept", label="Refresh kept images", menu=MENU, context=("document",),
             needs=LOCAL, roles=("operator",), load="open")
def browse(call, request: Browse) -> ListResult:
    found = kept.inventory()
    known = Known.here()
    rows = [_row(image, known) for image in found.images]
    return ListResult(listed(rows, request.sift), found.total_bytes, _notice(found))


def _chosen(request):
    image = kept.selected(request.ref)
    if isinstance(image, outcome.Refused):
        raise Refused("stale" if image.why == "stale" else "conflict", image.reason)
    return image


def _subjects(call, request):
    return (Subject("kept-image", _chosen(request).ref),)


def _checked(call, request):
    image = _chosen(request)
    if Subject("kept-image", image.ref).encode() not in call.subjects:
        raise Refused("stale", "The selection changed. Refresh kept images.")
    return image


def _review(call, request):
    image = _checked(call, request)
    row = _row(image, Known.here())
    details = [row.name, row.use, row.source, row.firmware, f"Release {row.release}",
               f"{row.size} B", f"{row.fetched} (local)"]
    if image.use == "older":
        question = "Permanently delete this older file? The app no longer uses it."
    else:
        details.append(f"Recorded SHA-256 {row.sha256}")
        question = ("Permanently delete this kept image and its record? Download it again "
                    "before using it offline. Your local files, prepared copies and drives "
                    "stay unchanged.")
    return "\n".join(filter(None, [*details, question]))


@panel.action("os-images.delete-kept", ERASES, label="Delete kept image", menu=MENU,
              context=("document",), needs=LOCAL, classify=lambda call, request: ({ERASES}, set()),
              subjects=_subjects, review=_review)
def delete(call, request: Selection) -> Change:
    image = _checked(call, request)
    result = kept.remove(image)
    if isinstance(result, outcome.Refused):
        raise Refused("stale" if result.why == "stale" else "conflict", result.reason)
    if result.record_left:
        return Change("Image deleted. Its record and folder remain.")
    if result.folder_left:
        return Change("Image and record deleted. The folder remains.")
    if image.use == "older":
        return Change("Older file deleted.")
    return Change("Kept image and record deleted.")
