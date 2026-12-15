"""A requested backup must finish before a flash handler can run."""

import pytest

from src.core.flash_engine import BackupOutcome, FirmwareProfile, FlashEngine, FlashOutcome


@pytest.mark.parametrize("backup, expected", [
    (BackupOutcome(False, message="Read failed"), False),
    (BackupOutcome(True, name="copy.bin", size_detected=False), False),
    (BackupOutcome(True, name="copy.bin", size_detected=True), True),
])
def test_backup_result_gates_the_write(backup, expected):
    engine = FlashEngine()
    calls = []

    def save(port, progress, label, baud):
        assert engine.is_port_busy(port)
        calls.append("backup")
        return backup

    def write(port, profile, progress):
        assert engine.is_port_busy(port)
        calls.append("flash")
        return FlashOutcome(True, wrote=True)

    engine._backup_into_the_store = save
    engine._backends["esptool"] = write
    outcome = engine.flash_outcome("PORT", FirmwareProfile(), pre_backup=True)

    assert outcome.ok is expected
    assert calls == (["backup", "flash"] if expected else ["backup"])
    assert outcome.backup_name == backup.name
    if not expected:
        assert outcome.wrote is False
        assert "Nothing was written" in outcome.message
        if backup.message:
            assert backup.message in outcome.message
    assert not engine.is_port_busy("PORT")


def test_flash_without_backup_keeps_its_existing_path():
    engine = FlashEngine()
    calls = []

    def save(*_args):
        pytest.fail("backup was not requested")

    def write(port, profile, progress):
        calls.append(port)
        return FlashOutcome(True, wrote=True)

    engine._backup_into_the_store = save
    engine._backends["esptool"] = write

    outcome = engine.flash_outcome("PORT", FirmwareProfile())

    assert outcome == FlashOutcome(True, wrote=True)
    assert calls == ["PORT"]
