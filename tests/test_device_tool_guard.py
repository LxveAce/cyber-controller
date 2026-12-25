import conftest

from src.core import tool_runner
from tests.test_device_program_guards import REACHES_NOTHING, programs_named_in

LOCAL_ONLY = {
    "airdecap-ng": "works on a capture file",
    "airdecloak-ng": "works on a capture file", "airolib-ng": "keeps a file of its own",
    "ivstools": "works on capture files", "kstats": "works on a file",
    "makeivs-ng": "writes a file", "packetforge-ng": "writes a file",
    "wpaclean": "works on capture files",
}


def test_the_terminal_runner_only_looks_up_guarded_or_local_programs():
    from pathlib import Path

    source = Path(tool_runner.__file__).read_text(encoding="utf-8")
    named, unsaid = programs_named_in(source)
    assert unsaid
    names = {conftest._program(word) for word in named | set(tool_runner.KNOWN_TOOLS)}
    assert set(LOCAL_ONLY) <= names
    assert not set(LOCAL_ONLY) & set(conftest._DEVICE_TOOLS)
    assert names <= set(conftest._DEVICE_TOOLS) | set(LOCAL_ONLY) | set(REACHES_NOTHING)
