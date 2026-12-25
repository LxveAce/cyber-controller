"""A declared command reaches the unchanged core exactly as a hand-written binding does."""

from unittest.mock import patch

from src.ui.web.workspace.handlers import specimen
from src.ui.web.workspace.kit import bindings, dispatch
from tests.workspace.bench import signed_in, workspace_app


def plain(call):
    specimen.NOTES.setdefault(call.user, []).append(call.request["note"])
    return {"count": len(specimen.NOTES[call.user])}


plain.classify = lambda call: ({"WRITES"}, set())
plain.subjects = lambda call: (f"specimen-note:{call.user}",)
plain.review = lambda call: (
    f"Keeps a note of {len(call.request['note'])} characters in this specimen.")


def test_a_declared_review_matches_a_hand_written_one():
    held = {}
    bind = bindings.Catalogue.bind
    key_of = dispatch.Invocation.decision_key

    def keep(book, services):
        held["bound"] = bind(book, services)
        return held["bound"]

    def recorded_key(invocation, revision):
        held.setdefault("keys", []).append(key_of(invocation, revision))
        return held["keys"][-1]

    with (patch.object(bindings.Catalogue, "bind", keep),
          patch.object(dispatch.Invocation, "decision_key", recorded_key),
          workspace_app() as app):
        bench = signed_in(app, "broadcast")
        field = app.extensions["cc_field"]
        audit = field.audit

        def send():
            held["keys"], calls = [], []

            def kept(*args, **facts):
                calls.append((args, facts))
                return audit(*args, **facts)

            with patch.object(field, "audit", kept):
                outcome = bench.send("specimen.note", note="the same note")
            assert outcome.state == "done"
            return outcome.review, held["keys"], calls, outcome.result

        specimen.NOTES.clear()
        declared = send()
        held["bound"]["specimen.note"] = plain
        specimen.NOTES.clear()
        written = send()

    assert declared == written
    review, keys, calls, _ = declared
    assert "Keeps a note of 13 characters" in review and len(keys) == 3
    assert [args[0] for args, _ in calls] == [
        "workspace_review", "workspace_accepted", "workspace_started"]
    (subject,) = calls[0][1]["subjects"]
    assert subject.startswith("specimen-note:")
    assert calls[0][1]["workspace_command"] == "specimen.note"
