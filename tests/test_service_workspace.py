"""The desktop can use its existing radio backend with or without a helper."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.hostradio import service
from src.core.hostradio.service_status import RadioSession, SessionChanged, inspect_helper


def helper(info):
    peer = Mock(spec=["describe", "sweep"])
    if isinstance(info, Exception):
        peer.describe.side_effect = info
    else:
        peer.describe.return_value = info
    peer.sweep.return_value = []
    return peer


READY = dict(version="1.4.2", installed=True, operations=["sweep", "private-operation"],
             owner="user", missing_permissions=[])


@pytest.mark.parametrize("info, state", [
    (None, "absent"),
    (FileNotFoundError("private-path"), "missing"),
    (PermissionError("private-path"), "denied"),
    (OSError("private-path"), "unavailable"),
    (dict(READY, installed=False), "missing"),
    (dict(READY, version="2.0"), "incompatible"),
    (dict(READY, version="private-value"), "invalid"),
    (dict(READY, operations=["other"]), "unsupported"),
    (dict(READY, authorized=False), "denied"),
    (dict(READY, missing_permissions=["CAP_NET_ADMIN", "private-path"]), "denied"),
    (dict(READY, missing_permissions="private-path"), "invalid"),
])
def test_rejected_service_keeps_direct_desktop(monkeypatch, info, state):
    field = SimpleNamespace(service=lambda key: host if key == "hostradio" else None)
    host = service.build(field)
    field.hostradio_helper = helper(info) if info is not None else None
    session = RadioSession(field)
    report, _ = session.check()
    assert report["state"] == state and "private" not in str(report)
    assert report["desktop"] == ["adapters", "sweep"]
    assert not report["connected"] and not report["operations"]
    with pytest.raises(SessionChanged):
        session.check(connect=True)
    monkeypatch.setattr(service.wifi_inventory, "wifi_adapters", lambda: [{"interface": "wifi0"}])
    direct = Mock(return_value=[])
    monkeypatch.setattr(service.wifi_sweep.Scanner, "sweep", direct)
    assert host.sweep_now("wifi0")["ok"]
    direct.assert_called_once()
    if field.hostradio_helper:
        field.hostradio_helper.sweep.assert_not_called()
    host.close()


def test_only_known_operations_and_labels_cross_the_boundary():
    peer = helper(dict(READY, owner="private-user", missing_permissions=["CAP_NET_RAW", "private"]))
    result = inspect_helper(peer)
    assert result.owner == "Unknown" and result.missing == ("CAP_NET_RAW", "Other")
    assert result.backend.helper is None
    peer.describe.assert_called_once()
    peer.sweep.assert_not_called()


def test_legacy_description_does_not_prove_installation_or_permission_details():
    readiness = inspect_helper(helper({"version": "1.0", "operations": ["sweep"]}))
    assert readiness.state == "ready" and readiness.owner == "Unknown"
    assert readiness.installed is None and readiness.missing is None


def test_preconnected_helper_can_be_reselected_and_old_consent_expires():
    field = SimpleNamespace(service=lambda key: host)
    peer = helper(READY)
    host = service.build(field, helper=peer)
    session = RadioSession(field)
    report, first = session.check(connect=False)
    assert report["connected"] and report["operations"] == ["sweep"]
    session.check(connect=False, expected=first)
    _, second = session.check(connect=True)
    session.check(connect=True, expected=second)
    assert host._backend.helper is peer
    with pytest.raises(SessionChanged):
        session.check(connect=False, expected=first)
    host.close()
    with pytest.raises(SessionChanged):
        session.check(connect=False)
