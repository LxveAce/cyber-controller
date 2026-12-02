"""ADB download restrictions, platform selection and version checks use fake network and
process calls.
"""

import sys
import threading
import time

import pytest

adb = pytest.importorskip("src.core.backends.adb_backend")


@pytest.mark.parametrize("answer, expected", [
    (0, 0), (7, 7), (127, 127), (-3, -1), (-2, -2),
])
def test_adb_uses_the_owned_runner_and_keeps_its_result(monkeypatch, answer, expected):
    seen = []

    def run(argv, on_line, **options):
        seen.append((argv, options))
        on_line("adb row")
        return answer

    monkeypatch.setattr(adb.tool_process, "run", run)
    lines = []
    argv = [sys.executable, "-c", "pass"]
    code, output = adb._run_adb(argv, lines.append)
    assert code == expected
    assert output == "adb row"
    assert seen[0][0] == argv
    assert seen[0][1]["whole"] == 120
    assert lines[0] == "adb row"


def test_adb_quiet_uses_the_owned_runner(monkeypatch):
    seen = []

    def run(argv, on_line, **options):
        seen.append(options)
        on_line("device ready")
        return 0

    monkeypatch.setattr(adb.tool_process, "run", run)
    assert adb._run_adb_quiet([sys.executable, "-c", "pass"]) == (0, "device ready")
    assert seen[0]["whole"] == 30


def test_adb_does_not_accept_a_tree_not_seen_gone(monkeypatch):
    def run(argv, on_line, **options):
        on_line(adb.tool_process.RunnerNotice(f"[note] {adb.tool_process.NOT_SEEN_GONE}"))
        return 0

    monkeypatch.setattr(adb.tool_process, "run", run)
    lines = []
    code, output = adb._run_adb([sys.executable, "-c", "pass"], lines.append)
    assert code == -1 and output == ""
    assert adb.tool_process.NOT_SEEN_GONE in lines[-1]


def test_adb_captured_output_excludes_runner_notices(monkeypatch):
    def run(argv, on_line, **options):
        on_line("adb row")
        on_line(adb.tool_process.RunnerNotice(
            "[ended] adb ran for 30 seconds, so the app ended it."))
        return adb.tool_process.TIMED_OUT

    monkeypatch.setattr(adb.tool_process, "run", run)
    code, output = adb._run_adb([sys.executable, "-c", "pass"], lambda _line: None)
    assert code == -1 and output == "adb row"


@pytest.mark.parametrize("host,ok", [
    ("github.com", True),
    ("api.github.com", True),
    ("x.githubusercontent.com", True),
    ("kali.download", False),  # Allowed for sd_backend only.
    ("foo.kali.download", False),
    ("evil.com", False),
    (None, False),
])
def test_host_allowed(host, ok):
    assert adb._host_allowed(host) is ok


def _set_platform(monkeypatch, system, machine):
    monkeypatch.setattr(adb.platform, "system", lambda: system)
    monkeypatch.setattr(adb.platform, "machine", lambda: machine)


def test_pick_asset_matches_os_and_arch(monkeypatch):
    _set_platform(monkeypatch, "Linux", "x86_64")
    assets = [{"name": "rayhunter-linux-x86_64.zip", "browser_download_url": "u1"}]
    assert adb._pick_platform_asset(assets)["browser_download_url"] == "u1"


def test_pick_asset_os_mismatch_returns_none(monkeypatch):
    _set_platform(monkeypatch, "Windows", "x86_64")
    assets = [{"name": "rayhunter-linux-x86_64.zip", "browser_download_url": "u1"}]
    assert adb._pick_platform_asset(assets) is None


def test_pick_asset_prefers_more_specific_arch(monkeypatch):
    _set_platform(monkeypatch, "Linux", "arm64")
    assets = [
        {"name": "app-linux-arm.zip", "browser_download_url": "arm"},
        {"name": "app-linux-aarch64.zip", "browser_download_url": "aarch64"},
    ]
    # arch order for arm64 is [aarch64, arm64, arm] -> aarch64 scores highest.
    assert adb._pick_platform_asset(assets)["browser_download_url"] == "aarch64"


def test_pick_asset_ignores_non_zip(monkeypatch):
    _set_platform(monkeypatch, "Linux", "x86_64")
    assert adb._pick_platform_asset([{"name": "notes-linux-x86_64.txt"}]) is None


def test_pick_asset_empty_list(monkeypatch):
    _set_platform(monkeypatch, "Linux", "x86_64")
    assert adb._pick_platform_asset([]) is None


# RayHunter v0.11.2 uses macos-intel and macos-arm for its Mac assets.
_RAYHUNTER_ASSETS = [
    {"name": "rayhunter-v0.11.2-linux-aarch64.zip", "browser_download_url": "linux-aarch64"},
    {"name": "rayhunter-v0.11.2-linux-armv7.zip", "browser_download_url": "linux-armv7"},
    {"name": "rayhunter-v0.11.2-linux-x64.zip", "browser_download_url": "linux-x64"},
    {"name": "rayhunter-v0.11.2-macos-arm.zip", "browser_download_url": "macos-arm"},
    {"name": "rayhunter-v0.11.2-macos-intel.zip", "browser_download_url": "macos-intel"},
    {"name": "rayhunter-v0.11.2-windows-x86_64.zip", "browser_download_url": "windows-x86_64"},
]


def test_pick_asset_intel_mac_gets_macos_intel(monkeypatch):
    # Intel Macs report x86_64 but the asset says macos-intel.
    _set_platform(monkeypatch, "Darwin", "x86_64")
    got = adb._pick_platform_asset(_RAYHUNTER_ASSETS)
    assert got is not None and got["browser_download_url"] == "macos-intel"


def test_pick_asset_apple_silicon_gets_macos_arm(monkeypatch):
    _set_platform(monkeypatch, "Darwin", "arm64")
    got = adb._pick_platform_asset(_RAYHUNTER_ASSETS)
    assert got is not None and got["browser_download_url"] == "macos-arm"


def test_pick_asset_windows_x64_gets_windows(monkeypatch):
    _set_platform(monkeypatch, "Windows", "AMD64")  # platform.machine() -> "AMD64" on Windows
    got = adb._pick_platform_asset(_RAYHUNTER_ASSETS)
    assert got is not None and got["browser_download_url"] == "windows-x86_64"


def test_pick_asset_linux_x64_gets_linux_x64(monkeypatch):
    _set_platform(monkeypatch, "Linux", "x86_64")
    got = adb._pick_platform_asset(_RAYHUNTER_ASSETS)
    assert got is not None and got["browser_download_url"] == "linux-x64"


def _patch_versions(monkeypatch, installed, latest_tag):
    monkeypatch.setattr(adb, "installed_version", lambda *a, **k: installed)
    monkeypatch.setattr(adb, "latest_version", lambda *a, **k: (latest_tag, "url"))


def test_check_version_equal_no_update(monkeypatch):
    _patch_versions(monkeypatch, "v1.2", "1.2")
    assert adb.check_version(lambda _l: None)["update_available"] is False


def test_check_version_differ_update(monkeypatch):
    _patch_versions(monkeypatch, "1.0", "2.0")
    assert adb.check_version(lambda _l: None)["update_available"] is True


def test_check_version_no_installed(monkeypatch):
    _patch_versions(monkeypatch, None, "2.0")
    assert adb.check_version(lambda _l: None)["update_available"] is False


def test_check_version_no_latest(monkeypatch):
    _patch_versions(monkeypatch, "1.0", None)
    assert adb.check_version(lambda _l: None)["update_available"] is False


def test_latest_version_unknown_profile():
    assert adb.latest_version("does-not-exist") == (None, None)


def test_adb_profiles_has_rayhunter():
    assert adb.ADB_PROFILES["rayhunter"]["repo"] == "EFForg/rayhunter"


def _stub_manual_env(monkeypatch, tmp_path, push, config_exists=True, probe_reply=None):
    """Use a real daemon file with a fake shell and push. Override probe_reply to
    simulate a config check that returns neither EXISTS nor MISSING. Other shell calls
    succeed.
    """
    daemon = tmp_path / "rayhunter-daemon"
    daemon.write_bytes(b"\x7fELF fake daemon")

    marker = "EXISTS" if config_exists else "MISSING"

    def fake_shell(command, on_line, serial=None):
        if "test -f" in command:
            return probe_reply if probe_reply is not None else (0, marker)
        return (0, "")

    monkeypatch.setattr(adb, "adb_shell", fake_shell)
    monkeypatch.setattr(adb, "adb_push", push)
    return str(daemon)


def test_install_manual_fails_when_init_push_fails(monkeypatch, tmp_path):
    # The init script starts the daemon at boot, so its failure invalidates the install.
    def push(local, remote, on_line, serial=None):
        return 7 if remote == adb._DEVICE_INIT else 0

    daemon = _stub_manual_env(monkeypatch, tmp_path, push, config_exists=True)
    log = []
    rc = adb.install_manual(daemon, log.append, serial="X")
    assert rc == 7, "a failed init-script push must propagate a non-zero rc"
    assert "complete" not in "\n".join(log).lower(), "must not claim success"


def test_install_manual_fails_when_config_push_fails(monkeypatch, tmp_path):
    def push(local, remote, on_line, serial=None):
        return 4 if remote == adb._DEVICE_CONFIG else 0

    daemon = _stub_manual_env(monkeypatch, tmp_path, push, config_exists=False)
    log = []
    rc = adb.install_manual(daemon, log.append, serial="X")
    assert rc == 4
    assert "complete" not in "\n".join(log).lower()


def test_install_manual_success_when_all_pushes_ok(monkeypatch, tmp_path):
    daemon = _stub_manual_env(monkeypatch, tmp_path,
                              lambda l, r, on_line, serial=None: 0, config_exists=False)
    log = []
    rc = adb.install_manual(daemon, log.append, serial="X")
    assert rc == 0
    assert "complete" in "\n".join(log).lower()


def test_install_manual_pushes_config_when_probe_indeterminate(monkeypatch, tmp_path):
    # The transport can drop out after the binary transfer. An inconclusive probe cannot
    # establish that the config exists, so the installer must supply a default.
    pushed = []

    def push(local, remote, on_line, serial=None):
        pushed.append(remote)
        return 0

    daemon = _stub_manual_env(monkeypatch, tmp_path, push,
                              probe_reply=(1, "error: device offline"))
    log = []
    rc = adb.install_manual(daemon, log.append, serial="X")
    assert rc == 0
    assert adb._DEVICE_CONFIG in pushed, "an indeterminate probe must push the config, not skip it"
    assert "skipping" not in "\n".join(log).lower()


def test_install_manual_indeterminate_probe_config_push_failure_propagates(monkeypatch, tmp_path):
    # The daemon needs config.toml to start. A failed transfer after an inconclusive probe must
    # fail the install.
    def push(local, remote, on_line, serial=None):
        return 4 if remote == adb._DEVICE_CONFIG else 0

    daemon = _stub_manual_env(monkeypatch, tmp_path, push,
                              probe_reply=(1, "error: device offline"))
    log = []
    rc = adb.install_manual(daemon, log.append, serial="X")
    assert rc == 4, "a failed config push after an indeterminate probe must not report success"
    assert "complete" not in "\n".join(log).lower()


def test_run_adb_enforces_timeout_on_silent_child():
    """A silent child may never close stdout. Waiting for EOF before enforcing the
    timeout could hang wait_for_device indefinitely.
    """
    args = [sys.executable, "-c", "import time; time.sleep(30)"]
    log = []
    result = {}

    def run():
        result["rc"], result["out"] = adb._run_adb(args, log.append, timeout=1)

    t = threading.Thread(target=run, daemon=True)
    start = time.monotonic()
    t.start()
    t.join(timeout=10)
    elapsed = time.monotonic() - start

    assert not t.is_alive(), (
        "_run_adb blocked past its timeout on a silent child — the read loop "
        "never reached proc.wait(timeout=...)"
    )
    assert elapsed < 10, "should return near the 1s timeout, not the child's 30s runtime"
    assert result["rc"] == -1, "the timeout path must return rc -1"
    assert any("timed out" in line.lower() for line in log), "must log a timeout"


def test_redacted_cmdline_masks_admin_password():
    # RayHunter passes the admin password on the command line. The on_line log can be exported,
    # so mask the password in the echoed arguments.
    args = ["/tmp/installer", "orbic", "--admin-password", "hunter2",
            "--admin-ip", "192.168.1.1"]
    line = adb._redacted_cmdline(args)
    assert "hunter2" not in line, "cleartext admin password must not appear in the log line"
    assert "--admin-password ***" in line, "the secret value must be masked"
    assert "orbic" in line
    assert "--admin-ip 192.168.1.1" in line


def test_redacted_cmdline_masks_trailing_password_value():
    args = ["installer", "orbic", "--admin-password", "s3cr3t"]
    assert adb._redacted_cmdline(args) == "$ installer orbic --admin-password ***"


def test_run_adb_does_not_log_admin_password_end_to_end():
    # A short-lived Python process stands in for the installer. The log can leak arguments even
    # before the child starts.
    args = [sys.executable, "-c", "pass", "--admin-password", "hunter2"]
    log = []
    adb._run_adb(args, log.append, timeout=10)
    joined = "\n".join(log)
    assert "hunter2" not in joined, "plaintext admin password leaked to the on_line log sink"
    assert "--admin-password ***" in joined, "the echoed argv must mask the password value"
