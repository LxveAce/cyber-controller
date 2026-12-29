from hashlib import sha256
from itertools import islice

from src.core.drive import legacy_folder as old
from src.core.field import streams
from src.core.field.survey_keep import CheckResult, Difference
from src.core.field.survey_rows import object_of

from . import Comparison


def _prefix(pair, name, stamp):
    staged = pair.staged
    source = streams.stream(name)

    def lines():
        return islice(staged.store.lines(staged.session, source), stamp.lines)

    size = damaged = count = 0
    torn = False
    digest = sha256()
    for count, line in enumerate(lines(), 1):
        if (type(line.ord) is not int or line.ord != count or torn
                or type(line.ended) is not bool or not line.ended and count != stamp.lines):
            return Difference("bytes", stamp.name, count, None, None)
        data = line.raw if line.raw is not None else line.text.encode()
        if line.ended and (object_of(data) is None) != (line.raw is not None):
            return Difference("bytes", stamp.name, count, None, None)
        digest.update(data)
        if line.ended:
            digest.update(b"\n")
        size += len(data) + line.ended
        damaged += line.raw is not None
        torn = not line.ended
    found = digest.hexdigest()
    if (count, size, damaged, torn, found) != (
            stamp.lines, stamp.size, stamp.damaged, stamp.torn, stamp.sha256):
        copied = lines()
        where = next((item.ord for item in old.file_lines(pair.folder, name)
                      if item != next(copied, None)), None)
        return Difference("bytes", stamp.name, where, stamp.sha256, found)


def check(pair: Comparison) -> CheckResult:
    stamps = {item.name: item for item in pair.staged.files}
    originals = {item.name: item for item in pair.folder.files}
    differences = []
    for name in old.ROW_FILES:
        file = name + ".jsonl"
        stamp = originals.get(file)
        if (stamp is None) != (file not in stamps):
            differences.append(Difference("bytes", file, None, None, None))
        elif stamp and (difference := _prefix(pair, name, stamp)):
            differences.append(difference)
    return CheckResult(tuple(differences))
