"""The probe write uses the same cancellation mark as a firmware write."""

from src.core import cyd_detect, tool_process
from src.core.flash_engine import NOT_MEANT, FlashEngine


def test_probe_write_refuses_unconfirmed_cancel_and_close(monkeypatch):
    engine = FlashEngine()
    seen = []

    def probe(port, mark):
        seen.append(isinstance(mark, tool_process.WriteMark))
        seen.append(engine.cancel(port))
        engine.cancel_all()
        seen.append(tool_process.stop_asked())

    monkeypatch.setattr(cyd_detect, "_flash_probe", probe)
    monkeypatch.setattr(cyd_detect, "_read_report", lambda port, secs: "")
    engine.detect_cyd("PORT-OF-A-TEST", read_secs=0)
    assert seen == [True, NOT_MEANT, False]
