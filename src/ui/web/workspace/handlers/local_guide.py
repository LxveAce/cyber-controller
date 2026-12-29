import re
from dataclasses import dataclass
from typing import Annotated

from src.core.resources import resource_path
from src.ui.web.help_api import read_bundled
from src.version import __version__

from ..kit.commands import READ, Key, Limit, Offer, Panel, Shown, Text

panel = Panel("help", "offline", "Offline guide and credits", above="launch")
DOCUMENTS = {
    "guide": "Workspace guide",
    "howto": "How-to",
    "user": "User Guide",
    "recon": "Recon guide",
    "terms": "Terms of service and use",
}
SECTION_ID = re.compile(r"(?:" + "|".join(DOCUMENTS) + r")\.[0-9]{1,2}|about")
HEADING = re.compile(r" {0,3}#{1,2}[ \t]+(.*)")


@dataclass(frozen=True)
class Ask:
    find: Annotated[Text, Limit(1, 100)] | None
    section: Annotated[Key, SECTION_ID, Shown(hidden=True)] | None


@dataclass(frozen=True)
class Section:
    id: str
    heading: str
    body: str


@dataclass(frozen=True)
class Entry:
    id: str
    document: str
    heading: str
    excerpt: str
    open: Offer


@dataclass(frozen=True)
class Credit:
    id: str
    component: str
    author: str
    licence: str
    use: str


@dataclass(frozen=True)
class Reading:
    build: str
    status: str
    matches: list[Entry]
    title: str
    passage: Annotated[str, Shown(view="guide-text")]
    credits: Annotated[list[Credit], Shown(empty="Open About and licence for the credits.")]
    licence: Annotated[str, Shown(view="guide-text")]
    about: Offer
    browse: Offer


CREDITS = (
    Credit("app", "Cyber Controller", "LxveAce", "MIT", "Desktop workspace"),
    Credit("flask", "Flask", "Pallets", "BSD-3-Clause", "Serves workspace pages"),
    Credit("server", "Flask-SocketIO", "Miguel Grinberg", "MIT", "Sends live updates"),
    Credit("client", "Bundled Socket.IO client", "Socket.IO team", "MIT",
           "Receives live updates in the browser"),
)
ABOUT = Section("about", "About Cyber Controller",
                f"Cyber Controller {__version__} by LxveAce\n"
                "Workspace parts only. Firmware, tools and libraries keep their own licences. "
                "Their authors do not endorse Cyber Controller.")


def sections(kind: str, text: str) -> list[Section]:
    result = []
    heading = None
    lines = []
    fence = ""
    for line in text.splitlines(keepends=True):
        marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif not fence and (title := HEADING.match(line)):
            if heading is not None:
                result.append(Section(f"{kind}.{len(result)}", heading, "".join(lines)))
                lines = []
            heading = re.sub(r"[ \t]+#+$", "", title[1].rstrip()).strip()
        lines.append(line)
    result.append(Section(f"{kind}.{len(result)}", heading or DOCUMENTS[kind], "".join(lines)))
    return result


def _excerpt(text: str, find: str) -> str | None:
    for line in text.splitlines():
        folded = line.casefold()
        offset = folded.find(find)
        if offset < 0:
            continue
        if len(line) <= 140:
            return line
        # A folded character can occupy more than one position, as in Straße.
        if len(folded) != len(line):
            for index, char in enumerate(line):
                offset -= len(char.casefold())
                if offset < 0:
                    offset = index
                    break
        context = max(0, 140 - len(find)) // 2
        start = max(0, min(offset - context, len(line) - 140))
        return line[start:start + 140]
    return None


def _licence() -> str:
    try:
        text = resource_path("LICENSE").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    # An installed package can share its parent folder with another project's LICENSE.
    return text if re.search(r"^Copyright[ \t]+.*\bLxveAce\b", text, re.MULTILINE) else ""


def _matches(find: str, licence: str):
    hits = []
    missing = []
    for kind, title in DOCUMENTS.items():
        try:
            text = read_bundled(kind)
        except (OSError, UnicodeDecodeError):
            text = ""
        if not text.strip():
            missing.append(f"The {title} is not in this copy of the app.")
            continue
        for section in sections(kind, text):
            if find:
                excerpt = _excerpt(section.body + "\n" + section.heading, find)
                if excerpt is None:
                    continue
            else:
                excerpt = next((line[:140] for line in section.body.splitlines()
                                if line.strip() and not HEADING.match(line)), "")
            hits.append((section, title, excerpt))
    if find:
        credits = "\n".join(f"{c.component} · {c.author} · {c.licence} · {c.use}" for c in CREDITS)
        excerpt = _excerpt(credits + "\n" + licence, find)
        if excerpt is not None:
            hits.append((ABOUT, "About and licence", excerpt))
    return hits, missing


@panel.query("offlineGuide.read", label="Read offline guide", menu=("Help", "Offline"),
             context=("document",), load="edit", classify=lambda call, request: ({READ}, set()))
def read(call, request: Ask) -> Reading:
    find = (request.find or "").strip().casefold()
    licence = _licence()
    hits, missing = _matches(find, licence)
    if request.section == "about":
        selected = ABOUT
    else:
        selected = next((s for s, _, _ in hits if s.id == request.section),
                        hits[0][0] if hits else None)
    rows = [
        Entry(s.id, title, s.heading, excerpt,
              read.select(section=s.id, current=s == selected, label="Read"))
        for s, title, excerpt in hits
    ]
    if not rows:
        status = "No passage found. Clear the search to browse."
    elif find:
        status = "1 passage matches." if len(rows) == 1 else f"{len(rows)} passages match."
    else:
        count = len(DOCUMENTS) - len(missing)
        passages = "passage" if len(rows) == 1 else "passages"
        documents = "document" if count == 1 else "documents"
        status = f"{len(rows)} {passages} in {count} {documents}."
    if not licence:
        missing.append("The full licence is not in this copy of the app.")
    about = selected == ABOUT
    return Reading(
        __version__, " ".join([status, *missing]), rows,
        selected.heading if selected else "", selected.body if selected else "",
        list(CREDITS) if about else [], licence if about else "",
        read.select(section="about", label="About and licence", current=about),
        read.select(section=None, label="Browse guides"),
    )
