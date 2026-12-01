"""Tests for ``src.core.crack_pipeline`` — the pure/argv/parse core of the WPA crack pipeline.

No hardware, no GPU, and none of the external tools (hcxpcapngtool/hashcat/aircrack-ng) need to be
installed: everything tested here shapes argv strings, parses tool output, or validates paths. The
subprocess orchestration is not exercised here (it needs the real tools) -- but its argv and its
result parsing, which are the parts that could be *wrong*, are pure and fully covered.
"""

from __future__ import annotations

import pytest

cp = pytest.importorskip("src.core.crack_pipeline")

from src.core.crack_pipeline import (  # noqa: E402
    HASHCAT_MODE_WPA,
    ToolStatus,
    available_backends,
    bssid_from_hashline,
    build_aircrack_argv,
    build_convert_argv,
    build_hashcat_argv,
    capability_text,
    consent_prompt_text,
    count_extractable,
    detect_tools,
    engines_for_hashline,
    handshake_from_hashline,
    hashline_from_capture,
    is_wpa_hashline,
    missing_tools_text,
    parse_aircrack_output,
    parse_hashcat_show,
    run_native,
    validate_capture,
    validate_crack_input,
    validate_wordlist,
    write_hc22000,
)

# A realistic hashcat-22000 PMKID line for ESSID "TestNet" (546573744e6574), AP aabbccddeeff.
_HASHLINE = "WPA*01*2582a8281bf9d4308d6f5731d0e61c61*aabbccddeeff*112233445566*546573744e6574***"


# ── ToolStatus / detection ───────────────────────────────────────────

def test_toolstatus_present() -> None:
    assert not ToolStatus("hashcat").present
    assert ToolStatus("hashcat", path="/usr/bin/hashcat").present


def test_available_backends_matrix() -> None:
    def s(present: dict[str, bool]) -> dict[str, ToolStatus]:
        return {n: ToolStatus(n, path=("/x/" + n if present.get(n) else None)) for n in
                ("hcxpcapngtool", "hashcat", "aircrack-ng")}

    # "native" (CC's own cracker) is ALWAYS available and listed first; the external tools layer on top.
    # hashcat path needs BOTH converter and hashcat; aircrack needs only itself.
    assert available_backends(s({"hcxpcapngtool": True, "hashcat": True})) == ["native", "hashcat"]
    assert available_backends(s({"aircrack-ng": True})) == ["native", "aircrack"]
    assert available_backends(s({"hashcat": True})) == ["native"]  # converter missing -> no hashcat path
    both = available_backends(s({"hcxpcapngtool": True, "hashcat": True, "aircrack-ng": True}))
    assert both == ["native", "hashcat", "aircrack"]  # native, then hashcat, then aircrack
    assert available_backends(s({})) == ["native"]  # native always works out of the box


def test_detect_tools_all_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cp.shutil, "which", lambda _n: None)
    # detect_tools uses `which(name) or _installed_fallback(name)`, so a box with hashcat/aircrack
    # in the CC tools dir would resolve via the fallback and stay present=True — stub it too.
    monkeypatch.setattr(cp, "_installed_fallback", lambda _n: None)
    tools = detect_tools()
    assert set(tools) == {"hcxpcapngtool", "hashcat", "aircrack-ng"}
    assert all(not t.present for t in tools.values())


# ── input validation ─────────────────────────────────────────────────

def test_validate_capture(tmp_path) -> None:
    good = tmp_path / "cap.pcapng"
    good.write_bytes(b"\x00")
    assert validate_capture(str(good)) == str(good)
    with pytest.raises(ValueError):
        validate_capture(str(tmp_path / "missing.pcapng"))
    wrong = tmp_path / "notes.txt"
    wrong.write_text("x")
    with pytest.raises(ValueError):
        validate_capture(str(wrong))
    with pytest.raises(ValueError):
        validate_capture("")


def test_validate_wordlist(tmp_path) -> None:
    wl = tmp_path / "rockyou.txt"
    wl.write_text("password\n123456\n")
    assert validate_wordlist(str(wl)) == str(wl)
    empty = tmp_path / "empty.txt"
    empty.write_text("")
    with pytest.raises(ValueError):
        validate_wordlist(str(empty))  # empty wordlist == tried nothing
    with pytest.raises(ValueError):
        validate_wordlist(str(tmp_path / "nope.txt"))


# ── argv construction ────────────────────────────────────────────────

def test_build_convert_argv() -> None:
    argv = build_convert_argv("in.pcapng", "out.hc22000")
    assert argv == ["hcxpcapngtool", "-o", "out.hc22000", "in.pcapng"]


def test_build_hashcat_argv_is_dictionary_only() -> None:
    argv = build_hashcat_argv("h.hc22000", "wl.txt")
    assert argv[:6] == ["hashcat", "-m", HASHCAT_MODE_WPA, "-a", "0", "h.hc22000"]
    assert argv[-1] == "wl.txt"
    # Load-bearing honesty invariant: mode is straight/dictionary (-a 0), NEVER mask/brute (-a 3).
    assert argv[argv.index("-a") + 1] == "0"
    assert "3" not in argv


def test_build_hashcat_argv_show() -> None:
    assert "--show" in build_hashcat_argv("h", "w", show=True)
    assert "--show" not in build_hashcat_argv("h", "w", show=False)


def test_build_aircrack_argv() -> None:
    assert build_aircrack_argv("cap.pcap", "wl.txt") == ["aircrack-ng", "-w", "wl.txt", "cap.pcap"]
    with_b = build_aircrack_argv("cap.pcap", "wl.txt", bssid="AA:BB:CC:DD:EE:FF")
    assert with_b == ["aircrack-ng", "-w", "wl.txt", "-b", "AA:BB:CC:DD:EE:FF", "cap.pcap"]


# ── output parsing ───────────────────────────────────────────────────

def test_count_extractable() -> None:
    text = f"{_HASHLINE}\n{_HASHLINE}\n# a comment\n\n"
    assert count_extractable(text) == 2
    assert count_extractable("") == 0
    assert count_extractable("no hashes here\n") == 0


def test_parse_hashcat_show_decodes_essid_and_password() -> None:
    creds = parse_hashcat_show(f"{_HASHLINE}:hunter2\n")
    assert len(creds) == 1
    assert creds[0]["ssid"] == "TestNet"
    assert creds[0]["bssid"] == "aabbccddeeff"
    assert creds[0]["password"] == "hunter2"


def test_parse_hashcat_show_password_with_colons() -> None:
    # The 22000 hashline has no ':' of its own, so a password containing ':' must survive intact.
    creds = parse_hashcat_show(f"{_HASHLINE}:pa:ss:word\n")
    assert creds[0]["password"] == "pa:ss:word"


def test_parse_hashcat_show_ignores_noise() -> None:
    assert parse_hashcat_show("Session..........: hashcat\nStatus...: Exhausted\n") == []
    assert parse_hashcat_show("") == []


@pytest.mark.parametrize("ssid_field, password_field, ssid, password", [
    ("LabNet", "made-up-pass", "LabNet", "made-up-pass"),
    ("$HEX[4c61623a4e6574]", "made-up-pass", "Lab:Net", "made-up-pass"),
    ("LabNet", "$HEX[706173733a776f7264]", "LabNet", "pass:word"),
    ("$HEX[4c61623a4e6574]", "$HEX[706173733a776f7264]", "Lab:Net", "pass:word"),
    ("$HEX[244845585b34315d]", "$HEX[244845585b34325d]", "$HEX[41]", "$HEX[42]"),
])
def test_parse_legacy_hashcat_results(ssid_field, password_field, ssid, password):
    line = f"{'12' * 16}:020000000001:020000000002:{ssid_field}:{password_field}"
    assert parse_hashcat_show(line) == [
        {"ssid": ssid, "bssid": "020000000001", "password": password}
    ]


def test_parse_hashcat_original_hash_with_hex_password():
    assert parse_hashcat_show(f"{_HASHLINE}:$HEX[706173733a776f7264]") == [
        {"ssid": "TestNet", "bssid": "aabbccddeeff", "password": "pass:word"}
    ]


def test_parse_hashcat_results_continue_after_unrecognized_line():
    valid = f"{'34' * 16}:020000000001:020000000002:LabNet:made-up-pass"
    assert parse_hashcat_show(f"not:a:result\n{valid}\nStatus: Exhausted") == [
        {"ssid": "LabNet", "bssid": "020000000001", "password": "made-up-pass"}
    ]


@pytest.mark.parametrize("prefix", [
    _HASHLINE,
    f"{'56' * 16}:020000000001:020000000002:LabNet",
])
@pytest.mark.parametrize("password", ["pa:ss:word", " padded password ", "$HEX[xyz]", "$HEX[1]"])
def test_hashcat_plain_password_is_preserved(prefix, password):
    creds = parse_hashcat_show(f"{prefix}:{password}\n")
    assert len(creds) == 1
    assert creds[0]["password"] == password


def test_original_hash_essid_is_not_hex_decoded_twice():
    hashline = _HASHLINE.replace("546573744e6574", "244845585b34315d")
    assert parse_hashcat_show(f"{hashline}:made-up-pass")[0]["ssid"] == "$HEX[41]"


@pytest.mark.parametrize("line", [
    "bad:020000000001:020000000002:LabNet:password",
    f"{'12' * 16}:bad:020000000002:LabNet:password",
    f"{'12' * 16}:020000000001:bad:LabNet:password",
    f"{'12' * 16}:020000000001:020000000002:LabNet",
    "WPA*not-a-hash:password",
])
def test_hashcat_invalid_result_does_not_hide_later_success(line):
    expected = {"ssid": "TestNet", "bssid": "aabbccddeeff", "password": "made-up-pass"}
    assert parse_hashcat_show(f"{line}\n{_HASHLINE}:made-up-pass") == [expected]


def test_a_cracked_key_that_is_not_text_is_kept_as_bytes_in_their_own_field():
    # The network was cracked. Dropping the line would report it as not found.
    found = parse_hashcat_show(f"{_HASHLINE}:$HEX[c3287061737377]")
    assert found == [{"ssid": "TestNet", "bssid": "aabbccddeeff",
                      "password": "", "password_hex": "c3287061737377"}]


def test_bytes_and_a_password_that_reads_like_their_encoding_stay_apart():
    # Hashcat writes eight raw bytes as $HEX[c328...], and the text "$HEX[c328...]" as that text
    # hex-encoded once more. Put into one text field, both would read "$HEX[c328706173737730]".
    marker = "$HEX[c328706173737730]"
    as_bytes = parse_hashcat_show(f"{_HASHLINE}:{marker}")[0]
    as_text = parse_hashcat_show(f"{_HASHLINE}:$HEX[{marker.encode().hex()}]")[0]

    assert as_bytes != as_text
    assert (as_bytes["password"], as_bytes["password_hex"]) == ("", "c328706173737730")
    assert as_text["password"] == marker and "password_hex" not in as_text


def test_the_two_keys_are_still_apart_after_they_are_stored_and_read_back():
    import json

    from src.core.capture_store import CaptureStore
    from src.core.cross_comm import EventBus
    from src.models.capture import CaptureRecord

    marker = "$HEX[c328706173737730]"
    lines = {"bytes": f"{_HASHLINE}:{marker}",
             "text": f"{_HASHLINE}:$HEX[{marker.encode().hex()}]"}
    read_back = {}
    for name, line in lines.items():
        found = parse_hashcat_show(line)[0]
        store = CaptureStore(EventBus())
        record = CaptureRecord(bssid="aa:bb:cc:dd:ee:ff", ssid="TestNet")
        assert store.add(record)
        assert store.mark_cracked(record.key, found["password"],
                                  password_hex=found.get("password_hex", ""))
        saved = json.loads(json.dumps(store.get(record.key).to_dict()))
        read_back[name] = CaptureRecord.from_dict(saved)

    as_bytes, as_text = read_back["bytes"], read_back["text"]
    assert (as_bytes.password, as_bytes.password_hex) == ("", "c328706173737730")
    assert (as_text.password, as_text.password_hex) == (marker, "")


def test_a_log_line_names_bytes_as_bytes():
    from src.core.crack_pipeline import recovered_key_text

    assert recovered_key_text("hunter2") == "hunter2"
    assert recovered_key_text("", "c328") == "not text, bytes in hex: c328"


def test_parse_aircrack_output() -> None:
    assert parse_aircrack_output("KEY FOUND! [ correcthorse ]") == "correcthorse"
    assert parse_aircrack_output("      KEY FOUND! [ p@ss w0rd ]  ") == "p@ss w0rd"
    assert parse_aircrack_output("Passphrase not in dictionary") is None
    assert parse_aircrack_output("") is None


# ── consent / honesty copy ───────────────────────────────────────────

def test_consent_prompt_names_target() -> None:
    assert "AUTHORIZED USE ONLY" in consent_prompt_text()
    assert "MyWiFi" in consent_prompt_text(ssid="MyWiFi")
    assert "dictionary attack" in consent_prompt_text().lower()


def test_capability_text_is_honest() -> None:
    t = capability_text().lower()
    assert "dictionary" in t
    assert "does not brute-force" in t
    assert "built-in" in t and "native" in t  # CC's own cracker works out of the box, no install


def test_missing_tools_text() -> None:
    absent = {n: ToolStatus(n) for n in ("hcxpcapngtool", "hashcat", "aircrack-ng")}
    msg = missing_tools_text("hashcat", absent)
    assert "hcxpcapngtool" in msg and "hashcat" in msg
    present = {"hcxpcapngtool": ToolStatus("hcxpcapngtool", path="/x"),
               "hashcat": ToolStatus("hashcat", path="/x"),
               "aircrack-ng": ToolStatus("aircrack-ng")}
    assert missing_tools_text("hashcat", present) == ""  # nothing missing -> empty


# ── honest-negative / verify-never-fake guards ───────────────────────

def test_run_hashcat_reports_tool_error_not_false_negative(tmp_path, monkeypatch) -> None:
    """A hashcat run that exits nonzero-and-not-exhausted (e.g. no OpenCL device, a malformed .hc22000)
    tested NOTHING. It must be reported as a tool error — not laundered into a clean 'key not in
    wordlist' negative that falsely blames the operator's wordlist."""
    wl = tmp_path / "w.txt"
    wl.write_text("aaaaaaaa\n", encoding="utf-8")
    hf = tmp_path / "hash.hc22000"
    hf.write_text("WPA*01*x\n", encoding="utf-8")
    tools = {cp.HASHCAT: ToolStatus(cp.HASHCAT, path="/x/hashcat")}
    stderr = "clHostMemAlloc(): CL_OUT_OF_HOST_MEMORY\nNo devices found/left"
    monkeypatch.setattr(cp, "_run_tool", lambda argv, timeout, on_proc=None: (255, "", stderr))
    monkeypatch.setattr(cp, "_read_show_results", lambda *a, **k: [])   # potfile empty
    res = cp.run_hashcat(str(hf), str(wl), lambda *_a: None, tools=tools)
    assert not res.cracked
    assert "not in wordlist" not in res.detail          # NOT a false negative
    assert "exit 255" in res.detail and "No devices" in res.detail


def test_run_hashcat_exhausted_stays_an_honest_negative(tmp_path, monkeypatch) -> None:
    """exit 1 = dictionary exhausted is a legitimate negative and must still read 'not in wordlist'."""
    wl = tmp_path / "w.txt"
    wl.write_text("aaaaaaaa\n", encoding="utf-8")
    hf = tmp_path / "h.hc22000"
    hf.write_text("x\n", encoding="utf-8")
    tools = {cp.HASHCAT: ToolStatus(cp.HASHCAT, path="/x/hashcat")}
    monkeypatch.setattr(cp, "_run_tool", lambda argv, timeout, on_proc=None: (1, "Status.......: Exhausted", ""))
    monkeypatch.setattr(cp, "_read_show_results", lambda *a, **k: [])
    res = cp.run_hashcat(str(hf), str(wl), lambda *_a: None, tools=tools)
    assert not res.cracked and "not in wordlist" in res.detail


def test_run_native_no_matching_bssid_is_honest_negative(tmp_path, monkeypatch) -> None:
    """run_native with a BSSID that matches no handshake must NOT silently fall back to cracking ALL
    handshakes (a different, non-targeted AP within the capture). It returns an honest negative and
    never reaches the cracker."""
    from src.core import native_crack as nc
    from src.core import wpa_capture as wc

    cap = tmp_path / "c.pcap"
    cap.write_bytes(b"\x00" * 64)                        # exists + valid ext (parse_capture is mocked)
    wl = tmp_path / "w.txt"
    wl.write_text("aaaaaaaa\n", encoding="utf-8")
    hs = nc.Handshake(kind="pmkid", essid="Real", ap_mac=bytes.fromhex("aabbccddeeff"),
                      sta_mac=bytes.fromhex("112233445566"), pmkid=b"\x00" * 16)
    monkeypatch.setattr(wc, "parse_capture", lambda _p: [hs])

    def _must_not_crack(*_a, **_k):
        raise AssertionError("run_native fell back to cracking despite a non-matching BSSID")

    monkeypatch.setattr(nc, "crack", _must_not_crack)
    res = cp.run_native(str(cap), str(wl), lambda *_a: None, bssid="00:00:00:00:00:00")
    assert not res.cracked
    assert res.hashes_extracted == 0
    assert "no handshake for BSSID" in res.detail


# ── .hc22000 prebuilt-hashfile input (hashcat-only) ──────────────────

def test_validate_crack_input_accepts_hc22000_for_hashcat(tmp_path):
    hf = tmp_path / "x.hc22000"
    hf.write_text("WPA*01*deadbeef\n", encoding="utf-8")
    assert cp.validate_crack_input(str(hf), "hashcat") == str(hf)


def test_validate_crack_input_rejects_hc22000_for_aircrack(tmp_path):
    # aircrack reads a raw .pcap, so a prebuilt .hc22000 isn't valid input for it. (native now cracks
    # inline PMKID lines from a .hc22000 — see test_validate_crack_input_accepts_hc22000_for_native.)
    hf = tmp_path / "x.hc22000"
    hf.write_text("x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="aircrack reads a raw"):
        cp.validate_crack_input(str(hf), "aircrack")


def test_validate_crack_input_missing_hashfile_raises(tmp_path):
    with pytest.raises(ValueError, match="not found"):
        cp.validate_crack_input(str(tmp_path / "nope.hc22000"), "hashcat")


def test_validate_crack_input_delegates_a_capture_to_validate_capture(tmp_path):
    cap = tmp_path / "c.pcap"
    cap.write_bytes(b"\x00" * 8)
    assert cp.validate_crack_input(str(cap), "native") == str(cap)
    txt = tmp_path / "c.txt"
    txt.write_bytes(b"x")
    with pytest.raises(ValueError, match="not a capture file"):
        cp.validate_crack_input(str(txt), "hashcat")


# ── Stop actually kills the crack child (no orphaned aircrack/hashcat process) ──

def test_run_tool_returns_rc_stdout_stderr_and_registers_the_child():
    import sys
    seen = []
    rc, out, err = cp._run_tool(
        [sys.executable, "-c", "import sys; print('hi'); sys.stderr.write('boom'); sys.exit(3)"],
        timeout=30, on_proc=seen.append)
    assert rc == 3
    assert out.strip() == "hi" and "boom" in err
    assert len(seen) == 1 and seen[0].pid   # the spawned child was handed to on_proc (so Stop can kill it)


def test_kill_proc_tree_terminates_a_running_child():
    import subprocess as sp
    import sys
    proc = sp.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **cp._spawn_kwargs())
    try:
        assert proc.poll() is None          # alive
        cp.kill_proc_tree(proc)
        proc.wait(timeout=10)
        assert proc.poll() is not None      # dead — Stop kills the child instead of orphaning it
    finally:
        if proc.poll() is None:
            proc.kill()


def test_kill_proc_tree_is_safe_on_none_and_finished():
    import subprocess as sp
    import sys
    cp.kill_proc_tree(None)                  # no crash on a run that never spawned a child
    proc = sp.Popen([sys.executable, "-c", "pass"], **cp._spawn_kwargs())
    proc.wait(timeout=10)
    cp.kill_proc_tree(proc)                  # already-exited child: no error


# ── inline hashline -> crackable material (LxveOS hs / capture->crack e2e) ─────

def test_is_wpa_hashline_accepts_valid_pmkid_and_eapol() -> None:
    assert is_wpa_hashline(_HASHLINE)                          # PMKID (type 01)
    assert is_wpa_hashline(_HASHLINE.replace("*01*", "*02*"))  # EAPOL (type 02)
    assert is_wpa_hashline("  " + _HASHLINE + "  ")            # surrounding whitespace tolerated


def test_is_wpa_hashline_rejects_malformed() -> None:
    assert not is_wpa_hashline("")
    assert not is_wpa_hashline("not a hashline")
    # wrong protocol type (only 01/02 are PMKID/EAPOL)
    assert not is_wpa_hashline("WPA*99*deadbeef*aabbccddeeff*112233445566*546573744e6574***")
    # empty hash field
    assert not is_wpa_hashline("WPA*01**aabbccddeeff*112233445566*546573744e6574***")
    # malformed AP MAC / STA MAC (not 12 hex)
    assert not is_wpa_hashline("WPA*01*2582a8*ZZ*112233445566*546573744e6574***")
    assert not is_wpa_hashline("WPA*01*2582a8*aabbccddeeff*11*546573744e6574***")
    # too few fields to be a real line
    assert not is_wpa_hashline("WPA*01*2582a8281bf9d4308d6f5731d0e61c61*aabbccddeeff*112233445566")


def test_bssid_from_hashline_colon_formats_the_ap_mac() -> None:
    assert bssid_from_hashline(_HASHLINE) == "aa:bb:cc:dd:ee:ff"   # field 3, lowercased + coloned
    assert bssid_from_hashline("garbage") == ""


def test_hashline_from_capture_returns_the_inline_line_only() -> None:
    from types import SimpleNamespace
    assert hashline_from_capture(SimpleNamespace(hc22000_line=_HASHLINE)) == _HASHLINE
    # a bare PMKID (no complete line) is deliberately NOT assembled — honest None, since a PMKID
    # without the station MAC (the ESP32-DIV path) cannot form a valid, crackable line.
    assert hashline_from_capture(SimpleNamespace(hc22000_line="", pmkid="deadbeefdeadbeef")) is None
    assert hashline_from_capture(SimpleNamespace(hc22000_line="junk")) is None


def test_write_hc22000_materializes_a_genuinely_crackable_file(tmp_path) -> None:
    out = str(tmp_path / "inline.hc22000")
    assert write_hc22000(_HASHLINE, out) == out
    with open(out, encoding="utf-8") as f:
        text = f.read()
    # The real end-to-end claim (minus the GPL tool): the materialized file is a valid, crackable
    # hashcat-22000 input — one extractable hash, and the hashcat engine accepts it.
    assert count_extractable(text) == 1
    assert validate_crack_input(out, "hashcat") == out


def test_write_hc22000_refuses_a_bogus_line(tmp_path) -> None:
    import os
    out = str(tmp_path / "bad.hc22000")
    with pytest.raises(ValueError):
        write_hc22000("definitely not a hashline", out)
    assert not os.path.exists(out)   # never writes a bogus 'crackable' file


# ── native crack of an inline PMKID hashline (no file, no external tool) ───────

def test_handshake_from_hashline_parses_a_pmkid() -> None:
    hs = handshake_from_hashline(_HASHLINE)
    assert hs is not None
    assert hs.kind == "pmkid"
    assert hs.ap_mac == bytes.fromhex("aabbccddeeff")
    assert hs.sta_mac == bytes.fromhex("112233445566")
    assert hs.pmkid == bytes.fromhex("2582a8281bf9d4308d6f5731d0e61c61")
    assert hs.essid == "TestNet"
    assert hs.essid_bytes == b"TestNet"


def test_handshake_from_hashline_rejects_eapol_and_malformed() -> None:
    # EAPOL (type 02) is not reconstructable for the native MIC path from a raw 22000 line -> None.
    assert handshake_from_hashline(_HASHLINE.replace("*01*", "*02*")) is None
    assert handshake_from_hashline("garbage") is None
    assert handshake_from_hashline("") is None
    # a PMKID must be exactly 16 bytes (32 hex) — a short "pmkid" is not a real one.
    assert handshake_from_hashline("WPA*01*dead*aabbccddeeff*112233445566*546573744e6574***") is None


def test_run_native_cracks_an_inline_pmkid_hashline(tmp_path) -> None:
    # The REAL end-to-end claim, no external tool: build a genuine PMKID for a known passphrase using
    # native_crack's own primitives, stage it as a .hc22000, and assert run_native recovers the key.
    from src.core import native_crack as nc
    psk, essid = "password123", "TestNet"
    ap, sta = bytes.fromhex("aabbccddeeff"), bytes.fromhex("112233445566")
    real_pmkid = nc.compute_pmkid(nc.pmk(psk, essid), ap, sta)
    line = f"WPA*01*{real_pmkid.hex()}*{ap.hex()}*{sta.hex()}*{essid.encode().hex()}***"
    hc = tmp_path / "inline.hc22000"
    hc.write_text(line + "\n")
    wl = tmp_path / "wl.txt"
    wl.write_text("wrongpass\npassword123\nsomethingelse\n")

    res = run_native(str(hc), str(wl), lambda *_a: None)
    assert res.cracked is True
    assert res.password == psk
    assert res.ssid == essid
    assert res.hashes_extracted == 1


def test_run_native_hashfile_honest_negative_when_key_absent(tmp_path) -> None:
    from src.core import native_crack as nc
    ap, sta = bytes.fromhex("aabbccddeeff"), bytes.fromhex("112233445566")
    real_pmkid = nc.compute_pmkid(nc.pmk("thekey", "TestNet"), ap, sta)
    line = f"WPA*01*{real_pmkid.hex()}*{ap.hex()}*{sta.hex()}*{'TestNet'.encode().hex()}***"
    hc = tmp_path / "inline.hc22000"
    hc.write_text(line + "\n")
    wl = tmp_path / "wl.txt"
    wl.write_text("nope\nwrong\n")   # the real key is NOT here
    res = run_native(str(hc), str(wl), lambda *_a: None)
    assert res.cracked is False
    assert res.hashes_extracted == 1   # a real hash was tried; it's an honest "not in wordlist"


def test_run_native_hashfile_eapol_only_is_honest(tmp_path) -> None:
    # A .hc22000 with only a type-02 EAPOL line: the native inline path can't verify it, and must say
    # so — NOT report a fake "nothing to crack" / exhaustion.
    hc = tmp_path / "eapol.hc22000"
    hc.write_text("WPA*02*2582a8281bf9d4308d6f5731d0e61c61*aabbccddeeff*112233445566*546573744e6574***\n")
    wl = tmp_path / "wl.txt"
    wl.write_text("password123\n")
    lines: list[str] = []
    res = run_native(str(hc), str(wl), lines.append)
    assert res.cracked is False
    assert res.hashes_extracted == 1
    assert "hashcat" in res.detail.lower()   # honestly routed to the right engine


def test_validate_crack_input_accepts_hc22000_for_native(tmp_path) -> None:
    hc = tmp_path / "x.hc22000"
    hc.write_text(_HASHLINE + "\n")
    assert validate_crack_input(str(hc), "native") == str(hc)   # native handles inline PMKID now
    assert validate_crack_input(str(hc), "hashcat") == str(hc)
    with pytest.raises(ValueError):
        validate_crack_input(str(hc), "aircrack")   # aircrack still needs a raw capture


def test_the_engines_that_crack_a_line_are_read_from_the_line() -> None:
    assert engines_for_hashline(_HASHLINE) == ("native", "hashcat")
    assert engines_for_hashline(_HASHLINE.replace("*01*", "*02*")) == ("hashcat",)
    # A PMKID that is not sixteen bytes is no PMKID the native engine can check.
    assert engines_for_hashline(
        "WPA*01*dead*aabbccddeeff*112233445566*546573744e6574***") == ("hashcat",)
