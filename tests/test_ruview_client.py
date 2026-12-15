"""RuView client tests use a stand-in server."""
from __future__ import annotations

import json
import socket

import pytest

from src.integrations.ruview import client
from src.integrations.ruview.client import RuViewError, Server, check_url
from tests.ruview_fake import ABSTAINED, FakeRuView


@pytest.fixture
def fake():
    with FakeRuView() as running:
        yield running


def server(fake, **options):
    return Server(fake.url, **options)


def instead(fake, path, body, status=200):
    fake.instead[path] = (status, body if isinstance(body, bytes) else json.dumps(body).encode())


@pytest.mark.parametrize("raw, normal", [
    ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
    ("  http://127.0.0.1:8080/  ", "http://127.0.0.1:8080"),
    ("http://192.168.1.20:8080", "http://192.168.1.20:8080"),
    ("http://10.0.0.7:3000", "http://10.0.0.7:3000"),
    ("http://[::1]:8080", "http://[::1]:8080"),
    ("http://[fd12:3456:789a::1]:8080", "http://[fd12:3456:789a::1]:8080"),
    ("http://169.254.10.20:8080", "http://169.254.10.20:8080"),
    ("https://127.0.0.1", "https://127.0.0.1"),
    ("HTTP://LOCALHOST:8080", "http://localhost:8080"),
])
def test_an_address_on_this_computer_or_a_private_network_is_accepted(raw, normal):
    assert check_url(raw) == normal


@pytest.mark.parametrize("raw, said", [
    ("http://8.8.8.8:8080", "this computer or your local network"),
    ("http://[2001:4860:4860::8888]:8080", "this computer or your local network"),
    ("ftp://127.0.0.1", "http:// or https://"),
    ("127.0.0.1:8080", "http:// or https://"),
    ("http://user:pw@127.0.0.1", "user name and password"),
    ("http://127.0.0.1/path", "nothing after the port"),
    ("http://127.0.0.1:8080/?x=1", "nothing after the port"),
    ("http://127.0.0.1:8080/#top", "nothing after the port"),
    ("http://", "needs a host"),
    ("", "http:// or https://"),
    ("http://127.0.0.1:99999", "not an address"),
])
def test_any_other_address_is_refused_with_its_own_sentence(raw, said):
    with pytest.raises(ValueError, match=said):
        check_url(raw)


def test_a_name_is_accepted_only_when_every_address_behind_it_is_local(monkeypatch):
    behind = {"ruview-lab.local": ["192.168.4.20"], "mixed.example": ["10.0.0.5", "93.184.216.34"],
              "public.example": ["93.184.216.34"]}

    def getaddrinfo(host, *args, **kwargs):
        if host not in behind:
            raise socket.gaierror("no such name")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))
                for address in behind[host]]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)

    assert check_url("http://ruview-lab.local:8080") == "http://ruview-lab.local:8080"
    for name in ("mixed.example", "public.example", "nowhere.example"):
        with pytest.raises(ValueError, match="this computer or your local network"):
            check_url(f"http://{name}:8080")


def test_an_ipv4_address_written_as_ipv6_is_judged_as_the_ipv4_address_it_is():
    assert check_url("http://[::ffff:127.0.0.1]:8080").startswith("http://[::ffff:")
    with pytest.raises(ValueError):
        check_url("http://[::ffff:8.8.8.8]:8080")


def test_status_says_what_the_server_reads_and_needs_no_token():
    with FakeRuView(token="s3cret") as fake:
        assert client.read_status(Server(fake.url)) == {
            "source": "simulated", "source_state": "synthetic", "waiting_for_frames": False,
            "last_frame_age_ms": 40}


def test_info_gives_the_version(fake):
    assert client.read_info(server(fake)) == {"version": "0.3.5", "source": "simulated"}


def test_the_latest_reading_has_three_shapes(fake):
    fresh = client.read_latest(server(fake))
    assert fresh["state"] == "fresh" and fresh["source"] == "simulated" and fresh["tick"] == 42
    assert fresh["motion_level"] == "present_still" and fresh["presence"] is True
    assert fresh["confidence"] == 0.82 and fresh["mean_rssi"] == -40.0
    assert fresh["node_count"] == 1 and fresh["age_ms"] == 38.0
    assert fresh["posture"] is None, "the server left it out"

    fake.latest_mode = "stale"
    assert client.read_latest(server(fake)) == {
        "state": "stale", "age_ms": 15000.0, "source": "simulated"}
    fake.latest_mode = "no_data"
    assert client.read_latest(server(fake)) == {"state": "no_data"}


def test_nodes_come_sorted_and_a_node_with_no_frame_has_no_age_and_no_signal(fake):
    fake.nodes = [
        {"node_id": 42, "status": "active", "last_seen_ms": 120, "csi_status": "active",
         "csi_last_seen_ms": 120, "csi_sequence": 9001, "rssi_dbm": -55.0,
         "motion_level": "absent", "person_count": 0, "person_count_valid": None,
         "position_configured": False},
        {"node_id": 7, "status": "stale", "last_seen_ms": 999999, "csi_status": "stale",
         "csi_last_seen_ms": None, "csi_sequence": None, "rssi_dbm": -90.0,
         "motion_level": "absent", "person_count": 0, "person_count_valid": None,
         "position_configured": True},
    ]

    nodes = client.read_nodes(server(fake))

    assert [node["node_id"] for node in nodes] == [7, 42]
    assert nodes[0]["last_seen_ms"] is None and nodes[0]["rssi_dbm"] is None
    assert nodes[1]["last_seen_ms"] == 120 and nodes[1]["rssi_dbm"] == -55.0
    assert nodes[1]["person_count"] == 0 and nodes[1]["person_count_valid"] is None
    assert client.read_nodes(server(FakeRuView_empty(fake))) == []


def FakeRuView_empty(fake):
    fake.nodes = []
    return fake


def test_vital_signs_are_none_until_the_server_publishes_them(fake):
    quiet = client.read_vitals(server(fake))
    assert quiet["breathing_rate_bpm"] is None and quiet["heart_rate_bpm"] is None
    assert quiet["authority"] == "abstained" and quiet["abstention_reason"] == ABSTAINED
    assert quiet["withheld"] is False

    fake.vitals = {"breathing_rate_bpm": 14.5, "heart_rate_bpm": 62.0,
                   "breathing_confidence": 0.9, "heartbeat_confidence": 0.7, "signal_quality": 0.8}
    published = client.read_vitals(server(fake))
    assert published["breathing_rate_bpm"] == 14.5 and published["heart_rate_bpm"] == 62.0
    assert published["authority"] == "explicit_calibration"


def test_a_server_in_privacy_mode_withholds_the_vital_signs(fake):
    fake.vitals = {"breathing_rate_bpm": 14.5}
    fake.privacy = True

    vitals = client.read_vitals(server(fake))

    assert vitals["withheld"] is True and vitals["breathing_rate_bpm"] is None


def test_recordings_come_newest_first_without_the_servers_path(fake):
    fake.recordings = {
        "older": {"size_bytes": 100, "frames": 10, "modified_epoch": 1794445000},
        "newer": {"size_bytes": 52011, "frames": 120, "modified_epoch": 1794445212},
    }

    assert client.list_recordings(server(fake)).rows == [
        {"id": "newer", "size_bytes": 52011, "frames": 120, "modified_epoch": 1794445212},
        {"id": "older", "size_bytes": 100, "frames": 10, "modified_epoch": 1794445000},
    ]


def test_a_missing_field_a_wrong_type_and_a_number_too_large_become_none(fake):
    instead(fake, "/health/ready", {
        "source": 7, "source_state": "live_verified", "last_frame_age_ms": 2 ** 53})

    assert client.read_status(server(fake)) == {
        "source": None, "source_state": "live_verified", "waiting_for_frames": None,
        "last_frame_age_ms": None}


def test_the_largest_number_a_browser_holds_is_kept(fake):
    instead(fake, "/health/ready", {"last_frame_age_ms": 2 ** 53 - 1})

    assert client.read_status(server(fake))["last_frame_age_ms"] == 2 ** 53 - 1


def test_true_is_not_a_number_and_a_number_is_not_a_flag(fake):
    instead(fake, "/api/v1/sensing/latest", {
        "tick": True, "classification": {"presence": 1, "confidence": "0.9"},
        "features": {"mean_rssi": False}, "age_ms": -3})

    latest = client.read_latest(server(fake))

    assert latest["tick"] is None and latest["presence"] is None
    assert latest["confidence"] is None and latest["mean_rssi"] is None
    assert latest["age_ms"] == -3.0


def test_rows_that_are_not_objects_are_left_out(fake):
    instead(fake, "/api/v1/nodes", {"nodes": [3, "x", None, {"node_id": 5, "last_seen_ms": 1}]})
    instead(fake, "/api/v1/recording/list", {"recordings": [{"id": 9}, {"name": "x"}, "y",
                                                           {"id": "kept", "frames": "many"}]})

    assert [node["node_id"] for node in client.read_nodes(server(fake))] == [5]
    assert client.list_recordings(server(fake)) == client.Listing(
        rows=[{"id": "kept", "size_bytes": None, "frames": None, "modified_epoch": None}],
        left_out=3)


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'"text"', b"\xff\xfe"])
def test_a_reply_that_is_not_a_json_object_is_a_bad_reply(fake, body):
    instead(fake, "/health/ready", body)

    with pytest.raises(RuViewError) as refused:
        client.read_status(server(fake))
    assert refused.value.kind == "bad_reply"


def test_a_reply_larger_than_a_megabyte_is_a_bad_reply(fake):
    instead(fake, "/health/ready", b'{"source": "' + b"x" * (1024 * 1024) + b'"}')

    with pytest.raises(RuViewError) as refused:
        client.read_status(server(fake))
    assert refused.value.kind == "bad_reply" and "larger than" in str(refused.value)

    # A reply that is whole within the limit and has more behind it is refused the same way.
    instead(fake, "/health/ready", b'{"source": "simulated"}' + b" " * (1024 * 1024))
    with pytest.raises(RuViewError) as refused:
        client.read_status(server(fake))
    assert "larger than" in str(refused.value)


def test_no_server_on_the_port_is_unreachable(monkeypatch):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    # Windows reports a refused connection to this computer only after about two seconds.
    # Whether the refusal or the time limit comes first, nothing is there.
    for limit in (5.0, 0.2):
        monkeypatch.setattr(client, "TIMEOUT_SECONDS", limit)
        with pytest.raises(RuViewError) as refused:
            client.read_status(Server(f"http://127.0.0.1:{port}"))
        assert refused.value.kind == "unreachable" and "running" in str(refused.value)


def test_a_server_that_takes_the_connection_and_never_answers_is_a_timeout(fake, monkeypatch):
    monkeypatch.setattr(client, "TIMEOUT_SECONDS", 0.2)
    fake.stall = 5.0

    with pytest.raises(RuViewError) as refused:
        client.read_status(server(fake))
    assert refused.value.kind == "timeout" and "did not answer in time" in str(refused.value)


def test_a_connection_that_breaks_before_the_answer_is_no_answer(fake):
    fake.lost = {"/health/ready"}

    with pytest.raises(RuViewError) as broke:
        client.read_status(server(fake))
    assert broke.value.kind == "no_answer"
    assert str(broke.value) == "The connection to the RuView server broke before it answered."
    assert fake.count("/health/ready") == 1, "the request went"


def test_a_wrong_token_is_unauthorized_and_the_right_one_reads():
    with FakeRuView(token="s3cret") as fake:
        for token in ("", "wrong"):
            with pytest.raises(RuViewError) as refused:
                client.read_info(Server(fake.url, token))
            assert refused.value.kind == "unauthorized"
            assert "s3cret" not in str(refused.value) and "wrong" not in str(refused.value)
        assert client.read_info(Server(fake.url, "s3cret"))["version"] == "0.3.5"


def test_a_server_that_does_not_know_the_name_it_was_called_by_is_host_refused(fake, monkeypatch):
    # The server answers to localhost names only, unless it was started with more. Here a name
    # of the local network leads to it.
    real = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        return real("127.0.0.1" if host == "ruview-lab.local" else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    by_name = Server(f"http://ruview-lab.local:{fake.port}")

    with pytest.raises(RuViewError) as refused:
        client.read_status(by_name)
    assert refused.value.kind == "host_refused" and "--allowed-host" in str(refused.value)
    assert fake.requests == [], "the server turned it away before any route"

    fake.allowed_hosts = ("ruview-lab.local",)
    assert client.read_status(by_name)["source"] == "simulated"


@pytest.mark.parametrize("status", [404, 500, 302])
def test_any_other_status_is_a_bad_reply_and_a_redirect_is_not_followed(fake, status):
    instead(fake, "/health/ready", b"{}", status=status)

    with pytest.raises(RuViewError) as refused:
        client.read_status(server(fake))
    assert refused.value.kind == "bad_reply" and str(status) in str(refused.value)
    assert fake.count("/health/ready") == 1


def test_an_address_that_is_no_longer_local_is_not_contacted(monkeypatch):
    def refuse(url):
        raise ValueError("RuView servers are expected on this computer or your local network.")

    monkeypatch.setattr(client, "check_url", refuse)

    with pytest.raises(RuViewError) as refused:
        client.read_status(Server("http://moved.example:8080"))
    assert refused.value.kind == "unreachable" and "local network" in str(refused.value)


def test_start_and_stop_return_the_servers_reply(fake):
    started = client.start_recording(server(fake), "walk-01")
    assert started == {"success": True, "recording_id": "walk-01", "error": None,
                       "watermark": "SYNTHETIC", "duration_secs": None}
    assert ("POST", "/api/v1/recording/start") in fake.requests

    stopped = client.stop_recording(server(fake))
    assert stopped["success"] is True and stopped["recording_id"] == "walk-01"
    assert stopped["duration_secs"] == 0
    assert [row["id"] for row in client.list_recordings(server(fake)).rows] == ["walk-01"]


def test_start_while_one_is_active_returns_the_failure_and_does_not_raise(fake):
    client.start_recording(server(fake), "first")

    second = client.start_recording(server(fake), "second")

    assert second["success"] is False and second["error"] == "recording already in progress"
    assert second["recording_id"] == "first", "the id of the one that is running, not ours"


def test_stop_while_idle_returns_the_failure_and_does_not_raise(fake):
    assert client.stop_recording(server(fake)) == {
        "success": False, "recording_id": None, "error": "no recording in progress",
        "watermark": None, "duration_secs": None}


def test_an_internal_error_of_the_server_is_a_reply_like_any_other(fake):
    fake.internal_error = True

    reply = client.start_recording(server(fake), "walk-02")

    assert reply["success"] is False and reply["error"] == "internal_error"


@pytest.mark.parametrize("body", [b"{}", b'{"success": "true"}', b'{"success": null}',
                                  b'{"success": 1, "recording_id": "walk-01"}'])
def test_a_command_reply_that_does_not_say_true_or_false_may_have_been_done(fake, body):
    fake.after["/api/v1/recording/start"] = (200, body)

    with pytest.raises(RuViewError) as unsure:
        client.start_recording(server(fake), "walk-01")

    assert unsure.value.kind == "bad_reply" and unsure.value.maybe_done is True
    assert str(unsure.value) == "The server's reply did not say whether it did it."
    assert fake.recording_current_id == "walk-01", "the server did begin"
    assert fake.count("/api/v1/recording/start") == 1, "a start is never sent twice"


@pytest.mark.parametrize("status", [400, 404, 405, 415, 422])
def test_a_status_the_server_answers_before_its_handler_runs_was_not_done(fake, status):
    instead(fake, "/api/v1/recording/start", b"", status=status)

    with pytest.raises(RuViewError) as refused:
        client.start_recording(server(fake), "walk-01")

    assert refused.value.kind == "bad_reply" and refused.value.maybe_done is False
    assert f"HTTP {status}" in str(refused.value)


@pytest.mark.parametrize("status, body", [(500, b"broken"), (503, b""), (403, b""), (429, b""),
                                          (201, b"{}"), (302, b""), (200, b"not json"),
                                          (200, b"[]"), (200, b"\xff\xfe"),
                                          pytest.param(200, b"{}" + b" " * (1024 * 1024),
                                                       id="200-larger-than-a-reply")])
def test_any_other_answer_once_the_request_went_may_have_been_done(fake, status, body):
    fake.after["/api/v1/recording/start"] = (status, body)

    with pytest.raises(RuViewError) as unsure:
        client.start_recording(server(fake), "walk-01")

    assert unsure.value.kind == "bad_reply" and unsure.value.maybe_done is True
    assert fake.count("/api/v1/recording/start") == 1


def test_which_failures_may_have_been_done(fake, monkeypatch):
    target = server(fake)

    def failure(**hooks):
        for hook, value in hooks.items():
            setattr(fake, hook, value)
        with pytest.raises(RuViewError) as failed:
            client.stop_recording(target)
        for hook in hooks:
            setattr(fake, hook, type(getattr(fake, hook))())
        return failed.value.kind, failed.value.maybe_done

    stop = "/api/v1/recording/stop"
    monkeypatch.setattr(client, "TIMEOUT_SECONDS", 0.5)
    assert failure(lost={stop}) == ("no_answer", True)
    assert failure(late={stop}) == ("timeout", True)
    assert failure(instead={stop: (401, b"")}) == ("unauthorized", False)
    assert failure(instead={stop: (421, b"")}) == ("host_refused", False)
    fake.stop()
    assert failure() == ("unreachable", False)
    assert fake.requests == [("POST", stop)] * 4


@pytest.mark.parametrize("name", ["", " ", "a/b", "..", ".hidden", "-x", "a b", "x" * 65,
                                  "naïve", "a\\b", "list", "START", "stop"])
def test_a_recording_name_the_app_will_not_send(fake, name):
    with pytest.raises(ValueError):
        client.start_recording(server(fake), name)
    assert fake.requests == []


@pytest.mark.parametrize("name", ["a", "walk-01", "train_absent_2026.11.12", "x" * 64])
def test_a_recording_name_the_app_sends_as_it_is(fake, name):
    assert client.start_recording(server(fake), name)["recording_id"] == name
