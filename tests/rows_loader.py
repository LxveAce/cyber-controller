"""Read extra inventory rows without letting a later file replace an earlier row."""
import json
from pathlib import Path


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


class Rows:
    def __init__(self, test_file, **schemas):
        test = Path(test_file)
        self.folder = Path("rows") / test.stem.removeprefix("test_")
        self.tables = {name: [] for name in schemas}
        for path in sorted((test.parent / self.folder).glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
            except ValueError as error:
                raise AssertionError(f"{path}: {error}") from error
            assert isinstance(data, list) and data, f"{path}: expected a nonempty array of rows"
            for index, row in enumerate(data, 1):
                where = f"{path.name} row {index}"
                assert isinstance(row, dict), f"{where}: expected an object"
                table = row.get("table")
                assert isinstance(table, str) and table in schemas, (
                    f"{where}: unknown table {table}")
                fields = set(schemas[table].split())
                assert row.keys() == fields | {"table"}, f"{where}: expected {schemas[table]}"
                for name in fields:
                    value = row[name]
                    if name == "body":
                        assert value is None or isinstance(value, dict), f"{where}: invalid body"
                    elif name == "count":
                        # bool is an int subclass; true must not pass for 1.
                        assert type(value) is int, f"{where}: expected a whole number for count"
                    else:
                        assert isinstance(value, str) and (value.strip() or name in (
                            "place", "function")), f"{where}: expected text for {name}"
                self.tables[table].append((where, row))

    def additions(self, table, existing, *keys):
        """Index extra rows by the same key as the original inventory."""
        origins = dict.fromkeys(existing, table)
        added = {}
        for where, row in self.tables[table]:
            key = tuple(row[name] for name in keys)
            if len(keys) == 1:
                key = key[0]
            assert key not in origins, f"{key!r} in both {origins[key]} and {where}"
            origins[key] = where
            added[key] = row
        return added

    def hint(self, module, table, **fields):
        path = self.folder / f"{Path(module).stem}.json"
        return f"Add to tests/{path.as_posix()}\n" + json.dumps([{"table": table, **fields}])

    @staticmethod
    def check(found, listed, suggest):
        missing = set(found) - set(listed)
        stale = set(listed) - set(found)
        errors = [suggest(key) for key in sorted(missing)]
        if stale:
            errors.append(f"Remove obsolete rows {sorted(stale)!r}")
        assert not errors, "\n".join(errors)
