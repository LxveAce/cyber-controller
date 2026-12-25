"""Check the complete diagnostics report, including notes and log records. The ring and user
details are fixtures. No board, port or network is involved.
"""

from __future__ import annotations

import hashlib
import logging

import pytest

from src.core import diagnostics
from src.core.log_files import KeptLogHandler
from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.core.serial_handler import ConnectionState, SerialConnection
from src.core.target_ingest import TargetIngestor
from src.models.target import TargetType
from src.protocols import get_protocol
from tests.test_bytes_are_heard import _Reads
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
     "the flash ended at 12:00", ["MIIEvQ", "BKcwgg", "the flash ended at 12:00"], ["my key:"],
     "private-key"),
    ("-----BEGIN RSA PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-128-CBC,0A1B2C3D\n\n"
     "MIIEowIBAAKCAQEA\nit stopped there", ["MIIEow", "Proc-Type: 4,ENCRYPTED",
                                               "it stopped there"], [], "private-key"),
    ('pem = ["-----BEGIN PRIVATE KEY-----",\n"MIIEvQIBADANBgkqhkiG9w0BAQEFAASC",\n"ZmFrZQ=="]\n'
     "the flash ended", ["MIIEvQ", "ZmFrZQ", "the flash ended"], [], "private-key"),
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
    if kind == "private-key":
        assert "the record after it" not in made.text
    else:
        assert "the record after it" in made.text
    assert all(part in made.text for part in stays), made.text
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


@pytest.mark.parametrize("lines, markers", [
    (["sent join -p=Amber951 -p=Cedar763", "echo (amber951) tag=Cedar763"],
     ["Amber951", "Cedar763"]),
    (["sent join -p=", "Quartz903", "reply=QUARTZ903"], ["Quartz903"]),
    (["token=", "", "Birch573", "echo [Birch573]"], ["Birch573"]),
    (["password=Blue756\rGreen824", "echo Blue756 Green824"], ["Blue756", "Green824"]),
    (["sent #TO,board,", "HUB,6,Frost697*69", "echo preFrost697post"], ["Frost697"]),
    (["sent #HUB,6,", "Flint389*69", "echo (FLINT389)"], ["Flint389"]),
    (["sent:#HUB,6,Stone283*69", "echo xStone283y"], ["Stone283"]),
    (["#HUB,6,ab2f91ce713238ac", "b643f9ba76217237*69", "echo b643f9ba76217237"],
     ["ab2f91ce713238ac", "b643f9ba76217237"]),
    (['password="Sky931', 'Lake732"', "echo Lake732"], ["Sky931", "Lake732"]),
    (["sent AT+CWJAP=\"Guest\",\"Moss726\"", "echo: Moss726"], ["Moss726"]),
    (["api_\x1b[32mkey=Cloud692\x1b[0m", "echo Cloud692"], ["Cloud692"]),
    (["GET /?token=Fern914&sid=Dune682 HTTP/1.1", "echo Fern914 Dune682"],
     ["Fern914", "Dune682"]),
])
def test_no_secret_reaches_a_flushed_log_or_export(ring, tmp_path, lines, markers):
    path = tmp_path / "session.log"
    handler = KeptLogHandler(str(path), 65536, 2, encoding="utf-8")
    handler.setFormatter(diagnostics.LogLineFormatter(diagnostics._LOG_FORMAT))
    diagnostics.note_log_file(path, handler)
    logger = logging.Logger("board")
    logger.addHandler(handler)
    logger.addHandler(ring)
    try:
        for line in [*lines, "status ready"]:
            logger.info("%s", line)
            handler.flush()
            disk = path.read_bytes()
            assert all(marker.lower().encode() not in disk.lower() for marker in markers)
            assert all(marker.lower() not in str(ring.records()).lower() for marker in markers)
        assert b"status ready" in disk
        for source in ("log_file", "this_run"):
            made = report(logs=source)
            data = made.text.encode()
            assert hashlib.sha256(data).hexdigest() == made.sha256
            assert b"status ready" in data
            assert all(marker.lower().encode() not in data.lower() for marker in markers)
    finally:
        handler.close()
    ring.clear()
    said(ring, "label=" + markers[0])
    assert markers[0] in report().text


def test_note_and_terminal_find_earlier_echoes_and_keep_other_sessions_separate(ring):
    owner = object()
    for line in ("echo xJade963y", "sent #HUB,6,", "Jade963*69", "echo JADE963"):
        ring.terminal_line(owner, 1, "INERT", line)
    ring.terminal_line(owner, 2, "INERT", "label=Jade963")
    made = report("echo [Reed735]\nsent join -p=\nReed735\nreply=REED735")
    first, second = made.text.split("## Terminal source 2")
    assert "jade963" not in first.lower()
    assert "reed735" not in first.lower()
    assert "label=Jade963" in second


def test_terminal_remembers_a_secret_after_its_command_leaves_the_tail(monkeypatch):
    ring = diagnostics.RingLogHandler(terminal_bytes=256)
    monkeypatch.setattr(diagnostics, "_RING", ring)
    owner = object()
    ring.terminal_line(owner, 1, "INERT", "join -p=Willow824")
    for _ in range(50):
        ring.terminal_line(owner, 1, "INERT", "ok ...")
    ring.terminal_line(owner, 1, "INERT", "reply: Willow824.")
    ring.terminal_line(owner, 1, "INERT", "status ready")
    shown = report().text
    assert "status ready" in shown
    assert "Willow824" not in shown


def test_a_literal_line_end_after_a_signed_link_keeps_the_next_report_field(ring):
    signed = "https://example.invalid/firmware?sig=sample"
    said(ring, f"log_url={signed}\\nlog_status=failed")
    made = report(f"note_url={signed}\\nnote_status=failed", logs="this_run")
    assert "sample" not in made.text
    assert "note_url=https://example.invalid/firmware<secret>\\nnote_status=failed" in made.text
    assert "log_url=https://example.invalid/firmware<secret>\\nlog_status=failed" in made.text
    assert made.removed["secret"] == 2


@pytest.mark.parametrize("end", ("", "\n", "\r\n", "\r"),
                         ids=("whole", "lf-cut", "crlf-cut", "cr-cut"))
@pytest.mark.parametrize("position", (0, 1, 2), ids=("first", "middle", "last"))
def test_a_network_name_with_signed_links_stays_data_and_keeps_report_fields(end, position):
    bus = EventBus()
    pool = TargetPool(bus)
    sent: list[tuple[str, str]] = []
    decisions: list[str] = []
    bus.subscribe("route.fired", lambda topic, _payload: decisions.append(topic))
    bus.subscribe("route.refused", lambda topic, _payload: decisions.append(topic))
    bus.subscribe("route.uncertain", lambda topic, _payload: decisions.append(topic))
    router = AutoRouter(bus, lambda port, command: sent.append((port, command)),
                        needs_confirm=lambda _port, _command: False)
    router.add_rule(RoutingRule(name="safe-only", target_type=TargetType.AP,
                                ssid_pattern="safe", device_port="INERT",
                                command_template="observe", cooldown=30.0))
    safe = "AP: safe BSSID: DE:AD:BE:EF:00:11 Ch: 6 RSSI: -42"
    signed = "https://example.invalid/fw?sig=airsecret\\nstatus=failed"
    suspect = f"AP: nearby{end}{signed} BSSID: AA:BB:CC:DD:EE:FF Ch: 6 RSSI: -42"
    lines = [safe, safe]
    lines.insert(position, suspect)
    conn = SerialConnection("NO-SUCH-PORT-FOR-A-TEST")
    TargetIngestor(pool).attach(conn, get_protocol("marauder"))
    conn._serial = _Reads(conn, [("\n".join(lines) + "\n").encode()])
    conn._set_state(ConnectionState.CONNECTED)
    try:
        conn._reader_loop()
        assert sent == [("INERT", "observe")]
        assert decisions == ["route.fired"]
    finally:
        router.close()

    before = "https://example.invalid/before?sig=beforesecret\\nstate=before"
    after = "https://example.invalid/after?sig=aftersecret\\nstate=after"
    made = report(f"{before}\n{suspect}\n{after}", logs="none")
    assert all(value not in made.text for value in ("beforesecret", "airsecret", "aftersecret"))
    assert "https://example.invalid/before<secret>\\nstate=before" in made.text
    assert "https://example.invalid/fw<secret>\\nstatus=failed" in made.text
    assert "https://example.invalid/after<secret>\\nstate=after" in made.text
    assert made.removed["secret"] == 3
