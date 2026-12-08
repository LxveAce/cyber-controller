"""Install a checked update and show any notice of an unapplied update. Reading status fetches
nothing and changes no files.

The read fetches nothing and changes no file. An install is offered only on a Windows single-file
build in the app's own window, because only there does the program replace itself after the app
has closed. Everywhere else the answer names the release page. The app keeps no copy of the
program an update replaces, so no word here says the old one can be put back.
"""
from __future__ import annotations

from flask import jsonify

from src.core import self_update, updater
from src.core.update_checker import AVAILABLE

REPLACES = ("Installing an update replaces the program on this computer. The app keeps no copy "
            "of the program it replaces: if the new version does not start, download a build "
            "from the release page.")
NOT_IN_WINDOW = ("An update is installed from the app's own window. In a browser, download it "
                 "from the release page.")
NOT_ON_THIS_SYSTEM = ("On this system the app does not replace itself yet. Download the new "
                      "build from the release page.")
BUILT = {
    "source": "This copy runs from source. Update it from its source, or download a build from "
              "the release page.",
    "onedir": "This copy was installed by the installer. Download the new installer from the "
              "release page.",
    "unknown": "The app could not tell how this copy was built, so it does not replace itself. "
               "Download the new build from the release page.",
}


def not_in_place(desktop: bool) -> str | None:
    """First reason this build can't update in place, or None if it can."""
    if not self_update.can_self_update_in_place():
        return BUILT[self_update.installed_kind()]
    try:
        platform = self_update.platform_key()
    except self_update.SelfUpdateError as no_build:
        return str(no_build)
    if not platform.startswith("windows"):
        return NOT_ON_THIS_SYSTEM
    if not desktop:
        return NOT_IN_WINDOW
    return None


def register(app, *, requires_auth, availability, desktop: bool) -> None:
    """Add the ``/api/updates/install`` routes to *app*. *availability* is the app's update
    check, and *desktop* says the app was built for its own window."""

    def offered():
        """The last completed check of this run when it offered a release, else None."""
        if availability is None:
            return None
        finished = availability.checker.latest_completed()
        if finished is None or finished.result.state != AVAILABLE:
            return None
        return finished.result

    def state() -> dict:
        reason = not_in_place(desktop)
        check = offered()
        return {
            "build": self_update.installed_kind(),
            "in_place": reason is None,
            "not_in_place": reason,
            "replaces": REPLACES,
            "release_page": updater.release_page_url(check.latest_url) if check
            else updater.RELEASES_PAGE,
            "phase": "idle", "tag": None, "progress": None, "said": None,
            "last_update_not_applied":
                self_update.read_failed_update() if self_update.is_frozen() else None,
        }

    @app.route("/api/updates/install")
    @requires_auth
    def update_install_state():
        return jsonify(state())
