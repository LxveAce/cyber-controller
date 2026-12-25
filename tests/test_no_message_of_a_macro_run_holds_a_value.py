"""A board must receive each sent step intact. Progress messages, audit records and logs including
tracebacks must never reveal four consecutive characters of a supplied value. Seeded cases
include failed checks and write errors that repeat the step.
"""
from __future__ import annotations

import json
import logging
import random
import string
from dataclasses import dataclass

import pytest

from src.core.command_secrets import lines_without_secrets
from src.core.macro_recorder import (
    CHECK_MET_NOT_SURE,
    REPLY_NOT_MET,
    REPLY_NOT_READ,
    Macro,
    MacroRecorder,
    MacroStep,
)
from src.core.serial_handler import nothing_written
from tests import test_web_macro_api as macro_api
from tests.support.macro_runs import NO_BOARD
from tests.test_macro_catalog import macro
from tests.test_macro_progress_shows_no_password import finished_on_its_own_thread
from tests.test_web_macro_api import create, events

# The rig's fixtures, which pytest finds here by name.
_creds, rig, settings, folder, recorder, web = (
    macro_api._creds, macro_api.rig, macro_api.settings, macro_api.folder, macro_api.recorder,
    macro_api.web)

SEEDS = (48721, 5309, 77003)
HARMLESS = ("scanall", "stopscan", "list -a", "help")

FORMS = [
    ("marauder join", lambda s, _t: [f"join -a 0 -p {s}"]),
    ("bruce wifi add", lambda s, _t: [f"wifi add Guest {s}"]),
    ("bruce decrypt", lambda s, _t: [f"decrypt vault.enc {s}"]),
    ("bruce encrypt", lambda s, _t: [f"encrypt plain.txt {s}"]),
    ("bruce crypto decrypt", lambda s, _t: [f"crypto decrypt_from_file vault.enc {s}"]),
    ("bruce crypto encrypt", lambda s, _t: [f"crypto encrypt_to_file plain.txt {s}"]),
    ("bruce crypto type", lambda s, _t: [f"crypto type_from_file vault.enc {s}"]),
    ("ghost attack s", lambda s, _t: [f"attack -s {s}"]),
    ("ghost attack g", lambda s, _t: [f"attack -g Guest {s}"]),
    ("ghost saeflood", lambda s, _t: [f"saeflood {s}"]),
    ("ghost connect", lambda s, _t: [f"connect Guest {s}"]),
    ("ghost wigle api", lambda s, _t: [f"wigle API User:{s}"]),
    ("ghost apcred", lambda s, _t: [f"apcred Guest {s}"]),
    ("esp at join", lambda s, _t: [f'AT+CWJAP="Guest","{s}"']),
    ("esp at softap", lambda s, _t: [f'AT+CWSAP="Guest","{s}",1,3']),
    ("unlock", lambda s, _t: [f"unlock {s}"]),
    ("double quotes", lambda s, _t: [f'join -a 0 -p "{s}"']),
    ("single quotes", lambda s, _t: [f"join -a 0 -p '{s}'"]),
    ("equals flag", lambda s, _t: [f"join -a 0 -p={s}"]),
    ("capital flag", lambda s, _t: [f"join -a 0 -P {s}"]),
    ("password with blanks", lambda s, _t: [f"join -a 0 -p {s[:8]} {s[8:]}"]),
    ("password with line end", lambda s, _t: [f"join -a 0 -p {s[:8]}\n{s[8:]}"]),
    ("marker in password", lambda s, _t: [f"join -a 0 -p {s[:8]}[removed]{s[8:]}"]),
    ("same as network name", lambda s, _t: [f"apcred {s} {s}"]),
    ("placeholder", lambda _s, _t: ["join -a 0 -p {{PASSWORD}}"]),
    ("password on next step", lambda s, _t: ["join -a 0 -p", s]),
    ("two passwords", lambda s, t: [f"join -a 0 -p {s} --token {t}"]),
]
SPLIT = {"password with blanks", "password with line end"}

PLAYS, NOT_MET, NOT_READ, MAY_HAVE_GONE, NOTHING_SENT = (
    "played through", "reply does not match", "reply cannot be read", "write may have gone",
    "write took nothing")


@dataclass
class Case:
    label: str
    seed: int
    commands: list[str]  # as saved, placeholders and all
    patterns: list[str]  # each step's expected reply
    variables: dict[str, str] | None
    saved_inputs: dict[str, str]
    values: tuple[str, ...]  # what no message may show
    ending: str
    at: int  # the step, from 1, that holds the password and where the run ends

    @property
    def resolved(self) -> list[str]:
        return [command.replace("{{PASSWORD}}", self.variables["PASSWORD"]) if self.variables
                else command for command in self.commands]

    @property
    def sent(self) -> list[str]:
        """The board receives steps through the stopping point unless the final write accepted no
        bytes.
        """
        if self.ending == PLAYS:
            return self.resolved
        return self.resolved[:self.at - 1 if self.ending == NOTHING_SENT else self.at]

    @property
    def sent_to_a_marauder(self) -> list[str]:
        """What a board the macro was recorded on as Marauder receives: a run that ended early
        after a step went, or may have, also sends the steps after it that stop a Marauder."""
        if self.ending == PLAYS or not (self.sent or self.ending == MAY_HAVE_GONE):
            return self.sent
        after = self.resolved[self.at if self.ending != NOTHING_SENT else self.at - 1:]
        return self.sent + [command for command in after if command == "stopscan"]

    def ended(self) -> tuple[bool, str]:
        total = len(self.commands)
        return {
            PLAYS: (True, CHECK_MET_NOT_SURE),
            NOT_MET: (False, REPLY_NOT_MET.format(step=self.at, total=total)),
            NOT_READ: (False, REPLY_NOT_READ.format(step=self.at, total=total)),
            MAY_HAVE_GONE: (False, f"Step {self.at} of {total} may have reached the board: "),
            NOTHING_SENT: (False, f"Send error at step {self.at}: nothing was sent."),
        }[self.ending]

    def reply(self, _timeout) -> str:
        if self.ending == NOT_READ:
            raise RuntimeError(f"reader failed after {self.resolved[self.at - 1]}")
        return f"answer {self.patterns[self.at - 1]}" if self.ending == PLAYS else "nothing here"

    def failure(self, text: str) -> Exception | None:
        """The write error echoes the failed step, so logging it verbatim would expose the input."""
        if text != self.resolved[self.at - 1] or self.ending not in (MAY_HAVE_GONE, NOTHING_SENT):
            return None
        if self.ending == MAY_HAVE_GONE:
            return RuntimeError(f"transport refused {text}")
        return nothing_written(RuntimeError(f"port refused {text}"), len(text) + 1)


def cases():
    for seed in SEEDS:
        rng = random.Random(seed)

        def token():
            return "ZX" + "".join(rng.choices(string.ascii_uppercase + string.digits, k=16))

        for label, build in FORMS:
            secret, other, pattern = token(), token(), rng.choice(["the password", "its own"])
            pattern = secret if pattern == "the password" else token()
            form = build(secret, other)
            before = rng.sample(HARMLESS, rng.randint(0, 2))
            after = rng.sample([c for c in HARMLESS if c not in before], rng.randint(0, 2))
            at = len(before) + len(form)
            values = (secret[:8], secret[8:]) if label in SPLIT else (secret,)
            values += (other,) * (label == "two passwords") + (pattern,) * (pattern != secret)
            saved = {
                "ghost wigle api": f"User:{secret}",
                "esp at softap": f'"{secret}",1,3',
                "password with blanks": f"{secret[:8]} {secret[8:]}",
                "marker in password": f"{secret[:8]}[removed]{secret[8:]}",
                "two passwords": f"{secret} --token {other}",
            }.get(label, secret)
            inputs = {"PASSWORD": secret} if label == "placeholder" else {"SECRET_1": saved}
            if pattern == secret and label == "password with blanks":
                inputs.update(SECRET_2=secret[:8], SECRET_3=secret[8:])
            elif pattern == secret and secret in saved and secret != saved:
                inputs["SECRET_2"] = secret
            case = Case(label, seed, [*before, *form, *after],
                        ["" if index != at else pattern for index in range(1, at + 1 + len(after))],
                        {"PASSWORD": secret} if label == "placeholder" else None, inputs, values,
                        rng.choice([PLAYS, NOT_MET, NOT_READ, MAY_HAVE_GONE, NOTHING_SENT]), at)
            yield pytest.param(case, id=f"{seed} {label} {case.ending}")


CASES = list(cases())


def pieces(values, *published) -> list[str]:
    """Every four characters in a row of any of *values* that show in *published*."""
    seen = json.dumps(published, ensure_ascii=False, default=str)
    return sorted({value[i:i + 4] for value in values for i in range(len(value) - 3)
                   if value[i:i + 4] in seen})


def logged(caplog):
    return [caplog.text, [record.getMessage() for record in caplog.records]]


@pytest.mark.parametrize("case", CASES)
def test_a_run_played_by_the_engine_shows_no_value(tmp_path, caplog, case):
    caplog.set_level(logging.DEBUG)
    progress, done, sent = [], [], []

    def send(text):
        failure = case.failure(text)
        if failure is None or case.ending == MAY_HAVE_GONE:
            sent.append(text)
        if failure is not None:
            raise failure

    started = MacroRecorder(macros_dir=tmp_path).play(
        Macro(case.label, steps=[MacroStep(command, expected_response=pattern)
                                 for command, pattern in zip(case.commands, case.patterns)]),
        send, variables=case.variables, armed=True, async_=False, read_response=case.reply,
        progress_callback=lambda i, total, message: progress.append((i, total, message)),
        complete_callback=lambda ok, message: done.append((ok, message)), **NO_BOARD
    )

    if case.label == "password with line end":
        # A line break in a step's line would send a second line, so that step is not sent.
        assert started and sent == case.resolved[:case.at - 1]
        assert done[0][0] is False and done[0][1].startswith(
            f"Step {case.at} of {len(case.commands)} was not sent")
    else:
        assert started and sent == case.sent
        assert len(done) == 1 and done[0][0] is case.ended()[0]
        assert done[0][1].startswith(case.ended()[1])
    assert pieces(case.values, done, logged(caplog)) == []
    assert pieces(case.values, progress) == []


@pytest.mark.parametrize("case", CASES)
def test_a_run_through_the_workspace_shows_no_value(web, monkeypatch, caplog, case):
    finished_on_its_own_thread(monkeypatch)
    progress = events(web, monkeypatch, "macro_progress")
    done = events(web, monkeypatch, "macro_done")
    caplog.set_level(logging.DEBUG)
    body = macro(name="Generated", commands=case.commands)
    for step, pattern in zip(body["steps"], case.patterns):
        step["expected_response"] = pattern
    conn = web.conns["COM7"]
    if case.label == "password with line end":
        assert web.post("/api/macros", {"macro": body}).status_code == 400
        assert conn.wire == [] and progress == done == []
        assert pieces(case.values, web.audit.records, logged(caplog)) == []
        return
    entry = create(web, body)
    assert entry["variables"] == sorted(case.saved_inputs)
    takes = conn.write

    def write(text):
        failure = case.failure(text)
        if failure is None:
            return takes(text)
        if case.ending == MAY_HAVE_GONE:
            conn.wire.append(text + conn.line_ending)
        raise failure

    monkeypatch.setattr(conn, "write", write)
    monkeypatch.setattr(macro_api.recorder_module.ReplyReader, "read",
                        lambda _self, timeout: case.reply(timeout))

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7",
                                            "variables": case.saved_inputs, "confirm": True})

    assert response.status_code == 202, response.get_json()
    assert conn.wire == [command + "\n" for command in case.sent_to_a_marauder]
    assert len(done) == 1 and done[0]["success"] is case.ended()[0]
    assert done[0]["message"].startswith(case.ended()[1])
    assert pieces(case.values, done, web.audit.records, logged(caplog)) == []
    assert pieces(case.values, progress) == []


def test_the_seeds_reach_every_form_and_every_ending():
    generated = [param.values[0] for param in CASES]
    assert {case.label for case in generated} == {label for label, _build in FORMS}
    assert {case.ending for case in generated} == {
        PLAYS, NOT_MET, NOT_READ, MAY_HAVE_GONE, NOTHING_SENT}


def test_consent_answer_keeps_the_exact_steps_for_the_one_who_asked(web, monkeypatch):
    secret = "ZXCONSENT7D6Q3V2R"
    entry = create(web, macro(name="Review", commands=(
        "join -a 0 -p {{PASSWORD}}", "attack -d -t all")))
    progress = events(web, monkeypatch, "macro_progress")
    done = events(web, monkeypatch, "macro_done")

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7",
                                            "variables": {"PASSWORD": secret}})

    assert response.status_code == 403, response.get_json()
    assert secret in response.get_json()["label"]
    assert progress == done == []
    assert web.conns["COM7"].wire == []
    assert pieces((secret,), web.audit.records) == []


def test_a_missing_value_is_answered_with_the_placeholder_name_only(web, monkeypatch):
    entry = create(web, macro(name="Review", commands=("join -a 0 -p {{PASSWORD}}",)))
    progress = events(web, monkeypatch, "macro_progress")
    done = events(web, monkeypatch, "macro_done")

    response = web.post("/api/macros/run", {"id": entry["id"], "port": "COM7"})

    assert response.status_code == 400, response.get_json()
    assert response.get_json()["missing"] == ["PASSWORD"]
    assert progress == done == []
    assert web.conns["COM7"].wire == []


def test_a_command_echo_hides_its_password_but_keeps_the_command():
    lines = ["echo join -a 0 -p ZXLOOKALIKE9M8N7"]
    assert lines_without_secrets(lines) == (["echo join -a 0 -p [removed]"], True)
    assert lines_without_secrets(["echo scanall"]) == (["echo scanall"], False)


def test_a_bare_flag_at_the_end_of_one_list_hides_nothing_in_the_next():
    assert lines_without_secrets(["join -a 0 -p"]) == (["join -a 0 -p"], False)
    assert lines_without_secrets(["scanall"]) == (["scanall"], False)


def test_two_runs_one_after_the_other_share_nothing_of_their_steps(tmp_path):
    played = MacroRecorder(macros_dir=tmp_path)
    messages, sent = [], []
    for command in ("join -a 0 -p", "scanall"):
        played.play(Macro("Review", steps=[MacroStep(command)]), sent.append,
                    armed=True, async_=False,
                    progress_callback=lambda i, total, message: messages.append(message), **NO_BOARD)
    assert sent == ["join -a 0 -p", "scanall"]
    assert messages == ["Sending: join -a 0 -p", "Playback complete",
                        "Sending: scanall", "Playback complete"]
