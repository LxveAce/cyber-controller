"""A fake network call keeps uploads off WiGLE and WDG Wars."""
from __future__ import annotations

import http.client
import json
import socket
from types import SimpleNamespace

import pytest

from src.core import wardrive_upload as W


class Replies:
    """An HTTPS connection that records requests and reads only scripted answers."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.bodies = []
        self.waits = []
        self.replies = []
        self.failure = None
        self.location = None
        monkeypatch.setattr(socket.socket, "connect", self.offline)
        monkeypatch.setattr(http.client, "HTTPSConnection", self.connect)
        monkeypatch.setattr(W, "_pause", self.waits.append, raising=False)

    @staticmethod
    def offline(*args):
        pytest.fail("unexpected network connection")

    def fail_read(self, limit):
        raise self.failure

    def connect(self, host, timeout):
        def request(method, path, body, headers):
            self.calls.append((host, method, path, headers, body, timeout))
            self.bodies.append(body)
            if self.failure == "request":
                raise ConnectionRefusedError("private connection error")

        def getresponse():
            if isinstance(self.failure, http.client.IncompleteRead):
                return SimpleNamespace(status=200, read=self.fail_read)
            if isinstance(self.failure, Exception):
                raise self.failure
            if self.failure == "getresponse":
                raise http.client.RemoteDisconnected("private connection error")
            status, text = self.replies.pop(0)

            def read(limit):
                assert limit == W.REPLY_LIMIT
                if self.failure == "read":
                    raise http.client.IncompleteRead(b"private reply")
                return text.encode()[:limit]

            return SimpleNamespace(status=status, read=read, headers={"Location": self.location})

        return SimpleNamespace(request=request, getresponse=getresponse, close=lambda: None)


@pytest.fixture
def replies(monkeypatch):
    return Replies(monkeypatch)


def test_providers_use_fixed_endpoints():
    assert W.PROVIDERS["wigle"].url == "https://api.wigle.net/api/v2/file/upload"
    assert W.PROVIDERS["wdgwars"].url == "https://wdgwars.pl/api/upload-csv"


def test_build_multipart_carries_the_file_and_extra_fields():
    ct, body = W.build_multipart("drive.csv", b"WigleWifi-1.6\nrow1\n", {"donate": "on"})
    assert ct.startswith("multipart/form-data; boundary=")
    text = body.decode("utf-8")
    assert 'name="file"; filename="drive.csv"' in text
    assert "Content-Type: text/csv" in text and "WigleWifi-1.6" in text
    assert 'name="donate"' in text and "\r\non\r\n" in text
    assert text.rstrip().endswith("--")


@pytest.mark.parametrize("classify,label,field", [
    (W.wigle_outcome, "WiGLE", "success"), (W.wdgwars_outcome, "WDG Wars", "ok"),
])
@pytest.mark.parametrize("status,text", [
    (200, ""), (200, "<html>login</html>"), (202, "<html>login</html>"), (204, ""),
    (200, "{"), (200, "[]"), (200, "{}"), (200, '"hello"'), (200, "null"),
    (200, '{"field":1}'), (200, '{"field":"true"}'), (200, '{"field":null}'),
    (200, '{"field":true,"data":"unfinished'),
])
def test_unclear_answers_are_not_receipts(classify, label, field, status, text):
    assert classify(status, text.replace("field", field)) == {
        "state": "unconfirmed", "ref": "",
        "detail": (f"{label} answered without confirming. "
                   "Check your uploads there before sending again."),
    }


@pytest.mark.parametrize("ids,ref", [
    ({"results": [{"transid": "old"}]}, "old"), ({"transid": "top"}, "top"),
    ({"results": {"transids": [{"transId": "nested"}]}}, "nested"),
    ({"transid": "t" * 80}, "t" * 64), ({}, ""),
])
def test_wigle_receipt(ids, ref):
    assert W.wigle_outcome(201, json.dumps({"success": True, **ids})) == W.outcome(
        "done", "WiGLE took the file", ref)


@pytest.mark.parametrize("job", ["j-7", 0, -1, True, 1.5, None])
def test_job_number_must_be_a_positive_integer(job):
    result = W.wdgwars_outcome(202, json.dumps({"ok": True, "job_id": job}))
    assert result["state"] == "unconfirmed" and result["ref"] == ""


def test_a_job_number_is_not_acceptance():
    result = W.wdgwars_outcome(202, '{"ok":true,"job_id":42}')
    assert result == W.outcome("unconfirmed", (
        "WDG Wars queued the file as job 42 and had not finished when the app last asked. "
        "Check your uploads there before sending again."), "42")


@pytest.mark.parametrize("fields,state", [
    ({"imported": 305, "captured": 12, "updated": 88, "duplicates": 4, "no_gps": 0,
      "bad_rows": 1}, "done"),
    ({"captured": 0}, "done"), ({"updated": 1}, "done"), ({"duplicates": 0}, "done"),
    ({"imported": True}, "unconfirmed"), ({"imported": -1}, "unconfirmed"),
    ({"updated": "1"}, "unconfirmed"), ({"no_gps": 2}, "unconfirmed"),
    ({"imported": 7, "error": "conflict"}, "unconfirmed"), ({}, "unconfirmed"),
])
def test_only_the_older_path_takes_counts_as_a_receipt(fields, state):
    text = json.dumps({"ok": True, **fields})
    assert W.wdgwars_outcome(200, text)["state"] == "unconfirmed"
    result = W.wdgwars_outcome(200, text, path="/api/upload-csv")
    assert result["state"] == state and result["ref"] == ""


@pytest.mark.parametrize("status,text", [
    (404, '{"ok":true,"status":"done"}'), (200, "<html>"), (200, '{"status":"done"}'),
    (200, '{"ok":true,"status":"queued"}'), (200, '{"ok":true,"status":"processing"}'),
    (200, '{"ok":true,"status":"unknown"}'), (200, '{"ok":true,"status":"DONE"}'),
    (200, '{"ok":true,"status":"done","job_id":2}'),
    (200, '{"ok":true,"status":"done","job_id":true}'),
    (200, '{"ok":true,"status":"done","job_id":"1"}'),
])
def test_only_this_finished_job_counts(status, text):
    assert W.wdgwars_job_outcome(status, text, 1) is None


@pytest.mark.parametrize("extra,reason", [
    ({"error": "bad header"}, "bad header"), ({"result": {"reason": "bad row"}}, "bad row"),
    ({}, "no reason given"),
])
def test_failed_job_is_a_refusal(extra, reason):
    text = json.dumps({"ok": True, "status": "failed", **extra})
    result = W.wdgwars_job_outcome(200, text, 42)
    assert result["state"] == "rejected"
    assert result["detail"] == "WDG Wars refused the file: " + reason


@pytest.mark.parametrize("service", ["wigle", "wdgwars"])
@pytest.mark.parametrize("token", ["", "   ", "key\nmore", "key\rmore", "not printable\x00"])
def test_bad_keys_never_reach_a_header(tmp_path, service, token, replies):
    result = W.send_file(service, tmp_path / "missing.csv", token, kind="wigle")
    assert result["state"] == "auth" and not replies.calls


def test_file_missing_or_empty(tmp_path, replies):
    path = tmp_path / "missing.csv"
    with pytest.raises(FileNotFoundError):
        W.send_file("wigle", path, "fake", kind="wigle")
    path.touch()
    assert W.send_file("wigle", path, "fake", kind="wigle")["state"] == "nothing"
    assert not replies.calls
