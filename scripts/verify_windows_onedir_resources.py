#!/usr/bin/env python3
"""Check the staged Windows PyInstaller 6 onedir tree, without running it.

Expected layout is CyberController.exe beside _internal/. Manifest resource
paths are relative to _internal. Other layouts fail closed. The entire tree's
names and metadata are inspected before any required resource bytes are read.
Every .pack entry is forbidden, including unlisted names and case variants.

Only local drive paths on Windows are supported. Symlinks, reparse points,
multiple hard links, ambiguous names, and observed path aliases are refused.
The caller must keep the tree and manifest immutable for the whole check.
Metadata checks and later opens are not atomic; concurrent replacement and
filesystem aliases not exposed by these checks remain outside this contract.

source_identity accepts only the generator's four identity fields as caller
labels. Format validation does not verify Git provenance. The generator/caller
must bind expected inventory and hashes to the exact source commit and tree.
A clean report covers the staged filesystem inventory and required resource
bytes. It does not inspect archive members inside EXEs/DLLs, an installer,
signatures, platform dependencies, installed files, or runtime readiness.
The separate Linux onefile CArchive verifier retains its own narrow contract.

Usage: verify_windows_onedir_resources.py --bundle dist/CyberController
           --manifest source-resources.json
Output: strict JSON on stdout. Exit 0 = clean, 1 = findings, 2 = input/output error.
Consumers must require both a complete report and exit 0 for a clean verdict.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata


class VerificationError(Exception):
    """A finite finding without resource content."""


class InputError(VerificationError):
    """The supplied manifest or host is unsupported."""


@dataclass(frozen=True)
class Node:
    path: Path
    metadata: os.stat_result


@dataclass(frozen=True)
class Resource:
    path: str
    sha256: str
    size: int


_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
_RESERVED.update(prefix + digit for prefix in ("COM", "LPT")
                 for digit in "123456789\u00b9\u00b2\u00b3")


def canonical_path(name: str) -> str:
    if type(name) is not str or not name or unicodedata.normalize("NFC", name) != name:
        raise VerificationError("invalid or non-NFC path")
    for part in name.split("/"):
        if (part in ("", ".", "..") or part.endswith((" ", "."))
                or any(ord(char) < 32 or unicodedata.category(char) == "Cs" or char in '\\:*?"<>|' for char in part)
                or part.split(".", 1)[0].rstrip(" ").upper() in _RESERVED):
            raise VerificationError(f"unsupported Windows path: {name!r}")
    return name


def _inspect(path: Path) -> os.stat_result:
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise VerificationError(f"link or reparse point: {path}")
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise VerificationError(f"non-ordinary filesystem node: {path}")
    if not info.st_ino or (stat.S_ISREG(info.st_mode) and info.st_nlink != 1):
        raise VerificationError(f"unavailable identity or multiply linked file: {path}")
    try:
        resolved = path.resolve(strict=True)
    except RuntimeError as exc:
        raise VerificationError(f"cannot resolve path: {path}") from exc
    if os.path.normcase(str(resolved)) != os.path.normcase(str(path)):
        raise VerificationError(f"resolved path alias: {path}")
    return info


def _checked_path(path: Path) -> Node:
    if path.drive and not path.is_absolute():
        raise VerificationError("drive-relative paths are unsupported")
    absolute = path if path.is_absolute() else Path.cwd() / path
    if (not absolute.is_absolute() or ".." in absolute.parts
            or not re.fullmatch(r"[A-Za-z]:", absolute.drive)):
        raise VerificationError("a local absolute drive path without traversal is required")
    info = None
    for component in reversed((absolute, *absolute.parents)):
        if component != Path(absolute.anchor):
            canonical_path(component.name)
            if not any(child.name == component.name for child in component.parent.iterdir()):
                raise VerificationError(f"non-canonical or short-name alias: {component}")
        info = _inspect(component)
        if component != absolute and not stat.S_ISDIR(info.st_mode):
            raise VerificationError(f"ancestor is not a directory: {component}")
    return Node(absolute, info)


def _fingerprint(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def inventory(bundle: Path) -> dict[str, Node]:
    root = _checked_path(bundle)
    if not stat.S_ISDIR(root.metadata.st_mode):
        raise VerificationError("bundle must be a directory")
    nodes = {"": root}
    identities = {(root.metadata.st_dev, root.metadata.st_ino)}
    folded, upper = set(), set()
    pending = [root.path]
    while pending:
        directory = pending.pop()
        for path in sorted(directory.iterdir(), key=lambda item: item.name):
            name = canonical_path(path.relative_to(root.path).as_posix())
            if name.casefold() in folded or name.upper() in upper:
                raise VerificationError(f"ambiguous tree path: {name}")
            info = _inspect(path)
            identity = (info.st_dev, info.st_ino)
            if identity in identities or info.st_dev != root.metadata.st_dev:
                raise VerificationError(f"repeated identity or cross-volume alias: {name}")
            identities.add(identity)
            folded.add(name.casefold())
            upper.add(name.upper())
            nodes[name] = Node(path, info)
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
    return nodes


def _read_file(node: Node, *, collect: bool = False) -> tuple[str, int, bytes]:
    if node.path.name.casefold().endswith(".pack"):
        raise VerificationError("forbidden .pack file cannot be read")
    current = _checked_path(node.path)
    expected = _fingerprint(node.metadata)
    if not stat.S_ISREG(current.metadata.st_mode) or _fingerprint(current.metadata) != expected:
        raise VerificationError(f"file changed since inventory: {node.path}")
    digest, size, chunks = hashlib.sha256(), 0, []
    with current.path.open("rb") as stream:
        if _fingerprint(os.fstat(stream.fileno())) != expected:
            raise VerificationError(f"opened file differs from inventory: {node.path}")
        remaining = node.metadata.st_size
        while remaining:
            chunk = stream.read(min(1024 * 1024, remaining))
            if not chunk:
                raise VerificationError(f"file shortened during read: {node.path}")
            digest.update(chunk)
            size += len(chunk)
            remaining -= len(chunk)
            if collect:
                chunks.append(chunk)
        if stream.read(1):
            raise VerificationError(f"file grew during read: {node.path}")
        if _fingerprint(os.fstat(stream.fileno())) != expected:
            raise VerificationError(f"file changed during read: {node.path}")
    if size != node.metadata.st_size or _fingerprint(_checked_path(node.path).metadata) != expected:
        raise VerificationError(f"file changed after read: {node.path}")
    return digest.hexdigest(), size, b"".join(chunks)


def _unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError("duplicate manifest object key")
        result[key] = value
    return result


def _reject_json_constant(_value: str):
    raise InputError("manifest contains a non-finite JSON constant")


def _source_identity(value: object) -> dict:
    if (type(value) is not dict
            or set(value) != {"commit", "tree", "verified", "verified_against"}
            or value["verified"] is not True or value["verified_against"] != "git"
            or any(type(value[key]) is not str
                   or not re.fullmatch(r"[0-9a-f]{40}", value[key])
                   for key in ("commit", "tree"))):
        raise InputError("source_identity must match the generator's four identity fields")
    return {"commit": value["commit"], "tree": value["tree"],
            "verified": True, "verified_against": "git"}


def load_manifest(path: Path) -> tuple[list[Resource], dict, str]:
    try:
        digest, _, payload = _read_file(_checked_path(path), collect=True)
        data = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object,
                          parse_constant=_reject_json_constant)
        if (type(data) is not dict or type(data.get("resources")) is not list
                or not data["resources"] or data.get("untracked_extras") != []):
            raise InputError("manifest requires nonempty resources and empty untracked_extras")
        identity = _source_identity(data.get("source_identity"))
        resources, folded, upper = [], set(), set()
        for row in data["resources"]:
            if type(row) is not dict:
                raise InputError("manifest resource must be an object")
            name = canonical_path(row.get("path"))
            if any(part.casefold().endswith(".pack") for part in name.split("/")):
                raise InputError(f"forbidden .pack manifest path: {name}")
            if name.casefold() in folded or name.upper() in upper:
                raise InputError(f"ambiguous manifest path: {name}")
            if (row.get("required") is not True or row.get("opaque") is not False
                    or type(row.get("size")) is not int or row["size"] < 0
                    or type(row.get("sha256")) is not str
                    or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])):
                raise InputError(f"expected required non-opaque size and SHA256: {name}")
            folded.add(name.casefold())
            upper.add(name.upper())
            resources.append(Resource(name, row["sha256"], row["size"]))
        return resources, identity, digest
    except (OSError, UnicodeError, ValueError, RecursionError, VerificationError) as exc:
        raise InputError(f"manifest rejected: {exc}") from exc


def verify(bundle: Path, manifest_path: Path) -> dict:
    report = {
        "clean": False, "inventory_complete": False, "checked": [], "errors": [],
        "scope": "Windows staged onedir filesystem with _internal resources only",
        "source_identity_note": "caller label; source commit/tree provenance is not verified here",
        "limits": [
            "immutable staging tree and manifest required; pathname checks are not atomic",
            "unreported filesystem aliases and concurrent replacement remain outside this contract",
            "no inspection inside executables, libraries or archives",
            "no installer, signature, installed-tree or platform/runtime qualification",
        ],
    }
    if os.name != "nt":
        raise InputError("this verifier requires a Windows host")
    try:
        nodes = inventory(bundle)
        report["inventory_complete"] = True
        report["entry_count"] = len(nodes) - 1
        errors = report["errors"]
        for name in sorted(nodes):
            if name and name.rsplit("/", 1)[-1].casefold().endswith(".pack"):
                errors.append(f"forbidden .pack tree entry: {name}")
        top = {name for name in nodes if name and "/" not in name}
        if (top != {"CyberController.exe", "_internal"}
                or not stat.S_ISREG(nodes["CyberController.exe"].metadata.st_mode)
                or not stat.S_ISDIR(nodes["_internal"].metadata.st_mode)):
            errors.append("expected only CyberController.exe and the _internal directory at bundle root")
        if errors:
            return report
        resources, identity, manifest_digest = load_manifest(manifest_path)
        report["source_identity"] = identity
        report["manifest_sha256"] = manifest_digest
        for resource in resources:
            node = nodes.get("_internal/" + resource.path)
            checked = {"path": resource.path, "present": node is not None,
                       "expected_sha256": resource.sha256, "expected_size": resource.size,
                       "actual_sha256": None, "actual_size": None, "matches": False}
            report["checked"].append(checked)
            if node is None or not stat.S_ISREG(node.metadata.st_mode):
                errors.append(f"missing required regular file: {resource.path}")
                continue
            if node.metadata.st_size != resource.size:
                errors.append(f"wrong resource size: {resource.path}")
                continue
            try:
                actual, size, _ = _read_file(node)
            except (OSError, VerificationError) as exc:
                errors.append(f"resource read rejected: {resource.path}: {exc}")
                continue
            checked.update(actual_sha256=actual, actual_size=size,
                           matches=actual == resource.sha256 and size == resource.size)
            if not checked["matches"]:
                errors.append(f"wrong resource bytes: {resource.path}")
        report["clean"] = not errors
    except InputError:
        raise
    except (OSError, VerificationError) as exc:
        report["errors"].append(str(exc))
    return report


def _write_report(payload: str, stream) -> bool:
    if stream is None:
        return False
    try:
        if stream.write(payload) != len(payload):
            raise OSError("incomplete report write")
        stream.flush()
    except (OSError, UnicodeError, ValueError):
        # Closing a failed buffered stream prevents another flush at shutdown.
        try:
            stream.close()
        except (OSError, UnicodeError, ValueError):
            pass
        return False
    return True


def _emit_report(report: dict, exit_code: int) -> int:
    try:
        payload = json.dumps(report, indent=2, allow_nan=False) + "\n"
    except (TypeError, ValueError, OverflowError, RecursionError):
        payload = '{"clean": false, "output_error": "report serialization failed"}\n'
        exit_code = 2
    if not _write_report(payload, sys.stdout):
        _write_report('{"clean": false, "output_error": "report output failed"}\n', sys.stderr)
        return 2
    return exit_code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Verify a staged Windows _internal onedir tree.")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = verify(args.bundle, args.manifest)
    except InputError as exc:
        return _emit_report({"clean": False, "input_error": str(exc)}, 2)
    return _emit_report(report, 0 if report["clean"] else 1)


if __name__ == "__main__":
    sys.exit(main())
