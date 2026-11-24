"""The optional ``--log-file`` must never end the launch in a traceback: a path the process cannot
create (its parent is a regular file, it is itself a directory, it sits on a drive that does not
exist, or Python rejects it outright) is reported once as a warning through the console and ring
handlers that are already attached, and startup continues without a file handler. A usable path
keeps exactly today's behaviour.

Inert: temporary paths only, the root logger's handlers and level restored after every test, no
process, no UI, no device.
"""
from __future__ import annotations

import logging
import os
import secrets
import string
import sys

import pytest

from src import app
from src.core import diagnostics


@pytest.fixture(autouse=True)
def _the_file_a_report_reads_as_it_was():
    """A start notes the file the app logs to and its handler, which a report reads. Each test
    leaves that note as it found it, so no later report reads through a handler it closed."""
    noted = diagnostics._LOG_FILE
    yield
    assert diagnostics._LOG_FILE is noted


@pytest.fixture
def root_logger():
    root = logging.getLogger()
    saved_handlers, saved_level, noted = list(root.handlers), root.level, diagnostics._LOG_FILE
    yield root
    diagnostics._LOG_FILE = noted
    for h in list(root.handlers):
        if h not in saved_handlers:
            root.removeHandler(h)
            h.close()
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def _file_handlers_added(root, before):
    # Only handlers this call attached: the process may already carry a file handler (a NUL sink
    # installed elsewhere for the test session), which is not what these tests measure.
    return [h for h in root.handlers if isinstance(h, logging.FileHandler) and h not in before]


def _warnings(caplog):
    return [r for r in caplog.records
            if r.levelno == logging.WARNING and "log file" in r.getMessage()]


def test_usable_path_attaches_one_file_handler(root_logger, tmp_path):
    target = tmp_path / "logs" / "cc.log"
    before = list(root_logger.handlers)
    app._setup_logging("INFO", str(target))
    handlers = _file_handlers_added(root_logger, before)
    assert len(handlers) == 1 and os.path.samefile(handlers[0].baseFilename, target)
    assert target.exists(), "the parent directory is still created for a usable path"


def test_empty_string_means_no_file_handler(root_logger):
    before = list(root_logger.handlers)
    app._setup_logging("INFO", "")
    assert _file_handlers_added(root_logger, before) == []


@pytest.mark.parametrize("shape", ["parent-is-a-file", "path-is-a-directory", "missing-drive",
                                   "embedded-nul"])
def test_unusable_path_warns_and_continues(root_logger, tmp_path, caplog, shape):
    if shape == "parent-is-a-file":
        blocker = tmp_path / "afile"
        blocker.write_text("x", encoding="ascii")
        target = str(blocker / "cc.log")
    elif shape == "path-is-a-directory":
        target = str(tmp_path)
    elif shape == "missing-drive":
        if sys.platform != "win32":
            pytest.skip("drive letters are a Windows shape")
        free = next((c for c in reversed(string.ascii_uppercase) if not os.path.exists(f"{c}:\\")),
                    None)
        if free is None:
            pytest.skip("every drive letter exists on this machine")
        target = f"{free}:\\cc-log-probe\\cc.log"
    else:
        target = str(tmp_path / "bad\0name.log")
    caplog.set_level(logging.WARNING)
    before = list(root_logger.handlers)
    app._setup_logging("INFO", target)   # must not raise
    assert _file_handlers_added(root_logger, before) == [], "no file handler for an unusable path"
    warned = _warnings(caplog)
    assert len(warned) == 1, "exactly one warning for the unusable path"
    message = warned[0].getMessage()
    assert target in message, "the warning names the requested path"
    assert "console" in message, "the warning says logging continues on the console"


def test_console_logging_still_works_after_an_unusable_path(root_logger, tmp_path, caplog):
    caplog.set_level(logging.INFO)
    app._setup_logging("INFO", str(tmp_path))   # a directory: unusable
    logging.getLogger("cyber-controller").info("startup continues")
    assert any(r.getMessage() == "startup continues" for r in caplog.records)


def test_main_reaches_the_parser_past_an_unusable_log_file(monkeypatch, root_logger, tmp_path,
                                                            caplog):
    # Ordinary startup after the guard: main() gets past logging setup with a directory as the
    # log file, then the (patched) next step runs instead of a traceback escaping main().
    caplog.set_level(logging.WARNING)
    reached = {}

    def _stop_here():
        reached["install"] = True
        raise SystemExit(0)

    real_parse = app._parse_args
    monkeypatch.setattr(app, "_parse_args",
                        lambda argv: real_parse(["--ui", "web", "--log-file", str(tmp_path)]))
    import src.core.install as install
    monkeypatch.setattr(install, "reconcile", _stop_here)
    with pytest.raises(SystemExit):
        app.main([])
    assert reached.get("install") is True
    assert len(_warnings(caplog)) == 1


# The default log file, its rotation, and what must never be written to it.

REQUEST = '127.0.0.1 - - [11/Nov/2026 21:40:03] "%s" %s %s'
# Not the werkzeug logger: the web app sets that one to WARNING, and a test of the lines a
# library writes has to see them whatever test made an app before it.
LINE = "tests.log-line"


def _log_text(handler):
    handler.flush()
    with open(handler.baseFilename, encoding="utf-8") as fh:
        return fh.read()


def test_default_log_file_is_under_the_user_data_directory():
    from pathlib import Path

    expected = Path.home() / ".cyber-controller" / "logs" / "cyber-controller.log"
    assert app._default_log_file() == expected


def test_the_file_handler_keeps_32_files_of_one_mebibyte(root_logger, tmp_path):
    from src.core import log_files

    handler = app._setup_logging("INFO", str(tmp_path / "logs" / "cc.log"))
    assert isinstance(handler, log_files.KeptLogHandler)
    assert (handler.file_bytes, handler.files) == (1024 * 1024, 32)
    assert handler in root_logger.handlers


def test_unusable_path_returns_no_handler(root_logger, tmp_path):
    assert app._setup_logging("INFO", str(tmp_path)) is None


def test_sign_in_token_never_reaches_the_log_file(root_logger, tmp_path):
    handler = app._setup_logging("INFO", str(tmp_path / "cc.log"))
    logging.getLogger(LINE).info(REQUEST, "GET /desktop-auth?token=abc HTTP/1.1", 302, "-")
    text = _log_text(handler)
    assert "GET /desktop-auth?token=" in text, "the request line itself is still logged"
    assert "abc" not in text


def test_socket_session_ids_never_reach_the_log_file(root_logger, tmp_path):
    handler = app._setup_logging("INFO", str(tmp_path / "cc.log"))
    logging.getLogger(LINE).info(
        REQUEST, "POST /socket.io/?EIO=4&transport=polling&t=PfX1&sid=S3cr3tSid HTTP/1.1", 200, "-")
    logging.getLogger(LINE).info(
        REQUEST, "GET /socket.io/?EIO=4&sid=S3cr3tSid&transport=polling HTTP/1.1", 200, "-")
    text = _log_text(handler)
    assert text.count("/socket.io/?EIO=4") == 2 and "transport=polling" in text
    assert "S3cr3tSid" not in text


def test_network_names_are_not_mistaken_for_session_ids(root_logger, tmp_path):
    handler = app._setup_logging("INFO", str(tmp_path / "cc.log"))
    logging.getLogger("cyber-controller").info("joined ssid=HomeNet bssid=AA:BB:CC:DD:EE:FF")
    assert "ssid=HomeNet bssid=AA:BB:CC:DD:EE:FF" in _log_text(handler)


def test_file_lines_carry_the_date(root_logger, tmp_path):
    import re

    handler = app._setup_logging("INFO", str(tmp_path / "cc.log"))
    logging.getLogger("cyber-controller").info("dated line")
    assert re.search(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", _log_text(handler))


def test_console_lines_are_redacted_too(root_logger, capsys):
    app._setup_logging("INFO", "")
    logging.getLogger(LINE).info(REQUEST, "GET /desktop-auth?token=abc HTTP/1.1", 302, "-")
    err = capsys.readouterr().err
    assert "GET /desktop-auth?token=" in err and "abc" not in err


@pytest.fixture
def stopped_main(monkeypatch):
    """main() runs for real up to the install step, which records the logging state and stops."""
    seen = {}

    def stop():
        seen["handlers"] = [h for h in logging.getLogger().handlers
                            if isinstance(h, logging.FileHandler)]
        raise SystemExit(0)

    import src.core.install as install
    monkeypatch.setattr(install, "reconcile", stop)
    return seen


def test_main_logs_to_the_default_file_when_none_is_named(root_logger, stopped_main):
    before = [h for h in root_logger.handlers if isinstance(h, logging.FileHandler)]
    with pytest.raises(SystemExit):
        app.main(["--ui", "web"])
    (handler,) = [h for h in stopped_main["handlers"] if h not in before]
    assert os.path.samefile(handler.baseFilename, app._default_log_file())


def test_log_file_option_still_names_the_file(root_logger, stopped_main, tmp_path):
    target = tmp_path / "named.log"
    before = [h for h in root_logger.handlers if isinstance(h, logging.FileHandler)]
    with pytest.raises(SystemExit):
        app.main(["--ui", "web", "--log-file", str(target)])
    (handler,) = [h for h in stopped_main["handlers"] if h not in before]
    assert os.path.samefile(handler.baseFilename, target)


def test_main_releases_the_log_file_when_it_returns(root_logger, stopped_main, tmp_path):
    target = tmp_path / "released.log"
    before = list(root_logger.handlers)
    with pytest.raises(SystemExit):
        app.main(["--ui", "web", "--log-file", str(target)])
    assert _file_handlers_added(root_logger, before) == []
    target.unlink()   # on Windows this fails while any handler still holds the file open


def test_terminal_colour_codes_are_not_written_to_the_file(root_logger, tmp_path):
    # The web server colours the request line of every response that is not a plain 200.
    handler = app._setup_logging("INFO", str(tmp_path / "cc.log"))
    logging.getLogger(LINE).info(
        REQUEST, "\x1b[31m\x1b[1mGET /missing HTTP/1.1\x1b[0m", 404, "-")
    text = _log_text(handler)
    assert '"GET /missing HTTP/1.1" 404 -' in text
    assert "\x1b" not in text


# The ring that a report is made from takes out what the file takes out.

def _ring_lines_of(write):
    """The ring's lines that *write* wrote through the logger it is handed, found by that
    logger's name. The ring is the process's own and may be full: here it is."""
    from src.core import diagnostics

    ring = diagnostics.install_ring_handler()
    for number in range(500):
        logging.getLogger("tests.earlier").info("an earlier line %d", number)
    name = f"tests.ring-{secrets.token_hex(4)}"
    write(logging.getLogger(name))
    return [line for line in ring.records() if f" {name}: " in line]


def test_the_ring_and_the_file_keep_no_sign_in_token_or_session_id(root_logger, tmp_path):
    handler = app._setup_logging("INFO", str(tmp_path / "cc.log"))

    def write(line):
        line.info(REQUEST, "POST /socket.io/?EIO=4&sid=abc&x=1 HTTP/1.1", 200, "-")
        line.info(REQUEST, "GET /desktop-auth?token=abc HTTP/1.1", 302, "-")

    ring = _ring_lines_of(write)
    text = _log_text(handler)
    assert len(ring) == 2 and "sid=<redacted>&x=1" in ring[0]
    assert ring[1].endswith('"GET /desktop-auth?token=<redacted> HTTP/1.1" 302 -')
    assert "abc" not in "\n".join(ring)
    assert "sid=<redacted>&x=1" in text and "token=<redacted>" in text and "abc" not in text


@pytest.mark.parametrize("written, kept", [
    ('"GET /desktop-auth?token=abc HTTP/1.1" 302 -',
     '"GET /desktop-auth?token=<redacted> HTTP/1.1" 302 -'),
    ('opened "https://127.0.0.1/?sid=abc" here',
     'opened "https://127.0.0.1/?sid=<redacted>" here'),
    ("opened 'https://127.0.0.1/?token=abc' here",
     "opened 'https://127.0.0.1/?token=<redacted>' here"),
])
def test_a_secret_ends_at_a_space_or_a_quote(written, kept):
    from src.core import diagnostics

    record = logging.LogRecord("x", logging.INFO, __file__, 1, written, None, None)
    assert diagnostics.LogLineFormatter("%(message)s").format(record) == kept


def test_colour_codes_reach_neither_the_ring_nor_the_file_and_stay_on_the_console(
        root_logger, tmp_path, capsys):
    handler = app._setup_logging("INFO", str(tmp_path / "cc.log"))
    coloured = "\x1b[31m\x1b[1;4mGET /missing HTTP/1.1\x1b[0m"

    ring = _ring_lines_of(lambda line: line.info(coloured))
    assert len(ring) == 1 and ring[0].endswith(" GET /missing HTTP/1.1")
    assert "\x1b[" not in _log_text(handler)
    assert coloured in capsys.readouterr().err


def test_console_lines_carry_the_time_and_not_the_date(root_logger, capsys):
    import re

    app._setup_logging("INFO", "")
    logging.getLogger(LINE).info("timed line")
    (line,) = [text for text in capsys.readouterr().err.splitlines() if "timed line" in text]
    assert re.match(r"\d{2}:\d{2}:\d{2}  INFO ", line), line


def test_the_start_puts_the_recent_log_buffer_on_the_root_logger(root_logger):
    from src.core import diagnostics

    ring = diagnostics.install_ring_handler()
    root_logger.removeHandler(ring)
    app._setup_logging("INFO", "")
    assert ring in root_logger.handlers


def test_a_start_that_finds_every_log_file_full_says_so_once_and_writes_nothing_to_a_file(
        root_logger, tmp_path, capsys, monkeypatch):
    from src.core import log_files

    monkeypatch.setattr(log_files, "FILE_BYTES", 100)
    monkeypatch.setattr(log_files, "FILES", 2)
    (tmp_path / "cc-1.log").write_bytes(b"x" * 100)
    (tmp_path / "cc.log").write_bytes(b"y" * 100)

    handler = app._setup_logging("WARNING", str(tmp_path / "cc.log"))
    logging.getLogger(LINE).warning("a line after the start")

    err = capsys.readouterr().err
    assert err.count("The log file is full: 2 files of 100 bytes are kept.") == 1
    assert "a line after the start" in err
    assert (tmp_path / "cc.log").read_bytes() == b"y" * 100
    assert handler.not_written == 1


def test_a_start_that_finds_room_in_the_log_says_nothing_of_a_full_log(root_logger, tmp_path,
                                                                       capsys, monkeypatch):
    from src.core import log_files

    monkeypatch.setattr(log_files, "FILE_BYTES", 100)
    monkeypatch.setattr(log_files, "FILES", 2)
    (tmp_path / "cc-1.log").write_bytes(b"x" * 100)
    (tmp_path / "cc.log").write_bytes(b"y" * 40)

    handler = app._setup_logging("INFO", str(tmp_path / "cc.log"))

    assert not handler.full
    assert "The log file is full" not in capsys.readouterr().err


def test_the_log_file_is_written_in_utf_8(root_logger, tmp_path):
    handler = app._setup_logging("INFO", str(tmp_path / "cc.log"))
    logging.getLogger(LINE).warning("café ✓ ж")

    assert "café ✓ ж" in _log_text(handler)


def test_a_log_file_named_elsewhere_keeps_every_file_there(root_logger, tmp_path, monkeypatch):
    from src.core import log_files

    monkeypatch.setattr(log_files, "FILE_BYTES", 120)
    monkeypatch.setattr(log_files, "FILES", 3)
    (tmp_path / "chosen.txt.1").write_text("an earlier version's\n", encoding="utf-8")
    root_logger.setLevel(logging.INFO)

    handler = app._setup_logging("INFO", str(tmp_path / "chosen.txt"))
    handler.setFormatter(logging.Formatter("%(message)s"))
    for n in range(8):
        logging.getLogger(LINE).warning("line %d %s", n, "x" * 40)

    assert sorted(os.listdir(tmp_path)) == ["chosen-1.txt", "chosen.txt", "chosen.txt.1"]
    assert (tmp_path / "chosen.txt.1").read_text("utf-8") == "an earlier version's\n"
    assert _log_text(handler).splitlines()[-1] == log_files.full_words(3, 120)
    assert handler.full and handler.not_written == 4
