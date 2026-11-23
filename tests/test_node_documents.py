"""The documents that describe the wireless nodes say what is so: the frame matches the host, and
the keys do not yet. Each is held against the code it describes, so a later change to one has to
change the other."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.core import node_crypto, node_link
from src.core.device_manager import DeviceManager
from src.core.nodes_controller import NodesController

FIRMWARE = Path(__file__).resolve().parent.parent / "firmware"


def _words(path: str) -> str:
    return " ".join((FIRMWARE / path).read_text(encoding="utf-8").split())


def _why_now() -> str:
    return NodesController(DeviceManager()).readiness()["why"]


def test_readme_opens_with_the_status_the_app_gives():
    readme = (FIRMWARE / "README.md").read_text(encoding="utf-8")
    first_section = readme.split("\n## ", 2)[1]
    assert first_section.startswith("Status\n")
    assert _why_now() in " ".join(first_section.split())


def test_readme_names_both_causes_and_does_not_call_the_sketches_built():
    text = _words("README.md")
    assert "HKDF-SHA256" in text
    assert "no way to write a key into a node" in text
    assert "Written, not usable with the app yet" in text
    assert "Built." not in text
    assert "already ships" not in text


def test_readme_does_not_send_a_person_to_a_key_the_app_never_gives():
    assert "a real per-node key from the host" not in _words("README.md")
    assert "no way yet to take a key out of the app" in _words("README.md")


def test_protocol_gives_the_two_labels_as_the_host_spells_them():
    text = _words("PROTOCOL.md")
    headings = (FIRMWARE / "PROTOCOL.md").read_text(encoding="utf-8").splitlines()
    assert "## Keys, as the host uses them today" in [line.rstrip() for line in headings]
    for label in (node_link._LABEL_HOST_TO_NODE, node_link._LABEL_NODE_TO_HOST):
        assert label.decode("ascii") in text
    assert '"|node="' in text and "two bytes big-endian" in text
    assert "HKDF-SHA256" in text and "no salt" in text and "length 32" in text


def _key_by_the_protocols_recipe(label: bytes, key: bytes, node_id: int) -> bytes:
    """The key the section on the keys describes, built from what it says and from nothing else."""
    text = _words("PROTOCOL.md")
    info = re.search(
        r'`info = label \| "(\|node=)" \| node_id as two bytes (big|little)-endian`', text)
    length = re.search(
        r"HKDF-SHA256 \(RFC 5869\) over the node's key, with no salt and length (\d+)", text)
    assert info and length, "the section on the keys does not give the recipe in the usual words"
    order = info.group(2)
    return HKDF(
        algorithm=hashes.SHA256(), length=int(length.group(1)), salt=None,
        info=label + info.group(1).encode("ascii") + node_id.to_bytes(2, order),
    ).derive(key)


def test_the_key_the_protocol_describes_is_the_key_the_host_derives():
    key = bytes(range(32))
    for label in (node_link._LABEL_HOST_TO_NODE, node_link._LABEL_NODE_TO_HOST):
        for node_id in (1, 258):                 # 258 is 0x0102, so the byte order shows
            by_the_document = _key_by_the_protocols_recipe(label, key, node_id)
            by_the_host = node_link._derive_dir_key(key, label, node_id)
            same = by_the_document == by_the_host
            assert same, (label, node_id)


def test_protocol_says_the_sketches_do_not_derive_the_keys_yet():
    text = _words("PROTOCOL.md")
    assert "The sketches in this folder do not do this yet" in text


def test_protocol_keeps_byte_for_byte_for_the_frame_only():
    for line in (FIRMWARE / "PROTOCOL.md").read_text(encoding="utf-8").splitlines():
        if "byte-for-byte" in line or "byte for byte" in line:
            assert "frame" in line.lower(), line


def test_protocol_does_not_say_a_key_is_written_onto_a_node():
    assert "flashed onto each node" not in _words("PROTOCOL.md")


def test_the_sketch_says_its_key_is_a_placeholder_that_nothing_in_the_app_writes():
    sketch = (FIRMWARE / "node" / "node.ino").read_text(encoding="utf-8")
    comment = next(line for line in sketch.splitlines() if "PLACEHOLDER" in line)
    assert "Nothing in the app writes a key into a node" in comment
    assert "OVERWRITES" not in sketch


class _Gateway:
    port = "gateway"

    def __init__(self) -> None:
        self.lines: list[str] = []

    def on_line(self, callback) -> None:
        pass

    def write(self, line: str) -> None:
        self.lines.append(line)


def test_protocol_says_what_the_host_does_with_a_payload_over_the_limit():
    limit = node_crypto.max_plaintext(node_crypto.ESP_NOW_MTU)
    gateway = _Gateway()
    link = node_link.NodeLink(gateway, bytes(32), 1, epoch=1)
    link.write_bytes(b"x" * limit)
    assert len(gateway.lines) == 1
    with pytest.raises(ValueError):
        link.write_bytes(b"x" * (limit + 1))
    assert len(gateway.lines) == 1

    text = _words("PROTOCOL.md")
    assert f"up to **{limit} bytes** of plaintext" in text
    assert "is fragmented by the host" not in text
    assert f"A payload over {limit} bytes is refused by the host, which does not fragment it" in text


def test_node_crypto_says_an_oversize_payload_is_refused():
    doc = " ".join(node_crypto.__doc__.split())
    assert "fragments above that" not in doc
    assert "refuses a payload above that" in doc


CHANGELOG = Path(__file__).resolve().parent.parent / "CHANGELOG.md"


def test_the_changelog_says_wireless_nodes_cannot_be_used_yet_under_changed():
    heading, found = "", []
    for line in CHANGELOG.read_text(encoding="utf-8").splitlines():
        if line.startswith("### "):
            heading = line
        if line.startswith("- Wireless nodes: the app now says they cannot be used yet, and why."):
            found.append((heading, " ".join(line.split())))
    assert [where for where, _line in found] == ["### Changed"]
    entry = found[0][1]
    for words in (
        "Earlier entries called them working.",
        "The app cannot put a key into a node, and the node firmware in `firmware/node` does not "
        "use the keys the app uses, so no message gets through.",
        "carry `usable` and `why`",
        "Nothing was removed and no action is refused.",
    ):
        assert words in entry


def test_the_comment_on_the_frame_limit_says_a_longer_payload_is_refused():
    line = next(line for line in Path(node_crypto.__file__).read_text(encoding="utf-8").splitlines()
                if line.startswith("ESP_NOW_MTU"))
    assert "NodeLink refuses more" in line
    assert "fragment" not in line


def _readme_bullet(name: str) -> str:
    """The bullet of the README that is about the sketch in the folder *name*, whole."""
    lines = (FIRMWARE / "README.md").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"- **[`{name}/`]"))
    rest = (i for i in range(start + 1, len(lines)) if not lines[i].startswith("  "))
    end = next(rest, len(lines))
    return " ".join(" ".join(lines[start:end]).split())


@pytest.mark.parametrize("name", ["relay", "node"])
def test_each_sketch_in_the_readme_is_called_written_and_not_usable_with_the_app_yet(name):
    bullet = _readme_bullet(name)
    assert bullet.endswith("Written, not usable with the app yet.")
    assert "Built" not in bullet


def test_the_readme_tells_a_person_early_that_the_keys_do_not_match():
    text = _words("README.md")
    assert "The two ends do not yet use the same keys: see Status below." in text
    assert "The keys do not match yet." in text
    assert "The relay is not the cause. It holds no key and only moves frames." in text
    assert "the node seals and opens with the raw key" in text


def test_the_readme_names_only_tests_that_exist():
    named = re.findall(r"`(tests/test_\w+\.py)`", _words("README.md"))
    assert "tests/test_node_firmware_agreement.py" in named
    for path in named:
        assert (FIRMWARE.parent / path).is_file(), path
