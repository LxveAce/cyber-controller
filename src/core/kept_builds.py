"""Kept firmware builds and comparisons with the release picker."""

from src.core import downloads, flash_core, releases


def _row(name: str, record: downloads.Record) -> dict:
    """A kept download as a page or a script is told of it: its name, what its record says it
    is, its size, and when it was kept, in ISO 8601 and UTC."""
    when = downloads.kept_on(record)
    return {"name": name, "firmware": record.firmware, "release": record.release,
            "build": record.build, "chip": record.chip, "label": record.label,
            "size": record.size, "when": "" if when is None else releases.iso(when.timestamp())}


def _beside_latest(firmware: str, kept: set, core, failure) -> tuple[str, bool]:
    """Compare kept builds with the latest GitHub release and return the explanation and whether
    all match. Only a GitHub answer can establish that a build is current. Use the same lookup
    as flash and --check-firmware-updates. Make at most one request to the profile's address,
    none while rate-limited or within the picker's ten-minute cache window.
    """
    if core is None:
        return "The app has no profile of it any more.", False
    try:
        with releases.asking(releases.PICKER_SECONDS) as asked:
            tag, _assets = core.latest_release()
    except Exception as exc:  # noqa: BLE001 - each reason is said in its own words
        return failure(releases.why_no_release(exc), firmware), False
    if asked.not_asked is not None:
        return failure(asked.not_asked, firmware), False
    if asked.answer is None:
        return f"The app pins its release ({tag}), so GitHub was not asked.", False
    tag = asked.answer.tag
    when = releases.given_at(asked.answer.given)
    if kept == {tag}:
        return f"That is GitHub's latest release, asked {when}.", True
    return f"GitHub's latest release is {tag}, asked {when}.", False


def rows(listed):
    return [_row(name, record) for name, record in listed]


def inventory():
    listed, waiting = downloads.kept_and_waiting()
    builds = rows(listed)
    builds.sort(key=lambda row: (row["when"], row["name"]), reverse=True)
    answer = {"downloads": builds}
    if waiting:
        answer["storage_warning"] = " ".join(
            f"{why} Check this computer's storage, then refresh this list. Keep the saved "
            "copy and record if the problem remains." for why in waiting.values())
    return answer


def profiles_for(builds):
    profiles = {}
    for firmware in sorted({row["firmware"] for row in builds if row["firmware"]}):
        try:
            profiles[firmware] = flash_core.get_profile(firmware)
        except KeyError:
            profiles[firmware] = None
    return profiles


def compare(builds, *, profiles=None, failure=releases.NotAsked.reason):
    if profiles is None:
        profiles = profiles_for(builds)
    kept: dict[str, set] = {}
    unknown = []
    for row in builds:
        if row["firmware"]:
            kept.setdefault(row["firmware"], set()).add(row["release"])
        else:
            unknown.append(row["name"])
    firmwares = []
    for firmware in sorted(kept):
        said, current = _beside_latest(firmware, kept[firmware], profiles[firmware], failure)
        firmwares.append({"firmware": firmware, "kept": sorted(kept[firmware]),
                          "said": said, "current": current})
    return {"firmwares": firmwares, "unknown": sorted(unknown)}
