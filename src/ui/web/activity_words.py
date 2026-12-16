"""Activity names have plain descriptions even without the card's detail formatters.

The card keeps its existing formatters. New modules supply only JSON, so startup
never has to load JavaScript or run a module to discover its sentences.
"""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from src.core.diagnostics import _opened as _open_without_following_links
from src.core.kept_files import is_device_name

CARD_WORDS = {
    "access_gate_attempt_failed": "The access gate received a wrong answer.",
    "access_gate_duress_wipe_set": "The duress wipe settings changed.",
    "access_gate_key_made": "A USB key was made.",
    "access_gate_locked": "The access gate was asked while it was locked.",
    "access_gate_password_set": "The admin password was set.",
    "access_gate_policy_set": "The access requirements changed.",
    "access_gate_recovered": "The app rebuilt its access settings.",
    "access_gate_recovery_code_confirmed": "The recovery code was confirmed.",
    "access_gate_recovery_code_dropped": "A pending recovery code was dropped.",
    "access_gate_recovery_code_made": "A recovery code was made.",
    "access_gate_recovery_code_removed": "The recovery code was removed.",
    "access_gate_refused": "The access gate prevented the app from starting.",
    "access_gate_removed": "The access gate was removed.",
    "access_gate_reset_after_wipe": "A wiped copy was started fresh.",
    "access_gate_unlocked": "The app opened with the current access settings.",
    "access_gate_wiped": "The duress wipe ran.",
    "activity_log_file_deleted": "Deleted the older activity log file.",
    "app_start": "The app started.",
    "app_work_put_aside": "You put aside a note about a board. This sent nothing to the board.",
    "arm_step": "The app tried to send an arm gate command.",
    "arm_warning_removed": "Removed the warning kept for a board.",
    "backup": "Started a backup of the board.",
    "backup_delete": "Deleted the backup.",
    "ble_history_cleared": "The BLE history was cleared.",
    "ble_report_removed": "Removed a BLE report from the list.",
    "ble_reports_cleared": "The BLE report list was cleared.",
    "board_read": "Asked esptool what chip the board has.",
    "broadcast_intent": "The app attempted to send the requested commands.",
    "capture_delete": "Deleted the capture.",
    "crack_defender_exclusion": "Asked Windows Defender to leave the tools folder alone.",
    "crack_enable_bundled": "Asked to switch on the bundled tool.",
    "crack_enable_bundled_async": "Asked to switch on the bundled tool.",
    "crack_file_run": "Started cracking a capture file of this computer.",
    "crack_install_tool": "Asked to install the tool.",
    "crack_install_tool_async": "Asked to install the tool.",
    "crack_job_cancel": "Asked to cancel the job.",
    "crack_run": "Started cracking the capture.",
    "cyd_detect": "Started a CYD panel probe on the board.",
    "desktop_auth_fail": "A sign-in for the app's own window was refused.",
    "desktop_auth_ok": "The app's own window signed in.",
    "device_connect": "Connected.",
    "device_connect_failed": "Connection on arrival failed. Connect manually to try again.",
    "device_disconnect": "Disconnected.",
    "device_firmware_chosen": "Chose firmware. It is unverified.",
    "device_firmware_cleared": "Cleared the firmware choice. The firmware is unknown.",
    "device_identify": "Asked the board what it is.",
    "diagnostics_given": "A diagnostics report was downloaded.",
    "erase": "Started erasing the board.",
    "firmware_file_add": "Took the firmware file into the app.",
    "firmware_file_delete": "Deleted the firmware file.",
    "first_run_acknowledged": "The first-run notice was acknowledged.",
    "flash": "Started flashing.",
    "flash_file": "Started flashing the file.",
    "gate_unlock": "The app tried to answer the Dead Man's Switch.",
    "host_shell_input": "Something was typed into the terminal on this computer.",
    "host_shell_open": "A terminal on this computer was asked for.",
    "hostradio_tshark_path": "The TShark path was updated.",
    "kept_download_delete": "Deleted the kept download.",
    "log_cleared": "The log was cleared.",
    "log_cleared_in_part": "The activity log was only partly cleared.",
    "log_continued": "The log went on in a new file.",
    "log_file_delete": "Deleted the log file.",
    "log_not_written": "The activity log was full, and records were not written.",
    "lora_send": "Queued a LoRa message.",
    "macro_deleted": "A macro was deleted.",
    "macro_record_start": "Started recording a macro.",
    "macro_run": "Started the macro.",
    "macro_saved": "A macro was saved.",
    "mesh_message_sent": "The app tried to send a Meshtastic message.",
    "mesh_messages_cleared": "Removed the Meshtastic messages.",
    "node_attach": "Asked to attach the node.",
    "node_deprovision": "Asked to remove the node.",
    "node_detach": "Asked to detach the node.",
    "node_provision": "Asked to make the node.",
    "node_rotate": "Asked to give the node a new key.",
    "qflipper_control": "The app requested a qFlipper operation.",
    "qflipper_install": "Asked to install qFlipper.",
    "qm_import": "Imported files from Quartermaster into a Drive session.",
    "qm_link_fetch": "Fetched a file from the Quartermaster handheld for review.",
    "qm_node_control": "The app requested a scanner node operation.",
    "qm_node_link_close": "Closed the link to the scanner node.",
    "qm_node_link_open": "Opened a link to the scanner node.",
    "rayhunter_export": "Rayhunter's results were exported.",
    "rayhunter_install": "Asked to install Rayhunter.",
    "recon_board_line": "The app recorded the write status of a scan command.",
    "recon_cancel": "Cancelled the scan.",
    "recon_delete": "Deleted the scan.",
    "recon_import": "Imported a scan.",
    "recon_nmap_path": "The Nmap program setting changed.",
    "recon_start": "The app accepted a scan request.",
    "restore": "Started writing the backup back to the board.",
    "rule_add": "The rule was added.",
    "rule_remove": "The rule was removed.",
    "rule_toggle": "The rule's enabled state changed.",
    "ruview_config": "The RuView server settings changed.",
    "ruview_recording_start": "Asked RuView to start the recording.",
    "ruview_recording_stop": "Asked RuView to stop the recording.",
    "sd_image": "An SD card image was requested.",
    "sdr_correction": "Set the frequency correction for an SDR receiver.",
    "sdr_delete": "Deleted an SDR decoder job and its records.",
    "sdr_program_path": "The path to an SDR program was updated.",
    "sdr_start": "The app accepted a request to start an SDR decoder.",
    "sdr_sweep": "Saved the outcome of an SDR spectrum sweep.",
    "serial_broadcast": "The app tried to send a command to several boards.",
    "serial_command": "The app tried to send a command.",
    "serial_command_ws": "The app tried to send a command over a live connection.",
    "stop_all_not_sent": "STOP ALL was asked for and sent nothing.",
    "stop_all_owed": "Another action held the port. STOP ALL was still pending.",
    "stop_all_owed_not_sent": "The app could not confirm a full send of the pending STOP ALL.",
    "stop_all_owed_sent": "The pending STOP ALL was written to the port.",
    "stop_all_owed_withdrawn": "The pending STOP ALL was withdrawn before it was sent.",
    "stop_all_work": "STOP ALL asked work running in the app to stop.",
    "target_action": "The app attempted an action on a target.",
    "target_removed": "Removed the target from the list.",
    "targets_clear": "The target list was cleared.",
    "update_go_back_handed_over": "The app asked the helper to restore the kept version.",
    "update_handed_over": "The app handed the update to the helper.",
    "update_install_started": "Asked to download and check the update.",
    "wardrive_upload": "Asked to upload wardriving results.",
    "web_auth_fail": "The web interface refused a request.",
    "web_auth_locked": "Failed attempts locked the web sign-in.",
    "web_auth_ok": "Signed in to the web interface.",
    "web_auth_ratelimited": "Too many sign-in attempts were made in a short time.",
    "web_csrf_fail": "A request without the page's token was refused.",
    "web_password_refused": "A change of the web password was refused.",
    "web_password_reset": "The saved web password was removed.",
    "web_password_set": "The web password was set.",
    "web_settings_reset": "The settings were put back to their defaults.",
    "web_settings_saved": "The settings were saved.",
    "wordlist_byo": "A wordlist of the user's own was added.",
    "wordlist_delete": "Deleted the wordlist.",
    "wordlist_download": "Asked to download the wordlist.",
    "work_cancel": "Asked to stop the work.",
    "ws_reject_csrf": "A live connection without the page's token was refused.",
    "ws_reject_stale_gen": "A live connection from a sign-in that is no longer good was refused.",
    "ws_reject_unauth": "A live connection with no sign-in was refused.",
}


def _unique(pairs):
    entries = {}
    for action, words in pairs:
        if action in entries:
            raise ValueError(f"duplicate activity name {action!r}")
        entries[action] = words
    return entries


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _read(path: Path) -> dict[str, str]:
    if not re.fullmatch(r"[a-z0-9_-]+\.json", path.name) or is_device_name(path.name):
        raise ValueError(f"{path}: expected a module name using a-z, 0-9, _ or - and .json")
    before = path.lstat()
    if _linked(before) or not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise ValueError(f"{path}: expected a regular file without links")
    try:
        with open(path, encoding="utf-8", opener=_open_without_following_links) as source:
            opened = os.fstat(source.fileno())
            if _linked(opened) or not os.path.samestat(before, opened):
                raise ValueError("file changed while opening")
            entries = json.load(source, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{path}: {error}") from error
    if not isinstance(entries, dict):
        raise ValueError(f"{path}: expected an object of activity names and sentences")
    for action, words in entries.items():
        if not re.fullmatch(r"[a-z0-9_]+", action):
            raise ValueError(f"{path}: invalid activity name {action!r}")
        if not isinstance(words, str) or not words.strip():
            raise ValueError(f"{path}: expected a sentence for {action!r}")
    return entries


def load(folder: Path) -> dict[str, str]:
    """Merge the card and all module descriptions once per app, rejecting any overlap."""
    words = CARD_WORDS.copy()
    try:
        info = folder.lstat()
    except FileNotFoundError:
        return words
    if _linked(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"{folder}: expected a directory without links")
    origins = dict.fromkeys(words, "activity_log.js WORDS")
    for path in sorted(folder.iterdir()):
        for action, sentence in _read(path).items():
            if action in origins:
                raise ValueError(f"Activity {action!r} in both {origins[action]} and {path}")
            words[action] = sentence
            origins[action] = path.name
    return words
