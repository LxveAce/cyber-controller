"""Which GUI a signed-in person gets when they open the app.

Running the source, as the dev branch is run, opens the workspace. A packaged or installed copy
of an alpha, beta or release candidate counts as a prerelease and opens the workspace too. A
packaged or installed copy of a final version counts as a release and keeps the existing pages
until its entry in DEFAULTS changes. Every build keeps the existing pages at EXISTING_PAGES.

The first of these that applies decides:

1. ``WORKSPACE_ENABLED`` in the app's config, True or False.
2. The environment switch ``CC_WORKSPACE``: 1 opens the workspace, 0 keeps the existing pages.
   Either value applies to every build.
3. In a build that opens the workspace, the choice made in Settings / Appearance and kept in
   the settings file as ``interface.gui``. Choosing the existing pages there is the rollback.
   The workspace stays served so the choice can be changed back.
4. The build's own default.

When the switch, the override or a release build keeps the existing pages, every workspace
address is hidden, as it was before the workspace became a default.
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from flask import current_app, jsonify

from src import version as app_version
from src.config import settings as app_settings

WORKSPACE, EXISTING = "workspace", "existing"
GUIS = (WORKSPACE, EXISTING)
DEVELOPMENT, PRERELEASE, RELEASE = "development", "prerelease", "release"
#: What each build opens when nothing else chooses.
DEFAULTS = {DEVELOPMENT: WORKSPACE, PRERELEASE: WORKSPACE, RELEASE: EXISTING}
SWITCH = "CC_WORKSPACE"
OVERRIDE = "WORKSPACE_ENABLED"
#: The launcher names the build here. An app made without it behaves as a release.
BUILD = "WORKSPACE_BUILD"
EXISTING_PAGES = "/reform?workspace=legacy"
_CHECKOUT = Path(__file__).resolve().parents[5]


def build():
    """A source checkout is a development build. A packaged or installed copy is a prerelease
    when the application version has an alpha, beta or rc stage, and a release otherwise."""
    if getattr(sys, "frozen", False) or not (_CHECKOUT / ".git").exists():
        return PRERELEASE if app_version.is_prerelease(app_version.__version__) else RELEASE
    return DEVELOPMENT


@dataclass(frozen=True)
class Policy:
    gui: str
    build: str
    set_by: str
    served: bool

    @property
    def changeable(self):
        """Whether the Appearance choice can change what opens."""
        return self.served and self.set_by in ("build", "setting")

    def as_dict(self):
        return dict(gui=self.gui, build=self.build, setBy=self.set_by, served=self.served,
                    changeable=self.changeable, switch=SWITCH, existing=EXISTING_PAGES)


def stored():
    """The GUI chosen in Settings / Appearance, if any."""
    return app_settings.load_settings()["interface"].get("gui")


def _build(config):
    named = config.get(BUILD)
    return named if named in DEFAULTS else RELEASE


def _override(config, environ):
    value = config.get(OVERRIDE)
    if value is True or value is False:
        return value, "config"
    value = environ.get(SWITCH)
    if value in ("0", "1"):
        return value == "1", "environment"
    return None, None


def served(config, environ=os.environ):
    """Whether the workspace answers at all. Reads no file."""
    forced, _ = _override(config, environ)
    return forced if forced is not None else DEFAULTS[_build(config)] == WORKSPACE


def describe(config, environ=os.environ, saved=stored):
    kind = _build(config)
    forced, by = _override(config, environ)
    if forced is not None:
        return Policy(WORKSPACE if forced else EXISTING, kind, by, forced)
    gui = DEFAULTS[kind]
    if gui == WORKSPACE and saved() == EXISTING:
        return Policy(EXISTING, kind, "setting", True)
    return Policy(gui, kind, "build", gui == WORKSPACE)


def opens(config, environ=os.environ, saved=stored):
    """Whether the app's own addresses open the workspace."""
    return describe(config, environ, saved).gui == WORKSPACE


def remember(gui, audit, *, user):
    """Keep *gui* as this computer's default and record the change in the activity log.

    Returns whether the settings file was written. If not, the choice lasts until the app closes.
    """
    if gui not in GUIS:
        raise ValueError("unknown GUI")
    app_settings.patch_settings({"interface": {"gui": gui}})
    if gui == EXISTING:
        audit("gui_default_existing", user=user)
    else:
        audit("gui_default_workspace", user=user)
    return app_settings.last_change_written()


def register(bp, *, requires_auth):
    """Serve the current policy to the Appearance panel from the workspace blueprint, whose
    guard hides it whenever the workspace is off."""

    @bp.get("/api/work/development")
    @requires_auth
    def development():
        return jsonify(describe(current_app.config).as_dict())
