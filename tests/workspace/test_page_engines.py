"""A page's handler reads the tail tracker and the rule engine that the app itself is using."""
from __future__ import annotations

import time

import pytest

pytest.importorskip("flask")

from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.tail_detect import PersistenceTracker
from src.ui.web.app import create_app
from src.ui.web.workspace.kit.commands import Refused
from src.ui.web.workspace.kit.dispatch import Services
from src.ui.web.workspace.kit.web_context import Service

TRACKER = Service("cc_tail_tracker", "tail tracker")
ROUTER = Service("cc_auto_router", "rule engine")


@pytest.fixture
def make(monkeypatch, tmp_path, request):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")

    def build(**given):
        bus = EventBus()
        app, _ = create_app(DeviceManager(), FlashEngine(), bus, TargetPool(bus), **given)
        request.addfinalizer(app.extensions["cc_finish_close"])
        request.addfinalizer(app.extensions["cc_begin_close"])
        return app

    return build


def _held(app, service):
    with app.app_context():
        return Services(field=None).get(service)


def _listed(app, path):
    reply = app.test_client().get(path, auth=("admin", "test-pass-123"))
    assert reply.status_code == 200
    return reply.get_json()


@pytest.mark.parametrize("given", [{}, {"tail_tracker": PersistenceTracker()}],
                         ids=["the app's own", "handed in"])
def test_a_handler_reads_the_tracker_the_tails_list_reads(make, given):
    app = make(**given)
    tracker = _held(app, TRACKER)
    assert tracker is given.get("tail_tracker", tracker)
    tracker.observe("ble:02:cc:00:00:00:01", time.time(), "Tag")

    listed = _listed(app, "/api/tails?min_persistence=0")
    assert [row["device"] for row in listed] == ["ble:02:cc:00:00:00:01"]


def test_a_handler_reads_the_rules_the_rules_list_reads(make):
    router = AutoRouter(EventBus(), lambda port, command: None)
    app = make(auto_router=router)
    assert _held(app, ROUTER) is router
    router.add_rule(RoutingRule(name="near", device_port="COM9", command_template="info"))

    assert [row["name"] for row in _listed(app, "/api/rules")] == ["near"]


def test_with_no_rule_engine_a_handler_is_told_it_is_unavailable(make):
    app = make()
    assert "cc_auto_router" in app.extensions
    with pytest.raises(Refused) as refused:
        _held(app, ROUTER)
    assert (refused.value.why, refused.value.description) == (
        "unavailable", "The rule engine is unavailable.")
