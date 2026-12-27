"""Read version-specific evidence for the lines a flash program can print."""

import ast
import json
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path, PureWindowsPath

from src.core.firmware import toolrun
from src.core.firmware.backend import Commit, Stages
from src.core.flash_core import _plain
from src.core.tool_process import RawLine

ROOT = Path(__file__).resolve().parents[1]
GROUPS = ("before", "writing", "stopped_before", "after_stop")
_PROJECT = ROOT.parents[2]
_PLAIN = "src/core/flash_core.py:_plain"
_PROCESS = (
    "src/core/tool_process.py:_pass_on",
    "src/core/tool_process.py:_as_names",
    "src/core/tool_process.py:run",
)
_STREAM = _PROCESS + (
    "src/core/flash_core.py:_tool_environment",
    _PLAIN,
    "src/core/flash_core.py:_run_stream",
)
WRAPPERS: Mapping[str, tuple[str, ...]] = {
    "esptool": _STREAM + (
        "src/core/flash_core.py:_in_the_names_of_5",
        "src/core/flash_core.py:esptool_argv",
        "src/app.py:main",
        "src/app.py:_run_bundled_esptool",
        "src/core/cyd_detect.py:_flash_probe",
    ),
    "realtek": _PROCESS + ("src/core/backends/rtl8720_backend.py:_run_stream",),
    "qflipper": _STREAM,
    "dfuutil": _STREAM,
    "ccbsl": _STREAM,
    "hackrf": _STREAM,
    "nrfutil": _STREAM,
    "adafruit-nrfutil": _STREAM,
}


class BadTable(ValueError):
    """Names the file, version, line and reason for refusing the evidence."""


@dataclass(frozen=True)
class SourceAt:
    excerpt: str
    fixed: str
    reading: Mapping[str, str]


@dataclass(frozen=True)
class Line:
    pattern: str
    example: str
    on: tuple[str, ...]
    said: tuple[str, ...] = ()
    source: SourceAt | None = None


@dataclass(frozen=True)
class Version:
    commands: tuple[str, ...]
    wrappers: Mapping[str, str]
    before: tuple[Line, ...]
    writing: tuple[Line, ...]
    stopped_before: tuple[Line, ...]
    after_stop: tuple[Line, ...]
    proves_nothing: tuple[str, ...] = ()

    def stages(self) -> dict[str, Stages]:
        return {
            command: Stages(**{
                group: tuple(row.pattern for row in getattr(self, group) if command in row.on)
                for group in GROUPS
            }) for command in self.commands
        }


@dataclass(frozen=True)
class Table:
    tool: str
    versions: Mapping[str, Version]


@dataclass(frozen=True)
class Recording:
    shape: int
    tool: str
    version: str
    platform: str
    made_by: str
    command: str
    argv: tuple[str, ...]
    board: str
    end: int | str
    gone: bool
    shows: str
    lines: tuple[str, ...]


@dataclass(frozen=True)
class Simulation:
    tool: str
    version: str
    case: str
    command: str
    exit: int
    touched: bool
    answer: str
    lines: tuple[tuple[str, str], ...]


class _Object(dict):
    # Keep duplicates until the enclosing version and line are known.
    def __init__(self, pairs):
        super().__init__(pairs)
        counts = Counter(key for key, _ in pairs)
        self.duplicates = [key for key, count in counts.items() if count > 1]


def _read(path, where):
    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_Object)
    except (OSError, ValueError) as error:
        raise BadTable(f"{where} rule 11 cannot read JSON: {error}") from error


def _object(value, where, required=None, optional=(), missing_rule=11):
    if not isinstance(value, _Object):
        raise BadTable(f"{where} rule 11 expected an object")
    if value.duplicates:
        raise BadTable(f"{where} rule 11 repeated keys {sorted(value.duplicates)}")
    if required is not None:
        extra = value.keys() - set(required) - set(optional)
        missing = set(required) - value.keys()
        if extra:
            raise BadTable(f"{where} rule 11 unknown keys {sorted(extra)}")
        if missing:
            raise BadTable(f"{where} rule {missing_rule} missing keys {sorted(missing)}")
    return value


def _shape(data, where):
    if type(data["shape"]) is not int or data["shape"] != 1:
        raise BadTable(f"{where} rule 11 expected shape 1")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _strings(values, where):
    if not isinstance(values, list) or not all(map(_text, values)):
        raise BadTable(f"{where} rule 11 expected a list of nonempty strings")
    return tuple(values)


def _exact(number, where):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", number):
        raise BadTable(f"{where} rule 1 expected an exact version")


def _safe_name(name):
    return (name not in ("", ".", "..") and not re.search(r"[/\\:\x00]", name)
            and not PureWindowsPath(name).is_reserved())


def _under(root, parts, where):
    path = root
    for part in parts:
        if not _safe_name(part):
            raise BadTable(f"{where} rule 3 invalid path component {part!r}")
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise BadTable(f"{where} rule 3 linked path {path}")
    return path


def _evidence(root, ref, folder, tool, number, where):
    parts = ref.split("/")
    if parts[:-1] != [folder, tool, number] or not parts[-1].endswith(".json"):
        raise BadTable(f"{where} rule 3 invalid {folder} path {ref!r}")
    return _under(root, parts, f"{where} {ref}")


def _excerpt(path, tool, number, where):
    where = f"{where} {path}"
    data = _object(_read(path, where), where, (
        "shape", "tool", "version", "repository", "tag", "commit", "path", "first", "last",
        "sha256", "prints",
    ), missing_rule=5)
    _shape(data, where)
    if data["tool"] != tool or data["version"] != number:
        raise BadTable(f"{where} rule 5 excerpt belongs to another tool or version")
    for key in ("repository", "tag", "path", "commit", "sha256", "prints"):
        if not _text(data[key]):
            raise BadTable(f"{where} rule 5 expected nonempty {key}")
    for key, size in (("commit", 40), ("sha256", 64)):
        if not re.fullmatch(rf"[0-9a-fA-F]{{{size}}}", data[key]):
            raise BadTable(f"{where} rule 5 expected {size} hex digits in {key}")
    first, last = data["first"], data["last"]
    if type(first) is not int or type(last) is not int or not 1 <= first <= last:
        raise BadTable(f"{where} rule 5 invalid first or last line")
    prints = data["prints"]
    if prints.splitlines() != [prints]:
        raise BadTable(f"{where} rule 5 prints must be one line")
    return prints


def _delivered(text, where):
    # The runner normalizes CR and LF, but preserves other Unicode separators.
    if "\r" in text or "\n" in text:
        raise BadTable(f"{where} rule 4 unexpected CR or LF")


def _plain_lines(values, where):
    if not isinstance(values, list) or not all(isinstance(s, str) for s in values):
        raise BadTable(f"{where} rule 11 expected a list of lines")
    for index, text in enumerate(values):
        _delivered(text, f"{where}[{index}]")
    return tuple(values)


def _recording(path, tool, number, commands, where):
    where = f"{where} {path}"
    data = _object(_read(path, where), where, {field.name for field in fields(Recording)})
    _shape(data, where)
    if data["tool"] != tool or data["version"] != number:
        raise BadTable(f"{where} rule 4 recording belongs to another tool or version")
    if data["command"] not in commands:
        raise BadTable(f"{where} rule 4 unknown command {data['command']!r}")
    for key in ("platform", "made_by", "board"):
        if not _text(data[key]):
            raise BadTable(f"{where} rule 11 expected nonempty {key}")
    if type(data["end"]) is not int and not _text(data["end"]):
        raise BadTable(f"{where} rule 11 expected an exit code or reason")
    if type(data["gone"]) is not bool or data["shows"] not in ("not begun", "begun", "not told"):
        raise BadTable(f"{where} rule 11 invalid gone or shows")
    lines = _plain_lines(data["lines"], f"{where} lines")
    return Recording(**(data | {"argv": _strings(data["argv"], where), "lines": lines}))


def _function_exists(name):
    file, _, function = name.partition(":")
    if not (file.startswith("src/") and file.endswith(".py") and function.isidentifier()):
        return False
    try:
        path = _under(_PROJECT, file.split("/"), name)
    except BadTable:
        return False
    if not path.is_file():
        return False
    module = ast.parse(path.read_bytes(), filename=file)
    return any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function
               for node in module.body)


def _line(data, commands, root, tool, number, where, hear):
    _object(data, where, ("pattern", "example", "on"), ("said", "source"))
    pattern, example = data["pattern"], data["example"]
    on = _strings(data["on"], where)
    if not on or set(on) - set(commands):
        raise BadTable(f"{where} rule 11 expected commands of this version in on")
    if not isinstance(pattern, str) or not isinstance(example, str):
        raise BadTable(f"{where} rule 11 expected a pattern and example as strings")
    _delivered(example, f"{where} example")
    if hear(example) != example:
        raise BadTable(f"{where} rule 4 example must be the text after _plain")
    said = _strings(data.get("said", []), where)
    if not said and "source" not in data:
        raise BadTable(f"{where} rule 2 no recording or source")
    unproven = set(on)
    for ref in said:
        path = _evidence(root, ref, "said", tool, number, where)
        recording = _recording(path, tool, number, commands, where)
        if recording.command not in on:
            raise BadTable(f"{where} rule 4 unrelated command in {ref}")
        if example not in map(hear, recording.lines):
            raise BadTable(f"{where} rule 4 example absent from {ref}. "
                           "If numbers differ, use separate rows with one example per command")
        unproven.discard(recording.command)
    source = None
    if "source" in data:
        item = _object(data["source"], where, ("excerpt", "fixed", "reading"))
        ref, fixed = item["excerpt"], item["fixed"]
        if not isinstance(ref, str):
            raise BadTable(f"{where} rule 3 expected an excerpt path")
        path = _evidence(root, ref, "sources", tool, number, where)
        prints = _excerpt(path, tool, number, where)
        if not _text(fixed) or fixed not in prints or fixed not in example:
            raise BadTable(f"{where} rule 6 fixed text must occur in {ref} and example")
        reading = _object(item["reading"], where)
        for command in commands:
            if not _text(reading.get(command)):
                raise BadTable(f"{where} rule 7 no reading for {command}")
            if not re.search(r"\bnot\s+reached\b", reading[command], re.IGNORECASE):
                unproven.discard(command)
        if reading.keys() - set(commands):
            raise BadTable(f"{where} rule 11 unknown command in reading")
        source = SourceAt(ref, fixed, dict(reading))
    if unproven:
        reason = " and the reading says 'not reached'" if source else ""
        raise BadTable(f"{where} rule 4 no recording for {sorted(unproven)}{reason}")
    return Line(pattern, example, on, said, source)


def _check_patterns(lines, proves_nothing, where):
    for group, rows in lines.items():
        others = [(key, i, row) for key in lines if key != group
                  for i, row in enumerate(lines[key])]
        for index, line in enumerate(rows):
            at = f"{where} {group}[{index}]"
            try:
                matches = re.compile(line.pattern).fullmatch
            except (re.error, OverflowError) as error:
                raise BadTable(f"{at} rule 9 invalid pattern: {error}") from error
            if not matches(line.example):
                raise BadTable(f"{at} rule 9 misses its own example {line.example!r}")
            if matches(""):
                raise BadTable(f"{at} rule 9 matches the empty line")
            for key, i, other in others:
                if ({group, key} == {"before", "after_stop"}
                        and line.pattern == other.pattern and line.example == other.example
                        and set(line.on) == set(other.on)):
                    continue
                if matches(other.example):
                    raise BadTable(f"{at} rule 9 matches {key}[{i}] example {other.example!r}")
            for position, text in enumerate(proves_nothing):
                if matches(text):
                    raise BadTable(f"{at} rule 9 matches proves_nothing[{position}]")


def ending(code, gone, lines, hear=_plain):
    """Only tool output is recorded. Echoes and notices lose their types in JSON."""
    printed = tuple(RawLine(hear(text), True) for text in lines)
    if isinstance(code, str):
        return toolrun.CutShort(code, (), gone=gone, printed=printed)
    return (toolrun.Ended if gone else toolrun.NotSeenGone)(code, (), printed=printed)


def _check_run(run, version, ref, where, hear):
    stages = version.stages()
    command = stages[run.command]
    if toolrun._table_of(stages, run.argv) is not command:
        raise BadTable(f"{where} rule 13 argv does not select {run.command}")
    end = ending(run.end, run.gone, run.lines, hear)
    stop = next((i for i, line in enumerate(end.printed)
                 if toolrun._fits(line, command.stopped_before)), len(end.printed))
    for group, lines in (("before", end.printed[:stop]), ("after_stop", end.printed[stop + 1:])):
        for index, row in enumerate(getattr(version, group)):
            if ref in row.said and not any(line.text == row.example for line in lines):
                raise BadTable(f"{where} rule 4 no example in position {group}[{index}]")
    answer = toolrun.commit_of(end, stages, run.argv)
    if answer.value != run.shows:
        raise BadTable(f"{where} rule 13 {answer.value} contradicts {run.shows}")


def _version(data, root, tool, number, required, where):
    _object(data, where, ("commands", "wrappers", *GROUPS), ("proves_nothing",))
    commands = _strings(data["commands"], where)
    if not commands:
        raise BadTable(f"{where} rule 11 expected commands")
    wrappers = _object(data["wrappers"], where)
    hear = _plain if _PLAIN in required else str
    lines = {}
    for group in GROUPS:
        if not isinstance(data[group], list):
            raise BadTable(f"{where} rule 11 expected a list for {group}")
        lines[group] = tuple(
            _line(row, commands, root, tool, number, f"{where} {group}[{index}]", hear)
            for index, row in enumerate(data[group])
        )

    missing = set(required) - wrappers.keys()
    if missing and any(line.source for rows in lines.values() for line in rows):
        raise BadTable(f"{where} wrappers rule 8 unread wrappers {sorted(missing)}")
    for name, description in wrappers.items():
        if not _text(description) or not _function_exists(name):
            raise BadTable(f"{where} wrappers rule 8 missing function or reading for {name}")

    raw = _plain_lines(data.get("proves_nothing", []), f"{where} proves_nothing")
    neutral = tuple(map(hear, raw))
    _check_patterns(lines, neutral, where)
    uncovered = set(commands) - {cmd for line in lines["writing"] for cmd in line.on}
    if uncovered:
        raise BadTable(f"{where} commands rule 10 no writing line for {sorted(uncovered)}")

    version = Version(commands, dict(wrappers), **lines, proves_nothing=neutral)
    folder = _under(root, ("said", tool, number), where)
    for path in sorted(folder.glob("*.json")):
        _under(folder, (path.name,), where)
        run = _recording(path, tool, number, commands, where)
        _check_run(run, version, path.relative_to(root).as_posix(), f"{where} {path}", hear)
    return version


def load(path: Path, *, root: Path = ROOT, wrappers=WRAPPERS) -> Table:
    where = f"{path} version unknown line table"
    _under(path.parent, (path.name,), where)
    data = _read(path, where)
    versions = data.get("versions") if isinstance(data, dict) else None
    if isinstance(versions, dict):
        where = f"{path} version {list(versions)} line table"
    _object(data, where, ("shape", "tool", "versions"))
    _shape(data, where)
    tool = data["tool"]
    if not _text(tool) or tool not in wrappers or path.name != f"{tool}.json":
        raise BadTable(f"{where} rule 12 unknown tool or mismatched filename for {tool!r}")
    result = {}
    for number, value in _object(versions, where).items():
        at = f"{path} version {number!r} line"
        _exact(number, f"{at} versions")
        result[number] = _version(value, root, tool, number, wrappers[tool], at)
    return Table(tool, result)


def _files(root, folder):
    where = f"{root / folder} version unknown line folder"
    base = _under(root, (folder,), where)
    if not base.exists():
        return
    depth = {"proofs": 1, "simulated": 2}.get(folder, 3)

    def walk(directory):
        for path in sorted(directory.iterdir()):
            _under(directory, (path.name,), where)
            if path.is_dir():
                if path.name == "__pycache__":
                    continue
                if directory == base and folder != "proofs" and path.name not in WRAPPERS:
                    raise BadTable(f"{where} rule 12 unknown tool folder {path}")
                yield from walk(path)
            elif path.relative_to(root).as_posix() != "proofs/table.py":
                if len(path.relative_to(base).parts) != depth or path.suffix != ".json":
                    raise BadTable(f"{where} rule 3 misplaced file {path}")
                yield path

    yield from walk(base)


def _simulated(path, tool, number, version):
    where = f"{path} version {number!r} line simulation"
    data = _object(_read(path, where), where, ("tool", "version", "provenance", "runs"),
                   ("paths", "esp-pylib"))
    if data["tool"] != tool or data["version"] != number:
        raise BadTable(f"{where} rule 4 simulation belongs to another tool or version")
    for key in ("provenance", "paths", "esp-pylib"):
        if key in data and not _text(data[key]):
            raise BadTable(f"{where} rule 11 expected nonempty {key}")
    if not isinstance(data["runs"], list):
        raise BadTable(f"{where} rule 11 expected a list of runs")
    answers = {commit.value for commit in Commit}
    cases = set()
    for index, raw in enumerate(data["runs"]):
        at = f"{where} runs[{index}]"
        run = _object(raw, at, ("case", "command", "exit", "touched", "answer", "lines"))
        if run["command"] not in version.commands:
            raise BadTable(f"{at} rule 4 unknown command")
        key = run["case"], run["command"]
        if not _text(run["case"]) or key in cases:
            raise BadTable(f"{at} rule 11 missing or repeated case {key}")
        cases.add(key)
        if (type(run["exit"]) is not int or type(run["touched"]) is not bool
                or not _text(run["answer"]) or run["answer"] not in answers):
            raise BadTable(f"{at} rule 11 invalid exit, touched or answer")
        if run["answer"] != "not told" and run["touched"] != (run["answer"] == "begun"):
            raise BadTable(f"{at} rule 13 touch contradicts answer")
        if not isinstance(run["lines"], list) or not run["lines"]:
            raise BadTable(f"{at} rule 11 expected lines")
        lines = []
        for i, pair in enumerate(run["lines"]):
            if (not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[1], str)
                    or pair[0] not in (*GROUPS, "none", "proves_nothing")):
                raise BadTable(f"{at} rule 11 invalid lines[{i}]")
            _delivered(pair[1], f"{at} lines[{i}]")
            lines.append(tuple(pair))
        yield Simulation(tool, number, **(run | {"lines": tuple(lines)}))
    missing = answers - {run["answer"] for run in data["runs"]}
    if missing:
        raise BadTable(f"{where} rule 13 missing answers {sorted(missing)}")


def _catalog(root):
    result = {}
    for path in _files(root, "proofs"):
        table = load(path, root=root)
        result[table.tool] = table
    versions = {(tool, number): version for tool, table in result.items()
                for number, version in table.versions.items()}
    cited = {row.source.excerpt for version in versions.values() for group in GROUPS
             for row in getattr(version, group) if row.source}
    runs = []
    for path in _files(root, "said"):
        tool, number = path.parent.parent.name, path.parent.name
        where = f"{path} version {number!r} line recording"
        _exact(number, where)
        if tool not in result or number not in result[tool].versions:
            raise BadTable(f"{where} rule 4 no table for {tool} has version {number}")
        commands = result[tool].versions[number].commands
        runs.append(_recording(path, tool, number, commands, where))
    for path in _files(root, "sources"):
        number = path.parent.name
        where = f"{path} version {number!r} line evidence"
        _exact(number, where)
        _excerpt(path, path.parent.parent.name, number, where)
        if path.relative_to(root).as_posix() not in cited:
            raise BadTable(f"{where} rule 4 uncited source")
    simulated = []
    for path in _files(root, "simulated"):
        key = path.parent.name, path.stem
        _exact(path.stem, str(path))
        if key not in versions:
            raise BadTable(f"{path} rule 4 no table for simulation {key}")
        simulated.extend(_simulated(path, *key, versions[key]))
    return result, runs, simulated


def tables(root: Path = ROOT) -> dict[str, Table]:
    return _catalog(root)[0]


def recordings(root: Path = ROOT) -> list[Recording]:
    return _catalog(root)[1]


def simulations(root: Path = ROOT) -> list[Simulation]:
    tables, _, runs = _catalog(root)
    expected = {(tool, number) for tool, table in tables.items() for number in table.versions}
    missing = expected - {(run.tool, run.version) for run in runs}
    if missing or not runs:
        raise BadTable(f"{root} rule 13 missing simulations for {sorted(missing)}")
    return runs
