"""The app's own list of reference tools: where each one lives and what may be done with it.

Reading the list never looks for, opens, fetches or starts a tool.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date
from functools import cache
from typing import Any, Literal, get_args

from src.core.resources import resource_path
from src.core.toolkit.reference_index import ReferenceEntry, ReferenceIndex, Support, check_text

Use = Literal["run", "match", "code"]
Priority = Literal[1, 2, 3]

_MAX_BYTES = 256 * 1024
_MAX_TOOLS = 400
# The licences whose code may be copied into an MIT app when their notice is kept.
_CODE_LICENCES = ("MIT", "BSD-2", "BSD-3", "Apache-2.0", "Boost")
_LIST_KEYS = {"version", "read_on", "areas", "tools"}
_AREA_KEYS = {"id", "title"}
_TOOL_KEYS = {
    "name", "does", "area", "url", "licence", "licence_from", "licence_url", "licence_read",
    "use", "bundled", "priority", "note", "limit",
}


class BadList(ValueError):
    """The list is not one this app ships. Its words name the tool and the field."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ListedTool:
    entry: ReferenceEntry
    area: str
    licence: str
    licence_from: str
    use: tuple[Use, ...]
    bundled: bool
    priority: Priority
    note: str | None
    limit: str | None


@dataclass(frozen=True, slots=True)
class ReferenceList:
    read_on: date
    areas: tuple[tuple[str, str], ...]
    tools: tuple[ListedTool, ...]

    def index(self) -> ReferenceIndex:
        return _ListIndex(self.tools)


class _ListIndex(ReferenceIndex):
    """Finds a tool by its licence too, which an entry holds only as a link."""

    def __init__(self, tools: tuple[ListedTool, ...]) -> None:
        super().__init__(tool.entry for tool in tools)
        self._rows = tuple(
            (entry, f"{text} {tool.licence.casefold()}")
            for (entry, text), tool in zip(self._rows, tools, strict=True))


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        keys = [key for key, _value in pairs]
        doubled = next(key for key in keys if keys.count(key) > 1)
        raise BadList(f"{found.get('name', 'The list')}: {doubled} is given twice")
    return found


def _keys(value: Any, wanted: set[str], where: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise BadList(f"{where}: expected an object")
    if wrong := sorted(wanted ^ value.keys()):
        state = "missing" if wrong[0] in wanted else "not a known field"
        raise BadList(f"{where}: {wrong[0]} is {state}")
    return value


def _text(value: Any, where: str, field: str) -> str:
    try:
        check_text(value)
    except ValueError as error:
        raise BadList(f"{where}: {field}: {error}") from error
    return value


def _support(use: tuple[Use, ...]) -> Support:
    # "match" is an aim. Nothing here compared the app with the tool, so it never says "native".
    if "run" in use:
        return "external"
    return "library" if "code" in use else "unknown"


def _tool(value: Any, position: int, read_on: date, areas: set[str]) -> ListedTool:
    where = f"tool {position}"
    if type(value) is dict and type(value.get("name")) is str:
        where = value["name"]
    row = _keys(value, _TOOL_KEYS, where)
    for field in ("name", "does", "area", "licence", "licence_from"):
        _text(row[field], where, field)
    for field in ("note", "limit"):
        if row[field] is not None:
            _text(row[field], where, field)
    if row["area"] not in areas:
        raise BadList(f"{where}: area {row['area']} is not declared")
    for field in ("licence_read", "bundled"):
        if type(row[field]) is not bool:
            raise BadList(f"{where}: {field} must be true or false")
    if type(row["priority"]) is not int or row["priority"] not in get_args(Priority):
        raise BadList(f"{where}: priority must be 1, 2 or 3")

    if type(row["use"]) is not list or row["use"] != [u for u in get_args(Use) if u in row["use"]]:
        raise BadList(f"{where}: use holds run, match and code, in that order and once each")
    use = tuple(row["use"])
    if not use and row["limit"] is None:
        raise BadList(f"{where}: limit must say why use is empty")
    if "code" in use and not row["licence"].startswith(_CODE_LICENCES):
        raise BadList(f"{where}: use holds code, which the licence {row['licence']} does not allow")
    if row["bundled"]:
        for field in ("licence_read", "licence_url"):
            if not row[field]:
                raise BadList(f"{where}: a bundled tool needs {field}")
        if row["licence_url"] == row["url"]:
            raise BadList(f"{where}: licence_url must open the licence of a bundled tool")

    licence_url = row["licence_url"]
    if licence_url is None and row["licence_read"]:
        licence_url = row["url"]
    try:
        entry = ReferenceEntry(kind="tool", name=row["name"], description=row["does"],
                               source_url=row["url"], support=_support(use),
                               evidence_date=read_on)
    except ValueError as error:
        raise BadList(f"{where}: url: {error}") from error
    try:
        entry = replace(entry, licence_url=licence_url, licence_verified=row["licence_read"])
    except ValueError as error:
        raise BadList(f"{where}: licence_url: {error}") from error
    return ListedTool(
        entry=entry, area=row["area"], licence=row["licence"], licence_from=row["licence_from"],
        use=use, bundled=row["bundled"], priority=row["priority"], note=row["note"],
        limit=row["limit"])


def _read_on(value: Any) -> date:
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise BadList("The list: read_on is not a date") from error
    if day.isoformat() != value:
        raise BadList("The list: read_on must be written as year-month-day")
    return day


def _areas(value: Any) -> tuple[tuple[str, str], ...]:
    if type(value) is not list:
        raise BadList("The list: areas must be a list")
    areas: dict[str, str] = {}
    for position, item in enumerate(value, 1):
        where = f"area {position}"
        row = _keys(item, _AREA_KEYS, where)
        name = _text(row["id"], where, "id")
        if name in areas:
            raise BadList(f"{where}: the id {name} is used twice")
        areas[name] = _text(row["title"], where, "title")
    return tuple(areas.items())


def parse(data: bytes) -> ReferenceList:
    """Read the list whole, or raise BadList. One wrong tool refuses all of it."""
    if len(data) > _MAX_BYTES:
        raise BadList("The list is larger than 256 KiB")
    try:
        document = json.loads(data, object_pairs_hook=_once)
    except BadList:
        raise
    except (ValueError, RecursionError) as error:
        raise BadList("The list is not JSON") from error
    document = _keys(document, _LIST_KEYS, "The list")
    if type(document["version"]) is not int or document["version"] != 1:
        raise BadList("The list: version must be 1")
    read_on = _read_on(document["read_on"])
    areas = _areas(document["areas"])
    rows = document["tools"]
    if type(rows) is not list:
        raise BadList("The list: tools must be a list")
    if len(rows) > _MAX_TOOLS:
        raise BadList(f"The list: tools holds more than {_MAX_TOOLS}")

    declared = {area for area, _title in areas}
    tools: list[ListedTool] = []
    names: set[str] = set()
    links: set[str] = set()
    for position, row in enumerate(rows, 1):
        tool = _tool(row, position, read_on, declared)
        name, link = tool.entry.name, tool.entry.source_url
        if name in names:
            raise BadList(f"{name}: name is used twice")
        if link in links:
            raise BadList(f"{name}: url is used twice")
        names.add(name)
        links.add(link)
        tools.append(tool)
    if unused := declared - {tool.area for tool in tools}:
        raise BadList(f"area {sorted(unused)[0]} holds no tool")
    return ReferenceList(read_on, areas, tuple(tools))


@cache
def load() -> ReferenceList:
    return parse(resource_path("src", "config", "reference_tools.json").read_bytes())
