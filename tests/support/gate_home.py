"""A scratch access gate for tests: its state folder, a folder standing in for the stick, and
what a launch does with them.

``GateHome.make`` points the gate, the vault and the activity log at a temporary folder and
makes key derivation cheap, so a test can make hundreds. Nothing here touches a real home or a
real drive.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path

from src.security import access_gate, audit_trail, gate_admin, recovery_code, vault, win_acl
from src.security import physical_key as pk

NOTE = "the node keys"


class Died(BaseException):
    """The process ended here."""


class ReachedTheMachine(BaseException):
    """A gate test asked the system which drives it has. Not an Exception, so that no
    ``except Exception`` in the app on the way can swallow it."""


def _the_machine(*_args, **_kwargs):
    raise ReachedTheMachine("a gate test reached the system's own drive discovery")


@contextlib.contextmanager
def dies_at_write(number: int, monkeypatch):
    """Inside the block the process dies just before its *number*-th write of the gate file or
    the vault header, counted from 1.

    Nothing is written from then on either, as after a real death: the undo that an exception
    sets running finds the process just as dead. Yields a list whose one item is the number of
    writes that were made.
    """
    made = [0]

    def counted(real):
        def write(*args, **kwargs):
            if made[0] >= number - 1:
                raise Died(f"before write {number}")
            made[0] += 1
            return real(*args, **kwargs)
        return write

    with monkeypatch.context() as patch:
        patch.setattr(pk, "save_config", counted(pk.save_config))
        patch.setattr(vault, "_save_hdr", counted(vault._save_hdr))
        yield made


@dataclass(repr=False)
class GateHome:
    root: Path
    state: Path
    stick: Path
    logged_at_setup: int = 0

    def __repr__(self) -> str:
        return "GateHome(<isolated>)"

    @classmethod
    def make(cls, tmp_path: Path, monkeypatch) -> "GateHome":
        state, stick = tmp_path / "state", tmp_path / "stick"
        state.mkdir()
        stick.mkdir()
        monkeypatch.setenv("CC_GATE_CONFIG", str(state / "access_gate.json"))
        monkeypatch.setenv("CC_VAULT_DIR", str(state))
        monkeypatch.setattr(audit_trail, "default_path", lambda: tmp_path / "audit-trail.jsonl")
        # The real cost of a derivation is a tenth of a second.
        monkeypatch.setattr(pk, "_N", 2 ** 4)
        monkeypatch.setattr(vault, "_N", 2 ** 4)
        # Making a file owner-only starts a program at every write, which
        # tests/test_audit_hardening.py covers. The tests that use this are about what is
        # written, and in what order.
        monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)
        monkeypatch.setattr(pk, "_LOCKOUT_AFTER", 10 ** 6)
        # Every place a key is looked for is the test's own folder. The system's lists of
        # drives are never asked: a test that reaches them fails.
        monkeypatch.setattr(pk, "list_removable_drives", lambda: [stick])
        monkeypatch.setattr(pk, "list_fixed_key_drives", lambda: [])
        monkeypatch.setattr(pk, "_windows_drives", _the_machine)
        monkeypatch.setattr(pk, "_mounted_media", _the_machine)
        access_gate.revoke_current_vault()
        return cls(tmp_path, state, stick)

    @property
    def drives(self) -> list[Path]:
        return [self.stick]

    @property
    def gate_file(self) -> Path:
        return self.state / "access_gate.json"

    @property
    def header(self) -> Path:
        return self.state / "vault.hdr.json"

    def unlock(self, typed=None):
        """What a launch does: the gate decides, then the vault is opened. (granted, vault)."""
        granted, _why = pk.check_access(password=typed, drives=self.drives)
        return granted, (gate_admin.settle(typed, self.drives) if granted else None)

    def key(self):
        return pk._read_key_secret(self.stick / pk.KEY_FILENAME)

    def with_password(self, password: str = "p0"):
        """A gate with a password and a vault that holds NOTE. Returns the open vault."""
        gate_admin.change_password(password, None)
        granted, opened = self.unlock(password)
        assert granted and opened is not None
        opened.set("note", NOTE)
        self.logged_at_setup = audit_trail.app_trail().length
        return opened

    def with_key(self):
        """A gate with a key, no password, and a vault that holds NOTE. Returns the open vault."""
        gate_admin.enroll_key(self.stick, None, drives=self.drives)
        granted, opened = self.unlock()
        assert granted and opened is not None
        opened.set("note", NOTE)
        self.logged_at_setup = audit_trail.app_trail().length
        return opened

    def recorded(self) -> list[tuple[str, dict]]:
        """What went into the activity log since ``with_password`` or ``with_key`` set the
        home up, oldest first."""
        entries = audit_trail.app_trail().entries[self.logged_at_setup:]
        return [(entry.action, entry.details) for entry in entries]

    def everything(self) -> dict:
        """Every byte the gate file, the vault and the stick hold."""
        files = [*self.state.iterdir(), *self.stick.iterdir()]
        return {path.name: path.read_bytes() for path in files
                if path.is_file() and path.suffix != ".lock"}


def assert_secret_absent(secret: str | bytes, text: str | bytes, where: str) -> None:
    position = text.find(secret)
    absent = position < 0
    assert absent, f"{where} contains a secret of length {len(secret)} at position {position}"


def assert_vault_proof_hides(code: str, secret: bytes, header: str) -> None:
    assert_secret_absent(code, header, "vault header")
    assert_secret_absent(code.replace("-", ""), header, "vault header")
    assert_secret_absent(secret.hex(), header, "vault header")


def holds_the_note(secrets: dict) -> bool:
    """True when these factor secrets open the vault and it still holds NOTE."""
    opened = vault.open_vault(secrets)
    return opened is not None and opened.get("note") == NOTE


def passes_the_gate(code: str) -> bool:
    """True when the gate accepts this recovery code. No attempt is counted."""
    return pk.recovery_match(code) is not None


def opens_the_vault(code: str) -> bool:
    """True when this recovery code opens the vault's file and it still holds NOTE."""
    return holds_the_note({"recovery": recovery_code.secret(code)})
