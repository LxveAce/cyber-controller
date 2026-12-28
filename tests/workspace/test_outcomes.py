import json
from itertools import count
from types import SimpleNamespace

import pytest
from flask import Flask, request
from werkzeug.exceptions import Conflict, HTTPException

from src.ui.web.workspace.kit import commands, envelope
from tests.workspace.bench import Bench, signed_in, workspace_app


@pytest.fixture
def app():
    with workspace_app() as app:
        yield app


def other_user(app, bench):
    """A client of another signed-in user: the same sign-in state under another name."""
    client = app.test_client()
    with bench.client.session_transaction() as source, client.session_transaction() as session:
        session.update(dict(source), user="someone-else")
    return client


def test_an_act_the_page_did_not_hear_is_listed_for_the_next_page(app):
    first = signed_in(app, "broadcast")
    sent = first.send("specimen.note", note="kept", request_id="note-request-1")
    assert sent.state == "done" and sent.request_id == "note-request-1"
    second = Bench(first.client, "broadcast")
    assert second.document != first.document
    (entry,) = second.unseen()
    assert entry["requestId"] == "note-request-1" and entry["documentId"] == first.document
    assert (entry["id"], entry["label"], entry["lane"], entry["state"], entry["reason"]) == (
        "specimen.note", "Note", "act", "done", None)
    assert entry["started"] <= entry["finished"]
    assert second.acknowledge("note-request-1") == ["note-request-1"]
    assert second.unseen() == [] and second.acknowledge("note-request-1") == []
    outcomes = first.get("/api/work/outcomes").json
    assert outcomes == {"version": 1, "unseen": [], "dropped": 0}


def test_reads_and_acts_refused_before_they_started_are_not_listed(app):
    bench = signed_in(app, "broadcast")
    assert bench.send("specimen.page", start=0).state == "done"
    assert bench.send("specimen.key", runId="r-9999").state == "refused"
    assert bench.send("specimen.note", note="").code == "invalid"
    assert bench.send("specimen.tone", level=1.0, band="lab-only").code == "regraded"
    assert bench.send("specimen.note", note="never", confirm=False).state == "refused"
    assert bench.unseen() == []


def test_an_act_whose_handler_raised_is_unknown(app):
    bench = signed_in(app, "broadcast")
    sent = bench.send("specimen.unsure")
    assert sent.state == "unknown"
    (entry,) = bench.unseen()
    assert entry["requestId"] == sent.request_id and entry["state"] == "unknown"
    assert entry["reason"] == envelope.UNKNOWN


def test_another_user_sees_none_of_it(app):
    bench = signed_in(app, "broadcast")
    sent = bench.send("specimen.stop")
    assert [entry["lane"] for entry in bench.unseen()] == ["stop"]
    stranger = other_user(app, bench)
    assert stranger.get("/api/work/outcomes").json["unseen"] == []
    seen = stranger.post("/api/work/outcomes/seen", json={"requestIds": [sent.request_id]},
                         headers={"X-CSRF-Token": bench.csrf})
    assert seen.json == {"seen": []}
    assert len(bench.unseen()) == 1


def test_one_document_holds_at_most_64_and_counts_what_it_dropped(app):
    bench = signed_in(app, "broadcast")
    sent = [bench.send("specimen.stop", request_id=f"stop-{index:04d}").request_id
            for index in range(envelope.PER_DOCUMENT + 3)]
    outcomes = bench.get("/api/work/outcomes").json
    assert len(outcomes["unseen"]) == envelope.PER_DOCUMENT and outcomes["dropped"] == 3
    assert [entry["requestId"] for entry in outcomes["unseen"]] == sent[3:]


def test_the_seen_list_is_checked(app):
    bench = signed_in(app, "broadcast")
    for body in ({"requestIds": "abc"}, {"requestIds": ["short"]}, {"ids": []},
                 {"requestIds": ["x" * 65]}):
        reply = bench.client.post("/api/work/outcomes/seen", json=body,
                                  headers={"X-CSRF-Token": bench.csrf})
        assert reply.status_code == 400
    assert bench.client.post("/api/work/outcomes/seen", json={"requestIds": []}).status_code \
        in (400, 403)


def test_a_malformed_request_id_is_replaced_never_refused(app):
    bench = signed_in(app, "broadcast")
    for sent in ("short", "has space in it", "x" * 65):
        outcome = bench.send("specimen.page", start=0, request_id=sent)
        assert outcome.state == "done" and outcome.request_id != sent
        assert envelope.REQUEST_ID.fullmatch(outcome.request_id)


def invocation(user, document, id="specimen.note"):
    return SimpleNamespace(user=user, document_id=document,
                           command={"id": id, "label": id, "dangerClass": ["WRITES"],
                                    "confirmation": "required", "outputs": []})


NUMBERS = count()


def record(outcomes, handler, *calls):
    wrapped = outcomes.recording(handler, commands.lane_of)
    app = Flask(__name__)
    results = []
    for user, document in calls:
        number = next(NUMBERS)
        with app.test_request_context(headers={envelope.REQUEST_HEADER: f"request-{number:04d}"}):
            try:
                results.append(wrapped(invocation(user, document)))
            except Exception as error:
                results.append(error)
    return results


def test_only_a_confirmed_release_of_the_requested_run_clears_a_leave_warning():
    outcomes = envelope.Outcomes(lambda: 1.0)
    app = Flask(__name__)
    call = invocation("ace", "doc", "radio.stop")
    call.command["dangerClass"] = ["STOP"]
    call.request = {"runId": "a"}
    for number, reply in enumerate([{"runId": "a", "halted": True},
                                    {"runId": "b", "released": True},
                                    {"runId": "a", "released": True}]):
        handler = outcomes.recording(lambda _: reply, commands.lane_of)
        with app.test_request_context(headers={envelope.REQUEST_HEADER: f"leave-test-{number}"}):
            assert handler(call) == reply
    assert [e.wire().get("released") for e in outcomes.unseen("ace")] == [None, None, True]


def test_the_wrapper_closes_each_way_out_and_keeps_what_the_core_reads():
    outcomes = envelope.Outcomes(lambda: 1.0)

    def refuse(call):
        raise Conflict("Busy.")

    refuse.classify = classify = object()
    wrapped = outcomes.recording(refuse, commands.lane_of)
    assert wrapped.classify is classify and not hasattr(wrapped, "review")
    (error,) = record(outcomes, refuse, ("ace", "doc"))
    assert isinstance(error, Conflict)
    (entry,) = outcomes.unseen("ace")
    assert (entry.state, entry.reason) == ("refused", "Busy.")


def test_a_user_holds_at_most_256_and_seen_entries_go_first():
    outcomes = envelope.Outcomes(lambda: 1.0)
    calls = [("ace", f"doc-{index % 8}") for index in range(envelope.PER_USER)]
    record(outcomes, lambda call: {}, *calls)
    assert len(outcomes.unseen("ace")) == envelope.PER_USER and outcomes.dropped("ace") == 0
    picked = [outcomes.unseen("ace")[index].request_id for index in (5, 9)]
    assert outcomes.acknowledge("ace", picked + ["unknown-id"]) == picked
    record(outcomes, lambda call: {}, *[("ace", "doc-new")] * 2)
    assert outcomes.dropped("ace") == 0
    record(outcomes, lambda call: {}, ("ace", "doc-new"))
    assert outcomes.dropped("ace") == 1 and len(outcomes.unseen("ace")) == envelope.PER_USER
    assert picked[0] not in {entry.request_id for entry in outcomes.unseen("ace")}
    assert outcomes.unseen("other") == () and outcomes.dropped("other") == 0


def test_the_app_as_mounted_records_each_act_under_its_request_id():
    with workspace_app(outcomes=False) as app:
        bench = signed_in(app, "broadcast")
        assert bench.send("specimen.note", note="kept", request_id="mounted-act-1").state == "done"
        (entry,) = Bench(bench.client, "broadcast").unseen()
        assert (entry["requestId"], entry["id"], entry["state"]) == (
            "mounted-act-1", "specimen.note", "done")


DUPLICATE = "This request was already sent. Check its result before you send it again."


def test_a_request_id_sent_again_while_its_act_runs_is_refused():
    outcomes = envelope.Outcomes(lambda: 1.0)
    runs, refusals = [], []

    def again(call):
        runs.append(call)
        try:
            wrapped(call)
        except HTTPException as error:
            refusals.append(error)
        return {}

    wrapped = outcomes.recording(again, commands.lane_of)
    record(outcomes, again, ("ace", "doc"))
    (error,) = refusals
    assert error.code == 409 and error.description == DUPLICATE
    assert len(runs) == 1
    (entry,) = outcomes.unseen("ace")
    assert entry.state == "done"


def test_a_request_id_sent_again_after_its_act_ended_is_refused(app):
    from src.ui.web.workspace.handlers import specimen

    specimen.NOTES.clear()
    bench = signed_in(app, "broadcast")
    assert bench.send("specimen.note", note="once", request_id="same-act-0001").state == "done"
    again = bench.send("specimen.note", note="once", request_id="same-act-0001")
    assert (again.state, again.code, again.reason, again.status) == (
        "refused", "conflict", DUPLICATE, 409)
    assert sum(map(len, specimen.NOTES.values())) == 1
    (entry,) = bench.unseen()
    assert (entry["requestId"], entry["state"]) == ("same-act-0001", "done")
    # A read is not recorded, so its id is never held against it.
    for _ in range(2):
        assert bench.send("specimen.page", start=0, request_id="same-read-01").state == "done"


def test_the_same_request_id_from_another_user_runs_for_each(app):
    bench = signed_in(app, "broadcast")
    stranger = Bench(other_user(app, bench), "broadcast")
    assert bench.send("specimen.stop", request_id="shared-id-0001").state == "done"
    assert stranger.send("specimen.stop", request_id="shared-id-0001").state == "done"
    for who in (bench, stranger):
        (entry,) = who.unseen()
        assert entry["requestId"] == "shared-id-0001"


def test_a_request_id_may_be_used_again_once_its_entry_is_gone(app, monkeypatch):
    monkeypatch.setattr(envelope, "PER_DOCUMENT", 2)
    bench = signed_in(app, "broadcast")
    assert bench.send("specimen.stop", request_id="first-act-01").state == "done"
    assert bench.send("specimen.stop", request_id="first-act-01").reason == DUPLICATE
    assert bench.acknowledge("first-act-01") == ["first-act-01"]
    for name in ("second-act-1", "third-act-01"):
        assert bench.send("specimen.stop", request_id=name).state == "done"
    assert bench.send("specimen.stop", request_id="first-act-01").state == "done"


def act(wrapped, user, sent, document="doc"):
    """One call of *wrapped* in a request of its own carrying the request id *sent*."""
    with Flask(__name__).test_request_context(headers={envelope.REQUEST_HEADER: sent}):
        try:
            return wrapped(invocation(user, document))
        except Exception as error:
            return error


def test_a_running_act_cannot_be_acknowledged():
    outcomes = envelope.Outcomes(lambda: 1.0)
    with Flask(__name__).test_request_context(headers={envelope.REQUEST_HEADER: "held-act-04"}):
        with outcomes.act(invocation("ace", "doc"), "act"):
            assert outcomes.acknowledge("ace", ["held-act-04"]) == []
    (entry,) = outcomes.unseen("ace")
    assert (entry.request_id, entry.state) == ("held-act-04", "done")


def test_a_running_act_is_never_evicted_and_keeps_its_id(monkeypatch):
    monkeypatch.setattr(envelope, "PER_DOCUMENT", 2)
    outcomes = envelope.Outcomes(lambda: 1.0)
    plain = outcomes.recording(lambda call: {}, commands.lane_of)
    held = {}

    def first(call):
        for index in range(4):
            act(plain, "ace", f"other-act-{index}")
        held["states"] = {entry.request_id: entry.state for entry in outcomes.unseen("ace")}
        held["again"] = act(wrapped, "ace", "held-act-01")
        return {}

    wrapped = outcomes.recording(first, commands.lane_of)
    assert act(wrapped, "ace", "held-act-01") == {}
    assert held["states"] == {"held-act-01": "running", "other-act-2": "done",
                              "other-act-3": "done"}
    assert isinstance(held["again"], Conflict) and held["again"].description == DUPLICATE
    states = {entry.request_id: entry.state for entry in outcomes.unseen("ace")}
    # Its own finish made room among the ended entries, so the bound holds once it ends.
    assert states == {"held-act-01": "done", "other-act-3": "done"}
    assert outcomes.dropped("ace") == 3


def test_a_running_id_is_refused_even_once_its_entry_is_gone():
    outcomes = envelope.Outcomes(lambda: 1.0)
    runs, held = [], {}

    def first(call):
        runs.append(call)
        if len(runs) > 1:
            return {}
        outcomes._entries.clear()
        held["again"] = act(wrapped, "ace", "held-act-02")
        return {}

    wrapped = outcomes.recording(first, commands.lane_of)
    act(wrapped, "ace", "held-act-02")
    assert len(runs) == 1 and isinstance(held["again"], Conflict)
    assert outcomes.unseen("ace") == ()
    assert act(wrapped, "ace", "held-act-02") == {} and len(runs) == 2


def held_together(outcomes, documents):
    """Start one act per entry of *documents*, all running at once, then let them end.
    Gives the ended states seen while every act was still running."""
    import threading

    release, started = threading.Event(), threading.Semaphore(0)

    def wait(call):
        started.release()
        assert release.wait(30)
        return {}

    wrapped = outcomes.recording(wait, commands.lane_of)
    threads = [threading.Thread(target=act, args=(wrapped, "ace", f"together-{index:04d}", doc))
               for index, doc in enumerate(documents)]
    for thread in threads:
        thread.start()
    for _ in threads:
        assert started.acquire(timeout=30)
    states = [entry.state for entry in outcomes.unseen("ace")]
    release.set()
    for thread in threads:
        thread.join(30)
    return states


def test_acts_that_end_together_keep_the_document_bound():
    outcomes = envelope.Outcomes(lambda: 1.0)
    running = held_together(outcomes, ["doc"] * (envelope.PER_DOCUMENT + 6))
    assert running == ["running"] * (envelope.PER_DOCUMENT + 6)
    ended = outcomes.unseen("ace")
    assert len(ended) == envelope.PER_DOCUMENT and {entry.state for entry in ended} == {"done"}
    assert outcomes.dropped("ace") == 6


def test_acts_that_end_together_keep_the_user_bound(monkeypatch):
    monkeypatch.setattr(envelope, "PER_DOCUMENT", envelope.PER_USER)
    outcomes = envelope.Outcomes(lambda: 1.0)
    held_together(outcomes, ["doc-a", "doc-b"] * (envelope.PER_USER // 2 + 2))
    assert len(outcomes.unseen("ace")) == envelope.PER_USER
    assert outcomes.dropped("ace") == 4


def test_a_finish_takes_neither_its_own_entry_nor_a_running_one(monkeypatch):
    monkeypatch.setattr(envelope, "PER_DOCUMENT", 2)
    outcomes = envelope.Outcomes(lambda: 1.0)
    plain = outcomes.recording(lambda call: {}, commands.lane_of)
    held = {}

    def first(call):
        for index in range(3):
            act(plain, "ace", f"ended-act-{index}")
        held["states"] = {entry.request_id: entry.state for entry in outcomes.unseen("ace")}
        return {}

    act(outcomes.recording(first, commands.lane_of), "ace", "held-act-03")
    assert held["states"] == {"held-act-03": "running", "ended-act-1": "done",
                              "ended-act-2": "done"}
    assert {entry.request_id for entry in outcomes.unseen("ace")} == {"ended-act-2",
                                                                       "held-act-03"}


def test_an_act_that_leaves_by_system_exit_is_unknown():
    outcomes = envelope.Outcomes(lambda: 1.0)

    def leave(call):
        raise SystemExit(3)

    wrapped = outcomes.recording(leave, commands.lane_of)
    with pytest.raises(SystemExit):
        with Flask(__name__).test_request_context(
                headers={envelope.REQUEST_HEADER: "leaving-act-1"}):
            wrapped(invocation("ace", "doc"))
    (entry,) = outcomes.unseen("ace")
    assert (entry.state, entry.reason) == ("unknown", envelope.UNKNOWN)
    assert act(wrapped, "ace", "leaving-act-1").description == DUPLICATE


CLOCK_TEXT = "words the clock was given"


class ClockStopped(Exception):
    pass


def failing_finish(fails=lambda: True, at_start=False):
    """A clock that answers when an act starts and, where *fails* says so, raises when it
    ends; with *at_start* it raises when the act starts. A start and an end are told apart
    by a mark on the request."""
    from flask import g

    def clock():
        if "clock_started" not in g:
            g.clock_started = True
            if at_start:
                raise ClockStopped(CLOCK_TEXT)
            return 1.0
        if fails():
            raise ClockStopped(CLOCK_TEXT)
        return 2.0
    return clock


def states_of(outcomes, user="ace"):
    with outcomes._lock:
        return [entry.state for entry in outcomes._entries.values() if entry.user == user]


def record_lines(caplog):
    return [entry for entry in caplog.records if entry.name == envelope.__name__]


def test_a_clock_that_fails_at_finish_changes_nothing_the_caller_gets(caplog):
    outcomes = envelope.Outcomes(failing_finish())
    returns = outcomes.recording(lambda call: {"ok": True}, commands.lane_of)

    def raises(call):
        raise RuntimeError("the act's own failure")

    assert act(returns, "ace", "finish-fails-1") == {"ok": True}
    error = act(outcomes.recording(raises, commands.lane_of), "ace", "finish-fails-2")
    assert isinstance(error, RuntimeError) and str(error) == "the act's own failure"
    entries = {entry.request_id: entry for entry in outcomes.unseen("ace")}
    assert {key: (entry.state, entry.reason) for key, entry in entries.items()} == {
        "finish-fails-1": ("done", None), "finish-fails-2": ("unknown", envelope.UNKNOWN)}
    assert all(entry.finished == entry.started for entry in entries.values())
    assert outcomes._running == set()
    lines = record_lines(caplog)
    assert len(lines) == 2
    for line in lines:
        text = line.getMessage()
        assert "Exception" in text and "test_outcomes:" in text
        assert CLOCK_TEXT not in text and "ClockStopped" not in text
    # Ended, the entry is kept, so its id is still taken.
    assert act(returns, "ace", "finish-fails-1").description == DUPLICATE


def test_a_withhold_that_fails_on_a_refusal_keeps_the_refusal(caplog):
    outcomes = envelope.Outcomes(lambda: 1.0)
    raw = "Refused with the request's own words"

    def refuse(call):
        raise Conflict(raw)

    def withhold(value, invocation):
        raise ValueError(value)

    refuse.withhold = withhold
    error = act(outcomes.recording(refuse, commands.lane_of), "ace", "refused-act-1")
    assert isinstance(error, Conflict) and error.description == raw
    (entry,) = outcomes.unseen("ace")
    assert (entry.state, entry.reason) == ("refused", envelope.WITHHELD)
    (line,) = record_lines(caplog)
    assert raw not in line.getMessage() and raw not in json.dumps(entry.wire())
    assert "ValueError" in line.getMessage() and "test_outcomes:" in line.getMessage()


def test_a_failure_while_reserving_leaves_nothing_running_and_the_id_free():
    clock = failing_finish(at_start=True)
    outcomes = envelope.Outcomes(clock)
    ran = []
    wrapped = outcomes.recording(lambda call: ran.append(call) or {}, commands.lane_of)
    error = act(wrapped, "ace", "reserving-act-1")
    assert isinstance(error, ClockStopped) and ran == []
    assert outcomes._running == set() and states_of(outcomes) == []
    outcomes._now = lambda: 1.0
    assert act(wrapped, "ace", "reserving-act-1") == {} and len(ran) == 1


@pytest.mark.parametrize("documents, bound", [
    (lambda index: "doc", "PER_DOCUMENT"),
    (lambda index: f"doc-{index % 2}", "PER_USER"),
])
def test_finishes_that_fail_keep_both_bounds_and_leave_nothing_running(
        monkeypatch, documents, bound):
    if bound == "PER_USER":
        monkeypatch.setattr(envelope, "PER_DOCUMENT", envelope.PER_USER)
    limit = getattr(envelope, bound)
    outcomes = envelope.Outcomes(failing_finish())
    wrapped = outcomes.recording(lambda call: {}, commands.lane_of)
    for index in range(limit + 6):
        assert act(wrapped, "ace", f"failing-{index:04d}", documents(index)) == {}
        states = states_of(outcomes)
        assert len(states) <= limit and "running" not in states
    assert outcomes.dropped("ace") == 6 and outcomes._running == set()


def test_running_entries_are_exactly_the_acts_being_served():
    import threading

    from flask import request

    def named():
        return request.headers[envelope.REQUEST_HEADER].split("-")[-1]

    outcomes = envelope.Outcomes(failing_finish(lambda: named() == "clock"))
    release, started = threading.Event(), threading.Semaphore(0)
    ways = {"return": lambda: {}, "refuse": lambda: (_ for _ in ()).throw(Conflict("No.")),
            "raise": lambda: 1 / 0, "exit": lambda: (_ for _ in ()).throw(SystemExit(1)),
            "clock": lambda: {}, "withhold": lambda: (_ for _ in ()).throw(Conflict("No."))}

    def held(call):
        started.release()
        assert release.wait(30)
        return ways[named()]()

    def withhold(value, invocation):
        if named() == "withhold":
            raise ValueError(value)
        return value

    held.withhold = withhold
    wrapped = outcomes.recording(held, commands.lane_of)

    def run(name):
        try:
            act(wrapped, "ace", name)
        except BaseException:
            pass

    threads = [threading.Thread(target=run, args=(f"held-act-{way}",)) for way in ways]
    for thread in threads:
        thread.start()
    for _ in threads:
        assert started.acquire(timeout=30)
    assert states_of(outcomes) == ["running"] * len(ways) and len(outcomes._running) == len(ways)
    release.set()
    for thread in threads:
        thread.join(30)
    assert "running" not in states_of(outcomes) and outcomes._running == set()
    assert {entry.request_id: (entry.state, entry.reason)
            for entry in outcomes.unseen("ace")} == {
        "held-act-return": ("done", None), "held-act-refuse": ("refused", "No."),
        "held-act-raise": ("unknown", envelope.UNKNOWN),
        "held-act-exit": ("unknown", envelope.UNKNOWN), "held-act-clock": ("done", None),
        "held-act-withhold": ("refused", envelope.WITHHELD)}


def test_a_request_made_while_another_is_served_has_its_own_id_and_extras(app):
    def refusal():
        reply = app.response_class(json.dumps({"refused": True, "error": "No."}), status=400,
                                   mimetype="application/json")
        said = json.loads(envelope.after_invoke(reply).get_data())
        return said["requestId"], said["code"]

    with app.test_request_context("/api/work/invoke", method="POST"):
        outer = envelope.request_id()
        envelope.attach({"code": "conflict"})
        with app.test_request_context("/api/work/invoke", method="POST"):
            inner, code = refusal()
        assert inner != outer and code == "invalid"
        # A handler that calls an older view serves it from a copy of its own environ.
        with app.request_context(dict(request.environ)):
            copied, code = refusal()
        assert copied not in (outer, inner) and code == "invalid"
        assert refusal() == (outer, "conflict")
