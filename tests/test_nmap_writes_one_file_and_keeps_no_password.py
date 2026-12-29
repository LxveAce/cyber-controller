"""The app controls the only output file. Saved scans must omit script argument values and count
hosts dropped at capacity. A fake engine runs in temporary directories without starting Nmap.
"""
from __future__ import annotations

import json
import os
import random
import shlex
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import quoteattr

import pytest

from src.core.recon import nmap_xml
from src.core.recon import service as service_module
from src.core.recon.model import Scan, scan_to_json
from src.core.recon.nmap_command import (
    NmapCommandError,
    build_argv,
    parse_command,
    recorded,
    recorded_line,
)
from src.core.recon.nmap_runner import NmapInfo, run_scan
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconService


def writes_a_file(token: str) -> str:
    return (f"Nmap may read {token} as an option that writes an output file of its own, so it "
            "is refused. Cyber Controller keeps the scan's result: Output shows what Nmap "
            "printed, and Export gives XML, JSON or CSV. To see another of Nmap's formats in "
            "Output, give - as its file, as in -oG -. Write a long option with two hyphens, "
            "such as --open.")


# Each command, the word the refusal names, and what Nmap would write. "Guide" is Nmap's
# reference guide on output: the space after a format option is mandatory, and -oXscan.xml is
# the old -o with a normal output file named Xscan.xml. "Not stated" is not in the guide.
WRITES_A_FILE = [
    ("-oN outside.txt", "-oN"),          # guide: normal output to outside.txt
    ("-oNoutside.txt", "-oNoutside.txt"),  # guide: the old -o, a normal file Noutside.txt
    ("-oNoutside.txt -", "-oNoutside.txt"),  # guide: the same file, - is then a word of its own
    ("-oN=outside.txt", "-oN=outside.txt"),  # not stated: oN read as a long name
    ("--oN outside.txt", "--oN"),        # not stated: two hyphens
    ("--oN=outside.txt", "--oN=outside.txt"),  # not stated
    ("--oNoutside.txt", "--oNoutside.txt"),  # not stated
    ("-sV -oN outside.txt 192.0.2.1", "-oN"),  # guide, among other words
    ("-oN -- 192.0.2.1", "-oN"),         # guide: the next word is the file, here --
    ("-oG out.gnmap", "-oG"),            # guide: grepable output to out.gnmap
    ("-oGout.gnmap", "-oGout.gnmap"),    # guide: the old -o, a normal file Gout.gnmap
    ("-oG-", "-oG-"),                    # guide: the old -o, a normal file G-
    ("-oG=-", "-oG=-"),                  # not stated: oG read as a long name, or -o with G=-
    ("--oG=out.gnmap", "--oG=out.gnmap"),  # not stated
    ("-oS out.txt", "-oS"),              # guide: script kiddie output to out.txt
    ("-oM out.txt", "-oM"),              # not stated: the old name of -oG
    ("-oH out.html", "-oH"),             # not stated
    ("-oG -out.txt", "-oG"),             # guide: the next word is the file, here -out.txt
    ("-oG", "-oG"),                      # Nmap would take the first target as the file
    ("-o out.txt", "-o"),                # not stated: the old one-letter normal output
    ("-oout.txt", "-oout.txt"),          # guide: the old -o, a normal file out.txt
    ("-m out.txt", "-m"),                # not stated: the old one-letter machine output
    ("-Fo out.txt", "-Fo"),              # -F, then the old -o
    ("-Fm out.txt", "-Fm"),              # -F, then the old -m
]


@pytest.mark.parametrize("text, token", WRITES_A_FILE)
def test_an_option_that_writes_an_output_file_is_refused(text, token):
    with pytest.raises(NmapCommandError) as error:
        parse_command(text)

    assert str(error.value) == writes_a_file(token)


@pytest.mark.parametrize("text", [
    "-oG -", "--oG=-", "--oN=-", "--oG -", "-oN -", "-oS -", "-oM -", "-oH -",
    "-sV -oG - 192.0.2.1", "-sV -- -oNliteral", "-sV -- -o out.txt -m out.txt",
])
def test_a_format_printed_into_output_still_runs(text):
    command = parse_command(text)

    assert build_argv(command, "nmap", "scan.xml") == [
        "nmap", "-oX", "scan.xml", "--stats-every", "2s", *command.args]


@pytest.mark.parametrize("text, sentence", [
    ("-oX -", "Option -oX is reserved for CC's XML output; use Export."),
    ("--oX=-", "Option --oX=- is reserved for CC's XML output; use Export."),
    ("-oA -", "Option -oA would replace CC's scan output; use Export."),
    ("--oA -", "Option --oA would replace CC's scan output; use Export."),
    ("-sV -oX scan.xml", "Option -oX is reserved for CC's XML output; use Export."),
    ("--oX scan.xml", "Option --oX is reserved for CC's XML output; use Export."),
    ("--oA=base", "Option --oA=base would replace CC's scan output; use Export."),
])
def test_the_app_s_own_output_options_keep_their_reasons(text, sentence):
    with pytest.raises(NmapCommandError) as error:
        parse_command(text)

    assert str(error.value) == sentence


# Guide: with no space after -oX, Nmap reads the old -o with a normal output file named
# Xscan.xml. With one hyphen and =, the guide says nothing: -o with a file X=-, or oX by name.
@pytest.mark.parametrize("text, token", [
    ("-oXscan.xml", "-oXscan.xml"), ("-oAbase", "-oAbase"), ("-oX=-", "-oX=-"),
    ("-sV -oA=base 192.0.2.1", "-oA=base"), ("-oX- 192.0.2.1", "-oX-"),
])
def test_the_app_s_own_output_option_with_its_file_attached_writes_a_file_of_its_own(
        text, token):
    with pytest.raises(NmapCommandError) as error:
        parse_command(text)

    assert str(error.value) == writes_a_file(token)


@pytest.mark.parametrize("text", [
    "-open", "-osscan-guess", "-min-rate 100", "-max-retries 2", "-no-stylesheet", "-mtu 24",
    "-top-ports 20",
])
def test_a_one_hyphen_long_name_that_nmap_may_read_as_an_output_letter_is_refused(text):
    with pytest.raises(NmapCommandError) as error:
        parse_command(text)

    assert str(error.value) == writes_a_file(text.split()[0])
    assert "--open" in str(error.value)


@pytest.mark.parametrize("text", [
    "--open", "--osscan-guess", "--min-rate 100", "--max-retries 2", "--no-stylesheet",
    "--top-ports 20",
])
def test_the_same_long_name_with_two_hyphens_runs(text):
    assert parse_command(text).args == tuple(text.split())


def test_an_option_that_changes_packets_keeps_its_label_with_two_hyphens():
    assert parse_command("--mtu 24").level == "intrusive"


@pytest.mark.parametrize("text", [
    "--append-output", "--stylesheet local.xsl", "--webxml", "--no-stylesheet",
    "-iL list.txt", "--excludefile skip.txt", "--datadir nmapdata",
    "--script-args-file args.txt", "--script-updatedb", "-sV -p 80 -T4 -Pn -n -v -d",
])
def test_options_that_read_files_or_write_no_file_of_their_own_still_run(text):
    assert parse_command(text).args == tuple(text.split())


SECRET = "Zq9vX7wQ"


def run_kept(tmp_path, text: str, targets: list[str]) -> tuple[str, tuple[str, ...]]:
    """Compare what the fake engine received with the command retained in the saved scan."""
    handed = []

    def run_nmap(command, nmap, folder, **_hooks):
        handed.append(command.args)
        argv = ["C:/Nmap/nmap.exe", "-oX", str(folder / "nmap.xml"), *command.args]
        return Scan(state="done", command=shlex.join(argv))

    store = ScanStore(tmp_path / "scans")
    service = ReconService(store, run_nmap=run_nmap, start_thread=lambda run, _label: run())
    scan = service.start_nmap(parse_command(text), targets, "", NmapInfo("fake", "7"))
    return store.load(scan.id).command, handed[0]


@pytest.mark.parametrize("text, kept", [
    ("--script-args password=p0130-secret", "nmap --script-args [removed] 192.0.2.1"),
    ("--script-args=user=admin,pass=p0130-secret", "nmap --script-args=[removed] 192.0.2.1"),
    ("-script-args smbpassword=p0130-secret", "nmap -script-args [removed] 192.0.2.1"),
    ("--script-arg creds.global=admin:p0130-secret", "nmap --script-arg [removed] 192.0.2.1"),
    ("-sV --script-args 'mysql-audit.password=p0130 secret' -p 3306",
     "nmap -sV --script-args [removed] -p 3306 192.0.2.1"),
])
def test_a_saved_nmap_scan_keeps_no_script_argument_value(tmp_path, text, kept):
    command, handed = run_kept(tmp_path, text, ["192.0.2.1"])

    assert command == kept
    assert handed == (*parse_command(text).args, "192.0.2.1")
    assert any("p0130" in word for word in handed)


def test_a_script_argument_with_no_value_of_its_own_takes_the_first_target(tmp_path):
    # Nmap reads the next word as the value, and here that is the first target.
    command, handed = run_kept(tmp_path, "-sV --script-args", ["192.0.2.1", "192.0.2.2"])

    assert command == "nmap -sV --script-args [removed] 192.0.2.2"
    assert handed == ("-sV", "--script-args", "192.0.2.1", "192.0.2.2")


@pytest.mark.parametrize("text, targets, kept", [
    ("-sV --script http-auth --script-args-file args.txt", ["192.0.2.1"],
     "nmap -sV --script http-auth --script-args-file args.txt 192.0.2.1"),
    ("-sV -- -oN --script-args-file", ["192.0.2.1"],
     "nmap -sV -- -oN --script-args-file 192.0.2.1"),
    ("--script auth --script-args-file=args.txt", ["192.0.2.1"],
     "nmap --script auth --script-args-file=args.txt 192.0.2.1"),
    ("--script 'http-title and safe' -p 80", ["192.0.2.1"],
     "nmap --script 'http-title and safe' -p 80 192.0.2.1"),
])
def test_the_record_keeps_every_other_word_as_typed(tmp_path, text, targets, kept):
    assert run_kept(tmp_path, text, targets)[0] == kept


@pytest.mark.parametrize("text, targets, kept", [
    (f"-- --script-args password={SECRET}", ["192.0.2.1"],
     "nmap -- --script-args [removed] 192.0.2.1"),
    (f"-sV -- 192.0.2.9 --script-args=pass={SECRET}", ["192.0.2.1"],
     "nmap -sV -- 192.0.2.9 --script-args=[removed] 192.0.2.1"),
    ("-sV -- --script-args", ["192.0.2.1"], "nmap -sV -- --script-args [removed]"),
])
def test_a_script_argument_after_the_end_of_the_options_is_recorded_without_its_value(
        tmp_path, text, targets, kept):
    store = ScanStore(tmp_path / "scans")
    handed = []

    def run_nmap(command, _nmap, _folder, **_hooks):
        handed.append(command.args)
        return Scan(state="done")

    service = ReconService(store, run_nmap=run_nmap, start_thread=lambda run, _label: run())
    scan = service.start_nmap(parse_command(text), targets, "", NmapInfo("fake", "7"))

    saved = store.load(scan.id)
    assert saved.command == kept
    for record in ((tmp_path / "scans" / scan.id / "scan.json").read_text(encoding="utf-8"),
                   json.dumps([scan_to_json(item) for item in service.list()]),
                   json.dumps(scan_to_json(saved))):
        assert holds_none_of(SECRET, record), record
    assert handed == [(*shlex.split(text), *targets)]


def test_an_imported_script_argument_after_the_end_of_the_options_is_recorded_without_it():
    scan = nmap_xml.parse_nmap_xml(nmap_file(f"nmap -- --script-args password={SECRET} host"))

    assert scan.command == "nmap -- --script-args [removed]"


@pytest.mark.parametrize("args, kept", [
    (("-sV", "--script-args"), "nmap -sV --script-args"),
    (("--script-args=",), "nmap --script-args=[removed]"),
])
def test_a_script_argument_option_with_nothing_after_it_is_recorded_as_typed(args, kept):
    assert recorded(args) == kept


def nmap_line(argv: list[str]) -> str:
    """*argv* as Nmap writes it into the root of its XML: each backslash and double quote with a
    backslash before it, a word with whitespace in double quotes, the words joined by blanks."""
    def quote(word: str) -> str:
        escaped = word.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"' if any(blank in word for blank in " \t\n\r\f\v") else escaped
    return " ".join(quote(word) for word in argv)


def nmap_file(args: str) -> bytes:
    """A whole Nmap XML file with *args* in its root, written as XML writes an attribute."""
    return (f'<nmaprun scanner="nmap" args={quoteattr(args)} version="7.95">'
            '<runstats><finished time="1" elapsed="0.5" exit="success"/></runstats>'
            "</nmaprun>").encode()


def holds_none_of(secret: str, text: str) -> bool:
    """Whether *text* holds no four characters of *secret* in a row."""
    return not any(secret[at:at + 4] in text for at in range(len(secret) - 3))


IMPORTED_SECRETS = [
    # Nothing after the first secret is kept: where the words of a file end is not trusted.
    (f"nmap --script-args password={SECRET} -p 80 192.0.2.1", "nmap --script-args [removed]"),
    (f"nmap --script-args=user=admin,pass={SECRET} 192.0.2.1", "nmap --script-args=[removed]"),
    (f"nmap -script-args smbpassword={SECRET} 192.0.2.1", "nmap -script-args [removed]"),
    (nmap_line(["nmap", "--script-args", f"password={SECRET[:4]} {SECRET[4:]}", "-p", "80",
                "192.0.2.1"]),
     "nmap --script-args [removed]"),
    (nmap_line(["C:\\Program Files\\Nmap\\nmap.exe", f"--script-args=pass={SECRET[:4]} "
                f'"{SECRET[4:]}\\', "192.0.2.1"]),
     '"C:\\\\Program Files\\\\Nmap\\\\nmap.exe" --script-args=[removed]'),
    # A quote Nmap never left open: where the value ends cannot be told, so the rest goes.
    (f'nmap --script-args "password={SECRET[:4]} {SECRET[4:]} -p 80 192.0.2.1',
     "nmap --script-args [removed]"),
]


@pytest.mark.parametrize("args, kept", IMPORTED_SECRETS)
def test_an_imported_file_keeps_no_script_argument_value_in_its_command(args, kept):
    assert nmap_xml.parse_nmap_xml(nmap_file(args)).command == kept


@pytest.mark.parametrize("args", [args for args, _kept in IMPORTED_SECRETS])
def test_a_saved_import_shows_no_script_argument_value_anywhere(tmp_path, args):
    store = ScanStore(tmp_path / "scans")
    service = ReconService(store)
    data = nmap_file(args)

    scan = service.import_xml(data, "imported")

    for text in ((tmp_path / "scans" / scan.id / "scan.json").read_text(encoding="utf-8"),
                 json.dumps([scan_to_json(item) for item in service.list()]),
                 json.dumps(scan_to_json(store.load(scan.id)))):
        assert holds_none_of(SECRET, text), text
    assert (tmp_path / "scans" / scan.id / "nmap.xml").read_bytes() == data


class EndedNmap:
    """The fake process writes the command in the XML root and leaves stdout empty."""

    def __init__(self, argv: list[str]):
        Path(argv[argv.index("-oX") + 1]).write_bytes(nmap_file(nmap_line(argv)))
        self.output, write_end = os.pipe()
        os.close(write_end)
        self.process = SimpleNamespace(poll=lambda: 0)

    def gone(self) -> bool:
        return True

    def end(self) -> bool:
        return True

    def close(self) -> None:
        os.close(self.output)


@pytest.mark.parametrize("started_empty", [False, True])
def test_a_scan_that_ran_keeps_no_script_argument_value_in_any_record(
        tmp_path, monkeypatch, started_empty):
    # With the command recorded at the start made empty, what the scan keeps is the run's own.
    if started_empty:
        monkeypatch.setattr(service_module, "recorded", lambda _args: "")
    handed = []

    def start_tree(argv, _env, *, split):
        handed.append(argv)
        return EndedNmap(argv)

    store = ScanStore(tmp_path / "scans")
    service = ReconService(
        store, start_thread=lambda run, _label: run(),
        run_nmap=lambda command, nmap, folder, **hooks: run_scan(
            command, nmap, folder, start_tree=start_tree, **hooks))
    text = f"-sV --script-args password={SECRET} -p 80"

    scan = service.start_nmap(parse_command(text), ["192.0.2.1"], "",
                              NmapInfo("C:/Nmap/nmap.exe", "7.95"))

    saved = store.load(scan.id)
    assert saved.state == "done"
    assert saved.command == "nmap -sV --script-args [removed] -p 80 192.0.2.1"
    for kept in ((tmp_path / "scans" / scan.id / "scan.json").read_text(encoding="utf-8"),
                 json.dumps([scan_to_json(item) for item in service.list()]),
                 json.dumps(scan_to_json(saved))):
        assert holds_none_of(SECRET, kept), kept
    assert f"password={SECRET}" in handed[0]


def not_started(_argv, _env, *, split):
    raise OSError("no such program")


@pytest.mark.parametrize("cancelled, start_tree, state", [
    (True, EndedNmap, "cancelled"), (False, not_started, "failed")])
def test_a_scan_that_never_ran_keeps_no_script_argument_value(
        tmp_path, cancelled, start_tree, state):
    command = parse_command(f"--script-args password={SECRET} 192.0.2.1")

    scan = run_scan(command, NmapInfo("C:/Nmap/nmap.exe", "7.95"), tmp_path,
                    on_output=print, on_host=print, on_progress=print,
                    should_cancel=lambda: cancelled, start_tree=start_tree)

    assert (scan.state, scan.command) == (state, "nmap --script-args [removed] 192.0.2.1")


@pytest.mark.parametrize("args", [
    "nmap -A 192.0.2.0/24",
    "nmap -sn 10.0.0.5",
    nmap_line(["C:\\Program Files\\Nmap\\nmap.exe", "-oX", "C:\\scans\\a b\\nmap.xml",
               "--script", "http-title and safe", "--script-args-file", "args.txt",
               "-p", "80", "--", "192.0.2.1"]),
    'nmap  --script  "unclosed  192.0.2.1',
    "",
])
def test_an_imported_command_with_no_secret_is_kept_word_for_word(args):
    assert nmap_xml.parse_nmap_xml(nmap_file(args)).command == args


@pytest.mark.parametrize("text, targets, kept", [
    (f"--proxies http://name:{SECRET}@127.0.0.1:8080", ["192.0.2.1"],
     "nmap --proxies http://name:[removed]@127.0.0.1:8080 192.0.2.1"),
    (f"--proxies=http://name:{SECRET}@127.0.0.1:8080", ["192.0.2.1"],
     "nmap --proxies=http://name:[removed]@127.0.0.1:8080 192.0.2.1"),
    (f"--proxies http://a:{SECRET}@proxy.example:3128,SOCKS4://b:{SECRET[::-1]}@[2001:db8::1]:1080",
     ["192.0.2.1"],
     "nmap --proxies http://a:[removed]@proxy.example:3128,SOCKS4://b:[removed]"
     "'@[2001:db8::1]:1080' 192.0.2.1"),
    (f"--proxies http://plain.example:3128,socks4://192.0.2.7:1080 ftp://u:{SECRET}@ftp.example",
     ["192.0.2.1"], "nmap --proxies http://plain.example:3128,socks4://192.0.2.7:1080 "
     "ftp://u:[removed]@ftp.example 192.0.2.1"),
    (f"--proxies 'http://name:{SECRET[:4]} @{SECRET[4:]}@127.0.0.1:8080'", ["192.0.2.1"],
     "nmap --proxies http://name:[removed]@127.0.0.1:8080 192.0.2.1"),
    ("--proxies http://[2001:db8::1]:8080 -sV", ["user@host.example"],
     "nmap --proxies 'http://[2001:db8::1]:8080' -sV user@host.example"),
])
def test_a_saved_scan_keeps_no_password_written_inside_an_address(tmp_path, text, targets, kept):
    store = ScanStore(tmp_path / "scans")
    handed = []

    def run_nmap(command, _nmap, _folder, **_hooks):
        handed.append(command.args)
        return Scan(state="done")

    service = ReconService(store, run_nmap=run_nmap, start_thread=lambda run, _label: run())
    scan = service.start_nmap(parse_command(text), targets, "", NmapInfo("fake", "7"))

    saved = store.load(scan.id)
    assert saved.command == kept
    for record in ((tmp_path / "scans" / scan.id / "scan.json").read_text(encoding="utf-8"),
                   json.dumps([scan_to_json(item) for item in service.list()]),
                   json.dumps(scan_to_json(saved))):
        assert holds_none_of(SECRET, record) and holds_none_of(SECRET[::-1], record), record
    assert handed == [(*shlex.split(text), *targets)]


def test_an_imported_file_keeps_no_password_written_inside_an_address():
    args = nmap_line(["nmap", "--proxies", f"http://name:{SECRET[:4]} {SECRET[4:]}@127.0.0.1:8080",
                      "-sV", f"socks4://u:{SECRET}@192.0.2.1"])

    assert nmap_xml.parse_nmap_xml(nmap_file(args)).command == "nmap --proxies http://name:[removed]"


@pytest.mark.parametrize("word, kept", [
    (f"http://name:ab://{SECRET}@host.example", "http://name:[removed]@host.example"),
    (f"http://name:{SECRET[:4]}\n{SECRET[4:]}@host.example", "http://name:[removed]@host.example"),
    ("http://host.example/a:b@c", "http://host.example/a:b@c"),
    ("http://user@host.example:8080/a@b", "http://user@host.example:8080/a@b"),
    ("http://user@proxy.example:3128", "http://user@proxy.example:3128"),
])
def test_an_address_has_a_password_only_between_its_name_and_its_host(word, kept):
    assert recorded(("--proxies", word)) == f"nmap --proxies {kept}"


@pytest.mark.parametrize("blank", list(" \t\n\r\f\v"))
def test_each_blank_nmap_puts_in_quotes_ends_a_word_of_an_imported_command(blank):
    line = f"nmap{blank}--script-args{blank}password={SECRET}{blank}-p 80"

    assert recorded_line(line) == f"nmap{blank}--script-args{blank}[removed]"


#: Letters no word of a made-up command holds but a secret. Every four characters of a secret in
#: a row hold one of them, so a record that holds none of them holds nothing of a secret.
MARKS = "JKQXZ"
PLAIN = ["-sV", "-p", "80,443", "-T4", "-Pn", "--top-ports", "20", "--script",
         "http-title and safe", "-oG", "-", "--min-rate=100", "--", "192.0.2.1", "example.net",
         "2001:db8::1", "--datadir", "C:\\nmap data\\", 'a"b', "it's", "[removed]",
         "http://127.0.0.1:8080", "http://[2001:db8::1]:8080", "socks4://h:1080,http://g:3128",
         "user@host", "zombie.invalid:113", "eth0:1", "key:value", "--script-args-file",
         "args.txt", "--proxies", "\u00a0", ""]
FILLING = [*"abc019 ,'\"\\=@:/{}\t", "\u00a0", "[removed]", "=-", "--"]
SPELLINGS = ["--script-args", "-script-args", "--script-arg", "--script-a", "--script-args=",
             "-script-args="]


def a_secret(rng: random.Random) -> str:
    return "".join(rng.choice(MARKS) + rng.choice(FILLING) + rng.choice(FILLING)
                   for _ in range(rng.randint(1, 5)))


def an_address(rng: random.Random) -> str:
    scheme = rng.choice(["http", "HTTP", "socks4", "ftp"])
    host = rng.choice(["127.0.0.1:8080", "[2001:db8::1]:1080", "proxy.example", "h"])
    if rng.random() < 0.3:
        return f"{scheme}://{host}"
    return f"{scheme}://{rng.choice(['name', '', 'a.b'])}:{a_secret(rng)}@{host}"


def a_secret_word(rng: random.Random) -> list[str]:
    kind = rng.randrange(4)
    if kind == 0:
        spelling = rng.choice(SPELLINGS)
        value = rng.choice([f"password={a_secret(rng)}", f"{{a={{b={a_secret(rng)}}}}}",
                            f"user=a,pass={a_secret(rng)},x=y", a_secret(rng)])
        return [spelling + value] if spelling.endswith("=") else [spelling, value]
    addresses = ",".join(an_address(rng) for _ in range(rng.randint(1, 3)))
    if kind == 1:
        return ["--proxies", addresses]
    if kind == 2:
        return [f"--proxies={addresses}"]
    return [an_address(rng)]


def made_up(rng: random.Random, secrets: bool) -> list[str]:
    words = []
    for _ in range(rng.randint(0, 8)):
        words += a_secret_word(rng) if secrets and rng.random() < 0.4 else [rng.choice(PLAIN)]
    return words


@pytest.mark.parametrize("seed", [20261208, 7, 4242])
def test_no_record_of_a_made_up_command_holds_a_secret_and_one_with_none_is_kept(seed):
    rng = random.Random(seed)
    for _ in range(400):
        secret_words = made_up(rng, secrets=True)
        for record in (recorded(tuple(secret_words)),
                       recorded_line(nmap_line(["nmap", *secret_words]))):
            assert not any(mark in record for mark in MARKS), (secret_words, record)
        plain = made_up(rng, secrets=False)
        assert recorded(tuple(plain)) == shlex.join(["nmap", *plain])
        # After an address with a port, a word with an @ may be the rest of a password.
        plain.sort(key=lambda word: "@" not in word)
        assert recorded_line(nmap_line(["nmap", *plain])) == nmap_line(["nmap", *plain])


def host_xml(address: str) -> bytes:
    return f"<host><address addr='{address}' addrtype='ipv4'/></host>".encode()


def addresses(hosts) -> list[str]:
    return [host.addresses[0].addr for host in hosts]


def test_a_full_nmap_host_list_keeps_the_first_hosts_and_counts_the_rest(monkeypatch):
    monkeypatch.setattr(nmap_xml, "MAX_HOSTS", 2)
    feed = nmap_xml.NmapXmlFeed()

    assert addresses(feed.feed(b"<nmaprun>" + host_xml("192.0.2.1"))) == ["192.0.2.1"]
    assert addresses(feed.feed(host_xml("192.0.2.2"))) == ["192.0.2.2"]
    assert feed.feed(host_xml("192.0.2.3")) == []
    assert feed.feed(host_xml("192.0.2.4")) == []
    assert feed.feed(b"<runstats><finished/></runstats></nmaprun>") == []
    scan = feed.close()

    assert addresses(scan.hosts) == ["192.0.2.1", "192.0.2.2"]
    assert scan.state == "done"
    assert scan.warnings == [
        "The host limit of 2 was reached. The first 2 hosts are kept. Hosts not kept: 2."]


def test_a_host_list_that_is_just_full_says_nothing(monkeypatch):
    monkeypatch.setattr(nmap_xml, "MAX_HOSTS", 2)
    scan = nmap_xml.parse_nmap_xml(b"<nmaprun>" + host_xml("192.0.2.1") + host_xml("192.0.2.2")
                                   + b"<runstats><finished/></runstats></nmaprun>")

    assert addresses(scan.hosts) == ["192.0.2.1", "192.0.2.2"]
    assert scan.warnings == []


def test_the_limit_is_written_with_its_thousands(monkeypatch):
    monkeypatch.setattr(nmap_xml, "MAX_HOSTS", 1000)
    scan = nmap_xml.parse_nmap_xml(
        b"<nmaprun>" + b"".join(host_xml(f"10.0.{n // 256}.{n % 256}") for n in range(2234))
        + b"<runstats><finished/></runstats></nmaprun>")

    assert len(scan.hosts) == 1000
    assert scan.warnings == [
        "The host limit of 1,000 was reached. The first 1,000 hosts are kept. "
        "Hosts not kept: 1,234."]


def test_an_imported_file_over_the_host_limit_says_how_many_hosts_it_did_not_keep(
        tmp_path, monkeypatch):
    monkeypatch.setattr(nmap_xml, "MAX_HOSTS", 1)
    store = ScanStore(tmp_path / "scans")
    data = (b"<nmaprun args='nmap -sn 192.0.2.0/30'>" + host_xml("192.0.2.1")
            + host_xml("192.0.2.2") + b"<host><address addr='192.0.2.3' addrtype='ipv4'/>")

    scan = ReconService(store).import_xml(data, "imported")
    saved = store.load(scan.id)

    assert addresses(saved.hosts) == ["192.0.2.1"]
    assert saved.state == "interrupted"
    assert ("The host limit of 1 was reached. The first 1 hosts are kept. Hosts not kept: 2."
            in saved.warnings)


def test_a_scan_that_ran_saves_how_many_hosts_it_did_not_keep(tmp_path, monkeypatch):
    monkeypatch.setattr(nmap_xml, "MAX_HOSTS", 1)

    def run_nmap(command, nmap, folder, *, on_host, **_hooks):
        feed = nmap_xml.NmapXmlFeed()
        for chunk in (b"<nmaprun>", host_xml("192.0.2.1"), host_xml("192.0.2.2"),
                      b"<runstats><finished/></runstats></nmaprun>"):
            for host in feed.feed(chunk):
                on_host(host)
        return feed.close()

    store = ScanStore(tmp_path / "scans")
    service = ReconService(store, run_nmap=run_nmap, start_thread=lambda run, _label: run())
    scan = service.start_nmap(parse_command("-sn"), ["192.0.2.0/30"], "", NmapInfo("fake", "7"))
    saved = store.load(scan.id)

    assert addresses(saved.hosts) == ["192.0.2.1"]
    assert saved.warnings == [
        "The host limit of 1 was reached. The first 1 hosts are kept. Hosts not kept: 1."]
