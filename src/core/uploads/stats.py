"""Account statistics read on request and kept for offline display."""
from __future__ import annotations

import http.client
import json
import math
import re
import secrets
import threading
import time
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from src.core.field import files


SERVICES = ("wigle", "wdgwars", "wardrift")
URLS = {
    "wigle": "https://api.wigle.net/api/v2/stats/user",
    "wdgwars": "https://wdgwars.pl/api/me",
    "wardrift": "https://wardrift.net/v1/dashboard",
}
LIMIT = 2 * 1024 * 1024
TIMEOUT = 20
DAY = 86400
BADGE_LIMIT = 100


def _request(method: str, url: str, headers: dict, body: bytes | None, timeout: int):
    target = urlsplit(url)
    if target.scheme != "https" or url not in (*URLS.values(), "https://wardrift.net/v1/auth/sign-in/username"):
        raise ValueError("unknown statistics endpoint")
    connection = http.client.HTTPSConnection(target.hostname, timeout=timeout)
    try:
        connection.request(method, target.path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("statistics reply is too large")
        return response.status, data.decode("utf-8", "replace")
    finally:
        connection.close()


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value < 10**18:
        return int(value)
    if isinstance(value, str) and value.isdecimal() and len(value) < 19:
        return int(value)
    return None


def _numbers(service: str, answer: dict):
    if service == "wardrift":
        people = answer.get("characters")
        person = people[0] if isinstance(people, list) and people and isinstance(people[0], dict) else answer
        fields = ("level", "coin", "to_next", "networks", "routes", "threats", "streak", "exp")
        values = {field: _number(person.get(field)) for field in fields}
        values["total"] = values["networks"]
    elif service == "wdgwars":
        fields = ("total", "wifi", "ble", "aircraft", "mesh", "rank", "level", "new_used", "new_cap")
        values = {field: _number(answer.get(field)) for field in fields}
        if values["total"] is None:
            parts = [values[field] for field in ("wifi", "ble", "aircraft", "mesh")]
            values["total"] = sum(part for part in parts if part is not None) if any(part is not None for part in parts) else None
        badges = answer.get("badges")
        values["badges"] = len(badges) if isinstance(badges, list) else _number(badges)
    else:
        fields = ("wifi", "wifi_all", "bluetooth", "cell", "locations", "month", "last_month", "rank", "month_rank", "prev_rank", "prev_month_rank")
        values = {field: _number(answer.get(field)) for field in fields}
        values["total"] = values["wifi"] if values["wifi"] is not None else values["wifi_all"]
    if not any(value is not None for value in values.values()):
        raise ValueError("statistics reply has no counts")
    return {key: value for key, value in values.items() if value is not None}


def _standings(source, salt=None):
    """Project provider or cached details onto the same public fields."""
    def item(value, kind, fields):
        record = value if isinstance(value, dict) else {}
        detail = {field: record[field] for field in fields
                  if type(record.get(field)) is int and 0 <= record[field] < 2**53}
        if kind == "badge" and isinstance(record.get("earned"), bool):
            detail["earned"] = record["earned"]
        if salt is not None:
            # Labels may contain account or location data. Keep only a local reference
            # that remains recognizable if the provider reorders its list.
            label = value if isinstance(value, str) else record.get("name") or record.get("title")
            if isinstance(label, str) and label.strip():
                data = f"{salt}/{kind}/{label.strip()}".encode("utf-8", "replace")
                detail["reference"] = sha256(data).hexdigest()[:12]
        else:
            reference = record.get("reference")
            if isinstance(reference, str) and re.fullmatch("[0-9a-f]{12}", reference):
                detail["reference"] = reference
        return detail or None

    group = item(source.get("group"), "group", ("rank", "members", "points"))
    badges = source.get("badges" if salt is not None else "achievements")
    achievements = None
    if isinstance(badges, list):
        achievements = [item(badge, "badge", ("level", "points", "progress", "target"))
                        for badge in badges[:BADGE_LIMIT]]
    return {"group": group, "achievements": achievements}


def _expiry(value):
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return 0
    return 0


class StatsReader:
    """One local account's dated readings, without background network activity."""

    def __init__(self, load_settings, path, *, transport=_request, clock=time.time):
        self._load_settings = load_settings
        self._path = Path(path)
        self._transport = transport
        self._clock = clock
        self._lock = threading.RLock()
        self._services = {}
        self._history = {}
        self._session = {}
        self._load()

    def _load(self):
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            return
        if not isinstance(document, dict):
            return
        self._services = document.get("services") if isinstance(document.get("services"), dict) else {}
        self._history = document.get("history") if isinstance(document.get("history"), dict) else {}
        self._session = document.get("wardrift_session") if isinstance(document.get("wardrift_session"), dict) else {}

    def _save(self):
        document = {"version": 1, "services": self._services, "history": self._history,
                    "wardrift_session": self._session}
        files.atomic_write_private(self._path, json.dumps(document, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    def _identity(self, service):
        settings = self._load_settings() or {}
        uploads = settings.get("uploads") if isinstance(settings, dict) else {}
        uploads = uploads if isinstance(uploads, dict) else {}
        if service == "wardrift":
            username = self._session.get("username")
            token = self._session.get("token")
            if not isinstance(username, str) or not isinstance(token, str) or not token:
                return "", ""
            return username, sha256(username.encode("utf-8")).hexdigest()
        key = uploads.get(f"{service}_token")
        if not isinstance(key, str) or not key.strip():
            return "", ""
        key = key.strip()
        return key, sha256(key.encode("utf-8")).hexdigest()

    def _account(self, service, credential, reported):
        secret = self._session["token"] if service == "wardrift" else credential
        if isinstance(reported, str) and reported.strip() and secret not in reported:
            return reported[:80]
        if service == "wardrift" and secret not in credential:
            return credential[:80]
        return "Saved account"

    def _public(self, service, now):
        credential, stamp = self._identity(service)
        row = self._services.get(service)
        row = row if isinstance(row, dict) and row.get("key") == stamp and stamp else {}
        numbers = row.get("numbers") if isinstance(row.get("numbers"), dict) else {}
        age = max(0, int(now - row["time"])) if isinstance(row.get("time"), (int, float)) and math.isfinite(row["time"]) else None
        state = row.get("state", "saved" if numbers else "no_answer")
        if not credential:
            state = "sign_in_needed" if service == "wardrift" else "no_key"
            numbers, age = {}, None
        elif service == "wardrift" and _expiry(self._session.get("expires")) <= now:
            state = "sign_in_needed"
        elif numbers and state != "refused_key" and (age or state != "live"):
            state = "saved"
        history = self._history.get(service)
        history = history if isinstance(history, list) and numbers else []
        dated = [{"time": int(item[0]), "total": _number(item[1]),
                  "age_seconds": max(0, int(now - item[0]))}
                 for item in history if isinstance(item, list) and len(item) == 2
                 and isinstance(item[0], (int, float)) and math.isfinite(item[0])
                 and _number(item[1]) is not None]
        growth = self._growth(dated, now)
        standings = _standings(row) if service == "wdgwars" and numbers else {}
        return {"state": state, "detail": str(row.get("detail", ""))[:160],
                **standings,
                "numbers": numbers, "age_seconds": age, "growth": growth,
                "account": self._account(service, credential, row.get("owner")) if numbers else "",
                "history": dated,
                "wait_until": _number(row.get("wait_until")) or 0,
                "initials": {"wigle": "WI", "wdgwars": "WD", "wardrift": "WR"}[service],
                "configured": bool(credential)}

    @staticmethod
    def _growth(history, now):
        points = [(item["time"], item["total"]) for item in history]
        if len(points) < 2 or now - points[-1][0] > 7 * DAY:
            return None
        latest = points[-1]
        earlier = [point for point in points if point[0] <= latest[0] - 3600 and point[0] >= latest[0] - 7 * DAY]
        baseline = earlier[0] if earlier else next((point for point in reversed(points)
                                                     if point[0] <= latest[0] - 3600), None)
        if baseline is None:
            return None
        return {"change": latest[1] - baseline[1], "days": round((latest[0] - baseline[0]) / DAY, 1)}

    def overview(self):
        with self._lock:
            now = self._clock()
            return {"services": {service: self._public(service, now) for service in SERVICES}}

    def refresh(self, service=None):
        if service is not None and service not in SERVICES:
            raise ValueError("unknown statistics service")
        with self._lock:
            for name in (service,) if service else SERVICES:
                self._refresh_one(name)
            return self.overview()

    def _refresh_one(self, service):
        now = int(self._clock())
        credential, stamp = self._identity(service)
        if not credential:
            return
        row = self._services.get(service)
        same_account = isinstance(row, dict) and row.get("key") == stamp
        row = row if same_account else {}
        if not same_account:
            self._history[service] = []
        if service == "wardrift" and _expiry(self._session.get("expires")) <= now:
            return
        gap = 5 if row.get("state") == "no_answer" else 60
        if (isinstance(row.get("checked"), (int, float)) and math.isfinite(row["checked"]) and
                now - row["checked"] < gap) or now < (_number(row.get("wait_until")) or 0):
            return
        headers = {"Accept": "application/json"}
        if service == "wigle":
            headers["Authorization"] = f"Basic {credential}"
        elif service == "wdgwars":
            headers["X-API-Key"] = credential
        else:
            headers["Authorization"] = f"Bearer {self._session['token']}"
        result = {**row, "key": stamp, "checked": now, "wait_until": 0}
        try:
            status, body = self._transport("GET", URLS[service], headers, None, TIMEOUT)
            if status == 200:
                answer = json.loads(body)
                if not isinstance(answer, dict) or answer.get("success") is False:
                    raise ValueError("unreadable reply")
                numbers = _numbers(service, answer)
                owner = self._account(service, credential, answer.get("user"))
                if row.get("owner") and row["owner"] not in (owner, stamp):
                    self._history[service] = []
                if service == "wdgwars":
                    salt = row.get("standings_salt") if row.get("owner") == owner else None
                    if not isinstance(salt, str) or not re.fullmatch("[0-9a-f]{32}", salt):
                        salt = secrets.token_hex(16)
                    result.update(standings_salt=salt, **_standings(answer, salt))
                result.update(state="live", detail="", numbers=numbers, time=now,
                              owner=owner)
                headline = numbers.get("total")
                if headline is not None:
                    history = self._history.get(service)
                    history = history if isinstance(history, list) else []
                    today = datetime.fromtimestamp(now).date()
                    history = [item for item in history if isinstance(item, list) and len(item) == 2
                               and isinstance(item[0], (int, float)) and math.isfinite(item[0]) and
                               0 <= now - item[0] <= 400 * DAY and
                               datetime.fromtimestamp(item[0]).date() != today]
                    history.append([now, headline])
                    self._history[service] = history
            elif status in (401, 403):
                result.update(state="refused_key" if service != "wardrift" else "sign_in_needed",
                              detail="Sign in again" if service == "wardrift" else "Key refused", numbers={})
                if service == "wdgwars":
                    result.update(group=None, achievements=None)
            elif status == 429:
                result.update(state="rate_limited", detail="Try again later", wait_until=now + 900)
            elif status in (408, 500, 502, 503, 504):
                result.update(state="busy", detail="Service is busy", wait_until=now + 300)
            else:
                result.update(state="no_answer", detail="No readable statistics answer")
        except (OSError, http.client.HTTPException, ValueError, TypeError, OverflowError):
            result.update(state="no_answer", detail="No readable statistics answer", wait_until=now + 5)
        self._services[service] = result
        self._save()

    def sign_in(self, username: str, password: str):
        if not isinstance(username, str) or not 0 < len(username) <= 80 or not isinstance(password, str) or not 0 < len(password) <= 128:
            raise ValueError("invalid sign-in details")
        body = json.dumps({"username": username, "password": password, "remember_me": True}).encode("utf-8")
        try:
            status, text = self._transport("POST", "https://wardrift.net/v1/auth/sign-in/username",
                                           {"Content-Type": "application/json"}, body, TIMEOUT)
            answer = json.loads(text)
        except (OSError, http.client.HTTPException, ValueError, TypeError):
            return {"state": "no_answer"}
        session = answer.get("session") if isinstance(answer, dict) else None
        session = session if isinstance(session, dict) else {}
        token = session.get("token")
        expires = _expiry(session.get("expires_at"))
        if status != 200 or not isinstance(token, str) or not token or expires <= self._clock():
            return {"state": "refused_key"}
        with self._lock:
            previous = self._session
            self._session = {"username": username, "token": token, "expires": expires}
            try:
                self._save()
            except OSError:
                self._session = previous
                raise
        return {"state": "signed_in"}

    def sign_out(self):
        with self._lock:
            previous = self._session
            self._session = {}
            try:
                self._save()
            except OSError:
                self._session = previous
                raise
        return {"state": "signed_out"}

    def cancel_all(self):
        pass

    def close(self):
        pass


def build(ctx):
    from src.core import install
    return StatsReader(ctx.load_settings, install.uploads_dir() / "stats.json")
