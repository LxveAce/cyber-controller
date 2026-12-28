/* /api/activity-log returns up to 200 records, newest first.
 * The log can contain actions this page doesn't recognize. Show
 * their names and details so they stay visible in the history.
 *
 * The export keeps times, action types and counts. Its chain
 * check covers the original log. A whole chain alone cannot
 * prove the file is genuine because a writer can rebuild it.
 *
 * Only a request from this computer can clear the log through
 * /api/activity-log/clear. If a gate is set, the server asks
 * again for the password, key or recovery code. Send the answer
 * once and never store it on the page.
 */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) { module.exports = factory(); return; }
  root.CCActivityLog = factory();
  const doc = root.document;
  if (!doc) return;
  function init() {
    const mountPoint = doc.getElementById("activity-log-root");
    if (!mountPoint) return;
    root.CCActivity = root.CCActivityLog.mount(doc, mountPoint, {
      fetch: (path, options) => root.fetch(path, options),
      csrf: root.CSRF_TOKEN || "",
    });
    root.CCActivityLog.mountFiles(doc, mountPoint, {
      fetch: (path, options) => root.fetch(path, options),
      csrf: root.CSRF_TOKEN || "",
      onDelete: () => root.CCActivity.refresh(),
    });
  }
  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", init);
  else init();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const UNREADABLE = "The activity log could not be read.";
  const NOT_KEPT = "This app keeps no activity log.";
  const PLAIN = "It is not encrypted and is not in the encrypted vault: whoever can read this " +
    "account's files can read it. A password in a command is left out of it.";
  const OLDER = "Some of its records were written by an earlier version of the app, which " +
    "kept the passwords that were typed in commands. Clearing the log removes them.";
  const ELSEWHERE = "The activity log is cleared only at this computer: in the app's own window, " +
    "or in a browser on it while the app is open to this computer alone.";
  const CLEAR_WARNING = "Every record is removed. The app tries to leave one that says the log " +
    "was cleared and how many records went. The answer says if it could not.";
  const NO_ANSWER = "The app did not answer. Nothing is known to have changed.";
  const WHOLE = "none was damaged, cut off or moved. That does not prove that nobody rewrote " +
    "the file: someone who can write to it can rebuild the chain.";
  const HERE = ["127.0.0.1", "::1", "::ffff:127.0.0.1"];
  const TRIED = " The write began and then failed, so the app cannot tell whether it reached the board.";

  const said = value => (typeof value === "string" ? value : typeof value === "number" ? String(value) : "");
  // Record values can be numbers. Only strings can supply a message.
  const message = value => (typeof value === "string" ? value : "");
  const count = value => (Number.isInteger(value) && value >= 0 ? value : null);
  const many = (number, one) => number + " " + one + (number === 1 ? "" : "s");
  const on = d => (said(d.port) ? " on " + said(d.port) : "");
  const named = (value, before) => (said(value) ? (before || " ") + said(value) : "");
  const bracketed = value => (said(value) ? " (" + said(value) + ")" : "");

  // What STOP ALL asked to stop in the app, by the name the app gives it.
  const APP_WORK = new Map([
    ["handheld_logs", "the handheld log link"],
    ["macro", "the macro being played"], ["drive", "the Drive session"],
    ["boards", "the boards' feed to Drive"], ["sdr", "the SDR jobs"], ["listen", "Listen"],
    ["aircraft", "the aircraft receiver"], ["capture_library", "the aircraft recording"],
    ["lora", "LoRa listening"], ["lora_sender", "the LoRa message being sent"],
    ["hostradio", "this computer's radios"], ["host_ble", "this computer's Bluetooth LE scan"],
    ["deepscan", "the deep scan"], ["scanners", "the scanner nodes"],
    ["alert_watch", "the Drive alert watch"], ["recon", "the field survey"],
    ["finder", "the signal finder"], ["uploads", "the upload queue"],
    ["qm_hub", "the partner session"], ["live_capture", "the live capture"]]);

  const PASSED_WITH = {
    "password": "with the password", "key": "with the USB key",
    "password and key": "with the password and the USB key", "recovery code": "with the recovery code" };
  const NOT_STARTED = {
    "settings unreadable": "the access gate's settings cannot be read",
    "vault with no gate": "there is an encrypted vault and no access gate in front of it",
    "vault not opened by the gate's settings": "the access gate is off and its settings do not open the vault",
    "locked": "the access gate is locked after failed attempts",
    "wiped": "this copy was wiped after failed unlocks, and is shut until it is started fresh",
    "not unlocked": "the access gate was not unlocked" };
  const ASKS_FOR = {
    both: "the password and the key", either: "the password or the key",
    password: "the password alone", key: "the key alone" };

  /* Repeat counts can arrive without the original details. A record
   * written before an operation starts proves only that someone
   * requested it. Don't describe that operation as complete. */
  const WORDS = {
    app_start: () => "The app started.",
    log_continued: d => "The log went on in a new file" + named(d.file_before, ", after ") + ".",
    log_cleared: d => "The log was cleared." +
      (count(d.records_removed) === null ? "" : " " + many(d.records_removed, "record") + " went."),

    access_gate_unlocked: d => (d.by === "gate off" ?
      "The app started without asking: the access gate is off and the app opened the vault itself." :
      "The access gate was passed" + (PASSED_WITH[d.by] ? " " + PASSED_WITH[d.by] : "") + ".") +
      (d.vault_locked === true ? " The encrypted vault could not be opened." : ""),
    access_gate_refused: d => "The app did not start: " +
      (NOT_STARTED[d.why] || "the access gate refused" + bracketed(d.why)) + ".",
    access_gate_attempt_failed: d => "A wrong answer at the access gate" +
      (d.in_session === true ? ", asked again inside the app" : "") + bracketed(d.why) + "." +
      (count(d.failed_attempts) === null ? "" : " Failed attempts in a row: " + d.failed_attempts + ".") +
      (count(d.locked_for) === null ? "" : " Locked for " + many(d.locked_for, "second") + "."),
    access_gate_locked: d => "The access gate was asked while it was locked" +
      (count(d.remaining_secs) === null ? "" : ", with " + many(d.remaining_secs, "second") + " to go") + ".",
    access_gate_wiped: d => "The duress wipe ran" +
      (count(d.after_failures) === null ? "" : " after " + many(d.after_failures, "wrong secret") + " in a row") + "." +
      (d.complete === true ? " The app's keys were destroyed." :
        d.complete === false ? " It could not destroy everything." : ""),
    access_gate_reset_after_wipe: d => "A wiped copy was started fresh." +
      (count(d.destroyed) ? " " + many(d.destroyed, "protected file") + " that the wipe had left " +
        (d.destroyed === 1 ? "was" : "were") + " destroyed." : ""),
    access_gate_password_set: () => "The admin password was set.",
    access_gate_key_made: d => "A USB key was made" + bracketed(d.key_id) + ".",
    access_gate_policy_set: d => "A start now asks for " + (ASKS_FOR[d.policy] || "what the policy " + said(d.policy) + " says") + ".",
    access_gate_duress_wipe_set: d => (d.after_failures === 0 ? "The duress wipe was turned off." :
      "The duress wipe was set" + (count(d.after_failures) === null ? "" : " to " + many(d.after_failures, "failed attempt")) + "."),
    access_gate_recovery_code_made: () => "A recovery code was made.",
    access_gate_recovery_code_confirmed: d => (d.by === "use" ?
      "The new recovery code was used at the gate, and is the gate's code now." : "The recovery code was confirmed."),
    access_gate_recovery_code_dropped: () => "A recovery code that was waiting to be confirmed was dropped.",
    access_gate_recovery_code_removed: d => d.vault_slot_kept === true ?
      "The gate's recovery code was removed. It may still open the vault's file until the vault is next opened and settled." :
      "The recovery code was removed.",
    access_gate_removed: d => "The access gate was removed." +
      (d.vault_kept === true ? " The encrypted vault is kept, and the app opens it by itself." : ""),
    access_gate_recovered: d => (d.by === "gate off" ?
      "The access gate's settings were rebuilt as they were: no gate, and the vault kept." :
      "The access gate was rebuilt from what opened the vault" + named(d.by, ": the ") +
      (d.new_password === true ? ", and a new admin password was set" : "") + "."),

    web_auth_ok: d => "Signed in to the web interface" + named(d.user, " as ") + ".",
    web_auth_fail: d => (said(d.user) ? "A sign-in as " + said(d.user) + " with a wrong password was refused." :
      d.presented === true ? "A sign-in under a wrong name was refused." : "A request with no sign-in was refused."),
    web_auth_ratelimited: () => "A sign-in attempt was turned away: too many in a short time.",
    web_auth_locked: d => "A sign-in was turned away: the web sign-in is locked after failed attempts" +
      (count(d.remaining) === null ? "" : ", with " + many(d.remaining, "second") + " to go") + ".",
    web_csrf_fail: d => "A request" + named(d.path, " to ") + " without the page's token was refused.",
    web_password_set: d => "The web password was set" + named(d.new_user, ", for the user ") + ".",
    web_password_reset: () => "The saved web password was removed.",
    web_password_refused: d => "A change of the web password was refused" +
      (d.why === "wrong" ? ": the current password given was wrong" :
        d.why === "locked" ? ": the web sign-in is locked after failed attempts" +
          (count(d.remaining) === null ? "" : ", with " + many(d.remaining, "second") + " to go") : "") + ".",
    web_settings_saved: () => "The settings were saved.",
    web_settings_reset: () => "The settings were put back to their defaults.",
    first_run_acknowledged: () => "The first-run notice was acknowledged.",
    desktop_auth_ok: () => "The app's own window signed in.",
    desktop_auth_fail: () => "A sign-in for the app's own window was refused.",
    ws_reject_unauth: () => "A live connection with no sign-in was refused.",
    ws_reject_csrf: () => "A live connection without the page's token was refused.",
    ws_reject_stale_gen: () => "A live connection from a sign-in that is no longer good was refused.",
    host_shell_open: () => "A terminal on this computer was asked for.",
    host_shell_input: () => "Something was typed into the terminal on this computer.",

    device_connect: d => "Connected" + named(d.port, " to ") +
      (d.on_arrival === true ? " on arrival." : "."),
    device_connect_failed: d => "Connection on arrival failed" + named(d.port, " to ") +
      ". Connect manually to try again.",
    device_disconnect: d => "Disconnected" + named(d.port, " from ") + ".",
    device_identify: d => "Asked the board" + on(d) + " what it is." +
      (d.gated === true ? " It is waiting at its Dead Man's Switch prompt." :
        d.identified === true ? " It answered." : d.identified === false ? " It did not say." : ""),
    device_firmware_chosen: d => "Chose firmware" + named(d.to_firmware) + on(d) +
      (said(d.from_firmware) ? ", instead of " + said(d.from_firmware) : "") + ". It is unverified.",
    device_firmware_cleared: d => "Cleared the firmware choice" + on(d) +
      (said(d.to_firmware) ? ". The earlier name " + said(d.to_firmware) + " is back." :
        ". The firmware is unknown."),
    flash: d => "Started flashing" + named(d.profile) + named(d.port, " to ") + ".",
    sd_image: () => "An SD card image was requested.",
    board_read: d => "Asked esptool what chip the board" + on(d) + " has.",
    backup: d => "Started a backup of the board" + on(d) + ".",
    backup_delete: d => "Deleted the backup" + named(d.name) + ".",
    restore: d => "Started writing the backup" + named(d.name) + " back to the board" + on(d) + ".",
    erase: d => "Started erasing the board" + on(d) + ".",
    firmware_file_add: d => "Took the firmware file" + named(d.name) + " into the app" +
      (count(d.size) === null ? "" : ", " + many(d.size, "byte")) + ".",
    firmware_file_delete: d => "Deleted the firmware file" + named(d.name) + ".",
    flash_file: d => "Started flashing the file" + named(d.name) + named(d.port, " to ") +
      (said(d.place) ? ", as it is, from " + said(d.place) + " on" : "") + ".",
    serial_command: d => sent(d, ""),
    serial_command_ws: d => sent(d, ""),
    serial_broadcast: d => sent(d, ", as one of several boards"),
    gate_unlock: d => (d.not_known === true ? "Tried to answer the Dead Man's Switch" + on(d) + "." +
      " The write began and then failed, so the app cannot tell whether the password reached the board," +
      " and the gate may have counted it as a wrong attempt." :
      "Answered the Dead Man's Switch" + on(d) + "." +
      (d.unlocked === true ? " The board unlocked." : d.unlocked === false ? " The board did not unlock." : "")),
    targets_clear: d => "The target list was cleared" +
      (count(d.count) === null ? "" : " (" + many(d.count, "target") + ")") + ".",

    node_provision: d => "Asked to make the node" + named(d.node_id) + named(d.role, ", as ") + ".",
    node_rotate: d => "Asked to give the node" + named(d.node_id) + " a new key.",
    node_deprovision: d => "Asked to remove the node" + named(d.node_id) + ".",
    node_attach: d => "Asked to attach the node" + named(d.node_id) + named(d.port, " to ") + ".",
    node_detach: d => "Asked to detach the node" + named(d.node_id) + ".",

    macro_record_start: d => "Started recording a macro" + on(d) + ".",
    macro_run: d => "Started the macro" + named(d.macro) + on(d) + (d.offensive === true ? ". It transmits." : "."),
    macro_saved: d => (d.created === true ? "A new macro was saved" : "A macro was saved") + named(d.macro, ": ") + ".",
    macro_deleted: d => "A macro was deleted" + named(d.macro, ": ") + ".",
    rule_add: d => "The rule" + named(d.name) + " was added" + (d.enabled === false ? ", switched off" : "") +
      (d.offensive === true ? ". It transmits." : "."),
    rule_remove: d => (d.removed === false ? "Asked to remove the rule" + named(d.name) + ", and there was none." :
      "The rule" + named(d.name) + " was removed."),
    rule_toggle: d => "The rule" + named(d.name) + " was switched " + (d.enabled === true ? "on." : "off."),

    recon_start: d => d.engine === "radio" ? "Accepted a board job" + named(d.scan) + "." :
      "Started a scan" + named(d.targets, " of ") +
      (said(d.engine) ? " with " + (d.engine === "nmap" ? "Nmap" : "the built-in scanner") : "") +
      bracketed(d.level) + ".",
    recon_board_line: d => {
      const line = "line" + named(count(d.line)) + " of " +
        (said(d.scan) ? "Recon job " + said(d.scan) : "a Recon job") + on(d);
      if (d.disposition === "HOST_WRITE_COMPLETE") return "This computer finished writing " + line + ".";
      if (d.disposition === "DEFINITELY_NOT_WRITTEN") return "This computer did not write " + line + ".";
      if (d.disposition === "DELIVERY_UNCERTAIN") return "The app cannot tell whether " + line + " reached the board.";
      return "The write status is unknown for " + line + ".";
    },
    recon_cancel: d => "Cancelled the scan" + named(d.scan) + ".",
    recon_delete: d => "Deleted the scan" + named(d.scan) + ".",
    recon_import: d => "Imported a scan" + named(d.label, ": ") + ".",
    recon_nmap_path: d => (said(d.path) ? "Set the Nmap program to " + said(d.path) + "." : "Cleared the Nmap program's path."),

    ruview_config: d => (said(d.url) ? "Set the RuView server to " + said(d.url) +
      (d.token_set === true ? ", with a token." : ".") : "Removed the RuView server."),
    ruview_recording_start: d => "Asked RuView to start the recording" + named(d.id) + "." +
      (d.success === false ? " It did not." : "") +
      (d.checked === true ? " Its name was checked against the server's list first." :
        d.checked === false ? " Its name could not be checked against the server's list." : ""),
    ruview_recording_stop: d => "Asked RuView to stop the recording" + named(d.id) + "." +
      (d.success === false ? " It did not." : ""),

    crack_run: d => "Started cracking the capture" + named(d.ssid, " of ") + bracketed(d.bssid) + ".",
    crack_file_run: d => "Started cracking " + (said(d.capture) ? "the capture file " + said(d.capture) :
      "a capture file") + " of this computer" + named(d.wordlist, " with the wordlist ") +
      (said(d.engine) ? " (" + said(d.engine) + " engine)" : "") + ".",
    crack_job_cancel: d => "Asked to cancel the job" + named(d.job) + ".",
    crack_install_tool: d => "Asked to install the tool" + named(d.tool) + ".",
    crack_install_tool_async: d => "Asked to install the tool" + named(d.tool) + ".",
    crack_enable_bundled: d => "Asked to switch on the bundled tool" + named(d.tool) + ".",
    crack_enable_bundled_async: d => "Asked to switch on the bundled tool" + named(d.tool) + ".",
    crack_defender_exclusion: () => "Asked Windows Defender to leave the tools folder alone.",
    wordlist_download: d => "Asked to download the wordlist" + named(d.wordlist) + ".",
    wordlist_byo: () => "A wordlist of the user's own was added.",
    wardrive_upload: () => "Asked to upload wardriving results.",
    hostradio_tshark_path: d => "The TShark path was " +
      (d.configured === true ? "set." : d.configured === false ? "cleared." : "updated."),
    qm_link_fetch: d => "Fetched " + (count(d.files) === null ? "a file" : many(d.files, "file")) +
      " from the Quartermaster handheld for review.",
    qm_import: d => "Imported " + (count(d.files) === null ? "files" : many(d.files, "file")) +
      " from Quartermaster into a Drive session" + (count(d.rows) === null ? "" : " (" + many(d.rows, "row") + ")") + ".",
    cyd_detect: d => "Started a CYD panel probe on the board" + on(d) + ".",
    qm_node_link_open: d => (d.opened === false ?
      "Asked the board" + on(d) + " whether it is a scanner node. No link was opened." :
      "Opened a link to the scanner node" + on(d) + "."),
    qm_node_link_close: d => "Closed the link to the scanner node" + on(d) + ".",
    qm_node_control: d => "Asked a scanner node" + named(d.node) + " to " +
      ({ identify: "blink its light", light: "set its light", stop: "stop its sweep",
         restart: "restart", hub_make: "become a hub", hub_pair: "open pairing",
         hub_pair_close: "close pairing", hub_admit: "admit a board",
         hub_forget: "remove a board", hub_unpair: "forget its hub",
         hub_relay: "take a command through its hub" }[d.control] || "do something") + "." +
      ({ ok: " It acknowledged.", err: " It refused.", unsent: " Nothing was sent.",
         unanswered: " It did not answer.", waiting: " It had not answered yet." }[d.result] || ""),
    lora_send: d => "Queued a LoRa message" +
      (d.network === "meshtastic" ? " for Meshtastic" : d.network === "meshcore" ? " for MeshCore" : "") +
      (count(d.frequency_hz) === null ? "" : " at " + d.frequency_hz / 1000000 + " MHz") +
      (count(d.bytes) === null ? "" : " (" + many(d.bytes, "byte") + ")") + ".",
    sdr_program_path: () => "The path to an SDR program was updated.",
    sdr_correction: () => "Set the frequency correction for an SDR receiver.",
    sdr_start: () => "The app accepted a request to start an SDR decoder.",
    sdr_delete: () => "Deleted an SDR decoder job and its records.",
    sdr_sweep: () => "Saved the outcome of an SDR spectrum sweep.",
    qflipper_install: () => "Asked to install qFlipper.",
    qflipper_control: d => "qFlipper was told to" + named(d.op) + ".",
    rayhunter_install: d => "Asked to install Rayhunter" + named(d.admin_ip, " on the hotspot at ") + ".",
    rayhunter_export: d => "Rayhunter's results were exported" + (d.detailed === true ? " in detail." : "."),
    target_action: d => "Ran " + (said(d.name) || "an action") + named(d.target, " on ") + named(d.port, " through ") +
      named(d.command, ": ") + "." +
      (count(d.written) === null || count(d.of) === null ? "" :
        said(d.not_known) ? " " + d.written + " of " + d.of + " commands were sent, and the app cannot tell whether the next one reached the board: " +
          said(d.not_known) + "." :
          d.written < d.of ? " Only " + d.written + " of " + d.of + " commands were sent." : "") +
      (d.secret_removed === true ? " A password was left out of this record." : ""),
    capture_delete: d => "Deleted the capture" + named(d.key) + "." + (d.saved === false
      ? " It could not be saved, so it is back when the app starts again." : ""),
    target_removed: d => "Removed the target" + named(d.key) + " from the list.",
    ble_report_removed: () => "Removed a BLE report from the list.",
    ble_reports_cleared: d => "The BLE report list was cleared" +
      (count(d.count) === null ? "" : " (" + many(d.count, "report") + ")") + ".",
    ble_history_cleared: d => "The BLE history was cleared" +
      (count(d.count) === null ? "" : " (" + many(d.count, "report") + ")") + ".",
    log_not_written: d => "The activity log was full, and " +
      (count(d.records) ? many(d.records, "record") + (d.records === 1 ? " was" : " were") : "records were") +
      " not written" + (!when(d.from) || !when(d.to) ? "" : d.from === d.to ? " at " + when(d.from) :
        " between " + when(d.from) + " and " + when(d.to)) + ".",
    activity_log_file_deleted: d => "Deleted the older activity log file" + named(d.name) +
      (count(d.records) === null ? "" : ", with " + many(d.records, "record")) + ".",
    wordlist_delete: d => "Deleted the wordlist" + named(d.name) + ".",
    log_file_delete: d => "Deleted the log file" + named(d.name) + ".",
    mesh_message_sent: d => "Sent a Meshtastic message" + named(d.port, " on ") + "." +
      (d.state === "uncertain" ? " The app cannot tell whether it reached the node." : ""),
    mesh_messages_cleared: d => "Removed " +
      (count(d.count) === null ? "the Meshtastic messages" : many(d.count, "Meshtastic message")) +
      named(d.port, " of ") + ".",
    broadcast_intent: d => (d.status === "unknown" ? "Tried to send the intent" : "Sent the intent") +
      named(d.label) + named(d.port, " to ") + (count(d.boards) > 1 ? ", as one of several boards" : "") +
      (d.status === "unknown" ? "." + (said(d.command) ? " These went: " + said(d.command) + "." : "") +
        " The app did not see the write end and cannot tell whether it reached the board" +
        named(d.not_known, ": ") + "." :
        named(d.command, ": ") + "." +
        (count(d.written) !== null && count(d.of) !== null && d.written < d.of ?
          " Only " + d.written + " of " + d.of + " commands were sent." : "")) +
      (d.firmware_unproven === true ? " STOP ALL sent the stop line of the firmware the app remembered for " +
        "this board. The app had no proof that the board ran that firmware, so the board may not have taken " +
        "that line and may still be transmitting." : "") +
      (d.secret_removed === true ? " A password was left out of this record." : ""),
    stop_all_not_sent: d => "STOP ALL was asked for and sent nothing" +
      (count(d.boards) === null ? "" : d.boards === 0 ? ": no board was connected" :
        " to " + many(d.boards, "board") + named(d.ports, ": ")) + "." +
      (count(d.already_stopping) ? " An earlier STOP ALL was still being sent to " +
        many(d.already_stopping, "board") + "." : "") +
      (count(d.boards) ? " A board may still be transmitting." : ""),
    stop_all_work: d => "STOP ALL asked " + (APP_WORK.get(said(d.work)) || "work running in the app") +
      " to stop.",
    stop_all_owed: d => "STOP ALL is owed for " + said(d.port) +
      ". Another action holds the port. Nothing was sent yet.",
    stop_all_owed_sent: d => "The owed STOP ALL was written to " + said(d.port) +
      "." + (said(d.detail) ? " " + said(d.detail) : ""),
    stop_all_owed_withdrawn: d => "The owed STOP ALL for " + said(d.port) +
      " was withdrawn before it was sent.",
    stop_all_owed_not_sent: d => "The owed STOP ALL for " + said(d.port) +
      " ended without a confirmed full send." + (said(d.detail) ? " " + said(d.detail) : ""),
    diagnostics_given: d => "A diagnostics report was downloaded" + bracketed(size(d.size)) + ".",
    kept_download_delete: d => "Deleted the kept download" + named(d.name) + ".",
    work_cancel: d => "Asked to stop the work" + on(d) + ".",
    log_cleared_in_part: d => "The log was cleared only in part: " +
      (count(d.records_removed) === null ? "records" : many(d.records_removed, "record")) +
      " went before the system kept a file.",
    arm_step: d => (board => d.not_known === true ? "Tried to send " + armStep(d.step) + " to " + board + "." + TRIED :
      (d.step === "request" ? "Asked " + board + " for an arm code." :
      d.step === "confirm" ? "Sent an arm code to " + board + "." :
      d.step === "status" ? "Asked " + board + " whether it is armed." :
      d.step === "disarm" ? "Sent disarm to " + board + "." :
      "Sent a step of the arm gate to " + board + ".") +
      (said(d.said) ? " The board then said " + (d.said === "safe" ? "it is not armed" :
        d.said === "pending" ? "it is waiting for its arm code" : d.said === "armed" ? "it is armed" :
        d.said === "tx_disabled" ? "it cannot transmit attacks" : "a state the app does not know") + "." :
      d.answered === false ? " The board did not answer about its arm state." : ""))(said(d.port) || "a board"),
    arm_warning_removed: d => "Removed the warning kept for " + (said(d.port) || "a board") + "." +
      (Array.isArray(d.what) && d.what.some(said) ? " The app had seen " + d.what.filter(said).join(" and ") +
        " run there and not stop." : "") +
      (d.armed === true ? " The board there had said it was armed." : ""),
    app_work_put_aside: d => "You put aside the note for " + (said(d.port) || "a board") + ". " +
      (said(d.words) || "The note's words are unavailable.") + " This sent nothing to the board.",
    update_install_started: d => "Asked to download and check the update" + named(d.tag) + ".",
    update_handed_over: d => "The update" + named(d.tag) + " was handed to the helper that " +
      "puts it in place after the app has closed.",
    update_go_back_handed_over: d => "Asked to go back to the kept version" + named(d.kept) + ". It was " +
      "handed to the helper that puts it in place after the app has closed.",
  };

  /* A write under not_known raised after it began and may have reached the device. */
  function sent(d, how) {
    const unsure = said(d.not_known);
    return (unsure ? "Tried to send" : "Sent") + named(d.port, " to ") + how + ": " + (unsure || said(d.command)) +
      (d.secret_removed === true ? " (a password was left out of this record)" : "") + (unsure ? "." + TRIED : "");
  }

  function armStep(step) {
    return step === "request" ? "a request for an arm code" : step === "confirm" ? "an arm code" :
      step === "status" ? "a question about its arm state" : step === "disarm" ? "disarm" : "a step of the arm gate";
  }

  /* Leave the source and repeat count to sentence() even for unknown actions. */
  function unnamed(action, details) {
    const held = Object.keys(details).filter(name => !["ip", "user", "repeats", "summary", "source"].includes(name))
      .map(name => name + " " + (said(details[name]) || JSON.stringify(details[name])));
    return (action ? action.replace(/_/g, " ") : "A record with no name") + (held.length ? ": " + held.join(", ") : "") + ".";
  }

  /* A summary counts repeats that have no individual log entries. */
  function sentence(record, served) {
    const given = record && typeof record === "object" ? record : {};
    const details = given.details && typeof given.details === "object" && !Array.isArray(given.details) ? given.details : {};
    const action = typeof given.action === "string" ? given.action : "";
    let words;
    if (Object.prototype.hasOwnProperty.call(WORDS, action)) words = WORDS[action](details);
    else if (served && Object.prototype.hasOwnProperty.call(served, action) && message(served[action])) {
      words = served[action];
    } else words = unnamed(action, details);
    const repeats = count(details.repeats);
    const from = said(details.summary === true ? details.source : details.ip);
    if (from && from !== "gate" && !HERE.includes(from)) words += " From " + from + ".";
    if (details.summary === true) return many(repeats || 0, "more time") + ", counted and not written one by one: " + words;
    if (repeats) words += " The same happened " + many(repeats, "more time") + " before this, counted and not written.";
    return words;
  }

  /* Use local time and leave unreadable timestamps blank. */
  function when(at) {
    const date = new Date(typeof at === "string" ? at : NaN);
    if (Number.isNaN(date.getTime())) return "";
    const two = number => String(number).padStart(2, "0");
    return date.getFullYear() + "-" + two(date.getMonth() + 1) + "-" + two(date.getDate()) + " " +
      two(date.getHours()) + ":" + two(date.getMinutes()) + ":" + two(date.getSeconds());
  }

  function size(bytes) {
    if (count(bytes) === null) return "";
    if (bytes < 1024) return many(bytes, "byte");
    if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + " KB";
    return (Math.round(bytes / (1024 * 1024) * 10) / 10) + " MB";
  }

  /* A withheld path can still refer to a plaintext log on disk. */
  function summary(log) {
    if (log === null || typeof log !== "object") return [UNREADABLE];
    if (log.kept !== true) return [NOT_KEPT];
    if (!Array.isArray(log.records)) return [UNREADABLE];
    const records = log.records.length;
    const lines = [said(log.path) ? "Kept in " + said(log.path) :
      log.storage === "disk" ? "Kept on disk. The path is withheld." : "Kept in memory only, until the app closes."];
    if (log.storage !== "memory" && size(log.bytes)) {
      lines.push("Size: " + size(log.bytes) + (size(log.limit_bytes) ?
        " of at most " + size(log.limit_bytes) + ". When it is full, nothing more is written until its oldest file is deleted or it is cleared." : "."));
    }
    if (log.storage !== "memory") lines.push(PLAIN);
    if (log.older_records === true) lines.push(OLDER);
    lines.push(records === 0 ? (count(log.unread) ? "No records could be read." : "It holds no record.") :
      count(log.shown) !== null && records >= log.shown ? "Shown: the last " + records + " records, newest first." :
        "Shown: all " + many(records, count(log.unread) ? "readable record" : "record") + ", newest first.");
    return lines;
  }

  function trailWarning(log) {
    if (!log || typeof log !== "object") return "";
    if (message(log.message)) return log.message;
    const gaps = [];
    if (log.full === true) gaps.push("The activity log is full. New activity may not be written.");
    if (log.not_written !== null && log.not_written !== undefined) {
      const missed = count(log.not_written.records);
      gaps.push(missed === null ? "Some activity was not written to the log." :
        many(missed, "record") + (missed === 1 ? " was" : " were") + " not written to the log.");
    }
    if (count(log.unread) > 0) gaps.push(many(log.unread, "record") + " could not be read.");
    return gaps.join(" ");
  }

  /* A missing count can make even a positive chain check inconclusive. */
  function verdict(check) {
    if (check === null || typeof check !== "object" || typeof check.whole !== "boolean") {
      return "The check gave no answer that can be read.";
    }
    if ((check.whole && [check.records, check.unread, check.unchecked].some(value => count(value) === null)) ||
        (!check.whole && count(check.first_bad) === null)) {
      return "The check gave no answer that can be read.";
    }
    const records = count(check.records) === null ? "the records" : many(check.records, "record");
    if (check.whole) {
      const gaps = [];
      if (count(check.unread) > 0) gaps.push(many(check.unread, "record") + " could not be read");
      if (count(check.unchecked) > 0) gaps.push(many(check.unchecked, "record") + " could not be checked");
      if (gaps.length) return "The readable links check out over " + records +
        ", but the whole trail could not be confirmed: " + gaps.join(" and ") + ".";
      return "The chain is whole over " + records + ": " + WHOLE;
    }
    return "The chain breaks at record " + (check.first_bad + 1) + ", counted from the oldest of " +
      records + ". A record was damaged, changed or removed there, or the file was cut.";
  }

  function validExport(data) {
    const { records, chain, full, not_written, omitted } = data;
    const only = (row, names) => row && typeof row === "object" && !Array.isArray(row) &&
      Object.keys(row).every(name => names.includes(name));
    if (!only(data, ["records", "chain", "full", "not_written", "omitted"]) ||
        !Array.isArray(records) || count(omitted) === null || typeof full !== "boolean") return false;
    if (not_written !== null && (!only(not_written, ["records"]) ||
        (not_written.records !== null && count(not_written.records) === null))) return false;
    if (!only(chain, ["whole", "first_bad", "records", "unread", "unchecked"]) ||
        typeof chain.whole !== "boolean" || chain.records !== records.length + omitted ||
        count(chain.unread) === null || count(chain.unchecked) === null ||
        chain.unchecked > chain.unread || chain.unread > omitted || (chain.whole && chain.unread !== omitted) ||
        (chain.whole ? chain.first_bad !== -1 : count(chain.first_bad) === null || chain.first_bad >= chain.records)) {
      return false;
    }
    const counts = ["records", "records_removed", "repeats"];
    const fields = ["at", "action", ...counts];
    const time = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d(?::\d\d(?:\.\d{1,6})?)?)?$/;
    return records.every(record => only(record, fields) && typeof record.action === "string" &&
      (record.action === "other" || record.action === "log_chain_restarted" ||
        Object.prototype.hasOwnProperty.call(WORDS, record.action)) &&
      (record.at === null || (typeof record.at === "string" && time.test(record.at))) &&
      counts.every(name => !(name in record) || count(record[name]) !== null));
  }

  function sessionSummary(data) {
    const { records, totals } = data;
    if (data.schema !== "cc.session-activity.v1" || data.scope !== "runtime" ||
        data.observations !== "writer_returns_only" || data.state !== "available" ||
        !Array.isArray(records) || records.length > 64 || !totals ||
        [totals.recorded, totals.evicted, totals.dropped].some(n => count(n) === null || n > 2147483647) ||
        typeof totals.saturated !== "boolean" || records.length !== Math.min(64, totals.recorded) ||
        totals.recorded !== totals.evicted + records.length) {
      return null;
    }
    const sources = new Map([["http_command", 0], ["http_broadcast", 0], ["socket_command", 0]]);
    for (const [index, record] of records.entries()) {
      if (!record || record.sequence !== totals.evicted + index + 1 ||
          record.outcome !== "returned" || !sources.has(record.source)) return null;
      sources.set(record.source, sources.get(record.source) + 1);
    }
    const lines = [many(totals.recorded, "write") + " recorded."];
    if (records.length) {
      lines.push("Last " + many(records.length, "write") + " · HTTP commands " + sources.get("http_command") +
        " · HTTP broadcast writes " + sources.get("http_broadcast") + " · Socket commands " + sources.get("socket_command") + ".");
    }
    if (totals.evicted) lines.push(many(totals.evicted, "older record") + " no longer in memory.");
    if (totals.dropped) lines.push(many(totals.dropped, "write") + " left out of the count.");
    if (totals.saturated) lines.push("Counts reached their limit and may be low.");
    return lines.join(" ");
  }

  function mount(doc, root, deps) {
    const el = (tag, className, content) => {
      const node = doc.createElement(tag);
      if (className) node.className = className;
      if (content !== undefined) node.textContent = content;
      return node;
    };
    const button = (label, className) => {
      const made = el("button", className || "btn sm", label);
      made.type = "button";
      return made;
    };
    const row = (...nodes) => {
      const made = el("div", "row gate-row");
      nodes.forEach(node => made.appendChild(node));
      return made;
    };

    let log = null, read = false, busy = false, clearing = false, elsewhere = false;
    let warningText = "", saidText = "";
    let asks = "";      // what the gate asked for before it lets the log be cleared

    const words = el("div", "kv activity-summary");
    words.setAttribute("role", "status");
    const refreshButton = button("Refresh");
    const checkButton = button("Check the chain");
    const reviewButton = button("Review export");
    const clearButton = button("Clear the log…");
    const checked = el("div", "footnote activity-checked");
    checked.setAttribute("role", "status");

    const review = el("div");
    review.hidden = true;
    const report = el("div", "kv");
    report.setAttribute("tabindex", "-1");
    const preview = el("pre", "activity-scroll mono");
    preview.setAttribute("tabindex", "0");
    preview.setAttribute("aria-label", "Redacted activity log export");
    const download = el("a", "btn sm", "Download JSON");
    download.download = "activity-log.json";
    const cancel = button("Cancel export");
    review.appendChild(report);
    review.appendChild(preview);
    review.appendChild(row(download, cancel));

    const warning = el("div", "gate-warning");
    warning.setAttribute("role", "group");
    warning.setAttribute("aria-label", "Clear the activity log");
    const currentLabel = el("label", "dim", "Current admin password, or the recovery code");
    currentLabel.htmlFor = "activity-current";
    const current = el("input", "field mono");
    current.id = "activity-current";
    current.type = "password";
    current.autocomplete = "current-password";
    current.spellcheck = false;
    const asked = el("div", "footnote");
    const reallyClear = button("Clear the log", "btn sm warn");
    const keep = button("Keep it");
    const currentBox = el("div", "activity-current");
    currentBox.appendChild(currentLabel);
    currentBox.appendChild(current);
    currentBox.appendChild(asked);
    warning.appendChild(el("div", "kv", CLEAR_WARNING));
    warning.appendChild(currentBox);
    warning.appendChild(row(reallyClear, keep));

    const elsewhereNote = el("div", "footnote", ELSEWHERE);
    const note = el("div", "footnote gate-said activity-said");
    note.setAttribute("role", "status");

    const table = el("table", "activity-records");
    const caption = el("caption", "visually-hidden", "The last records of the activity log, newest first");
    const head = el("thead");
    const headRow = el("tr");
    ["When", "What happened"].forEach(title => {
      const cell = el("th", "", title);
      cell.setAttribute("scope", "col");
      headRow.appendChild(cell);
    });
    head.appendChild(headRow);
    const body = el("tbody");
    table.appendChild(caption);
    table.appendChild(head);
    table.appendChild(body);
    const scroller = el("div", "activity-scroll");
    scroller.setAttribute("tabindex", "0");
    scroller.setAttribute("role", "region");
    scroller.setAttribute("aria-label", "Activity log records");
    scroller.appendChild(table);

    root.textContent = "";
    [words, row(refreshButton, checkButton, reviewButton, clearButton), checked, review, warning, elsewhereNote, note, scroller]
      .forEach(part => root.appendChild(part));

    const session = el("section", "field-card");
    session.setAttribute("aria-label", "Current session activity");
    const readSession = button("Read session activity");
    const sessionStatus = el("div");
    sessionStatus.setAttribute("role", "status");
    session.appendChild(el("h4", "", "Current session activity"));
    session.appendChild(el("p", "field-note", "The app counts completed writes, one per board in a broadcast. " +
      "A completed write does not confirm delivery. The app keeps the source of the last 64 writes in memory, " +
      "separate from the activity log. Restarting the app resets the counts."));
    session.appendChild(sessionStatus);
    session.appendChild(readSession);
    root.appendChild(session);
    readSession.addEventListener("click", async () => {
      if (readSession.disabled) return;
      readSession.disabled = true;
      sessionStatus.textContent = "Reading session activity…";
      const answer = await ask("/api/session-activity");
      sessionStatus.textContent = (answer.ok && sessionSummary(answer.data)) ||
        "Session activity is unavailable. Refresh to try again.";
      readSession.textContent = "Refresh session activity";
      readSession.disabled = false;
    });

    function say(message) {
      saidText = message || "";
      note.textContent = [warningText, saidText].filter(Boolean).join(" ");
    }

    function render() {
      const kept = !!log && log.kept === true;
      const records = kept && Array.isArray(log.records) ? log.records : [];
      words.textContent = "";
      (read ? summary(log) : ["Reading the activity log…"]).forEach(line => words.appendChild(el("div", "", line)));
      body.textContent = "";
      records.forEach(record => {
        const line = el("tr");
        line.appendChild(el("td", "mono activity-when", when(record && record.at)));
        line.appendChild(el("td", "activity-what", sentence(record, log.words)));
        body.appendChild(line);
      });
      scroller.hidden = records.length === 0;
      checkButton.hidden = !kept || !review.hidden;
      reviewButton.hidden = !kept || clearing || !review.hidden;
      clearButton.hidden = !kept || clearing || elsewhere;
      warning.hidden = !clearing;
      note.hidden = !review.hidden;
      note.textContent = [warningText, saidText].filter(Boolean).join(" ");
      currentBox.hidden = !asks;
      asked.textContent = asks;
      elsewhereNote.hidden = !elsewhere;
      [refreshButton, checkButton, reviewButton, clearButton, reallyClear].forEach(control => { control.disabled = busy; });
    }

    async function ask(path, bodySent) {
      const options = bodySent === undefined ? {} : {
        method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": deps.csrf },
        body: JSON.stringify(bodySent) };
      let response, data = null;
      try {
        response = await deps.fetch(path, options);
        data = await response.json();
      } catch (_) {
        if (!response) return { ok: false, status: 0, data: null };
      }
      const readable = data !== null && typeof data === "object";
      return { ok: response.status === 200 && readable, status: response.status, data: readable ? data : null };
    }

    const refusal = answer => (answer.status === 0 ? NO_ANSWER :
      (answer.data && message(answer.data.message)) || "The app refused and gave no reason.");

    /* Overlapping requests could replace the result of a clear. */
    function doing(work) {
      if (busy) return Promise.resolve();
      busy = true;
      render();
      return work().then(() => { busy = false; render(); });
    }

    function closeReview() {
      if (review.hidden) return;
      URL.revokeObjectURL(download.href);
      download.removeAttribute("href");
      review.hidden = true;
      preview.textContent = "";
      report.textContent = "";
    }

    function refresh() {
      if (busy) return Promise.resolve();
      closeReview();
      checked.textContent = "";
      clearing = false;
      asks = "";
      current.value = "";
      if (log) {
        const gaps = trailWarning({ unread: log.unread, not_written: log.not_written });
        warningText = gaps ? "The last successful read reported gaps. " + gaps : "";
      }
      log = null;
      read = false;
      say("");
      return doing(() => ask("/api/activity-log").then(answer => {
        const data = answer.data;
        if (answer.ok && (data.kept === false || (data.kept === true && Array.isArray(data.records)))) {
          log = data;
          warningText = trailWarning(log);
        } else if (data && data.error === "unavailable") {
          say("Activity log storage is unavailable. Refresh to try again.");
        }
        read = true;
      }));
    }

    refreshButton.addEventListener("click", () => {
      // A read works remotely too, so it cannot establish permission to clear.
      // Keep a refusal until refresh, then let the next clear ask again.
      elsewhere = false;
      elsewhereNote.textContent = ELSEWHERE;
      refresh();
    });
    checkButton.addEventListener("click", () => {
      doing(() => ask("/api/activity-log/check", {}).then(answer => {
        checked.textContent = answer.ok ? verdict(answer.data) : refusal(answer);
      }));
    });
    reviewButton.addEventListener("click", () => {
      checked.textContent = "";
      say("Preparing the redacted activity log…");
      doing(() => ask("/api/activity-log/export", {}).then(answer => {
        if (!answer.ok) return say(refusal(answer));
        const data = answer.data;
        if (!validExport(data)) {
          return say("The export could not be read. Refresh the log and try again.");
        }
        const text = JSON.stringify(data, null, 2);
        try {
          download.href = URL.createObjectURL(new Blob([text], { type: "application/json" }));
        } catch (_) {
          return say("This browser could not prepare the download.");
        }
        preview.textContent = text;
        preview.scrollTop = 0;
        report.textContent = [
          "Review " + many(data.records.length, "record") + ", oldest first. " + data.omitted + " omitted.",
          "The export keeps times, action types and counts. It leaves out other details.",
          "The chain check covers the original log.", verdict(data.chain), trailWarning(data)
        ].filter(Boolean).join(" ");
        say("");
        review.hidden = false;
        report.focus();
      }));
    });
    cancel.addEventListener("click", () => { closeReview(); render(); reviewButton.focus(); });
    clearButton.addEventListener("click", () => { closeReview(); clearing = true; asks = ""; say(""); render(); });
    keep.addEventListener("click", () => { clearing = false; asks = ""; current.value = ""; render(); });
    reallyClear.addEventListener("click", () => {
      const typed = current.value ? { current: current.value } : {};
      doing(() => ask("/api/activity-log/clear", typed).then(answer => {
        current.value = "";
        if (answer.ok && answer.data.ok === true) {
          log = answer.data;
          clearing = false;
          asks = "";
          checked.textContent = "";
          const recorded = answer.data.recorded;
          const statusWarning = recorded === "not_written" ?
            "The clear was not recorded in the activity log." : recorded === "unconfirmed" ?
              "The system did not confirm that the clear record is on disk." : "";
          const nextWarning = message(answer.data.message) || statusWarning || trailWarning(answer.data);
          if (nextWarning) warningText = nextWarning;
          say("The log is cleared." + (count(answer.data.removed) === null ? "" :
            " " + many(answer.data.removed, "record") + " went.") +
            (recorded === "written" ? " The clear was recorded in the activity log." :
              statusWarning ? "" : " The app cannot tell whether the clear was recorded."));
        } else if (answer.status === 200) {
          say("The app may have cleared the log, but its answer could not be read. Refresh to see what remains.");
        } else if (answer.data && answer.data.error === "not_here") {
          elsewhere = true;
          elsewhereNote.textContent = message(answer.data.message) || ELSEWHERE;
          clearing = false;
          say("");
        } else if (answer.data && answer.data.error === "not_proved") {
          asks = refusal(answer);
          say("");
        } else say(refusal(answer));
      }));
    });

    render();
    refresh();
    return { refresh };
  }

  function mountFiles(doc, root, deps) {
    const make = (tag, value) => {
      const node = doc.createElement(tag);
      node.textContent = value;
      return node;
    };
    const title = make("h4", "Retained activity log files");
    const refreshButton = make("button", "Refresh files");
    refreshButton.type = "button";
    refreshButton.className = "btn sm";
    const status = make("div", "");
    status.setAttribute("role", "status");
    const list = make("div", "");
    const confirmBox = make("div", "");
    confirmBox.className = "gate-warning";
    confirmBox.hidden = true;
    const warning = make("div", "");
    const password = make("input", "");
    password.type = "password";
    password.autocomplete = "current-password";
    password.setAttribute("aria-label", "Current admin password or recovery code, if requested");
    password.hidden = true;
    const removeButton = make("button", "Delete this older file");
    removeButton.type = "button";
    removeButton.className = "btn sm warn";
    const keepButton = make("button", "Keep file");
    keepButton.type = "button";
    keepButton.className = "btn sm";
    [warning, password, removeButton, keepButton].forEach(node => confirmBox.appendChild(node));
    [title, refreshButton, status, list, confirmBox].forEach(node => root.appendChild(node));
    let busy = false, selected = null;

    function close() {
      selected = null;
      password.value = "";
      password.hidden = true;
      confirmBox.hidden = true;
    }

    async function request(path, options) {
      const response = await deps.fetch(path, options);
      const data = await response.json();
      return { status: response.status, data };
    }

    function show(data) {
      list.textContent = "";
      const files = Array.isArray(data.files) ? data.files : [];
      files.forEach((file, index) => {
        if (!file || typeof file.name !== "string") return;
        const row = make("div", file.name + " · " + size(file.bytes) +
          (index === files.length - 1 ? " · current" : ""));
        row.className = "row";
        if (index === 0 && index < files.length - 1 && data.storage === "disk") {
          const button = make("button", "Delete older file…");
          button.type = "button";
          button.className = "btn sm";
          button.addEventListener("click", () => {
            password.value = "";
            selected = { name: file.name, first: file.first };
            warning.textContent = "Delete “" + file.name + "”? This removes its records and cannot be undone. The current file stays.";
            confirmBox.hidden = false;
            password.hidden = true;
          });
          row.appendChild(button);
        }
        list.appendChild(row);
      });
      status.textContent = files.length ? files.length + " retained activity file(s). Only the oldest eligible file can be deleted." :
        "No retained activity files.";
    }

    async function load(message) {
      if (busy) return;
      busy = true;
      refreshButton.disabled = true;
      close();
      status.textContent = "Reading retained activity files…";
      try {
        const answer = await request("/api/activity-log");
        if (answer.status !== 200 || !answer.data || answer.data.kept !== true) {
          throw new Error(answer.data && answer.data.message || "The files could not be read.");
        }
        show(answer.data);
        if (message) status.textContent = message + " " + status.textContent;
      } catch (error) {
        list.textContent = "";
        status.textContent = error.message;
      } finally {
        busy = false;
        refreshButton.disabled = false;
      }
    }

    refreshButton.addEventListener("click", () => load());
    keepButton.addEventListener("click", close);
    removeButton.addEventListener("click", async () => {
      if (busy || !selected) return;
      busy = true;
      removeButton.disabled = true;
      const file = selected;
      const current = password.value;
      password.value = "";
      try {
        const answer = await request("/api/activity-log/files/" + encodeURIComponent(file.name), {
          method: "DELETE",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": deps.csrf },
          body: JSON.stringify({ first: file.first, ...(current ? { current } : {}) })
        });
        if (answer.status === 200 && answer.data && answer.data.ok === true) {
          close();
          show(answer.data);
          status.textContent = "Deleted “" + file.name + "”. " + (answer.data.message || status.textContent);
          deps.onDelete();
        } else if (answer.data && answer.data.error === "not_proved") {
          password.hidden = false;
          warning.textContent = message(answer.data.message) || "Enter the current admin password or recovery code.";
        } else {
          close();
          status.textContent = message(answer.data && answer.data.message) || "The file stayed. Refresh and try again.";
        }
      } catch (_) {
        close();
        status.textContent = "The app did not answer. Refresh to see what remains.";
      } finally {
        busy = false;
        removeButton.disabled = false;
      }
    });
    load();
    return { refresh: load };
  }

  return { UNREADABLE, NOT_KEPT, PLAIN, OLDER, ELSEWHERE, CLEAR_WARNING, WORDS, APP_WORK, sentence, when, size,
    summary, verdict, mount, mountFiles };
});
