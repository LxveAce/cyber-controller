"""Structural invariants for .github/workflows/build-release.yml — the guarantees that keep a
staged build from ever mutating a published release or building the wrong source. Offline: parses
the YAML, no GitHub calls. If one of these fails, the release pipeline lost a safety property."""
from __future__ import annotations

from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
_WF = _ROOT / ".github" / "workflows" / "build-release.yml"

RAW = _WF.read_text(encoding="utf-8")
# The workflow's comments legitimately DISCUSS the banned constructs (why always() and the
# release action are absent) — string-level assertions must only see functional lines.
CODE = "\n".join(l for l in RAW.splitlines() if not l.lstrip().startswith("#"))
DOC = yaml.safe_load(RAW)
# PyYAML parses the bare `on:` key as boolean True.
ON = DOC.get("on", DOC.get(True))
JOBS = DOC["jobs"]

BUILD_JOBS = ["build-windows", "build-linux", "build-linux-arm", "build-macos"]
CHECKOUT_JOBS = ["preflight", *BUILD_JOBS, "checksums", "virustotal"]


def _steps(job):
    return JOBS[job]["steps"]


def _run_blocks(job):
    return [s["run"] for s in _steps(job) if "run" in s]


def test_dispatch_only_no_release_trigger():
    """Publishing the draft must trigger NOTHING, so the verified draft assets ship untouched."""
    assert set(ON) == {"workflow_dispatch"}, f"unexpected triggers: {set(ON)}"
    assert ON["workflow_dispatch"]["inputs"]["tag"]["required"] is True


def test_same_tag_runs_are_serialized():
    conc = DOC["concurrency"]
    assert "${{ inputs.tag }}" in conc["group"]
    assert conc["cancel-in-progress"] is False, "a running build must finish, not be killed mid-upload"


def test_expected_job_set():
    assert set(JOBS) == {"preflight", *BUILD_JOBS, "checksums", "virustotal"}


def test_every_job_needs_preflight():
    for job in JOBS:
        if job == "preflight":
            continue
        needs = JOBS[job].get("needs")
        needs = [needs] if isinstance(needs, str) else needs
        assert needs and "preflight" in needs, f"{job} does not need preflight"


def test_no_bare_always_conditions():
    """always() would run a job even after a failed preflight (or a cancellation) — banned."""
    assert "always()" not in CODE


def test_required_builds_are_not_best_effort():
    """Every platform binary AND the installer are REQUIRED assets. No job- or step-level
    continue-on-error, so a build that produces nothing fails the run instead of letting checksums
    bless a stale asset left on the draft by an earlier run."""
    for job in BUILD_JOBS:
        assert JOBS[job].get("continue-on-error") in (None, False), f"{job} is best-effort"
        for s in _steps(job):
            assert s.get("continue-on-error") in (None, False), \
                f"{job} step {s.get('name')!r} is best-effort"


def test_aggregation_jobs_require_all_upstream_success():
    """checksums depends on every build job (default needs-success gating), so a failed build skips
    it — a partial run can never yield a green checksum/asset-shape validation. virustotal chains
    through checksums. Neither force-runs on failure via always()/!cancelled()."""
    assert set(JOBS["checksums"]["needs"]) == {"preflight", *BUILD_JOBS}
    assert set(JOBS["virustotal"]["needs"]) == {"preflight", "checksums"}
    for job in ("checksums", "virustotal"):
        cond = JOBS[job].get("if", "") or ""
        assert "always()" not in cond and "cancelled()" not in cond, \
            f"{job} force-runs regardless of upstream failure"


def test_every_checkout_pins_the_exact_tag():
    """Every job that reads repo content — including the scanner — must build/run the tagged source."""
    for job in CHECKOUT_JOBS:
        checkouts = [s for s in _steps(job) if str(s.get("uses", "")).startswith("actions/checkout")]
        assert checkouts, f"{job} has no checkout"
        for s in checkouts:
            assert s["with"]["ref"] == "${{ inputs.tag }}", f"{job} checkout not pinned to inputs.tag"


UPLOAD_WRAPPER = "scripts/release_upload.sh"


def test_uploads_go_through_draft_guarded_wrapper():
    """Every asset mutation runs release_upload.sh, which re-verifies exactly-one-draft immediately
    before uploading — GitHub's single-/failed-job rerun reuses a successful preflight WITHOUT
    re-running it, so a rerun of just a build job after publish would otherwise clobber public
    assets. No inline `gh release upload`; softprops/action-gh-release (which publishes a reused
    draft when `draft: true` is omitted) is absent."""
    assert "softprops/action-gh-release" not in CODE
    wrapper_calls = [r for job in JOBS for r in _run_blocks(job) if UPLOAD_WRAPPER in r]
    assert len(wrapper_calls) >= 6  # 4 platform binaries + installer + SHA256SUMS.txt
    for r in wrapper_calls:
        assert '"$TAG"' in r
    for job in JOBS:  # nothing uploads assets except through the wrapper
        for r in _run_blocks(job):
            assert "gh release upload" not in r, f"{job} uploads outside the wrapper"


def test_upload_wrapper_rechecks_draft_before_uploading():
    wrapper = (_ROOT / "scripts" / "release_upload.sh").read_text(encoding="utf-8")
    assert "release_preflight.py" in wrapper and "gh release upload" in wrapper
    assert wrapper.index("release_preflight.py") < wrapper.index("gh release upload"), \
        "wrapper must re-verify draft status BEFORE uploading"


def test_no_template_expansion_inside_run_blocks():
    """Run scripts must reference $TAG (env), never ${{ … }} — templating user input into shell
    text is an injection vector. (The docker job's workspace mount is the one vetted exception.)"""
    for job in JOBS:
        for r in _run_blocks(job):
            for line in r.splitlines():
                if "${{" in line:
                    assert "${{ github.workspace }}" in line, f"template expansion in {job} run: {line!r}"


def test_tag_env_is_inputs_only():
    """No release.tag_name fallback left — the workflow has no release event anymore."""
    assert "github.event.release" not in RAW
    for job in JOBS:
        env = JOBS[job].get("env", {})
        if "TAG" in env:
            assert env["TAG"] == "${{ inputs.tag }}"


def test_preflight_and_reverification_calls():
    """preflight validates draft+tag; checksums re-verifies draft + the five binaries; virustotal
    re-verifies the full six-asset shape. All via the offline-tested script."""
    assert any("release_preflight.py" in r for r in _run_blocks("preflight"))
    assert any("release_preflight.py" in r and "--require-assets" in r
               for r in _run_blocks("checksums"))
    assert any("release_preflight.py" in r and "--require-assets" in r and "--require-checksums" in r
               for r in _run_blocks("virustotal"))
    # Both consumers download by the exact expected names, not a glob.
    for job in ("checksums", "virustotal"):
        assert any("--list-expected" in r and "gh release download" in r for r in _run_blocks(job))


def test_paginated_release_list_is_slurped():
    """gh api --paginate without --slurp concatenates JSON arrays (invalid JSON for the script)."""
    for job in ("preflight", "checksums", "virustotal"):
        for r in _run_blocks(job):
            if "repos/$GITHUB_REPOSITORY/releases" in r:
                assert "--slurp" in r, f"{job} lists releases without --slurp"


def test_virustotal_requires_secret_and_never_prints_it():
    runs = "\n".join(_run_blocks("virustotal"))
    assert 'if [ -z "$VT_API_KEY" ]' in runs and "exit 1" in runs, \
        "missing VT_API_KEY must FAIL validation, not skip"
    # The key VALUE may be expanded only in that emptiness test — never echoed elsewhere.
    assert runs.replace('-z "$VT_API_KEY"', "").count("$VT_API_KEY") == 0
    assert JOBS["virustotal"]["env"]["VT_API_KEY"] == "${{ secrets.VT_API_KEY }}"


def test_no_other_secrets_referenced():
    assert RAW.count("secrets.") == 1  # only VT_API_KEY; github.token is not a secrets.* ref


# -- the Windows job: pinned inputs, and nothing uploaded before it was checked --------------

WINDOWS_STEPS = [
    "Install the pinned build environment",
    "Build the folder build (what the installer packs)",
    "Check that every resource the app looks up is in the folder",
    "Start the folder build and ask it for its pages",
    "Start the folder build as a person does (window, then chooser)",
    "Build the one-file executable",
    "Start the one-file executable and ask it for its pages",
    "Rename binary",
    "Get Inno Setup at the pinned version",
    "Build installer",
    "Install, start, upgrade and uninstall the installer",
    "Upload release asset (draft-guarded)",
    "Upload installer asset (draft-guarded)",
]


def _windows(name):
    return next(s for s in _steps("build-windows") if s.get("name") == name)["run"]


def test_windows_job_checks_everything_before_it_uploads():
    """The order is the guarantee: a build that fails a check never reaches the draft."""
    names = [s["name"] for s in _steps("build-windows") if "name" in s]
    assert names == WINDOWS_STEPS
    assert all(UPLOAD_WRAPPER in _windows(name) for name in WINDOWS_STEPS[-2:])
    assert not any(UPLOAD_WRAPPER in _windows(name) for name in WINDOWS_STEPS[:-2])


def test_windows_job_installs_exactly_the_pinned_list():
    install = _windows("Install the pinned build environment")
    assert "pip install --no-deps -r requirements-build-windows.txt" in install
    assert "pip check" in install
    everything = "\n".join(_run_blocks("build-windows"))
    assert "pip install pyinstaller" not in everything, "PyInstaller comes from the pinned list"
    assert ".[desktop]" not in everything, "the app is frozen from the checkout, not installed"
    assert "choco install" not in everything, "the installer compiler is pinned too"


def test_windows_job_runs_each_check_on_what_it_just_built():
    assert _windows(WINDOWS_STEPS[1]).strip() == "python build.py --onedir"
    resources = _windows(WINDOWS_STEPS[2])
    assert "check_built_resources.py" in resources and "--strict" in resources
    assert "--bundle dist/CyberController" in resources
    served = _windows(WINDOWS_STEPS[3])
    assert "smoke_web.py dist/CyberController/CyberController.exe" in served
    assert '--expect-version "${TAG#v}"' in served
    window = _windows(WINDOWS_STEPS[4])
    assert window.count("smoke_window.py dist/CyberController/CyberController.exe") == 2
    assert "--chooser" in window
    # Only "this runner has no WebView2" is let through, and it is said out loud.
    assert '"$code" -eq 2' in window and "::warning::" in window and 'exit "$code"' in window
    assert _windows(WINDOWS_STEPS[5]).strip() == "python build.py"
    one_file = _windows(WINDOWS_STEPS[6])
    assert "smoke_web.py dist/CyberController.exe" in one_file
    assert '--expect-version "${TAG#v}"' in one_file
    installed = _windows(WINDOWS_STEPS[10])
    assert "check_installer.py" in installed and "--source ." in installed
    assert "--expect-version $ver" in installed and "$LASTEXITCODE" in installed


def test_windows_job_pins_the_installer_compiler_and_checks_it_before_running_it():
    env = JOBS["build-windows"]["env"]
    assert env["INNO_URL"].startswith("https://github.com/jrsoftware/issrc/releases/download/")
    assert env["INNO_URL"].endswith(".exe")
    assert len(env["INNO_SHA256"]) == 64 and set(env["INNO_SHA256"]) <= set("0123456789abcdef")
    get = _windows("Get Inno Setup at the pinned version")
    assert get.index("Get-FileHash") < get.index("throw") < get.index("Start-Process")
    assert "/CURRENTUSER" in get and "/PORTABLE=1" in get
    assert "$Env:ISCC" in _windows("Build installer")
    assert "Inno Setup 6" not in "\n".join(_run_blocks("build-windows")), \
        "no path that assumes where some version installs itself"


def test_the_tag_has_to_be_the_source_version_and_has_no_default():
    preflight = "\n".join(_run_blocks("preflight"))
    assert "release_preflight.py" in preflight
    assert "--source-version src/version.py" in preflight
    assert "default" not in ON["workflow_dispatch"]["inputs"]["tag"], \
        "a default tag names one version and goes stale at the next"

