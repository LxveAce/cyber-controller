#!/usr/bin/env bash
# build-release.yml routes all asset uploads through this script.
#
# A rerun can reuse an earlier preflight result, even after publication.
# Check again just before --clobber so a rerun cannot rely on stale draft
# status. The tag must still have exactly one release and it must be a draft.
#
# The check and upload are separate requests. Before publishing, confirm
# that no run for this tag is queued or in progress.

#
# Usage: release_upload.sh <tag> <file> [file ...]
set -euo pipefail

tag="$1"; shift

# `python` on the setup-python runners (Windows/Linux/macOS), `python3` on a bare Ubuntu host
# (the ARM job has no setup-python step).
py="$(command -v python || command -v python3)"

gh api --paginate --slurp "repos/$GITHUB_REPOSITORY/releases" \
  | "$py" scripts/release_preflight.py "$tag"

gh release upload "$tag" "$@" --clobber
