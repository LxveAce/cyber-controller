import json
from contextlib import closing
from dataclasses import replace

import pytest

from src.core.drive import front
from src.core.drive.store import SessionStore
from src.core.field.streams import ALERTS
from src.core.field.survey_rows import Batch
from src.core.field.surveydb import SurveyReadOnly
from tests import test_importparts as parts
from tests.test_drive_front import context
from tests.test_importparts import (
    FIRST,
    NOW,
    SECOND,
    SMALL,
    csv,
    importing,
    of,
    opened,
    original,
    send,
)
from tests.test_surveydb_write import alert, ask, dump, make, raw

fixed = parts.fixed
survey = parts.survey
journal = parts.journal


def partial_import(store):
    first, some = original(FIRST, SMALL)
    second, more = original(SECOND, csv(True, False))
    key = importing(store, first, second)
    send(store, key, first, some)
    store.import_part(key, SECOND, of(key, more[:1], 4), offset=0, token="part")
    store.append(key, ALERTS, [alert()])
    return key, of(key, more[1:], 5)


def test_drop_removes_only_the_unfinished_drive(journal, survey):
    key, _ = partial_import(survey)
    other = make(survey)
    survey.append(other.id, ALERTS, [alert()])
    before = dump(survey.folder)
    number, = ask(survey.folder, "SELECT n FROM session WHERE id = ?", key)[0]
    assert survey.drop_import(key) == 5
    with pytest.raises(FileNotFoundError):
        survey.session(key)
    after = dump(survey.folder)
    for table in ("state", "candidate", "event", "damaged_line", "head", "part", "session"):
        index = 1 if table == "event" else 0
        assert after[table] == [row for row in before[table] if row[index] != number]
    removal, = after["removal"]
    assert removal[1:-1] == (key, None, "removed", 5, NOW, 0)
    assert json.loads(removal[-1]) == ["originals/" + FIRST, "originals/" + SECOND]
    assert survey.session(other.id) == other and survey.check(other.id) == ()
    assert importing(survey) != key


def test_only_unfinished_imports_can_be_dropped(survey):
    stopped = importing(survey, state="stopped")
    waiting = make(survey, state="waiting").id
    active = importing(survey)
    before = dump(survey.folder)
    for key in (stopped, waiting):
        with pytest.raises(ValueError, match="only an import that has not finished is given up"):
            survey.drop_import(key)
    with pytest.raises(FileNotFoundError):
        survey.drop_import("20200101-000000")
    with closing(opened(survey.folder)) as reader, pytest.raises(SurveyReadOnly):
        reader.drop_import(active)
    assert dump(survey.folder) == before


def test_drop_rolls_back_after_events_are_removed(journal, survey):
    key, _ = partial_import(survey)
    with closing(raw(survey.folder)) as db:
        db.execute("CREATE TRIGGER refuse_head BEFORE DELETE ON head"
                   " WHEN NOT EXISTS (SELECT 1 FROM event WHERE session = OLD.session)"
                   " BEGIN SELECT RAISE(ABORT, 'after events'); END")
    before = dump(survey.folder)
    with pytest.raises(OSError, match="after events"):
        survey.drop_import(key)
    assert dump(survey.folder) == before
    assert survey.session(key).state == "waiting"


@pytest.mark.parametrize("recording", [False, True])
def test_only_the_next_owner_gives_up_waiting_imports(survey, recording, caplog):
    key, rest = partial_import(survey)
    damaged = importing(survey)
    live = make(survey) if recording else None
    with closing(opened(survey.folder)) as second:
        assert second.opened.read_only and second.opened.interrupted == ()
        assert second.session(key).state == "waiting"
        survey.import_part(key, SECOND, rest, offset=1, token="more")
        assert second.session(key).parts[-1].state == "complete"
    survey.close()
    with closing(raw(survey.folder)) as db:
        db.execute("UPDATE session SET manifest = '[]' WHERE id = ?", (damaged,))
    caplog.clear()
    with closing(opened(survey.folder)) as owner:
        assert ask(owner.folder, "SELECT id FROM session WHERE state = 'waiting'") == [(damaged,)]
        assert ask(owner.folder, "SELECT session, rows, open FROM removal") == [(key, 6, 0)]
        assert owner.opened.interrupted == ((live.id,) if recording else ())
        if recording:
            assert owner.session(live.id).state == "incomplete"
        assert caplog.messages == [
            f"Drive {damaged} could not be read. It was left as it is.",
            "Imports that had not finished were removed: 1. Import their files again.",
        ]


def test_failed_import_cleanup_keeps_finished_drives_visible(journal, survey, monkeypatch, caplog):
    saved = make(survey, state="stopped")
    survey.append(saved.id, ALERTS, [alert()])
    key, _ = partial_import(survey)
    waiting = survey.session(key)
    other = importing(survey)
    folders = SessionStore(survey.folder)
    assert front.Front(folders, survey, "").sessions() == [saved]
    with closing(raw(survey.folder)) as db:
        db.execute("CREATE TRIGGER refuse_events BEFORE DELETE ON event"
                   " BEGIN SELECT RAISE(ABORT, 'cannot remove events'); END")
    with pytest.raises(OSError, match="cannot remove events"):
        survey.drop_import(key)
    survey.close()

    monkeypatch.setattr(front.install, "drive_dir", lambda: survey.folder)
    caplog.clear()
    with closing(front.build(context(folders))) as view:
        assert view.sessions() == [saved]
        assert not view.unavailable and view.database.check(saved.id) == ()
        assert view.session(key) == waiting
        assert view.database.opened.interrupted == ()
        assert ask(survey.folder, "SELECT session, open FROM removal") == [(other, 0)]
    assert any(key in record.getMessage() and record.exc_info for record in caplog.records)
    assert caplog.messages[-1] == (
        "Imports that had not finished were removed: 1. Import their files again.")


@pytest.mark.parametrize("state", ["stopped", "incomplete", "discarded"])
def test_end_needs_a_complete_part_for_every_file(survey, state):
    first, some = original(FIRST, SMALL)
    second, more = original(SECOND, csv(False))
    key = importing(survey, first, second)
    send(survey, key, first, some)
    revision = survey.revision(key)
    with pytest.raises(ValueError, match="a file of this import is not whole"):
        survey.flush(Batch(key, "end", state=state, stopped_at=NOW, rows={ALERTS: [alert()]}))
    assert survey.revision(key) == revision and survey.sessions() == []
    send(survey, key, second, more, 4)
    assert parts.finish(survey, key).state == "stopped"


def test_end_refuses_a_replaced_file_even_with_the_right_number_of_parts(survey):
    file, rows = original(FIRST, SMALL)
    key = importing(survey, file)
    send(survey, key, file, rows)
    survey.attach(key, replace(file, sha256="0" * 64))
    with pytest.raises(ValueError, match="a file of this import is not whole"):
        parts.finish(survey, key)
