"""Orbic checks, reports and installation against a stand-in hotspot. No socket or tool is used."""

import html
import json
import secrets
import sys
from base64 import b64encode
from contextlib import contextmanager
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core import tool_process
from src.core.backends import adb_backend
from tests.support.orbic import ORBIC
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import factory, sign_in

PREFIX = "accessories.orbic."
PASSWORD = "Pass word/42+x"
CLEAR = {"conflict": False, "orbic_iface": "Remote NDIS Device", "other_ifaces": []}
CONFLICT = dict(CLEAR, conflict=True, other_ifaces=["Home Ethernet"])
UNKNOWN = "Device state unknown. Reconnect and check before retrying."


def ndjson(*rows):
    return "\n".join(row if isinstance(row, str) else json.dumps(row) for row in rows).encode()


# The shapes are those EFForg/rayhunter v0.13.0 serializes: SystemStats and ManifestStats in
# daemon/src/stats.rs, ManifestEntry in qmdl_store.rs, AnalysisStatus in analysis.rs, and
# ReportMetadata and AnalysisRow in lib/src/analysis/analyzer.rs.
OLD, DONE, LIVE = "1767225600", "1767232800", "1767240000"
RUNTIME = {"rayhunter_version": "0.13.0", "system_os": "Linux 3.18.48", "arch": "armv7l"}


def row(*events, skipped=None):
    return {"packet_timestamp": "2026-01-01T02:01:00.123+00:00", "skipped_message_reason": skipped,
            "events": list(events)}


def observation(level):
    return {"event_type": level, "message": "private-observation (packet 7)"}


HEADER = {"analyzers": [{"name": "<b>cell</b>", "description": "Test", "version": 1},
                        {"name": "No NAS Messages", "description": "Test", "version": 1}],
          "rayhunter": RUNTIME, "report_version": 2}
FULL = ndjson(HEADER, row(observation("High"), None), row(observation("Low"), None),
              row(None, None, skipped="Unsupported"))


def entry(name, start, end, size):
    return {"name": name, "start_time": start, "last_message_time": end, "qmdl_size_bytes": size,
            **RUNTIME, "stop_reason": None, "upload_time": None, "gps_mode": "Disabled",
            "compressed": True}


def replies():
    return {
        "/api/system-stats": {
            "disk_stats": {"partition": "/data/rayhunter-data/qmdl", "total_size": "200.5M",
                           "used_size": "80.1M", "available_size": "120.4M", "used_percent": "39%",
                           "mounted_on": "/data/rayhunter-data/qmdl", "available_bytes": 126248550},
            "memory_stats": {"total": "159.9M", "used": "149.1M", "free": "10.8M"},
            "runtime_metadata": RUNTIME,
            "battery_status": {"level": 75, "is_plugged_in": True}},
        "/api/qmdl-manifest": {
            "entries": [entry(OLD, "2026-01-01T00:00:00.123456789+00:00",
                              "2026-01-01T01:00:00.123456789+00:00", 5),
                        entry(DONE, "2026-01-01T02:00:00.123456789+00:00",
                              "2026-01-01T03:00:00.123456789+00:00", 9)],
            "current_entry": entry(LIVE, "2026-01-01T04:00:00.123456789+00:00", None, 0)},
        "/api/analysis": {"queued": [OLD], "running": None, "finished": [OLD, DONE]},
        "/api/analysis-report/" + DONE: FULL,
        "/api/analysis-report/" + LIVE: ndjson(HEADER, "malformed", row(None, observation("Medium"))),
    }


@contextmanager
def opened():
    state = SimpleNamespace(replies=replies(), asked=[], networks=dict(CLEAR), device=ORBIC, starts=[], holds=[],
                            code=0, gone=True, lines=[])

    def get(url, *, timeout, allow_redirects, stream):
        prefix = "http://192.168.1.1:8080"
        assert url.startswith(prefix) and not allow_redirects and stream
        path = url.removeprefix(prefix)
        state.asked.append(path)
        if path not in state.replies:
            raise ConnectionError(path)
        body = state.replies[path]
        if isinstance(body, int):
            return SimpleNamespace(status_code=body, close=lambda: None)
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        raw = BytesIO(body)
        return SimpleNamespace(status_code=200, close=lambda: None, raw=SimpleNamespace(
            read=lambda size, decode_content: raw.read(size)))

    def run(argv, heard, *, echo, name, silence):
        state.starts.append(list(argv))
        state.holds.append(app.extensions["cc_runtime_work"].snapshot())
        heard(tool_process.CommandEcho(echo))
        for line in state.lines:
            heard(line)
        if not state.gone:
            heard(tool_process.RunnerNotice("[note] " + tool_process.NOT_SEEN_GONE))
        return state.code

    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch.object(adb_backend.requests, "get", get),
        patch.object(adb_backend, "orbic_networks", lambda address: state.networks),
        patch.object(adb_backend, "orbic_device", lambda address: state.device, create=True),
        patch.object(adb_backend, "find_installer", return_value="C:/private/installer.exe") as state.find,
        patch.object(adb_backend, "provision_installer",
                     return_value="C:/private/installer.exe") as state.provision,
        patch.object(tool_process, "run", run),
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        state.audit = app.extensions["cc_field"].audit = Mock()
        state.app = app
        state.client, state.headers = sign_in(app)
        state.bench = Bench(state.client, "accessories")
        yield state


@pytest.fixture
def desk():
    with opened() as state:
        yield state


def read(desk, op, **fields):
    reply = desk.bench.send(op if isinstance(op, dict) else PREFIX + op, **fields)
    assert reply.state == "done", reply
    return reply.result


def install(desk, **options):
    return desk.bench.send(PREFIX + "install", **{"admin_password": PASSWORD, **options})


def test_catalogue_keeps_names_places_and_access(desk):
    items = {c["id"]: c for c in desk.bench.snapshot()["commands"]}
    labels = {"status": "Check status", "refresh": "Check again", "dashboard": "open dashboard",
              "snapshot": "Live view", "report": "Report", "export": "Export HTML",
              "install": "Install rayhunter"}
    for op, label in labels.items():
        item = items[PREFIX + op]
        assert item["label"] == label
        assert item["menuPath"] == ["Tools", "Devices", "Accessories", "Orbic / rayhunter", label]
        assert item["dangerClass"] == (["ADMIN", "WRITES"] if op == "install" else ["READ"])
        assert item["roles"] == (["operator"] if op in ("install", "dashboard")
                                 else ["operator", "viewer"])
        assert item["hosts"] == ["browser", "webview", "qtwebengine"]
        assert item["context"] == ["document"] and item["prerequisites"] == []
        assert not {"name", "admin_ip", "address"} & item["requestSchema"].keys()
    assert not desk.asked and not desk.starts


def test_a_viewer_reads_but_cannot_install_or_open_the_dashboard(desk):
    with patch("src.ui.web.gate_api.made_here", return_value=False):
        rows = desk.bench.send(PREFIX + "snapshot").result["recordings"]
        assert desk.bench.send(rows[1]["report"]).result["listed"] is True
        desk.asked.clear()
        for op, fields in (("dashboard", {}), ("install", {"admin_password": PASSWORD})):
            assert desk.bench.send(PREFIX + op, **fields).state == "refused"
    assert not desk.asked and not desk.starts


@pytest.mark.parametrize("op", ["status", "refresh"])
def test_status_names_each_fact_apart(desk, op):
    found = read(desk, op)
    assert found["address"] == "192.168.1.1" and found["reach"] == "Answers"
    assert found["service"] == "Running" and found["version"] == "0.13.0"
    assert found["installer"] == "Ready on this computer"
    assert "No conflict found" in found["network"] and "does not prove" in found["note"]
    assert found["again"]["$offer"] == PREFIX + "refresh"
    assert desk.asked == ["/api/system-stats"]

    desk.networks = CONFLICT
    assert "Home Ethernet" in read(desk, op)["network"] and "different device" in read(desk, op)["network"]
    desk.networks = None
    assert read(desk, op)["network"].startswith("Unknown.")
    desk.networks = dict(CLEAR, orbic_iface=None)
    assert read(desk, op)["network"].startswith("No adapter")
    desk.networks = dict(CLEAR, orbic_iface=None, other_ifaces=["Wi-Fi"])
    assert "Make sure it is the Orbic's own network" in read(desk, op)["network"]
    desk.networks = dict(CLEAR, orbic_iface=None, other_ifaces=["Wi-Fi", "Home Ethernet"])
    assert read(desk, op)["network"].startswith("Conflict.")

    desk.replies["/api/system-stats"] = 404
    desk.find.return_value = None
    other = read(desk, op)
    assert other["reach"] == "Answers" and other["service"].startswith("Not confirmed")
    assert other["version"] == "Unknown" and other["installer"] == "Downloads on first install"


def test_a_failed_read_dates_the_last_sample_and_offers_nothing(desk):
    assert read(desk, "snapshot")["last"]
    desk.replies.clear()
    for op in ("status", "refresh", "snapshot"):
        assert "UTC" in read(desk, op)["last"]
    gone = read(desk, "snapshot")
    assert gone["transport"] == "No answer" and gone["recordings"] == []
    assert {gone[key] for key in ("recording", "analysis", "battery", "storage", "version")} == {"Unknown"}
    down = read(desk, "status")
    assert down["reach"] == "No answer" and down["service"] == down["version"] == "Unknown"
    assert Bench(desk.client, "accessories").send(PREFIX + "status").result["last"] is None


def test_live_view_lists_recordings_newest_first(desk):
    live = read(desk, "snapshot")
    assert live["transport"] == "Answers" and live["recording"] == LIVE
    assert live["battery"] == "75%, plugged in" and live["storage"] == "120.4M free of 200.5M"
    assert live["analysis"] == "Idle, 1 waiting" and "UTC" in live["read"]
    rows = live["recordings"]
    assert [(row["name"], row["status"]) for row in rows] == [
        (LIVE, "Recording now"), (DONE, "Finished"), (OLD, "Finished")]
    assert rows[0]["ended"] == "Still recording" and rows[0]["size"] == 0
    assert rows[1]["started"] == "2026-01-01 02:00:00 UTC" and rows[1]["size"] == 9


def test_missing_and_odd_live_facts_stay_unknown(desk):
    del desk.replies["/api/qmdl-manifest"]
    partial = read(desk, "snapshot")
    assert "Missing recording list" in partial["transport"]
    assert partial["recording"] == "Unknown" and partial["recordings"] == []
    assert partial["battery"] == "75%, plugged in"
    desk.replies["/api/system-stats"] = {"battery_status": {"level": True}, "disk_stats": [1],
                                         "runtime_metadata": {"rayhunter_version": ["x"]}}
    desk.replies["/api/analysis"] = {}
    desk.replies["/api/qmdl-manifest"] = {"entries": [
        {"name": "../secret"}, {"name": "400", "start_time": "0001-01-01T00:00:00+23:00",
                                "last_message_time": 7, "qmdl_size_bytes": -1}], "current_entry": None}
    odd = read(desk, "snapshot")
    assert {odd[key] for key in ("battery", "storage", "version", "analysis")} == {"Unknown"}
    assert odd["recording"] == "Not recording"
    row, = odd["recordings"]
    assert (row["name"], row["started"], row["ended"], row["size"]) == ("400", "Unknown", "Unknown", None)


def test_a_long_list_says_how_many_are_left_out(desk):
    desk.replies["/api/qmdl-manifest"] = {"entries": [{"name": str(n)} for n in range(250)]}
    live = read(desk, "snapshot")
    assert len(live["recordings"]) == 200 and live["recordings"][0]["name"] == "249"
    assert "newest 200 of 250" in live["note"]


def test_reports_show_counts_coverage_and_gaps_without_messages(desk):
    live, done, _ = read(desk, "snapshot")["recordings"]
    full = read(desk, done["report"])
    assert full["coverage"] == "Complete" and full["recording"] == DONE and full["final"] == "Yes"
    assert (full["high"], full["medium"], full["low"], full["skipped"], full["rows"]) == (1, 0, 1, 1, 3)
    assert full["gaps"] == ["The list has no recording from 2026-01-01 01:00:00 UTC to 2026-01-01 02:00:00 UTC."]
    assert "heuristic" in full["note"] and full["export"]["$offer"] == PREFIX + "export"
    partial = read(desk, live["report"])
    assert partial["coverage"].startswith("Incomplete") and partial["medium"] == 1
    assert "Unreadable lines are not counted." in partial["gaps"]
    assert partial["final"] == "No. The recording is still running."
    assert "private-observation" not in str((full, partial))


def test_export_is_escaped_redacted_and_carries_its_digest(desk):
    _, done, _ = read(desk, "snapshot")["recordings"]
    desk.asked.clear()
    made = read(desk, done["export"])
    assert desk.asked == ["/api/qmdl-manifest", "/api/analysis", "/api/analysis-report/" + DONE,
                          "/api/analysis", "/api/system-stats"]
    text = made["file"]["html"]
    assert made["file"]["name"] == f"rayhunter-{DONE}.html"
    assert made["file"]["digest"] in text and made["file"]["size"] == len(text.encode())
    assert html.escape("<b>cell</b>") in text and "<b>cell</b>" not in text
    assert "private-observation" not in text and "(redacted)" in text
    assert "Complete coverage" in made["outcome"]
    desk.audit.assert_any_call("rayhunter_export", workspace_command=PREFIX + "export",
                               scope="accessories", subjects=(), detailed=False)


def test_a_report_of_a_running_recording_is_not_complete(desk):
    live, _, _ = read(desk, "snapshot")["recordings"]
    desk.replies["/api/analysis-report/" + LIVE] = ndjson(HEADER, row(observation("Low"), None))
    found = read(desk, live["report"])
    assert found["coverage"].startswith("Incomplete") and found["low"] == 1
    assert found["final"] == "No. The recording is still running."
    made = read(desk, live["export"])
    assert "Incomplete coverage (recording-active)" in made["file"]["html"]
    assert made["outcome"].startswith("Incomplete coverage. The recording was still running.")
    settled = read(desk, read(desk, "snapshot")["recordings"][1]["export"])
    assert "still running" not in settled["outcome"]


@pytest.mark.parametrize("state", [
    {"queued": DONE, "running": None, "finished": [DONE]}, {"queued": [], "running": None},
    {"queued": [], "running": 7, "finished": [DONE]}, {"queued": [[DONE]], "running": None, "finished": [DONE]},
    {"queued": [], "running": "", "finished": [DONE]}, {"queued": {}, "running": None, "finished": [DONE]},
    {"queued": [], "running": None, "finished": [OLD]}, {"queued": [], "running": None, "finished": []},
    {"queued": [], "running": None, "finished": [DONE, 7]},
    {"queued": [], "running": None, "finished": [DONE, None]}])
def test_a_malformed_analysis_state_proves_nothing(desk, state):
    _, done, _ = read(desk, "snapshot")["recordings"]
    desk.replies["/api/analysis"] = state
    found = read(desk, done["report"])
    assert found["final"].startswith("Unknown") and found["coverage"] != "Complete"
    assert found["export"] is None and read(desk, done["export"])["file"] is None
    older = older_page(desk, "report", DONE)
    assert older["complete"] is False and "analysis-unknown" in older["coverage"]


def older_page(desk, what, name):
    answer = desk.client.get("/api/rayhunter/" + what, query_string={"name": name})
    assert answer.status_code == 200
    return answer.get_json()


def test_the_older_page_reads_and_exports_a_finished_report(desk):
    found = older_page(desk, "report", DONE)
    assert found["complete"] is True and found["coverage"] == "complete"
    assert found["counts"]["by_level"] == {"Informational": 0, "Low": 1, "Medium": 0, "High": 1}
    assert (found["total_rows"], found["counts"]["skipped"]) == (3, 1)
    made = older_page(desk, "export", DONE)
    assert made["json"]["complete"] is True and made["json"]["selected_recording"] == DONE
    assert "Incomplete coverage" not in made["html"] and made["digest"] in made["html"]
    assert "private-observation" not in str(made)

    desk.replies["/api/analysis-report/" + LIVE] = ndjson(HEADER, row(observation("Low"), None))
    assert older_page(desk, "report", LIVE)["coverage"] == "recording-active"
    running = older_page(desk, "export", LIVE)
    assert running["json"]["complete"] is False
    assert "Incomplete coverage (recording-active)" in running["html"]


class Finishing(dict):
    def __init__(self, replies, added):
        super().__init__(replies)
        self.added = added

    def __getitem__(self, key):
        if key == "/api/analysis-report/" + DONE:
            state = self["/api/analysis"]
            self["/api/analysis"] = {**state, "finished": [*state["finished"], *self.added]}
        return super().__getitem__(key)


def test_another_recording_finishing_does_not_change_the_selected_report(desk):
    _, done, _ = read(desk, "snapshot")["recordings"]
    desk.replies = Finishing(desk.replies, [OLD])
    desk.replies["/api/analysis"]["queued"] = []
    found = read(desk, done["report"])
    assert found["coverage"] == "Complete" and found["final"] == "Yes"
    assert "Complete coverage" in read(desk, found["export"])["outcome"]


@pytest.mark.parametrize("count, report, rows", [(1, ndjson(HEADER), 0), (2, FULL, 3)],
                         ids=["one more completion", "two to four completions"])
def test_an_analysis_that_finishes_during_the_read_is_seen(desk, count, report, rows):
    _, done, _ = read(desk, "snapshot")["recordings"]
    desk.replies = Finishing(desk.replies, [DONE] * count)
    before = [OLD] + [DONE] * count
    desk.replies["/api/analysis"]["finished"] = before
    desk.replies["/api/analysis-report/" + DONE] = report
    found = read(desk, done["report"])
    assert found["rows"] == rows
    assert found["coverage"].startswith("Incomplete")
    assert found["final"].startswith("No. A new analysis") and found["export"] is None
    desk.replies["/api/analysis"]["finished"] = before
    made = read(desk, done["export"])
    assert made["file"] is None and "Read the report again" in made["outcome"]
    older = older_page(desk, "report", DONE)
    assert older["complete"] is False and older["coverage"] == "analysis-changed"
    assert "Incomplete coverage (analysis-changed)" in older_page(desk, "export", DONE)["html"]


def test_a_recording_analyzed_again_before_the_read_is_final(desk):
    _, done, _ = read(desk, "snapshot")["recordings"]
    desk.replies["/api/analysis"]["finished"] = [OLD, DONE, DONE]
    assert read(desk, done["report"])["final"] == "Yes"


def test_an_analysis_that_starts_during_the_read_is_seen(desk):
    _, done, _ = read(desk, "snapshot")["recordings"]
    settled = desk.replies["/api/analysis"]
    path = "/api/analysis-report/" + DONE

    class Starting(dict):
        def __getitem__(self, key):
            if key == path:
                self["/api/analysis"] = {**settled, "running": DONE}
            return super().__getitem__(key)

    desk.replies = Starting(desk.replies)
    assert read(desk, done["report"])["final"].startswith("No. A new analysis")


@pytest.mark.parametrize("state", [{"queued": [], "running": DONE, "finished": []},
                                   {"queued": [DONE], "running": None, "finished": []}, None])
def test_a_report_that_may_be_half_rebuilt_is_not_called_complete(desk, state):
    _, done, _ = read(desk, "snapshot")["recordings"]
    # The device empties the file and fills it again, so a short report still parses whole.
    desk.replies["/api/analysis-report/" + DONE] = ndjson(HEADER)
    if state is None:
        del desk.replies["/api/analysis"]
    else:
        desk.replies["/api/analysis"] = state
    found = read(desk, done["report"])
    assert found["final"].startswith("Unknown" if state is None else "No.")
    assert found["coverage"].startswith("Incomplete")
    assert found["high"] == 0 and found["export"] is None
    made = read(desk, done["export"])
    assert made["file"] is None and made["listed"] is True
    assert made["outcome"].startswith("Nothing was exported.")


def test_a_warning_on_a_skipped_packet_is_counted(desk):
    _, done, _ = read(desk, "snapshot")["recordings"]
    desk.replies["/api/analysis-report/" + DONE] = ndjson(
        HEADER, row(None, observation("Medium"), skipped="Unsupported"))
    found = read(desk, done["report"])
    assert (found["medium"], found["skipped"], found["coverage"]) == (1, 1, "Complete")


@pytest.mark.parametrize("op", ["report", "export"])
def test_a_recording_is_found_again_before_it_is_read(desk, op):
    _, done, older = read(desk, "snapshot")["recordings"]
    other = Bench(desk.client, "accessories").send(done[op])
    assert other.result["listed"] is False
    assert desk.bench.send(PREFIX + op, key="name").state == "refused"
    assert desk.bench.send(PREFIX + op, key="0" * 64).result["listed"] is False
    assert not any("report/" in path for path in desk.asked)

    assert read(desk, older[op])["listed"] is True
    desk.replies["/api/analysis"]["queued"] = []
    assert "No report arrived" in str(read(desk, older[op]))

    desk.replies["/api/qmdl-manifest"]["entries"][1]["start_time"] = "2027-01-01T00:00:00Z"
    desk.asked.clear()
    changed = read(desk, done[op])
    assert changed["listed"] is False and "no longer lists" in str(changed)
    desk.replies.clear()
    gone = read(desk, done[op])
    assert gone["listed"] is False and "last sample was" in str(gone)
    assert not any("report/" in path for path in desk.asked)


def test_dashboard_links_only_a_running_service(desk):
    assert read(desk, "dashboard")["address"] == "http://192.168.1.1:8080"
    desk.replies["/api/system-stats"] = 302
    refused = desk.bench.send(PREFIX + "dashboard")
    assert refused.state == "refused" and "192.168.1.1" in refused.reason


def test_install_review_names_the_device_and_what_changes(desk):
    desk.networks = CONFLICT
    review = install(desk, confirm=False)
    assert review.status == 428 and not desk.starts
    for words in ("RC400L", "192.168.1.1", ORBIC.mac, ORBIC.source, "Conflict.", "Home Ethernet", "already on this computer",
                  "restarts it", "process argument"):
        assert words in review.review
    desk.find.return_value = None
    assert "Downloads the official rayhunter installer" in install(desk, confirm=False).review
    assert not desk.provision.called
    desk.device = None
    unknown = install(desk)
    assert unknown.state == "refused" and "No device could be identified" in unknown.reason
    assert not desk.starts and "private" not in review.review and PASSWORD not in review.review


def test_install_holds_the_close_and_keeps_the_password_out_of_everything(desk):
    desk.lines = ["Connecting", f"login {PASSWORD}", f"login {PASSWORD.upper()}",
                  "encoded " + b64encode(PASSWORD.encode()).decode(), "url Pass%20word%2F42%2Bx",
                  r"wrote C:\private\file", "Rebooting"]
    done = install(desk)
    assert done.state == "done"
    argv, = desk.starts
    assert argv[argv.index("--admin-password") + 1] == PASSWORD
    assert argv[argv.index("--admin-ip") + 1] == "192.168.1.1"
    assert [item.target for item in desk.holds[0]] == ["the Orbic at 192.168.1.1"]
    assert not desk.app.extensions["cc_runtime_work"].snapshot()
    result = done.result
    assert "does not prove" in result["outcome"] and "Check again" in result["nextCheck"]
    assert result["exit"] == 0 and result["again"]["$offer"] == PREFIX + "refresh"
    assert result["log"][0] == "Connecting" and result["log"][-1] == "Rebooting"
    assert len(result["log"]) == 3 and "private" not in str(result)
    kept = str((done.review, result, desk.audit.call_args_list, desk.bench.unseen(),
                desk.bench.get("/api/activity").get_data(as_text=True)))
    for form in (PASSWORD, PASSWORD.upper(), "Pass%20word", b64encode(PASSWORD.encode()).decode()):
        assert form not in kept
    assert "--admin-password" not in kept


@pytest.mark.parametrize("code,gone,exit", [
    (2, True, 2), (0, False, 1), (tool_process.TIMED_OUT, True, None), (tool_process.SILENT, False, None)])
def test_an_unclear_end_is_never_called_unchanged_or_repeated(desk, code, gone, exit):
    desk.code, desk.gone = code, gone
    result = install(desk).result
    assert result["outcome"] == UNKNOWN and result["wrote"] is None
    assert result["exit"] == exit and len(desk.starts) == 1


def test_a_failed_download_and_a_missing_tool_change_nothing(desk):
    desk.find.return_value = None
    desk.provision.side_effect = OSError(r"SHA-256 mismatch in C:\private\file.zip")
    failed = install(desk).result
    assert failed["wrote"] is False and failed["exit"] is None
    assert "The Orbic was not changed" in failed["outcome"]
    assert "SHA-256 mismatch" in str(failed["log"]) and "private" not in str(failed)
    assert not desk.starts and not desk.app.extensions["cc_runtime_work"].snapshot()
    desk.find.return_value = "installer.exe"
    desk.code = tool_process.NOT_STARTED
    assert "did not start" in install(desk).result["outcome"]


def test_a_second_install_and_a_closing_app_are_refused(desk):
    assert adb_backend._INSTALL_HOLD.acquire(blocking=False)
    try:
        busy = install(desk).result
    finally:
        adb_backend._INSTALL_HOLD.release()
    assert busy["wrote"] is False and "already under way" in str(busy["log"])

    def close_begins():
        desk.app.extensions["cc_begin_close"]()
        return "C:/private/installer.exe"

    closing = after_the_review(desk, lambda: setattr(desk.find, "side_effect", close_begins))
    assert closing.state == "refused" and "application is closing" in closing.reason
    assert not desk.starts and not desk.app.extensions["cc_runtime_work"].snapshot()


def after_the_review(desk, change):
    post = desk.client.post

    def press(*args, **kwargs):
        reply = post(*args, **kwargs)
        if reply.status_code == 428:
            change()
        return reply

    with patch.object(desk.client, "post", press):
        return install(desk)


def test_a_first_install_starts_the_installer_it_downloaded(desk):
    desk.find.return_value = None

    def download(on_line):
        desk.find.return_value = "C:/private/new/installer.exe"
        return desk.find.return_value

    desk.provision.side_effect = download
    assert install(desk).result["wrote"] is True
    assert [argv[0] for argv in desk.starts] == ["C:/private/new/installer.exe"]


#: The same adapter names and /24, but the password would go to another machine.
MOVED = {
    "another device": ("device", ORBIC._replace(mac="02:00:00:00:00:02")),
    "another adapter": ("device", ORBIC._replace(adapter="Ethernet")),
    "another own address": ("device", ORBIC._replace(source="192.168.1.51")),
    "no device": ("device", None),
    "another network": ("networks", CONFLICT),
    "unknown networks": ("networks", None),
}


@pytest.mark.parametrize("moved", MOVED)
def test_a_connection_changed_after_the_review_cancels_it(desk, moved):
    answer = after_the_review(desk, lambda: setattr(desk, *MOVED[moved]))
    assert answer.review and answer.state == "refused" and not desk.starts


@pytest.mark.parametrize("change", [*MOVED, "stop"])
def test_a_change_or_stop_during_the_download_prevents_the_start(desk, change):
    desk.find.return_value = None

    def download(on_line):
        if change == "stop":
            desk.app.extensions["cc_field"].ask_to_stop()
        else:
            setattr(desk, *MOVED[change])
        desk.find.return_value = "installer.exe"
        return "installer.exe"

    desk.provision.side_effect = download
    reply = install(desk)
    assert reply.state == "refused" and "did not start" in reply.reason
    assert ("STOP ALL" in reply.reason) == (change == "stop")
    assert not desk.starts and not desk.app.extensions["cc_runtime_work"].snapshot()
    assert adb_backend._INSTALL_HOLD.acquire(blocking=False)
    adb_backend._INSTALL_HOLD.release()


if __name__ == "__main__":
    with opened() as state:
        for line in sys.stdin:
            message = json.loads(line)
            if "tell" in message:
                told = message["tell"]
                if told == "gone":
                    state.replies.clear()
                elif told == "back":
                    state.replies.update(replies())
                elif told == "conflict":
                    state.networks = CONFLICT
                else:
                    assert told == "failing"
                    state.code, state.lines = 2, ["Login failed", f"sent {PASSWORD}"]
                print("{}", flush=True)
                continue
            message["data"] = message.pop("body")
            response = state.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
