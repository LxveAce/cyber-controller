import os
from hashlib import file_digest
from stat import S_ISREG

from src.core.drive import legacy_folder as old
from src.core.field.survey_keep import CheckResult, Difference

from . import Comparison


def no_links(path):
    for parent in (*reversed(path.absolute().parents), path):
        old._check_path(parent)


def _matches(stamp, stat):
    return S_ISREG(stat.st_mode) and stamp.identity == (
        stat.st_size, stat.st_mtime_ns, stat.st_ino)


def _unchanged(path, stamp):
    no_links(path)
    if not _matches(stamp, path.lstat()):
        return False
    with path.open("rb") as file:
        if not _matches(stamp, os.fstat(file.fileno())):
            return False
        digest = file_digest(file, "sha256")
        if not _matches(stamp, os.fstat(file.fileno())):
            return False
    no_links(path)
    return _matches(stamp, path.lstat()) and digest.hexdigest() == stamp.sha256


def inventory(path, files):
    different = []
    try:
        no_links(path)
        entries = old._files(path)
        for i, stamp in enumerate(files, 1):
            file = entries.get(stamp.name)
            if file is None or not _unchanged(file, stamp):
                different.append(Difference("untouched", f"file-{i}", None, None, None))
        no_links(path)
        if len(entries) > len(files) or old._files(path).keys() != entries.keys():
            different.append(Difference("untouched", "folder", None, None, None))
    except (FileNotFoundError, NotADirectoryError, old.FolderUnreadable) as exc:
        failed = exc.__context__
        if isinstance(failed, OSError) and not isinstance(
                failed, (FileNotFoundError, NotADirectoryError)):
            # A folder that could not be listed was not seen to change.
            raise failed from None
        different.append(Difference("untouched", "folder", None, None, None))
    return tuple(different)


def check(pair: Comparison) -> CheckResult:
    return CheckResult(inventory(pair.folder.path, pair.staged.files))
