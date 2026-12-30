"""Building one field service holds up nobody who asks for another that already runs."""
from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("flask")

from flask import Flask

from src.core.uploads import queue as uploads
from src.ui.web import lora_api
from src.ui.web.field_wiring import SERVICE_MODULES
from tests.test_sdr_api import radio  # noqa: F401
from tests.test_stop_all_app_work import WAIT, context
from tests.test_stop_all_refuses_a_receiver_start import STARTS, web  # noqa: F401


class Held:
    """Something a builder does that ends when the test lets it."""

    def __init__(self):
        self.entered, self.go = threading.Event(), threading.Event()

    def __call__(self):
        self.entered.set()
        assert self.go.wait(2 * WAIT)


@pytest.fixture
def held():
    held = Held()
    try:
        yield held
    finally:
        held.go.set()


@pytest.fixture
def pool(held):
    with ThreadPoolExecutor(3) as pool:
        try:
            yield pool
        finally:
            # The pool waits for its threads, so a failed test must let the builder go first.
            held.go.set()


def builder(monkeypatch, name, build):
    monkeypatch.setitem(sys.modules, SERVICE_MODULES[name], SimpleNamespace(build=build))


def test_every_built_service_is_found_while_another_is_being_built(monkeypatch, held, pool):
    built = {name: object() for name in SERVICE_MODULES if name not in ("aircraft", "uploads")}
    late = object()

    def slow(ctx):
        held()
        return late

    for name, instance in built.items():
        builder(monkeypatch, name, lambda ctx, instance=instance: instance)
    builder(monkeypatch, "aircraft", Mock(side_effect=ValueError("no radio")))
    builder(monkeypatch, "uploads", slow)
    ctx = context()
    assert {name: ctx.service(name) for name in built} == built
    assert ctx.service("aircraft") is None
    building = pool.submit(ctx.service, "uploads")
    assert held.entered.wait(WAIT)

    for name, instance in built.items():
        assert pool.submit(ctx.service, name).result(WAIT) is instance, name
        assert pool.submit(ctx.loaded_service, name).result(WAIT) is instance, name
    assert "aircraft" in pool.submit(ctx.service_error, "aircraft").result(WAIT)
    assert pool.submit(ctx.service_error, "lora").result(WAIT) is None

    assert not building.done()
    held.go.set()
    assert building.result(WAIT) is late


def test_loaded_service_still_says_which_service_failed_and_builds_none(monkeypatch):
    builder(monkeypatch, "aircraft", Mock(side_effect=ValueError("no radio")))
    ctx = context()
    assert ctx.loaded_service("aircraft") is None
    assert ctx.service("aircraft") is None
    with pytest.raises(RuntimeError, match="unavailable"):
        ctx.loaded_service("aircraft")


def test_stop_listening_answers_while_the_upload_keys_are_read(monkeypatch, tmp_path, held, pool):
    lora = Mock()
    lora.status.return_value = {"running": True, "session_id": None}
    lora.stop.return_value = {"ok": True}
    builder(monkeypatch, "lora", lambda ctx: lora)
    monkeypatch.setattr(uploads.keys, "settle", held)
    monkeypatch.setattr(uploads.install, "uploads_dir", lambda: tmp_path)
    ctx = context()
    ctx.requires_auth = ctx.requires_csrf = lambda view: view
    ctx.load_settings = dict
    app = Flask(__name__)
    lora_api.register(app, ctx)
    assert ctx.service("lora") is lora
    building = pool.submit(ctx.service, "uploads")
    assert held.entered.wait(WAIT)

    answer = pool.submit(app.test_client().post, "/api/lora/listen/stop", json={}).result(WAIT)

    assert (answer.status_code, answer.json) == (200, {"ok": True})
    lora.stop.assert_called_once_with(standalone=True)
    assert not building.done()
    held.go.set()
    assert isinstance(building.result(WAIT), uploads.UploadQueue)
    ctx.close_all()


@pytest.mark.parametrize("what,said", [("listening session", {"ok": True, "file": None}),
                                       ("sensor decoder", {"state": "stopping"})])
def test_a_receiver_stop_answers_while_the_upload_queue_is_built(
        web, monkeypatch, held, pool, what, said):  # noqa: F811
    path, body, program = STARTS[what]
    job = web.client.post(path, json=body).json["id"]
    assert web.ran.get(timeout=WAIT) == program

    def slow(ctx):
        held()
        return object()

    builder(monkeypatch, "uploads", slow)
    building = pool.submit(web.ctx.service, "uploads")
    assert held.entered.wait(WAIT)

    answer = pool.submit(web.client.post, f"{path}/{job}/stop").result(WAIT)

    assert answer.status_code == 200, answer.json
    assert said.items() <= answer.json.items()
    assert not building.done()
    held.go.set()
    assert building.result(WAIT) is not None


class Watched:
    """The context's lock, telling the test when a thread other than its holder asks for it."""

    def __init__(self, lock):
        self.lock, self.holder, self.asked = lock, None, threading.Event()

    def __enter__(self):
        if self.holder not in (None, threading.get_ident()):
            self.asked.set()
        self.lock.acquire()
        self.holder = threading.get_ident()

    def __exit__(self, *error):
        self.lock.release()


def test_a_second_ask_for_the_name_being_built_waits_for_the_one_instance(
        monkeypatch, held, pool):
    def slow(ctx):
        held()
        return object()

    build = Mock(side_effect=slow)
    builder(monkeypatch, "uploads", build)
    ctx = context()
    ctx._lock = lock = Watched(ctx._lock)
    first = pool.submit(ctx.service, "uploads")
    assert held.entered.wait(WAIT)
    second = pool.submit(ctx.service, "uploads")
    assert lock.asked.wait(WAIT)
    assert not second.done()
    held.go.set()
    assert first.result(WAIT) is second.result(WAIT) is not None
    build.assert_called_once_with(ctx)


def test_a_builder_that_asks_for_its_own_name_gets_none(monkeypatch):
    seen = []

    def build(ctx):
        seen.append(ctx.service("lora"))
        return "lora"

    builder(monkeypatch, "lora", build)
    ctx = context()
    assert ctx.service("lora") == "lora" == ctx.service("lora")
    assert seen == [None]
