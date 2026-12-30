"""Write the survey's view of a finished drive in the older folder layout."""

import json
import os
import re
import secrets
from collections.abc import Iterator
from contextlib import ExitStack
from itertools import chain
from pathlib import Path

from src.core.field import files, streams, survey_keep
from src.core.field.source import FileKind
from src.core.field.survey_rows import object_of
from src.core.field.surveydb import Survey

from .legacy_folder import ROW_FILES

_ROWS = {f"{row}.jsonl": streams.stream(row) for row in ROW_FILES}
_ABORT = "unfinished copy of a saved drive"


class DriveChanged(Exception):
    """The drive was saved again while it was being written out. Nothing was left behind."""


def rebuild(survey: Survey, id: str, name: str) -> Iterator[bytes]:
    """Yield one physical line for each visible position, including damaged ones."""
    if name in _ROWS:
        lines = survey.lines(id, _ROWS[name])
    elif re.fullmatch(r"part-[0-9]{5,}\.jsonl", name):
        part = next((p for p in survey.session(id).parts
                     if p.kind == FileKind.CC_JSON and p.filename == name), None)
        if part is None:
            raise ValueError("unknown drive file")
        lines = survey.lines(id, streams.OBSERVATIONS, part=part.index)
    else:
        raise ValueError("unknown drive file")

    torn = None
    for line in lines:
        if torn is not None:
            # Ending a whole object would make the reader count it again after recovery.
            yield (b"!" if object_of(torn) is not None else b"") + torn + b"\n"
            torn = None
        data = line.raw if line.raw is not None else line.text.encode()
        if line.ended:
            yield data + b"\n"
        else:
            torn = data
    if torn is not None:
        yield torn


def _finished(survey, id):
    session = survey.session(id)
    if session.state not in ("stopped", "incomplete"):
        raise ValueError("finish recording before writing this drive as a folder")
    return session


def _destination(survey, target):
    folder = Path(os.path.realpath(target))
    exists = folder.exists()
    if exists and (not folder.is_dir() or any(folder.iterdir())):
        raise ValueError("the folder to write into has to be empty")
    if folder.is_relative_to(os.path.realpath(survey.folder)):
        raise ValueError("a drive is not written into the app's own storage")
    parents = {folder, *folder.parents, *target.absolute().parents}
    if any(os.path.lexists(parent / "session.json") for parent in parents):
        raise ValueError("a drive is not written into another drive's folder")
    return folder, exists


def _remove_empty(folder):
    # A concurrent mkdir may have won the drive name even in a target we made.
    if not any(folder.iterdir()):
        files.remove_tree(folder, reason=_ABORT)


def _make_target(target, abort):
    missing = [target]
    for folder in target.parents:
        if folder.exists():
            break
        missing.append(folder)
    for folder in reversed(missing):
        folder.mkdir()
        abort.callback(_remove_empty, folder)


def _publish(temp, final, made):
    files.move_new(temp, final)
    made[final] = made.pop(temp)


def _write(path, chunks, made, *, required=False):
    first = next(chunks, None)
    if first is None and not required:
        return
    if first is not None:
        chunks = chain((first,), chunks)
    if path.name == "evidence.jsonl":
        # The private writer replaces its destination. Only move_new may claim the final name.
        temp = path.with_name(f".{secrets.token_hex(16)}.tmp")
        files.atomic_write_private(temp, b"".join(chunks))
        made[temp] = temp.stat()
        _publish(temp, path, made)
        return
    with path.open("xb") as output:
        made[path] = os.fstat(output.fileno())
        output.writelines(chunks)
        output.flush()
        os.fsync(output.fileno())


def _discard(folder, made):
    entries = set(folder.iterdir())
    ours = {p for p in entries & made.keys() if os.path.samestat(p.lstat(), made[p])}
    if entries == ours:
        files.remove_tree(folder, reason=_ABORT)
    else:
        for path in ours:
            files.remove_file(path, reason=_ABORT)


def write_folder(survey: Survey, id: str, target: Path) -> None:
    """Publish a new drive under an empty destination, with its manifest last."""
    role = "drive manifest"
    try:
        _finished(survey, id)
        role = "destination folder"
        target, exists = _destination(survey, target)
        role = "drive manifest"
        revision = survey.revision(id)
        session = _finished(survey, id)
        folder = target / session.id
        with ExitStack() as abort:
            if not exists:
                role = "destination folder"
                _make_target(target, abort)
            role = "drive folder"
            folder.mkdir()
            made = {}
            abort.callback(_discard, folder, made)

            role = "drive receipt"
            receipt = survey_keep.receipt(survey, id)
            original = set()
            if receipt and receipt.state == "admitted":
                original = {f.name for f in receipt.files}
            for name, source in _ROWS.items():
                role = f"{source.name.replace('_', ' ')} file"
                _write(folder / name, rebuild(survey, id, name), made, required=name in original)
            role = "recording part"
            for part in session.parts:
                if part.kind == FileKind.CC_JSON:
                    name = part.filename
                    _write(folder / name, rebuild(survey, id, name), made,
                           required=part.state == "complete")

            role = "drive manifest"
            if survey.revision(id) != revision:
                raise DriveChanged
            data = json.dumps(session.to_json(), ensure_ascii=False, allow_nan=False,
                              separators=(",", ":")).encode()
            temp, final = folder / ".session.tmp", folder / "session.json"
            _write(temp, iter((data,)), made)
            _publish(temp, final, made)
            files.sync_folder(folder)
            abort.pop_all()
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and exc.args == ("unknown session",):
            raise
        message = f"Could not write the {role}."
        if exc.errno is None:
            raise OSError(message) from None
        raise OSError(exc.errno, message) from None
