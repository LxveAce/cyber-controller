from hashlib import sha256

from src.core.drive.service import _finished_files
from src.core.field.survey_keep import CheckResult, Difference

from . import Comparison, homes


def _files(front, session):
    files = {}
    try:
        for name, data in _finished_files(front, session, 1):
            files[name] = sha256(data).hexdigest()
    except (OSError, ValueError, OverflowError) as error:
        return files, (type(error), str(error))
    return files, None


def _source(name):
    if name.endswith(".wigle.csv"):
        return "part-" + name.removesuffix(".wigle.csv").rsplit("-", 1)[1]
    return "aircraft.jsonl" if ".aircraft." in name else "mesh_nodes.jsonl"


def check(pair: Comparison) -> CheckResult:
    folder, copy = homes(pair)
    id = pair.projected.id
    before = folder.revision(id), copy.revision(id)
    projected, staged = folder.session(id), copy.session(id)
    if projected.id != staged.id:
        return CheckResult((Difference("finished_files", "session.json", None, None, None),))
    left, first = _files(folder, projected)
    right, second = _files(copy, staged)
    differences = [
        Difference("finished_files", _source(name), None, left.get(name), right.get(name))
        for name in sorted(left.keys() | right.keys()) if left.get(name) != right.get(name)
    ]
    if first != second or before != (folder.revision(id), copy.revision(id)):
        differences.append(Difference("finished_files", "folder", None, None, None))
    return CheckResult(tuple(differences))
