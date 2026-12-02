"""Realtek flash reports what the runner actually observed."""

from src.core import tool_process
from src.core.backends import rtl8720_backend as rtl
from src.core.flash_engine import FlashEngine


def test_realtek_keeps_typed_timeout_and_not_seen_gone(monkeypatch):
    def run(argv, on_line, **options):
        on_line(tool_process.RunnerNotice(f"[ended] {tool_process.NOT_SEEN_GONE}"))
        return tool_process.TIMED_OUT

    monkeypatch.setattr(rtl.tool_process, "run", run)
    result = rtl._run_stream(["python", "rtltool.py"], lambda line: None, timeout=17)
    assert result.code is tool_process.TIMED_OUT
    assert result.seen_gone is False
    assert result.limit == 17


def test_realtek_parent_exit_with_child_unseen_is_not_success():
    outcome = FlashEngine._tool_ended(0, "ImageTool.exe", None, seen_gone=False)
    assert not outcome.ok
    assert outcome.stopped
    assert "tool finished" in outcome.message.lower()
    assert tool_process.NOT_SEEN_GONE in outcome.message
    assert "ended with an error" not in outcome.message


def test_realtek_timeout_message_names_the_app_and_limit():
    outcome = FlashEngine._tool_ended(tool_process.TIMED_OUT, "ImageTool.exe", None,
                                      whole=17)
    assert not outcome.ok and outcome.stopped
    assert "app ended" in outcome.message and "17 seconds" in outcome.message
    assert "ended with an error" not in outcome.message


def test_realtek_unseen_timeout_keeps_runner_warning():
    outcome = FlashEngine._tool_ended(tool_process.TIMED_OUT, "ImageTool.exe", None,
                                      whole=17, seen_gone=False)
    assert not outcome.ok and outcome.stopped
    assert tool_process.NOT_SEEN_GONE in outcome.message
