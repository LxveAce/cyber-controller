"""Regional band hints and reviewed, per-receiver listening preferences."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, fields

from flask import abort

from src.core import install
from src.core.sdr import bands
from src.ui.web.sdr_listen_api import _GAINS, _HIGH, _LOW, _STEPS

from .wire_listen_live import _inventory, _key

COUNTRIES = sorted({"MX", "BR", "CN", "JP", "TW"}.union(*bands._PLAN["regions"].values()))
GAINS = ("auto", *map(str, _GAINS))
VOLUMES = frozenset(percent / 100 for percent in range(101))


def _plan(country, preset, freq_hz):
    if country not in COUNTRIES:
        abort(400, "Choose a supported country.")
    if type(freq_hz) is not int or not _LOW <= freq_hz <= _HIGH:
        abort(400, "Enter a frequency between 24 and 1766 MHz.")
    options = bands.presets(country)
    active = next((p for p in options if p["key"] == preset), None)
    if preset != "" and not active:
        abort(400, "Choose a preset for this country.")
    if active and (not active["low_hz"] <= freq_hz <= active["high_hz"]
                   or "channels_hz" in active and freq_hz not in active["channels_hz"]):
        abort(400, "Choose a frequency in the preset or use free tuning.")
    return dict(country=country, preset=preset, freq_hz=freq_hz, presets=options,
                uses=bands.labels(freq_hz, country, active), countries=COUNTRIES)


def validate_step(plan, step_hz):
    fixed = any(p["key"] == plan["preset"] and not p["step_hz"] for p in plan["presets"])
    if type(step_hz) is not int or step_hz not in _STEPS or fixed != (step_hz == 0):
        abort(400, "Choose a supported step for this preset.")


@dataclass(frozen=True)
class Choices:
    country: str
    preset: str = ""
    freq_hz: int = 99500000
    mode: str = "wfm"
    step_hz: int = 100000
    gain: str = "auto"
    volume: float = 0.6
    squelch: int = 0

    def plan(self):
        plan = _plan(self.country, self.preset, self.freq_hz)
        validate_step(plan, self.step_hz)
        if (self.mode not in ("am", "nfm", "wfm") or self.gain not in GAINS
                or type(self.volume) not in (int, float) or self.volume not in VOLUMES
                or type(self.squelch) is not int or not 0 <= self.squelch <= 9):
            abort(400, "Choose supported listening settings.")
        return plan


def _receiver(call):
    key = call.request["receiver"]
    owners = _inventory("sdr_state", "/api/sdr/state")["owners"]
    if not any(name.startswith("rtlsdr:") and _key(name) == key and not owner
               for name, owner in owners.items()):
        abort(409, "Refresh and choose an available receiver.")
    return key


def _draft(call):
    fields = {k: v for k, v in call.request.items() if k not in ("receiver", "generation")}
    choices = Choices(**fields)
    choices.plan()
    return choices


def bind(services):
    def exchange(call, update=None):
        receiver = _receiver(call)
        path = (services.storage or install.config_dir()) / "listening.sqlite3"
        identity = (call.user, receiver)
        try:
            if update is None and not path.exists():
                return 0, None
            if update is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
            mode = "rwc" if update is not None else "ro"
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True)) as db, db:
                if update is not None:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("CREATE TABLE IF NOT EXISTS choices (user TEXT, receiver TEXT, "
                               "generation INTEGER, body TEXT, PRIMARY KEY(user, receiver))")
                row = db.execute("SELECT generation, body FROM choices WHERE user=? AND receiver=?",
                                 identity).fetchone()
                generation, body = row or (0, None)
                if update is None:
                    if not row:
                        return 0, None
                    saved = json.loads(body)
                    if (not isinstance(saved, dict) or saved.keys() != {f.name for f in fields(Choices)}
                            or type(generation) is not int or generation < 1):
                        abort(409, "Invalid saved settings. Check local storage.")
                    return generation, Choices(**saved)
                if generation != call.request["generation"]:
                    abort(409, "Settings changed. Restore settings before saving again.")
                generation += 1
                db.execute("INSERT INTO choices VALUES (?, ?, ?, ?) ON CONFLICT(user, receiver) "
                           "DO UPDATE SET generation=excluded.generation, body=excluded.body",
                           (*identity, generation, json.dumps(asdict(update))))
                return generation, update
        except (sqlite3.Error, OSError, ValueError, TypeError, RecursionError):
            abort(503, "Listening settings unavailable. Check local storage.")

    def plan(call):
        return _plan(**call.request)

    def restore(call):
        generation, choices = exchange(call)
        if choices is None:
            country = services.field.load_settings().get("scanners", {}).get("country", "US")
            choices = Choices(country if country in COUNTRIES else "US")
        return dict(generation=generation, choices=asdict(choices), plan=choices.plan(),
                    gains=GAINS, steps=_STEPS)

    def subjects(call):
        _draft(call)
        generation, _ = exchange(call)
        if generation != call.request["generation"]:
            abort(409, "Settings changed. Restore settings before saving again.")
        return (call.request["receiver"], f"settings:{generation}")

    def save(call):
        generation, choices = exchange(call, _draft(call))
        return dict(generation=generation, choices=asdict(choices), plan=choices.plan())

    plan.classify = restore.classify = lambda call: ({"READ"}, set())
    save.classify = lambda call: ({"WRITES"}, set())
    save.subjects = subjects
    save.review = lambda call: (
        f"Save these choices on this computer for {call.subjects[0]} at document revision "
        f"{call.document.revision}. This replaces its saved settings without starting playback.")
    return {"listen.bandPlan": plan, "listen.restoreChoices": restore, "listen.saveChoices": save}
