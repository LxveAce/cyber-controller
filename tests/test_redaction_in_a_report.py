"""What the redactor takes out leaves a diagnostics report, from the person's note and from a log
record alike: each form the redactor once let through, read in a report made whole.

No board, no port, no network. The ring is the report tests' own stand-in, and the home folder and
the user are handed in, never read from this computer.
"""

from __future__ import annotations

import pytest

from src.core import diagnostics
from tests.test_diagnostics_report import report, said
from tests.test_redaction import _here, _short_names


@pytest.fixture
def ring(monkeypatch):
    handler = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", handler)
    monkeypatch.setattr(diagnostics, "_LOG_FILE", None)
    return handler

#: A text a report is given, what of it must not be in the report, what of it must stay, and the
#: kind it is counted under.
MISSES = [
    ("seen at ip_2001:db8::1 now", ["ip_", "2001", "db8"], ["seen at", "now"], "address"),
    ("from id12345:db8::1 now", ["id12345", "db8"], ["from", "now"], "address"),
    ("seen at id7192.168.1.5 now", ["id7", "192.168", "1.5"], ["seen at", "now"], "address"),
    ("bssid ch10a:1b:2c:3d:4e:5f seen", ["ch10a", "1b:2c", "4e:5f"], ["bssid", "seen"], "mac"),
    ("my key:\n-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\nBKcwggSjAgEAAoIB\n"
     "the flash ended at 12:00", ["MIIEvQ", "BKcwgg"], ["my key:", "the flash ended at 12:00"],
     "private-key"),
    ("-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0A1B2C3D\n\n"
     "MIIEowIBAAKCAQEA\nit stopped there", ["MIIEow"],
     ["Proc-Type: 4,ENCRYPTED", "it stopped there"], "private-key"),
    ('pem = ["-----BEGIN PRIVATE KEY-----",\n"MIIEvQIBADANBgkqhkiG9w0BAQEFAASC",\n"ZmFrZQ=="]\n'
     "the flash ended", ["MIIEvQ", "ZmFrZQ"], ['pem = ["', "the flash ended"], "private-key"),
    (r'saved {"file": "\\\\nas\\share\\x.pcap"} then', ["nas", "share"], ["saved", ".pcap"],
     "path"),
    (r"saved \\\\\\\\nas\\\\\\\\share\\\\\\\\x.pcap then", ["nas", "share"], ["saved", ".pcap"],
     "path"),
    (r"open \\?\UNC\nas\share\x.pcap failed", ["nas", "share"], ["open", ".pcap failed"], "path"),
    ("copied //nas/share/x.pcap", ["nas", "share"], ["copied", ".pcap"], "path"),
    ("[PMKID] AA:BB:CC:DD:EE:FF 0a1b2c3d4e5f60718293a4b5c6d7e8f9", ["AA:BB", "0a1b2c3d"],
     ["[PMKID]"], "hash-line"),
    ("PMKID bssid=AA:BB:CC:DD:EE:FF pmkid=0a1b2c3d4e5f60718293a4b5c6d7e8f9", ["0a1b2c3d"],
     ["pmkid="], "hash-line"),
    ("wpa*02*0a1b2c3d4e5f60718293a4b5c6d7e8f9*aabbccddeeff", ["0a1b2c3d", "aabbcc"], [],
     "hash-line"),
    ("Download failed for marauder: 404 Client Error: Not Found for url: "
     "https://release-assets.githubusercontent.com/a/b?sp=r&sig=AbCdEf&jwt=eyJ0eXAi",
     ["AbCdEf", "eyJ0eXAi"], ["Download failed for marauder", "release-assets.github"], "secret"),
    ("HTTPSConnectionPool(host='objects.githubusercontent.com', port=443): Max retries exceeded "
     "with url: /a/b?X-Amz-Credential=AKIAEXAMPLE&X-Amz-Signature=0a1b2c3d (Caused by x)",
     ["AKIAEXAMPLE", "0a1b2c3d"], ["Max retries exceeded", "/a/b", "(Caused by x)"], "secret"),
    ("got https://storage.googleapis.com/b/fw.bin?X-Goog-Credential=svc9&amp;"
     "X-Goog-Signature=0a1b2c3d done", ["svc9", "0a1b2c3d"],
     ["got", "storage.googleapis.com/b/fw.bin", "done"], "secret"),
    ("copied from C:\\Users\\robin.old\\fw.bin", ["robin", "~.old"], ["copied from", ".bin"],
     "path"),
]


@pytest.mark.parametrize("text, gone, stays, kind", MISSES)
def test_what_the_redactor_once_let_through_leaves_the_note(ring, text, gone, stays, kind):
    made = report(text, logs="none")
    assert not [part for part in gone if part in made.text], made.text
    assert all(part in made.text for part in [*stays, "## This computer and this app"]), made.text
    assert made.removed.get(kind)


@pytest.mark.parametrize("text, gone, stays, kind", MISSES)
def test_what_the_redactor_once_let_through_leaves_a_log_record(ring, text, gone, stays, kind):
    said(ring, text)
    said(ring, "the record after it")
    made = report("it broke")
    assert not [part for part in gone if part in made.text], made.text
    assert all(part in made.text for part in [*stays, "the record after it"]), made.text
    assert made.removed.get(kind)


def test_the_short_form_of_the_home_leaves_the_note_and_a_log_record(ring, monkeypatch):
    _short_names(monkeypatch, {"C:\\Users\\Robin Q. Example": "C:\\Users\\ROBINQ~1.EXA"})
    known = _here(monkeypatch, home="C:\\Users\\Robin Q. Example", environment={},
                  login="robin", node="deskbox", hostname="deskbox")
    said(ring, "unpacked into C:\\Users\\ROBINQ~1.EXA\\AppData\\Local\\Temp\\fw")
    made = report("temp is C:\\Users\\ROBINQ~1.EXA\\AppData\\Local\\Temp", known=known)
    assert "ROBINQ~1" not in made.text
    assert "unpacked into ~\\AppData\\Local\\Temp\\fw" in made.text
    assert "temp is ~\\AppData\\Local\\Temp" in made.text


def test_a_split_secret_leaves_neither_the_note_nor_a_log_record(ring):
    said(ring, "password=logfirst\rloglast\r\nrecord after it")
    made = report("password=notefirst\rnotelast\r\nvisible note", logs="this_run")
    assert all(part not in made.text for part in ("logfirst", "loglast", "notefirst", "notelast"))
    assert "visible note" in made.text
    assert "record after it" in made.text
    assert made.removed["secret"] == 2


def test_a_literal_line_end_after_a_signed_link_keeps_the_next_report_field(ring):
    signed = "https://example.invalid/firmware?sig=sample"
    said(ring, f"log_url={signed}\\nlog_status=failed")
    made = report(f"note_url={signed}\\nnote_status=failed", logs="this_run")
    assert "sample" not in made.text
    assert "note_url=https://example.invalid/firmware<secret>\\nnote_status=failed" in made.text
    assert "log_url=https://example.invalid/firmware<secret>\\nlog_status=failed" in made.text
    assert made.removed["secret"] == 2
