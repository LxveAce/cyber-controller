"""List the test files for one hosted Windows job."""

import argparse
import sys
from collections.abc import Sequence
from fnmatch import fnmatch
from pathlib import Path


def hosted_files(root: Path) -> list[str]:
    tests = root / "tests"
    files = []
    for path in tests.rglob("*.py"):
        if path.suffix != ".py" or not path.is_file():
            continue
        has_prefix = fnmatch(path.name, "test_*.py")
        if not has_prefix and not fnmatch(path.name, "*_test.py"):
            continue
        if path.parent == tests and has_prefix:
            if "qapp" in path.read_text(encoding="utf-8", errors="ignore"):
                continue
        files.append(path.relative_to(root).as_posix())
    return sorted(files)


def shard(files: Sequence[str], index: int, count: int) -> list[str]:
    if not 1 <= index <= count:
        raise ValueError("expected 1 <= index <= count")
    return sorted(files)[index - 1::count]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("index", type=int)
    parser.add_argument("count", type=int)
    args = parser.parse_args(argv)
    files = hosted_files(Path(__file__).resolve().parents[1])
    try:
        paths = shard(files, args.index, args.count)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2

    print(f"shard {args.index} of {args.count}: {len(paths)} of {len(files)} test files",
          file=sys.stderr)
    if not paths:
        return 1
    print(*paths, sep="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
