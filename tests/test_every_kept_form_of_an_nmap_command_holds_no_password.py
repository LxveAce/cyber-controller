"""Only the runner may receive the original command. Redact passwords from every saved or
displayed form, including refusals and imported output. A fake process tree stands in for
Nmap.
"""
from __future__ import annotations

import json
import logging
import os
import random
import shlex
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import quoteattr

import pytest

from src.core.recon.nmap_command import (
    OWN_OUTPUT_FILE,
    PROFILES,
    NmapCommandError,
    parse_command,
    recorded,
    recorded_line,
)
from src.core.recon.nmap_runner import NmapInfo, run_scan
from src.core.recon.nmap_xml import parse_nmap_xml
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconService
from tests import test_web_recon_api as routes

# The rig of the Recon route tests, for this module's tests alone. Its autouse fixture keeps the
# gate's settings in a folder of each test's own.
_creds, rig, settings = routes._creds, routes.rig, routes.settings

SECRET = "q7R8s9T0u1V2"


def exposed(text: str, secret: str = SECRET) -> bool:
    """Whether *text* holds four characters of *secret* in a row."""
    return any(secret[at:at + 4] in text for at in range(len(secret) - 3))


def nmap_file(line: str) -> bytes:
    """A whole Nmap XML file with *line* as the command line in its root."""
    return (f"<nmaprun scanner='nmap' args={quoteattr(line)} version='7.95'>"
            "<runstats><finished time='1' elapsed='0.1' exit='success'/></runstats>"
            "</nmaprun>").encode()


def nmap_quote(word: str) -> str:
    """*word* as Nmap writes it into the root of its XML."""
    escaped = word.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"' if any(char.isspace() for char in word) else escaped


def started_records(rig, caplog, command: str, targets: str) -> tuple[dict, str]:
    """Start an Nmap scan of *command* on *targets* through the route, let it end, and give
    every record a person can read of it, with the scan's id."""
    caplog.set_level(logging.DEBUG)
    body = {"engine": "nmap", "command": command, "targets": targets, "confirm": True}
    response = rig.post("/api/recon/scans", body)
    assert response.status_code == 202, response.get_json()
    scan_id = response.get_json()["scan"]["id"]
    assert rig.first_call()["command"].args == (*shlex.split(command), *targets.split())
    rig.finish(scan_id)
    return {
        "start": response.get_data(as_text=True),
        "scan": json.dumps(rig.service.get(scan_id)[0].__dict__),
        "disk": (rig.root / scan_id / "scan.json").read_text(encoding="utf-8"),
        "list": rig.get("/api/recon/scans").get_data(as_text=True),
        "detail": rig.get(f"/api/recon/scans/{scan_id}").get_data(as_text=True),
        "json": rig.get(f"/api/recon/scans/{scan_id}/export?format=json").get_data(as_text=True),
        "audit": repr(rig.audit.records),
        "logs": caplog.text,
    }, scan_id


def imported_records(rig, data: bytes) -> tuple[dict, str]:
    response = rig.client.post("/api/recon/import?name=imported.xml", data=data,
                               headers={"X-CSRF-Token": "tok"}, content_type="application/xml")
    assert response.status_code == 201, response.get_json()
    scan_id = response.get_json()["scan"]["id"]
    return {
        "upload": response.get_data(as_text=True),
        "disk": (rig.root / scan_id / "scan.json").read_text(encoding="utf-8"),
        "list": rig.get("/api/recon/scans").get_data(as_text=True),
        "detail": rig.get(f"/api/recon/scans/{scan_id}").get_data(as_text=True),
        "json": rig.get(f"/api/recon/scans/{scan_id}/export?format=json").get_data(as_text=True),
        "audit": repr(rig.audit.records),
    }, scan_id


def raw_export(rig, scan_id: str) -> bytes:
    answer = rig.get(f"/api/recon/scans/{scan_id}/export?format=xml")
    data = answer.data
    answer.close()
    return data


def test_a_bounce_password_is_kept_nowhere_and_nmap_gets_it(rig, caplog):
    records, scan_id = started_records(rig, caplog, f"-b user:{SECRET}@relay.invalid:21",
                                       "192.0.2.1")

    assert not {name: text for name, text in records.items() if exposed(text)}
    assert rig.service.get(scan_id)[0].command == (
        "nmap -b user:[removed]@relay.invalid:21 192.0.2.1")


@pytest.mark.parametrize("args, kept", [
    (("-b", "user:S3cr3tW0@relay.invalid:21"), "nmap -b user:[removed]@relay.invalid:21"),
    (("-buser:S3cr3tW0@relay.invalid",), "nmap -buser:[removed]@relay.invalid"),
    (("-Fb", "user:S3cr3tW0@relay.invalid"), "nmap -Fb user:[removed]@relay.invalid"),
    (("-b", "a:b:S3cr3tW0@x@relay.invalid"), "nmap -b a:[removed]@relay.invalid"),
    (("-b", "S3cr3tW0@relay.invalid"), "nmap -b [removed]"),
    (("-bS3cr3tW0@relay.invalid",), "nmap -b[removed]"),
    (("-b", "relay.invalid:21"), "nmap -b relay.invalid:21"),
    (("-b", "S3cr3tW0@relay.invalid:21"), "nmap -b [removed]"),
    (("--", "-b", "u:S3cr3tW0@relay.invalid"), "nmap -- -b u:[removed]@relay.invalid"),
    (("-sV", "-b", "u:S3cr3tW0@relay.invalid", "192.0.2.2"),
     "nmap -sV -b u:[removed]@relay.invalid 192.0.2.2"),
    (("-sV", "-b"), "nmap -sV -b"),
    (("-vb", "u:S3cr3tW0@relay.invalid"), "nmap -vb u:[removed]@relay.invalid"),
    # A value of --script-args that reads like -b is still that value, and goes whole.
    (("--script-args", "-bS3cr3tW0"), "nmap --script-args [removed]"),
    (("--script-args", "-b", "S3cr3tW0"), "nmap --script-args [removed] S3cr3tW0"),
    (("-b", "--script-args=pass=S3cr3tW0"), "nmap -b --script-args=[removed]"),
])
def test_the_bounce_value_keeps_its_user_and_host(args, kept):
    assert recorded(args) == kept


def test_a_bounce_value_that_is_the_first_target_is_kept_nowhere(rig, caplog):
    records, scan_id = started_records(rig, caplog, "-sV -b",
                                       f"u:{SECRET}@relay.invalid 192.0.2.2")

    assert not {name: text for name, text in records.items() if exposed(text)}
    scan = rig.service.get(scan_id)[0]
    assert scan.command == "nmap -sV -b u:[removed]@relay.invalid 192.0.2.2"
    assert scan.targets == ["u:[removed]@relay.invalid", "192.0.2.2"]


@pytest.mark.parametrize("line", [
    f"nmap -b user:{SECRET}@relay.invalid:21 host.invalid",
    f"nmap -sV -Fbuser:{SECRET}@relay.invalid host.invalid",
])
def test_an_imported_bounce_password_is_kept_nowhere_but_in_the_file(rig, line):
    assert not exposed(parse_nmap_xml(nmap_file(line)).command)
    data = nmap_file(line)

    records, scan_id = imported_records(rig, data)

    assert not {name: text for name, text in records.items() if exposed(text)}
    assert raw_export(rig, scan_id) == data


def audited_targets(rig) -> str:
    action, details = rig.audit.records[-1]
    assert action == "recon_start"
    return details["targets"]


def test_a_password_in_the_targets_is_kept_nowhere_and_nmap_gets_it(rig, caplog):
    records, scan_id = started_records(rig, caplog, "-sV", f"http://user:{SECRET}@host.invalid")

    assert not {name: text for name, text in records.items() if exposed(text)}
    assert rig.get(f"/api/recon/scans/{scan_id}").get_json()["scan"]["targets"] == [
        "http://user:[removed]@host.invalid"]
    assert audited_targets(rig) == "http://user:[removed]@host.invalid"


def test_a_bare_user_password_target_stays_out_of_records(rig, caplog):
    target = f"user:{SECRET}@host.invalid"
    records, scan_id = started_records(rig, caplog, "-sV", target)

    assert not {name: text for name, text in records.items() if exposed(text)}
    assert not exposed(checked(rig, "-sV", target).get_data(as_text=True))
    scan = rig.get(f"/api/recon/scans/{scan_id}").get_json()["scan"]
    assert (scan["command"], scan["targets"]) == (
        "nmap -sV user:[removed]@host.invalid", ["user:[removed]@host.invalid"])
    assert audited_targets(rig) == "user:[removed]@host.invalid"


@pytest.mark.parametrize("word, kept", [
    ("user:S3cr3tW0@host.invalid", "user:[removed]@host.invalid"),
    # A password may hold a colon, a slash or an @, and a user name an @.
    ("user:S3:cr/3t@W0@host.invalid:22", "user:[removed]@host.invalid:22"),
    ("me@mail.invalid:S3cr3tW0@host.invalid", "me@mail.invalid:[removed]@host.invalid"),
    (":S3cr3tW0@host.invalid", ":[removed]@host.invalid"),
    ("--proxies=user:S3cr3tW0@a.invalid:8", "--proxies=user:[removed]@a.invalid:8"),
    ("u:S3cr3tW0@a.invalid,http://v:S3cr3tW0@b.invalid",
     "u:[removed]@a.invalid,http://v:[removed]@b.invalid"),
    ("user@host.invalid", "user@host.invalid"),
    ("user@host.invalid:22", "user@host.invalid:22"),
    ("2001:db8::7", "2001:db8::7"),
    ("fe80::1%eth0", "fe80::1%eth0"),
    ("http://user@host.invalid:8080", "http://user@host.invalid:8080"),
    # The user name of a proxy may be a mail address.
    ("http://me@mail.invalid:S3cr3tW0@a.invalid:8", "http://me@mail.invalid:[removed]@a.invalid:8"),
    ("http://me@mail.invalid:80808@a.invalid:8", "http://me@mail.invalid:[removed]@a.invalid:8"),
    ("http://a.invalid:3128,socks4://me@mail.invalid:S3cr@3tW0@b.invalid",
     "http://a.invalid:3128,socks4://me@mail.invalid:[removed]@b.invalid"),
    # The colon after a drive letter begins a path, whatever folder holds an @.
    ("C:/data/person@work/x", "C:/data/person@work/x"),
    ("--datadir=C:/data/person@work/x", "--datadir=C:/data/person@work/x"),
    ("-iLC:/data/person@work/x", "-iLC:/data/person@work/x"),
])
def test_a_word_loses_only_its_password(word, kept):
    assert recorded(("-sV", word)) == f"nmap -sV {kept}"


@pytest.mark.parametrize("text, kept", [
    ("user:S3cr 3tW0@host.invalid 192.0.2.2",
     "user:[removed] [removed]@host.invalid 192.0.2.2"),
    ("user: S3cr3tW0@host.invalid", "user:[removed] [removed]@host.invalid"),
    ("user:12 S3cr3tW0@host.invalid", "user:[removed] [removed]@host.invalid"),
    ("user:S3cr c:r 3t@W0@host.invalid", "user:[removed] [removed] [removed]@host.invalid"),
    ("me@mail.invalid:S3cr 3tW0@host.invalid",
     "me@mail.invalid:[removed] [removed]@host.invalid"),
    ("--proxies http://u:S3cr 3tW0@a.invalid:8",
     "--proxies http://u:[removed] [removed]@a.invalid:8"),
    ("--proxies http://me@mail.invalid:S3cr 3tW0@a.invalid",
     "--proxies http://me@mail.invalid:[removed] [removed]@a.invalid"),
    ("--proxies http://u:S3cr 3tW0@a.invalid,http://v:S3cr 3tW0@b.invalid",
     "--proxies http://u:[removed] [removed]@a.invalid,http://v:[removed] [removed]@b.invalid"),
    ("-b user:S3cr 3tW0@relay.invalid:21", "-b user:[removed] [removed]@relay.invalid:21"),
    ("-buser:S3cr 3tW0@relay.invalid", "-buser:[removed] [removed]@relay.invalid"),
    # The part after the blank is the value of an option, and goes whole as that value does.
    ("user:S3cr --script-args=pass=3tW0@x", "user:[removed] [removed]"),
    # The part before the blank may hold an @ of its own, and so may each part after it.
    ("user:S3@cr 3tW0@host.invalid", "user:[removed] [removed]@host.invalid"),
    ("user:S3@cr x S3@cr 3tW0@host.invalid",
     "user:[removed] [removed] [removed] [removed]@host.invalid"),
    ("--proxies http://a.invalid,http://u:S3@cr 3t:W0@b.invalid",
     "--proxies http://a.invalid,http://u:[removed] [removed]@b.invalid"),
    ("--script-args pass=S3cr 3tW0@host.invalid",
     "--script-args [removed] [removed]@host.invalid"),
    ("--script-args=user=a,pass=S3cr x 3tW0@host.invalid 192.0.2.2",
     "--script-args=[removed] [removed] [removed]@host.invalid 192.0.2.2"),
])
def test_each_part_of_a_password_typed_with_a_blank_is_taken_out(text, kept):
    assert recorded(tuple(text.split())) == f"nmap {kept}"


@pytest.mark.parametrize("text, kept", [
    ("--proxies http://u:S3cr3tW0@a.invalid:8 -sV user@host.invalid",
     "--proxies http://u:[removed]@a.invalid:8 -sV user@host.invalid"),
    ("--script-args pass=S3cr3tW0 -sV 192.0.2.2 user@host.invalid",
     "--script-args [removed] -sV 192.0.2.2 user@host.invalid"),
    ("--script-args=pass=S3cr3tW0 http://v:S3cr3tW0@host.invalid",
     "--script-args=[removed] http://v:[removed]@host.invalid"),
])
def test_a_password_ends_before_the_next_option_or_address(text, kept):
    assert recorded(tuple(text.split())) == f"nmap {kept}"


@pytest.mark.parametrize("words", [
    "--exclude 2001:db8::1,2001:db8::2", "--exclude=2001:db8::1,192.0.2.0/24,a.invalid,fe80::/10",
    "--proxies http://a.invalid:3128", "--proxies http://a.invalid:3128/x",
    "--proxies http://[2001:db8::1]:8080", "--proxies http://[2001:db8::1]", "-b relay.invalid:21",
    "2001:db8::7", "2001:db8::/32", "fe80::1%eth0", "--spoof-mac 02:00:00:AA:BB:01",
    "-p T:80,443,U:53", "-pU:53", "--datadir C:/data/x", "--datadir=C:/data/x",
])
def test_a_colon_of_another_kind_opens_no_password(words):
    assert recorded((*words.split(), "user@host.invalid")) == shlex.join(
        ["nmap", *words.split(), "user@host.invalid"])


@pytest.mark.parametrize("command, targets", [
    ("-sV", f"user:{SECRET[:6]} {SECRET[6:]}@host.invalid"),
    ("-sV", f"http://me@mail.invalid:{SECRET}@host.invalid"),
    ("-sV", f"user:{SECRET[:4]}@{SECRET[4:8]} {SECRET[8:]}@host.invalid"),
    (f"--script-args pass={SECRET[:6]}", f"{SECRET[6:]}@host.invalid"),
    (f"--proxies http://u:{SECRET[:6]} {SECRET[6:]}@proxy.invalid:8080", "192.0.2.1"),
])
def test_a_typed_password_with_a_blank_or_a_mail_name_is_kept_nowhere(
        rig, caplog, command, targets):
    records, _scan_id = started_records(rig, caplog, command, targets)

    assert not {name: text for name, text in records.items() if exposed(text)}
    assert not exposed(checked(rig, command, targets).get_data(as_text=True))


def test_a_target_that_is_the_value_of_script_args_is_kept_as_the_command_keeps_it(rig):
    scan_id = rig.start({"engine": "nmap", "command": "-sV --script-args",
                         "targets": "192.0.2.1 192.0.2.2"})["scan"]["id"]

    assert rig.first_call()["command"].args == ("-sV", "--script-args", "192.0.2.1", "192.0.2.2")
    rig.finish(scan_id)
    scan = rig.get(f"/api/recon/scans/{scan_id}").get_json()["scan"]
    assert (scan["command"], scan["targets"]) == (
        "nmap -sV --script-args [removed] 192.0.2.2", ["[removed]", "192.0.2.2"])
    assert audited_targets(rig) == "[removed] 192.0.2.2"


def test_a_built_in_scan_audits_its_targets_as_they_were_typed(rig):
    rig.start({"engine": "builtin", "targets": "127.0.0.1   127.0.0.2"})

    assert audited_targets(rig) == "127.0.0.1   127.0.0.2"


def checked(rig, command: str, targets: str = "192.0.2.1"):
    response = rig.post("/api/recon/check", {"engine": "nmap", "targets": targets,
                                             "command": command})
    assert response.status_code == 200, response.get_json()
    return response


def test_the_check_answers_with_the_command_as_it_will_be_kept(rig):
    response = checked(rig, f"--script-args password={SECRET}")

    assert not exposed(response.get_data(as_text=True))
    assert response.get_json()["argv"] == [
        "nmap", "-oX", "nmap.xml", "--stats-every", "2s", "--script-args", "[removed]",
        "192.0.2.1"]


def test_the_check_adds_what_the_typed_words_ask_for(rig):
    # --stats-every is read from the typed words: here it is the value of --script-args.
    response = checked(rig, "--script-args --stats-every 5s")

    assert response.get_json()["argv"] == [
        "nmap", "-oX", "nmap.xml", "--script-args", "[removed]", "5s", "192.0.2.1"]


def test_a_refusal_through_the_route_names_no_password_typed_with_the_option(rig):
    response = rig.post("/api/recon/scans", {
        "engine": "nmap", "targets": "192.0.2.1",
        "command": f"-oXhttp://user:{SECRET}@host.invalid"})

    assert response.status_code == 400
    assert not exposed(response.get_data(as_text=True))
    assert response.get_json()["message"] == OWN_OUTPUT_FILE.format(token="-oXhttp")


@pytest.mark.parametrize("text, sentence", [
    (f"-oXhttp://user:{SECRET}@host.invalid", OWN_OUTPUT_FILE.format(token="-oXhttp")),
    (f"-oNuser:{SECRET}@relay.invalid", OWN_OUTPUT_FILE.format(token="-oNuser")),
    (f"--oX=ftp://u:{SECRET}@host.invalid",
     "Option --oX is reserved for CC's XML output; use Export."),
    (f"--oA=ftp://u:{SECRET}@host.invalid",
     "Option --oA would replace CC's scan output; use Export."),
    (f"--resume=http://u:{SECRET}@host.invalid",
     "Option --resume resumes another scan; start a new scan instead."),
    (f"--script-args -oNpass={SECRET}", OWN_OUTPUT_FILE.format(token="[removed]")),
    ("-oNoutside.txt", OWN_OUTPUT_FILE.format(token="-oNoutside.txt")),
    ("--oX=scan.xml", "Option --oX=scan.xml is reserved for CC's XML output; use Export."),
    # Only letters and hyphens are named of a word that still holds an @.
    (f"-oXhttp2://u:{SECRET}@host.invalid", OWN_OUTPUT_FILE.format(token="-oXhttp")),
])
def test_a_refusal_names_no_password_typed_with_the_option(text, sentence):
    with pytest.raises(NmapCommandError) as error:
        parse_command(text)

    assert str(error.value) == sentence


class PrintingNmap:
    """The process tree of an Nmap that has printed *printed*, written its XML file when
    *xml* is given, and ended with *code*. It keeps the argv it was handed."""

    def __init__(self, argv: list[str], printed: bytes, code: int, xml: bytes | None):
        self.argv = argv
        if xml is not None:
            Path(argv[argv.index("-oX") + 1]).write_bytes(xml)
        self.output, writing = os.pipe()
        os.write(writing, printed)
        os.close(writing)
        self.process = SimpleNamespace(poll=lambda: code)

    def gone(self) -> bool:
        return True

    def end(self) -> bool:
        return True

    def close(self) -> None:
        os.close(self.output)


def nmap_printing(printed: bytes, code: int = 1, xml: bytes | None = None, handed=None):
    """A run_nmap for a ReconService: the real runner with a tree that prints *printed*."""
    def start_tree(argv, _env, *, split):
        tree = PrintingNmap(argv, printed, code, xml)
        if handed is not None:
            handed.append(argv)
        return tree

    return lambda command, nmap, folder, **hooks: run_scan(
        command, nmap, folder, start_tree=start_tree, **hooks)


def ran(tmp_path, text: str, printed: bytes, code: int = 1, xml: bytes | None = None):
    """Run *text* on 192.0.2.1 through the runner alone. Gives the scan and the lines it handed
    on."""
    lines = []
    handed = []

    def start_tree(argv, _env, *, split):
        handed.append(argv)
        return PrintingNmap(argv, printed, code, xml)

    scan = run_scan(parse_command(text + " 192.0.2.1"), NmapInfo("C:/Nmap/nmap.exe", "7.95"),
                    tmp_path, on_output=lines.append, on_host=lambda _host: None,
                    on_progress=lambda _progress: None, should_cancel=lambda: False,
                    start_tree=start_tree)
    assert handed[0][-len(shlex.split(text)) - 1:] == [*shlex.split(text), "192.0.2.1"]
    return scan, lines


def test_nmap_s_printed_lines_hold_no_password_and_a_failed_run_says_none(tmp_path):
    store = ScanStore(tmp_path / "scans")
    service = ReconService(store, start_thread=lambda run, _label: run(),
                           run_nmap=nmap_printing(f"bad option: password={SECRET}\n".encode()))

    started = service.start_nmap(parse_command(f"--script-args password={SECRET}"),
                                 ["192.0.2.1"], "", NmapInfo("fake", "7.95"))

    saved = store.load(started.id)
    assert saved.state == "failed"
    records = {
        "message": saved.message,
        "scan.json": (store.root / saved.id / "scan.json").read_text(encoding="utf-8"),
        "output.txt": (store.root / saved.id / "output.txt").read_text(encoding="utf-8"),
        "read_output": service.read_output(saved.id, 0)[0],
    }
    assert not {name: text for name, text in records.items() if exposed(text)}


PAIRS = "--script-args user=adminX1,pass=" + SECRET
PRINTED = (f"Starting\nbad value: {SECRET}\nuser adminX1 refused\nx=abc\n").encode()
SHOWN = "Starting\nbad value: [removed]\nuser [removed] refused\nx=abc\n"


def test_each_value_of_a_script_argument_is_taken_out_of_what_nmap_printed(tmp_path):
    store = ScanStore(tmp_path / "scans")
    handed = []
    service = ReconService(store, start_thread=lambda run, _label: run(),
                           run_nmap=nmap_printing(PRINTED, handed=handed))

    started = service.start_nmap(parse_command(PAIRS), ["192.0.2.1"], "",
                                 NmapInfo("fake", "7.95"))

    saved = store.load(started.id)
    assert (store.root / saved.id / "output.txt").read_bytes() == SHOWN.encode()
    assert service.read_output(saved.id, 0)[0] == SHOWN
    assert (saved.state, saved.message) == ("failed", "x=abc")
    assert handed[0][-3:] == ["--script-args", f"user=adminX1,pass={SECRET}", "192.0.2.1"]


def test_the_output_route_gives_nmap_s_lines_with_each_value_taken_out(rig):
    rig.service._run_nmap = nmap_printing(PRINTED)
    scan_id = rig.start({"engine": "nmap", "command": PAIRS, "targets": "192.0.2.1"})["scan"]["id"]

    assert rig.finish(scan_id, state="failed")["message"] == "x=abc"
    assert rig.get(f"/api/recon/scans/{scan_id}/output").get_json()["text"] == SHOWN


@pytest.mark.parametrize("text, printed, shown", [
    # The whole value, longest first, and then each value of its pairs.
    (PAIRS, f"got user=adminX1,pass={SECRET}!", "got [removed]!"),
    ("--script-args=user=adminX1,pass=" + SECRET, f"{SECRET} adminX1", "[removed] [removed]"),
    # A value in quotes is taken out with them and without them.
    (f"--script-args \"pass='{SECRET}',x=12345\"", f"'{SECRET}' {SECRET} 12345",
     "[removed] [removed] [removed]"),
    (f"--script-args 'pass=\"{SECRET}\"'", f"{SECRET}", "[removed]"),
    # A value of three characters or fewer is not taken out, nor a name.
    ("--script-args user=abc,pass=" + SECRET, "user abc pass", "user abc pass"),
    ("--script-args vulns.showall=true", "showall true construe",
     "showall [removed] cons[removed]"),
    # A password inside an address, and the password of -b.
    (f"--proxies http://u:{SECRET}@proxy.invalid:8080", f"proxy {SECRET} failed",
     "proxy [removed] failed"),
    (f"-b user:{SECRET}@relay.invalid:21", f"bounce {SECRET}@relay", "bounce [removed]@relay"),
    (f"-b {SECRET}@relay.invalid", f"bounce {SECRET}@relay.invalid", "bounce [removed]"),
    ("-b relay.invalid:21", "bounce relay.invalid:21", "bounce relay.invalid:21"),
    # Four characters are taken out; a value's own = stays in it; an empty value is passed by.
    ("--script-args pass=wxyz", "wxyz", "[removed]"),
    ("--script-args token=abc=defg", "abc=defg", "[removed]"),
    ("--script-args user=,pass=wxyz", "wxyz", "[removed]"),
    # A quote at one end only is part of the value.
    ("--script-args \"pass='wxyz5\"", "got wxyz5", "got wxyz5"),
    # Only a --script-args value is read as pairs.
    ("--proxies http://u:ab=cdef@proxy.invalid:8080", "cdef", "cdef"),
    # An earlier word with a colon does not hide where the password begins.
    (f"--exclude 2001:db8::1,2001:db8::2 --proxies http://u:{SECRET}@proxy.invalid",
     f"proxy {SECRET} failed", "proxy [removed] failed"),
    (f"-D RND:10 --proxies http://u:{SECRET}@proxy.invalid", f"proxy {SECRET} failed",
     "proxy [removed] failed"),
    # A value is found as it is written, not read as a pattern.
    ("--script-args pass=ab.cd", "abXcd ab.cd", "abXcd [removed]"),
    # Where one value begins another, the longer is taken out whole.
    ("--script-args a=wxyz,b=wxyz99", "wxyz99 wxyz", "[removed] [removed]"),
])
def test_what_is_taken_out_of_a_printed_line(tmp_path, text, printed, shown):
    scan, lines = ran(tmp_path, text, printed.encode() + b"\n")

    assert lines == [shown + "\n"]
    assert scan.message == shown


def test_a_password_in_the_last_target_is_taken_out_of_what_nmap_printed(tmp_path):
    store = ScanStore(tmp_path / "scans")
    printed = f"Failed to resolve \"http://u:{SECRET}@host.invalid\".\n".encode()
    service = ReconService(store, start_thread=lambda run, _label: run(),
                           run_nmap=nmap_printing(printed))

    started = service.start_nmap(parse_command("-sV"),
                                 ["192.0.2.1", f"http://u:{SECRET}@host.invalid"], "",
                                 NmapInfo("fake", "7.95"))

    shown = 'Failed to resolve "http://u:[removed]@host.invalid".'
    assert service.read_output(started.id, 0)[0] == shown + "\n"
    assert store.load(started.id).message == shown


def test_the_reason_nmap_gives_in_its_xml_holds_no_value(tmp_path):
    xml = (f"<nmaprun scanner='nmap' args='nmap' version='7.95'><runstats>"
           f"<finished time='1' elapsed='0.1' exit='error' errormsg='bad value {SECRET}'/>"
           "</runstats></nmaprun>").encode()

    scan, _lines = ran(tmp_path, f"--script-args pass={SECRET}", b"", code=0, xml=xml)

    assert scan.message == "bad value [removed]"


ORDINARY = [
    "Starting Nmap 7.95 ( https://nmap.org ) at 2026-12-08 10:00 UTC\r\n", "\n",
    "Nmap scan report for 192.0.2.1\n", "PORT   STATE SERVICE\r\n", "22/tcp open  ssh\n",
    "| note: [removed] was printed\n", "Host is up (0.0010s latency).\n", "   \n",
    "Gr\u00f6\u00dfe: \u00fcn\u00efc\u00f6d\u00e9 \u2713\n",
    "MAC Address: 02:00:00:AA:BB:01\n", "\tService detection performed.\n",
    "Nmap done: 1 IP address (1 host up) scanned in 0.50 seconds",
]


def test_a_printed_line_with_no_taken_value_is_as_before(tmp_path):
    printed = "".join(ORDINARY).encode()

    plain, plain_lines = ran(tmp_path / "plain", "-sV", printed)
    masked, masked_lines = ran(tmp_path / "masked", f"--script-args pass={SECRET}", printed)

    assert plain_lines == masked_lines == [line.replace("\r\n", "\n") for line in ORDINARY]
    assert plain.message == masked.message == ORDINARY[-1]


@pytest.mark.parametrize("line, kept", [
    (f"nmap -sV --script-args password={SECRET[:6]} {SECRET[6:]} -p 80 host.invalid",
     "nmap -sV --script-args [removed]"),
    (f"nmap -b user:{SECRET}@relay.invalid:21 host.invalid", "nmap -b user:[removed]"),
    (f"nmap -b user:{SECRET[:6]} {SECRET[6:]}@relay.invalid host.invalid", "nmap -b [removed]"),
    # A value of -b with no password is taken out too: where its words end is not trusted.
    ("nmap -b relay.invalid:21 host.invalid", "nmap -b [removed]"),
    ("nmap -sV -Fbrelay.invalid host.invalid", "nmap -sV -Fb[removed]"),
    (f"nmap -sV --proxies http://u:{SECRET}@a.invalid:8 -p 80 host.invalid",
     "nmap -sV --proxies http://u:[removed]"),
    (f'"C:\\\\Program Files\\\\Nmap\\\\nmap.exe" -sV --script-args=pass={SECRET} host.invalid',
     '"C:\\\\Program Files\\\\Nmap\\\\nmap.exe" -sV --script-args=[removed]'),
    (f"nmap\n-sV\t--script-args  pass={SECRET} -p 80", "nmap\n-sV\t--script-args  [removed]"),
    ("nmap --proxies http://a.invalid:3128 -sV host.invalid",
     "nmap --proxies http://a.invalid:3128 -sV host.invalid"),
    ("nmap -vb relay.invalid host.invalid", "nmap -vb relay.invalid host.invalid"),
    (f"nmap -sV user:{SECRET}@host.invalid -p 80", "nmap -sV user:[removed]"),
    # The blanks cut the password up, and only a later word holds the @ that ends it.
    (f"nmap --proxies http://u:{SECRET[:4]} {SECRET[4:8]} {SECRET[8:]}@a.invalid:8 host.invalid",
     "nmap --proxies http://u:[removed]"),
    (f"nmap --proxies=http://a.invalid,socks4://u:{SECRET[:6]} {SECRET[6:]}@b.invalid -sV",
     "nmap --proxies=http://a.invalid,socks4://u:[removed]"),
    (f"nmap --proxies http://me@mail.invalid:{SECRET}@a.invalid:8 host.invalid",
     "nmap --proxies http://me@mail.invalid:[removed]"),
    (f"nmap --proxies http://me@mail.invalid:{SECRET[:6]} {SECRET[6:]}@a.invalid host.invalid",
     "nmap --proxies http://me@mail.invalid:[removed]"),
    (f"nmap -sV user:{SECRET[:6]} {SECRET[6:]}@host.invalid", "nmap -sV user:[removed]"),
    ("nmap --exclude 2001:db8::1,2001:db8::2 --datadir C:/maps/person@work/data -sV a.invalid",
     "nmap --exclude 2001:db8::1,2001:db8::2 --datadir C:/maps/person@work/data -sV a.invalid"),
    ("nmap --datadir C:/maps/person@work/data host.invalid",
     "nmap --datadir C:/maps/person@work/data host.invalid"),
    ('"C:\\\\maps\\\\person@work\\\\nmap.exe" -p T:80 2001:db8::7 user@host.invalid',
     '"C:\\\\maps\\\\person@work\\\\nmap.exe" -p T:80 2001:db8::7 user@host.invalid'),
    (f"nmap --script-args http://u:{SECRET} user@host.invalid", "nmap --script-args [removed]"),
    # Whether 8080 is a port or begins a password cannot be told, so it goes.
    ("nmap --proxies http://proxy.invalid:8080 user@host.invalid",
     "nmap --proxies http://proxy.invalid:[removed]"),
    ("nmap --proxies http://proxy.invalid:8080 host.invalid",
     "nmap --proxies http://proxy.invalid:8080 host.invalid"),
    ("nmap user@host.invalid --proxies http://proxy.invalid:8080",
     "nmap user@host.invalid --proxies http://proxy.invalid:8080"),
    ("nmap --proxies http://proxy.invalid user@host.invalid",
     "nmap --proxies http://proxy.invalid user@host.invalid"),
])
def test_an_imported_command_is_kept_only_up_to_its_first_secret(line, kept):
    assert parse_nmap_xml(nmap_file(line)).command == kept


@pytest.mark.parametrize("line", [
    f'nmap --script-args "password={SECRET[:6]} {SECRET[6:]}" host.invalid',
    f"nmap --script-args password={SECRET[:6]} {SECRET[6:]} host.invalid",
    f"nmap --proxies http://u:{SECRET}@a.invalid:8,socks4://v:{SECRET}@b.invalid:9 host.invalid",
    f"nmap -b user:{SECRET}@relay.invalid:21 host.invalid",
])
def test_an_imported_scan_shows_no_password_outside_its_own_file(rig, line):
    data = nmap_file(line)

    records, scan_id = imported_records(rig, data)

    assert not {name: text for name, text in records.items() if exposed(text)}
    assert raw_export(rig, scan_id) == data


def test_hostile_unquoted_address_password_is_not_kept(rig):
    data = nmap_file(f"nmap --proxies http://u:{SECRET[:6]} {SECRET[6:]}@proxy.invalid:8080 "
                     "host.invalid")

    records, scan_id = imported_records(rig, data)

    assert not {name: text for name, text in records.items() if exposed(text)}
    assert raw_export(rig, scan_id) == data


def value_exposed(value: str, text: str) -> bool:
    return any(value[at:at + 4] in text for at in range(len(value) - 3))


def test_seeded_command_lines_keep_no_value_and_a_plain_one_is_kept():
    rng = random.Random(1772026)
    forms = ["--script-args", "--script-args=", "-script-args", "--script-arg"]
    values = [f"password={SECRET}", f"user=x,pass={SECRET}",
              f"password={SECRET[:6]} {SECRET[6:]}", f"password='{SECRET}'",
              f'password="{SECRET}"', f"--XQZ={SECRET}", f"x&y={SECRET}"]
    for _ in range(240):
        value = rng.choice(values)
        used = [value]
        first = rng.choice(forms)
        token = (nmap_quote(first + value) if first.endswith("=")
                 else first + " " + nmap_quote(value))
        pieces = ["nmap", "-sV", token, "--top-ports 20", "host.invalid"]
        if rng.randrange(2):
            second, more = rng.choice(forms), rng.choice(values)
            used.append(more)
            pieces.insert(3, nmap_quote(second + more) if second.endswith("=")
                          else second + " " + nmap_quote(more))
        line = " ".join(pieces)
        if rng.randrange(4) == 0:
            line = line.replace(" -sV ", "\n-sV ")
        command = parse_nmap_xml(nmap_file(line)).command
        assert not any(value_exposed(item, command) for item in used), (line, command)
    huge_value = "password=" + SECRET + "a" * (1024 * 1024)
    huge = "nmap --script-args " + huge_value + " host.invalid"
    assert not value_exposed(huge_value, parse_nmap_xml(nmap_file(huge)).command)
    plain = 'nmap --script "http-title & safe" --stylesheet xsl host.invalid'
    assert parse_nmap_xml(nmap_file(plain)).command == plain


def test_entities_and_line_ends_in_an_imported_line_take_the_value_out():
    line = (f'nmap\n--script-args "user=a&b,pass={SECRET}" '
            f'--script-args=pass={SECRET} host.invalid')

    assert not exposed(parse_nmap_xml(nmap_file(line)).command)


def finished(rig, body: dict, state: str = "done") -> tuple[dict, tuple[str, ...]]:
    """Start a scan through the route and let it end. Gives the scan's detail and the words
    the engine was handed."""
    calls = len(rig.engine.calls)
    scan_id = rig.start(body)["scan"]["id"]
    scan = rig.finish(scan_id, state=state)
    assert len(rig.engine.calls) == calls + 1
    return scan, rig.engine.calls[-1]["command"].args


def test_an_address_shaped_word_with_an_at_in_its_path_is_masked_as_before(rig):
    # Not a password, but it is written as one would be: the record cannot tell.
    word = "http://host.invalid:8080/path@x"
    scan, handed = finished(rig, {"engine": "nmap", "command": f"--data-string {word}",
                                  "targets": "192.0.2.1", "confirm": True})

    assert handed == ("--data-string", word, "192.0.2.1")
    assert scan["command"] == "nmap --data-string http://host.invalid:[removed]@x 192.0.2.1"
    assert recorded_line(f"nmap --data-string {word} 192.0.2.1") == (
        "nmap --data-string http://host.invalid:[removed]")


CUSTOM = ["-sV", "-sn", "-A", "-sT -p-", "-sU --top-ports 20", "-sC", "--traceroute",
          "-Pn -p 22", "-F --open", "--min-rate 100", "--script http-title",
          "-p 80,443 --reason", "-O --osscan-guess", "-T4 -v", "--webxml", "--stylesheet xsl",
          "--proxies http://host.invalid:8080", "-- -strange-host", "-p 443 host.invalid"]


@pytest.mark.parametrize("command", [" ".join(profile.args) for profile in PROFILES] + CUSTOM)
def test_every_profile_and_ordinary_command_is_kept_as_before(rig, command):
    args = shlex.split(command)

    scan, handed = finished(rig, {"engine": "nmap", "command": command, "targets": "192.0.2.1",
                                  "confirm": True})

    assert handed == (*args, "192.0.2.1")
    assert scan["command"] == shlex.join(["nmap", *args, "192.0.2.1"])
    assert scan["targets"] == ["192.0.2.1"]
    assert rig.audit.records[-1][1]["targets"] == "192.0.2.1"
    assert checked(rig, command).get_json()["argv"] == [
        "nmap", "-oX", "nmap.xml", "--stats-every", "2s", *args, "192.0.2.1"]
    line = shlex.join(["nmap", *args, "192.0.2.1"])
    assert recorded_line(line) == line


#: Letters that no word of a made-up command holds but a secret, each beside a digit, so that no
#: four characters of a secret in a row are found in anything else the app writes.
MARKS = "JKQXZ"
SPELLINGS = ["--script-args", "-script-args", "--script-arg", "--script-a"]
REFUSED = ["-oXhttp://u:{}@host.invalid", "-oNu:{}@relay.invalid", "--oX=ftp://u:{}@host.invalid",
           "--oA=ftp://u:{}@host.invalid", "--resume=http://u:{}@host.invalid"]


def a_secret(rng: random.Random) -> str:
    return "".join(rng.choice(MARKS) + rng.choice("0123456789") for _ in range(rng.randint(2, 5)))


def a_covered_form(rng: random.Random, secret: str, last: bool) -> tuple[list[str], list[str]]:
    """Words of a command that hold *secret* in a form the record covers, and the targets that
    go with them. Only the *last* form may end the command with -b or --script-args, whose
    value is then the first target."""
    kind = rng.randrange(11 if last else 9)
    if kind < 3:
        value = [secret, f"user=adm1n,pass={secret}", f"pass='{secret}'"][kind]
        spelling = rng.choice(SPELLINGS)
        words = [f"{spelling}={value}"] if rng.randrange(2) else [spelling, value]
        return (["--", *words] if last and rng.randrange(2) else words), []
    if kind == 3:
        return ["--proxies", f"http://u:{secret}@proxy.invalid:8080"], []
    if kind == 4:
        return [f"--proxies=socks4://u:{secret}@proxy.invalid:1080"], []
    if kind == 5:
        return ["--proxies", f"http://proxy.invalid:1,socks4://v:{secret}@b.invalid:9"], []
    if kind == 6:
        return [rng.choice(["-b", "-Fb"]), f"user:{secret}@relay.invalid:21"], []
    if kind == 7:
        return [rng.choice(["-b", "-Fb"]) + f"user:{secret}@relay.invalid"], []
    if kind == 8:
        name = rng.choice(["user", "me@mail.invalid"])
        return [], [rng.choice(["http://", ""]) + f"{name}:{secret}@host.invalid"]
    if kind == 9:
        return ["-b"], [f"user:{secret}@relay.invalid"]
    return [rng.choice(SPELLINGS)], [secret]


def a_made_up_command(rng: random.Random) -> tuple[list[str], list[str], list[str]]:
    """The words of a command, its targets and the secrets they hold."""
    words, targets, secrets = [rng.choice(["-sV", "-Pn", "-T4", "-p", "80"])], [], []
    count = rng.randint(1, 2)
    for at in range(count):
        secret = a_secret(rng)
        more_words, more_targets = a_covered_form(rng, secret, last=at == count - 1)
        words += more_words
        targets = [*more_targets, *targets]     # the last form's value is the first target
        secrets.append(secret)
    return words, [*targets, "192.0.2.1"], secrets


def a_hostile_line(rng: random.Random, secret: str) -> str:
    """A command line no Nmap writes: a value with a blank in it that is not quoted."""
    cut = rng.randint(1, len(secret) - 1)
    return rng.choice([f"nmap -sV --script-args pass={secret[:cut]} {secret[cut:]} -p 80 "
                       "host.invalid",
                       f"nmap -b user:{secret[:cut]} {secret[cut:]}@relay.invalid host.invalid",
                       f"nmap -Fbuser:{secret[:cut]} {secret[cut:]}@relay.invalid host.invalid",
                       f"nmap user:{secret[:cut]} {secret[cut:]}@host.invalid",
                       f"nmap --proxies http://u:{secret[:cut]} {secret[cut:]}@proxy.invalid:8080 "
                       "host.invalid"])


def leaks(records: dict, secrets: list[str]) -> dict:
    return {name: text for name, text in records.items()
            if any(exposed(text, secret) for secret in secrets)}


@pytest.mark.parametrize("seed", [20261208, 7, 4242])
def test_no_kept_or_shown_field_holds_a_made_up_secret(rig, caplog, seed):
    caplog.set_level(logging.DEBUG)
    rng = random.Random(seed)
    for _ in range(8):
        words, targets, secrets = a_made_up_command(rng)
        command = shlex.join(words)

        handed = []
        rig.service._run_nmap = nmap_printing(
            "".join(f"bad value: {secret}\nfailed to resolve {secret}.\n"
                    for secret in secrets).encode(), handed=handed)
        response = rig.post("/api/recon/scans", {"engine": "nmap", "command": command,
                                                 "targets": " ".join(targets), "confirm": True})
        assert response.status_code == 202, (words, targets, response.get_json())
        scan_id = response.get_json()["scan"]["id"]
        rig.finish(scan_id, state="failed")
        assert handed[0][-len(words) - len(targets):] == [*words, *targets]
        records = {
            "start": response.get_data(as_text=True),
            "disk": (rig.root / scan_id / "scan.json").read_text(encoding="utf-8"),
            "list": rig.get("/api/recon/scans").get_data(as_text=True),
            "detail": rig.get(f"/api/recon/scans/{scan_id}").get_data(as_text=True),
            "json": rig.get(f"/api/recon/scans/{scan_id}/export?format=json").get_data(
                as_text=True),
            "output": rig.get(f"/api/recon/scans/{scan_id}/output").get_data(as_text=True),
            "output.txt": (rig.root / scan_id / "output.txt").read_text(encoding="utf-8"),
            "audit": repr(rig.audit.records),
            "logs": caplog.text,
            "check": checked(rig, command, " ".join(targets)).get_data(as_text=True),
        }
        assert not leaks(records, secrets), (words, targets, leaks(records, secrets))

        refused = rng.choice(REFUSED).format(secrets[0])
        response = rig.post("/api/recon/scans", {
            "engine": "nmap", "command": shlex.join([refused, *words]),
            "targets": " ".join(targets), "confirm": True})
        assert response.status_code == 400
        assert not leaks({"refusal": response.get_data(as_text=True)}, secrets), refused

        for line in (" ".join(nmap_quote(word) for word in ["nmap", *words, *targets]),
                     a_hostile_line(rng, secrets[0])):
            data = nmap_file(line)
            imported, imported_id = imported_records(rig, data)
            assert not leaks(imported, secrets), (line, leaks(imported, secrets))
            assert raw_export(rig, imported_id) == data
