import json
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

import pytest

from src.core import handheld_logs
from src.ui.web.field_wiring import FieldContext
from tests import test_qm_setup_link as setup
from tests.workspace import test_logimport
from tests.workspace.test_drivefiles import result

desk = test_logimport.desk
handheld = setup.handheld
NAME = setup.NAME

CONNECT = "library.connect"
DISCONNECT = "library.disconnect"
HANG = 120


@pytest.fixture(autouse=True)
def link_service(desk):
    links = FieldContext.service(desk.field, "handheld_logs")
    yield links
    links.close()


def connect(bench, port):
    return result(bench, CONNECT, address="127.0.0.1", httpPort=port)["unlock"]


_connect = socket.socket.connect
_resolve = socket.getaddrinfo


@pytest.fixture
def device(handheld):
    port, handler = handheld

    def local(host, number, *args, **kwargs):
        assert (host, number) == ("127.0.0.1", port)
        return _resolve(host, number, *args, **kwargs)

    def only_device(sock, target):
        assert target == ("127.0.0.1", port)
        _connect(sock, target)

    with patch("socket.socket.connect", only_device), patch("socket.getaddrinfo", local):
        yield port, handler


def test_one_review(desk, device):
    port, handler = device
    bench = desk.bench
    with patch("socket.socket.connect", side_effect=AssertionError) as dial:
        unlock = connect(bench, port)
        cancel = bench.send(unlock, pin="123456", confirm=False)
        assert cancel.status == 428 and f"127.0.0.1:{port}" in cancel.review
        assert "123456" not in cancel.review and "plain HTTP" in cancel.review
        dial.assert_not_called()
    calls = []
    post = handler.do_POST

    def count(request):
        calls.append(request.path)
        post(request)

    with patch.object(handler, "do_POST", count):
        listed = result(bench, unlock, pin="123456")
    assert calls == ["/unlock"]
    assert listed["logs"] == [NAME.replace("123456", "[withheld]")]
    refreshed = result(bench, listed["refresh"])
    assert refreshed["logs"] == [NAME] and refreshed["refresh"] != listed["refresh"]
    assert bench.send(listed["refresh"]).state == "refused"
    result(bench, DISCONNECT)
    assert bench.send(refreshed["refresh"]).state == "refused"
    audit = str(desk.field.audit.call_args_list) + str(bench.unseen())
    for secret in ("127.0.0.1", "123456", "local-session", NAME, *listed["refresh"]["fixed"].values()):
        assert secret not in audit


def test_preview_and_save(desk, device):
    port, handler = device
    bench = desk.bench
    listed = result(bench, connect(bench, port), pin="123456")
    offer = listed["preview"]
    for indices in ([], [0], [2], [1, 1], [NAME]):
        assert bench.send(offer, indices=indices).state == "refused"
    newer = result(bench, listed["refresh"])
    assert bench.send(offer, indices=[1]).state == "refused"
    with patch.object(handler, "do_GET", lambda self: self.answer(200, test_logimport.LOG, "text/csv")):
        preview = result(bench, newer["preview"], indices=[1])
    assert preview["files"][0]["eligible"]
    assert "folder" not in preview["save"]["fixed"]
    result(bench, DISCONNECT)
    args = dict(include=[1], name="Copied", changed=False)
    assert bench.send(preview["save"], origin="upload", **args).state == "refused"
    saved = result(bench, preview["save"], **args)
    item = desk.store.load(saved["id"])
    assert item.files[0].origin == "handheld"
    assert desk.store.read_file(item.id, "originals", NAME) == test_logimport.LOG
    assert not desk.client.application.extensions["cc_staged"].copies


def test_partial_then_replace_and_leave(desk, device):
    port, handler = device
    bench = desk.bench
    store = desk.client.application.extensions["cc_staged"]
    names = [NAME.replace("123456", str(110000 + i)) for i in range(4)]
    hits = []

    def serve(request):
        if request.path == "/":
            return request.answer(200, "".join(f'<a href="/log/{name}">log</a>' for name in names).encode())
        hits.append(request.path)
        if request.path == "/log/" + names[1]:
            return request.answer(200, b"<html>error</html>", "text/csv")
        if request.path == "/log/" + names[2]:
            return request.answer(404)
        request.answer(200, test_logimport.LOG, "text/csv")

    with patch.object(handler, "do_GET", serve):
        listed = result(bench, connect(bench, port), pin="123456")
        fetch = listed["preview"]
        copied = result(bench, fetch, indices=[1, 2, 3, 4])
        assert hits == ["/log/" + name for name in names]
        assert all(name in copied["note"] for name in names[1:3])
        assert len(store.copies) == 2 and len(copied["files"]) == 2
        args = dict(include=[1], name="Another trip", changed=False)
        local = test_logimport.upload(bench, [(NAME, test_logimport.LOG)])
        assert bench.send(copied["save"], **args).state == "refused"
        upload = result(bench, "library.choose", files=local)
        preview = result(bench, fetch, indices=[1])
        assert bench.send(upload["save"], **args).state == "refused"
        result(bench, "library.clear")
        assert not store.copies and bench.send(preview["save"], **args).state == "refused"
        result(bench, fetch, indices=[4])
        result(bench, DISCONNECT, leaving=True)
        assert not store.copies


def test_stop_during_group(desk, device, link_service):
    port, handler = device
    bench = desk.bench
    store = desk.client.application.extensions["cc_staged"]
    names = [NAME.replace("123456", str(120000 + i)) for i in range(3)]
    hits = []

    def serve(request):
        if request.path == "/":
            return request.answer(200, "".join(f'<a href="/log/{name}">log</a>' for name in names).encode())
        hits.append(request.path)
        if len(hits) == 2:
            assert len(store.copies) == 1
            link_service.cancel_all()
            return
        request.answer(200, test_logimport.LOG, "text/csv")

    with patch.object(handler, "do_GET", serve):
        offer = result(bench, connect(bench, port), pin="123456")["preview"]
        assert bench.send(offer, indices=[1, 2, 3]).state == "refused"
    assert len(hits) == 2 and not store.copies and not store.pending and not link_service.links


def test_clear_while_first_log_is_arriving(desk, device):
    port, handler = device
    bench = desk.bench
    store = desk.client.application.extensions["cc_staged"]
    offer = result(bench, connect(bench, port), pin="123456")["preview"]

    def clear(request):
        store.clear_field(next(iter(store.pending)))
        request.answer(200, test_logimport.LOG, "text/csv")

    with patch.object(handler, "do_GET", clear):
        assert bench.send(offer, indices=[1]).state == "refused"
    assert not store.pending and not store.copies


def test_rejection_and_lockout(desk, device, link_service):
    port, handler = device
    bench = desk.bench
    for address in ("localhost", "https://host", "2001:db8::1", "192.0.2.10"):
        assert bench.send(CONNECT, address=address, httpPort=port).state == "refused"
    unlock = connect(bench, port)
    assert bench.send(CONNECT, address="127.0.0.1", httpPort=port).state == "refused"
    for pin in ("0000", "12a456", "１２３４５６"):
        assert bench.send(unlock, pin=pin).state == "refused"
    assert handler.misses == 0
    wrong = bench.send(unlock, pin="000001")
    assert wrong.result["retry"] and "may count" in wrong.result["message"] and handler.misses == 1
    handler.misses = 5
    assert "Reopen" in result(bench, unlock, pin="123456")["message"]
    assert not link_service.links
    result(bench, DISCONNECT)


def test_tabs_and_access(desk, device, link_service):
    port, _ = device
    first = desk.bench
    second = type(first)(desk.client, "library")
    unlock = connect(first, port)
    assert second.send(unlock, pin="123456").state == "refused"
    other = connect(second, port)
    listed = result(first, unlock, pin="123456")
    assert second.send(listed["refresh"]).state == "refused"
    result(second, DISCONNECT)
    assert second.send(other, pin="123456").state == "refused"
    current = result(first, listed["refresh"])
    assert link_service.links and not link_service.running()
    with patch.object(desk.field, "local_only", False):
        assert first.send(current["refresh"]).state == "refused"
    link_service.cancel_all()
    assert not link_service.links
    connect(first, port)
    for _ in range(4):
        type(first)(desk.client, "library")
    assert not link_service.links


def test_sign_in_ends(desk, device, link_service):
    connect(desk.bench, device[0])
    with patch("src.ui.web.app.csrf_valid", return_value=False):
        desk.bench.get("/api/work/commands")
    assert not link_service.links


def test_replaced_during_review(desk, device, link_service):
    port, handler = device
    bench = desk.bench
    unlock = connect(bench, port)
    post = desk.client.post

    def confirm(url, **values):
        if values["headers"].get("X-Workspace-Confirm"):
            link_service.cancel_all()
            connect(bench, port)
        return post(url, **values)

    with patch.object(desk.client, "post", confirm):
        assert bench.send(unlock, pin="000001").state == "refused"
    assert handler.misses == 0


def test_page_and_unknown_send(desk, device, link_service):
    port, handler = device
    bench = desk.bench
    def short(request):
        request.send_response(200)
        request.send_header("Content-Type", "text/html")
        request.send_header("Content-Length", "500")
        request.end_headers()
        request.wfile.write(b"<html>No logs</html>")

    with patch.object(handler, "do_GET", short):
        interrupted = result(bench, connect(bench, port), pin="123456")
        assert "unavailable" in interrupted["message"] and not link_service.links
    with patch.object(handler, "do_POST", lambda self: self.answer(500)):
        reply = result(bench, connect(bench, port), pin="123456")
        assert "may have counted" in reply["message"] and not link_service.links
    body = b"<html><body>No completed logs</body></html>"
    with patch.object(handler, "do_GET", lambda self: self.answer(200, body)):
        empty = result(bench, connect(bench, port), pin="123456")
        assert empty["logs"] == [] and empty["refresh"]
        body = "".join(f'<a href="/log/{NAME.replace("123456", str(110000 + i))}">log</a>'
                       for i in range(62)).encode()
        full = result(bench, empty["refresh"])
        assert len(full["logs"]) == 60 and "2 more" in full["message"]
        body = b'<form action="/unlock">PIN</form>'
        lost = result(bench, full["refresh"])
        assert "unavailable" in lost["message"] and not link_service.links
        body = b"<html><body>Nothing here</body></html>"
        invalid = result(bench, connect(bench, port), pin="123456")
        assert "unavailable" in invalid["message"] and not link_service.links


def test_total_deadline_interrupts_a_waiting_socket(device, link_service):
    port, handler = device
    owner = handheld_logs.Owner(b"login", "operator", "doc", 1)
    entered, release = Event(), Event()

    def wait_for_close(request):
        entered.set()
        assert release.wait(HANG)

    def live():
        return False

    generation, _ = link_service.prepare(owner, "127.0.0.1", port, live)
    with (
        patch.object(handheld_logs, "WAIT", 1),
        patch.object(handler, "do_GET", wait_for_close),
        ThreadPoolExecutor(1) as pool,
    ):
        future = pool.submit(link_service.list_logs, owner, generation, live, pin="123456")
        try:
            assert entered.wait(HANG)
            request_timer = link_service.timer
            assert link_service.running()
            with pytest.raises(handheld_logs.LinkError, match="unavailable") as caught:
                future.result(timeout=HANG)
            cause = caught.value
            while cause.__cause__ is not None:
                cause = cause.__cause__
            assert not isinstance(cause, TimeoutError)
            assert request_timer.interval <= handheld_logs.WAIT
            assert not link_service.links
        finally:
            release.set()


def test_an_early_timer_wake_keeps_the_original_deadline():
    now = 10
    links = handheld_logs.Links(clock=lambda: now)
    owner = handheld_logs.Owner(b"login", "operator", "doc", 1)
    deadline = now + handheld_logs.IDLE
    started = []

    class Timer:
        def __init__(self, delay, callback):
            self.delay, self.callback = delay, callback
            self.cancel = Mock()

        def start(self):
            started.append(self)

        def fire(self):
            threads.current_thread.return_value = self
            self.callback()

    with patch.object(handheld_logs, "threading") as threads:
        threads.Timer = Timer
        links.prepare(owner, "127.0.0.1", 8080, lambda: False)
        link = links.links[owner]
        (first,) = started
        assert first.delay == handheld_logs.IDLE
        now = deadline - 3
        first.fire()
        assert links.links.get(owner) is link
        assert len(started) == 2
        successor = started[1]
        assert links.timer is successor and successor.delay == 3
        now = deadline
        first.fire()
        assert links.links.get(owner) is link and links.timer is successor
        successor.cancel.assert_not_called()
        successor.fire()
        assert not links.links and links.timer is None
        assert started == [first, successor]


def test_stop_and_replacement(device, link_service):
    port, _ = device
    owner = handheld_logs.Owner(b"login", "operator", "doc", 1)
    links = link_service

    def live():
        return False

    with pytest.raises(handheld_logs.LinkError):
        links.prepare(owner, "127.0.0.1", port, lambda: True)
    generation, _ = links.prepare(owner, "127.0.0.1", port, live)
    entered, release = Event(), Event()
    client = links.links[owner].client

    def late():
        entered.set()
        assert release.wait(HANG)
        return [NAME], 0

    with patch.object(client, "log_page", late), ThreadPoolExecutor(1) as pool:
        work = pool.submit(links.list_logs, owner, generation, live, pin="123456")
        try:
            assert entered.wait(HANG)
            with pytest.raises(handheld_logs.Unavailable):
                links.list_logs(owner, generation, live, pin="123456")
            links.revoke(owner.login, owner.document)
            assert client._cookie is None
            replacement, _ = links.prepare(owner, "127.0.0.1", port, live)
        finally:
            release.set()
        with pytest.raises(handheld_logs.LinkError):
            work.result(timeout=HANG)
        assert links.target(owner, replacement) == f"127.0.0.1:{port}"
    links.close()
    assert not links.links


if __name__ == "__main__":
    with (
        TemporaryDirectory() as folder,
        test_logimport.library(Path(folder)) as state,
        contextmanager(handheld.__wrapped__)() as peer,
        contextmanager(device.__wrapped__)(peer) as (port, server),
        contextmanager(link_service.__wrapped__)(state) as links,
    ):
        serve = server.do_GET

        def download(request):
            if request.path == "/log/" + NAME:
                request.answer(200, test_logimport.LOG, "text/csv")
            else:
                serve(request)

        server.do_GET = download
        for line in sys.stdin:
            message = json.loads(line)
            if message.get("tell") == "link":
                print(json.dumps(dict(port=port, linked=bool(links.links))), flush=True)
                continue
            message["data"] = message.pop("body")
            if message["headers"].get("origin") == "https://workspace.invalid":
                message["headers"]["origin"] = "http://localhost"
            response = state.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
