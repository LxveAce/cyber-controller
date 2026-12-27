"""A proof must account for the command, the printed line and the exact release."""

import json
import os
import re

import pytest

from tests.golden.flash.proofs import table

RUN = "src/core/tool_process.py:run"
WRAPPERS = {"demo": (RUN,)}
SOURCE = "sources/demo/1.2.0/send.json"
SAID = "said/demo/1.2.0/no-port.json"


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def proof(tmp_path, monkeypatch):
    monkeypatch.setitem(table.WRAPPERS, "demo", (RUN,))
    save(tmp_path / SOURCE, {
        "shape": 1, "tool": "demo", "version": "1.2.0", "repository": "example/demo",
        "tag": "v1.2.0", "commit": "a" * 40, "path": "send.py", "first": 5, "last": 8,
        "sha256": "b" * 64, "prints": "Block %d sent",
    })
    save(tmp_path / SAID, {
        "shape": 1, "tool": "demo", "version": "1.2.0", "platform": "test",
        "made_by": "Invented for this test", "command": "write", "argv": ["demo", "write", "P1"],
        "board": "none", "end": 1, "gone": True, "shows": "not begun",
        "lines": ["No port P1"],
    })
    version = {
        "commands": ["write"], "wrappers": {RUN: "replaces paths with names"},
        "before": [], "after_stop": [],
        "writing": [{
            "pattern": r"Block \d+ sent", "example": "Block 1 sent", "on": ["write"],
            "source": {"excerpt": SOURCE, "fixed": " sent", "reading": {"write": "after send"}},
        }],
        "stopped_before": [{
            "pattern": "No port .+", "example": "No port P1", "on": ["write"], "said": [SAID],
        }],
    }
    return {"shape": 1, "tool": "demo", "versions": {"1.2.0": version}}


@pytest.fixture
def version(proof):
    return proof["versions"]["1.2.0"]


def read(root, proof):
    path = root / "proofs/demo.json"
    save(path, proof)
    return table.load(path, root=root, wrappers=WRAPPERS)


def refused(root, proof, rule, *details):
    with pytest.raises(table.BadTable, match=rf"\brule {rule}\b") as caught:
        read(root, proof)
    message = str(caught.value)
    assert "demo.json" in message and "line" in message and "version" in message
    for detail in (*proof.get("versions", {}), *details):
        assert detail in message


def test_load_preserves_the_exact_evidence(tmp_path, proof):
    result = read(tmp_path, proof)
    assert result.tool == "demo" and list(result.versions) == ["1.2.0"]
    version = result.versions["1.2.0"]
    assert version.commands == ("write",)
    assert version.before == version.after_stop == ()
    assert version.writing == (table.Line(
        r"Block \d+ sent", "Block 1 sent", ("write",),
        source=table.SourceAt(SOURCE, " sent", {"write": "after send"}),
    ),)
    assert version.stopped_before[0].said == (SAID,)
    recording, = table.recordings(tmp_path)
    assert recording.command == "write"
    assert recording.lines == ("No port P1",)
    assert recording.argv == ("demo", "write", "P1")


@pytest.mark.parametrize("name", ["", "unknown", "latest", ">=1.2", "1.2-2.0", "5", "5.x", "5.0.*"])
def test_exact_version(tmp_path, proof, version, name):
    proof["versions"] = {name: version}
    refused(tmp_path, proof, 1)


def test_no_major_version_even_when_the_evidence_agrees(tmp_path, proof):
    for ref in (SOURCE, SAID):
        evidence = json.loads((tmp_path / ref).read_text())
        evidence["version"] = "5"
        save(tmp_path / ref.replace("1.2.0", "5"), evidence)
    refused(tmp_path, json.loads(json.dumps(proof).replace("1.2.0", "5")), 1)


def test_no_evidence(tmp_path, proof, version):
    version["writing"][0].pop("source")
    refused(tmp_path, proof, 2, "writing[0]")


@pytest.mark.parametrize("path", [
    "said/other/1.2.0/run.json", "said/demo/1.2/run.json", "said/demo/1.2.0/../run.json",
    "/file.json", "C:/run.json", r"said\demo\1.2.0\run.json", "endings/esptool.json",
    "cases/demo.json", SOURCE, "said/demo/1.2.0/run.txt", "said/demo/1.2.0/extra/run.json",
    r"said/demo/1.2.0/sub\run.json",
])
def test_evidence_location(tmp_path, proof, version, path):
    version["stopped_before"][0]["said"] = [path]
    refused(tmp_path, proof, 3, "stopped_before[0]")


def link_directory(directory, target):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(directory))
    else:
        directory.symlink_to(target, target_is_directory=True)


def test_link_inside_evidence_path(tmp_path, proof):
    directory = tmp_path / "sources/demo"
    target = directory.rename(tmp_path / "elsewhere")
    link_directory(directory, target)
    refused(tmp_path, proof, 3, "send.json")


def change(path, /, **values):
    save(path, {**json.loads(path.read_text(encoding="utf-8")), **values})


@pytest.fixture
def stripped(monkeypatch, version):
    plain = "src/core/flash_core.py:_plain"
    for registry in (WRAPPERS, table.WRAPPERS):
        monkeypatch.setitem(registry, "demo", (RUN, plain))
    version["wrappers"][plain] = "removes cursor and colour codes"


def test_recording_keeps_codes_but_the_pattern_hears_plain_text(tmp_path, proof, version, stripped):
    raw = "\x1b[32mBlock 1 sent\x1b[0m"
    version["writing"][0]["said"] = [SAID]
    version["stopped_before"] = []
    change(tmp_path / SAID, lines=[raw], shows="begun")
    read(tmp_path, proof)
    assert table.recordings(tmp_path)[0].lines == (raw,)
    change(tmp_path / SAID, lines=[raw, "\x1b[KNo port P1"])
    version["stopped_before"] = [{
        "pattern": "No port .+", "example": "No port P1", "on": ["write"], "said": [SAID],
    }]
    assert read(tmp_path, proof).versions["1.2.0"].stopped_before
    change(tmp_path / SAID, shows="not told")
    refused(tmp_path, proof, 13, "begun contradicts not told")


def test_only_a_tool_with_plain_rejects_a_coloured_example(tmp_path, proof, version, stripped):
    raw = "\x1b[32mNo port P1"
    version["stopped_before"][0].update(example=raw, pattern=re.escape(raw))
    change(tmp_path / SAID, lines=[raw])
    refused(tmp_path, proof, 4, "example", "_plain")
    assert table.load(tmp_path / "proofs/demo.json", root=tmp_path, wrappers={"demo": (RUN,)})


def test_neutral_lines_are_compared_after_stripping(tmp_path, proof, version, stripped):
    version["proves_nothing"] = ["\x1b[32mBlock 2 sent"]
    refused(tmp_path, proof, 9, "proves_nothing[0]")
    version["proves_nothing"] = ["\x1b[KPreparing"]
    assert read(tmp_path, proof).versions["1.2.0"].proves_nothing == ("Preparing",)


@pytest.mark.parametrize("values", [
    {"lines": ["No port P2"]}, {"tool": "other"}, {"version": "1.2"},
])
def test_recording_has_the_exact_example(tmp_path, proof, values):
    change(tmp_path / SAID, **values)
    refused(tmp_path, proof, 4, "no-port.json")


@pytest.mark.parametrize("separator", ["\r", "\n"])
def test_example_is_one_delivered_line(tmp_path, proof, version, separator):
    line = version["writing"][0]
    line.update(example=f"Block 1{separator} sent", pattern=r"Block 1\s+sent")
    refused(tmp_path, proof, 4, "writing[0]")


@pytest.mark.parametrize("separator", ["\r", "\n"])
def test_recording_cannot_hide_a_write_inside_one_line(tmp_path, proof, separator):
    change(tmp_path / SAID, lines=["No port P1", f"start{separator}Block 1 sent"])
    refused(tmp_path, proof, 4, "no-port.json", "lines[1]")


def test_other_separators_and_empty_output_lines_survive(tmp_path, proof, version):
    example = "No port \v\f\x1c\x1d\x1e\x85\u2028\u2029"
    version["stopped_before"][0]["example"] = example
    change(tmp_path / SAID, lines=["", example])
    read(tmp_path, proof)
    assert table.recordings(tmp_path)[0].lines == ("", example)


def test_recording_requires_command(tmp_path, proof):
    path = tmp_path / SAID
    data = json.loads(path.read_text())
    del data["command"]
    save(path, data)
    refused(tmp_path, proof, 11, "command")


@pytest.mark.parametrize("command", ["read", "", None, ["write"]])
def test_command_belongs_to_version_even_if_uncited(tmp_path, proof, command):
    other = (tmp_path / SAID).with_name("other.json")
    save(other, json.loads((tmp_path / SAID).read_text()))
    change(other, command=command)
    refused(tmp_path, proof, 4, "other.json", "command")


def test_each_command_needs_its_own_recording(tmp_path, proof, version):
    version["commands"].append("erase")
    version["writing"][0]["on"].append("erase")
    version["writing"][0]["source"]["reading"]["erase"] = "after erase"
    line = version["stopped_before"][0]
    line["on"].append("erase")
    refused(tmp_path, proof, 4, "erase", "stopped_before[0]")
    other = (tmp_path / SAID).with_name("erase.json")
    save(other, json.loads((tmp_path / SAID).read_text()))
    change(other, command="erase", argv=["demo", "erase", "P1"])
    line["said"].append(other.relative_to(tmp_path).as_posix())
    assert read(tmp_path, proof).versions["1.2.0"].stopped_before[0].on == ("write", "erase")
    change(other, lines=["No port P2"])
    refused(tmp_path, proof, 4, "erase.json", "one example per command")


@pytest.mark.parametrize("reason", ["not reached", "Not reached by this command."])
def test_unreached_reading_needs_a_recording(tmp_path, proof, version, reason):
    line = version["writing"][0]
    line["source"]["reading"]["write"] = reason
    refused(tmp_path, proof, 4, "write", "writing[0]", "not reached", "no recording")
    line["said"] = [SAID]
    change(tmp_path / SAID, shows="begun", lines=["No port P1", line["example"]])
    assert read(tmp_path, proof).versions["1.2.0"].writing[0].said == (SAID,)


@pytest.mark.parametrize("values", [
    {"tool": "other"}, {"version": "1.2"}, {"commit": "a" * 39}, {"commit": "g" * 40},
    {"sha256": "f" * 63}, {"sha256": "z" * 64}, {"first": 9}, {"first": 0}, {"last": True},
    {"prints": ""}, {"prints": " sent\n"}, {"prints": "x\r sent"}, {"prints": "x\u2028 sent"},
    {"tag": ""}, {"repository": None}, {"path": []},
])
def test_excerpt_fields(tmp_path, proof, values):
    change(tmp_path / SOURCE, **values)
    refused(tmp_path, proof, 5, "send.json")


def test_incomplete_excerpt(tmp_path, proof):
    path = tmp_path / SOURCE
    values = json.loads(path.read_text(encoding="utf-8"))
    del values["last"]
    save(path, values)
    refused(tmp_path, proof, 5, "last")


@pytest.mark.parametrize("fixed", ["", "%d", "1 sent"])
def test_fixed_words_in_both_lines(tmp_path, proof, version, fixed):
    version["writing"][0]["source"]["fixed"] = fixed
    refused(tmp_path, proof, 6, "writing[0]")


def test_excerpt_path_must_be_a_string(tmp_path, proof, version):
    version["writing"][0]["source"]["excerpt"] = []
    refused(tmp_path, proof, 3, "writing[0]")


def test_unknown_command_in_reading(tmp_path, proof, version):
    version["writing"][0]["source"]["reading"]["other"] = "not reached"
    refused(tmp_path, proof, 11, "reading")


@pytest.mark.parametrize("reading", [{}, {"write": ""}, {"erase": "not reached"}])
def test_reading_for_each_command(tmp_path, proof, version, reading):
    version["writing"][0]["source"]["reading"] = reading
    refused(tmp_path, proof, 7, "writing[0]")


def test_reading_even_for_a_command_that_cannot_reach_it(tmp_path, proof, version):
    version["commands"].append("erase")
    version["writing"].append({
        "pattern": "Cleared", "example": "Cleared", "on": ["erase"],
        "said": ["said/demo/1.2.0/clear.json"],
    })
    save(tmp_path / "said/demo/1.2.0/clear.json", json.loads((tmp_path / SAID).read_text()))
    change(tmp_path / "said/demo/1.2.0/clear.json", command="erase", argv=["demo", "erase"],
           shows="begun", lines=["Cleared"])
    refused(tmp_path, proof, 7, "erase")
    version["writing"][0]["source"]["reading"]["erase"] = "not reached by this command"
    assert len(read(tmp_path, proof).versions["1.2.0"].writing) == 2


@pytest.mark.parametrize("wrappers", [
    {}, {RUN: ""}, {RUN: "paths", "src/core/tool_process.py:missing": "unknown"},
    {RUN: "paths", "src/missing.py:run": "unknown"}, {RUN: "paths", "run": "unknown"},
    {RUN: "paths", "src/../outside.py:run": "unknown"},
])
def test_source_needs_all_wrappers(tmp_path, proof, version, wrappers):
    version["wrappers"] = wrappers
    refused(tmp_path, proof, 8)


def test_wrapper_must_be_in_the_source_tree(tmp_path, monkeypatch):
    monkeypatch.setattr(table, "_PROJECT", tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "outside.py").write_text("def run(): pass")
    assert not table._function_exists("outside.py:run")
    assert not table._function_exists("src/../outside.py:run")
    link = tmp_path / "src/link"
    target = tmp_path / "other"
    target.mkdir()
    (target / "wrapper.py").write_text("def run(): pass")
    link_directory(link, target)
    assert not table._function_exists("src/link/wrapper.py:run")


@pytest.mark.parametrize("pattern, detail", [
    ("Block", "own example"), ("(Block 1 sent)?", "empty line"),
    ("Block 1 sent|No port .+", "stopped_before[0]"), ("[", "invalid pattern"),
])
def test_whole_unambiguous_pattern(tmp_path, proof, version, pattern, detail):
    version["writing"][0]["pattern"] = pattern
    refused(tmp_path, proof, 9, "writing[0]", detail)


@pytest.mark.parametrize("group", table.GROUPS)
def test_no_pattern_can_match_a_line_that_proves_nothing(tmp_path, proof, version, group):
    if group in ("before", "after_stop"):
        version[group] = version.pop("stopped_before")
        version["stopped_before"] = []
    version["proves_nothing"] = ["Block 9 sent" if group == "writing" else "No port P2"]
    refused(tmp_path, proof, 9, f"{group}[0]", "proves_nothing")


def test_neutral_lines_use_whole_matches(tmp_path, proof, version):
    assert read(tmp_path, proof).versions["1.2.0"].proves_nothing == ()
    neutral = ["", "announcing Block 9 sent", "No port", "x\u2028y"]
    version["proves_nothing"] = neutral
    assert read(tmp_path, proof).versions["1.2.0"].proves_nothing == tuple(neutral)


@pytest.mark.parametrize("bad", ["text", None, [1]])
def test_neutral_lines_must_be_a_list_of_strings(tmp_path, proof, version, bad):
    version["proves_nothing"] = bad
    refused(tmp_path, proof, 11, "proves_nothing")


def test_each_command_has_a_writing_line(tmp_path, proof, version):
    version["commands"].append("erase")
    version["writing"][0]["source"]["reading"]["erase"] = "not reached"
    refused(tmp_path, proof, 10, "erase")


@pytest.mark.parametrize("extra", ["text", "code", "lines"])
def test_no_program_text(tmp_path, proof, extra):
    change(tmp_path / SOURCE, **{extra: "unexpected"})
    refused(tmp_path, proof, 11, extra)


@pytest.mark.parametrize("location", ["table", "version", "line", "source", SOURCE, SAID])
def test_no_extra_or_missing_keys(tmp_path, proof, version, location):
    line = version["writing"][0]
    objects = {"table": proof, "version": version, "line": line, "source": line["source"]}
    if location in objects:
        obj = objects[location]
        obj["announces"] = True
        refused(tmp_path, proof, 11, "announces")
        del obj["announces"]
        del obj[next(iter(obj))]
    else:
        path = tmp_path / location
        change(path, announces=True)
        refused(tmp_path, proof, 11, "announces")
        if location == SOURCE:
            return
        obj = json.loads(path.read_text())
        del obj["announces"], obj["made_by"]
        save(path, obj)
    refused(tmp_path, proof, 11)


@pytest.mark.parametrize("location,key", [
    ("proofs/demo.json", "shape"), ("proofs/demo.json", "write"),
    (SOURCE, "commit"), (SAID, "platform"),
])
def test_no_repeated_key(tmp_path, proof, location, key):
    path = tmp_path / "proofs/demo.json"
    save(path, proof)
    file = tmp_path / location
    token = f'"{key}":'
    file.write_text(file.read_text().replace(token, token + " null, " + token, 1))
    with pytest.raises(table.BadTable, match="rule 11") as caught:
        table.load(path, root=tmp_path, wrappers=WRAPPERS)
    assert key in str(caught.value) and file.name in str(caught.value)


def test_unreadable_recording(tmp_path, proof):
    (tmp_path / SAID).write_text("{")
    refused(tmp_path, proof, 11, "no-port.json", "cannot read JSON")


@pytest.mark.parametrize("values", [
    {"shows": "yes"}, {"gone": 1}, {"end": False}, {"lines": "No port P1"},
    {"argv": [1]}, {"made_by": ""}, {"shape": True},
])
def test_recording_shape(tmp_path, proof, values):
    change(tmp_path / SAID, **values)
    refused(tmp_path, proof, 11)


@pytest.mark.parametrize("values", [
    {"commands": [], "writing": [], "stopped_before": []},
    {"before": {}}, {"writing": None}, {"wrappers": []}, {"after_stop": None},
])
def test_version_shape(tmp_path, proof, version, values):
    version.update(values)
    refused(tmp_path, proof, 11)


@pytest.mark.parametrize("values", [
    {"on": ["other"]}, {"on": []}, {"said": None}, {"source": None}, {"example": 1},
])
def test_line_shape(tmp_path, proof, version, values):
    version["writing"][0].update(values)
    refused(tmp_path, proof, 11)


def test_only_known_tools(tmp_path, proof):
    proof["tool"] = "other"
    save(tmp_path / "other.json", proof)
    with pytest.raises(table.BadTable, match="rule 12"):
        table.load(tmp_path / "other.json", root=tmp_path, wrappers=WRAPPERS)


def test_filename_matches_tool(tmp_path, proof):
    save(tmp_path / "other.json", proof)
    with pytest.raises(table.BadTable, match="rule 12"):
        table.load(tmp_path / "other.json", root=tmp_path, wrappers={**WRAPPERS, "other": ()})


@pytest.mark.parametrize("shows,lines", [
    ("not begun", ["Block 3 sent"]), ("begun", ["prefix Block 3 sent"]),
])
def test_even_an_unreferenced_run_must_agree(tmp_path, proof, shows, lines):
    path = tmp_path / "said/demo/1.2.0/other.json"
    save(path, json.loads((tmp_path / SAID).read_text()))
    change(path, shows=shows, lines=lines)
    refused(tmp_path, proof, 13, "other.json")


@pytest.mark.parametrize("values", [
    {"shows": "not told", "lines": ["Block 4 sent", "No port P2"]},
    {"lines": ["No port P1", "Connecting"]}, {"lines": []}, {"argv": ["demo", "erase"]},
    {"gone": False}, {"end": "cut"},
])
def test_inconsistent_run_even_without_a_reference(tmp_path, proof, values):
    other = (tmp_path / SAID).with_name("other.json")
    save(other, json.loads((tmp_path / SAID).read_text()))
    change(other, **values)
    refused(tmp_path, proof, 13, "other.json")


@pytest.mark.parametrize("code", [-1, 0, 7])
def test_any_exit_code_can_mean_not_begun(tmp_path, proof, code):
    change(tmp_path / SAID, end=code)
    read(tmp_path, proof)
    assert table.recordings(tmp_path)[0].end == code


def test_recording_alone_can_support_a_line(tmp_path, proof, version):
    version["wrappers"] = {}
    line = version["writing"][0]
    del line["source"]
    line["said"] = [SAID]
    change(tmp_path / SAID, shows="begun", lines=["Block 1 sent", "No port P1"], end="cut")
    assert read(tmp_path, proof).versions["1.2.0"].writing[0].source is None


def test_empty_version_map(tmp_path, proof):
    proof["versions"] = {}
    assert read(tmp_path, proof) == table.Table("demo", {})


def test_missing_folders(tmp_path):
    assert table.tables(tmp_path) == {}
    assert table.recordings(tmp_path) == []


@pytest.mark.parametrize("discover", [table.tables, table.recordings])
def test_unreferenced_excerpt_is_read(tmp_path, proof, discover):
    read(tmp_path, proof)
    extra = (tmp_path / SOURCE).with_name("unused.json")
    save(extra, json.loads((tmp_path / SOURCE).read_text()))
    change(extra, sha256="short")
    with pytest.raises(table.BadTable, match="rule 5"):
        discover(tmp_path)


def test_discover_tables_and_recordings(tmp_path, proof):
    expected = read(tmp_path, proof)
    assert table.tables(tmp_path) == {"demo": expected}
    change(tmp_path / SAID, shows="begun")
    with pytest.raises(table.BadTable, match="rule 13"):
        table.tables(tmp_path)


def test_uncited_linked_source_folder(tmp_path):
    folder = tmp_path / "sources/esptool/5.3.0"
    folder.parent.mkdir(parents=True)
    target = tmp_path / "elsewhere"
    target.mkdir()
    link_directory(folder, target)
    with pytest.raises(table.BadTable, match="rule 3"):
        table.tables(tmp_path)


def test_uncited_source_needs_an_exact_version(tmp_path, proof):
    read(tmp_path, proof)
    data = json.loads((tmp_path / SOURCE).read_text())
    save(tmp_path / "sources/demo/latest/send.json", dict(data, version="latest"))
    with pytest.raises(table.BadTable, match=r"rule 1\b"):
        table.tables(tmp_path)


@pytest.mark.parametrize("discover", [table.tables, table.recordings])
@pytest.mark.parametrize("relative", [
    "proofs/typo.js", "proofs/TABLE.PY", "proofs/nested/demo.json", "sources/demo/wrong.json",
    "sources/demo/1.2.0/send.txt", "sources/demo/1.2.0/sub/missed.json",
    "said/stray.json", "said/demo/1.2.0/run.json.bak", "said/demo/1.2.0/extra/run.json",
    "simulated/demo/1.2.0/run.json", "simulated/demo/1.2.0.json.bak",
])
def test_discovery_names_every_misplaced_file(tmp_path, proof, relative, discover):
    read(tmp_path, proof)
    path = tmp_path / relative
    save(path, {})
    with pytest.raises(table.BadTable, match="rule 3") as caught:
        discover(tmp_path)
    assert str(path) in str(caught.value)


@pytest.mark.parametrize("discover", [table.tables, table.recordings])
@pytest.mark.parametrize("folder", ["sources", "said", "simulated"])
def test_unknown_tool_folder(tmp_path, folder, discover):
    path = tmp_path / folder / "unknown"
    path.mkdir(parents=True)
    with pytest.raises(table.BadTable, match="rule 12") as caught:
        discover(tmp_path)
    assert str(path) in str(caught.value)


@pytest.mark.parametrize("discover", [table.tables, table.recordings])
def test_recording_needs_a_version_to_check_its_command(tmp_path, proof, discover):
    proof["versions"] = {}
    read(tmp_path, proof)
    with pytest.raises(table.BadTable, match="rule 4") as caught:
        discover(tmp_path)
    assert str(tmp_path / SAID) in str(caught.value)
    assert "no table for demo has version 1.2.0" in str(caught.value)


def test_discovery_skips_the_loader_and_bytecode(tmp_path):
    save(tmp_path / "proofs/table.py", {})
    save(tmp_path / "proofs/__pycache__/cached.pyc", {})
    assert table.tables(tmp_path) == {}
    assert table.recordings(tmp_path) == []


def test_a_line_can_be_proven_on_both_sides_of_a_stop(tmp_path, proof, version):
    detail = {"pattern": "Detail", "example": "Detail", "on": ["write"], "said": [SAID]}
    version["before"] = [detail]
    version["after_stop"] = [dict(detail)]
    change(tmp_path / SAID, lines=["Detail", "No port P1", "Detail"])
    stages = read(tmp_path, proof).versions["1.2.0"].stages()["write"]
    assert stages.before == stages.after_stop == ("Detail",)
    assert stages.completed == ()
    version["after_stop"][0]["pattern"] = "Det.*"
    refused(tmp_path, proof, 9, "after_stop")
    version["after_stop"] = version["stopped_before"]
    refused(tmp_path, proof, 9, "after_stop")


def test_a_valid_but_untracked_source_is_refused(tmp_path, proof):
    read(tmp_path, proof)
    save((tmp_path / SOURCE).with_name("unused.json"), json.loads((tmp_path / SOURCE).read_text()))
    with pytest.raises(table.BadTable, match="uncited source"):
        table.tables(tmp_path)


@pytest.mark.parametrize("missing,lines", [
    ("before", ["No port P1", "Detail"]),
    ("after_stop", ["Detail", "No port P1"]),
])
def test_a_recording_proves_only_the_position_it_shows(tmp_path, proof, version, missing, lines):
    detail = {"pattern": "Detail", "example": "Detail", "on": ["write"], "said": [SAID]}
    version["before"] = version["after_stop"] = [detail]
    change(tmp_path / SAID, lines=lines)
    refused(tmp_path, proof, 4, missing, "no-port.json")


def test_missing_simulations(tmp_path, proof):
    with pytest.raises(table.BadTable, match="missing simulations"):
        table.simulations(tmp_path / "empty")
    read(tmp_path, proof)
    with pytest.raises(table.BadTable, match="missing simulations.*demo"):
        table.simulations(tmp_path)


def test_simulation_must_belong_to_a_table(tmp_path, proof):
    read(tmp_path, proof)
    save(tmp_path / "simulated/demo/1.2.1.json", {})
    with pytest.raises(table.BadTable, match="no table for simulation"):
        table.simulations(tmp_path)


@pytest.mark.parametrize("bad", [
    {"command": "erase"}, {"case": ""}, {"exit": False}, {"touched": 1}, {"touched": True},
    {"answer": "yes"}, {"lines": []}, {"lines": [["before", "two\nlines"]]},
    {"lines": [["other", "line"]]}, {"lines": ["line"]}, {"extra": True},
])
def test_simulation_checks_each_run(tmp_path, proof, bad):
    read(tmp_path, proof)
    run = {"command": "write", "case": "port", "exit": 1, "touched": False,
           "answer": "not begun", "lines": [["stopped_before", "No port P1"]]}
    path = tmp_path / "simulated/demo/1.2.0.json"
    save(path, {"tool": "demo", "version": "1.2.0", "provenance": "fake", "runs": [run]})
    with pytest.raises(table.BadTable, match="missing answers"):
        table.simulations(tmp_path)
    change(path, runs=[run | bad])
    with pytest.raises(table.BadTable, match=r"runs\[0\]"):
        table.simulations(tmp_path)


def test_all_proofs():
    assert table.simulations()


@pytest.mark.parametrize("name", sorted({n for names in table.WRAPPERS.values() for n in names}))
def test_wrapper_exists(name):
    assert table._function_exists(name), name
