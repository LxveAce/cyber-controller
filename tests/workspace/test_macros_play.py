"""Record, play, stop and the runs of the Macros page, down to the lines a simulated board gets."""

import json
import logging
import threading
import time
from contextlib import contextmanager
from json import dumps
from unittest.mock import patch

import pytest

from src.core.macro_recorder import REMOVED_STEP_MESSAGE, STOPPED_BEFORE_START
from src.security import secure_store, win_acl
from src.ui.web.workspace.handlers import macros, wire_macros
from src.ui.web.workspace.kit import bindings, routes
from src.ui.web.workspace.kit.registry import Access
from tests.test_macro_catalog import macro
from tests.test_stop_before_the_body import Body
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import bootstrap
from tests.workspace.test_wire_terminal import UNCLASSIFIED, Desk

VALUE = "correct horse battery"


class Player(Desk):
    def begin(self, folder):
        self.start("/work/operate/macros")
        self.folder = folder
        self.bench = self.tab()
        self.history = self.tab("history")

    def tab(self, pane=""):
        found = Bench(self.client, "macros")
        if pane:
            found.boot = bootstrap(self.client, "/work/operate/macros?pane=" + pane)[1]
            found.document = found.boot["documentId"]
        return found

    def put(self, *commands, stem="mine", delays=(), **fields):
        body = macro(fields.pop("name", "Mine"), commands, **fields)
        for step, delay in zip(body["steps"], delays):
            step["delay_ms"] = delay
        (self.folder / f"{stem}.json").write_text(
            json.dumps({**body, "created_at": "2026-01-02T00:00:00+00:00"}), encoding="utf-8")
        return self.choice(stem)

    def choice(self, stem="mine"):
        listed = self.bench.send("macros.list").result["playable"]
        return next(item for item in listed if item["id"] == f"plain:{stem}")

    def ask(self, command_id, chosen, port="COM7", speed=1, inputs="", **options):
        return self.bench.send(command_id, id=chosen["id"], revision=chosen["revision"], port=port,
                               speed=speed, inputs=inputs, **options)

    def read(self, chosen, **fields):
        reply = self.ask("macros.reading", chosen, **fields)
        assert reply.state == "done", reply
        return reply.result

    def runs(self):
        reply = self.history.send("macros.runs")
        assert reply.state == "done", reply
        return reply

    def until(self, check, seconds=5):
        limit = time.monotonic() + seconds
        while not (found := check()):
            assert time.monotonic() < limit, self.runs().result
            time.sleep(0.02)
        return found

    def ended(self):
        return self.until(lambda: (row := self.runs().result["runs"][0])["state"] not in (
            "Playing", "Stopping") and row)


@contextmanager
def two_boards(changes, root):
    changes.setenv("CC_DATA_DIR", str(root))
    changes.setattr(secure_store, "enabled", lambda: False)
    changes.setattr(win_acl, "secure_dir",
                    lambda *args, **kwargs: win_acl.Protection("", True, False))
    apps = []
    rig = Player(changes, apps)
    rig.com7 = rig.board("COM7")
    rig.com8 = rig.board("COM8")
    rig.begin(root / "macros")
    try:
        yield rig
    finally:
        rig.hub.close()
        for app in apps:
            app.extensions["cc_begin_close"]()
        for app in apps:
            app.extensions["cc_finish_close"]()


@pytest.fixture
def play(tmp_path, monkeypatch, safety_settings):  # noqa: F811
    with two_boards(monkeypatch, tmp_path) as rig:
        rig.settings = safety_settings
        yield rig


def test_each_level_has_its_own_command_and_the_dangerous_ones_ask():
    live = {item["id"]: item for item in bindings.catalogue(routes.ROOT).registry.snapshot(
        Access("operator", "browser", {}))["commands"]}
    said = {name: (live[name]["dangerClass"], live[name]["qualifiers"], live[name]["confirmation"])
            for name in ("macros.reading", *wire_macros.IDS.values(), "macros.record", "macros.keep",
                         "macros.stop", "macros.runs")}
    assert said == {
        "macros.reading": (["READ"], [], "none"), "macros.play": (["READ"], [], "none"),
        "macros.playLab": (["TX"], ["lab-only"], "required"),
        "macros.playIllegal": (["TX"], ["illegal-tx"], "required"),
        "macros.playChange": (["WRITES"], [], "required"),
        "macros.record": (["WRITES"], [], "required"), "macros.keep": (["STOP"], [], "none"),
        "macros.stop": (["STOP"], [], "none"), "macros.runs": (["READ"], [], "none")}
    # The toolbar's Stop presses the first Run command of the page whose label starts with Stop.
    assert [name for name, item in live.items() if item["page"] == "macros"
            and item["menuPath"][0] == "Run" and item["label"].startswith("Stop")] == ["macros.stop"]


@pytest.mark.parametrize("commands,inputs,wanted,levels", [
    (("scanap",), "", "macros.play", [["READ"]]),
    (("attack -t deauth",), "", "macros.playLab", [["TX", "lab-only"]]),
    (("scanap", "settings -r"), "", "macros.playChange", [["READ"], ["WRITES"]]),
    (("settings -r", "attack -t deauth"), "", "macros.playLab", [["WRITES"], ["TX", "lab-only"]]),
    (("scanap", "jam all"), "", "macros.playIllegal", [["READ"], ["TX", "illegal-tx"]]),
    (("{{CMD}}",), "CMD=attack -t deauth", "macros.playLab", [["TX", "lab-only"]]),
    (("{{CMD}}",), "CMD=scanap", "macros.play", [["READ"]]),
])
def test_a_reading_judges_every_step_as_it_will_be_sent(play, commands, inputs, wanted, levels):
    chosen = play.put(*commands)
    reading = play.read(chosen, inputs=inputs)
    assert reading["send"]["id"] == wanted and reading["missing"] == []
    assert [step["level"] for step in reading["steps"]] == levels
    assert [step["shown"] for step in reading["steps"]] == list(commands)
    assert [step["n"] for step in reading["steps"]] == list(range(1, len(commands) + 1))
    assert play.com7.wire == play.com8.wire == []


@pytest.mark.parametrize("fields", [{"name": "[TEMPLATE] x"}, {"protocol": "marauder-attack"}])
def test_a_macro_that_calls_itself_an_attack_is_played_as_one(play, fields):
    if "protocol" in fields:
        fields = {"device_protocol": fields["protocol"]}
    body = macro("Mine", ("scanap",)) | fields
    (play.folder / "mine.json").write_text(json.dumps(
        {**body, "created_at": "2026-01-02T00:00:00+00:00"}), encoding="utf-8")
    reading = play.read(play.choice())
    assert reading["send"]["id"] == "macros.playLab"
    assert reading["steps"][0]["level"] == ["READ"]


def test_a_macro_that_changes_the_board_asks_first_and_then_goes(play):
    chosen = play.put("scanap", "settings -r")
    refused = play.ask("macros.playChange", chosen, confirm=False)
    assert refused.status == 428 and play.com7.wire == []
    assert "Plays “Mine” on COM7 at 1 times the recorded speed." in refused.review
    assert "1. scanap · READ" in refused.review and "2. settings -r · WRITES" in refused.review
    started = play.ask("macros.playChange", chosen)
    assert started.state == "done" and started.result == {
        "kind": "macroStarted", "port": "COM7", "name": "Mine", "steps": 2}
    play.ended()
    assert play.com7.wire == ["scanap\n", "settings -r\n"]


def test_a_play_under_another_command_than_the_readings_sends_nothing(play):
    chosen = play.put("attack -t deauth")
    for wrong in ("macros.play", "macros.playChange", "macros.playIllegal"):
        reply = play.ask(wrong, chosen)
        assert (reply.state, reply.status, reply.reason) == ("refused", 403, UNCLASSIFIED), wrong
    assert play.com7.wire == [] and play.runs().result["runs"] == []
    sent = play.ask("macros.playLab", chosen)
    assert sent.state == "done", sent
    assert "Transmit a signal." in sent.review
    play.ended()
    assert play.com7.wire == ["attack -t deauth\n"]
    assert play.audit.actions().count("macro_run") == 1


def test_with_the_warnings_off_the_steps_still_carry_their_class(play):
    play.settings(confirm=False, suppress=True)
    chosen = play.put("attack -t deauth")
    reading = play.read(chosen)
    assert reading["steps"][0]["level"] == ["TX", "lab-only"]
    reply = play.ask("macros.playLab", chosen, confirm=False)
    assert reply.status == 428 and play.com7.wire == []
    assert play.ask("macros.playLab", chosen).state == "done"
    play.ended()


def test_a_macro_changed_after_the_check_is_not_played(play):
    chosen = play.put("scanap")
    play.put("attack -t deauth")
    for name in ("macros.reading", "macros.play", "macros.playLab"):
        reply = play.ask(name, chosen)
        assert (reply.state, reply.reason) == ("refused", wire_macros.STALE), name
    assert play.com7.wire == []


def test_a_board_that_came_back_after_the_review_gets_nothing(play):
    chosen = play.put("attack -t deauth")
    snapshot = play.bench.snapshot()
    body = dict(id="macros.playLab", registryRevision=snapshot["revision"],
                documentId=play.bench.document, revision=play.bench.boot["revision"],
                request=dict(id=chosen["id"], revision=chosen["revision"], port="COM7", speed=1,
                             inputs=""))
    headers = {"X-CSRF-Token": play.bench.csrf}
    review = play.client.post("/api/work/invoke", json=body, headers=headers)
    later = play.relink("COM7")
    reply = play.client.post("/api/work/invoke", json=body, headers=headers | {
        "X-Workspace-Decision": review.json["decision"], "X-Workspace-Confirm": "true"})
    assert reply.status_code in {403, 409} and reply.json["refused"] is True
    assert play.com7.wire == later.wire == []


def as_the_older_route_starts(play, change):
    """Run *change* once this page's own checks are done and before the older route's begin."""
    route = play.app.view_functions["api_macros_run"]

    def late(**given):
        change()
        return route(**given)
    return patch.dict(play.app.view_functions, api_macros_run=late)


@pytest.mark.parametrize("change,words", [
    (lambda play: play.relink("COM7"), wire_macros.MOVED),
    (lambda play: play.put("attack -t beacon -l"), wire_macros.STALE)])
@pytest.mark.parametrize("when", ["accepted", "handed over"])
def test_a_yes_covers_only_the_macro_and_the_connection_it_was_given_for(
        play, change, words, when):
    chosen = play.put("attack -t deauth")
    if when == "accepted":
        play.between_confirmation_and_send(lambda: change(play))
        reply = play.ask("macros.playLab", chosen)
    else:
        with as_the_older_route_starts(play, lambda: change(play)):
            reply = play.ask("macros.playLab", chosen)
    assert (reply.state, reply.reason) == ("refused", words)
    assert play.com7.wire == play.conns["COM7"].wire == []
    assert play.runs().result["runs"] == []


def test_a_harmless_macro_changed_as_it_is_handed_over_is_not_played(play):
    play.settings(confirm=False, suppress=True)
    chosen = play.put("scanap")
    with as_the_older_route_starts(play, lambda: play.put("attack -t deauth")):
        reply = play.ask("macros.play", chosen)
    assert (reply.state, reply.reason) == ("refused", wire_macros.STALE)
    assert play.com7.wire == []


def test_a_step_read_as_worse_after_the_yes_is_not_played(play):
    worse = {"danger": "illegal-tx", "asks": True}
    chosen = play.put("attack -t deauth")
    play.between_confirmation_and_send(lambda: play.app.extensions.update(
        cc_command_reading=lambda *args, **kwargs: worse))
    reply = play.ask("macros.playLab", chosen)
    assert (reply.state, reply.reason) == ("refused", UNCLASSIFIED)
    assert play.com7.wire == []


def press_elsewhere(play, how):
    """Press a stop as another request, so not on the thread of the one it overtakes."""
    replies = []
    stop = threading.Thread(target=lambda: replies.append(play.history.send(how)))
    stop.start()
    stop.join(5)
    return replies[0]


@pytest.mark.parametrize("how", ["stop-all", "macros.stop"])
def test_a_stop_that_comes_before_the_play_is_looked_at_counts(play, how):
    chosen = play.put("scanap")
    limited, pressed = play.field.limited, []

    def first_look():
        if not pressed:
            pressed.append(None)
            pressed[0] = press_elsewhere(play, how)
        return limited()

    with patch.object(play.field, "limited", first_look):
        reply = play.ask("macros.play", chosen)
    assert pressed[0].status == 200
    assert (reply.state, reply.reason) == ("refused", STOPPED_BEFORE_START)
    assert "scanap\n" not in play.com7.wire


def test_a_stop_pressed_while_the_body_of_the_play_arrives_counts(play):
    chosen = play.put("scanap")
    post, pressed = play.client.post, []

    def slowly(path, *, json, headers):
        once.stop()
        data = dumps(json).encode()
        body = Body(data, lambda: pressed.append(press_elsewhere(play, "macros.stop")))
        return post(path, data=data, content_type="application/json", headers=headers,
                    environ_overrides={"wsgi.input": body})

    once = patch.object(play.client, "post", slowly)
    once.start()
    reply = play.ask("macros.play", chosen)
    assert pressed[0].status == 200
    assert (reply.status, reply.state, reply.reason) == (409, "refused", STOPPED_BEFORE_START)
    assert play.com7.wire == []
    assert play.runs().result["runs"] == []


def test_a_play_whose_stop_was_not_counted_on_arrival_is_refused(play):
    chosen = play.put("scanap")
    with patch.dict(play.app.extensions, cc_macros=object()):
        assert play.ask("macros.reading", chosen).state == "done"
        reply = play.ask("macros.play", chosen)
    assert (reply.status, reply.state, reply.reason) == (
        409, "refused", wire_macros.NOT_ADMITTED)
    assert play.com7.wire == []


@pytest.mark.parametrize("how", ["stop-all", "macros.stop"])
def test_a_stop_that_overtakes_the_confirmed_play_keeps_it_from_starting(play, how):
    chosen = play.put("attack -t deauth")
    play.between_confirmation_and_send(lambda: pressed.append(press_elsewhere(play, how)))
    pressed = []
    reply = play.ask("macros.playLab", chosen)
    assert pressed[0].status == 200
    assert (reply.state, reply.reason) == ("refused", STOPPED_BEFORE_START)
    assert not any("deauth" in line for line in play.com7.wire)
    assert play.runs().result["runs"] == []


def test_a_missing_value_is_named_and_nothing_plays(play):
    chosen = play.put("join -a 0 -p {{PASSWORD}}", "select -a {{INDEX}}")
    reading = play.read(chosen, inputs="INDEX=2")
    assert reading["missing"] == ["PASSWORD"] and reading["send"] is None
    reply = play.ask("macros.playChange", chosen, inputs="INDEX=2")
    assert reply.state == "refused" and "needs a value for PASSWORD" in reply.reason
    assert play.com7.wire == []


@pytest.mark.parametrize("inputs,line", [
    (f"A={VALUE}\n{VALUE}", 2), (f"={VALUE}", 1), (f"A={VALUE}\nA={VALUE}", 2)])
def test_an_input_that_cannot_be_read_is_named_by_its_line_only(play, inputs, line):
    reply = play.ask("macros.reading", play.put("select -a {{A}}"), inputs=inputs)
    assert reply.state == "refused" and f"Input {line} " in reply.reason
    assert VALUE not in reply.reason


def test_a_value_may_hold_an_equals_sign(play):
    chosen = play.put("ssid -a -n {{NAME}}")
    play.ask(play.read(chosen, inputs="NAME=a=b")["send"]["id"], chosen, inputs="NAME=a=b")
    play.ended()
    assert play.com7.wire == ["ssid -a -n a=b\n"]


def test_a_step_that_lost_its_password_is_refused_as_the_older_page_does(play):
    reply = play.ask("macros.reading", play.put("join -a 0 -p [removed]"))
    assert (reply.state, reply.reason) == ("refused", REMOVED_STEP_MESSAGE)


def test_a_speed_the_older_page_does_not_offer_is_refused_in_its_words(play):
    reply = play.ask("macros.play", play.put("scanap"), speed=3)
    assert reply.state == "refused" and reply.reason == "Choose a supported playback speed."
    assert play.com7.wire == []


def test_a_second_macro_on_a_busy_board_is_refused_and_another_board_plays(play):
    long = play.put("scanap", "info", delays=(0, 60000), stem="long", name="Long")
    short = play.put("scanap", stem="short", name="Short")
    assert play.ask("macros.play", long).state == "done"
    second = play.ask("macros.play", short)
    assert second.state == "refused" and "still playing" in second.reason
    assert play.ask("macros.play", short, port="COM8").state == "done"
    rows = play.until(lambda: len(play.runs().result["runs"]) == 2 and play.runs().result["runs"])
    assert {row["macro"]: row["board"] for row in rows} == {"Long": "COM7", "Short": "COM8"}
    play.bench.send("macros.stop")
    play.until(lambda: all(row["state"] != "Playing" and row["state"] != "Stopping"
                           for row in play.runs().result["runs"]))


@pytest.mark.parametrize("how", ["stop-all", "macros.stop"])
def test_a_stop_ends_the_run_sends_its_stop_step_and_the_runs_say_so(play, how):
    chosen = play.put("scanap", "info", "stopscan", delays=(0, 60000, 0), name="Long")
    assert play.ask("macros.play", chosen).state == "done"
    play.until(lambda: play.com7.wire == ["scanap\n"])
    playing = play.runs()
    assert playing.again == 1
    (row,) = playing.result["runs"]
    assert (row["macro"], row["board"], row["state"]) == ("Long", "COM7", "Playing")
    began = time.monotonic()
    stopped = play.bench.send(how)
    assert stopped.status == 200, stopped
    if how == "macros.stop":
        assert stopped.result["said"].startswith("Every macro that plays was asked to stop.")
    row = play.ended()
    assert time.monotonic() - began < 5
    assert row["state"] == "Ended early" and "Stopped" in row["ending"]
    assert (row["sent"], row["unsent"]) == ("1 and 3 of 3", "2")
    assert "stopscan\n" in play.com7.wire and "info\n" not in play.com7.wire
    assert play.runs().again is None


def test_stop_with_nothing_playing_says_so(play):
    reply = play.bench.send("macros.stop")
    assert reply.state == "done" and reply.result == {"said": "No macro was playing."}


def test_a_stop_all_that_comes_while_the_macro_is_read_keeps_it_from_starting(play):
    chosen = play.put("scanap")
    real = macros._macro

    def late(entry):
        play.app.extensions["cc_macros"].stop_playback()
        return real(entry)

    with patch.object(wire_macros, "_macro", late):
        reply = play.ask("macros.play", chosen)
    assert (reply.state, reply.reason) == ("refused", STOPPED_BEFORE_START)
    assert play.com7.wire == []


def test_an_answer_that_is_no_refusal_is_unknown_and_points_to_the_runs(play):
    chosen = play.put("scanap")

    def broken(**_given):
        return "gone", 502

    with patch.dict(play.app.view_functions, api_macros_run=broken):
        reply = play.ask("macros.play", chosen)
    assert reply.state == "unknown" and reply.reason == wire_macros.UNKNOWN


def test_a_recording_becomes_the_editors_draft(play):
    refused = play.bench.send("macros.keep")
    assert refused.state == "refused" and refused.reason == "No recording is running."
    started = play.bench.send("macros.record", port="COM7")
    assert started.state == "done", started
    assert "Every line sent to it from any page becomes a step" in started.review
    assert "COM7" in started.review
    assert play.bench.send("macros.list").result["recording"] == "COM7, 0 steps so far."
    again = play.bench.send("macros.record", port="COM8")
    assert again.state == "refused"
    assert again.reason == "A recording is already running. Stop it first."
    for port, line in (("COM7", "scanap"), ("COM8", "info"), ("COM7", "stopscan")):
        assert play.bench.send("terminal.line", port=port, command=line).state == "done"
    kept = play.bench.send("macros.keep")
    draft = kept.result["macro"]
    assert [step["command"] for step in draft["steps"]] == ["scanap", "stopscan"]
    assert (draft["entry"], draft["revision"], draft["reading"]) == (None, None, False)
    assert draft["notes"] == ["This recording is not saved yet."]
    assert play.audit.actions().count("macro_record_start") == 1
    assert play.bench.send("macros.list").result["recording"] is None


def test_the_history_pane_does_not_take_a_recording_it_cannot_show(play):
    play.bench.send("macros.record", port="COM7")
    reply = play.history.send("macros.keep")
    assert reply.state == "refused" and "Open Macros" in reply.reason
    assert play.bench.send("macros.list").result["recording"] is not None
    assert play.bench.send("macros.keep").state == "done"


def test_a_step_that_may_have_gone_is_not_called_unsent_and_shows_no_value(play):
    chosen = play.put("ssid -a -n {{NAME}}", "scanap")

    def cut(text):
        raise OSError("link dropped")

    play.com7.write = cut
    assert play.ask("macros.play", chosen, inputs=f"NAME={VALUE}").state == "done"
    row = play.ended()
    assert row["state"] == "Ended early" and "Step 1 of 2 may have reached the board." in row["ending"]
    assert (row["sent"], row["unsent"]) == ("", "2")
    assert VALUE not in json.dumps(row)


def test_nothing_the_app_says_or_keeps_holds_a_value(play, caplog):
    caplog.set_level(logging.DEBUG)
    chosen = play.put("attack -t {{KIND}}", "ssid -a -n {{NAME}}", "select -a {{INDEX}}")
    inputs = f"KIND=deauth\nNAME={VALUE}\nINDEX=77123"
    said = []

    def keep(reply):
        said.append(json.dumps([reply.result, reply.review, reply.reason], ensure_ascii=False))
        return reply

    reading = keep(play.ask("macros.reading", chosen, inputs=inputs))
    keep(play.ask("macros.play", chosen, inputs=inputs))
    keep(play.ask(reading.result["send"]["id"], chosen, inputs=inputs, speed=3))
    assert keep(play.ask(reading.result["send"]["id"], chosen, inputs=inputs)).state == "done"
    play.ended()
    said.append(json.dumps(play.runs().result, ensure_ascii=False))

    def broken(*args, **kwargs):
        raise RuntimeError(kwargs.get("body") or args)

    with patch.object(wire_macros, "fixed_view", broken):
        assert keep(play.ask(reading.result["send"]["id"], chosen, inputs=inputs)).state == "unknown"
    assert play.com7.wire[1] == f"ssid -a -n {VALUE}\n"
    own = [record.getMessage() + (record.exc_text or "") for record in caplog.records]
    kept = json.dumps(play.audit.records, default=str)
    for text in (*said, *own, kept):
        assert VALUE not in text and "77123" not in text, text
