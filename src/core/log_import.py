"""Preview local file copies and publish a reviewed group through the drive importer."""

from src.core.field.source import FileKind
from src.integrations.quartermaster.files import ORIGINAL_ONLY, filename_kind
from src.integrations.quartermaster.importer import (
    MAX_BYTES,
    Importer,
    ReviewRequired,
    inspect_file,
    publication_lock,
)

__all__ = ["publication_lock", "MAX_BYTES", "ReviewRequired", "inspect_file", "compare", "commit", "reason"]


def reason(row):
    if row["duplicate"]:
        return "Duplicate. Skipped."
    if row["kind"] == FileKind.UNKNOWN:
        if filename_kind(row["name"]) == FileKind.UNKNOWN:
            return "Unsupported filename."
        if row["rows_bad"]:
            return "No complete rows."
        return "Invalid header or incomplete file."
    notes = list(row["notes"])
    if row["kind"] not in ORIGINAL_ONLY and not row["rows_ok"]:
        notes.append("Header only. No data rows.")
    if row["changed"]:
        notes.append("Changed since last import.")
    if row["rows_bad"]:
        count = row["rows_bad"]
        rows = "1 row" if count == 1 else f"{count} rows"
        notes.insert(0, f"Could not read {rows}. Invalid or incomplete rows stay in the original only.")
    return " ".join(notes)


def compare(store, staged):
    sessions, unreadable = store.catalogue()
    if unreadable:
        raise ReviewRequired("Cannot check earlier recordings. Refresh Library and try again.")
    history = [item for item in sessions if item.origin == "import"]
    return Importer.compare(staged, history)["files"]


def commit(store, name, changed, reviewed):
    return Importer(store).commit([], dict(name=name, confirm_changed=changed), reviewed=reviewed)
