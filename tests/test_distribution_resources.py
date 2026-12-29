"""Distribution-resource declarations and installed-layout lookup."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest

from scripts import gen_frozen_resource_manifest
from scripts import verify_distribution_resources as verify
from src.core import resources

ROOT = Path(__file__).resolve().parent.parent
TABLE_NOTES = ("src/config/ble_company_ids.SOURCE.md", "src/config/oui_table.SOURCE.md")


def test_recon_catalog_note_has_the_catalog_digest():
    catalog = ROOT / "data" / "recon" / "device_catalog.json"
    note = (catalog.parent / "PROVENANCE.md").read_text(encoding="utf-8")
    digest = hashlib.sha256(catalog.read_bytes()).hexdigest()
    assert f"SHA-256 `{digest}`" in note


def test_each_data_files_pattern_matches_a_source_file():
    import tomllib

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    for patterns in project["tool"]["setuptools"]["data-files"].values():
        for pattern in patterns:
            assert any(path.is_file() for path in ROOT.glob(pattern)), pattern


def test_each_lookup_table_has_a_note_that_every_way_of_shipping_takes():
    """The wheel through package data, the builds through build.py (tested with the build), and
    both checkers ask for it."""
    import tomllib
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "config/*.SOURCE.md" in project["tool"]["setuptools"]["package-data"]["src"]
    for note in TABLE_NOTES:
        table = ROOT / note.replace(".SOURCE.md", ".tsv.gz")
        assert (ROOT / note).is_file() and table.is_file(), note
        assert note in verify.REQUIRED_SUFFIXES, "the wheel checker does not ask for " + note
        assert note in gen_frozen_resource_manifest.DECLARED_FILES, (
            "the frozen-resource inventory does not declare " + note)
    assert sorted(path.name for path in (ROOT / "src" / "config").glob("*.tsv.gz")) == sorted(
        Path(note).name.replace(".SOURCE.md", ".tsv.gz") for note in TABLE_NOTES), (
        "a table with no note, or a note with no table")


def test_the_bluetooth_table_note_holds_the_licence_of_its_source():
    """Upstream's LICENSE file is BSD 3-Clause text, whose second condition asks a redistribution
    in binary form to reproduce the notice, the conditions and the disclaimer."""
    note = (ROOT / TABLE_NOTES[0]).read_text(encoding="utf-8")
    licence = note.split("## Upstream licence", 1)[1]

    for line in ("Copyright (c) 2019 - 2020, Nordic Semiconductor ASA",
                 "1. Redistributions of source code must retain the above copyright notice, this "
                 "list of conditions and the following disclaimer.",
                 "2. Redistributions in binary form must reproduce the above copyright notice, "
                 "this list of conditions and the following disclaimer in the documentation "
                 "and/or other materials provided with the distribution.",
                 "3. Neither the name of Nordic Semiconductor ASA nor the names of its "
                 "contributors may be used to endorse or promote products derived from this "
                 "software without specific prior written permission.",
                 'THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"'):
        assert line in licence, line
    assert "**License:** BSD 3-Clause" in note and "**License:** MIT" not in note


def test_resource_path_falls_back_to_installed_share(monkeypatch, tmp_path):
    primary = tmp_path / "site-packages"
    prefix = tmp_path / "venv"
    installed = prefix / "share" / "cyber-controller" / "assets" / "cc-logo.png"
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"logo")

    monkeypatch.setattr(resources, "_base_dir", lambda: primary)

    def fake_get_path(name):
        return str(primary if name in {"purelib", "platlib"} else prefix)

    monkeypatch.setattr(resources.sysconfig, "get_path", fake_get_path)

    assert resources.resource_path("assets", "cc-logo.png") == installed


def test_resource_path_supports_pip_target_layout(monkeypatch, tmp_path):
    target = tmp_path / "target"
    installed = target / "share" / "cyber-controller" / "docs" / "HOWTO.md"
    installed.parent.mkdir(parents=True)
    installed.write_text("target install", encoding="utf-8")

    monkeypatch.setattr(resources, "_base_dir", lambda: target)
    monkeypatch.setattr(resources.site, "getusersitepackages", lambda: str(tmp_path / "elsewhere"))
    monkeypatch.setattr(resources.sys, "prefix", str(tmp_path / "system"))

    assert resources.resource_path("docs", "HOWTO.md") == installed


def test_pip_target_does_not_borrow_missing_resource_from_system(monkeypatch, tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    system = tmp_path / "system"
    unrelated = system / "share" / "cyber-controller" / "assets" / "cc-logo.png"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(b"different installation")

    def fake_get_path(name):
        if name in {"purelib", "platlib"}:
            return str(system / "Lib" / "site-packages")
        return str(system)

    monkeypatch.setattr(resources, "_base_dir", lambda: target)
    monkeypatch.setattr(resources.site, "getusersitepackages", lambda: str(tmp_path / "user-site"))
    monkeypatch.setattr(resources.sysconfig, "get_path", fake_get_path)

    assert resources.resource_path("assets", "cc-logo.png") == target / "assets" / "cc-logo.png"


def test_nested_pip_target_does_not_borrow_from_outer_user_site(monkeypatch, tmp_path):
    user_base = tmp_path / "user"
    user_site = user_base / "Python312" / "site-packages"
    nested_target = user_site / "isolated-target"
    nested_target.mkdir(parents=True)
    unrelated = user_base / "share" / "cyber-controller" / "assets" / "cc-logo.png"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(b"outer user installation")

    monkeypatch.setattr(resources, "_base_dir", lambda: nested_target)
    monkeypatch.setattr(resources.site, "getusersitepackages", lambda: str(user_site))
    monkeypatch.setattr(resources.site, "getuserbase", lambda: str(user_base))

    assert (
        resources.resource_path("assets", "cc-logo.png")
        == nested_target / "assets" / "cc-logo.png"
    )


def test_resource_path_supports_pip_user_layout(monkeypatch, tmp_path):
    user_base = tmp_path / "user"
    user_site = user_base / "lib" / "site-packages"
    installed = user_base / "share" / "cyber-controller" / "assets" / "cc-logo.png"
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"user install")

    monkeypatch.setattr(resources, "_base_dir", lambda: user_site)
    monkeypatch.setattr(resources.site, "getusersitepackages", lambda: str(user_site))
    monkeypatch.setattr(resources.site, "getuserbase", lambda: str(user_base))
    monkeypatch.setattr(resources.sys, "prefix", str(tmp_path / "system"))

    assert resources.resource_path("assets", "cc-logo.png") == installed


def test_resource_path_prefers_source_or_bundle_layout(monkeypatch, tmp_path):
    primary = tmp_path / "source"
    source_file = primary / "assets" / "cc-logo.png"
    source_file.parent.mkdir(parents=True)
    source_file.write_bytes(b"source")

    prefix = tmp_path / "venv"
    installed = prefix / "share" / "cyber-controller" / "assets" / "cc-logo.png"
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"installed")

    monkeypatch.setattr(resources, "_base_dir", lambda: primary)
    monkeypatch.setattr(resources.sys, "prefix", str(prefix))

    assert resources.resource_path("assets", "cc-logo.png") == source_file


def test_wheel_verifier_accepts_complete_synthetic_artifact(tmp_path):
    wheel = tmp_path / "cyber_controller-0-py3-none-any.whl"
    members = set(verify.REQUIRED_SUFFIXES)
    assert {name for name in members if name.endswith("/cyber_dark.qss")} == {
        "src/ui/qtshell/theme/cyber_dark.qss"}
    for prefix, minimum in verify.MINIMUM_PREFIX_COUNTS.items():
        members.update(f"{prefix}fixture-{index}.data" for index in range(minimum))
    with zipfile.ZipFile(wheel, "w") as archive:
        for member in members:
            archive.writestr(member, b"fixture")

    assert verify.missing_resources(wheel) == []


def test_wheel_verifier_reports_missing_and_truncated_groups(tmp_path):
    wheel = tmp_path / "cyber_controller-0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("src/config/profiles/only-one.json", b"{}")

    failures = verify.missing_resources(wheel)
    assert any("missing resource" in failure for failure in failures)
    assert any("src/config/profiles/" in failure for failure in failures)


def test_wheel_verifier_rejects_encrypted_executable_packs(tmp_path):
    wheel = tmp_path / "cyber_controller-0-py3-none-any.whl"
    members = set(verify.REQUIRED_SUFFIXES)
    for prefix, minimum in verify.MINIMUM_PREFIX_COUNTS.items():
        members.update(f"{prefix}fixture-{index}.data" for index in range(minimum))
    members.add("src/config/tools/aircrack-ng.pack")
    with zipfile.ZipFile(wheel, "w") as archive:
        for member in members:
            archive.writestr(member, b"fixture")

    failures = verify.missing_resources(wheel)
    assert failures == ["forbidden distribution member (.pack): src/config/tools/aircrack-ng.pack"]


def test_wheel_verifier_rejects_a_non_zip(tmp_path):
    not_a_wheel = Path(tmp_path, "broken.whl")
    not_a_wheel.write_text("not a zip", encoding="utf-8")

    failures = verify.missing_resources(not_a_wheel)
    assert len(failures) == 1
    assert "could not read wheel" in failures[0]


def _complete_wheel_members():
    members = set(verify.REQUIRED_SUFFIXES)
    for prefix, minimum in verify.MINIMUM_PREFIX_COUNTS.items():
        members.update(f"{prefix}fixture-{index}.data" for index in range(minimum))
    return members


@pytest.mark.parametrize("name", ["HOWTO.md", "USER_GUIDE.md", "WORKSPACE_GUIDE.md", "RECON.md"])
def test_wheel_requires_each_help_guide(tmp_path, name):
    wheel = tmp_path / "without-guide.whl"
    guide = f"share/cyber-controller/docs/{name}"
    with zipfile.ZipFile(wheel, "w") as archive:
        for member in _complete_wheel_members() - {guide}:
            archive.writestr(member, b"fixture")

    assert verify.missing_resources(wheel) == [f"missing resource: {guide}"]


def test_wheel_verifier_requires_each_declared_resource(tmp_path):
    # Dropping any single required resource from an otherwise-complete wheel must be reported, so a
    # newly declared module (e.g. the offline-map outline) cannot silently fall out of a build.
    complete = _complete_wheel_members()
    for suffix in verify.REQUIRED_SUFFIXES:
        wheel = tmp_path / "cyber_controller-0-py3-none-any.whl"
        with zipfile.ZipFile(wheel, "w") as archive:
            for member in complete - {suffix}:
                archive.writestr(member, b"fixture")
        assert f"missing resource: {suffix}" in verify.missing_resources(wheel)


def test_wheel_requires_mesh_status_card_script(tmp_path):
    resource = "src/ui/web/static/mesh_status.js"
    assert resource in verify.REQUIRED_SUFFIXES

    complete = _complete_wheel_members()
    without_it = tmp_path / "without-mesh.whl"
    with zipfile.ZipFile(without_it, "w") as archive:
        for member in complete - {resource}:
            archive.writestr(member, b"fixture")
    assert f"missing resource: {resource}" in verify.missing_resources(without_it)

    with_it = tmp_path / "with-mesh.whl"
    with zipfile.ZipFile(with_it, "w") as archive:
        for member in complete:
            archive.writestr(member, b"fixture")
    assert verify.missing_resources(with_it) == []


def test_wheel_requires_incident_workspace_script(tmp_path):
    resource = "src/ui/web/static/incident_workspace.js"
    assert resource in verify.REQUIRED_SUFFIXES

    complete = _complete_wheel_members()
    without_it = tmp_path / "without-incident.whl"
    with zipfile.ZipFile(without_it, "w") as archive:
        for member in complete - {resource}:
            archive.writestr(member, b"fixture")
    assert f"missing resource: {resource}" in verify.missing_resources(without_it)

    with_it = tmp_path / "with-incident.whl"
    with zipfile.ZipFile(with_it, "w") as archive:
        for member in complete:
            archive.writestr(member, b"fixture")
    assert verify.missing_resources(with_it) == []
