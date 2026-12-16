import hashlib

from src.core.toolkit.backup_diff import (
    BackupExtent,
    BackupManifest,
    ByteRange,
    compare_backups,
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def manifest(image, *, format="raw", size=None, size_detected=True,
             chip="esp32", board_id="board-a", spans=((0, 4), (4, 4))):
    return BackupManifest(
        format, chip, board_id, len(image) if size is None else size,
        size_detected, digest(image),
        tuple(BackupExtent(start, length, digest(image[start:start + length]))
              for start, length in spans),
    )


def test_one_changed_extent_and_omitted_region():
    before = b"aaaabbbbzzzz"
    after = b"aaaacccczzzz"
    result = compare_backups(manifest(before), before, manifest(after), after)

    assert result.verified
    assert result.changed == (ByteRange(4, 8),)
    assert result.digest_coverage_left == (ByteRange(0, 4), ByteRange(4, 8))
    assert result.digest_coverage_right == result.digest_coverage_left
    assert result.omitted_left == result.omitted_right == (ByteRange(8, 12),)
    assert result.target_match is True
    assert result.restore_compatibility == "unknown"


def test_truncated_backup_stays_unverified():
    whole = b"aaaabbbb"
    left = manifest(whole)
    result = compare_backups(left, whole[:-1], left, whole)

    assert not result.verified
    assert result.changed == ()
    assert any("length" in issue for issue in result.issues)
    assert any("truncated" in issue for issue in result.issues)
    assert result.restore_compatibility == "unknown"


def test_unknown_package_stays_unverified_without_parsing():
    package = b"unknown package bytes"
    unknown = manifest(package, format="qflipper-package", spans=())
    result = compare_backups(unknown, package, unknown, package)

    assert not result.verified
    assert result.changed == ()
    assert result.digest_coverage_left == result.digest_coverage_right == ()
    assert result.target_match is None
    assert result.restore_compatibility == "unknown"


def test_assumed_size_and_target_difference_do_not_verify():
    image = b"aaaabbbb"
    a = manifest(image, size_detected=False)
    b = manifest(image, board_id="board-b")
    result = compare_backups(a, image, b, image)

    assert not result.verified
    assert result.target_match is False
    assert result.changed == ()
    assert "left: flash size was assumed" in result.issues


def test_extent_digest_mismatch_does_not_claim_a_change():
    image = b"aaaabbbb"
    good = manifest(image)
    wrong = BackupManifest("raw", "esp32", "board-a", 8, True, digest(image),
                           (BackupExtent(0, 4, digest(b"xxxx")), BackupExtent(4, 4, digest(b"bbbb"))))
    result = compare_backups(good, image, wrong, image)

    assert not result.verified
    assert result.changed == ()
    assert any("extent digest mismatch" in issue for issue in result.issues)


def test_overlapping_extents_do_not_claim_a_change():
    image = b"aaaabbbb"
    good = manifest(image)
    wrong = BackupManifest("raw", "esp32", "board-a", 8, True, digest(image),
                           (BackupExtent(0, 4, digest(b"xxxx")), BackupExtent(3, 5, digest(b"abbbb"))))
    result = compare_backups(good, image, wrong, image)

    assert not result.verified
    assert result.changed == ()
    assert any("overlapping" in issue for issue in result.issues)
