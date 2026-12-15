"""The selected engine must read the local file in place. Fakes record each stage's inputs.
no_real_tool fails the test before a converter or external tool can run.
"""
from __future__ import annotations

import os
import tempfile

import pytest

from src.core import crack_pipeline as cp
from src.core import tool_process

TOOLS = {name: cp.ToolStatus(name, path=f"{name}-stand-in")
         for name in (cp.CONVERTER, cp.HASHCAT, cp.AIRCRACK)}
UNSEEN = "hcxpcapngtool ended, and the app could not see its process tree gone."


@pytest.fixture(autouse=True)
def no_real_tool(monkeypatch):
    monkeypatch.setattr(cp, "detect_tools",
                        lambda: pytest.fail("the real tools were looked for and asked"))
    monkeypatch.setattr(tool_process, "capture",
                        lambda *a, **k: pytest.fail("a real tool was started"))


@pytest.fixture
def scratch(monkeypatch, tmp_path):
    """The temp folder, where the converted hash file's folder is made."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def stages(monkeypatch):
    """Stand-ins for every stage, each noting what it was handed. ``answers`` says what each
    gives back."""
    calls = []
    answers = {"convert": 1, "hashcat": cp.CrackResult(detail="key not in wordlist")}

    def answer(name):
        given = answers[name]
        if isinstance(given, BaseException):
            raise given
        return given

    def run_native(capture, wordlist, on_line, bssid="", should_stop=None):
        calls.append(("native", capture, wordlist, should_stop))
        return cp.CrackResult(detail="from native")

    def run_aircrack(capture, wordlist, on_line, tools=None, bssid="", timeout=None,
                     on_proc=None):
        calls.append(("aircrack", capture, wordlist, tools, on_proc))
        return cp.CrackResult(detail="from aircrack")

    def convert_capture(capture, out, on_line, tools=None, on_proc=None):
        calls.append(("convert", capture, out, tools, on_proc))
        return answer("convert")

    def run_hashcat(hash_file, wordlist, on_line, tools=None, timeout=None, on_proc=None):
        calls.append(("hashcat", hash_file, wordlist, tools, on_proc))
        return answer("hashcat")

    monkeypatch.setattr(cp, "detect_tools", lambda: TOOLS)
    for stand_in in (run_native, run_aircrack, convert_capture, run_hashcat):
        monkeypatch.setattr(cp, stand_in.__name__, stand_in)
    return calls, answers


def capture_file(tmp_path, name: str) -> str:
    path = tmp_path / name
    path.write_bytes(b"the person's own capture")
    return str(path)


def unchanged(path: str) -> bool:
    with open(path, "rb") as kept:
        return kept.read() == b"the person's own capture"


def test_each_engine_reads_the_file_it_is_given(tmp_path, scratch, stages):
    calls, _answers = stages
    stop, sink = (lambda: False), (lambda _handle: None)
    wordlist = str(tmp_path / "words.txt")

    pcapng = capture_file(tmp_path, "own.pcapng")
    assert cp.crack_file(pcapng, wordlist, "native", print, should_stop=stop,
                         on_proc=sink).detail == "from native"
    assert calls.pop() == ("native", pcapng, wordlist, stop)

    cap = capture_file(tmp_path, "own.cap")
    assert cp.crack_file(cap, wordlist, "aircrack", print, should_stop=stop,
                         on_proc=sink).detail == "from aircrack"
    assert calls.pop() == ("aircrack", cap, wordlist, TOOLS, sink)

    hashes = capture_file(tmp_path, "own.hc22000")
    cp.crack_file(hashes, wordlist, "hashcat", print, should_stop=stop, on_proc=sink)
    assert calls.pop() == ("hashcat", hashes, wordlist, TOOLS, sink)
    assert calls == [] and list(scratch.iterdir()) == []

    pcap = capture_file(tmp_path, "own.pcap")
    cp.crack_file(pcap, wordlist, "hashcat", print, should_stop=stop, on_proc=sink)
    (convert, _, made, tools, proc), (hashcat, read, listed, tools_again, proc_again) = calls
    assert (convert, _, tools, proc) == ("convert", pcap, TOOLS, sink)
    assert (hashcat, read, listed, tools_again, proc_again) == (
        "hashcat", made, wordlist, TOOLS, sink)
    folder = os.path.dirname(made)
    assert made.endswith(".hc22000") and os.path.basename(folder).startswith("cc-crack-")
    assert os.path.dirname(folder) == str(scratch)
    assert list(scratch.iterdir()) == [], "the converted file's folder was left"
    assert all(unchanged(path) for path in (pcapng, cap, hashes, pcap))


def test_a_capture_with_nothing_to_crack_starts_no_cracker(tmp_path, scratch, stages):
    calls, answers = stages
    answers["convert"] = 0
    pcap = capture_file(tmp_path, "own.pcap")

    result = cp.crack_file(pcap, str(tmp_path / "words.txt"), "hashcat", print)

    assert [call[0] for call in calls] == ["convert"]
    assert not result.cracked and "no PMKID or handshake" in result.detail
    assert "exhausted" not in result.detail and "not in wordlist" not in result.detail
    assert list(scratch.iterdir()) == [] and unchanged(pcap)


def kept_folder(scratch):
    (folder,) = scratch.iterdir()
    (hash_file,) = folder.iterdir()
    return folder, hash_file


def test_a_converter_not_seen_gone_keeps_its_file_and_gives_no_result(tmp_path, scratch,
                                                                       stages):
    calls, answers = stages
    pcap = capture_file(tmp_path, "own.pcap")
    answers["convert"] = cp.ToolTreeUnseen(UNSEEN)

    result = cp.crack_file(pcap, str(tmp_path / "words.txt"), "hashcat", print)

    assert [call[0] for call in calls] == ["convert"]
    folder, hash_file = kept_folder(scratch)
    assert not result.cracked and result.tree_seen_gone is False
    assert UNSEEN in result.detail and "not seen gone" in result.detail
    assert hash_file.name in result.detail and str(folder) not in result.detail
    assert "not in wordlist" not in result.detail and unchanged(pcap)


def test_a_converter_stopped_and_seen_gone_raises_and_leaves_nothing(tmp_path, scratch, stages):
    calls, answers = stages
    pcap = capture_file(tmp_path, "own.pcap")
    answers["convert"] = RuntimeError("hcxpcapngtool timed out converting the capture")

    with pytest.raises(RuntimeError, match="timed out converting"):
        cp.crack_file(pcap, str(tmp_path / "words.txt"), "hashcat", print)

    assert [call[0] for call in calls] == ["convert"]
    assert list(scratch.iterdir()) == [] and unchanged(pcap)


@pytest.mark.parametrize("seen_gone", [False, True])
def test_a_cracker_not_seen_gone_keeps_the_converted_file(tmp_path, scratch, stages, seen_gone):
    _calls, answers = stages
    pcap = capture_file(tmp_path, "own.pcap")
    answers["hashcat"] = cp.CrackResult(detail="hashcat was ended.", tree_seen_gone=seen_gone)

    result = cp.crack_file(pcap, str(tmp_path / "words.txt"), "hashcat", print)

    assert result.tree_seen_gone is seen_gone and not result.cracked
    if seen_gone:
        assert list(scratch.iterdir()) == []
        assert result.detail == "hashcat was ended."
    else:
        folder, hash_file = kept_folder(scratch)
        assert result.detail.startswith("hashcat was ended. ")
        assert hash_file.name in result.detail and str(folder) not in result.detail
    assert unchanged(pcap)


@pytest.mark.parametrize("engine", ["brute", "", "Hashcat ", "native "])
def test_an_engine_it_does_not_know_starts_nothing(tmp_path, scratch, stages, engine,
                                                   monkeypatch):
    calls, _answers = stages
    monkeypatch.setattr(cp, "detect_tools", lambda: pytest.fail("the tools were looked for"))
    pcap = capture_file(tmp_path, "own.pcap")

    with pytest.raises(ValueError) as refused:
        cp.crack_file(pcap, str(tmp_path / "words.txt"), engine, print)

    assert str(refused.value) == "Choose the native, hashcat or aircrack engine."
    assert calls == [] and list(scratch.iterdir()) == []


def test_a_hash_file_named_in_capitals_is_read_as_it_is(tmp_path, scratch, stages):
    calls, _answers = stages
    hashes = capture_file(tmp_path, "OWN.HC22000")

    cp.crack_file(hashes, str(tmp_path / "words.txt"), "hashcat", print)

    assert [call[:2] for call in calls] == [("hashcat", hashes)]
    assert list(scratch.iterdir()) == []


def test_a_scratch_folder_that_cannot_be_removed_leaves_the_result_as_it_is(
        tmp_path, scratch, stages, monkeypatch):
    def refused(_path, *_args, **_kwargs):
        raise OSError(32, "in use by another program")

    monkeypatch.setattr(cp.shutil, "rmtree", refused)
    result = cp.crack_file(capture_file(tmp_path, "own.pcap"), str(tmp_path / "words.txt"),
                           "hashcat", print)

    assert result.detail == "key not in wordlist" and result.tree_seen_gone is True


NETWORKS = ("first net", "second net", "third net")
CANDIDATES = 6
STOP_POINTS = ["before the first line", "during the first name", "between two names",
               "at the last line"]


def native_run(monkeypatch, tmp_path, stop_at="", progress_every=2000):
    """Simulate derivation and verification. Track work after cancellation and the
    messages returned.
    """
    from src.core import native_crack as nc

    state = {"stop": stop_at == "before the first line", "derived": 0, "after": 0, "checked": 0}

    def derive(_psk, _essid):
        state["after"] += state["stop"]
        state["derived"] += 1
        if stop_at == "during the first name" and state["derived"] == 1:
            state["stop"] = True
        return bytes(32)

    def check(_hs, _pmk):
        state["checked"] += 1
        if stop_at == "between two names" and state["checked"] == 1:
            state["stop"] = True
        if stop_at == "at the last line" and state["checked"] == len(NETWORKS) * (CANDIDATES - 1):
            state["stop"] = True
        return False

    monkeypatch.setattr(nc, "pmk", derive)
    monkeypatch.setattr(nc, "_verify_with_pmk", check)
    words = tmp_path / "words.txt"
    words.write_bytes(b"".join(b"candidate-%d\n" % n for n in range(CANDIDATES)))
    handshakes = [nc.Handshake("pmkid", name, bytes(6), bytes(6), essid_bytes=name.encode(),
                               pmkid=bytes(16)) for name in NETWORKS]
    said = []
    result = nc.crack(handshakes, str(words), said.append, lambda: state["stop"],
                      progress_every=progress_every)
    return result, state["after"], said


@pytest.mark.parametrize("stop_at", STOP_POINTS)
def test_stop_ends_the_native_engine_within_one_key(monkeypatch, tmp_path, stop_at):
    result, after, _said = native_run(monkeypatch, tmp_path, stop_at)
    assert after <= 1, f"{after} keys were derived after Stop"
    assert result.detail == "stopped" and result.cracked is False


def test_stop_ends_the_native_engine_on_a_list_of_lines_that_are_no_key(tmp_path):
    from src.core import native_crack as nc

    words = tmp_path / "words.txt"
    words.write_bytes(b"short\n" * 10)
    asked = []

    def stop():
        asked.append(True)
        return True

    hs = nc.Handshake("pmkid", "net", bytes(6), bytes(6), essid_bytes=b"net", pmkid=bytes(16))
    result = nc.crack([hs], str(words), None, stop, progress_every=4)

    assert result.detail == "stopped" and result.tried == 0
    assert asked == [True]


def test_the_native_engine_says_its_progress_every_so_many_lines(monkeypatch, tmp_path):
    result, _after, said = native_run(monkeypatch, tmp_path, progress_every=2)
    assert said == [f"[native] scanned {n} lines, tried {n - 1} candidate(s)…"
                    for n in (2, 4, 6)]
    assert result.detail == f"key not in wordlist ({CANDIDATES} candidates tried)"
