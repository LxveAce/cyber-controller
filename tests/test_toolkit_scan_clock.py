import pytest

from src.core.recon.targets import parse_targets
from src.core.toolkit.scan_clock import ScanClock, ScanMilestone
from src.core.toolkit.scan_facts import HostFact


class FakeClock:
    def __init__(self, at=0.0):
        self.at = at

    def __call__(self):
        return self.at


def test_two_loopback_hosts_late_result_reset_and_unfinished_run():
    clock = FakeClock(10)
    requested = parse_targets("127.0.0.1 127.0.0.2 127.0.0.3")
    run = ScanClock(requested, clock=clock)
    run.record("started")
    run.record("host_started", host="127.0.0.1")
    clock.at = 12
    run.record("host_started", host="127.0.0.2")
    run.record("host_started", host="127.0.0.3")
    run.record("progress", percent=100)
    assert run.snapshot().facts.coverage == {
        "cancelled": 0, "observed": 0, "timed_out": 0, "unobserved": 3,
    }
    clock.at = 1
    run.record("host_result", host="127.0.0.1",
               result=HostFact("127.0.0.1", "observed", "observed"))
    run.record("cancel_requested")
    clock.at = 3
    run.record("host_result", host="127.0.0.2",
               result=HostFact("127.0.0.2", "observed", "observed"))
    clock.at = 5
    view = run.snapshot()
    assert view.facts.scan_state == "cancelled"
    assert view.facts.elapsed_s == 6
    assert view.clock_resets == 1
    assert view.progress_percent == 100
    assert view.facts.coverage == {
        "cancelled": 1, "observed": 2, "timed_out": 0, "unobserved": 0,
    }
    assert view.cancelled_work == ("127.0.0.3",)
    assert view.unfinished_work == ("127.0.0.3",)
    assert tuple(host.elapsed_s for host in view.facts.hosts) == (2, 2, 4)
    assert ScanClock.replay(requested, run.milestones, as_at_s=5) == view


def test_progress_and_finish_do_not_infer_absent_hosts():
    requested = parse_targets("127.0.0.1 127.0.0.2")
    history = (
        ScanMilestone("started", 0),
        ScanMilestone("host_started", 1, host="127.0.0.1"),
        ScanMilestone("progress", 2, percent=100),
        ScanMilestone("finished", 3),
    )
    view = ScanClock.replay(requested, history)
    assert view.facts.scan_state == "incomplete"
    assert view.facts.coverage == {
        "cancelled": 0, "observed": 0, "timed_out": 0, "unobserved": 2,
    }
    assert view.unfinished_work == ("127.0.0.1",)
    assert view.facts.hosts[1].elapsed_s is None


def test_invalid_history_rejected_without_execution():
    requested = parse_targets("127.0.0.1")
    with pytest.raises(ValueError, match="start"):
        ScanClock.replay(requested, (ScanMilestone("progress", 1, percent=10),))
    with pytest.raises(ValueError, match="pending"):
        ScanClock.replay(requested, (
            ScanMilestone("started", 0),
            ScanMilestone("host_result", 1, host="127.0.0.1",
                          result=HostFact("127.0.0.1", "observed", "observed")),
        ))
    with pytest.raises(ValueError, match="outside"):
        ScanClock.replay(requested, (
            ScanMilestone("started", 0),
            ScanMilestone("host_started", 1, host="127.0.0.2"),
        ))
    with pytest.raises(ValueError, match="after scan finish"):
        ScanClock.replay(requested, (
            ScanMilestone("started", 0), ScanMilestone("finished", 1),
            ScanMilestone("progress", 2, percent=100),
        ))
