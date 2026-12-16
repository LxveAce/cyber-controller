from dataclasses import replace
from hashlib import sha256

import pytest

from src.core.toolkit.board_match import BoardManifest, FieldCheck, ProcessorImage, match_board


def fixture_board(board_id, display, chip, payload):
    image = ProcessorImage("main", chip, "sample-release", "1.0", sha256(payload).hexdigest())
    return BoardManifest(board_id, "A", display, (image,))


DRAGON_240 = fixture_board("dragon-a", "240", "chip-a", b"small panel")
DRAGON_480 = fixture_board("dragon-a", "480", "chip-a", b"large panel")
SKID_C3 = fixture_board("xiao_c3", "matrix", "esp32c3", b"matrix C3")
SKID_S3 = fixture_board("xiao_s3", "matrix", "esp32s3", b"matrix S3")
MAIN = ProcessorImage("main", "chip-m", "display-build", "3.0", sha256(b"screen").hexdigest())
RADIO = ProcessorImage("radio", "chip-r", "radio-build", "2.1", sha256(b"receiver").hexdigest())
CERBERUS = BoardManifest("cerberus-a", "B", "panel-1", (MAIN, RADIO))


def issues(result):
    return {row.field: row.state for row in result.checks if row.state != "match"}


@pytest.mark.parametrize("board", [DRAGON_240, DRAGON_480, SKID_C3, SKID_S3, CERBERUS])
def test_exact_manifests_match_without_claiming_an_installed_build(board):
    result = match_board(board, replace(board, images=tuple(reversed(board.images))))
    assert result.verdict == "manifest_match"
    assert result.clock_consistent is None
    assert all(row.state == "missing" for row in result.reported_versions)


def test_dragon_detector_display_and_image_are_independent_checks():
    wrong_display = replace(DRAGON_240, display=DRAGON_480.display)
    assert issues(match_board(DRAGON_240, wrong_display)) == {"display": "conflict"}
    swapped = replace(DRAGON_240, images=DRAGON_480.images)
    assert issues(match_board(DRAGON_240, swapped)) == {"main.sha256": "conflict"}


def test_skid_detector_chip_variants_cannot_share_a_release_by_name():
    assert issues(match_board(SKID_C3, SKID_S3)) == {
        "board_id": "conflict", "main.chip": "conflict", "main.sha256": "conflict",
    }
    image = replace(SKID_C3.images[0], chip="esp32s3")
    assert issues(match_board(SKID_C3, replace(SKID_C3, images=(image,)))) == {
        "main.chip": "conflict",
    }


def test_cerberus_swapped_bytes_with_correct_labels_fail_both_roles():
    swapped = (
        ProcessorImage.from_bytes("main", "chip-m", "display-build", "3.0", b"receiver"),
        ProcessorImage.from_bytes("radio", "chip-r", "radio-build", "2.1", b"screen"),
    )
    result = match_board(CERBERUS, replace(CERBERUS, images=swapped))
    assert result.verdict == "conflict"
    assert issues(result) == {"main.sha256": "conflict", "radio.sha256": "conflict"}
    assert FieldCheck("radio.sha256", RADIO.sha256, MAIN.sha256) in result.checks


def test_missing_radio_release_version_cannot_be_filled_by_a_report():
    partial = replace(CERBERUS, images=(MAIN, replace(RADIO, version=None)))
    result = match_board(CERBERUS, partial, reported_versions={"radio": "2.1"})
    assert result.verdict == "incomplete"
    assert issues(result) == {"radio.version": "missing"}
    assert result.reported_versions[1].state == "match"
    assert match_board(partial, CERBERUS).verdict == "incomplete"


def test_missing_radio_report_and_clock_change_are_separate_from_manifest_checks():
    result = match_board(CERBERUS, CERBERUS, reported_versions={"main": "2.9"},
                         clock_consistent=False)
    assert result.verdict == "manifest_match"
    assert result.clock_consistent is False
    assert result.reported_versions == (
        FieldCheck("main.version", "3.0", "2.9"),
        FieldCheck("radio.version", "2.1", None),
    )
    assert [row.state for row in result.reported_versions] == ["conflict", "missing"]


def test_revision_conflict_preserves_missing_radio_evidence():
    partial = replace(CERBERUS, images=(MAIN,))
    assert match_board(CERBERUS, partial).verdict == "incomplete"
    result = match_board(CERBERUS, replace(partial, revision="b"))
    assert result.verdict == "conflict"
    assert FieldCheck("revision", "B", "b") in result.checks
    assert FieldCheck("radio.processor", "radio", None) in result.checks
    assert issues(result)["radio.version"] == "missing"
    assert issues(match_board(partial, CERBERUS)) == {"radio.processor": "conflict"}


@pytest.mark.parametrize("field", ["board_id", "revision", "display"])
def test_identical_gaps_in_board_identity_do_not_match(field):
    partial = replace(DRAGON_240, **{field: None})
    assert match_board(partial, partial).verdict == "incomplete"


@pytest.mark.parametrize("field", ["chip", "release_id", "version", "sha256"])
def test_each_release_field_is_required_and_compared_even_with_a_matching_report(field):
    for value, state in [(None, "missing"), ("a" * 64, "conflict")]:
        candidate = replace(CERBERUS, images=(MAIN, replace(RADIO, **{field: value})))
        result = match_board(CERBERUS, candidate, reported_versions={"radio": RADIO.version})
        assert issues(result) == {f"radio.{field}": state}


def test_a_name_or_empty_image_list_never_proves_a_match():
    name = BoardManifest("Dragon Detector")
    assert match_board(name, name, clock_consistent=True).verdict == "incomplete"
    for images in ((), (RADIO,)):
        partial = replace(CERBERUS, images=images)
        assert match_board(partial, partial).verdict == "incomplete"


@pytest.mark.parametrize("digest", ["", "f" * 63, "g" * 64, "a" * 65, "f" * 64 + "\n", True])
def test_malformed_digest_cannot_be_used_as_a_pin(digest):
    with pytest.raises(ValueError, match="SHA-256"):
        replace(MAIN, sha256=digest)


def test_digest_hex_case_is_immaterial():
    candidate = replace(CERBERUS, images=(replace(MAIN, sha256=MAIN.sha256.upper()), RADIO))
    assert match_board(CERBERUS, candidate).verdict == "manifest_match"


def test_invalid_inputs_cannot_displace_a_role_or_supply_evidence():
    with pytest.raises(ValueError, match="only once"):
        replace(CERBERUS, images=(MAIN, RADIO, RADIO))
    with pytest.raises(ValueError, match="role"):
        replace(MAIN, processor="Radio")
    with pytest.raises(ValueError, match="labels"):
        replace(MAIN, version=" ")
    with pytest.raises(ValueError, match="bytes"):
        ProcessorImage.from_bytes("main", "chip-m", "display-build", "3.0", b"")
    with pytest.raises(ValueError, match="clock"):
        match_board(CERBERUS, CERBERUS, clock_consistent=1)
    with pytest.raises(ValueError, match="role"):
        match_board(CERBERUS, CERBERUS, reported_versions={"other": "1.0"})
