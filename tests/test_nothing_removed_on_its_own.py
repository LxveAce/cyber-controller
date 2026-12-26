"""The app must never discard a user's saved data on its own. Each removal needs a reason in
REMOVALS or tests/removal_reasons/*.json. Obsolete entries fail too.

Name the JSON file after the module, for example tests/removal_reasons/serial_trace.json.
Use the source path, then the qualified name (or <module> for top-level code).

    {"src/core/toolkit/serial_trace.py": {"_inert.flush_control": {
        "reason": "WORKING_STATE", "counts": {"del a slice": 1},
        "why": "The parser discards bytes it has already consumed."
    }}}

Choose a reason from REASONS. Give a positive integer for each kind of removal and
explain why in one sentence. Only A_LIVE_LIST also needs "count", the name of the
counter reported as "dropped". List each place once across all files and REMOVALS.

The scan covers file removal and replacement, bounded collections, log rotation and pruning
outside Qt, Tk and the terminal. It misses individual
mapping deletions, clear() and writes that overwrite files in place. The syntax alone cannot
distinguish bookkeeping from user data in those cases.
"""
from __future__ import annotations

import ast
import json
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import pytest

ROOT = Path(__file__).resolve().parent.parent
#: The trees that are not read.
NOT_READ = ("src/ui/qt/", "src/ui/tk/", "src/ui/tui/")

#: A person deletes it, by a route or by a wipe they armed.
A_PERSONS_ACT = "A_PERSONS_ACT"
#: The app's own temp, staging, part, marker or scratch file, or what a failed piece of work left.
NEVER_FINISHED = "NEVER_FINISHED"
#: A figure that fades by design and is no record a person made.
WORKING_STATE = "WORKING_STATE"
#: Not a person's data at all.
NOT_DATA = "NOT_DATA"
#: A view of what is around now, which the world outside fills. It keeps the newest, counts what
#: went since it was last cleared, and gives that count as ``dropped``.
A_LIVE_LIST = "A_LIVE_LIST"
#: A file or a folder is moved into its place: a whole new copy over the older copy of the same
#: thing, or anything to a name no file has, so nothing a person kept is lost. What goes with it
#: is the temp or staging copy of a write that failed, and the older copy once the new one stands.
WRITES_ITS_NEW_COPY = "WRITES_ITS_NEW_COPY"
REASONS = (A_PERSONS_ACT, NEVER_FINISHED, WORKING_STATE, NOT_DATA, A_LIVE_LIST,
           WRITES_ITS_NEW_COPY)

#: What a removal that nobody has listed is asked.
QUESTION = "Is this a person's data? If it is, the app may not remove it on its own."


class Removal(NamedTuple):
    """Count removals by kind at one site. For live lists, count names the field that reports
    dropped entries.
    """

    reason: str
    kinds: dict
    why: str
    count: str = ""
    origin: str = "REMOVALS"


REMOVALS = {
    "src/core/crack_pipeline.py": {
        "_aircrack_exhausted": Removal(NOT_DATA, {"a slice kept": 1},
                                       "The tool's text lines after its network choice, "
                                       "used to check whether it tried the wordlist."),
        "crack_file": Removal(NEVER_FINISHED, {"rmtree": 1},
                              "The scratch folder of a converted hash file, removed once the "
                              "tool tree is seen gone."),
    },
    "src/config/settings.py": {
        "_set_aside": Removal(WRITES_ITS_NEW_COPY, {"rename": 1},
                              "Settings that cannot be read, moved to a name no file has and "
                              "kept."),
        "_save_settings_unlocked": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 1, "replace": 1},
                                           "The settings, a whole new copy moved over them. "
                                           "Its temp file goes when it was not written."),
    },
    "src/core/action_resolver.py": {
        "AskedWords.ask": Removal(WORKING_STATE, {"popitem(last=False)": 1},
                                  "The words of the newest questions the app asked. A yes to "
                                  "an older one is asked again."),
    },
    "src/core/antenna_calc.py": {
        "normalize_freq": Removal(NOT_DATA, {"a slice kept": 1},
                                  "The unit is cut off a frequency typed as text."),
    },
    "src/core/backends/adb_backend.py": {
        "install_rayhunter": Removal(NEVER_FINISHED, {"rmtree": 1},
                                     "The folder an earlier or cut-off extract left, emptied "
                                     "before the checked archive is unpacked into it."),
        "_push_text": Removal(NEVER_FINISHED, {"unlink": 1},
                              "The config or init file, written to a file of its own in temp "
                              "to be pushed and removed when the push ends."),
        "_write_active_pointer": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 1, "replace": 1},
                                         "The pointer to the installer in use, a whole new copy "
                                         "moved over it. Its temp file goes when it was not "
                                         "written."),
        "provision_installer": Removal(NOT_DATA, {"rmtree": 2},
                                       "A staging folder that was not promoted, and the older "
                                       "unpacked installers once a newer one is in place. The "
                                       "archives stay kept in the downloads."),
        "_atomic_promote": Removal(WRITES_ITS_NEW_COPY, {"replace": 3, "rmtree": 1},
                                   "The unpacked installer, moved aside for a new one checked "
                                   "in staging and removed once that one is in its place, or "
                                   "moved back."),
    },
    "src/core/backends/sd_backend.py": {
        "_publish": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                            "A downloaded or unpacked image written whole beside the cached one "
                            "of its name and moved over it. The part file goes when the "
                            "download or unpacking failed or came short."),
        "decompress": Removal(WRITES_ITS_NEW_COPY, {"unlink": 1},
                              "The note naming the archive an unpacked image came from, taken "
                              "away before that image is unpacked again."),
    },
    "src/core/backup.py": {
        "let_go": Removal(NEVER_FINISHED, {"os.remove": 1},
                          "What a backup that failed left under the name held for it."),
    },
    "src/core/ble_analyzer.py": {
        "BleAnalyzerModel.observe": Removal(WORKING_STATE, {"del a slice": 1},
                                            "The oldest signal samples of a device past the "
                                            "graph's length."),
        "BleAnalyzerModel._evict_stalest": Removal(WORKING_STATE, {"evict": 1},
                                                   "The device heard longest ago in a view the "
                                                   "Qt tab alone builds."),
        "BleAnalyzerModel.prune": Removal(WORKING_STATE, {"prune": 1},
                                          "Devices not heard for a while, in the same view."),
    },
    "src/core/ble_journal.py": {
        "BleJournal._run_writer": Removal(WORKING_STATE, {"pop(0)": 1},
                                          "The next row taken off the queue to be written. "
                                          "Nothing is lost."),
        "BleJournal.delete_segment": Removal(A_PERSONS_ACT, {"os.remove": 1},
                                             "One segment a person names, never the one being "
                                             "written. Nothing calls it yet."),
    },
    "src/core/ble_numbers.py": {
        "normalize_uuid": Removal(NOT_DATA, {"a slice kept": 1},
                                  "The 16-bit part of a UUID read off its text."),
    },
    "src/core/capture_store.py": {
        "CaptureStore._set_aside": Removal(WRITES_ITS_NEW_COPY, {"rename": 1},
                                           "A capture file that cannot be read, moved to a name "
                                           "no file has and kept."),
        "CaptureStore.save": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 1, "replace": 1},
                                     "The capture list, a whole new copy moved over it. Its "
                                     "temp file goes when the save failed."),
    },
    "src/core/cross_comm.py": {
        "TargetPool.add": Removal(A_LIVE_LIST, {"popitem(last=False)": 1},
                                  "The target seen longest ago goes for a new one at the limit.",
                                  "_dropped"),
        "_Newest.keep": Removal(A_LIVE_LIST, {"popleft": 1},
                                "The event seen longest ago of its kind goes for a new one at the "
                                "limit.", "dropped"),
    },
    "src/core/cyd_detect.py": {
        "_flash_probe": Removal(NOT_DATA, {"a slice kept": 1},
                                "The end of a tool's output, said in an error."),
    },
    "src/core/defender.py": {
        "add_exclusion_elevated": Removal(NEVER_FINISHED, {"os.remove": 1},
                                          "The temp script handed to PowerShell."),
    },
    "src/core/diagnostics.py": {
        "RingLogHandler.__init__": Removal(WORKING_STATE, {"maxlen": 1},
                                           "The last lines of the log in memory, for a report."),
        "RingLogHandler.terminal_line": Removal(
            WORKING_STATE, {"popleft": 1},
            "The bounded in-memory terminal tail for a report keeps its newest reader lines."),
    },
    "src/core/downloads.py": {
        "_replace": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                             "The cache's one replace call moves verified old bytes to recovery, "
                             "restores them, or installs whole new bytes and their record."),
        "_Pace.took": Removal(WORKING_STATE, {"popleft": 1},
                              "The count of what came in a second that is more than a minute "
                              "past, in the figure that ends a download that has slowed to "
                              "almost nothing."),
        "_remove_empty_recovery_dir": Removal(
            NOT_DATA, {"rmdir": 1}, "The internal recovery folder only while it is empty, "
            "including after a move into it failed."),
        "_reconcile": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 1},
                              "A recovery copy goes only when the installed file matches its "
                              "record, or replaces unverified bytes after matching the older "
                              "record."),
        "_remove_what_an_interrupted_download_left": Removal(
            NEVER_FINISHED, {"os.remove": 1},
            "A download's part file that has not changed for more than an hour."),
        "keep": Removal(NEVER_FINISHED, {"os.remove": 1},
                        "What a download that was refused or failed left, and its record."),
        "_put_in_place": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 2},
                                 "The old file moves into recovery before a new file and its "
                                 "record take the name. A failed install puts the old file "
                                 "back; a completed install removes the saved copy, and an "
                                 "unverified new file with no older one is removed."),
    },
    "src/core/drone_watch.py": {
        "DroneWatchModel._evict_stalest": Removal(WORKING_STATE, {"evict": 1},
                                                  "The drone seen longest ago in a view nothing "
                                                  "builds."),
    },
    "src/core/esp_image_semantics.py": {
        "_parse_number": Removal(NOT_DATA, {"a slice kept": 1},
                                 "A size's K or M read off its text."),
    },
    "src/core/field/files.py": {
        "atomic_write": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                                "A complete new copy replaces the old one, or the unfinished "
                                "temp file goes if the write fails."),
        "atomic_write_private": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                                        "Only the synced owner-only copy replaces the original. "
                                        "A failed write discards its temporary file."),
        "promote": Removal(WRITES_ITS_NEW_COPY, {"rename": 1, "unlink": 1},
                           "A finished part file takes a final name no file has."),
        "remove_tree": Removal(A_PERSONS_ACT, {"rmtree": 1},
                               "A folder the person asked to remove."),
        "remove_file": Removal(A_PERSONS_ACT, {"unlink": 1},
                               "A file the person asked to remove."),
        "LiveRing.add": Removal(A_LIVE_LIST, {"popleft": 1},
                                "The oldest live item makes room for the next one.", "dropped"),
        "BoundedTable.put": Removal(A_LIVE_LIST, {"popitem(last=False)": 1},
                                    "The lowest ranked live row makes room for a new key.",
                                    "retired"),
        "LineBuffer.feed": Removal(NOT_DATA, {"del a slice": 1},
                                   "Bytes of a line already handed on or counted as too long."),
    },
    "src/core/firmware_artifact.py": {
        "_copy_verified_file": Removal(NOT_DATA, {"a slice kept": 1},
                                       "The bytes of a copy that are still to be written."),
        "_publish_no_replace": Removal(WRITES_ITS_NEW_COPY, {"rename": 1},
                                       "A checked import, moved to the name of its identity, "
                                       "which no folder has. One that has it is refused."),
        "ArtifactStore.import_set": Removal(NEVER_FINISHED, {"rmtree": 1},
                                            "The staging folder of an import not published."),
    },
    "src/core/firmware_files.py": {
        "_stem": Removal(NOT_DATA, {"a slice kept": 1}, "The .bin cut off a file's name."),
        "_remove_what_an_interrupted_arrival_left": Removal(
            NEVER_FINISHED, {"os.remove": 1},
            "A file still arriving that has not changed for more than an hour."),
        "take": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 1, "replace": 1},
                        "A file that arrived whole, moved onto a name held for it that no file "
                        "has. What a file that did not arrive whole left goes."),
    },
    "src/core/map_trails.py": {
        "save": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 1, "replace": 1},
                        "A trail written whole into a part file is moved onto a name held "
                        "by one save at a time. It is new, or the person said yes to replace "
                        "it. What a failed save left goes."),
    },
    "src/core/flash_core.py": {
        "flash_suicide": Removal(NEVER_FINISHED, {"rmtree": 1},
                                 "The staging folder of one flash."),
    },
    "src/core/flash_engine.py": {
        "_discard_backup_stage": Removal(NEVER_FINISHED, {"os.remove": 1},
                                         "The private image and sidecar of a read that failed."),
        "_publish_backup_pair": Removal(WRITES_ITS_NEW_COPY,
                                        {"os.remove": 1, "replace": 2},
                                        "A new complete image and sidecar take the chosen names; "
                                        "the prior pair is moved aside and removed after both "
                                        "new files arrive, or restored after a failed move."),
        "_remove_what_flashes_left": Removal(NEVER_FINISHED, {"rmtree": 1},
                                             "Scratch folders of the app's names that earlier "
                                             "flashes left, more than a day old."),
        "_in_a_scratch_folder": Removal(NEVER_FINISHED, {"rmtree": 1},
                                        "The scratch folder of one flash, when it ends."),
    },
    "src/core/flock.py": {
        "FlockSession.checkpoint": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                                           "The cameras of a drive, a whole new copy moved over "
                                           "the last checkpoint. Its temp file goes when the "
                                           "write failed."),
    },
    "src/core/flock_osm.py": {
        "fetch_alpr_geojson": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                                      "The cached answer for the cameras of an area, a newer "
                                      "whole copy moved over it."),
    },
    "src/core/handshake.py": {
        "_probe_meshtastic_stream.put": Removal(NOT_DATA, {"del a slice": 1},
                                                "What a node sent before a probe asked it."),
        "_probe_meshtastic_stream": Removal(NOT_DATA, {"del a slice": 1},
                                            "What arrived when the probe could not ask."),
    },
    "src/core/incident_import.py": {
        "import_incidents": Removal(NOT_DATA, {"a slice kept": 2},
                                    "The lines of a file read in memory. Past the limit the "
                                    "report says it was cut, and the file is not touched."),
    },
    "src/core/install.py": {
        "_make_mark": Removal(NEVER_FINISHED, {"unlink": 1},
                              "The app's mark in a folder chosen for its data, made a moment "
                              "before and not written to its end."),
        "backup_config_dir": Removal(WRITES_ITS_NEW_COPY, {"move": 1},
                                     "The app's folder, moved to a name no folder has and kept, "
                                     "when a person starts afresh in the Qt window."),
    },
    "src/core/kept_files.py": {
        "remove_file": Removal(A_PERSONS_ACT, {"os.remove": 1},
                               "The delete of a backup, a firmware file, a download, a log "
                               "file or a wordlist, each by its route."),
        "_remove_old_markers": Removal(NEVER_FINISHED, {"os.remove": 1},
                                       "Markers more than a day old whose holder has ended."),
        "Kept.take_name": Removal(NEVER_FINISHED, {"os.remove": 1},
                                  "Its own marker, for a name another file has."),
        "Kept.let_go": Removal(NEVER_FINISHED, {"os.remove": 1}, "The marker of a held name."),
        "Kept.delete": Removal(A_PERSONS_ACT, {"os.remove": 1},
                               "The files beside one a person deletes by its route."),
    },
    "src/core/log_files.py": {
        "KeptLogHandler._set_aside": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 1, "replace": 1},
                                             "The log, moved to the next number over the empty "
                                             "file that held that name for it. The empty file "
                                             "goes when the system refuses the move."),
    },
    "src/core/macro_catalog.py": {
        "_atomic_write": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                                 "A file of the macros, a whole new copy moved over it. Its temp "
                                 "file goes when the write failed."),
        "MacroCatalog._remove": Removal(A_PERSONS_ACT, {"unlink": 1},
                                        "A macro a person deletes, or its old file when they "
                                        "rename it."),
    },
    "src/core/macro_recorder.py": {
        "MacroRecorder.delete_macro": Removal(A_PERSONS_ACT, {"unlink": 1},
                                              "A recorded macro a person deletes in the Qt "
                                              "tab."),
    },
    "src/core/map_tiles.py": {
        "TileCache.store": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                                   "A map tile, a newer whole copy moved over the cached one."),
    },
    "src/core/mesh_messages.py": {
        "MeshMessages._keep": Removal(A_LIVE_LIST, {"pop(0)": 1},
                                      "The oldest message of a port's list goes for a new one "
                                      "at the limit.", "dropped"),
    },
    "src/core/native_crack.py": {
        "_iter_wordlist_lines": Removal(NOT_DATA, {"a slice kept": 1},
                                        "A run with no line end longer than any key, in memory. "
                                        "The wordlist is not touched."),
    },
    "src/core/node_provision.py": {
        "_acquire_file_lock": Removal(NEVER_FINISHED, {"rename": 2, "unlink": 1},
                                      "A lock file a holder that was stopped left, moved to a "
                                      "name of its own and removed, or moved back when it was "
                                      "another's."),
        "_release_file_lock": Removal(NEVER_FINISHED, {"unlink": 1}, "Its own lock file."),
    },
    "src/core/os_work.py": {
        "OSWorkService._write": Removal(WORKING_STATE, {"unlink": 1},
                                         "The app's note of a write in progress, removed when "
                                         "that write ends."),
    },
    "src/core/qflipper_tool.py": {
        "provision_qflipper": Removal(NEVER_FINISHED, {"rmtree": 1},
                                      "The staging folder of an install not promoted."),
        "_atomic_promote": Removal(WRITES_ITS_NEW_COPY, {"replace": 3, "rmtree": 1},
                                   "The install of qFlipper, moved aside for a new one checked "
                                   "in staging and removed once that one is in its place, or "
                                   "moved back."),
        "_rm": Removal(NEVER_FINISHED, {"os.remove": 1},
                       "The archive of qFlipper, downloaded beside its install, once it is "
                       "unpacked or the install stopped."),
    },
    "src/core/rayhunter_monitor.py": {
        "parse_analysis_report": Removal(NOT_DATA, {"a slice kept": 1},
                                         "A report read in memory, past its limit, said as cut."),
    },
    "src/core/recon/radio_model.py": {
        "SurveyLog.take": Removal(A_LIVE_LIST, {"popitem(last=False)": 1},
                                  "The sighting seen longest ago leaves the bounded survey "
                                  "when a new one arrives.", "_dropped"),
    },
    "src/core/recon/nmap_command.py": {
        "parse_command": Removal(NOT_DATA, {"pop(0)": 1}, "The word nmap at a command's start."),
    },
    "src/core/recon/scan_store.py": {
        "_atomic_write": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                                 "A file of a scan, a whole new copy moved over it. Its temp "
                                 "file goes when the write failed."),
        "ScanStore._create": Removal(WRITES_ITS_NEW_COPY, {"rename": 1, "rmtree": 1},
                                     "A scan's staging folder, moved to the scan's name, which "
                                     "no folder has, or removed when the scan was not made."),
        "ScanStore.delete": Removal(A_PERSONS_ACT, {"rmtree": 1},
                                    "A scan a person deletes by its route, or the folder of one "
                                    "the service just made and could not start."),
    },
    "src/core/relaunch_args.py": {
        "_quiet_remove": Removal(NEVER_FINISHED, {"os.remove": 1},
                                 "The relaunch's own file, when it could not be written or read."),
        "_delete_or_raise": Removal(NEVER_FINISHED, {"os.remove": 1},
                                    "The relaunch's own file, once its arguments are read."),
    },
    "src/core/releases.py": {
        "_keep": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 1, "replace": 1},
                         "GitHub's answer for a release, a newer whole copy moved over the one "
                         "kept. Its part file goes when it could not be kept."),
    },
    "src/core/self_update.py": {
        "_apply_unix": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                               "The app's own program, replaced by the checked update a person "
                               "chose."),
        "stage": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                               "A checked update, moved over the staged copy an earlier attempt "
                               "left."),
        "keep_running_program": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                                        "A checked copy of the running program, moved over the "
                                        "one an earlier attempt set aside. The swap helper "
                                        "moves it over the copy kept before only once the "
                                        "program has been replaced, so a kept copy is replaced "
                                        "only as part of an update, or a going back, that a "
                                        "person started."),
        "_quiet_remove": Removal(NEVER_FINISHED, {"os.remove": 1},
                                 "An update's own part file, swap script or relaunch file, "
                                 "or the copy of the running program it set aside, when the "
                                 "update stopped, and the notice of a failed update a person "
                                 "dismisses."),
    },
    "src/core/sensing_model.py": {
        "SensingModel.observe": Removal(WORKING_STATE, {"del a slice": 1},
                                        "The oldest motion readings of a node past the graph's "
                                        "length."),
        "SensingModel.not_taken_from": Removal(WORKING_STATE, {"popitem(last=False)": 1},
                                               "The app's own note of a presence reading it did "
                                               "not take, one for each of the newest 16 ports. "
                                               "The note of the port heard from longest ago "
                                               "goes, and is counted."),
        "SensingModel._evict_stalest": Removal(WORKING_STATE, {"evict": 1},
                                               "The node heard longest ago in a rollup."),
    },
    "src/core/session_activity.py": {
        "SessionActivityStore._record_return": Removal(WORKING_STATE, {"a slice kept": 1},
                                                       "The newest returns of this run's "
                                                       "writes, with a count of the rest."),
    },
    "src/core/tail_detect.py": {
        "PersistenceTracker.prune": Removal(WORKING_STATE, {"prune": 1},
                                            "Sightings older than the windows tail detection "
                                            "looks at."),
    },
    "src/core/target_ingest.py": {
        "TargetIngestor.__init__": Removal(A_LIVE_LIST, {"maxlen": 1},
                                           "The oldest BLE report goes for a new one at the "
                                           "limit.", "_ble_dropped"),
    },
    "src/core/tool_bundle.py": {
        "_extract_verified": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                                     "Each file of a tool's pack, written beside its name in a "
                                     "new staging folder and moved onto it."),
        "_extract_pack_transaction": Removal(WRITES_ITS_NEW_COPY, {"replace": 3, "rmtree": 2},
                                             "A tool's install, moved aside for a new one "
                                             "checked in staging and removed once that one is "
                                             "in its place, or moved back. The staging goes "
                                             "when the install stops."),
    },
    "src/core/tool_installer.py": {
        "_install_tool_download": Removal(WRITES_ITS_NEW_COPY, {"replace": 3, "rmtree": 2},
                                          "A tool's install, moved aside for a new one checked "
                                          "in staging and removed once that one is in its "
                                          "place, or moved back. The staging goes when the "
                                          "install stops."),
    },
    "src/core/tool_jobs.py": {
        "_Job": Removal(WORKING_STATE, {"maxlen": 1}, "The last lines of a job's log."),
        "JobRegistry.start": Removal(WORKING_STATE, {"maxlen": 1},
                                     "The last lines of a job's log."),
    },
    "src/core/wardrive.py": {
        "scan_row": Removal(NOT_DATA, {"a slice kept": 1},
                            "The two bytes a board prints after a name."),
        "_atomic_write_text": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                                      "An export, a whole copy moved onto the path a person "
                                      "chose. Its part file goes when the write failed."),
    },
    "src/core/wardrive_import.py": {
        "iter_wigle_rows": Removal(NOT_DATA, {"a slice kept": 1},
                                   "The byte order mark at a file's start."),
    },
    "src/core/wifi_analyzer.py": {
        "WifiAnalyzerModel._evict_stalest": Removal(WORKING_STATE, {"evict": 1},
                                                    "The access point heard longest ago in a "
                                                    "view the Qt tab alone builds."),
        "WifiAnalyzerModel.prune": Removal(WORKING_STATE, {"prune": 1},
                                           "Access points not heard for a while, in the same "
                                           "view."),
    },
    "src/core/wordlist_manager.py": {
        "filename_for": Removal(NOT_DATA, {"a slice kept": 1}, "The .gz cut off a file's name."),
        "download_wordlist": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                                     "A wordlist downloaded and checked, moved over the file of "
                                     "its name: one that did not check, or one a person fetches "
                                     "again."),
        "_rm": Removal(NEVER_FINISHED, {"os.remove": 1},
                       "The part files of a download that failed or did not check."),
    },
    "src/protocols/bruce.py": {
        "BruceProtocol.note_command": Removal(WORKING_STATE, {"a slice kept": 1},
                                              "The newest commands written, to know their "
                                              "echo."),
    },
    "src/protocols/ghost_esp.py": {
        "GhostESPProtocol.note_command": Removal(WORKING_STATE, {"a slice kept": 1},
                                                 "The newest commands written, to know their "
                                                 "echo."),
        "GhostESPProtocol._take": Removal(NOT_DATA, {"a slice kept": 1},
                                          "The fields of a record still to come."),
    },
    "src/protocols/marauder.py": {
        "MarauderProtocol.note_command": Removal(WORKING_STATE, {"a slice kept": 1},
                                                 "The newest commands written, to know their "
                                                 "echo."),
        "MarauderProtocol._echoed": Removal(WORKING_STATE, {"a slice kept": 1},
                                            "A command whose echo came, and older ones never "
                                            "echoed."),
    },
    "src/protocols/meshtastic_stream.py": {
        "MeshtasticBackend._pump": Removal(WORKING_STATE, {"popleft": 3},
                                           "The next payload, the next bytes read and the next "
                                           "event, each taken off its queue in turn to be "
                                           "handled. Nothing is lost."),
        "MeshtasticBackend._on_skipped_bytes": Removal(NOT_DATA, {"del a slice": 1},
                                                       "A line of a node's text, taken off the "
                                                       "buffer to be handed on."),
    },
    "src/protocols/stream_framer.py": {
        "StreamFramer._extract_one": Removal(NOT_DATA, {"del a slice": 4},
                                             "Bytes taken off the front of the buffer, as a "
                                             "frame or as text handed on."),
    },
    "src/security/audit_trail.py": {
        "_atomic_write_bytes": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 2},
                                       "A file of the log, a whole new copy moved over it. Its "
                                       "temp copy goes when the write failed, and so do copies "
                                       "earlier writes left, whose records the file still "
                                       "holds."),
        "AuditTrail._room": Removal(WRITES_ITS_NEW_COPY, {"replace": 2},
                                    "Each file of the log moved one place along, up to the "
                                    "lowest place no file has, or moved back."),
        "AuditTrail._drop_count": Removal(NEVER_FINISHED, {"unlink": 1},
                                          "The file of the count of unwritten records, once its "
                                          "record stands in the log, or by a clear."),
        "AuditTrail._write": Removal(NOT_DATA, {"a slice kept": 1},
                                     "The bytes of a record still to be written."),
        "AuditTrail.delete_oldest": Removal(A_PERSONS_ACT, {"unlink": 1},
                                            "The oldest older file, which a person deletes by "
                                            "its route."),
        "AuditTrail.clear": Removal(A_PERSONS_ACT, {"unlink": 1}, "A clear a person asks for."),
    },
    "src/security/duress_wipe.py": {
        "_remove_container": Removal(A_PERSONS_ACT, {"rmtree": 1},
                                     "The wipe a person armed, or its reset."),
    },
    "src/security/encrypted_storage.py": {
        "SecureStorage.save": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                                      "The encrypted store, a whole new copy moved over it."),
        "SecureStorage._stage": Removal(NEVER_FINISHED, {"unlink": 1},
                                        "The temp file of a staged write."),
        "SecureStorage._publish_bounded": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                                                  "An entry of the encrypted store, a newer "
                                                  "revision moved over the one it was checked "
                                                  "against."),
    },
    "src/security/physical_key.py": {
        "save_config": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                               "The gate file, a whole new copy moved over it. Its temp file "
                               "goes when the write failed."),
        "_secure_delete": Removal(A_PERSONS_ACT, {"a slice kept": 1, "os.remove": 1, "unlink": 1},
                                  "A macro a person deletes, or a file of the wipe they "
                                  "armed."),
        "clear_wiped": Removal(A_PERSONS_ACT, {"unlink": 1},
                               "The mark of a wipe, when a person resets the wiped copy."),
        "stage_key_file": Removal(NEVER_FINISHED, {"unlink": 2},
                                  "A staged key that an attempt cut short left, or that does "
                                  "not read back."),
        "commit_key_file": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                                   "The staged key moved over the key file, when a person "
                                   "changes the gate's key or that change is finished."),
        "discard_key_file": Removal(NEVER_FINISHED, {"unlink": 1},
                                    "A staged key that was not taken."),
        "rebuild_config": Removal(A_PERSONS_ACT, {"replace": 1},
                                  "A rebuild of the gate a person asks for keeps the gate file it "
                                  "replaces as .damaged, in the place of one an earlier rebuild "
                                  "kept."),
    },
    "src/security/vault.py": {
        "_atomic_write": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                                 "A file of the vault, a whole new copy moved over it. Its temp "
                                 "file goes when the write failed."),
        "_drop_candidate": Removal(NEVER_FINISHED, {"unlink": 1},
                                   "A header for the joint slot written beside the vault's "
                                   "header and never put in its place, left by a change-over "
                                   "that failed or ended. The header in use is not touched."),
        "_replace_header": Removal(WRITES_ITS_NEW_COPY, {"replace": 1},
                                   "The vault's header, a whole new copy written beside it, read "
                                   "back and opened, moved over it."),
    },
    "src/security/web_auth.py": {
        "_write_record": Removal(WRITES_ITS_NEW_COPY, {"os.remove": 1, "replace": 1},
                                 "The saved web password, a whole new copy moved over it. Its "
                                 "temp file goes when the write failed."),
        "_unlink_web_auth_file": Removal(A_PERSONS_ACT, {"unlink": 1},
                                         "The saved web password a person clears."),
    },
    "src/security/web_lockout.py": {
        "_write": Removal(WRITES_ITS_NEW_COPY, {"replace": 1, "unlink": 1},
                          "The count of refused sign-ins, a whole new copy moved over it. Its "
                          "temp file goes when the write failed."),
        "record_success": Removal(WORKING_STATE, {"a slice kept": 1},
                                  "The sign-in count keeps the last sixteen addresses that "
                                  "signed in, and the oldest drops off as a new one signs in."),
    },
    "src/ui/packaged_smoke.py": {
        "_emit": Removal(NOT_DATA, {"a slice kept": 1},
                         "The bytes of a line still to be written."),
    },
    "src/ui/web/app.py": {
        "create_app.api_crack_job_status": Removal(NOT_DATA, {"a slice kept": 1},
                                                   "The last lines of a job's log in one "
                                                   "answer. The job keeps its own."),
        "create_app.api_crack_run._remove_hash_file": Removal(NEVER_FINISHED, {"rmtree": 1},
                                                              "The scratch folder of one "
                                                              "crack's hash line, removed "
                                                              "only when its tool tree was "
                                                              "seen gone."),
    },
    "src/ui/web/diagnostics_api.py": {
        "_Held.put": Removal(WORKING_STATE, {"popitem(last=False)": 1},
                             "The newest reports, held to be saved after the page was given "
                             "each whole. One that went says to make it again."),
    },
}

#: The handlers of ``logging`` that delete the oldest file of a log when it rolls over.
HANDLERS = ("RotatingFileHandler", "TimedRotatingFileHandler")
#: What moves a file or a folder, by the module it is called on. A move takes the place of
#: whatever has the name it is moved to.
MOVES = {"os": ("replace", "rename", "renames"), "shutil": ("move",)}


def _is_false(node) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _is_zero(node) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) is int and node.value == 0


def _is_a_slice(node) -> bool:
    return isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice)


def _keeps_a_part(target, value) -> bool:
    """True when *value* keeps a part of what it is assigned to (``rows = rows[-500:]``,
    ``self.rows = (self.rows + [row])[:500]``), or keeps the end of anything (``[-500:]``)."""
    if not _is_a_slice(value):
        return False
    if _is_a_slice(target):
        target = target.value
    named = ast.unparse(target)
    if any(ast.unparse(node) == named for node in ast.walk(value.value)
           if isinstance(node, (ast.Name, ast.Attribute, ast.Subscript))):
        return True
    cut = value.slice
    return cut.upper is None and cut.step is None and (
        isinstance(cut.lower, ast.UnaryOp) and isinstance(cut.lower.op, ast.USub))


def _kinds_of_a_call(call: ast.Call):
    called = call.func
    if isinstance(called, ast.Name):
        if called.id == "deque" and len(call.args) > 1:
            yield "maxlen"
        return
    if not isinstance(called, ast.Attribute):
        return
    name, of = called.attr, called.value
    if isinstance(of, ast.Name) and name in MOVES.get(of.id, ()):
        yield name
    elif name in ("replace", "rename") and len(call.args) == 1 and not call.keywords:
        yield name  # str.replace requires two arguments.
    elif name == "remove" and isinstance(of, ast.Name) and of.id == "os":
        yield "os.remove"
    elif name in ("unlink", "rmtree", "rmdir", "removedirs", "truncate"):
        yield name
    elif name == "popitem" and (any(_is_false(arg) for arg in call.args[:1]) or any(
            word.arg == "last" and _is_false(word.value) for word in call.keywords)):
        yield "popitem(last=False)"
    elif name == "pop" and call.args and _is_zero(call.args[0]):
        yield "pop(0)"
    elif name == "popleft":
        yield name
    elif name == "deque" and len(call.args) > 1:
        yield "maxlen"


def _kinds_of(node):
    """The ways one node removes or drops something, by the names ``REMOVALS`` uses."""
    if isinstance(node, ast.Call):
        yield from _kinds_of_a_call(node)
        if any(word.arg == "maxlen" for word in node.keywords):
            yield "maxlen"
    elif isinstance(node, ast.Name) and node.id in HANDLERS:
        yield node.id
    elif isinstance(node, ast.Attribute) and node.attr in HANDLERS:
        yield node.attr
    elif isinstance(node, ast.Assign) and len(node.targets) == 1:
        if _keeps_a_part(node.targets[0], node.value):
            yield "a slice kept"
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        if _keeps_a_part(node.target, node.value):
            yield "a slice kept"
    elif isinstance(node, ast.Delete):
        yield from ("del a slice" for target in node.targets if _is_a_slice(target))
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield from (word for word in ("prune", "evict") if word in node.name.lower())


def removals_in_source(source: str) -> dict[str, Counter]:
    """Count removals by qualified name or <module> for top-level code. A function named prune or
    evict counts as a removal itself.
    """
    found: dict[str, Counter] = {}

    def walk(node, place: str):
        for child in ast.iter_child_nodes(node):
            inside = place
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inside = child.name if place == "<module>" else f"{place}.{child.name}"
            for kind in _kinds_of(child):
                found.setdefault(inside, Counter())[kind] += 1
            walk(child, inside)

    walk(ast.parse(source), "<module>")
    return found


def removals_under(root: Path) -> dict[str, dict[str, Counter]]:
    """Group removals by relative source path and qualified name."""
    found = {}
    for path in sorted((root / "src").rglob("*.py")):
        file = path.relative_to(root).as_posix()
        if not file.startswith(NOT_READ):
            in_file = removals_in_source(path.read_text(encoding="utf-8"))
            if in_file:
                found[file] = in_file
    return found


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _check_entry(file, place, entry: Removal):
    where = f"{entry.origin}, {file}, in {place}"
    assert entry.reason in REASONS, f"{where}: unknown reason {entry.reason!r}"
    assert isinstance(entry.why, str) and entry.why.endswith(".") and len(entry.why.split()) > 2, (
        f"{where}: explain why in one sentence")
    assert isinstance(entry.kinds, dict) and entry.kinds and all(
        type(n) is int and n > 0 for n in entry.kinds.values()), (
        f"{where}: counts must be positive integers")
    assert isinstance(entry.count, str) and bool(entry.count) == (entry.reason == A_LIVE_LIST), (
        f"{where}: a live list names its count, and nothing else does")


def _load_removals(folder: Path, table: dict) -> dict:
    listed = {file: places.copy() for file, places in table.items()}
    for path in sorted(folder.glob("*.json")):
        try:
            files = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
        except ValueError as error:
            raise AssertionError(f"{path}: {error}") from error
        assert isinstance(files, dict) and files, f"{path}: expected source paths"
        for file, places in files.items():
            assert isinstance(places, dict) and places, f"{path}: expected places for {file}"
            entries = listed.setdefault(file, {})
            for place, data in places.items():
                where = f"{path}, {file}, in {place}"
                assert place not in entries, f"{where}: also listed in {entries[place].origin}"
                assert isinstance(data, dict), f"{where}: expected a removal"
                keys = {"reason", "counts", "why"}
                if data.get("reason") == A_LIVE_LIST:
                    keys.add("count")
                wrong_keys = data.keys() ^ keys
                assert not wrong_keys, f"{where}: missing or unknown keys {sorted(wrong_keys)}"
                entry = Removal(data["reason"], data["counts"], data["why"],
                                data.get("count", ""), path.name)
                _check_entry(file, place, entry)
                entries[place] = entry
    return listed


def what_is_wrong(found: dict, listed: dict) -> list[str]:
    wrong = []
    for file in sorted(set(found) | set(listed)):
        here, said = found.get(file, {}), listed.get(file, {})
        for place in sorted(set(here) | set(said)):
            kinds = dict(sorted(here.get(place, {}).items()))
            if place not in said:
                entry = {"reason": "<reason>", "counts": kinds, "why": "<one true sentence>"}
                wrong.append(f"{file}, in {place}: {kinds}. {QUESTION} "
                             f"Add tests/removal_reasons/{Path(file).stem}.json. "
                             f"Choose one of {', '.join(REASONS)} and explain why. "
                             'For A_LIVE_LIST also name the counter in "count".\n'
                             + json.dumps({file: {place: entry}}))
                continue
            origin = said[place].origin
            if not kinds:
                wrong.append(f"{file}, in {place}: listed in {origin}, and the source has no "
                             f"removal there now. Take the entry out of {origin}.")
            elif kinds != said[place].kinds:
                wrong.append(f"{file}, in {place}: the source has {kinds} where {origin} says "
                             f"{said[place].kinds}. {QUESTION} Write the counts the source has, "
                             "and a reason that holds for each.")
    return wrong


def gives_the_count(source: str, count: str, place: str = "", kind: str = "") -> bool:
    """Find a count at its removal site and a report of that count in the same class."""
    tree = ast.parse(source)
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    module = ast.Module(body=[node for node in tree.body if not isinstance(node, ast.ClassDef)],
                        type_ignores=[])
    scopes = [classes[place.split(".")[0]]] if place and "." in place and (
        place.split(".")[0] in classes) else ([module] if place else [module, *classes.values()])

    def counts(node):
        return isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add) and (
            getattr(node.target, "id", None) == count
            or getattr(node.target, "attr", None) == count)

    def reported(scope):
        for method in ast.walk(scope):
            if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)):
                continue
            aliases = {count}
            for node in ast.walk(method):
                if not isinstance(node, ast.Assign):
                    continue
                targets = node.targets[0].elts if len(node.targets) == 1 and isinstance(
                    node.targets[0], ast.Tuple) else node.targets
                values = node.value.elts if isinstance(node.value, ast.Tuple) else [node.value]
                for target, value in zip(targets, values):
                    if any(getattr(part, "id", None) == count
                           or getattr(part, "attr", None) == count
                           for part in ast.walk(value)) and isinstance(target, ast.Name):
                        aliases.add(target.id)
            for node in ast.walk(method):
                if not isinstance(node, ast.Dict):
                    continue
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value == "dropped" and any(
                            getattr(part, "id", None) in aliases or
                            getattr(part, "attr", None) == count for part in ast.walk(value)):
                        return True
        return False

    for scope in scopes:
        methods = [node for node in scope.body if isinstance(node, (ast.FunctionDef,
                                                                    ast.AsyncFunctionDef))]
        site = next((node for node in methods if node.name == place.rsplit(".", 1)[-1]), None)
        if place and site is None:
            continue
        if site is not None and kind != "maxlen":
            if not any(kind in _kinds_of(node) for node in ast.walk(site)):
                continue
            counted = any(counts(node) for node in ast.walk(site))
        elif site is not None:
            bounded = {ast.unparse(node.target if isinstance(node, ast.AnnAssign)
                                   else node.targets[0]) for node in ast.walk(site)
                       if isinstance(node, (ast.Assign, ast.AnnAssign))
                       and (isinstance(node, ast.AnnAssign) or len(node.targets) == 1)
                       and node.value is not None
                       and any(kind in _kinds_of(call) for call in ast.walk(node.value))}
            counted = any(any(counts(node) for node in ast.walk(method)) and any(
                isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "append" and ast.unparse(node.func.value) in bounded
                for node in ast.walk(method)) for method in methods)
        else:
            counted = any(counts(node) for node in ast.walk(scope))
        if counted and reported(scope):
            return True
    return False


@pytest.fixture(scope="module")
def inventory():
    return removals_under(ROOT), _load_removals(ROOT / "tests/removal_reasons", REMOVALS)


def test_every_way_the_app_removes_or_drops_is_listed_with_its_reason(inventory):
    wrong = what_is_wrong(*inventory)

    assert not wrong, "\n".join(wrong)


def test_each_entry_has_one_of_the_reasons_and_a_sentence():
    for file, places in REMOVALS.items():
        for place, entry in places.items():
            _check_entry(file, place, entry)


def _check_live_lists(root, found, listed):
    for file, places in listed.items():
        for place, entry in places.items():
            if entry.reason != A_LIVE_LIST:
                continue
            where = f"{entry.origin}, {file}, in {place}"
            assert place in found.get(file, {}), f"{where}: no removal in the scanned source"
            source = (root / file).read_text(encoding="utf-8")
            assert gives_the_count(source, entry.count, place, next(iter(entry.kinds))), (
                f"{where}: a live list must report {entry.count} as 'dropped'")


def test_a_live_list_counts_what_went_and_gives_the_count(inventory):
    """A live list may drop its oldest entries only if it counts and reports the loss."""
    _check_live_lists(ROOT, *inventory)
    original = sum(entry.reason == A_LIVE_LIST for places in REMOVALS.values()
                   for entry in places.values())
    assert original == 7, ("targets, BLE reports, Meshtastic messages, survey sightings, the "
                           "event history, field ring and field table")


def test_the_reading_finds_each_kind_by_its_place():
    found = removals_in_source(
        "import collections, logging, os, shutil\n"
        "from collections import deque\n"
        "from logging.handlers import RotatingFileHandler\n"
        "os.remove('a')\n"
        "class Store:\n"
        "    held = deque(maxlen=4)\n"
        "    def save(self, path):\n"
        "        os.unlink(path)\n"
        "        path.unlink(missing_ok=True)\n"
        "        shutil.rmtree(path)\n"
        "        os.rmdir(path)\n"
        "        path.rmdir()\n"
        "        os.removedirs(path)\n"
        "        open(path, 'r+').truncate(0)\n"
        "    async def gather(self):\n"
        "        def one():\n"
        "            self.rows.pop(0)\n"
        "        self.seen.popitem(last=False)\n"
        "        self.seen.popitem(False)\n"
        "    def _evict_oldest(self):\n"
        "        pass\n"
        "    def Prune(self):\n"
        "        pass\n"
        "async def evict_all():\n"
        "    pass\n"
        "def logs(path):\n"
        "    RotatingFileHandler(path)\n"
        "    logging.handlers.TimedRotatingFileHandler(path)\n"
        "    collections.deque([], 10)\n"
        "    deque((), 10)\n"
        "    rows = rows[-500:]\n"
        "    self.rows = self.rows[:500]\n"
        "    self.notes = (self.notes + [path])[-5:]\n"
        "    kept = (*rows, path)[-5:]\n"
        "    rows[:] = rows[1:]\n"
        "    first[0] = first[0][1:]\n"
        "    held: list = held[2:]\n"
        "    del rows[:3]\n"
        "def moves(path, rows):\n"
        "    os.replace(path, rows)\n"
        "    os.replace(src=path, dst=rows)\n"
        "    os.rename(path, rows)\n"
        "    os.renames(path, rows)\n"
        "    shutil.move(path, rows)\n"
        "    path.replace(rows)\n"
        "    path.rename(rows)\n"
        "    rows.popleft()\n")

    assert found == {
        "<module>": Counter({"os.remove": 1}),
        "Store": Counter({"maxlen": 1}),
        "Store.save": Counter({"unlink": 2, "rmtree": 1, "rmdir": 2, "removedirs": 1,
                               "truncate": 1}),
        "Store.gather.one": Counter({"pop(0)": 1}),
        "Store.gather": Counter({"popitem(last=False)": 2}),
        "Store._evict_oldest": Counter({"evict": 1}),
        "Store.Prune": Counter({"prune": 1}),
        "evict_all": Counter({"evict": 1}),
        "logs": Counter({"RotatingFileHandler": 1, "TimedRotatingFileHandler": 1, "maxlen": 2,
                         "a slice kept": 7, "del a slice": 1}),
        "moves": Counter({"replace": 3, "rename": 2, "renames": 1, "move": 1, "popleft": 1}),
    }


def test_the_reading_passes_over_what_keeps_or_removes_nothing():
    found = removals_in_source(
        '"""A docstring that says os.remove(path) and shutil.rmtree(path)."""\n'
        "import os\n"
        "def f(path, rows, seen, text):\n"
        '    """Calls os.remove(path), deque(maxlen=3) and rows = rows[-5:]."""\n'
        "    # os.remove(path); del rows[:3]; seen.popitem(last=False)\n"
        "    note = 'os.unlink(path)'\n"
        "    rows.remove(path)\n"
        "    seen.remove(path)\n"
        "    other.os.remove(path)\n"
        "    rows.pop()\n"
        "    rows.pop(1)\n"
        "    rows.pop(False)\n"
        "    rows.pop(key=0)\n"
        "    seen.popitem()\n"
        "    seen.popitem(last=True)\n"
        "    seen.popitem(True)\n"
        "    deque(rows)\n"
        "    word = text[:4]\n"
        "    stem = path[:-4]\n"
        "    tail = path[1:]\n"
        "    every = rows[-5:-1]\n"
        "    step = rows[-5::2]\n"
        "    del rows[0]\n"
        "    del seen[path]\n"
        "    x = y\n"
        "    held: list\n"
        "    text.replace('a', 'b')\n"
        "    text.replace('a', 'b', 1)\n"
        "    when.replace(tzinfo=None)\n"
        "    dataclasses.replace(path, rows=rows)\n"
        "    table.rename(path, rows)\n"
        "    other.os.replace(path, rows)\n"
        "    other.shutil.move(path, rows)\n"
        "    shutil.copy(path, rows)\n"
        "    def remove_all():\n"
        "        pass\n")

    assert found == {}


def test_the_trees_that_are_not_read(tmp_path):
    for folder in ("qt", "tk", "tui", "web"):
        (tmp_path / "src" / "ui" / folder).mkdir(parents=True)
        (tmp_path / "src" / "ui" / folder / "tab.py").write_text("import os\nos.remove('a')\n")
    (tmp_path / "src" / "ui" / "qtlike.py").write_text("import os\nos.remove('a')\n")
    (tmp_path / "src" / "ui" / "web" / "keeps.py").write_text("import os\nos.listdir('a')\n")

    assert removals_under(tmp_path) == {
        "src/ui/web/tab.py": {"<module>": Counter({"os.remove": 1})},
        "src/ui/qtlike.py": {"<module>": Counter({"os.remove": 1})},
    }


def test_a_live_list_with_no_count_is_known():
    counted = "class L:\n    def add(self):\n        self._dropped += 1\n"
    given = "class G:\n    def state(self):\n        return {'dropped': self._dropped}\n"

    assert not gives_the_count(counted + given, "_dropped")
    assert gives_the_count("held.dropped += 1\nd = {'dropped': held.dropped}\n", "dropped")
    assert gives_the_count("dropped = 0\ndropped += 1\nd = {'dropped': dropped}\n", "dropped")
    assert not gives_the_count(counted, "_dropped"), "counted and not given"
    assert not gives_the_count(given, "_dropped"), "given and never counted"
    assert not gives_the_count(counted + given, "_gone"), "another count"
    assert not gives_the_count(counted.replace("+=", "-=") + given, "_dropped")
    assert not gives_the_count(counted + given.replace("'dropped'", "'gone'"), "_dropped")


def test_a_count_in_another_method_does_not_cover_the_removal():
    source = ("class L:\n"
              "    def remove(self):\n"
              "        self.rows.pop(0)\n"
              "    def unrelated(self):\n"
              "        self._dropped += 1\n"
              "    def state(self):\n"
              "        return {'dropped': self._dropped}\n")

    assert not gives_the_count(source, "_dropped", "L.remove", "pop(0)")
    assert gives_the_count(source.replace("        self.rows.pop(0)\n",
                                         "        self.rows.pop(0)\n        self._dropped += 1\n"),
                           "_dropped", "L.remove", "pop(0)")


#: The file that is copied, and its place that removes one file.
FILE, PLACE = "src/core/backup.py", "let_go"


def _write_reason(path, place="trim", **changes):
    entry = {"reason": WORKING_STATE, "counts": {"del a slice": 1},
             "why": "Only pending bytes leave the buffer."}
    entry.update(changes)
    path.write_text(json.dumps({FILE: {place: entry}}), encoding="utf-8")


def test_a_new_module_can_use_the_suggested_json(tmp_path):
    source = "def read():\n    def trim(rows): del rows[:2]\n"
    found = {"src/reader.py": removals_in_source(source)}
    message, = what_is_wrong(found, {})
    instructions, template = message.split("\n")
    assert instructions.index("Is this a person's data?") < instructions.index(
        "tests/removal_reasons/reader.json")
    data = json.loads(template)
    entry = data["src/reader.py"]["read.trim"]
    entry["reason"] = WORKING_STATE
    entry["why"] = "The reader discards consumed bytes."
    (tmp_path / "reader.json").write_text(json.dumps(data), encoding="utf-8")
    assert what_is_wrong(found, _load_removals(tmp_path, {})) == []


def test_a_module_can_list_another_place_without_changing_the_table(tmp_path):
    assert _load_removals(tmp_path / "missing", REMOVALS) == REMOVALS
    _write_reason(tmp_path / "backup.json")
    _write_reason(tmp_path / "more.json", "flush")
    listed = _load_removals(tmp_path, REMOVALS)

    assert listed[FILE][PLACE] == REMOVALS[FILE][PLACE]
    assert "trim" not in REMOVALS[FILE]
    source = "def trim(rows): del rows[:2]\ndef flush(rows): del rows[:]"
    added = {place: listed[FILE][place] for place in ("trim", "flush")}
    assert what_is_wrong({FILE: removals_in_source(source)}, {FILE: added}) == []


@pytest.mark.parametrize("first", ["REMOVALS", "first.json"])
def test_duplicate_places_name_both_sources(tmp_path, first):
    if first != "REMOVALS":
        _write_reason(tmp_path / first, PLACE)
    _write_reason(tmp_path / "second.json", PLACE)

    with pytest.raises(AssertionError) as error:
        _load_removals(tmp_path, REMOVALS if first == "REMOVALS" else {})
    assert all(name in str(error.value) for name in (first, "second.json", FILE, PLACE))


@pytest.mark.parametrize("changes", [
    {"reason": "UNKNOWN"}, {"extra": 1}, {"why": "Too short."}, {"counts": {"unlink": True}},
    {"reason": A_LIVE_LIST}, {"count": "dropped"},
])
def test_bad_entries_name_the_file(tmp_path, changes):
    _write_reason(tmp_path / "bad.json", **changes)
    with pytest.raises(AssertionError, match=r"bad\.json"):
        _load_removals(tmp_path, {})


@pytest.mark.parametrize("text", ["{", "[]", '{"src/file.py": {}, "src/file.py": {}}'])
def test_bad_json_names_the_file(tmp_path, text):
    (tmp_path / "bad.json").write_text(text, encoding="utf-8")
    with pytest.raises(AssertionError, match=r"bad\.json"):
        _load_removals(tmp_path, {})


def test_a_module_entry_must_still_match_the_source(tmp_path):
    _write_reason(tmp_path / "backup.json")
    listed = _load_removals(tmp_path, {})
    wrong = what_is_wrong({}, listed)
    assert len(wrong) == 1
    assert "backup.json" in wrong[0] and "no removal" in wrong[0]
    wrong = what_is_wrong({FILE: {"trim": {"unlink": 1}}}, listed)
    assert len(wrong) == 1
    assert "backup.json" in wrong[0] and "unlink" in wrong[0]


def test_a_module_live_list_must_report_its_count(tmp_path):
    _write_reason(tmp_path / "backup.json", reason=A_LIVE_LIST, count="lost")
    listed = _load_removals(tmp_path, {})
    path = tmp_path / FILE
    path.parent.mkdir(parents=True)
    source = "def trim(rows, lost):\n    del rows[:1]\n    lost += 1\n"
    path.write_text(source, encoding="utf-8")
    with pytest.raises(AssertionError, match=r"backup\.json.*dropped"):
        _check_live_lists(tmp_path, removals_under(tmp_path), listed)
    path.write_text(source + '    return {"dropped": lost}\n', encoding="utf-8")
    _check_live_lists(tmp_path, removals_under(tmp_path), listed)


def _wrong_in_a_copy(tmp_path, change) -> list[str]:
    """Compare a modified copy against the original file's entries in REMOVALS."""
    copy = tmp_path / FILE
    copy.parent.mkdir(parents=True)
    source = (ROOT / FILE).read_text(encoding="utf-8")
    changed = change(source)
    assert changed != source, "the change is made"
    copy.write_text(changed, encoding="utf-8")
    return what_is_wrong(removals_under(tmp_path), {FILE: REMOVALS[FILE]})


def _new_function(body: str):
    return lambda source: source + f"\n\ndef a_new_place(path, rows):\n{body}\n"


#: What the test asks of a removal nobody has listed, in its own words.
ASKED = "Is this a person's data? If it is, the app may not remove it on its own."


def _asked(place: str, kinds: dict) -> str:
    expected = {"reason": "<reason>", "counts": kinds, "why": "<one true sentence>"}
    return (f"{FILE}, in {place}: {kinds}. {ASKED} Add tests/removal_reasons/backup.json. "
            "Choose one of A_PERSONS_ACT, NEVER_FINISHED, WORKING_STATE, NOT_DATA, "
            "A_LIVE_LIST, WRITES_ITS_NEW_COPY and explain why. "
            'For A_LIVE_LIST also name the counter in "count".\n'
            + json.dumps({FILE: {place: expected}}))


def test_the_copy_as_it_is_has_nothing_wrong(tmp_path):
    assert _wrong_in_a_copy(tmp_path, lambda source: source + "\n") == []


def test_a_new_removal_in_a_function_the_list_does_not_hold_fails(tmp_path):
    wrong = _wrong_in_a_copy(tmp_path, _new_function("    os.remove(path)"))

    assert wrong == [_asked("a_new_place", {"os.remove": 1})]


def test_a_second_removal_in_a_function_the_list_holds_with_one_fails(tmp_path):
    wrong = _wrong_in_a_copy(tmp_path, lambda source: source.replace(
        "    _STORE.let_go(path)", "    os.remove(path)\n    _STORE.let_go(path)"))

    assert wrong == [
        f"{FILE}, in {PLACE}: the source has {{'os.remove': 2}} where REMOVALS says "
        f"{{'os.remove': 1}}. {ASKED} Write the counts the source has, and a reason that "
        "holds for each."]


def test_a_new_bounded_deque_fails(tmp_path):
    wrong = _wrong_in_a_copy(tmp_path, _new_function("    return deque(maxlen=10)"))

    assert wrong == [_asked("a_new_place", {"maxlen": 1})]


def test_a_new_oldest_taken_off_a_queue_fails(tmp_path):
    wrong = _wrong_in_a_copy(tmp_path, _new_function("    return rows.popleft()"))

    assert wrong == [_asked("a_new_place", {"popleft": 1})]


def test_a_new_rotating_log_fails(tmp_path):
    wrong = _wrong_in_a_copy(
        tmp_path, _new_function("    return logging.handlers.RotatingFileHandler(path)"))

    assert wrong == [_asked("a_new_place", {"RotatingFileHandler": 1})]


def test_a_new_slice_that_keeps_the_newest_fails(tmp_path):
    wrong = _wrong_in_a_copy(tmp_path, _new_function("    rows = rows[-500:]\n    return rows"))

    assert wrong == [_asked("a_new_place", {"a slice kept": 1})]


@pytest.mark.parametrize("call, kind", [
    ("os.replace(path, path + '.old')", "replace"), ("os.rename(path, rows)", "rename"),
    ("os.renames(path, rows)", "renames"), ("shutil.move(path, rows)", "move"),
    ("path.replace(rows)", "replace"), ("path.rename(rows)", "rename")],
    ids=["os-replace", "os-rename", "os-renames", "shutil-move", "path-replace", "path-rename"])
def test_a_new_move_over_a_file_fails(tmp_path, call, kind):
    wrong = _wrong_in_a_copy(tmp_path, _new_function(f"    {call}"))

    assert wrong == [_asked("a_new_place", {kind: 1})]


def test_an_entry_whose_function_is_gone_fails(tmp_path):
    wrong = _wrong_in_a_copy(tmp_path, lambda source: source.replace(
        "def let_go(", "def let_it_go("))

    assert wrong == [
        f"{FILE}, in {PLACE}: listed in REMOVALS, and the source has no removal there now. "
        "Take the entry out of REMOVALS.",
        _asked("let_it_go", {"os.remove": 1})]


def test_an_entry_of_a_file_that_is_gone_fails(tmp_path):
    (tmp_path / "src").mkdir()

    assert what_is_wrong(removals_under(tmp_path), {FILE: REMOVALS[FILE]}) == [
        f"{FILE}, in {PLACE}: listed in REMOVALS, and the source has no removal there now. "
        "Take the entry out of REMOVALS."]


def test_a_comment_and_a_docstring_that_name_a_removal_are_not_one(tmp_path):
    wrong = _wrong_in_a_copy(tmp_path, _new_function(
        '    """Calls os.remove(path) and os.replace(path, rows) when it is done."""\n'
        "    # os.remove(path); path.rename(rows); shutil.move(path, rows); rows.popleft()\n"
        "    words = 'path.replace(rows)'\n"
        "    return shutil"))

    assert wrong == []
