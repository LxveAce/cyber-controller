"""Workspace statistics for the accounts managed by the upload statistics reader."""

import hashlib
import hmac
import secrets

from flask import abort, request

from src.core.uploads.stats import SERVICES, _expiry


NAMES = {"wigle": "WiGLE", "wdgwars": "WDG Wars", "wardrift": "Wardrift"}
METRICS = {
    "wigle": ("total", "wifi", "wifi_all", "bluetooth", "cell", "locations", "month",
              "last_month", "rank", "prev_rank", "month_rank", "prev_month_rank"),
    "wdgwars": ("total", "wifi", "ble", "mesh", "aircraft", "rank", "level", "badges",
                "new_used", "new_cap"),
    "wardrift": ("total", "networks", "routes", "threats", "level", "exp", "to_next",
                 "coin", "streak"),
}


def _selected(call):
    name = call.request.get("service", "wardrift")
    return SERVICES if name == "all" else (name,)


def _classify(call):
    action = call.command["id"]
    if action == "sharing.dashboardIn":
        user, password = call.request["username"], call.request["password"]
        if not user.strip() or len(user) > 80 or not 1 <= len(password) <= 128:
            abort(400, description="Enter the Wardrift dashboard name and password.")
    elif call.request["service"] not in ("all", *SERVICES):
        abort(400, description="Choose a listed statistics service.")
    return ({"READ"} if action == "sharing.cached" else {"SHARES", "WRITES"}), set()


def _review(call):
    action = call.command["id"]
    if action == "sharing.dashboardIn":
        consequence = "Send the entered name and password to Wardrift and save the dashboard session here."
    elif action == "sharing.dashboardOut":
        consequence = "End the local Wardrift dashboard session."
    else:
        names = ", ".join(NAMES[name] for name in _selected(call))
        consequence = f"Request statistics from configured accounts at {names} and save the readings here."
    return (f"Revision {call.document.revision}. {consequence} "
            "No files will be sent. Upload access stays unchanged.")


def _number(value):
    return value if type(value) is int and 0 <= value < 2**53 else None


def _reading(reader, name, public, stamp, now):
    # overview() merges failed attempts with saved readings. Join only the timing
    # and attempt state of the very same account, never the private cache row.
    row = reader._services.get(name)
    if not stamp or not isinstance(row, dict) or row.get("key") != stamp:
        row = {}
    state = public["state"]
    if name == "wardrift" and public["configured"] and _expiry(reader._session.get("expires")) <= now:
        state = "expired"
    elif not public["configured"] and name == "wardrift":
        state = "signed_out"
    elif state == "no_answer" and not row:
        state = "empty"

    attempt = row.get("state")
    numbers = {key: _number(public["numbers"].get(key)) for key in METRICS[name]}
    history = [{"time": point["time"], "total": point["total"]} for point in public["history"]
               if _number(point["time"]) is not None and _number(point["total"]) is not None]
    return {
        "initials": public["initials"], "owner": public["account"], "state": state,
        "lastSuccess": _number(row.get("time")), "lastAttempt": _number(row.get("checked")),
        "outcome": attempt if attempt in ("live", "no_answer", "refused_key", "sign_in_needed",
                                          "busy", "rate_limited") else None,
        "age": public["age_seconds"], "retryAt": public["wait_until"] or None,
        "numbers": numbers, "history": history, "growth": public["growth"],
        "group": public.get("group"), "achievements": public.get("achievements"),
    }


def bind(services):
    salt = secrets.token_bytes()

    def reader_for(call):
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="The document changed. Reopen Sharing.")
        reader = services.field.service("upload_stats")
        if reader is None:
            abort(503, description="Account statistics are unavailable. Reopen Sharing.")
        return reader

    def account_ref(name, stamp):
        return hmac.digest(salt, f"{name}/{stamp}".encode(), "sha256").hex()

    def subject(reader, name):
        stamp = reader._identity(name)[1]
        if name == "wardrift":
            stamp += "/" + str(_expiry(reader._session.get("expires")))
        return f"{name}/{account_ref(name, stamp)}"

    def subjects(call):
        reader = reader_for(call)
        with reader._lock:
            return tuple(subject(reader, name) for name in _selected(call))

    def run(call):
        reader = reader_for(call)
        action = call.command["id"]
        with reader._lock:
            selected = _selected(call)
            if call.subjects and tuple(subject(reader, name) for name in selected) != call.subjects:
                abort(409, description="Account changed. Review the dashboard again.")
            attempted = {}
            if action == "sharing.dashboardIn":
                outcome = reader.sign_in(call.request["username"], call.request["password"])["state"]
            elif action == "sharing.dashboardOut":
                if not reader._identity("wardrift")[1]:
                    abort(409, description="The Wardrift dashboard is already signed out.")
                outcome = reader.sign_out()["state"]
            elif action == "sharing.fetch":
                # A previous provider can take long enough for another account to change.
                for name, approved in zip(selected, call.subjects, strict=True):
                    if subject(reader, name) != approved:
                        attempted[name] = False
                        continue
                    previous = reader._services.get(name)
                    reader.refresh(name)
                    attempted[name] = reader._services.get(name) is not previous
                outcome = "refresh"
            else:
                outcome = "cached"
            refs = {name: reader._identity(name)[1] for name in selected}
            public = reader.overview()["services"]
            now = int(reader._clock())
            if any(reader._identity(name)[1] != ref for name, ref in refs.items()):
                abort(409, description="Account changed. Read saved statistics again.")
            readings = {}
            for name, stamp in refs.items():
                row = _reading(reader, name, public[name], stamp, now)
                owner = row["owner"]
                if owner == "Saved account" or (
                    name == "wardrift" and hashlib.sha256(owner.encode()).hexdigest() == stamp
                ):
                    row["owner"] = "Account " + account_ref(name, stamp)[:8]
                if name in attempted:
                    row["attempted"] = attempted[name]
                readings[name] = row
            return {"kind": "accountStatistics", "action": outcome, "asOf": now, "services": readings}

    run.classify = _classify
    run.subjects = subjects
    run.review = _review
    return dict.fromkeys(("sharing.cached", "sharing.fetch", "sharing.dashboardIn",
                          "sharing.dashboardOut"), run)
