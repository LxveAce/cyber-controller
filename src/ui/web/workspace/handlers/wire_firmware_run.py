"""Bind firmware reviews to the selected board and recheck before calling the existing views."""

import hashlib
import json
from dataclasses import replace
from urllib.parse import urlencode

from flask import abort, current_app, make_response

from src.core import backup as flash_backups
from src.core import firmware_files, flash_backends, flash_badges, flash_core
from src.core.cyd_detect import VARIANT_LABELS
from src.core.device_manager import usb_identity
from src.core.port_arbitration import canonical_port
from src.protocols import resolve_protocol_name

from ..kit.dispatch import fixed_view
from ..kit.providers import firmware_target

LOOK = "firmware-jobs.look"
BUILDS = "firmware-jobs.builds"
CHIP = "firmware-jobs.chip"
VERSION = "firmware-jobs.version"
DETECT = "firmware-jobs.detect"
BACKUP = "firmware-jobs.backup"
ERASE = "firmware-jobs.erase"
FLASH = "firmware-jobs.flashBuild"
UPDATE = "firmware-jobs.update"
FILE = "firmware-jobs.flashFile"
RESTORE = "firmware-jobs.restore"

# The words of the existing Firmware card, so both say the same of each choice.
MODES = {
    "": "The profile chooses the mode and may erase the whole flash. Settings and user data are "
        "not guaranteed to remain.",
    "app": "App only leaves the boot files in place and requests no full erase. It does not "
           "promise to preserve settings or user data. A profile requiring an erase is refused.",
    "full": "Full requests the app and boot files where available. It may replace boot files and "
            "erase settings and user data. A missing boot chain is refused, and so is a full "
            "write of separate files to a board that does not report its flash size.",
}
# The labels of the page's Mode choice.
MODE_NAMES = {"app": "App only", "full": "Full"}
NO_MODE = ("{name} does not apply. {tool} writes this firmware the same way whatever the mode, and "
           "may erase the whole flash. Settings and user data are not guaranteed to remain.")
UPDATE_WRITES = ("Writes the build into the app partition that the board's own partition table "
                 "gives, and empties the data that says which slot to start, so the board starts "
                 "the new version, even one that last started another slot.")
UPDATE_KEEPS = ("Not written: the bootloader, the partition table, NVS, the SPIFFS partition "
                "where Marauder keeps its settings, and the SD card. Marauder adds any setting "
                "the new version knows of when it starts.")
BOOT = ("If the board does not enter the bootloader, hold BOOT, tap EN/RST once, then release "
        "BOOT when the board connects.")
WARNINGS = ("Keep the board connected until the job's final result. Interrupting a write can "
            "leave the board unable to boot until it is flashed again. " + BOOT + " After a "
            "failure, check the board before retrying: hold BOOT and try again, or reconnect "
            "the cable.")
PORTLESS = ("This firmware is found by its own tool, not on a serial port. Flash it from the "
            "existing Firmware card.")
PORTLESS_BUILD = ("This build is written by its own tool to the drive it finds, not to the board "
                  "on the chosen port. Flash it from the existing Firmware card.")
# The labels of the existing Firmware card, with what each means (src/core/safety.py).
DANGER = {
    "illegal-tx": "This firmware is marked illegal-tx: it can transmit in ways that are illegal "
                  "in most jurisdictions.",
    "lab-only": "This firmware is marked lab-only: its transmissions are for an authorized, "
                "controlled lab only.",
}
CHANGED = "The choice changed after the review. Nothing was started. Review it again."
STALE_READING = ("The connection or the board on {port} changed after its version was read, so "
                 "that reading offers no update. Read the version again.")
CHOOSE_BOARD = "Choose a board from the list."
MARAUDER = "marauder"


def _refuse(reason, status=400):
    abort(status, description=reason)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _said(data, fallback):
    """The words a route answered with. A code such as ``confirm_required`` has its message."""
    if not isinstance(data, dict):
        return fallback
    message, error = data.get("message"), data.get("error")
    if isinstance(error, str) and error and " " not in error and isinstance(message, str):
        return message
    return error if isinstance(error, str) and error else fallback


def _read(endpoint, path, **query):
    response = fixed_view(current_app, endpoint, path, query=urlencode(query))
    return response.status_code, response.get_json(silent=True)


def _post(endpoint, path, body):
    response = fixed_view(current_app, endpoint, path, body=json.dumps(body).encode())
    data = response.get_json(silent=True)
    if response.status_code >= 400:
        reason = _said(data, "Refused.")
        if isinstance(data, dict) and data.get("why") == "not shown":
            reason += " Check that you mean to flash firmware no board has shown working yet."
        _refuse(reason, response.status_code)
    if response.status_code != 200 or not isinstance(data, dict):
        # Not a refusal: the route may have started the job. The page says the outcome is unknown.
        abort(make_response({"error": "Interrupted. State unknown.", "interrupted": True}, 503))
    return data


def _started(kind, port, data):
    work = data.get("flash") if kind == "flash" else data.get("work")
    if data.get("port") != port or not isinstance(work, str) or not work:
        abort(make_response({"error": "Interrupted. State unknown.", "interrupted": True}, 503))
    return dict(kind="firmware-start", job=kind, port=port, work=work,
                status=data.get("status"), profile=data.get("profile"))


def _target(call, kind):
    """The target of *kind* the decision on *call* is made on, as its subject holds it. The
    review is written from it, and a start hands its SHA-256 on to the work."""
    for subject in call.subjects:
        if subject.startswith(kind + ":"):
            return json.loads(subject[len(kind) + 1:])
    _refuse(CHANGED, 409)


def _firmware(device):
    return device.firmware or resolve_protocol_name(device.name) or ""


def _danger(row):
    label = row.get("danger") or ""
    return DANGER.get(label, f"This firmware is marked {label}.") if label else ""



def _row_view(row):
    # Requirements can name a local tool path. The page gets them from Builds, redacted.
    keep = ("name", "id", "label", "cat", "backend", "danger", "reason", "why", "file", "tool",
            "tool_found", "boards")
    return dict({key: row.get(key) for key in keep}, portless=row.get("port") == "none")


def bind(services):
    def devices():
        return services.field.device_manager

    def reading_id(port, reading=None):
        return current_app.extensions["cc_version_reading_id"](port, reading)

    def panel_id(port, identity):
        # A reconnect can keep both the registered board and its USB details.
        bound = devices().bind(port)
        link = None
        if bound:
            link = (id(bound.conn), bound.epoch, bound.wire.opened_at if bound.wire else None)
        return _digest([identity, link])

    def boards(call):
        found = []
        for device in devices().list_devices():
            ids = services.subjects(replace(call, request={"port": device.port}))
            if ids:
                identity = firmware_target(device.port, devices().generation(device.port),
                                           usb_identity(device))
                found.append(dict(id=ids[0], port=device.port, firmware=_firmware(device),
                                  panelId=panel_id(device.port, identity),
                                  connected=bool(device.connected),
                                  readingId=reading_id(device.port)))
        return found

    def read_board_id(call):
        port = call.request.get("port")
        ids = services.subjects(replace(call, request={"port": port})) if isinstance(
            port, str) else ()
        if not ids:
            _refuse(CHOOSE_BOARD, 403)
        return port, ids[0]

    def board(call):
        port, _ = read_board_id(call)
        return port, devices().get_device(port)

    def selected(call):
        port, device = board(call)
        choice = devices().stop_selection(port)
        if choice is None or device is None:
            _refuse(CHANGED, 409)
        return firmware_target(port, choice.generation, usb_identity(device))

    def reviewed(call, target=selected):
        port, row = read_board_id(call)
        identity = target(call)
        if row not in call.subjects or identity not in call.subjects:
            _refuse(CHANGED, 409)
        return port, identity

    def panel_target(call):
        port = call.request["port"]
        key = canonical_port(port)
        if sum(canonical_port(d.port) == key for d in devices().list_devices()) != 1:
            _refuse(CHOOSE_BOARD, 409)
        identity = selected(call)
        if call.request["board"] != panel_id(port, identity):
            _refuse("The board or its connection changed. Reload boards and choose again.", 409)
        return identity

    def rows():
        status, data = _read("api_firmware_list", "/api/firmware-list")
        if status != 200 or not isinstance(data, dict):
            _refuse("The firmware list could not be read.", 503)
        return {row["name"]: row for row in data["rows"]}

    def row_of(name):
        row = rows().get(name) if isinstance(name, str) else None
        if row is None:
            _refuse("Choose a firmware from the list.", 404)
        if row.get("port") == "none":
            _refuse(PORTLESS, 409)
        return row

    def profile_path(name):
        path = current_app.extensions["cc_flash_profiles"].get(name) if isinstance(
            name, str) else None
        if path is None:
            _refuse("Choose a firmware from the list.", 404)
        return path

    def build_row(name, variant):
        """The firmware row for the build a flash names, as the flash route judges it, which
        strips the name first: a build can send the flash to another backend, a UF2 board's to a
        drive the tool finds."""
        (row,) = flash_badges.rows(paths={name: profile_path(name)}, build=variant.strip())
        if row.port == "none" or row.backend == "uf2":
            _refuse(PORTLESS_BUILD, 409)
        return row.as_dict()

    def flash_row(call):
        row_of(call.request["profile"])
        return build_row(call.request["profile"], call.request["variant"])

    def marauder():
        found = [row for row in rows().values() if row.get("id") == MARAUDER]
        if len(found) != 1 or found[0].get("port") == "none":
            _refuse("The app lists no Marauder firmware to update with.", 409)
        return found[0]

    def kept(name):
        status, data = _read("api_firmware_files", "/api/firmware-files")
        if status != 200 or not isinstance(data, dict):
            _refuse(_said(data, "The kept firmware files could not be listed."), 503)
        listed = [row for row in data["files"] if row["name"] == name]
        path = firmware_files.path_of(name) if listed else None
        if path is None:
            _refuse(f"There is no firmware file called {name}.", 404)
        digest = hashlib.sha256()
        try:
            with open(path, "rb") as source:
                for piece in iter(lambda: source.read(1 << 20), b""):
                    digest.update(piece)
        except OSError:
            _refuse("The kept file cannot be read. Refresh the list.", 409)
        row = listed[0]
        return dict(name=name, size=row["size"], sha256=digest.hexdigest(), kind=row["kind"],
                    chip=row["chip"], version=row["version"])

    def saved(name):
        status, data = _read("api_backups", "/api/backups")
        if status != 200 or not isinstance(data, dict):
            _refuse(_said(data, "The backups could not be listed."), status if status >= 400
                    else 503)
        listed = [row for row in data["backups"] if row["name"] == name]
        if not listed:
            _refuse(f"There is no backup called {name}.", 404)
        row = listed[0]
        if not flash_core.valid_sha256(row.get("sha256")):
            _refuse("No valid SHA-256 was recorded for this backup. Take a new backup.", 409)
        return {key: row[key] for key in ("name", "label", "size", "sha256", "chip", "flash_size",
                                          "size_detected")}

    def build(call):
        row = flash_row(call)
        return "build:" + json.dumps(dict(
            profile=row["name"], backend=row["backend"], firmware=_digest(row),
            variant=call.request["variant"],
            mode=call.request["mode"],
            # A row with no mode is flashed by a tool that takes none, whatever was asked.
            writes=row["mode"] and (call.request["mode"] or row["mode"]),
            preBackup=call.request["preBackup"],
            unproven=call.request["unproven"]), sort_keys=True)

    def update_target(call):
        """The update a review is of: the build, and the version read it was offered from, which
        still has to be of the board on the port and the connection it was read on."""
        port, device = board(call)
        known = _firmware(device)
        if known != MARAUDER:
            _refuse((f"The app knows the board on {port} as {known}, not Marauder"
                     if known else
                     f"The app does not know which firmware the board on {port} runs")
                    + ", so no update is offered. A full flash sets up any board.", 409)
        reading = call.request["reading"]
        if not current_app.extensions["cc_version_reading_holds"](port, reading):
            _refuse(STALE_READING.format(port=port), 409)
        row = build_row(marauder()["name"], call.request["variant"])
        return "update:" + json.dumps(dict(
            profile=row["name"], firmware=_digest(row), variant=call.request["variant"],
            mode="app", running=MARAUDER, reading=reading), sort_keys=True)

    def file_target(call):
        return "file:" + json.dumps(kept(call.request["name"]), sort_keys=True)

    def backup_target(call):
        # Subjects reach the activity log. Even the filename can contain part of the label.
        item = saved(call.request["name"])
        item["identity"] = _digest([item.pop("name"), item.pop("label")])
        return "backup:" + json.dumps(item, sort_keys=True)

    def unchanged(call, target):
        if target not in call.subjects:
            _refuse(CHANGED, 409)

    # Reads.

    def look(call):
        status, data = _read("api_firmware_list", "/api/firmware-list")
        listing = ([_row_view(row) for row in data["rows"]]
                   if status == 200 and isinstance(data, dict) else None)
        status, data = _read("api_firmware_files", "/api/firmware-files")
        files = data["files"] if status == 200 and isinstance(data, dict) else None
        files_why = None if files is not None else _said(data, "Kept files unavailable.")
        status, data = _read("api_backups", "/api/backups")
        backups = data["backups"] if status == 200 and isinstance(data, dict) else None
        backups_why = None if backups is not None else _said(data, "Backups unavailable.")
        update = [row["name"] for row in listing or () if row["id"] == MARAUDER
                  and not row["portless"]]
        return dict(kind="firmware-look", boards=boards(call), panels=VARIANT_LABELS, firmware=listing,
                    firmwareWhy=None if listing is not None else "The firmware list could not "
                    "be read.", files=files, filesWhy=files_why, backups=backups,
                    backupsWhy=backups_why, update=update[0] if update else None,
                    notes=dict(modes=MODES, update=UPDATE_WRITES + " " + UPDATE_KEEPS,
                               warnings=WARNINGS, boot=BOOT))

    def builds(call):
        row = row_of(call.request["profile"])
        status, data = _read("api_variants", "/api/variants", profile=row["name"])
        if status != 200 or not isinstance(data, dict):
            _refuse(_said(data, "The build list could not be read."), max(status, 400))
        status, needs = _read("api_firmware_requirements", "/api/firmware-requirements",
                              profile_id=row["id"], build="")
        # A build that sends the flash to its own tool is listed, marked, and not flashed here.
        raw = flash_badges._read(profile_path(row["name"])) or {}
        data["variants"] = [dict(item, portless=flash_backends.backend_of(
            raw, str(item.get("name") or ""))[0] == "uf2") for item in data.get("variants") or ()]
        return dict(kind="firmware-builds", profile=row["name"], **data,
                    requirements=needs if status == 200 else None)

    def chip(call):
        port, identity = read_board_id(call)
        response = fixed_view(current_app, "api_board", "/api/board",
                              body=json.dumps({"port": port}).encode())
        data = response.get_json(silent=True)
        if response.status_code != 200 or not isinstance(data, dict):
            _refuse(_said(data, "The board could not be read."), max(response.status_code, 400))
        if read_board_id(call)[1] != identity:
            _refuse(CHANGED, 409)
        return dict(kind="firmware-board", port=port, board=identity, chip=data.get("chip") or None,
                    flashMb=data.get("flash_mb"), notRead=data.get("not_read") or None,
                    message=data.get("message") or "")

    def version(call):
        port, identity = read_board_id(call)
        response = fixed_view(current_app, "api_command", "/api/command", body=json.dumps(
            {"port": port, "command": "protocolinfo", "read_version": True}).encode(),
            stopped=call.stopped)
        data = response.get_json(silent=True)
        if read_board_id(call)[1] != identity:
            _refuse(CHANGED, 409)
        if response.status_code == 429:
            _refuse("Rate limited.", 429)
        if response.status_code == 200 and isinstance(data, dict):
            running = data.get("running")
            # The app's name for the reading: an update is offered from it, and only while the
            # board and the connection it was read on are the port's.
            reading = data.get("reading") if running else None
            live = reading_id(port, reading) if isinstance(reading, str) else None
            return dict(kind="firmware-version", port=port, board=identity, running=running,
                        refused=None, reading=reading if live else None, readingId=live,
                        message="" if running else "No matching reply.")
        known = isinstance(data, dict) and data.get("error") == "not_marauder"
        # Only a read the board answered offers an update. A refused read offers none.
        return dict(kind="firmware-version", port=port, board=identity, running=None,
                    refused="not_marauder" if known else "read",
                    message=_said(data, "Check the connection."))

    # Starts.

    def backup(call):
        port, identity = reviewed(call)
        body = {"port": port, "board": identity, "label": call.request["label"]}
        return _started("backup", port, _post("api_backup", "/api/backup", body))

    def erase(call):
        port, identity = reviewed(call)
        # The confirmed review is the word the route asks for before erasing.
        return _started("erase", port, _post("api_erase", "/api/erase",
                                             {"port": port, "board": identity,
                                              "confirm": True}))

    def detect(call):
        port, identity = reviewed(call, panel_target)
        data = _post("api_detect_cyd", "/api/board/cyd",
                     {"port": port, "board": identity, "confirm": True})
        return dict(_started("cyd-detect", port, data), deviceId=call.subjects[0])

    def flash(call):
        port, identity = reviewed(call)
        unchanged(call, build(call))
        body = {"port": port, "board": identity, "profile_id": call.request["profile"],
                "variant": call.request["variant"], "pre_backup": call.request["preBackup"],
                "unproven": call.request["unproven"]}
        # Without a mode the route takes the one the profile's file holds by then.
        mode = _target(call, "build")["writes"] or call.request["mode"]
        if mode:
            body["mode"] = mode
        return _started("flash", port, _post("api_flash", "/api/flash", body))

    def update(call):
        port, identity = reviewed(call)
        target = update_target(call)
        unchanged(call, target)
        body = {"port": port, "board": identity,
                "profile_id": json.loads(target[7:])["profile"],
                "variant": call.request["variant"], "mode": "app",
                "reading": call.request["reading"]}
        return _started("flash", port, _post("api_flash", "/api/flash", body))

    def flash_file(call):
        port, identity = reviewed(call)
        unchanged(call, file_target(call))
        # The work compares the copy it stages with the SHA-256 reviewed before the board is read.
        return _started("flash-file", port, _post("api_flash_file", "/api/flash-file", {
            "port": port, "board": identity, "name": call.request["name"],
            "sha256": _target(call, "file")["sha256"]}))

    def restore(call):
        port, identity = reviewed(call)
        unchanged(call, backup_target(call))
        # The route checks the backup's hash, the board's chip and its capacity before writing,
        # and the work compares the copy it stages with the SHA-256 reviewed.
        body = {"port": port, "board": identity, "name": call.request["name"], "confirm": True}
        body["sha256"] = _target(call, "backup")["sha256"]
        return _started("restore", port, _post("api_restore", "/api/restore", body))

    # Reviews.

    def notes(what):
        def review(call):
            port, device = board(call)
            known = _firmware(device) or "unknown firmware"
            return "\n\n".join([f"Board: {port}, known to the app as {known}.", what(call),
                                WARNINGS])
        return review

    def mode_words(item):
        mode, writes = item["mode"], item["writes"]
        if mode and not writes:
            tool = flash_backends.BACKENDS.get(item["backend"]) or flash_backends.Backend(
                item["backend"])
            return NO_MODE.format(name=MODE_NAMES[mode], tool=tool.label)
        if mode or not writes:
            return MODES[mode]
        return f"The profile chooses {MODE_NAMES[writes]}. {MODES[writes]}"

    def flash_words(call):
        words = [f"Flash {call.request['profile']}, build "
                 f"{call.request['variant'] or 'chosen by the board chip'}.",
                 _danger(flash_row(call)), mode_words(_target(call, "build"))]
        if call.request["preBackup"]:
            words.append("First back up the board. A failed backup stops before flashing.")
        if call.request["unproven"]:
            words.append("No board has shown this firmware flashed with its tool yet.")
        words.append("This overwrites the device firmware and cannot be undone mid-write.")
        return " ".join(word for word in words if word)

    def panel_words(call):
        def label(text):
            return "".join(c if c.isprintable() else " " for c in text[:64]).strip()

        port, device = board(call)
        name = "Board" if device.name == f"Device@{port}" else label(device.name) or "Board"
        known = label(_firmware(device)) or "unknown firmware"
        return (f"{name} on {port}, known to the app as {known}.\n\n"
                "CYD screen detection overwrites this board's firmware with a display probe. "
                "You must install working firmware again separately. "
                "Keep the board connected until the final result. An interrupted write can "
                "leave the board unable to boot.")

    def update_words(call):
        danger = _danger(marauder())
        return (f"Update Marauder on the board to build "
                f"{call.request['variant'] or 'chosen by the board chip'}, app only. "
                + (danger + " " if danger else "") +
                f"{UPDATE_WRITES}\n\n{UPDATE_KEEPS}\n\nIf the table has no place for the build, "
                "nothing is written and a full flash is offered.")

    def file_words(call):
        item = _target(call, "file")
        return (f"Write the kept file {item['name']} ({item['size']} bytes, SHA-256 "
                f"{item['sha256']}) where its kind puts it. It says it is {item['kind']}"
                + (f" for {item['chip']}" if item["chip"] else "") + ". This overwrites the "
                "device firmware and cannot be undone mid-write.")

    def restore_words(call):
        item = _target(call, "backup")
        row = saved(call.request["name"])
        if _digest([row["name"], row["label"]]) != item["identity"]:
            _refuse(CHANGED, 409)
        label = " · " + json.dumps(row["label"], ensure_ascii=False) if row["label"] else ""
        return (f"Write the backup {row['name']}{label} ({item['size']} bytes, SHA-256 "
                f"{item['sha256']}, chip {item['chip'] or 'not recorded'}, "
                f"flash {item['flash_size'] or 'not recorded'}) over everything on the board. "
                "The app checks the file against its hash, the board's chip and its capacity "
                "before writing, and refuses a backup that fails any of them.")

    def backup_class(call):
        label = call.request["label"]
        if len(label) <= 80 and flash_backups.printable_label(label):
            return {"WRITES"}, set()
        return set(), set()

    def flash_class(call):
        request = call.request
        if (request["mode"] in MODES and len(request["variant"]) <= 120
                and request["variant"].isprintable()):
            flash_row(call)
            return {"WRITES", "ERASES"}, set()
        return set(), set()

    def update_class(call):
        reading = call.request["reading"]
        if (len(call.request["variant"]) <= 120 and call.request["variant"].isprintable()
                and len(reading) == 32 and all(char in "0123456789abcdef" for char in reading)):
            update_target(call)
            return {"WRITES", "ERASES"}, set()
        return set(), set()

    def builds_class(call):
        row_of(call.request["profile"])
        return {"READ"}, set()

    def panel_class(call):
        if call.access.capabilities.get("local") and flash_core.valid_sha256(call.request["board"]):
            return {"WRITES", "ERASES"}, set()
        return set(), set()

    builds.classify = builds_class
    detect.classify = panel_class
    detect.subjects = lambda call: (panel_target(call),)
    detect.review = panel_words
    backup.classify = backup_class
    backup.classification_error = "Use up to 80 printable characters for the backup label."
    backup.review = notes(lambda call: (
        "Read the whole flash of the board into the backup store. The board is reset into its "
        "bootloader to be read."))
    erase.review = notes(lambda call: "Erase everything on the board. It cannot be taken back.")
    flash.classify, flash.review = flash_class, notes(flash_words)
    backup.subjects = erase.subjects = lambda call: (selected(call),)
    flash.subjects = lambda call: (selected(call), build(call))
    update.classify, update.review = update_class, notes(update_words)
    update.subjects = lambda call: (selected(call), update_target(call))
    flash_file.review = notes(file_words)
    flash_file.subjects = lambda call: (selected(call), file_target(call))
    restore.review = notes(restore_words)
    restore.subjects = lambda call: (selected(call), backup_target(call))
    return {LOOK: look, BUILDS: builds, CHIP: chip, VERSION: version, DETECT: detect, BACKUP: backup,
            ERASE: erase, FLASH: flash, UPDATE: update, FILE: flash_file, RESTORE: restore}
