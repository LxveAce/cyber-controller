"""Install a checked update and show any notice of an unapplied update. Reading status fetches
nothing and changes no files.

The read fetches nothing and changes no file. An install is offered only on a Windows single-file
build in the app's own window, because only there does the program replace itself after the app
has closed. Everywhere else the answer names the release page. The app keeps no copy of the
program an update replaces, so no word here says the old one can be put back.

A download is asked for at this computer, in the app's own window, and only for the release the
app's own last completed check offered: a request names no release, asset or address.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from flask import jsonify, request

from src.core import self_update, updater
from src.core.update_checker import AVAILABLE
from src.ui.web import gate_api

log = logging.getLogger(__name__)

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
NOT_HERE = "An update is installed only at this computer, in the app's own window."
SEND_INSTALL = ('Send {"confirm": "install-update", "tag": the tag the last check offered}, and '
                'nothing else.')
NO_CHECK = ("This run of the app has no update check, so it offers no update. Nothing was "
            "downloaded.")
CHECK_AGAIN = "Check for updates again. The last check did not offer {tag}."
SAID = {
    "downloading": "Downloading {tag} and checking it.",
    "staged": "{tag} is downloaded and checked. It is not installed yet.",
    "failed": "{tag} was not installed: {error}. The program you are running was not changed.",
}


@dataclass
class Install:
    """This run's install. ``staged`` is the checked update beside the program, once staged."""
    phase: str = "idle"
    tag: str = ""
    staged: str = ""
    progress: dict | None = None
    error: str = ""

    def said(self) -> str | None:
        words = SAID.get(self.phase)
        return words.format(tag=self.tag, error=self.error) if words else None


def _start(work) -> None:
    threading.Thread(target=work, name="cc-update-install", daemon=True).start()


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


def refused(status: int, error: str, message: str, **also):
    return jsonify({"error": error, "message": message, **also}), status


def register(app, *, requires_auth, requires_csrf, audit, availability, desktop: bool,
             local_only: bool, behind_proxy: bool) -> None:
    """Add the ``/api/updates/install`` routes to *app*. *availability* is the app's update
    check, *desktop* says the app was built for its own window, and *local_only* and
    *behind_proxy* say what :func:`gate_api.made_here` needs to tell a request made here."""
    install, lock = Install(), threading.Lock()

    def offered():
        """The last completed check of this run when it offered a release, else None."""
        if availability is None:
            return None
        finished = availability.checker.latest_completed()
        if finished is None or finished.result.state != AVAILABLE:
            return None
        return finished.result

    def release_page() -> str:
        check = offered()
        return updater.release_page_url(check.latest_url) if check else updater.RELEASES_PAGE

    def state() -> dict:
        reason = not_in_place(desktop)
        with lock:
            phase, tag, progress, said = (install.phase, install.tag or None, install.progress,
                                          install.said())
        return {
            "build": self_update.installed_kind(),
            "in_place": reason is None,
            "not_in_place": reason,
            "replaces": REPLACES,
            "release_page": release_page(),
            "phase": phase, "tag": tag, "progress": progress, "said": said,
            "last_update_not_applied":
                self_update.read_failed_update() if self_update.is_frozen() else None,
        }

    def here() -> bool:
        return local_only and gate_api.made_here(behind_proxy)

    def download(tag: str, release: str) -> None:
        def progress(done: int, total: int) -> None:
            with lock:
                install.progress = {"done": done, "total": total}

        try:
            staged = self_update.self_update(
                updater.CheckResult(status=updater.NEWER, latest_tag=tag, latest_url=release),
                progress=progress, restart=False)
        except Exception as failed:
            with lock:
                install.phase, install.error = "failed", str(failed)
            log.info("Update %s was not staged", tag)
            return
        with lock:
            install.phase, install.staged = "staged", staged
        log.info("Update %s is staged", tag)

    @app.route("/api/updates/install")
    @requires_auth
    def update_install_state():
        return jsonify(state())

    @app.route("/api/updates/install", methods=["POST"])
    @requires_auth
    @requires_csrf
    def update_install_start():
        if not here():
            return refused(403, "not_here", NOT_HERE + " Nothing was downloaded.")
        if not desktop:
            return refused(403, "not_in_window", NOT_IN_WINDOW)
        body = request.get_json(silent=True)
        if (type(body) is not dict or set(body) != {"confirm", "tag"}
                or body["confirm"] != "install-update" or type(body["tag"]) is not str):
            return refused(400, "invalid", SEND_INSTALL)
        tag = body["tag"]
        reason = not_in_place(desktop)
        if reason is not None:
            return refused(409, "not_in_place", reason, release_page=release_page())
        if availability is None:
            return refused(503, "no_check", NO_CHECK)
        check = offered()
        if check is None or check.latest_tag != tag:
            return refused(409, "check_again", CHECK_AGAIN.format(tag=tag))
        with lock:
            if install.phase in ("downloading", "handed_over"):
                return refused(409, "busy", install.said())
            install.phase, install.tag, install.staged = "downloading", tag, ""
            install.progress, install.error = None, ""
        audit("update_install_started", tag=tag)
        log.info("Update %s is downloading", tag)
        _start(lambda: download(tag, check.latest_url))
        return jsonify(state()), 202
