"""Write the storage files of release 2.0.1 that tests/test_storage_from_2_0_1.py opens.

This runs the RELEASED code, not the current tree, so the files are what a 2.0.1 install has on
disk. To make them again, from the repository root, with <scratch> an empty folder:

    git archive --format=tar v2.0.1 src | tar -x -C <scratch>/old
    PYTHONPATH=<scratch>/old  HOME=<scratch>/home  USERPROFILE=<scratch>/home
    python tests/golden/storage_2_0_1/make_fixture.py <scratch>/usb

Then copy access_gate.json, vault.hdr.json, vault.enc and the secure folder from
<scratch>/home/.cyber-controller/ into tests/golden/storage_2_0_1/data/, and
<scratch>/usb/.cyber-controller-key.json into tests/golden/storage_2_0_1/usb/.

Salts and nonces are random, so every run gives different bytes that open the same way.
PASSWORD and NODE_KEYS are repeated in the test.
"""
from __future__ import annotations

import sys
from pathlib import Path

PASSWORD = "correct horse battery staple"
NODE_KEYS = {"node-1": "00112233445566778899aabbccddeeff"}


def main() -> int:
    usb = Path(sys.argv[1])
    usb.mkdir(parents=True, exist_ok=True)
    home = Path.home()
    assert not (home / ".cyber-controller").exists(), "use an empty scratch home"

    from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
    from src.security import access_gate, secure_store, vault
    from src.security import physical_key as pk
    from src.version import __version__

    assert __version__ == "2.0.1", __version__

    # The order the release's own setup commands use: vault slot first, then the gate verifier.
    vault.set_factor("password", PASSWORD.encode("utf-8"))
    pk.set_admin_password(PASSWORD)
    pk.create_physical_key(str(usb), key_id="CCK-GOLDEN01")
    secret = pk._read_key_secret(usb / pk.KEY_FILENAME)
    vault.set_factor("key", secret, unlock_with={"password": PASSWORD.encode("utf-8")})
    pk.set_policy("either")

    opened = vault.open_vault({"password": PASSWORD.encode("utf-8")})
    opened.set("node_keys", NODE_KEYS)
    access_gate._CURRENT_VAULT = opened
    secure_store.enabled = lambda: True

    recorder = MacroRecorder(macros_dir=home / ".cyber-controller" / "macros")
    saved = recorder.save_macro(Macro(name="Recon Sweep", steps=[
        MacroStep(command="scanap"), MacroStep(command="stopscan", delay_ms=5000)]))
    assert secure_store.is_container_path(saved), saved
    print(saved)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
