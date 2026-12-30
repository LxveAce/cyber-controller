"""Operate > Rules lists, adds, enables, disables and removes the auto-routing rules."""

from contextlib import contextmanager, nullcontext
from unittest.mock import patch

import pytest

from src.core import safety
from src.core.cross_comm import RoutingRule
from src.models.target import TargetType
from src.ui.web import gate_api
from src.ui.web.workspace.handlers import rules
from src.ui.web.workspace.handlers.wire_broadcast_send import CHANGED_READING
from tests.test_web_send_gate import _creds  # noqa: F401
from tests.test_web_target_actions import safety_settings  # noqa: F401
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.rules_shell import RuleBoards
from tests.workspace.test_dispatch import while_settings_are_held

COMMANDS = ["rules.add", "rules.allOff", "rules.enable", "rules.enableIllegal",
            "rules.enableLab", "rules.list", "rules.off", "rules.remove"]
PASSWORD = "hunter2secret"
JOIN = f"join -a {{ssid}} -p {PASSWORD}"
DEAUTH = "attack -t deauth"


@contextmanager
def opened(monkeypatch, *, engine=True):
    apps = []
    rig = RuleBoards(monkeypatch, apps)
    rig.engine_present = engine
    try:
        rig.board("COM7")
        rig.start()
        yield rig
    finally:
        if rig.hub is not None:
            rig.hub.close()
        for app in apps:
            app.extensions["cc_begin_close"]()
            app.extensions["cc_finish_close"]()


@pytest.fixture
def rig(monkeypatch, safety_settings):  # noqa: F811
    with opened(monkeypatch) as rig:
        yield rig


def desk(rig):
    return Bench(rig.client, "rules")


@contextmanager
def viewer(rig):
    with patch.dict(rig.client.environ_base, HTTP_X_FORWARDED_FOR="192.0.2.1"):
        yield desk(rig)


def older_add(rig, command, name="r", **extra):
    reply = rig.older("", name=name, command_template=command, device_port="COM7",
                      **{"cooldown": 0, "consent": True, **extra})
    assert reply.status_code == 201, reply.json


def add(page, sends, name="r", **fields):
    return page.send("rules.add", port="COM7", name=name, sends=sends, **{"wait": 0, **fields})


def rows(page):
    reply = page.send("rules.list")
    assert reply.state == "done", reply
    return {row["name"]: row for row in reply.result["rules"]}


def wire(rig):
    return [line.strip() for line in rig.conns["COM7"].wire]


def router(rig):
    return rig.hub.router


def test_the_page_is_built_and_no_command_wants_a_handler(rig):
    page = desk(rig)
    assert "rules" not in page.boot["legacyPages"] and "rules" not in page.boot["disconnected"]
    snapshot = page.snapshot()
    listed = {item["id"]: item for item in snapshot["commands"] if item["page"] == "rules"}
    assert sorted(listed) == COMMANDS and not listed.keys() & snapshot["disabled"].keys()
    assert listed["rules.off"]["dangerClass"] == listed["rules.allOff"]["dangerClass"] == ["STOP"]


def test_the_list_masks_a_password_and_shows_the_wait(rig):
    older_add(rig, JOIN, cooldown=45)
    reply = desk(rig).send("rules.list")
    (row,) = reply.result["rules"]
    assert row["wait"] == 45 and "[removed]" in row["sends"]
    assert row["reads"] == safety.CHANGE_WORDS["join"]
    assert row["state"] == "On" and row["to"] == "COM7" and row["when"] == "Any target"
    assert row["enable"] is None and row["disable"] and row["remove"]
    assert PASSWORD not in str(reply)
    assert reply.again == 5 and reply.result["says"].startswith("1 rule, 1 on. ")
    with viewer(rig) as other:
        assert other.boot["role"] == "viewer"
        (seen,) = other.send("rules.list").result["rules"]
        assert seen["sends"] == row["sends"]
        assert seen["enable"] is seen["remove"] is None
        for name in ("rules.enable", "rules.remove"):
            assert other.send(name, rule=row["id"]).status == 403
        assert add(other, "scanap", name="s").status == 403
        (rule,) = router(rig).list_rules()
        assert rule.enabled
        assert other.send(seen["disable"]).result == {"says": "“r” is off."}
        assert not rule.enabled and rows(other)["r"]["disable"] is None


def test_a_rule_for_a_port_with_no_board_says_so(rig):
    reply = rig.older("", name="far", command_template="scanap", device_port="COM9",
                      target_type="ap", ssid_pattern="lab", min_rssi=-60)
    assert reply.status_code == 201
    row = rows(desk(rig))["far"]
    assert row["to"] == "COM9. No board is connected there."
    assert row["when"] == "AP, name contains “lab”, -60 dBm or stronger"


def test_an_app_without_the_engine_says_so(monkeypatch, safety_settings):  # noqa: F811
    with opened(monkeypatch, engine=False) as rig:
        page = desk(rig)
        for reply in (page.send("rules.list"), add(page, "scanap"), page.send("rules.allOff")):
            assert (reply.state, reply.code) == ("refused", "unavailable")
            assert reply.reason == "The rule engine is unavailable."


def test_a_safe_rule_is_on_after_its_review_and_says_what_it_sent(rig):
    page = desk(rig)
    asked = page.send("rules.add", confirm=False, port="COM7", name="r", sends="scanap")
    assert asked.status == 428 and router(rig).list_rules() == []
    assert "Sends to COM7 (marauder)." in asked.review
    assert "It waits 30 s before the same target again." in asked.review
    assert "It is on as soon as it is added." in asked.review

    done = page.send("rules.add", port="COM7", name="r", sends="scanap", kind="ap",
                     contains="lab", weakest=-70, wait=0)
    assert done.result == {"says": "Rule added. It is on."}
    (rule,) = router(rig).list_rules()
    assert (rule.target_type, rule.ssid_pattern, rule.min_rssi, rule.cooldown) == (
        TargetType.AP, "lab", -70, 0)
    assert rows(page)["r"]["last"] == ""
    rig.see()
    assert wire(rig) == ["scanap"]
    assert rows(page)["r"]["last"].startswith("Sent. 20")


def test_an_empty_choice_takes_the_engines_own_defaults(rig):
    page = desk(rig)
    assert page.send("rules.add", port="COM7", name="r", sends="scanap").state == "done"
    (rule,) = router(rig).list_rules()
    assert rule == RoutingRule("r", device_port="COM7", command_template="scanap")


def test_with_the_warnings_off_nothing_is_asked(rig, safety_settings):  # noqa: F811
    safety_settings(confirm=False)
    page = desk(rig)
    assert add(page, "scanap").state == "done"
    assert add(page, DEAUTH, name="d").result["says"] == "Rule added. It is off. Enable arms it."
    offer = rows(page)["d"]["enable"]
    assert page.send(offer).state == "done"
    actions = rig.audit.actions()
    assert actions.count("workspace_unasked") == 3 and "workspace_review" not in actions
    assert rows(page)["d"]["state"] == "Armed"


def test_a_line_that_changes_the_board_is_named_before_the_rule_is_on(rig):
    asked = desk(rig).send("rules.add", confirm=False, port="COM7", name="r", sends="settings -r")
    assert "This line resets the board's saved settings." in asked.review
    assert "It is on as soon as it is added." in asked.review


def test_a_dangerous_rule_is_added_off_and_armed_under_its_own_label(rig):
    page = desk(rig)
    done = add(page, DEAUTH)
    assert "This line reads as: Lab only." in done.review
    assert "It is added off. Enable arms it." in done.review
    assert done.result["says"] == "Rule added. It is off. Enable arms it."
    rig.see()
    assert wire(rig) == []
    row = rows(page)["r"]
    assert (row["state"], row["reads"]) == ("Off", "Lab only")
    assert row["enable"]["grade"] == safety.device_danger(DEAUTH, rig.dm.get_device("COM7"))
    assert row["enable"]["$offer"] == "rules.enableLab"

    for wrong in ("rules.enable", "rules.enableIllegal"):
        refused = page.send(wrong, rule=row["id"])
        assert (refused.state, refused.code) == ("refused", "regraded")
    assert not router(rig).list_rules()[0].enabled

    before = rig.audit.actions().count("rule_toggle")
    with patch.object(rig.sio, "emit", wraps=rig.sio.emit) as emit:
        armed = page.send(row["enable"])
        assert [call.args[0] for call in emit.call_args_list].count("safety_changed") == 1
    assert f"“r” sends: {DEAUTH}" in armed.review and "To COM7 (marauder)." in armed.review
    assert "Any target. It waits 0 s" in armed.review
    assert armed.result == {"says": "“r” is armed."}
    (rule,) = router(rig).list_rules()
    assert rule.enabled and rule.confirmed
    assert rig.audit.actions().count("rule_toggle") == before + 1
    assert rig.client.get("/api/safety-state").json["armed_rules"] == ["r"]
    assert rows(page)["r"]["state"] == "Armed"
    rig.see(mac="AA:BB:CC:DD:EE:01")
    assert wire(rig) == [DEAUTH]


@contextmanager
def between(rig, change, looks):
    """Run *change* after the review was asked for: before the confirmation is looked at, or
    between its two *looks*."""
    audit, starting, done = rig.field.audit, rig.field.starting, []

    def once():
        if not done:
            done.append(True)
            change()

    def hooked(action, **details):
        audit(action, **details)
        if looks == 1 and action == "workspace_review":
            once()

    @contextmanager
    def admitted():
        with starting() as ready:
            yield ready
        if looks == 2:
            once()

    with patch.object(rig.field, "audit", hooked), patch.object(rig.field, "starting", admitted):
        yield
    assert done


@pytest.mark.parametrize("looks, status, words", [
    (1, 403, "Decision expired or changed."), (2, 409, "The selection changed.")])
def test_an_enable_is_bound_to_the_rule_and_the_board_it_reviewed(rig, looks, status, words):
    page = desk(rig)
    older_add(rig, DEAUTH)
    offer = rows(page)["r"]["enable"]

    def another_rule():
        assert rig.older("/remove", name="r").status_code == 200
        older_add(rig, "attack -t probe")

    def another_connection():
        rig.relink("COM7")

    for change in (another_rule, another_connection):
        with between(rig, change, looks):
            refused = page.send(offer)
        assert (refused.state, refused.status, refused.reason) == ("refused", status, words)
        assert not any(rule.enabled for rule in router(rig).list_rules())
    # The board was put back, so nothing stands between a new review and the rule.
    assert page.send(offer).state == "done"


def test_a_line_the_route_reads_as_worse_is_not_enabled(rig):
    page = desk(rig)
    older_add(rig, "scanap")
    assert rig.older("/toggle", name="r", enabled=False).status_code == 200
    offer = rows(page)["r"]["enable"]
    judged, route = safety.device_danger, []

    def worse(command, device):
        return safety.LAB_ONLY if route else judged(command, device)

    toggle = rules._toggle

    def by_now_worse(*args, **kwargs):
        route.append(True)
        return toggle(*args, **kwargs)

    with patch.object(safety, "device_danger", worse), patch.object(rules, "_toggle", by_now_worse):
        refused = page.send(offer)
    assert (refused.state, refused.reason) == ("refused", CHANGED_READING)
    assert not router(rig).list_rules()[0].enabled


def test_disable_is_not_reviewed_and_turn_all_off_counts(rig):
    page = desk(rig)
    older_add(rig, "scanap")
    older_add(rig, "scanall", name="s")
    row = rows(page)["r"]
    # A review of another command stands open meanwhile.
    assert page.send(row["remove"], confirm=False).status == 428
    off = page.send(row["disable"])
    assert (off.state, off.review, off.result) == ("done", "", {"says": "“r” is off."})
    rig.see()
    assert wire(rig) == ["scanall"]
    assert rig.older("/toggle", name="r", enabled=True).status_code == 200
    assert page.send("rules.allOff").result == {"says": "2 rules turned off.", "unsure": []}
    assert not any(rule.enabled for rule in router(rig).list_rules())
    assert page.send("rules.allOff").result == {"says": "No rule was on.", "unsure": []}
    assert page.send("rules.off", rule="0" * 64).result == {"says": "That rule is gone."}


def test_neither_stop_waits_for_the_saved_settings(rig):
    page = desk(rig)
    for name in ("a", "b", "c"):
        older_add(rig, "scanap", name=name)
    for stop, request, left in (("rules.off", {"rule": rules._key("a")}, ["b", "c"]),
                                ("rules.allOff", {}, [])):
        event = dict(id=stop, documentId=page.document, revision=page.boot["revision"],
                     registryRevision=page.snapshot()["revision"], request=request)
        reply = while_settings_are_held(
            lambda: rig.client.post(INVOKE, json=event, headers=rig.headers))
        assert reply.status_code == 200, reply.json
        assert [rule.name for rule in router(rig).list_rules() if rule.enabled] == left


def test_turn_all_off_goes_on_past_a_rule_that_fails(rig):
    page = desk(rig)
    for name in ("a", "b", "c"):
        older_add(rig, "scanap", name=name)
    toggle = rules._toggle

    def fails(name, enabled, **consent):
        if name == "a":
            raise OSError(PASSWORD)
        return toggle(name, enabled, **consent)

    with patch.object(rules, "_toggle", fails):
        reply = page.send("rules.allOff")
    assert reply.result == {"says": "2 rules turned off.",
                            "unsure": ["“a”: It may still be on. Refresh to see."]}
    assert [rule.name for rule in router(rig).list_rules() if rule.enabled] == ["a"]


def test_remove_names_the_rule_and_keeps_its_records(rig):
    page = desk(rig)
    older_add(rig, "scanap")
    rig.see()
    done = page.send(rows(page)["r"]["remove"])
    assert "Removes “r”. Its state is: On." in done.review
    assert done.result == {"says": "“r” is removed."}
    assert rows(page) == {} and router(rig).list_rules() == []
    assert [record["rule"] for record in rig.client.get("/api/event-log").json["records"]
            if record["topic"] == "route.fired"] == ["r"]
    gone = page.send("rules.remove", rule=rules._key("r"))
    assert (gone.state, gone.reason) == ("refused", "That rule is gone.")


def test_a_name_that_is_there_is_refused_at_the_name(rig):
    page = desk(rig)
    older_add(rig, "scanall")
    for name in ("r", " r "):
        refused = add(page, "scanap", name=name)
        assert (refused.state, refused.field, refused.review) == ("refused", "name", "")
    assert add(page, "scanap", name="  ").field == "name"
    assert add(page, "scanap", name="two\nlines").field == "name"
    assert add(page, "  ", name="s").field == "sends"
    assert [rule.command_template for rule in router(rig).list_rules()] == ["scanall"]


@pytest.mark.parametrize("enabled, confirmed, danger, asks, state", [
    (False, True, safety.LAB_ONLY, True, "Off"),
    (True, False, "", False, "On"),
    (True, True, safety.LAB_ONLY, True, "Armed"),
    (True, False, safety.ILLEGAL_TX, False, "Armed"),
    (True, False, safety.LAB_ONLY, True, "Held"),
])
def test_the_state_of_a_rule(enabled, confirmed, danger, asks, state):
    rule = RoutingRule("r", enabled=enabled, confirmed=confirmed)
    assert rules._state(rule, {"danger": danger, "asks": asks}) == state


def test_a_held_rule_says_the_way_out(rig):
    older_add(rig, DEAUTH)
    router(rig).list_rules()[0].enabled = True
    page = desk(rig)
    row = rows(page)["r"]
    assert (row["state"], row["reads"]) == ("Held", f"Lab only. {rules.HELD}")
    rig.see()
    assert wire(rig) == []
    assert rows(page)["r"]["last"].startswith(
        "Not sent: the command is dangerous and the rule was not armed for it. 20")
    assert page.send(row["disable"]).state == "done"
    assert page.send(rows(page)["r"]["enable"]).state == "done"
    assert rows(page)["r"]["state"] == "Armed"


def test_a_send_that_raised_may_have_gone(rig):
    page = desk(rig)
    older_add(rig, "scanap")
    with patch.object(rig.conns["COM7"], "write", side_effect=OSError("raised")):
        rig.see()
    assert rows(page)["r"]["last"].startswith("May have been sent. 20")


def test_last_is_the_newest_of_a_rules_records(rig):
    page = desk(rig)
    older_add(rig, "scanap")
    raised = patch.object(rig.conns["COM7"], "write", side_effect=OSError("raised"))
    for number, words in enumerate(("Sent. ", "May have been sent. ", "Sent. ")):
        with raised if words.startswith("May") else nullcontext():
            rig.see(mac=f"AA:BB:CC:DD:EE:0{number}")
        assert rows(page)["r"]["last"].startswith(words)


def test_with_the_gate_shut_enable_is_refused_and_disable_goes(rig):
    page = desk(rig)
    older_add(rig, "scanap")
    older_add(rig, "scanall", name="s")
    assert rig.older("/toggle", name="s", enabled=False).status_code == 200
    listed = rows(page)
    shut = gate_api.Shut("locked", "The access gate is locked for 1 minute after wrong answers.", 60)
    refusal = gate_api.refusal

    def shut_since(*args):
        with patch.object(gate_api, "shut", lambda: shut):
            return refusal(*args)

    # The gate shut after the page's role was read, so only the route sees it.
    with patch.object(gate_api, "refusal", shut_since):
        refused = page.send(listed["s"]["enable"])
        assert (refused.state, refused.reason) == ("refused", shut.says())
    with patch.object(gate_api, "shut", lambda: shut):
        page = desk(rig)
        assert page.boot["role"] == "viewer"
        assert page.send(listed["s"]["enable"]).status == 403
        shown = rows(page)
        assert shown["s"]["enable"] is shown["s"]["disable"] is shown["s"]["remove"] is None
        assert shown["r"]["enable"] is shown["r"]["remove"] is None
        assert page.send(shown["r"]["disable"]).result == {"says": "“r” is off."}
    assert not any(rule.enabled for rule in router(rig).list_rules())


def test_a_password_in_a_line_is_said_nowhere(rig, caplog):
    page = desk(rig)
    typed = add(page, JOIN)
    said = [typed.review, typed.result, typed.reason]
    row = rows(page)["r"]
    said.append(add(page, JOIN).reason)
    for name in ("disable", "remove"):
        reply = page.send(row[name], confirm=False)
        said += [reply.review, reply.result, reply.reason]
    enabled = page.send(rows(page)["r"]["enable"])
    said += [enabled.review, enabled.result, rows(page)]
    rig.see()
    said += [rows(page), rig.audit.records, caplog.text]
    assert any("join -a" in line for line in wire(rig))
    for words in said:
        assert PASSWORD not in str(words)
    assert "[removed]" in enabled.review
