import csv
import io
import json
import secrets
import sys
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core.drive.store import SessionStore
from src.core.field.drive import DrivePart
from src.core.field.source import FileKind
from src.core.uploads.ledger import DONE, Ledger
from src.ui.web.workspace.handlers import parity_file_care as care
from tests.test_aircraft_files import STEM
from tests.test_qm_import import HEADER, NAME, WIFI, Importer
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/capture/library"
LIST = "library.careList"
PREVIEW = "library.carePreview"
SUMMARY = "library.saveSummary"
HOLD = "library.quarantineLog"
UNDO = "library.restoreLog"


def seed(root):
    store = SessionStore(root / "drive")
    importer = Importer(store, root)
    ledger = Ledger(root / "history.json")
    sessions = []
    for index in (1, 2):
        first = WIFI.replace("One, two", f"Route {index}")
        second = first.replace("-55", "-32")
        if index == 2:
            second += first.replace("44:55", "44:77").replace("Route 2", "=1+1")
        staged = [importer.stage(f"{STEM}-{index}{number}.wigle.csv", (HEADER + text).encode())
                  for number, text in enumerate((first, second), 1)]
        saved = importer.commit([item["id"] for item in staged], {"name": f"Route {index}"})
        sessions.append(saved)
        for item in saved.files:
            ledger.set(item.name, "example", DONE, "Received", "receipt-" + item.name,
                       sha256=item.sha256)
    return store, sessions


@contextmanager
def workspace(root):
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError) as network,
        patch("socket.getaddrinfo", side_effect=AssertionError) as dns,
        patch("serial.Serial.open", side_effect=AssertionError) as port,
        patch("subprocess.Popen", side_effect=AssertionError) as process,
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        store, saved = seed(root)
        app.extensions["cc_field"]._services["drive_store"] = store
        client, headers = sign_in(app)
        yield client, headers, store, saved
    for boundary in (network, dns, port, process):
        boundary.assert_not_called()


@pytest.fixture
def opened(tmp_path, request):
    with workspace(tmp_path) as (client, headers, store, saved):
        if getattr(request, "param", None) == "recorded":
            saved.append(recorded_session(store, saved[0]))
        def reopen():
            _, boot, _ = bootstrap(client, PAGE)
            commands = client.get(COMMANDS).json
            assert boot["context"] == "grid" and "fixture" not in boot["capabilities"]
            return dict(documentId=boot["documentId"], revision=boot["revision"],
                        registryRevision=commands["revision"])

        document = reopen()

        def invoke(action, data=None, decision=None, **extra):
            event = dict(id=action, request=data or {}, **document)
            hdr = headers.copy()
            if decision:
                hdr.update({"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"})
            return client.post(INVOKE, headers=hdr, json=event | extra)

        invoke.reopen = lambda: document.update(reopen())
        yield invoke, store, saved


def selection(invoke, action, label):
    rows = invoke(LIST).json["result"]["choices"]
    return next(row["selection"] for row in rows
                if row["action"] == action and label in row["label"].split(" · "))


def preview(invoke, choice):
    reply = invoke(PREVIEW, dict(selection=choice))
    assert reply.status_code == 200, reply.json
    result = reply.json["result"]
    body = dict(selection=choice, proof=result["proof"])
    return result, body


def review(invoke, action, body):
    reply = invoke(action, body)
    assert reply.status_code == 428, reply.json
    assert reply.json["consequences"]
    return reply.json["decision"]


def commit(invoke, action, body):
    token = review(invoke, action, body)
    reply = invoke(action, body, token)
    assert reply.status_code == 200 and not reply.json["result"].get("interrupted"), reply.json
    return reply.json["result"]


def test_summary_across_parts_matches_preview(opened):
    invoke, store, saved = opened
    for index, session in enumerate(saved, 1):
        choice = selection(invoke, SUMMARY, session.id)
        plan, body = preview(invoke, choice)
        assert plan["parts"] == 2 and plan["total"] == index
        assert plan["rows"][0]["Sightings"] == "2"
        assert plan["rows"][0]["StrongestRSSI"] == "-32"
        if index == 2:
            assert plan["rows"][1]["Name"].startswith("'")
        dest = store.session_dir(session.id) / "exports" / plan["filename"]
        assert not dest.exists()
        commit(invoke, SUMMARY, body)
        content = dest.read_bytes()
        assert sha256(content).hexdigest() == plan["sha256"]
        rows = csv.DictReader(io.StringIO(content.decode()))
        assert rows.fieldnames == plan["fields"] and list(rows) == plan["rows"]
        assert invoke(SUMMARY, body).status_code == 409
        assert dest.read_bytes() == content


@pytest.mark.parametrize("action", [SUMMARY, HOLD])
def test_changed_file_refused_after_review(opened, action):
    invoke, store, saved = opened
    session = saved[0]
    choice = selection(invoke, action, session.id)
    plan, body = preview(invoke, choice)
    token = review(invoke, action, body)
    folder = store.session_dir(session.id)
    path = folder / "originals" / session.files[0].name
    changed = path.read_bytes().replace(b"-55", b"-66")
    path.write_bytes(changed)
    assert invoke(action, body, token).status_code == 409
    assert path.read_bytes() == changed and store.load(session.id) == session
    assert not list((folder / "exports").iterdir()) and not (folder / "quarantine").exists()


def test_quarantine_and_undo_keep_history(opened, tmp_path):
    invoke, store, saved = opened
    history = tmp_path / "history.json"
    before = history.read_bytes()
    for session in saved:
        folder = store.session_dir(session.id)
        item = session.files[0]
        original = folder / "originals" / item.name
        data = original.read_bytes()
        plan, body = preview(invoke, selection(invoke, HOLD, item.name))
        assert "Remote copies" in plan["notice"]
        token = review(invoke, HOLD, body)
        assert original.read_bytes() == data
        assert invoke(HOLD, body, token).status_code == 200
        assert not original.exists() and item not in store.load(session.id).files
        assert history.read_bytes() == before
        assert invoke(HOLD, body, token).status_code != 200
        backup = folder / "quarantine" / (plan["receipt"] + ".log")
        assert backup.read_bytes() == data
        undo, body = preview(invoke, selection(invoke, UNDO, item.name))
        assert undo["receipt"] == plan["receipt"]
        commit(invoke, UNDO, body)
        assert original.read_bytes() == data and session == store.load(session.id)
        assert history.read_bytes() == before
        assert Ledger(history).outcomes(item.sha256)["example"]["ref"] == "receipt-" + item.name


def test_undo_will_not_overwrite_or_restore_changed_bytes(opened):
    invoke, store, saved = opened
    for number, session in enumerate(saved):
        item = session.files[0]
        plan, body = preview(invoke, selection(invoke, HOLD, item.name))
        commit(invoke, HOLD, body)
        _, body = preview(invoke, selection(invoke, UNDO, item.name))
        token = review(invoke, UNDO, body)
        folder = store.session_dir(session.id)
        path = (folder / "originals" / item.name if number else
                folder / "quarantine" / (plan["receipt"] + ".log"))
        path.write_bytes(b"new")
        assert invoke(UNDO, body, token).status_code == 409
        assert path.read_bytes() == b"new"


def log_choices(store, key, name):
    return [c for c in care._choices(store, [key]) if c.log and c.log.name == name]


def change(store, key, name, action):
    choice, = log_choices(store, key, name)
    assert choice.action == action
    plan, save = care._log_change(store, choice, store.session_dir(key))
    assert not plan["blocked"]
    save()
    return plan["receipt"]


def test_library_removal_after_undo_cannot_be_undone(opened):
    invoke, store, (session, _) = opened
    key, name = session.id, session.files[0].name
    plan, hold = preview(invoke, selection(invoke, HOLD, name))
    commit(invoke, HOLD, hold)
    _, undo = preview(invoke, selection(invoke, UNDO, name))
    commit(invoke, UNDO, undo)
    assert store.load(key) == session
    store.delete_file(key, "originals", name, confirm=True)
    assert not log_choices(store, key, name)
    vault = store.session_dir(key) / "quarantine"
    assert not list(vault.glob(plan["receipt"] + ".*"))


@pytest.mark.parametrize("action, stop, listed, held", [
    (HOLD, "publish", True, False),
    (HOLD, "move", True, False),
    (HOLD, "verify", True, True),
    (HOLD, "detach", True, True),
    (UNDO, "attach", False, True),
    (UNDO, "move", True, True),
    (UNDO, "verify", True, False),
    (UNDO, "retire", True, False),
])
def test_interrupted_transfer_offers_one_way_forward(tmp_path, action, stop, listed, held):
    store, (session, _) = seed(tmp_path)
    key, item = session.id, session.files[0]
    folder = store.session_dir(key)
    original = folder / "originals" / item.name
    data = original.read_bytes()
    if action == UNDO:
        change(store, key, item.name, HOLD)
    choice, = log_choices(store, key, item.name)
    plan, save = care._log_change(store, choice, folder)
    copy = folder / "quarantine" / (plan["receipt"] + ".log")
    receipt = copy.with_suffix(".json")
    owner, method = {
        "publish": (care, "_publish"), "move": (care.files, "move_new"),
        "verify": (care, "_read"), "detach": (store, "delete_file"),
        "attach": (store, "save"), "retire": (care.files, "remove_file"),
    }[stop]
    operation = getattr(owner, method, None)

    def interrupt(*args, **kwargs):
        if stop == "move" and args[0].suffix == ".part":
            return operation(*args, **kwargs)
        if stop == "verify" and args[0] == receipt:
            return operation(*args, **kwargs)
        raise OSError("interrupted")

    with (
        patch.object(owner, method, interrupt, create=True),
        pytest.raises(OSError, match="interrupted"),
    ):
        save()
    assert (item in store.load(key).files) == listed
    assert original.exists() == (not held) and copy.exists() == held
    assert (copy if held else original).read_bytes() == data
    assert receipt.exists() == (stop != "publish")
    change(store, key, item.name, UNDO if held else HOLD)
    if not held:
        change(store, key, item.name, UNDO)
    assert original.read_bytes() == data and store.load(key) == session
    assert not copy.exists() and not receipt.exists()


@pytest.mark.parametrize("reuse", [False, True], ids=["name-taken", "original-changed"])
def test_quarantine_preserves_a_file_changed_during_verification(tmp_path, reuse):
    store, (session, _) = seed(tmp_path)
    key, name = session.id, session.files[0].name
    folder = store.session_dir(key)
    original = folder / "originals" / name
    data = original.read_bytes()
    if reuse:
        change(store, key, name, HOLD)
        original.write_bytes(data)
        store.save(session)

    choice, = log_choices(store, key, name)
    plan, save = care._log_change(store, choice, folder)
    copy = folder / "quarantine" / (plan["receipt"] + ".log")
    read = care._read

    def change_during_read(path, *args, **kwargs):
        content = read(path, *args, **kwargs)
        if path == copy:
            assert original.exists() == reuse
            original.write_bytes(b"new bytes")
        return content

    with (
        patch.object(care, "_read", change_during_read),
        pytest.raises(ValueError if reuse else FileExistsError),
    ):
        save()
    assert original.read_bytes() == b"new bytes"
    assert copy.read_bytes() == data and store.load(key) == session


def test_quarantine_reuses_an_identical_copy_from_an_earlier_restore(tmp_path):
    store, (session, _) = seed(tmp_path)
    key, name = session.id, session.files[0].name
    folder = store.session_dir(key)
    original = folder / "originals" / name
    data = original.read_bytes()
    ref = change(store, key, name, HOLD)
    copy = folder / "quarantine" / (ref + ".log")
    before = copy.stat()
    original.write_bytes(data)
    store.save(session)
    assert change(store, key, name, HOLD) == ref
    assert not original.exists() and copy.read_bytes() == data
    assert copy.stat().st_ino == before.st_ino
    change(store, key, name, UNDO)
    assert not copy.exists() and original.read_bytes() == data


@pytest.mark.parametrize("occupied", ["other-entry", "other-bytes", "same-bytes", "listed"])
def test_occupied_name_keeps_undo_visible_but_blocked(opened, occupied):
    invoke, store, (session, _) = opened
    key, item = session.id, session.files[0]
    folder = store.session_dir(key)
    original = folder / "originals" / item.name
    data = original.read_bytes()
    ref = change(store, key, item.name, HOLD)
    if occupied == "other-entry":
        other = replace(item, notes=("another import",))
        store.save(replace(session, files=(other, *session.files[1:])))
    else:
        original.write_bytes(data if occupied == "same-bytes" else b"new log")
        if occupied == "listed":
            store.save(session)
    before = store.load(key)
    plan, body = preview(invoke, selection(invoke, UNDO, item.name))
    assert plan["blocked"] == "The original name is occupied. Nothing will be replaced."
    assert invoke(UNDO, body).status_code == 409
    assert store.load(key) == before
    if occupied == "other-entry":
        assert not original.exists()
    else:
        assert original.read_bytes() == (data if occupied == "same-bytes" else b"new log")
    assert (folder / "quarantine" / (ref + ".log")).read_bytes() == data


def test_reused_name_offers_quarantine_alongside_blocked_undo(opened):
    invoke, store, (session, _) = opened
    key, name = session.id, session.files[0].name
    original = store.read_file(key, "originals", name)
    ref = change(store, key, name, HOLD)
    current = store.load(key)
    other = store.add_original(key, name, b"another log")
    store.save(replace(current, files=(*current.files, other)))

    undo = selection(invoke, UNDO, name)
    plan, _ = preview(invoke, undo)
    assert plan["blocked"] == "The original name is occupied. Nothing will be replaced."
    assert {c.action for c in log_choices(store, key, name)} == {HOLD, UNDO}
    plan, body = preview(invoke, selection(invoke, HOLD, name))
    assert plan["sha256"] == other.sha256 and plan["receipt"] != ref
    commit(invoke, HOLD, body)
    _, body = preview(invoke, undo)
    commit(invoke, UNDO, body)
    assert store.read_file(key, "originals", name) == original
    vault = store.session_dir(key) / "quarantine"
    assert (vault / (plan["receipt"] + ".log")).read_bytes() == b"another log"


def test_document_selection_and_retired_recovery_refusals(opened):
    invoke, store, saved = opened
    assert invoke(LIST, revision=0).status_code == 409
    assert invoke(PREVIEW, dict(selection="../file")).status_code == 403
    assert invoke(PREVIEW, dict(selection="0" * 64)).status_code == 409
    assert invoke(PREVIEW, dict(selection="recovery")).status_code == 403


def test_receipt_read_limit(tmp_path):
    store = SessionStore(tmp_path / "drive")
    importer = Importer(store, tmp_path / "imports")
    fields = ",".join(f"field{i}=" + "x" * 145 for i in range(6600))
    data = (HEADER.replace("model=Test", fields) + WIFI).encode()
    staged = importer.stage(NAME, data)
    session = importer.commit([staged["id"]], {})
    choice, = log_choices(store, session.id, NAME)
    folder = store.session_dir(session.id)
    plan, _ = care._log_change(store, choice, folder)
    assert plan["blocked"] == (
        "This log's saved details are too large to quarantine. Nothing was moved."
    )
    assert store.read_file(session.id, "originals", NAME) == data
    assert not (folder / "quarantine").exists()
    assert log_choices(store, session.id, NAME) == [choice]


def test_cut_receipts_leave_other_logs_available(opened):
    invoke, store, (first, second) = opened
    for session in (first, second):
        refs = [change(store, session.id, item.name, HOLD) for item in session.files]
        vault = store.session_dir(session.id) / "quarantine"
        for ref in refs:
            (vault / (ref + ".json")).write_bytes(b"[")
            assert (vault / (ref + ".log")).exists()
        reply = invoke(LIST)
        assert reply.status_code == 200
        result = reply.json["result"]
        if session == first:
            assert result["unreadable"] == [first.id]
            assert selection(invoke, HOLD, second.files[0].name)
    assert result["unreadable"] == sorted([first.id, second.id])


def recorded_session(store, source):
    session = store.create("live", "Recorded")
    rows = store.read(source.id, "observations", 0, 10).rows
    parts = []
    folder = store.session_dir(session.id)
    for i, row in enumerate(rows, 1):
        row["session_id"] = session.id
        name = f"part-{i:05d}.jsonl"
        data = (json.dumps(row) + "\n").encode()
        (folder / name).write_bytes(data)
        parts.append(DrivePart(i, name, FileKind.CC_JSON, 1, len(data), sha256(data).hexdigest(),
                               "complete", session.started_at))
    store.append(session.id, "observations", rows)
    store.save(replace(session, parts=tuple(parts), counts={"rows": 2}, state="incomplete"))
    return store.load(session.id)


@pytest.mark.parametrize("opened", ["recorded"], indirect=True)
def test_recorded_parts_and_occupied_summary(opened):
    invoke, store, saved = opened
    session = saved[-1]
    folder = store.session_dir(session.id)
    plan, body = preview(invoke, selection(invoke, SUMMARY, session.id))
    assert plan["total"] == 1 and plan["parts"] == 2
    dest = folder / "exports" / plan["filename"]
    token = review(invoke, SUMMARY, body)
    dest.write_bytes(b"keep")
    assert invoke(SUMMARY, body, token).status_code == 409
    assert dest.read_bytes() == b"keep"


@pytest.mark.parametrize("hold", [(0, 1), (1, 0)])
@pytest.mark.parametrize("undo", [(0, 1), (1, 0)])
def test_undo_restores_manifest_order(tmp_path, hold, undo):
    store, (session, _) = seed(tmp_path)
    for action, order in ((HOLD, hold), (UNDO, undo)):
        for index in order:
            change(store, session.id, session.files[index].name, action)
    assert store.load(session.id).files == session.files


@pytest.fixture
def three_logs(tmp_path):
    store, (session, _) = seed(tmp_path)
    last = store.add_original(session.id, "last.csv", b"last")
    session = replace(session, files=(*session.files, last))
    store.save(session)
    return store, session


def file_mark(item):
    return sha256(json.dumps([item.name, item.sha256]).encode()).hexdigest()


def test_undo_leaves_room_for_an_earlier_hold_before_an_unmoved_file(three_logs):
    store, session = three_logs
    key = session.id
    first, second, last = session.files
    change(store, key, first.name, HOLD)
    change(store, key, second.name, HOLD)
    choice, = log_choices(store, key, last.name)
    assert choice.log.ahead == tuple(sorted((file_mark(first), file_mark(second))))
    change(store, key, second.name, UNDO)
    assert store.load(key).files == (second, last)
    change(store, key, first.name, UNDO)
    assert store.load(key).files == (first, second, last)


def test_undo_after_library_removes_an_earlier_file(three_logs):
    store, session = three_logs
    first, second, last = session.files
    change(store, session.id, second.name, HOLD)
    store.delete_file(session.id, "originals", first.name, confirm=True)
    change(store, session.id, second.name, UNDO)
    assert store.load(session.id).files == (second, last)


@pytest.mark.parametrize("undo", [(1, 2), (2, 1)])
def test_two_held_logs_keep_their_order_after_a_removal(three_logs, undo):
    store, session = three_logs
    first, second, last = session.files
    for item in (second, last):
        change(store, session.id, item.name, HOLD)
    store.delete_file(session.id, "originals", first.name, confirm=True)
    for index in undo:
        change(store, session.id, session.files[index].name, UNDO)
    assert store.load(session.id).files == (second, last)


def test_a_new_log_with_a_held_name_does_not_count_as_its_predecessor(three_logs):
    store, session = three_logs
    first, second, last = session.files
    change(store, session.id, first.name, HOLD)
    change(store, session.id, second.name, HOLD)
    other = store.add_original(session.id, first.name, b"different log")
    store.save(replace(session, files=(other, last)))
    change(store, session.id, second.name, UNDO)
    assert store.load(session.id).files == (second, other, last)


def test_a_held_log_still_listed_counts_only_where_listed(three_logs):
    store, session = three_logs
    first, second, last = session.files
    change(store, session.id, first.name, HOLD)
    store.save(replace(session, files=(second, first, last)))
    before, = log_choices(store, session.id, second.name)
    after, = log_choices(store, session.id, last.name)
    assert before.log.ahead == ()
    assert after.log.ahead == tuple(sorted((file_mark(first), file_mark(second))))


def test_recorded_part_follows_an_earlier_part_without_a_digest(tmp_path):
    store, (source, _) = seed(tmp_path)
    session = recorded_session(store, source)
    first, second = session.parts
    first = replace(first, sha256=None)
    store.save(replace(session, parts=(first, second)))
    change(store, session.id, second.filename, HOLD)
    change(store, session.id, second.filename, UNDO)
    assert store.load(session.id).parts == (first, second)


def hold_with_older_receipt(store, key, item, position):
    data = store.read_file(key, "originals", item.name)
    raw = json.dumps([key, "originals", item.to_json(), position], sort_keys=True).encode()
    ref = sha256(raw).hexdigest()
    vault = store.session_dir(key) / "quarantine"
    vault.mkdir(exist_ok=True)
    (vault / (ref + ".json")).write_bytes(raw)
    (vault / (ref + ".log")).write_bytes(data)
    store.delete_file(key, "originals", item.name, confirm=True)
    return ref, data


@pytest.mark.parametrize("position", [0, 1, 9])
def test_older_receipt_restores_by_number(three_logs, position):
    store, session = three_logs
    first, second, last = session.files
    key = session.id
    ref, data = hold_with_older_receipt(store, key, second, position)

    choice, = log_choices(store, key, last.name)
    assert (file_mark(second) in choice.log.ahead) == (position <= 1)
    assert change(store, key, second.name, UNDO) == ref
    expected = [first, last]
    expected.insert(position, second)
    assert store.load(key).files == tuple(expected)
    assert store.read_file(key, "originals", second.name) == data


def test_older_receipt_precedes_the_log_that_took_its_place(three_logs):
    store, session = three_logs
    key = session.id
    _, second, last = session.files
    hold_with_older_receipt(store, key, second, 1)
    change(store, key, last.name, HOLD)
    change(store, key, second.name, UNDO)
    change(store, key, last.name, UNDO)
    assert store.load(key).files == session.files


@pytest.mark.parametrize("older, newer", [
    ((0, 1), ()), ((1, 0), ()), ((1,), (0,)), ((0, 2), (3,)), ((2, 0), (3, 1)), ((3,), (1, 0)),
])
def test_older_and_newer_receipts_return_to_order_whichever_comes_back_first(
        three_logs, older, newer):
    store, session = three_logs
    key = session.id
    fourth = store.add_original(key, "fourth.csv", b"fourth")
    session = replace(session, files=(*session.files, fourth))
    store.save(session)
    for undo in permutations(older + newer):
        for index in older:
            hold_with_older_receipt(store, key, session.files[index], index)
        for index in newer:
            change(store, key, session.files[index].name, HOLD)
        for index in undo:
            change(store, key, session.files[index].name, UNDO)
            restored = [session.files.index(item) for item in store.load(key).files]
            assert restored == sorted(restored), undo
        assert store.load(key).files == session.files


@pytest.mark.parametrize("count", [2_000, 16_000])
def test_receipt_counts_non_logs_and_respects_the_size_limit(three_logs, count):
    store, session = three_logs
    key = session.id
    first, second, last = session.files
    earlier = tuple(replace(first, name=f"note-{i}.txt") for i in range(count))
    store.save(replace(session, files=(*earlier, second, last)))
    folder = store.session_dir(key)
    choice, = log_choices(store, key, second.name)
    plan, save = care._log_change(store, choice, folder)
    if count == 16_000:
        assert plan["blocked"] == (
            "This log's saved details are too large to quarantine. Nothing was moved.")
        assert store.load(key).files == (*earlier, second, last)
        assert store.read_file(key, "originals", second.name)
        assert not (folder / "quarantine").exists()
        return

    assert not plan["blocked"]
    save()
    receipt = folder / "quarantine" / (plan["receipt"] + ".json")
    assert json.loads(receipt.read_bytes())[3] == sorted(map(file_mark, earlier))
    change(store, key, second.name, UNDO)
    assert store.load(key).files == (*earlier, second, last)


def serve(root):
    with workspace(root) as (client, _, store, sessions):
        for line in sys.stdin:
            message = json.loads(line)
            if message.get("tell") == "held logs":
                broken, occupied = sessions
                ref = change(store, broken.id, broken.files[0].name, HOLD)
                vault = store.session_dir(broken.id) / "quarantine"
                (vault / (ref + ".json")).write_bytes(b"[")
                name = occupied.files[0].name
                change(store, occupied.id, name, HOLD)
                path = store.session_dir(occupied.id) / "originals" / name
                path.write_bytes(b"another log")
                reply = dict(broken=broken.id, occupied=name)
            elif "change" in message:
                session = sessions[message["change"]]
                path = store.session_dir(session.id) / "originals" / session.files[0].name
                path.write_bytes(path.read_bytes() + b"changed")
                reply = dict(changed=True)
            elif "occupy" in message:
                session = sessions[message["occupy"]]
                path = store.session_dir(session.id) / "originals" / session.files[0].name
                with path.open("xb") as target:
                    target.write(b"another log")
                reply = dict(occupied=True)
            else:
                path = message["path"]
                assert path in (PAGE, COMMANDS, INVOKE, "/api/work/query",
                                "/api/work/outcomes/seen",
                                "/api/work/describe?page=library") or path.startswith("/work/assets/")
                response = client.open(path, method=message["method"], headers=message["headers"],
                                       data=message.get("data", message.get("body")))
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        serve(Path(directory))
