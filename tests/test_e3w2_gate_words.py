"""Recovery words for a changed link that may stay silent."""

import pytest

from src.core.device_manager import Origin, PortGated
from tests.test_private_key_reports_and_link_recovery import _manager_with_fake_link


def test_changed_link_names_reconnect_for_a_silent_board():
    manager, conn = _manager_with_fake_link()
    watch = manager._wires[conn.port].watch
    watch.mask_failed()
    watch.link_changed()
    assert "Disconnect and connect again" in watch.notice

    with pytest.raises(PortGated) as refused:
        manager.send_text(conn.port, "help", origin=Origin.PERSON)
    assert "Disconnect and connect again" in str(refused.value)
    assert (len(conn.writes) == 0) is True
