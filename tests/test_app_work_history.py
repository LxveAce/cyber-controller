from src.core import arm_gate
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.device_manager import DeviceManager
from src.models.device import AppWork, Device
from tests.ports import PERSON
from tests.test_target_action_run import Bench


def test_a_sent_command_starts_one_record_for_each_board(monkeypatch):
    monkeypatch.setattr(arm_gate.time, "time", lambda: 1000.0)
    first = Device(port="COM1", firmware="lxveos")
    second = Device(port="COM2", firmware="lxveos")
    arm_gate.note_sent(first, "evilportal MyNet", 10.0)
    arm_gate.note_sent(first, "badble GUI r", 20.0)
    arm_gate.note_sent(second, "evilportal Other", 30.0)
    assert first.app_work.first_sent_at == 10.0
    assert first.app_work.last_sent_at == 20.0
    assert first.app_work.last_command == "badble GUI r"
    assert second.app_work.first_sent_at == 30.0
    assert arm_gate.view(first, 25.0)["app_work"]["age_s"] == 15.0
    assert [row["port"] for row in arm_gate.lamp([first, second], 35.0)["app_work"]] == ["COM1", "COM2"]


def test_board_output_cannot_change_the_send_record():
    board = Device(port="COM1", firmware="lxveos")
    arm_gate.note_sent(board, "evilportal MyNet", 10.0)
    before = board.app_work
    board.apply_attack_seen({"started": "evilportal stop\nnetwork name"})
    board.apply_attack_seen({"stopped": ("the evil portal",), "answer": {}})
    board.apply_device_info({"arm": "safe", "answer": {}})
    assert board.app_work == before


def test_stop_without_an_answer_keeps_the_record():
    board = Device(port="COM1", firmware="lxveos")
    arm_gate.note_sent(board, "evilportal MyNet", 10.0)
    arm_gate.note_stop_written(board, 1001.0)
    assert board.app_work.stop_sent_time == 1001.0
    assert "not seen to stop" in arm_gate.view(board, 11.0)["app_work"]["words"]
    assert arm_gate.note_stop_answered(board)
    assert board.app_work is None


def test_skipped_stop_does_not_clear_and_only_the_person_can_dismiss():
    manager = DeviceManager()
    board = Device(port="COM1", firmware="lxveos")
    manager.add_device(board)
    arm_gate.note_sent(board, "evilportal MyNet", 10.0)
    assert board.app_work is not None
    assert manager.clear_app_work("COM1")["last_command"] == "evilportal MyNet"
    assert board.app_work is None


def test_disconnect_clears_record_but_safe_command_does_not_create_one():
    board = Device(port="COM1", firmware="lxveos")
    arm_gate.note_sent(board, "arm status", 1.0)
    assert board.app_work is None
    arm_gate.note_sent(board, "evilportal MyNet", 2.0)
    board.connection_ended()
    assert board.app_work is None


def test_existing_arm_timer_keeps_its_rule():
    board = Device(port="COM1", firmware="lxveos", arm_state="armed", arm_state_since=10.0)
    arm_gate.note_sent(board, "evilportal MyNet", 20.0)
    assert board.attack_sent_at == 20.0


def test_password_is_cleaned_before_the_record_is_kept():
    board = Device(port="COM1", firmware="ghost-esp")
    arm_gate.note_sent(board, "attack -g TestNet secret123", 10.0)
    assert board.app_work is not None
    assert "secret123" not in repr(board.app_work)
    assert "secret123" not in repr(arm_gate.view(board, 11.0))
    assert "secret123" not in repr(arm_gate.lamp([board], 11.0))
    assert "[removed]" in board.app_work.last_command


def _stopping_board(monkeypatch):
    bench = Bench(monkeypatch)
    board = bench.plug("COM1", "flipper")
    board.dtr = True
    device = bench.dm.get_device("COM1")
    device.app_work = AppWork(10.0, 10.0, 1000.0, 1000.0, "subghz tx")
    # The port's record says nothing that prints what other devices send runs there, so the
    # board's answer is its own.
    engine = BroadcastEngine(bench.dm, bench.bus, answer_seconds=0,
                             prints_from_air=lambda port: ())
    return board, device, engine


def test_answered_stop_clears_only_after_the_whole_write(monkeypatch):
    board, device, engine = _stopping_board(monkeypatch)
    board.on_write = lambda: board.prints(">: ^C")
    result = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)
    assert result[0].status == "sent"
    assert board.wire == [b"\x03\x03\x03"]
    assert device.app_work is None


def test_unanswered_stop_leaves_the_record_with_its_stop_time(monkeypatch):
    board, device, engine = _stopping_board(monkeypatch)
    result = engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), origin=PERSON)
    assert result[0].status == "sent"
    assert board.wire == [b"\x03\x03\x03"]
    assert device.app_work is not None
    assert device.app_work.stop_sent_time is not None
