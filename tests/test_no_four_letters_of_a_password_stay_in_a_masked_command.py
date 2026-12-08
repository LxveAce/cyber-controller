"""Each seeded case covers a password command from the firmware tables or a way of typing one.
Remove redaction markers and read the full log together so a split cannot hide four consecutive
password characters.
"""
from __future__ import annotations

import json
import random
import string

import pytest

from src.core.command_secrets import REMOVED, lines_without_secrets

SEEDS = (48721, 3019, 61553)
#: The cases the mask does not yet clean.
NOT_YET = {"same as network name"}


def forms() -> list[tuple[str, object]]:
    """Each way of typing a password, as a label and how the commands are built from it."""
    return [
        ("marauder join", lambda s: [f"join -a 0 -p {s}"]),
        ("bruce wifi add", lambda s: [f"wifi add Guest {s}"]),
        ("bruce decrypt", lambda s: [f"decrypt vault.enc {s}"]),
        ("bruce encrypt", lambda s: [f"encrypt plain.txt {s}"]),
        ("bruce crypto decrypt", lambda s: [f"crypto decrypt_from_file vault.enc {s}"]),
        ("bruce crypto encrypt", lambda s: [f"crypto encrypt_to_file plain.txt {s}"]),
        ("bruce crypto type", lambda s: [f"crypto type_from_file vault.enc {s}"]),
        ("ghost attack s", lambda s: [f"attack -s {s}"]),
        ("ghost attack g", lambda s: [f"attack -g Guest {s}"]),
        ("ghost saeflood", lambda s: [f"saeflood {s}"]),
        ("ghost connect", lambda s: [f"connect Guest {s}"]),
        ("ghost wigle api", lambda s: [f"wigle API User:{s}"]),
        ("ghost apcred", lambda s: [f"apcred Guest {s}"]),
        ("esp at join", lambda s: [f'AT+CWJAP="Guest","{s}"']),
        ("esp at softap", lambda s: [f'AT+CWSAP="Guest","{s}",1,3']),
        ("unlock", lambda s: [f"unlock {s}"]),
        ("double quotes", lambda s: [f'join -a 0 -p "{s}"']),
        ("single quotes", lambda s: [f"join -a 0 -p '{s}'"]),
        ("equals flag", lambda s: [f"join -a 0 -p={s}"]),
        ("capital flag", lambda s: [f"join -a 0 -P {s}"]),
        ("password with blanks", lambda s: [f"join -a 0 -p {s[:8]} {s[8:]}"]),
        ("password with line end", lambda s: [f"join -a 0 -p {s[:8]}\n{s[8:]}"]),
        ("marker in password", lambda s: [f"join -a 0 -p {s[:8]}{REMOVED}{s[8:]}"]),
        ("same as network name", lambda s: [f"apcred {s} {s}"]),
        ("placeholder", lambda s: ["join -a 0 -p {{PASSWORD}}"]),
        ("password on next step", lambda s: ["join -a 0 -p", s]),
    ]


def cases(seed: int):
    """Each seed supplies a different password for each form and a case with two passwords in one
    command.
    """
    rng = random.Random(seed)

    def password() -> str:
        return "ZX" + "".join(rng.choices(string.ascii_uppercase + string.digits, k=16))

    for label, build in forms():
        secret = password()
        # A placeholder's value is put in before the command is sent, as a macro's run does.
        commands = [command.replace("{{PASSWORD}}", secret) for command in build(secret)]
        split = label in ("password with blanks", "password with line end")
        parts = (secret[:8], secret[8:]) if split else (secret,)
        marks = pytest.mark.xfail(strict=True) if label in NOT_YET else ()
        yield pytest.param(commands, parts, id=f"{label}, seed {seed}", marks=marks)
    first, second = password(), password()
    yield pytest.param([f"join -a 0 -p {first} --token {second}"], (first, second),
                       id=f"two passwords, seed {seed}")


def shown_parts(shown: list[str], parts: tuple[str, ...]) -> list[str]:
    """Find four-character password fragments in the displayed JSON after stripping redaction
    markers.
    """
    visible = json.dumps(shown, ensure_ascii=False).replace(REMOVED, "")
    return sorted({part[i:i + 4] for part in parts for i in range(len(part) - 3)
                   if part[i:i + 4] in visible})


@pytest.mark.parametrize("commands, parts", [case for seed in SEEDS for case in cases(seed)])
def test_no_four_letters_of_a_password_stay_in_the_lines_of_a_run(commands, parts):
    shown, removed = lines_without_secrets(commands)

    assert removed is True
    assert shown_parts(shown, parts) == []
