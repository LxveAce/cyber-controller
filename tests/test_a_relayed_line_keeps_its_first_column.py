"""The base preserves leading spaces (lxvenode_main.c:84-85 of 5e38ac0). The far parser
needs them for first-column checks. The node parser still ignores blank lines and accepts
padding around its own records.
"""
from __future__ import annotations

from src.protocols.lxvenode import LxveNodeProtocol
from tests.test_lxvenode_what_a_frame_may_do import _Target, relayed, rx


def test_a_bare_relayed_line_reaches_the_far_board_s_parser_with_its_blanks():
    assert relayed("  evil-portal stopped (0 credential(s) captured) ", "\tscan") == [
        "  evil-portal stopped (0 credential(s) captured) ", "\tscan"]


def test_a_relayed_line_in_an_rx_frame_keeps_its_blanks_too():
    assert relayed(rx("  a\n b ")) == ["  a", " b "]


def test_a_line_of_blanks_is_no_record():
    target, parser = _Target(), LxveNodeProtocol()
    parser.set_target_protocol(target)
    assert [parser.parse_line(line) for line in ("", "   ", "\t")] == [None, None, None]
    assert target.seen == []


def test_a_node_line_with_blanks_around_it_is_still_the_node_s():
    target, parser = _Target(), LxveNodeProtocol()
    parser.set_target_protocol(target)
    ev = parser.parse_line("  LXNODE/1 link tier=lora  ")
    assert (ev.event_type, ev.data["tier"]) == ("link_state", "lora")
    assert ev.raw == "LXNODE/1 link tier=lora"
    assert target.seen == []
