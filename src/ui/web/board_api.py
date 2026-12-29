"""Board identification, backups, restores, erases and firmware files.

POST /api/board answers directly. Longer board jobs return an id immediately and run on
their own threads. Each event carries the port and job id so the page can match it to the
request. Every started job ends with the engine's record, including 'busy' if another job
took the port and 'stopped' on cancellation. POST /api/cancel asks to stop work on a port
or a named flash without one.

Each route is held to what ``/api/flash`` is held to: a signed-in session, the request token,
the limit on requests, a port the app knows, a port that is not busy, and a line in the
activity log. A cancel names running work, including flashes with no port. A restore and an
erase destroy what is on the board. They ask for the word that this is meant, as Recon's scans
do, and go through when the request carries it. So does a flash of a file at a place the
request names, which writes the file there and not where its kind would put it. So does a
cancel of a write in its middle, also of a person who has turned the warnings off.

A flash at a place is taken only at this computer. A firmware of the app's list and a backup
of the board's own chip are all a signed-in device on the network could put on a board. With
a file and a place of its own it could put any bytes anywhere. A kept file with no place
named stays open to a signed-in session: the file says what it is, and every check is made.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any, Callable

from flask import jsonify, request, session

from src.core import backup as flash_backups
from src.core import firmware_files, flash_backends, flash_core, flash_engine, safety
from src.core.backends import sd_backend
from src.core.cyd_detect import VARIANT_LABELS
from src.core.serial_handler import PortInUse
from src.ui.web.gate_api import asked_here, refusals, sent

#: Destructive requests need explicit confirmation.
CONFIRM = "confirm"
PANEL_PORT_HELD = (
    "Another program holds the port. Firmware state is unknown. Check the board before retrying."
)


@dataclass(frozen=True)
class _ImageTarget:
    board: Callable[[], bool]
    sha256: str


def board_named(board: Any) -> bool:
    """Whether *board* can name the board a person reviewed: none, the generation a workspace
    review gave, or the name the device list gives the board (``providers.board_id``)."""
    return board is None or type(board) is int or (
        isinstance(board, str) and len(board) == 64
        and all(char in "0123456789abcdef" for char in board))


def board_changed(port: str) -> dict:
    """The refusal of work for a board that is no longer the one on *port*. Nothing started."""
    return {"error": "board_changed", "message": (
        f"The board on {port} changed after it was reviewed, so nothing was started. "
        "Choose it again and review the work.")}


def register(app, *, engine, emit: Callable[[str, dict], None], requires_auth, requires_csrf,
             body: Callable[[], dict], audit: Callable[..., None],
             load_settings: Callable[[], dict], limited: Callable[[], bool],
             known_port: Callable[[str], bool], release_port: Callable[[str], Any],
             hand_over: Callable[[str, int | str | None], Callable[[], bool] | None],
             dispatch: Callable[[Callable[[], None], str], Any],
             local_only: bool, behind_proxy: bool) -> None:
    """See gate_api.asked_here for local_only and behind_proxy.

    *hand_over* lets go of the app's connection to the board on a port for work that is to hold
    the port, and gives the check that the work makes once it holds it: that the board there is
    still the one handed over. It gives None, and lets go of nothing, when the port no longer
    has the board of the generation a request names (see ``DeviceManager.hand_over``)."""
    # A failed window can leave this engine closed to new work. The next window reuses it.
    engine.let_work_in()

    def port_named(data: dict):
        """The port a request names, or the answer that says what is wrong with it."""
        port = str(data.get("port", ""))
        if not port:
            return None, (jsonify({"error": "port is required"}), 400)
        if not known_port(port):
            return None, (jsonify({"error": f"Unknown/unregistered port: {port}"}), 400)
        return port, None

    def port_asked(data: dict):
        """The port a request names for work, or the answer that says what is wrong with it:
        also that it is busy with other work, or held by a tool the app ended there."""
        port, wrong = port_named(data)
        if wrong:
            return None, wrong
        if engine.is_port_busy(port):
            return None, busy(port)
        return port, None

    def handed(port: str, data: dict):
        """The check of the board on *port* that the work asked for holds the port for, once the
        app's connection to the board was let go of; or the answer that refuses the work. A
        request may name the board a person reviewed by its ``board``: the generation a workspace
        review was of, or the name the device list gave the board a page showed. Without one the
        work is for the board on the port now."""
        board = data.get("board")
        if not board_named(board):
            return None, (jsonify({"error": "board must name the board that was reviewed."}), 400)
        same = hand_over(port, board)
        if same is None:
            return None, (jsonify(board_changed(port)), 409)
        return same, None

    def reviewed_bytes(data: dict, recorded: str = ""):
        """The SHA-256 a request names for the file it writes, which the work compares with the
        copy it stages before the board is read, or *recorded* where it names none; or the
        answer that refuses a value that is no SHA-256."""
        if "sha256" in data and not flash_core.valid_sha256(data["sha256"]):
            return None, (jsonify({"error": "sha256 must be the file's SHA-256 in hex."}), 400)
        if not flash_core.valid_sha256(recorded):
            return None, (jsonify({"error": "No valid SHA-256 was recorded for this file."}), 409)
        return data.get("sha256", recorded), None

    def busy(port: str):
        """The answer for a port that is busy, in the words of what holds it."""
        return jsonify({"error": engine.busy_words(
            port, f"Port {port} is busy with another operation")}), 409

    @app.route("/api/uf2/drives")
    @requires_auth
    @refusals
    def api_uf2_drives():
        asked_here(local_only, behind_proxy, "UF2 bootloader drives are listed")
        return jsonify({"drives": engine.uf2_drives()})

    @app.route("/api/sd/drives")
    @requires_auth
    @refusals
    def api_sd_drives():
        asked_here(local_only, behind_proxy, "SD image drives are listed")
        cards = sd_backend.detect_sd_cards(lambda _line: None)
        fields = ("device", "name", "size", "bus", "identity", "medium_id", "disk_id",
                  "removable", "system", "boot", "fixed", "labels", "labels_known")
        selected = [{key: card.get(key) for key in fields} for card in cards
                    if card.get("identity") and card.get("removable") and
                    card.get("fixed") is not True and
                    not card.get("system") and not card.get("boot") and
                    card.get("size", 0) < sd_backend._MAX_SD_BYTES]
        session["sd_drives"] = selected[:6]
        return jsonify({"drives": [{"device": card["device"], "name": card["name"],
                                    "size": card["size"], "bus": card["bus"]}
                                   for card in session["sd_drives"]],
                        "permission": sd_backend.raw_write_permission_reason()})

    @app.route("/api/sd/images")
    @requires_auth
    @refusals
    def api_sd_images():
        asked_here(local_only, behind_proxy, "SD image releases are looked up")
        profile = str(request.args.get("profile", ""))
        if profile not in ("pwnagotchi", "raspyjack"):
            return jsonify({"error": "Choose a supported SD image profile."}), 400
        try:
            images = sd_backend.discover_images(profile, lambda _line: None)
        except Exception:
            return jsonify({"error": "Could not look up image releases."}), 503
        return jsonify({"images": images})

    @app.route("/api/sd/write", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def api_sd_write():
        asked_here(local_only, behind_proxy, "An SD image is written")
        if limited():
            return jsonify({"error": "rate limited"}), 429
        data = body()
        if data.get("confirm") is not True:
            return word_asked("sd-image", "This overwrites the entire selected drive.")
        profile, device = data.get("profile"), data.get("device")
        if profile not in ("pwnagotchi", "raspyjack") or not isinstance(device, str):
            return jsonify({"error": "Choose a supported image and drive."}), 400
        cards = session.get("sd_drives", [])
        selected = [card for card in cards if card.get("device") == device]
        if len(selected) != 1:
            return jsonify({"error": "Refresh and choose the drive again."}), 409
        expected = selected[0]
        if engine.is_port_busy(device):
            return busy(device)
        try:
            images = sd_backend.discover_images(profile, lambda _line: None)
        except Exception:
            return jsonify({"error": "Could not check the image release."}), 503
        matches = [image for image in images if image.get("name") == data.get("image")]
        if len(matches) != 1 or matches[0].get("url") != data.get("url"):
            return jsonify({"error": "The image changed. Look up releases again."}), 409
        asset = matches[0]
        work_id = secrets.token_hex(4)
        audit("sd_image", user=session.get("user"), profile=profile)

        def run():
            phase = "preparing"
            last_message = ""
            def progress(percent, message):
                nonlocal phase
                nonlocal last_message
                if message:
                    last_message = message
                if message.startswith("[sd] writing"):
                    phase = "writing"
                elif message.startswith("[sd] verifying"):
                    phase = "readback"
                emit("sd_progress", {"work": work_id, "device": device,
                                     "phase": phase, "percent": percent, "message": message})
            try:
                ok = engine.flash_sd_image(profile, asset, device, progress_callback=progress,
                                           confirmed=True, verify=True, expected_target=expected,
                                           work_id=work_id)
                message = "Readback matched the image." if ok else (
                    last_message or "Image job ended before a result was reported.")
            except Exception as failed:
                ok, message = False, last_message or str(failed)
            emit("sd_progress", {"work": work_id, "device": device, "done": True,
                                 "verified": ok, "message": message})

        dispatch(run, f"sd image on {device}", kind="sd-image", target=device, job=work_id)
        return jsonify({"work": work_id, "device": device})

    def word_asked(what: str, message: str):
        """The answer that asks for the word that something destructive is meant."""
        return jsonify({"error": "confirm_required", "what": what, "message": message}), 409

    def not_meant(data: dict, what: str, message: str):
        """The answer to a request that destroys something and does not say that it is meant, or
        None when it may go on. A person who has turned the warnings off is not asked."""
        if data.get(CONFIRM) is True:
            return None
        if not safety.confirmation_required(safety.LAB_ONLY, load_settings()):
            return None
        return word_asked(what, message)

    def baud() -> int:
        saved = load_settings().get("flash", {}).get("flash_baud")
        return int(saved) if saved else 921600

    def started(event: str, port: str, label: str, work: Callable[[Callable, str], Any],
                final: Callable[[Any], dict], *, private_name: str = ""):
        """Run *work* on a separate thread and reply immediately. It receives a progress callback
        and work id. *final* turns the engine record it returns into the last event's fields.
        """
        which = {"port": port, "work": secrets.token_hex(4)}

        def shown(message: str) -> str:
            # Older backups could include the user's label in their filename.
            return message.replace(private_name, "the selected backup") if private_name else message

        def progress(percent: int, message: str) -> None:
            emit(event, {**which, "percent": percent, "message": shown(message)})

        def run() -> None:
            outcome = work(progress, which["work"])
            # A busy port still needs a final event. Include the work ID so the page
            # doesn't mark the job that owns the port as finished.
            emit(event, {**which, "percent": 100 if outcome.ok else 0, "message": shown(outcome.message),
                         "done": True, "success": outcome.ok, "busy": outcome.busy,
                         "not_read": outcome.not_read, "chip": outcome.chip,
                         "stopped": outcome.stopped, **final(outcome)})

        # The route let go of the app's connection on the port as it handed the board over: it
        # would keep esptool from opening the port.
        dispatch(run, f"{label} on {port}", kind=label, target=port, job=which["work"])
        return jsonify({"status": label, **which})

    @app.route("/api/board", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_board():
        """Ask the board on a port what it is. Nothing is written to it."""
        if limited():
            return jsonify({"error": "rate limited"}), 429
        port, wrong = port_asked(body())
        if wrong:
            return wrong
        audit("board_read", user=session.get("user"), port=port)
        release_port(port)
        board = engine.board(port)
        if board is None:
            return busy(port)
        return jsonify({
            "port": port, "chip": board.chip or "", "flash_mb": board.flash_mb,
            "not_read": board.why, "said": board.said,
            "message": "" if board.chip else flash_engine.board_not_read(port, board)})

    @app.route("/api/board/cyd", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def api_detect_cyd():
        asked_here(local_only, behind_proxy, "A detection probe is flashed to a named board")
        if limited():
            return jsonify({"error": "rate limited"}), 429
        data = body()
        port, wrong = port_asked(data)
        if wrong:
            return wrong
        if data.get(CONFIRM) is not True:
            return word_asked("cyd-detect", (
                "Detection overwrites the board's current firmware with a panel probe. "
                "After detection, flash working firmware again."))
        # The probe overwrites the firmware: it is for the board accepted here, and the work
        # checks once it holds the port that it is still that one.
        same, wrong = handed(port, data)
        if wrong:
            return wrong

        audit("cyd_detect", user=session.get("user"), port=port)
        which = {"port": port, "work": secrets.token_hex(4)}

        def run() -> None:
            def progress(_message: str) -> None:
                emit("cyd_progress", {**which, "done": False, "message": "Detecting panel…"})

            try:
                found = engine.detect_cyd(port, progress=progress, same_board=same,
                                          work_id=which["work"])
            except flash_engine._AnotherBoard:
                emit("cyd_progress", {**which, "done": True, "status": "unknown",
                                      "message": flash_engine.another_board(port),
                                      "firmware_changed": False})
                return
            except flash_engine._PortBusy:
                emit("cyd_progress", {**which, "done": True, "status": "unknown",
                                      "message": "Port busy. Detection did not start."})
                return
            except PortInUse:
                emit("cyd_progress", {**which, "done": True, "status": "unknown",
                                      "message": PANEL_PORT_HELD})
                return
            except Exception:
                emit("cyd_progress", {**which, "done": True, "status": "unknown",
                                      "message": "Detection failed. The firmware state is unknown; check the board before retrying."})
                return

            controller_for = {
                "cyd_2432S028": "ILI9341",
                "cyd_2432S028_2usb": "ST7789",
                "cyd_2432S024_guition": "ST7789",
                "cyd_3_5_inch": "ST7796",
            }
            known = (found.responded and found.is_cyd and not found.ambiguous
                     and found.confidence in {"high", "medium"}
                     and found.variant in VARIANT_LABELS
                     and found.controller == controller_for.get(found.variant))
            status = "cyd" if known else "not_cyd" if found.responded and not found.is_cyd else "unknown"
            emit("cyd_progress", {**which, "done": True, "status": status,
                                  "variant": found.variant if known else "",
                                  "label": VARIANT_LABELS[found.variant] if known else "",
                                  "message": ("Panel identified." if known else
                                              "Probe reported no CYD display." if status == "not_cyd" else
                                              "Panel identification is inconclusive. Choose the panel manually."),
                                  "firmware_changed": True})

        dispatch(run, f"detect panel on {port}", kind="cyd-detect", target=port,
                 job=which["work"])
        return jsonify({"status": "cyd-detect", **which})

    @app.route("/api/backup", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def api_backup():
        """Read the whole flash of the board on a port into the store of backups."""
        asked_here(local_only, behind_proxy, "A board backup is made")
        if limited():
            return jsonify({"error": "rate limited"}), 429
        data = body()
        port, wrong = port_asked(data)
        if wrong:
            return wrong
        label = data.get("label")
        label = label[:80] if isinstance(label, str) else ""
        same, wrong = handed(port, data)
        if wrong:
            return wrong
        audit("backup", user=session.get("user"), port=port)
        speed = baud()
        return started(
            "backup_progress", port, "backup",
            lambda progress, work: engine.backup_outcome(port, progress, label=label, baud=speed,
                                                         work_id=work, same_board=same),
            lambda outcome: {"name": outcome.name, "size": outcome.size, "sha256": outcome.sha256,
                             "size_detected": outcome.size_detected})

    @app.route("/api/backups")
    @requires_auth
    @refusals
    def api_backups():
        """The backups in the store, the newest first."""
        asked_here(local_only, behind_proxy, "Board backups are listed")
        return jsonify({"backups": flash_backups.known()})

    @app.route("/api/backups/check", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def api_backup_check():
        """Compare a saved backup with its recorded SHA-256 without touching a board."""
        asked_here(local_only, behind_proxy, "A board backup is checked")
        if limited():
            return jsonify({"error": "rate limited"}), 429
        name = sent("name").get("name")
        if not name or any(char in name for char in ("/", "\\", ":", "\0")):
            return jsonify({"error": "Choose a saved backup by name."}), 400
        status = flash_backups.check(name)
        return jsonify({"status": status}), 404 if status == "missing" else 200

    def backup_details(name: str, path: str, saved: dict) -> dict:
        if flash_core.valid_sha256(saved.get("sha256")):
            return {"sha256": saved["sha256"]} if saved.get("label") else {"name": name}
        # Deletion also accepts old files without a usable record. Their names may contain labels.
        try:
            return {"sha256": flash_core._sha256_file(path)}
        except OSError:
            return {"unreadable": True}

    @app.route("/api/backups/<name>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    @refusals
    def api_backup_delete(name: str):
        """Remove one backup from the store, with its record. One that the system does not let
        go of stays, and the answer says that it is in use."""
        asked_here(local_only, behind_proxy, "A board backup is deleted")
        path = flash_backups.path_of(name)
        if path is None:
            return jsonify({"error": f"There is no backup called {name}."}), 404
        details = backup_details(name, path, flash_backups.record_of(path))
        try:
            deleted = flash_backups.delete(name)
        except flash_backups.NotDeleted as why:
            return jsonify({"error": str(why)}), 409
        if not deleted:
            return jsonify({"error": f"There is no backup called {name}."}), 404
        audit("backup_delete", user=session.get("user"), **details)
        return jsonify({"deleted": name})

    @app.route("/api/restore", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def api_restore():
        asked_here(local_only, behind_proxy, "A board backup is restored")
        if limited():
            return jsonify({"error": "rate limited"}), 429
        data = body()
        port, wrong = port_asked(data)
        if wrong:
            return wrong
        name = str(data.get("name", ""))
        path = flash_backups.path_of(name)
        if path is None:
            return jsonify({"error": f"There is no backup called {name}."}), 404
        # The backup the request was made on: the one it names by its SHA-256, or the one its
        # record names now. A backup put in its place, with a record of its own, is not written.
        saved = flash_backups.record_of(path)
        sha256, wrong = reviewed_bytes(data, saved.get("sha256") or "")
        if wrong:
            return wrong
        wrong = not_meant(data, "restore", (
            f"This writes {name} over everything that is on the board on {port}."))
        if wrong:
            return wrong
        same, wrong = handed(port, data)
        if wrong:
            return wrong
        target = _ImageTarget(same, sha256)
        audit("restore", user=session.get("user"), port=port, **backup_details(name, path, saved))
        speed = baud()
        return started(
            "restore_progress", port, "restore",
            lambda progress, work: engine.restore_outcome(port, name, progress, baud=speed,
                                                          work_id=work, same_board=target.board,
                                                          sha256=target.sha256),
            lambda outcome: {"wrote": outcome.wrote, "verified": outcome.verified},
            private_name=name if saved.get("label") else "")

    @app.route("/api/erase", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_erase():
        """Erase the whole flash of the board on a port."""
        if limited():
            return jsonify({"error": "rate limited"}), 429
        data = body()
        port, wrong = port_asked(data)
        if wrong:
            return wrong
        wrong = not_meant(data, "erase", (
            f"This erases everything that is on the board on {port}. It cannot be taken back."))
        if wrong:
            return wrong
        same, wrong = handed(port, data)
        if wrong:
            return wrong
        audit("erase", user=session.get("user"), port=port)
        return started(
            "erase_progress", port, "erase",
            lambda progress, work: engine.erase_outcome(port, progress, work_id=work,
                                                        same_board=same),
            lambda outcome: {"started": outcome.started})

    @app.route("/api/flash-file", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def api_flash_file():
        """Write a firmware file of the store to the board on a port. The file says what it is,
        and that decides where it goes. With ``place`` it is written as it is where the place
        says. That is taken only at this computer, and is asked about first, unless the engine
        writes the file as it writes one with no place. A place that is none is refused before
        anything is asked about, logged or started."""
        if limited():
            return jsonify({"error": "rate limited"}), 429
        data = body()
        port, wrong = port_asked(data)
        if wrong:
            return wrong
        name = str(data.get("name", ""))
        what = firmware_files.what_is(name)
        if what is None:
            return jsonify({"error": f"There is no firmware file called {name}."}), 404
        # The file the request was made on: the one it names by its SHA-256, or the bytes kept
        # under its name now. Bytes that change before the work stages its copy are not written.
        try:
            kept = flash_core._sha256_file(firmware_files.path_of(name) or "")
        except OSError:
            kept = ""
        sha256, wrong = reviewed_bytes(data, kept)
        if wrong:
            return wrong
        try:
            at = flash_engine.written_as_it_is_at(what, flash_engine.place_named(data.get("place")))
        except flash_engine.NotAPlace as none:
            return jsonify({"error": str(none)}), 400
        if at is not None:
            asked_here(local_only, behind_proxy, "A file is written at a place you name")
            wrong = not_meant(data, "flash-file", (
                f"This writes {name} to the board on {port} as it is, from {hex(at)} on."))
            if wrong:
                return wrong
        same, wrong = handed(port, data)
        if wrong:
            return wrong
        target = _ImageTarget(same, sha256)
        audit("flash_file", user=session.get("user"), port=port, name=name,
              place="" if at is None else hex(at))
        speed = baud()
        return started(
            "flash_file_progress", port, "flash-file",
            lambda progress, work: engine.flash_file_outcome(port, name, progress, baud=speed,
                                                             place=at, work_id=work,
                                                             same_board=target.board,
                                                             sha256=target.sha256),
            lambda outcome: {"wrote": outcome.wrote, "verified": outcome.verified})

    def cancel_requested(port: str, work: str):
        audit("work_cancel", user=session.get("user"), port=port, work=work)
        return jsonify({"cancel_requested": True, "port": port, "work": work})

    @app.route("/api/cancel", methods=["POST"])
    @requires_auth
    @requires_csrf
    def api_cancel():
        """Cancel by port, optionally restricted to a work ID. Interrupting a write
        on a port requires explicit confirmation. A portless flash requires its ID
        as ``work`` and can only stop before the write begins.
        Only the job's final event says whether it stopped."""
        if limited():
            return jsonify({"error": "rate limited"}), 429
        return cancel_work(body())

    def cancel_work(data: dict):
        """What /api/cancel answers to *data* once its sign-in, request token and limit have
        passed. The workspace's stops make their own checks first and skip the limit: a stop
        there is never held up by it."""
        work = data.get("work")
        if data.get("port", "") == "" and isinstance(work, str) and work.strip():
            for name, backend in flash_backends.BACKENDS.items():
                if backend.port != "none":
                    continue
                answer = engine.cancel(flash_backends.held_as(name), work, meant=False)
                if answer == flash_engine.ASKED:
                    return cancel_requested("", work)
                if answer != flash_engine.NOT_RUNNING:
                    return jsonify({"error": "cannot_stop", "message": (
                        "The app cannot stop this flash. Wait for it to finish.")}), 409
            if "port" in data:
                return jsonify({"error": "not_running",
                                "message": "No portless flash with that ID is running."}), 409

        port, wrong = port_named(data)
        if wrong:
            return wrong
        work = str(data.get("work", ""))
        answer = engine.cancel(port, work, meant=data.get(CONFIRM) is True)
        if answer == flash_engine.CANNOT_STOP:
            return jsonify({"error": "cannot_stop", "message": (
                f"The app cannot stop this work on {port}. It goes on to its end.")}), 409
        if answer == flash_engine.NOT_MEANT:
            return word_asked("cancel", (
                f"This stops a write on {port} in its middle. The board may not start until it "
                "is flashed again."))
        if answer == flash_engine.NOT_RUNNING:
            return jsonify({"error": "not_running",
                            "message": f"Nothing that can be cancelled is running on {port}."}), 409
        return cancel_requested(port, work)

    app.extensions["cc_cancel_work"] = cancel_work
