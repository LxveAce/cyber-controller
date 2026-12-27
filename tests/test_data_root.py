"""``CC_DATA_DIR`` moves the app's data folder, and a test run is kept out of a real one.

The doors of test_data_paths follow the variable except for the settings schema default.
"""

from __future__ import annotations

import errno
import io
import json
import logging
import os
import stat
import subprocess
import sys
import uuid
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace

import conftest
import pytest
from conftest import TEST_HOME
from test_data_paths import DOORS, ROOT_NAME, SETTINGS, answers, ask_from, choose

from src import app
from src.core import diagnostics, install, map_tiles
from src.core.backends import sd_backend
from src.core.firmware import registry
from src.core.storage import paths
from src.security import win_acl

ROOT = Path(__file__).resolve().parents[1]
AT_HOME = TEST_HOME / ROOT_NAME

#: These ask the owner where the folder is each time they are asked.
ASKS = {
    "tool_installer.default_tools_dir", "adb_backend.installer_tools_dir", "adb_backend.find_adb",
    "qflipper_tool.default_qflipper_dir", "wordlist_manager.default_wordlist_dir",
    "map_tiles.default_cache_root", "node_provision._lock_dir", "audit_trail.default_path",
    "log_files.folder", "app._default_log_file", "downloads.folder", "flash_core.cache_dir",
    "adb_backend.cache_dir", "map_files_api._camera_folder", "OSWorkService._note_path folder",
    "firmware_files_api offline check", "registry.your_folder",
    "Kept(backups).folder", "Kept(downloads).folder", "Kept(firmware-files).folder",
    "Kept(flock).folder", "Kept(map-exports).folder", "Kept(map-tiles).folder",
    "Kept(rayhunter-downloads).folder", "Kept(releases).folder", "Kept(trails).folder",
    "install.captures_dir", "install.recon_dir", "install.drive_dir", "install.sdr_dir",
    "install.aircraft_dir", "install.alerts_dir", "install.uploads_dir", "install.qm_import_dir",
    "install.config_dir", "vault._dir", "vault._hdr_path", "vault._data_path",
    "physical_key._config_path", "web_lockout._path", "secure_store.container_dir",
    "secure_store._macro_dir", "paths.root", "paths.settings", "paths.ruview-starts",
    "paths.firmware-vault", "paths.macros", "paths.web-secret", "paths.web-auth",
}
#: So do these, but for root on Linux and macOS, whose images go to root's own home.
IMAGES = {"private_cache_dir(sd_images)", "private_cache_dir(os_work)",
          "private_cache_dir(tails_images)", "private_cache_dir(os_*)"}
SCHEMA = {"settings.DEFAULTS vault dir"}


def doors(names) -> dict:
    return {name: DOORS[name] for name in names}


def as_root() -> bool:
    return sys.platform != "win32" and os.geteuid() == 0


def python(*words: str, **changed: str) -> subprocess.CompletedProcess:
    """Run a Python of its own with this test's environment and *changed* on top of it."""
    return subprocess.run([sys.executable, *words], cwd=ROOT, env={**os.environ, **changed},
                          capture_output=True, text=True, encoding="utf-8", timeout=120)


@pytest.fixture(autouse=True)
def _nothing_of_the_machine(monkeypatch):
    ask_from(monkeypatch)
    # A Python started here is read as UTF-8, and on Windows it writes the code page unless told.
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    # An ACL takes a program to set, and no test here is about one.
    monkeypatch.setattr(win_acl, "secure_dir", lambda _path: None)


@pytest.fixture(scope="module", autouse=True)
def _the_home_is_left_as_it_was():
    before = set(AT_HOME.rglob("*")) if AT_HOME.exists() else set()
    yield
    for path in sorted(set(AT_HOME.rglob("*")) - before, reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()


@pytest.fixture
def outside(monkeypatch) -> Path:
    """The home, moved to a folder that lies outside the run's own and is never made."""
    home = Path(conftest._temp_folder_of_the_run()["outer"]) / f"cc-no-home-{uuid.uuid4().hex}"
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    assert Path.home() == home
    yield home
    assert not home.exists()


def test_the_lists_hold_every_door_once():
    assert ASKS | IMAGES | SCHEMA == set(DOORS)
    assert len(ASKS) + len(IMAGES) + len(SCHEMA) == len(DOORS)
    assert {name for name, door in DOORS.items() if door.fixed} == SCHEMA


@pytest.mark.parametrize("names", SETTINGS.values(), ids=SETTINGS)
def test_the_folder_moves_and_a_places_own_variable_still_wins(
        tmp_path, monkeypatch, data_root, names):
    chosen = choose(monkeypatch, tmp_path, names)

    assert answers(data_root, chosen, doors(ASKS)) == {}
    assert answers(AT_HOME if as_root() else data_root, chosen, doors(IMAGES)) == {}
    assert answers(AT_HOME, chosen, doors(SCHEMA)) == {}
    assert map_tiles.web_cache_available() is ("CC_MAP_TILE_DIR" not in chosen)
    if not names:
        check_app_storage(data_root)


def check_app_storage(data_root):
    from src.config import settings
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.security import audit_trail, web_auth
    from src.ui.web.app import create_app

    before = contents(AT_HOME)
    trail = audit_trail.AuditTrail(audit_trail.default_path())
    page, _io = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(), audit=trail)
    try:
        client = page.test_client()
        assert client.get("/api/health", auth=("nobody", "wrong")).status_code == 401
        web_auth.save_web_password("operator", "temporary-password")
        settings.patch_settings({"serial": {"default_baud": 9600}})
        trail.record("start", {})
        assert contents(AT_HOME) == before
        for name in ("settings.json", "web_auth.json", "web_secret.key", "audit-trail.jsonl"):
            assert (data_root / name).stat().st_size > 0, name
    finally:
        page.extensions["cc_begin_close"]()
        page.extensions["cc_finish_close"]()


def test_the_fixture_gives_the_folder_the_owner_answers(data_root):
    assert paths.root() == data_root
    assert not data_root.exists(), "the owner makes nothing"


def test_every_name_follows_a_folder_that_was_chosen_before_the_start(data_root):
    code = """
import json
from src.config import settings
from src.core import install
from src.security import physical_key, secure_store, vault
print(json.dumps([str(install.config_dir()), str(physical_key._config_path()), str(vault._dir()),
                  str(secure_store.container_dir()), settings.DEFAULTS["vault"]["dir"]]))
"""
    done = python("-c", code)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [
        str(data_root / tail) for tail in ("", "access_gate.json", "", "secure", "firmware_vault")]
    assert not data_root.exists(), "loading the app makes nothing"


@pytest.fixture
def no_home(monkeypatch):
    """A system that names no home for this account."""
    def home():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", home)


def test_a_door_under_a_name_asks_for_no_home(no_home):
    assert answers(AT_HOME, {}, doors(SCHEMA)) == {}
    for name in ASKS:
        with pytest.raises(paths.HomeUnknown):
            DOORS[name].ask()


def test_no_home_is_asked_for_below_a_folder_that_was_chosen(no_home, data_root):
    assert paths.root() == data_root
    for place in paths.PLACES:
        assert getattr(paths, place.kind)(place.name) == data_root / place.under, place.name
    for name in paths.KEPT:
        assert paths.kept(name) == data_root / name
    for system in ("Windows", "Linux", "Darwin"):
        kept_in = paths.cache_root(system=system, euid=1000)
        assert os.path.realpath(kept_in) == os.path.realpath(data_root), system
    assert answers(data_root, {}, doors(ASKS)) == {}

    # The storage lock is shared with older releases and still needs the account's home.
    from src.security.macro_storage_owner import storage_fence

    with pytest.raises(RuntimeError, match="Could not determine home directory"):
        with storage_fence():
            pytest.fail("the lock still needs a home")


@pytest.mark.parametrize("names", SETTINGS.values(), ids=SETTINGS)
def test_a_place_with_a_path_of_its_own_asks_for_no_home(no_home, tmp_path, monkeypatch, names):
    chosen = choose(monkeypatch, tmp_path, names)
    for place in paths.PLACES:
        ask = getattr(paths, place.kind)
        if place.variable in chosen:
            assert ask(place.name) == chosen[place.variable]
        else:
            with pytest.raises(paths.HomeUnknown, match="names no home folder.*CC_DATA_DIR"):
                ask(place.name)
    for ask in (paths.root, lambda: paths.kept("trails")):
        with pytest.raises(paths.HomeUnknown):
            ask()


#: Starts the app where neither the environment nor the password database names a home. The web
#: page is built and not served, no port of this computer is looked at, and a running app is not in
#: the way.
START_WITH_NO_HOME = """
import os, sys
for name in ("HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH"):
    os.environ.pop(name, None)
if sys.platform != "win32":
    import pwd
    def unknown(uid):
        raise KeyError(uid)
    pwd.getpwuid = unknown
from pathlib import Path
try:
    sys.exit(f"the home is {Path.home()}")
except RuntimeError:
    pass
from src import app
from src.core.device_manager import DeviceManager
DeviceManager.start_hotplug = lambda self: None
app._acquire_instance_lock = lambda: True
app._message_box = lambda text: None
app.can_show_windows = lambda: False
def built(dm, fe, bus, pool, *_shared, audit, **_how):
    from src.ui.web.app import create_app
    page, _io = create_app(dm, fe, bus, pool, audit=audit)
    print("health", page.test_client().get("/api/health", auth=("admin", "test-pass-123")).status)
    return 0
app._LAUNCHERS["web"] = built
sys.exit(app.main(sys.argv[1:]))
"""


@pytest.mark.parametrize("words, says", [
    (["--gate-status"], "access gate status"), (["--ui", "web", "--no-browser"], "health 200 OK")])
def test_the_app_starts_with_no_home_when_its_folder_was_chosen(data_root, words, says):
    before = contents(TEST_HOME)
    done = python("-c", START_WITH_NO_HOME, *words, CC_WEB_USER="admin",
                  CC_WEB_PASS="test-pass-123")
    assert done.returncode == 0, done.stderr
    assert says in done.stdout
    assert "Traceback" not in done.stderr
    assert (data_root / ".installed_version").is_file()
    assert (data_root / "logs" / "cyber-controller.log").is_file()
    assert contents(TEST_HOME) == before


def test_a_start_with_no_home_and_no_folder_chosen_says_what_is_missing():
    done = python("-c", START_WITH_NO_HOME, "--gate-status")
    assert (done.returncode, done.stdout) == (2, "")
    assert "names no home folder" in done.stderr and "Set CC_DATA_DIR" in done.stderr
    assert "Traceback" not in done.stderr


def test_an_empty_value_is_not_set(monkeypatch):
    for place in paths.PLACES:
        if place.variable:
            monkeypatch.setenv(place.variable, "")
    monkeypatch.setenv(paths.ROOT_VARIABLE, "")

    assert paths.current().moved == {}
    assert answers(AT_HOME, {}) == {}
    assert paths.resolve({"CC_DATA_WITHIN": os.pathsep}, Path.home()).within == ()


@pytest.mark.parametrize("home, value", [
    (PureWindowsPath("C:/Users/kit"), "data"), (PureWindowsPath("C:/Users/kit"), "C:\\"),
    (PureWindowsPath("C:/Users/kit"), "C:data"), (PureWindowsPath("C:/Users/kit"), "\\data"),
    (PureWindowsPath("C:/Users/kit"), "/"), (PureWindowsPath("C:/Users/kit"), "~\\data"),
    # Windows drops the dots and the spaces a name ends in, so each of these is the top of D:.
    (PureWindowsPath("C:/Users/kit"), "D:\\cc\\.."), (PureWindowsPath("C:/Users/kit"), "D:\\ "),
    (PureWindowsPath("C:/Users/kit"), "D:\\..."),
    (PureWindowsPath("C:/Users/kit"), "D:\\cc\\..\\other"),
    (PurePosixPath("/home/kit"), "/data/.."), (PurePosixPath("/home/kit"), "/data/../other"),
    (PurePosixPath("/home/kit"), "data"), (PurePosixPath("/home/kit"), "/"),
    (PurePosixPath("/home/kit"), "~/data"), (PurePosixPath("/home/kit"), "C:\\data"),
])
def test_a_folder_that_is_no_full_path_or_the_top_of_a_drive_is_refused(home, value):
    with pytest.raises(paths.RootRefused) as refused:
        paths.resolve({"CC_DATA_DIR": value}, home)
    assert f'CC_DATA_DIR is set to "{value}"' in str(refused.value)
    assert "the full path of a folder" in str(refused.value)
    assert paths.resolve({}, home).root == home / ROOT_NAME


@pytest.mark.parametrize("words", [["--gate-status"], ["--gate-status", "--log-file", "own.log"]],
                         ids=["the usual log file", "a log file of its own"])
@pytest.mark.parametrize("value", ["data", "C:\\", "/"])
def test_a_start_with_a_refused_folder_says_so_and_ends(tmp_path, monkeypatch, capsys, value,
                                                        words):
    said, handlers = [], list(logging.getLogger().handlers)
    monkeypatch.setattr(app, "_message_box", said.append)
    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setenv("CC_DATA_DIR", value)
    monkeypatch.chdir(tmp_path)
    before = set(TEST_HOME.rglob("*"))

    assert app.main(words) == 2

    sentence, = said
    assert sentence.startswith(f'CC_DATA_DIR is set to "{value}"')
    assert capsys.readouterr().err.strip() == sentence
    assert logging.getLogger().handlers == handlers
    assert set(TEST_HOME.rglob("*")) == before and list(tmp_path.iterdir()) == []


@pytest.fixture
def start(monkeypatch):
    """Start the app as a person does, far enough to log and to leave the note of its version.
    Gives the result and what the person was told."""
    def run(*words: str) -> tuple[int, list[str]]:
        said = []
        monkeypatch.setattr(app, "_message_box", said.append)
        return app.main(list(words)), said

    monkeypatch.setattr(app, "can_show_windows", lambda: True)
    monkeypatch.setattr(app, "_start", lambda *_a: install.reconcile() and 0)
    # A start sets these for the whole run.
    monkeypatch.setattr(install, "_last_reconciliation", None)
    monkeypatch.setattr(diagnostics, "_LOG_FILE", diagnostics._LOG_FILE)
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield run
    root.handlers[:] = handlers
    root.setLevel(level)


def contents(folder: Path) -> dict[str, bytes | None]:
    return {path.relative_to(folder).as_posix(): None if path.is_dir() else path.read_bytes()
            for path in folder.rglob("*")}


#: The file the app leaves in a folder it was given. It lies in folders in use: the name stays.
MARK = "cyber-controller-data.txt"
LOG = "logs/cyber-controller.log"


@pytest.mark.parametrize("words", [[], ["--log-file", "own.log"]],
                         ids=["the usual log file", "a log file of its own"])
@pytest.mark.parametrize("held", ["letter.txt", "Documents/letter.txt", "Downloads/a.bin",
                                  "logs/another-program.log", LOG, "firmware_vault/mine.bin",
                                  "captures/a.pcap", ".installed_version",
                                  *install._STATE_MARKERS])
def test_a_folder_that_holds_other_files_is_refused_and_left_as_it_is(
        tmp_path, monkeypatch, data_root, start, held, words):
    (data_root / held).parent.mkdir(parents=True, exist_ok=True)
    (data_root / held).write_bytes(b"a person's own")
    monkeypatch.chdir(tmp_path)
    before = contents(tmp_path)

    code, said = start(*words)

    assert code == 2
    sentence, = said
    assert sentence.startswith(f'CC_DATA_DIR is set to "{data_root}"')
    assert held.split("/")[0] in sentence and "a new or empty folder" in sentence
    assert contents(tmp_path) == before


@pytest.mark.parametrize("words", [[], ["--log-file", "own.log"]],
                         ids=["the usual log file", "a log file of its own"])
@pytest.mark.parametrize("version", [None, "1.0.0", "Other editor 4.1"])
def test_another_programs_folder_keeps_every_byte(
        tmp_path, monkeypatch, data_root, start, version, words):
    data_root.mkdir()
    (data_root / "project.txt").write_text("another program's", encoding="utf-8")
    (data_root / "settings.json").write_text('{"theme": "light"}', encoding="utf-8")
    if version:
        (data_root / ".installed_version").write_text(version, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    before = contents(tmp_path)

    code, said = start(*words)

    assert code == 2
    assert f'put an empty file named "{MARK}" in it' in said[0]
    assert contents(tmp_path) == before


@pytest.mark.parametrize("below", ["", "data", "deep/data"])
def test_a_path_that_goes_through_a_file_is_refused_and_the_file_is_named(
        tmp_path, monkeypatch, start, below):
    file = tmp_path / "notes.txt"
    file.write_bytes(b"a file")
    monkeypatch.setenv("CC_DATA_DIR", str(file / below))

    code, said = start()

    assert code == 2
    assert said[0].startswith(f'CC_DATA_DIR is set to "{file / below}", ')
    assert f'"{file}" is a file' in said[0]
    assert contents(tmp_path) == {"notes.txt": b"a file"}


@pytest.mark.parametrize("words", [[], ["--log-file", "own.log"]],
                         ids=["the usual log file", "a log file of its own"])
def test_a_folder_this_account_may_not_read_is_refused(
        tmp_path, monkeypatch, data_root, start, words):
    def listdir(path):
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    data_root.mkdir()
    # Only the module under test asks through this: the names of ``os`` are used by Path too.
    monkeypatch.setattr(install, "os", SimpleNamespace(**{**vars(os), "listdir": listdir}))
    monkeypatch.chdir(tmp_path)

    code, said = start(*words)

    assert code == 2
    assert "which cannot be read as a folder: Permission denied" in said[0]
    assert contents(tmp_path) == {"data": None}


def test_a_new_folder_below_folders_that_are_not_there_yet_is_taken(
        tmp_path, monkeypatch, start):
    monkeypatch.setenv("CC_DATA_DIR", str(tmp_path / "new" / "deep" / "data"))
    assert start() == (0, [])
    assert (tmp_path / "new" / "deep" / "data" / ".installed_version").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has a path with no top")
def test_a_folder_on_a_drive_that_is_not_there_is_refused():
    top = next(f"{letter}:\\" for letter in "ZYXWVUTSRQPONMLKJIHGFED" if not os.path.lexists(
        f"{letter}:\\"))
    with pytest.raises(paths.RootRefused) as refused:
        install.take_folder(Path(top, "cc"))
    assert f'there is no "{top}"' in str(refused.value)


def test_a_folder_behind_a_link_that_leads_nowhere_is_refused(tmp_path, data_root, start):
    try:
        data_root.symlink_to(tmp_path / "gone", target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        # A junction takes no right that an ordinary account does not have.
        import _winapi
        (tmp_path / "gone").mkdir()
        _winapi.CreateJunction(str(tmp_path / "gone"), str(data_root))
        (tmp_path / "gone").rmdir()

    code, said = start()

    assert code == 2
    assert f'"{data_root}" is not a folder' in said[0]
    assert not (tmp_path / "gone").exists()


@pytest.mark.parametrize("words", [[], ["--log-file", "own.log"]],
                         ids=["the usual log file", "a log file of its own"])
@pytest.mark.parametrize("made", [False, True], ids=["a new folder", "an empty folder"])
def test_a_new_or_empty_folder_becomes_the_apps_and_is_taken_again(
        tmp_path, monkeypatch, data_root, start, made, words):
    monkeypatch.chdir(tmp_path)
    if made:
        data_root.mkdir()
    assert start(*words) == (0, [])
    mark = (data_root / MARK).read_text(encoding="utf-8")
    assert "Cyber Controller" in mark and mark.count("\n") == 1 and mark.endswith("\n")
    assert (data_root / LOG).exists() is not bool(words)
    (data_root / "letter.txt").write_text("put here later", encoding="utf-8")
    assert start(*words) == (0, [])
    assert (data_root / MARK).read_text(encoding="utf-8") == mark


@pytest.mark.parametrize("words", [[], ["--log-file", "own.log"]],
                         ids=["the usual log file", "a log file of its own"])
def test_the_mark_is_made_before_the_app_writes_anything_else(
        tmp_path, monkeypatch, data_root, start, words):
    monkeypatch.chdir(tmp_path)
    found, set_up = [], app._setup_logging
    monkeypatch.setattr(app, "_setup_logging",
                        lambda *how: found.append(contents(tmp_path)) or set_up(*how))
    assert start(*words) == (0, [])
    assert found == [{"data": None, f"data/{MARK}": (data_root / MARK).read_bytes()}]


def test_a_folder_with_the_mark_is_taken(data_root, start):
    data_root.mkdir()
    (data_root / MARK).write_bytes(b"")
    (data_root / "letter.txt").write_bytes(b"")
    assert start()[0] == 0
    assert (data_root / MARK).read_bytes() == b""


def test_a_project_the_app_was_told_to_log_into_stays_a_strangers(
        tmp_path, monkeypatch, data_root, start):
    project = tmp_path / "project"
    (project / LOG).parent.mkdir(parents=True)
    (project / ".installed_version").write_text("1.0.0", encoding="utf-8")
    assert start("--log-file", str(project / LOG)) == (0, [])
    assert (project / LOG).is_file()
    before = contents(project)

    monkeypatch.setenv("CC_DATA_DIR", str(project))
    assert start()[0] == 2
    assert contents(project) == before


@pytest.mark.parametrize("made", [False, True], ids=["a new folder", "an empty folder"])
def test_a_start_that_is_overtaken_by_another_takes_the_folder_too(
        monkeypatch, data_root, start, made):
    if made:
        data_root.mkdir()
    listdir, first = os.listdir, []

    def overtaken(path):
        try:
            return listdir(path)
        finally:
            if not first:
                first.append(path)
                install.take_folder(data_root)

    monkeypatch.setattr(install, "os", SimpleNamespace(**{**vars(os), "listdir": overtaken}))
    assert start() == (0, [])
    assert first and "Cyber Controller" in (data_root / MARK).read_text(encoding="utf-8")


def test_two_starts_at_the_same_moment_both_take_a_new_folder(data_root):
    code = ("import sys\nfrom src import app\n"
            "app._message_box = lambda text: None\napp.can_show_windows = lambda: False\n"
            "print('ready', flush=True)\nsys.stdin.readline()\n"
            "sys.exit(app.main(['--gate-status']))")
    starts = [subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               encoding="utf-8") for _ in range(2)]
    try:
        assert [one.stdout.readline() for one in starts] == ["ready\n"] * 2
        for one in starts:
            one.stdin.write("\n")
            one.stdin.flush()
        said = [one.communicate(timeout=120) for one in starts]
    finally:
        for one in starts:
            one.kill()
            one.wait()
    assert [one.returncode for one in starts] == [0, 0], said
    assert "Cyber Controller" in (data_root / MARK).read_text(encoding="utf-8")


class FullDrive(io.FileIO):
    def write(self, _data):
        raise OSError(errno.ENOSPC, "No space left on device")


def may_not_write(path, *_how, **_more):
    raise PermissionError(errno.EACCES, "Permission denied", str(path))


@pytest.mark.parametrize("made", [False, True], ids=["a new folder", "an empty folder"])
@pytest.mark.parametrize("opened, why", [
    (may_not_write, "Permission denied"),
    (lambda path, mode, **how: io.TextIOWrapper(io.BufferedWriter(FullDrive(path, mode)), **how),
     "No space left on device")], ids=["read-only", "full"])
def test_a_folder_the_app_cannot_mark_is_refused_with_the_reason(
        tmp_path, monkeypatch, data_root, start, made, opened, why):
    if made:
        data_root.mkdir()
    monkeypatch.chdir(tmp_path)
    before = {"data": None, **contents(tmp_path)}

    with monkeypatch.context() as patched:
        patched.setattr(install, "open", opened, raising=False)
        for words in ([], ["--log-file", "own.log"]):
            code, said = start(*words)
            assert code == 2
            assert said[0].startswith(f'CC_DATA_DIR is set to "{data_root}", ')
            assert f'cannot make its file "{MARK}": {why}' in said[0]
            assert contents(tmp_path) == before

    assert start() == (0, [])


def tell_of_a_link(monkeypatch, link: Path) -> None:
    """The file *link* is a link to who asks. Many accounts of Windows may not make a real one."""
    islink = os.path.islink
    monkeypatch.setattr(os.path, "islink", lambda path: Path(path) == link or islink(path))


@pytest.mark.parametrize("kind", ["folder", "link", "what is told to be a link"])
def test_the_name_of_the_mark_on_something_else_proves_nothing(
        tmp_path, monkeypatch, data_root, start, kind):
    mark = data_root / MARK
    data_root.mkdir()
    if kind == "folder":
        mark.mkdir()
    elif kind != "link":
        mark.write_bytes(b"")
        tell_of_a_link(monkeypatch, mark)
    else:
        (tmp_path / "elsewhere").write_bytes(b"")
        try:
            mark.symlink_to(tmp_path / "elsewhere")
        except OSError:
            pytest.skip("this account may not make a link")
    before = contents(tmp_path)

    code, said = start()

    assert code == 2 and said[0].startswith(f'CC_DATA_DIR is set to "{data_root}"')
    assert contents(tmp_path) == before


@pytest.mark.parametrize("kind", ["folder", "what is told to be a link"])
def test_what_comes_under_the_name_of_the_mark_meanwhile_is_never_replaced(
        tmp_path, monkeypatch, data_root, start, kind):
    data_root.mkdir()
    # It comes between the look into the folder and the making of the mark.
    monkeypatch.setattr(install, "os", SimpleNamespace(**{**vars(os), "listdir": lambda _path: []}))
    if kind == "folder":
        (data_root / MARK).mkdir()
    else:
        (data_root / MARK).write_bytes(b"a person's own")
        tell_of_a_link(monkeypatch, data_root / MARK)
    before = contents(tmp_path)

    code, said = start()

    assert code == 2 and f'cannot make its file "{MARK}"' in said[0]
    assert contents(tmp_path) == before


def test_a_folder_of_the_apps_with_no_log_is_taken_once_it_is_marked(data_root, start):
    data_root.mkdir()
    (data_root / "settings.json").write_text('{"ui": {"theme": "dark"}}', encoding="utf-8")
    code, said = start()
    assert code == 2
    assert f'put an empty file named "{MARK}" in it' in said[0]

    (data_root / MARK).touch()

    assert start() == (0, [])
    assert install.snapshot().outcome == "legacy", "what an old folder needs is still done"
    assert install.installed_version() == install.__version__
    assert (data_root / "settings.json").read_text(encoding="utf-8") == '{"ui": {"theme": "dark"}}'


def test_the_usual_folder_is_not_asked_what_it_holds(tmp_path, monkeypatch, start):
    home = tmp_path / "home"
    (home / ROOT_NAME).mkdir(parents=True)
    (home / ROOT_NAME / "letter.txt").write_bytes(b"")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    assert start() == (0, [])
    assert set(contents(home / ROOT_NAME)) == {"letter.txt", ".installed_version", "logs", LOG}


def test_a_chosen_folder_that_was_set_aside_is_begun_again_as_the_apps(
        tmp_path, monkeypatch, data_root, start):
    monkeypatch.chdir(tmp_path)
    assert start("--log-file", "own.log") == (0, [])
    profiles = registry.your_folder()
    assert profiles == data_root / "firmware-profiles"
    profiles.mkdir()
    (profiles / "mine.json").write_bytes(b"{}")
    aside = install.backup_config_dir()
    install.record_version()
    assert (aside / "firmware-profiles" / "mine.json").read_bytes() == b"{}"
    assert not profiles.exists()
    assert (aside / MARK).is_file() and (data_root / MARK).is_file()
    assert start("--log-file", "own.log") == (0, [])


def test_the_usual_folder_gets_no_mark_when_it_is_set_aside(tmp_path, monkeypatch):
    usual = tmp_path / ROOT_NAME
    usual.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    assert install.backup_config_dir().is_dir()
    assert not usual.exists()


def test_settings_put_back_to_their_defaults_stay_in_a_folder_that_was_moved(tmp_path, data_root):
    home = tmp_path / "home"
    home.mkdir()
    code = """
import json
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.ui.web.app import create_app
app, _io = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                      host_shell_loopback=True)
client = app.test_client()
with client.session_transaction() as session:
    session.update(authenticated=True, csrf="tok",
                   cred_gen=app.extensions["cc_web_credentials"].generation)
def vault(answer):
    return answer.get_json()["settings"]["vault"]
def save(folder):
    return vault(client.post("/api/settings", json={"vault": {"dir": folder}},
                             headers={"X-CSRF-Token": "tok"}))
first = vault(client.get("/api/settings"))
print(json.dumps([first, save(first["dir"] + "-of-mine"), save(first["default_dir"])]))
"""
    done = python("-c", code, HOME=str(home), USERPROFILE=str(home), CC_WEB_USER="admin",
                  CC_WEB_PASS="test-pass-123", CC_GATE_CONFIG=str(tmp_path / "gate.json"))
    assert done.returncode == 0, done.stderr
    usual = str(data_root / "firmware_vault")
    assert json.loads(done.stdout) == [
        {"dir": usual, "default_dir": usual},
        {"dir": usual + "-of-mine", "default_dir": usual},
        {"dir": usual, "default_dir": usual}]
    assert not (home / ROOT_NAME).exists()


def test_a_refused_folder_is_told_before_the_app_is_loaded_far_enough_to_fail(monkeypatch):
    # A module that asks for a path while ``app`` itself is loaded would end in a traceback.
    code = ("import sys\nfrom src import app\n"
            "app._message_box = lambda text: None\napp.can_show_windows = lambda: False\n"
            "sys.exit(app.main(['--gate-status']))")
    done = python("-c", code, CC_DATA_DIR="data")
    assert (done.returncode, done.stdout) == (2, "")
    assert done.stderr.startswith('CC_DATA_DIR is set to "data"')
    assert "Traceback" not in done.stderr


def test_a_home_outside_the_run_is_refused_at_every_door(outside):
    with pytest.raises(paths.RootOutside, match="CC_DATA_WITHIN"):
        paths.root()
    for name in ASKS | (set() if as_root() else IMAGES):
        with pytest.raises(paths.RootOutside):
            pytest.fail(f"{name} gave {DOORS[name].ask()}")


def test_a_python_a_test_starts_is_held_to_the_run_too(outside):
    done = python("-c", "from src.core.storage import paths; print(paths.root())")
    assert done.returncode != 0 and done.stdout == ""
    assert "RootOutside" in done.stderr


def test_a_folder_a_test_names_is_held_to_the_run_and_a_places_own_is_not(monkeypatch, outside):
    monkeypatch.setenv("CC_DATA_DIR", str(outside / "data"))
    with pytest.raises(paths.RootOutside):
        paths.root()
    with pytest.raises(paths.RootOutside):
        paths.dir("vault")
    monkeypatch.setenv("CC_DATA_DIR", str(AT_HOME))
    monkeypatch.setenv("CC_TOOLS_DIR", str(outside / "tools"))
    assert paths.dir("tools") == outside / "tools"


def test_the_way_out_of_a_folder_does_not_pass_the_limit():
    limit = {"CC_DATA_WITHIN": "/run/own"}
    for inside in ("/run/own", "/run/own/data"):
        assert str(paths.resolve({**limit, "CC_DATA_DIR": inside},
                                 PurePosixPath("/home/kit")).root) == inside
    for past in ("/run/own/../other", "/run/owner", "/run"):
        with pytest.raises(paths.RootOutside):
            paths.resolve(limit, PurePosixPath(past))


def test_a_run_as_root_keeps_its_images_in_the_run(monkeypatch, tmp_path, outside):
    run = conftest._temp_folder_of_the_run()["run"]
    for system in ("Linux", "Darwin"):
        assert paths.cache_root(system=system, euid=0).is_relative_to(run)

    monkeypatch.setattr(paths, "own_home", lambda _uid: str(outside))
    for system in ("Linux", "Darwin"):
        with pytest.raises(paths.RootOutside):
            paths.cache_root(system=system, euid=0)


def test_the_limit_is_the_folders_of_the_run():
    folders = conftest._temp_folder_of_the_run()
    assert folders["run"] in folders["within"]
    assert os.environ["CC_DATA_WITHIN"] == os.pathsep.join(folders["within"])
    assert paths.current().within == tuple(map(Path, folders["within"]))


def run_alone(folder: Path, source: str, *words: str, **changed: str
              ) -> subprocess.CompletedProcess:
    """Run a test file of *source* that does not import ``conftest`` itself. That import would
    load the file a second time and set the limit again."""
    written = folder / "test_first.py"
    written.write_text(source, encoding="utf-8")
    search = os.pathsep.join((str(ROOT), str(ROOT / "tests")))
    return python("-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest", "-o",
                  "addopts=", f"--rootdir={folder}", *words, str(written), PYTHONPATH=search,
                  **changed)


def test_a_run_that_is_told_where_to_work_may_keep_data_there(tmp_path):
    # Its folder for ``tmp_path`` lies outside its own. What the shell left set goes all the same.
    base = f"--basetemp={tmp_path / 'base'}"
    left = {"CC_DATA_DIR": "left-set", "CC_DATA_WITHIN": str(tmp_path / "left-set")}
    done = python("-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=", base,
                  "tests/test_data_root.py::test_the_fixture_gives_the_folder_the_owner_answers",
                  "tests/test_data_root.py::test_the_limit_is_the_folders_of_the_run", **left)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 passed" in done.stdout

    done = run_alone(tmp_path, "from src.core.storage import paths\n\n\n"
                               "def test_first(data_root):\n"
                               "    assert paths.root() == data_root\n", base, **left)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "1 passed" in done.stdout


def test_a_test_that_moves_the_folder_fixes_no_name_for_the_run(tmp_path):
    done = run_alone(tmp_path, """
from src.core.storage import paths


def test_first(data_root):
    from src.core import install
    from src.security import physical_key, secure_store, vault
    assert install.config_dir() == vault._dir() == data_root
    assert physical_key._config_path().parent == secure_store.container_dir().parent == data_root


def test_next():
    from src.core import install
    from src.security import physical_key, secure_store, vault
    assert install.config_dir() == vault._dir() == paths.root()
    assert physical_key._config_path().parent == secure_store.container_dir().parent == paths.root()
""")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 passed" in done.stdout


@pytest.fixture(params=["Linux", "Darwin"])
def folders(request, monkeypatch, tmp_path):
    """Linux and macOS, for the account 1000. The folders are real ones below ``srv``. Who owns
    them and who may write in them is told: root and no one else, unless ``told`` says otherwise.
    The app's folder is ``shared/ace/data``, and it and ``ace`` are the account's own."""
    srv = Path(os.path.realpath(tmp_path)) / "srv"
    ace = srv / "shared" / "ace"
    data = ace / "data"
    data.mkdir(parents=True)
    told = {ace: (0o700, 1000), data: (0o700, 1000)}
    asked, made, euid = [], [], {"uid": 1000}
    real_lstat, real_mkdir = os.lstat, os.mkdir

    def lstat(path):
        real_lstat(path)
        asked.append(Path(path))
        mode, uid = told.get(Path(path), (0o700, euid["uid"]) if Path(path) in made
                             else (0o755, 0))
        return SimpleNamespace(st_mode=mode if stat.S_IFMT(mode) else stat.S_IFDIR | mode,
                               st_uid=uid)

    def mkdir(path, mode=0o777):
        real_mkdir(path, mode)
        made.append(Path(path))

    real_root = tmp_path / "roots-own"
    real_root.mkdir()
    told[Path(os.path.realpath(real_root))] = (0o700, 0)
    monkeypatch.setattr(sd_backend, "platform", SimpleNamespace(system=lambda: request.param))
    monkeypatch.setattr(sd_backend, "_own_home", lambda _uid: str(real_root))
    monkeypatch.setattr(sd_backend, "_CACHES_ANNOUNCED", set())
    monkeypatch.setattr(os, "geteuid", lambda: euid["uid"], raising=False)
    # Only the module under test asks through these: the names of ``os`` are used by Path too.
    monkeypatch.setattr(sd_backend, "os", SimpleNamespace(**{**vars(os), "lstat": lstat,
                                                             "mkdir": mkdir}))
    monkeypatch.setenv("CC_DATA_DIR", str(data))
    return SimpleNamespace(srv=srv, shared=srv / "shared", ace=ace, data=data, told=told,
                           asked=asked, made=made, euid=euid, roots_own=real_root)


def images() -> Path:
    return Path(sd_backend.private_cache_dir("sd_images", lambda _line: None))


@pytest.mark.parametrize("where, mode, uid, says", [
    ("shared", 0o777, 0, "it can be written by others (mode 777)"),
    ("shared", 0o775, 0, "it can be written by its group (mode 775)"),
    # This bit gives new files the folder's group. It keeps nobody from renaming one.
    ("shared", 0o2775, 0, "it can be written by its group (mode 2775)"),
    ("shared", 0o755, 1002, "it belongs to user 1002, not 1000"),
    ("shared", 0o1777, 1002, "it belongs to user 1002, not 1000"),
    ("shared", stat.S_IFLNK | 0o777, 0, "it is a link"),
    ("srv", 0o777, 0, "it can be written by others (mode 777)"),
    ("ace", 0o777, 1000, "it can be written by others (mode 777)"),
    ("data", 0o777, 1000, "it can be written by others (mode 777)"),
    ("data", 0o1777, 1000, "it can be written by others (mode 1777)"),
    ("data", 0o755, 0, "it belongs to user 0, not 1000"),
])
def test_images_are_refused_below_a_chosen_folder_another_account_can_swap(
        folders, where, mode, uid, says):
    folders.told[getattr(folders, where)] = (mode, uid)

    with pytest.raises(ValueError) as refused:
        images()

    words = str(refused.value)
    assert words.startswith(f"refusing the image folder {getattr(folders, where)}: {says}; ")
    assert "CC_DATA_DIR" in words
    assert folders.made == []


@pytest.mark.parametrize("where, mode, uid", [
    ("shared", 0o755, 0), ("shared", 0o755, 1000), ("shared", 0o1777, 0),
    ("ace", 0o755, 0), ("ace", 0o1777, 0), ("ace", 0o1775, 1000),
], ids=["the system's", "the person's", "a shared one with the sticky bit", "a mount of the system",
        "the temp folder", "the person's own with the sticky bit"])
def test_images_are_kept_below_a_chosen_folder_no_other_account_can_swap(
        folders, where, mode, uid):
    folders.told[getattr(folders, where)] = (mode, uid)

    assert images() == folders.data / "sd_images"

    above = list(reversed(folders.data.parents))
    assert folders.asked[:len(above)] == above, "from the top down, before anything is made"
    assert folders.made == [folders.data / "sd_images"]


@pytest.mark.parametrize("where", ["ace", "data"])
def test_the_folder_below_a_sticky_one_has_to_be_the_persons_or_the_systems(folders, where):
    # The sticky bit keeps an account from renaming what is another's, not from being there first.
    below = getattr(folders, where)
    folders.told[below.parent] = (0o1777, 0)
    folders.told[below] = (0o700, 1002)

    with pytest.raises(ValueError) as refused:
        images()

    assert f"refusing the image folder {below}: it belongs to user 1002" in str(refused.value)
    assert folders.made == []


def test_no_folder_above_the_home_is_asked_when_none_was_chosen(monkeypatch, folders):
    monkeypatch.delenv("CC_DATA_DIR")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(folders.ace))
    folders.told[folders.shared] = (0o777, 1002)

    assert images() == folders.ace / ROOT_NAME / "sd_images"
    assert folders.shared not in folders.asked

    folders.told[folders.ace] = (0o755, 0)
    with pytest.raises(ValueError, match="belongs to user 0, not 1000; remove write for group"):
        images()


def test_root_goes_by_its_own_home_whatever_folder_was_chosen(folders):
    folders.euid["uid"] = 0
    folders.told[folders.srv.parent] = (0o777, 1002)  # above both the chosen folder and that home

    assert images() == Path(os.path.realpath(folders.roots_own)) / ROOT_NAME / "sd_images"
    assert folders.srv.parent not in folders.asked
