"""No test leaves the root logger changed for the next one.

``conftest.nothing_left_on_the_root_logger`` is what the autouse fixture runs every test in.
These tests attach handlers of their own to the root logger and write only under ``tmp_path``.
"""
from __future__ import annotations

import logging

import pytest
from conftest import nothing_left_on_the_root_logger  # the guard under test


@pytest.fixture
def root():
    """The root logger, put back exactly as it was whatever the guard under test did."""
    logger = logging.getLogger()
    level, handlers = logger.level, list(logger.handlers)
    yield logger
    logger.handlers[:] = handlers
    logger.setLevel(level)


def test_a_handler_attached_in_the_block_is_taken_off_after_it(root):
    mine = logging.NullHandler()
    with nothing_left_on_the_root_logger():
        root.addHandler(mine)
        assert mine in root.handlers
    assert mine not in root.handlers


def test_every_handler_attached_in_the_block_is_taken_off(root):
    mine = [logging.NullHandler() for _ in range(3)]
    with nothing_left_on_the_root_logger():
        for handler in mine:
            root.addHandler(handler)
    assert not [handler for handler in mine if handler in root.handlers]


def test_a_handler_that_was_there_before_stays_and_keeps_its_place(root):
    before = logging.NullHandler()
    root.addHandler(before)
    found = list(root.handlers)
    with nothing_left_on_the_root_logger():
        root.addHandler(logging.NullHandler())
    assert root.handlers == found


def test_the_level_is_set_back(root):
    root.setLevel(logging.WARNING)
    with nothing_left_on_the_root_logger():
        root.setLevel(logging.DEBUG)
    assert root.level == logging.WARNING


def test_a_level_that_was_not_the_usual_one_is_the_one_set_back(root):
    root.setLevel(logging.ERROR)
    with nothing_left_on_the_root_logger():
        root.setLevel(logging.INFO)
    assert root.level == logging.ERROR


def test_a_block_that_fails_leaves_nothing_either(root):
    root.setLevel(logging.WARNING)
    mine = logging.NullHandler()
    with pytest.raises(RuntimeError), nothing_left_on_the_root_logger():
        root.addHandler(mine)
        root.setLevel(logging.DEBUG)
        raise RuntimeError("the test failed")
    assert mine not in root.handlers and root.level == logging.WARNING


def test_a_log_file_attached_in_the_block_is_closed_so_its_folder_can_go(root, tmp_path):
    path = tmp_path / "app.log"
    with nothing_left_on_the_root_logger():
        handler = logging.FileHandler(path, encoding="utf-8")
        root.addHandler(handler)
        root.error("one line")
        assert handler.stream is not None and not handler.stream.closed
    assert handler.stream is None, "the file is still open"
    path.unlink()                       # on Windows an open file could not be deleted
    assert not path.exists()


def test_a_log_file_that_was_there_before_stays_open(root, tmp_path):
    handler = logging.FileHandler(tmp_path / "session.log", encoding="utf-8")
    root.addHandler(handler)
    try:
        with nothing_left_on_the_root_logger():
            root.error("one line")
        assert handler in root.handlers
        assert handler.stream is not None and not handler.stream.closed
    finally:
        root.removeHandler(handler)
        handler.close()


def test_a_handler_that_is_no_file_is_taken_off_and_not_closed(root):
    closed = []

    class Ring(logging.Handler):
        def emit(self, record):
            pass

        def close(self):
            closed.append(self)
            super().close()

    ring = Ring()
    with nothing_left_on_the_root_logger():
        root.addHandler(ring)
    assert ring not in root.handlers
    assert closed == [], "a handler the app keeps and attaches again was closed"


def test_every_test_runs_inside_the_guard(request):
    assert "_no_logging_left_behind" in request.fixturenames


# The two tests below are one check in two halves, since only the test after can see what the
# test before left. The second half says nothing when it is run without the first.
_LEFT: dict = {}


def test_a_test_that_leaves_a_handler_and_a_level_behind():
    root = logging.getLogger()
    _LEFT.update(level=root.level, handler=logging.NullHandler())
    root.addHandler(_LEFT["handler"])
    root.setLevel(logging.DEBUG)


def test_the_test_after_it_finds_neither():
    if not _LEFT:
        pytest.skip("the test that leaves them did not run before this one")
    root = logging.getLogger()
    assert _LEFT["handler"] not in root.handlers
    assert root.level == _LEFT["level"]
