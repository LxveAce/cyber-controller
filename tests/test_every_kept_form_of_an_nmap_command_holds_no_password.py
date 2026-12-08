"""Only the runner may receive the original command. Redact passwords from every saved or
displayed form, including refusals and imported output. A fake process tree stands in for
Nmap.
"""
from __future__ import annotations

import json
import logging
import shlex
from xml.sax.saxutils import quoteattr

import pytest

from src.core.recon.nmap_command import (
    OWN_OUTPUT_FILE,
    NmapCommandError,
    parse_command,
    recorded,
)
from src.core.recon.nmap_xml import parse_nmap_xml

pytest_plugins = ("tests.test_web_recon_api",)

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
    (("--", "-b", "u:S3cr3tW0@relay.invalid"), "nmap -- -b u:[removed]@relay.invalid"),
    (("-sV", "-b", "u:S3cr3tW0@relay.invalid", "192.0.2.2"),
     "nmap -sV -b u:[removed]@relay.invalid 192.0.2.2"),
    (("-sV", "-b"), "nmap -sV -b"),
    (("-vb", "u:S3cr3tW0@relay.invalid"), "nmap -vb u:S3cr3tW0@relay.invalid"),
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


# -- the targets ------------------------------------------------------------------------------------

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


# -- the check made as a person types ---------------------------------------------------------------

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


# -- the reason a command is refused ----------------------------------------------------------------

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
])
def test_a_refusal_names_no_password_typed_with_the_option(text, sentence):
    with pytest.raises(NmapCommandError) as error:
        parse_command(text)

    assert str(error.value) == sentence
