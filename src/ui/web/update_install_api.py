"""Install a checked update and show any notice of an unapplied update. Reading status fetches
nothing and changes no files.

Only a Windows single-file build in its own window can replace itself after exit. Other builds
offer the release page and keep no rollback copy. The Windows build keeps one previous
executable beside the new one. Only the user can request a swap back.

Accept a download only from this computer in the app's window for the last completed check's
offer. The request supplies no release, asset or address. On a second confirmation, the last
check that read the release list must still offer that version and it must still qualify for
download. The swap helper waits for this process to exit. The desktop close hold waits until
work can finish safely.
"""
from __future__ import annotations

import logging
import os
import stat
import threading
from dataclasses import asdict, dataclass

from flask import jsonify, request

from src.core import install as installed
from src.core import self_update, updater
from src.core.update_checker import AVAILABLE
from src.ui.web import gate_api
from src.version import __version__

log = logging.getLogger(__name__)

#: Only a Windows single-file swap keeps the executable it replaces.
KEPT_COPY = {
    "replaces": "Installing an update replaces the program on this computer. The program it "
                "replaces is kept beside the new one as {name}, in the place of the copy kept "
                "by the update before. If the new version does not start, {name} is the "
                "version from before, and the release page has every build.",
    "kept": "Version {version} of the program is kept beside it as {name}.",
    "unnamed": "A copy of the program is kept beside it as {name}: the copy kept from before "
               "the last update. The app has no record of which version it is, so it does not "
               "put it back itself.",
    "going_back": "Version {tag}, the kept copy, is put in place when Cyber Controller closes, "
                  "and the app starts again. Whether it was put in place is known only at the "
                  "next start.",
    "not_gone_back": "Going back to the kept version was not done: the program could not be "
                     "replaced. The program in place is the one from before.",
    "send": 'Send {"confirm": "go-back", "from": the version running, "to": the version kept}, '
            'and nothing else.',
    "none": "No copy of the program is kept beside it. Nothing was changed.",
    "not_read": "The kept copy could not be read ({error}). Nothing was changed.",
    "moved_on": "The program running is version {running} and the kept copy is {kept}, not "
                "what was confirmed. Nothing was changed. Read the card again.",
    "not_handed_over": "The kept version could not be handed over: {error}. The program you "
                       "are running was not changed. You can try again.",
}
NO_COPY = {
    "source": "This copy runs from source. The app replaces no program here, and keeps no copy "
              "of one.",
    "onedir": "The app keeps no copy of the program a new installer replaces.",
    "unknown": "This copy does not replace itself, and it keeps no copy of a program.",
    "system": "On this system the app keeps no copy of a program an update replaces.",
}
NOT_APPLIED = {
    "update": "The last update was not put in place: the program could not be replaced. The "
              "program in place is the one from before the update.",
    "relaunch": "After the program was last changed, the app could not start again with the "
                "options it was started with. The version shown above is the program in place.",
    "other": "The last change of the program left a notice the app cannot read. The version "
             "shown above is the program in place.",
}
CHANGED_HERE = ("The program is changed only at this computer, in the app's own window. Nothing "
                "was changed.")
CHANGED_IN_WINDOW = "The program is changed only from the app's own window. Nothing was changed."
NOTHING_CHANGED = " Nothing was changed."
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
NOT_TAKEN = {
    "draft": "{tag} is not marked as a published release, and the app puts only a published "
             "release in place itself.{done} Download it from the release page.",
    "prerelease": "{tag} is not marked as a stable release, and the app puts only a stable "
                  "release in place itself.{done} Download it from the release page.",
}
NOT_HERE = "An update is installed only at this computer, in the app's own window."
SEND_INSTALL = ('Send {"confirm": "install-update", "tag": the tag the last check offered}, and '
                'nothing else.')
NO_CHECK = ("This run of the app has no update check, so it offers no update. Nothing was "
            "downloaded.")
CHECK_AGAIN = "Check for updates again. The last check did not offer {tag}."
SEND_RESTART = 'Send {"confirm": "restart-to-install"}, and nothing else.'
NOTHING_STAGED = "Nothing is downloaded yet."
NOTICE_NOT_HERE = ("The notice of an update that was not put in place is dismissed only at this "
                   "computer. It was not dismissed.")
SEND_NOTHING = "Send {}, and nothing else."
NO_NOTICE = ("This copy runs from source, and only a built copy has this notice. Nothing was "
             "removed.")
NOT_HANDED_OVER = ("The update could not be handed over: {error}. {tag} stays downloaded and "
                   "checked, and the program you are running was not changed. You can try again.")
NOT_READ_AGAIN = ("The update could not be handed over: it could not be read again ({error}). "
                  "{tag} stays downloaded, and the program you are running was not changed. You "
                  "can try again.")
OFFERS_ANOTHER = ("The last check offers {now}, not the downloaded {tag}.{done} Download {now} to "
                  "install it.")
OFFERS_NONE = ("The last check offers no update, not the downloaded {tag}.{done} Check for updates "
               "again, and download what it offers.")
NOTHING_DONE = " Nothing was put in place, and the program you are running was not changed."
#: The phases in which a download runs or a helper waits for the app to close.
MOVING = ("downloading", "handed_over", "going_back")
GONE = "the downloaded update is no longer beside the program, so download it again"
CHANGED = "the downloaded update changed after it was checked, so download it again"
SAID = {
    "downloading": "Downloading {tag} and checking it.",
    "staged": "{tag} is downloaded and checked. It is not installed yet.",
    "failed": "{tag} was not installed: {error}. The program you are running was not changed.",
    "handed_over": "{tag} is put in place when Cyber Controller closes, and the app starts "
                   "again. Whether it was put in place is known only at the next start.",
}


@dataclass
class Install:
    """This run's install. ``staged`` is the checked update beside the program, once staged,
    and ``checked`` the SHA-256 the download verified it against."""
    phase: str = "idle"
    tag: str = ""
    staged: str = ""
    checked: str = ""
    progress: dict | None = None
    error: str = ""

    def said(self) -> str | None:
        words = KEPT_COPY["going_back"] if self.phase == "going_back" else SAID.get(self.phase)
        return words.format(tag=self.tag, error=self.error) if words else None


def no_longer_offered(tag: str, now: str | None, done: str = "") -> str:
    """What is said of the staged *tag* when the last check offers *now*, or nothing, instead."""
    return (OFFERS_ANOTHER if now else OFFERS_NONE).format(tag=tag, now=now, done=done)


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


def no_copy() -> str | None:
    """Why the build keeps no previous version, or None for a Windows single-file build."""
    kind = self_update.installed_kind()
    if kind != "onefile":
        return NO_COPY[kind]
    try:
        windows = self_update.platform_key().startswith("windows")
    except self_update.SelfUpdateError:
        windows = False
    return None if windows else NO_COPY["system"]


def not_applied(notice: str | None) -> str | None:
    """Return the swap notice in plain words or None. Only the helper's two notices prove the
    program wasn't replaced. A relaunch failure can overwrite an earlier notice.
    """
    if not notice:
        return None
    if notice.startswith("update did not apply"):
        return NOT_APPLIED["update"]
    if notice.startswith("going back did not apply"):
        return KEPT_COPY["not_gone_back"]
    if notice.startswith("update relaunch could not restore"):
        return NOT_APPLIED["relaunch"]
    return NOT_APPLIED["other"]


def not_taken(check, done: str = "") -> str | None:
    """Why the release *check* offers is not put in place, when a download would refuse it, or
    None. The check asked the download's own rules of it."""
    return (NOT_TAKEN[check.refused_by].format(tag=check.latest_tag, done=done)
            if check and check.refused_by else None)


def refused(status: int, error: str, message: str, **also):
    return jsonify({"error": error, "message": message, **also}), status


def register(app, *, requires_auth, requires_csrf, audit, availability, desktop: bool,
             local_only: bool, behind_proxy: bool) -> None:
    """*availability* supplies update checks. *local_only* and *behind_proxy* describe local
    access for gate_api.made_here. Even when *desktop* is true, ask the close hold about the
    window on every request. The server starts before the window exists, and a browser launch
    never has one.
    """
    install, lock = Install(), threading.Lock()
    read_before: dict = {}

    def in_window() -> bool:
        return desktop and app.extensions["cc_close_hold"].has_window

    def kept_copy(path: str) -> tuple[bool, str | None]:
        """Return whether a kept copy exists and its recorded version, or None for an unknown
        version. Hash the file once and again only if its size or modification time changes.
        """
        try:
            found = os.stat(path)
        except OSError:
            return False, None
        if not stat.S_ISREG(found.st_mode):
            return False, None
        mark = (path, found.st_size, found.st_mtime_ns)
        was, digest = read_before.get("copy", (None, None))
        if was != mark:
            try:
                digest = self_update.sha256_file(path)
            except OSError:
                digest = None
            read_before["copy"] = (mark, digest)
        return True, installed.kept_copy_version(digest) if digest else None

    def offered():
        """The last completed check of this run when it offered a release, else None."""
        if availability is None:
            return None
        finished = availability.checker.latest_completed()
        if finished is None or finished.result.state != AVAILABLE:
            return None
        return finished.result

    def not_handed(tag: str, done: str = "") -> tuple[str, str] | None:
        """For a staged update, return an error and message or None. The last check to read the
        release list this run must still offer *tag* and allow the download.
        """
        answered = availability.checker.latest_answered().result
        now = answered.latest_tag if answered.state == AVAILABLE else None
        if now != tag:
            return "offer_changed", no_longer_offered(tag, now, done)
        reason = not_taken(answered, done)
        return None if reason is None else ("not_in_place", reason)

    def release_page() -> str:
        check = offered()
        return updater.release_page_url(check.latest_url) if check else updater.RELEASES_PAGE

    def state() -> dict:
        reason = not_in_place(in_window()) or not_taken(offered())
        with lock:
            phase, tag, progress, said = (install.phase, install.tag or None, install.progress,
                                          install.said())
        if phase == "staged" and (why := not_handed(tag)) is not None:
            said = why[1]
        notice = self_update.read_failed_update() if self_update.is_frozen() else None
        replaces = no_copy()
        kept = go_back = None
        if replaces is None:
            path = self_update.kept_copy_path()
            name = os.path.basename(path)
            replaces = KEPT_COPY["replaces"].format(name=name)
            there, version = kept_copy(path)
            if there:
                words = KEPT_COPY["kept" if version else "unnamed"]
                kept = {"name": name, "version": version,
                        "said": words.format(name=name, version=version)}
                if version and in_window() and phase not in MOVING:
                    go_back = {"from": __version__, "to": version}
        return {
            "build": self_update.installed_kind(),
            "in_place": reason is None,
            "not_in_place": reason,
            "replaces": replaces,
            "release_page": release_page(),
            "phase": phase, "tag": tag, "progress": progress, "said": said,
            "last_update_not_applied": notice,
            "not_applied": not_applied(notice),
            "kept": kept,
            "go_back": go_back,
        }

    def here() -> bool:
        return local_only and gate_api.made_here(behind_proxy)

    def download(tag: str, release: str) -> None:
        def progress(done: int, total: int) -> None:
            with lock:
                install.progress = {"done": done, "total": total}

        try:
            staged, checked = self_update.stage(
                updater.CheckResult(status=updater.NEWER, latest_tag=tag, latest_url=release),
                progress=progress)
        except Exception as failed:
            with lock:
                install.phase, install.error = "failed", str(failed)
            log.info("Update %s was not staged", tag)
            return
        with lock:
            install.phase, install.staged, install.checked = "staged", staged, checked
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
        if not in_window():
            return refused(403, "not_in_window", NOT_IN_WINDOW)
        body = request.get_json(silent=True)
        if (type(body) is not dict or set(body) != {"confirm", "tag"}
                or body["confirm"] != "install-update" or type(body["tag"]) is not str):
            return refused(400, "invalid", SEND_INSTALL)
        tag = body["tag"]
        reason = not_in_place(in_window())
        if reason is not None:
            return refused(409, "not_in_place", reason, release_page=release_page())
        if availability is None:
            return refused(503, "no_check", NO_CHECK)
        check = offered()
        if check is None or check.latest_tag != tag:
            return refused(409, "check_again", CHECK_AGAIN.format(tag=tag))
        if (reason := not_taken(check)) is not None:
            return refused(409, "not_in_place", reason, release_page=release_page())
        with lock:
            if install.phase in MOVING:
                return refused(409, "busy", install.said())
            install.phase, install.tag, install.staged = "downloading", tag, ""
            install.progress, install.error = None, ""
        audit("update_install_started", tag=tag)
        log.info("Update %s is downloading", tag)
        _start(lambda: download(tag, check.latest_url))
        return jsonify(state()), 202

    def lost(error: str, code: str = "staged_gone"):
        """The staged update is no longer beside the program, or no longer what was checked: it
        fails, and has to be downloaded again. Called under the lock."""
        install.phase, install.error = "failed", error
        return refused(409, code, install.said())

    @app.route("/api/updates/install/restart", methods=["POST"])
    @requires_auth
    @requires_csrf
    def update_install_restart():
        """Start the helper once per run to apply the checked update after exit. A second helper
        would find no update and report failure. Ask the close hold to close the app. It alone
        decides when work can safely end.
        """
        if not here():
            return refused(403, "not_here", NOT_HERE + " Nothing was handed over.")
        if not in_window():
            return refused(403, "not_in_window", NOT_IN_WINDOW)
        if request.get_json(silent=True) != {"confirm": "restart-to-install"}:
            return refused(400, "invalid", SEND_RESTART)
        with lock:
            handed, tag = install.phase == "staged", install.tag
            if handed:
                if (why := not_handed(tag, NOTHING_DONE)) is not None:
                    return refused(409, *why)
                if not os.path.isfile(install.staged):
                    return lost(GONE)
                try:
                    now = self_update.sha256_file(install.staged)
                except OSError as unread:
                    return refused(409, "not_handed_over",
                                   NOT_READ_AGAIN.format(error=unread, tag=tag))
                if now != install.checked:
                    return lost(CHANGED, "staged_changed")
                try:
                    self_update.keep_running_program(self_update.current_exe())
                    self_update.apply(self_update.current_exe(), install.staged,
                                      self_update.platform_key())
                except self_update.SelfUpdateError as failed:
                    self_update.drop_set_aside(self_update.current_exe())
                    if not os.path.isfile(install.staged):
                        return lost(f"{failed}, and {GONE}")
                    return refused(409, "not_handed_over",
                                   NOT_HANDED_OVER.format(error=failed, tag=tag))
                install.phase = "handed_over"
            elif install.phase != "handed_over":
                return refused(409, "nothing_staged", NOTHING_STAGED)
        if handed:
            audit("update_handed_over", tag=tag)
            log.info("Update %s is handed over", tag)
        close = app.extensions["cc_close_hold"].close_when_safe()
        return jsonify({**state(), "close": asdict(close)})

    @app.route("/api/updates/install/go-back", methods=["POST"])
    @requires_auth
    @requires_csrf
    def update_install_go_back():
        """Restore the kept copy after exit and keep the running program in its place. Require both
        versions to match what the user confirmed. Reread the saved file and hand it to the
        helper only if its bytes match the record. Ask the close hold to close when safe.
        """
        if not here():
            return refused(403, "not_here", CHANGED_HERE)
        if not in_window():
            return refused(403, "not_in_window", CHANGED_IN_WINDOW)
        if (none_kept := no_copy()) is not None:
            return refused(409, "no_copy_kept", none_kept + NOTHING_CHANGED)
        body = request.get_json(silent=True)
        if (type(body) is not dict or set(body) != {"confirm", "from", "to"}
                or body["confirm"] != "go-back" or type(body["from"]) is not str
                or type(body["to"]) is not str):
            return refused(400, "invalid", KEPT_COPY["send"])
        with lock:
            handed = install.phase != "going_back"
            if handed:
                if install.phase in MOVING:
                    return refused(409, "busy", install.said())
                exe = self_update.current_exe()
                path = self_update.kept_copy_path(exe)
                if not os.path.isfile(path):
                    return refused(409, "nothing_kept", KEPT_COPY["none"])
                try:
                    version = installed.kept_copy_version(self_update.sha256_file(path))
                except OSError as unread:
                    return refused(409, "not_read", KEPT_COPY["not_read"].format(error=unread))
                if version is None:
                    return refused(409, "not_recorded", KEPT_COPY["unnamed"].format(
                        name=os.path.basename(path)) + NOTHING_CHANGED)
                if (body["from"], body["to"]) != (__version__, version):
                    return refused(409, "moved_on", KEPT_COPY["moved_on"].format(
                        running=__version__, kept=version))
                try:
                    self_update.go_back(exe, self_update.platform_key())
                except self_update.SelfUpdateError as failed:
                    return refused(409, "not_handed_over",
                                   KEPT_COPY["not_handed_over"].format(error=failed))
                install.phase, install.tag = "going_back", version
        if handed:
            audit("update_go_back_handed_over", running=__version__, kept=version)
            log.info("The kept copy, version %s, is handed over", version)
        close = app.extensions["cc_close_hold"].close_when_safe()
        return jsonify({**state(), "close": asdict(close)})

    @app.route("/api/updates/install/notice", methods=["POST"])
    @requires_auth
    @requires_csrf
    def update_install_notice():
        """Dismiss the notice of an update that was not put in place, and remove nothing else.
        A browser at this computer may: dismissing a notice ends nothing."""
        if not here():
            return refused(403, "not_here", NOTICE_NOT_HERE)
        if request.get_json(silent=True) != {}:
            return refused(400, "invalid", SEND_NOTHING)
        if not self_update.is_frozen():
            return refused(409, "not_built", NO_NOTICE)
        self_update.clear_failed_update()
        log.info("The notice of an update that was not put in place was dismissed")
        return jsonify(state())
