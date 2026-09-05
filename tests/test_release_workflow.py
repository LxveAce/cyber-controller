"""Read the workflow YAML offline to check that each job uses the tagged source and leaves
published assets untouched.
"""
from __future__ import annotations

from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
_WF = _ROOT / ".github" / "workflows" / "build-release.yml"

RAW = _WF.read_text(encoding="utf-8")
# Ignore comments that explain why the workflow forbids these constructs.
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
    """Publishing must leave the verified draft assets untouched."""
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
    """always() can run a job even after the preflight fails or the run is cancelled."""
    assert "always()" not in CODE


def test_required_builds_are_not_best_effort():
    """If a required build fails, checksums could otherwise cover a stale asset from an earlier
    run.
    """
    for job in BUILD_JOBS:
        assert JOBS[job].get("continue-on-error") in (None, False), f"{job} is best-effort"
        for s in _steps(job):
            assert s.get("continue-on-error") in (None, False), \
                f"{job} step {s.get('name')!r} is best-effort"


def test_aggregation_jobs_require_all_upstream_success():
    """Both checksum validation and scanning depend on every build succeeding."""
    assert set(JOBS["checksums"]["needs"]) == {"preflight", *BUILD_JOBS}
    assert set(JOBS["virustotal"]["needs"]) == {"preflight", "checksums"}
    for job in ("checksums", "virustotal"):
        cond = JOBS[job].get("if", "") or ""
        assert "always()" not in cond and "cancelled()" not in cond, \
            f"{job} force-runs regardless of upstream failure"


def test_every_checkout_pins_the_exact_tag():
    """The scanner must read the same tagged source as the builds."""
    for job in CHECKOUT_JOBS:
        checkouts = [s for s in _steps(job) if str(s.get("uses", "")).startswith("actions/checkout")]
        assert checkouts, f"{job} has no checkout"
        for s in checkouts:
            assert s["with"]["ref"] == "${{ inputs.tag }}", f"{job} checkout not pinned to inputs.tag"


UPLOAD_WRAPPER = "scripts/release_upload.sh"


def test_uploads_go_through_draft_guarded_wrapper():
    """GitHub can reuse a successful preflight when rerunning one job after publication. Every
    upload must recheck the draft immediately through release_upload.sh.
    """
    assert "softprops/action-gh-release" not in CODE
    wrapper_calls = [r for job in JOBS for r in _run_blocks(job) if UPLOAD_WRAPPER in r]
    assert len(wrapper_calls) >= 6  # 4 platform binaries + installer + SHA256SUMS.txt
    for r in wrapper_calls:
        assert '"$TAG"' in r
    for job in JOBS:
        for r in _run_blocks(job):
            assert "gh release upload" not in r, f"{job} uploads outside the wrapper"


def test_upload_wrapper_rechecks_draft_before_uploading():
    wrapper = (_ROOT / "scripts" / "release_upload.sh").read_text(encoding="utf-8")
    assert "release_preflight.py" in wrapper and "gh release upload" in wrapper
    assert wrapper.index("release_preflight.py") < wrapper.index("gh release upload"), \
        "wrapper must re-verify draft status BEFORE uploading"


def test_no_template_expansion_inside_run_blocks():
    """Pass user input through the TAG environment variable to keep it out of shell source. The
    Docker workspace mount is the only permitted expression here.
    """
    for job in JOBS:
        for r in _run_blocks(job):
            for line in r.splitlines():
                if "${{" in line:
                    assert "${{ github.workspace }}" in line, f"template expansion in {job} run: {line!r}"


def test_tag_env_is_inputs_only():
    assert "github.event.release" not in RAW
    for job in JOBS:
        env = JOBS[job].get("env", {})
        if "TAG" in env:
            assert env["TAG"] == "${{ inputs.tag }}"


def test_preflight_and_reverification_calls():
    """Recheck the draft before hashing the five binaries and the full six assets before scanning.
    """
    assert any("release_preflight.py" in r for r in _run_blocks("preflight"))
    assert any("release_preflight.py" in r and "--require-assets" in r
               for r in _run_blocks("checksums"))
    assert any("release_preflight.py" in r and "--require-assets" in r and "--require-checksums" in r
               for r in _run_blocks("virustotal"))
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
    # Only the emptiness check may expand the key. Never print its value.
    assert runs.replace('-z "$VT_API_KEY"', "").count("$VT_API_KEY") == 0
    assert JOBS["virustotal"]["env"]["VT_API_KEY"] == "${{ secrets.VT_API_KEY }}"


def test_no_other_secrets_referenced():
    assert RAW.count("secrets.") == 1
