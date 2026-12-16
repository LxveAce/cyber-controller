/* RuView reports can contain simulated or stale readings. Only
 * a verified live source warrants a live indicator. Missing readings
 * stay unknown because zero can be a real measurement.
 *
 * Treat all server text as untrusted, including names the user
 * chose on another machine.
 */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) { module.exports = factory(); return; }
  root.CCRuViewPanel = factory();
  const doc = root.document;
  if (!doc) return;
  function init() {
    const mountPoint = doc.getElementById("ruview-root");
    if (!mountPoint) return;
    root.CCRuView = root.CCRuViewPanel.mount(doc, mountPoint, {
      fetch: (path, options) => root.fetch(path, options),
      csrf: root.CSRF_TOKEN || "",
      now: () => Date.now(),
      setTimeout: (run, ms) => root.setTimeout(run, ms),
      clearTimeout: id => root.clearTimeout(id),
      visible: () => !doc.hidden && !!doc.querySelector('.view.on[data-view="ruview"]'),
    });
    doc.addEventListener("visibilitychange", () => root.CCRuView.syncVisibility());
    root.CCRuView.syncVisibility();
  }
  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", init);
  else init();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const POLL_MS = 2000;
  const STALE_MS = 10000;
  // Recording IDs have room for 64 characters. Unless the user wants
  // the exact name, reserve seven for the underscore and suffix.
  const nameLimit = exact => (exact ? 64 : 57);
  const proposedName = body => body.ending ? body.id + "_" + body.ending : body.id;

  function suggestName(id, recordings, previous) {
    const taken = new Set((recordings || []).map(row => row.id));
    if (previous) taken.add(proposedName(previous));
    for (let draw = 0; draw < 8; draw++) {
      const bytes = crypto.getRandomValues(new Uint8Array(3));
      const ending = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
      const proposal = { id, ending };
      if (!taken.has(proposedName(proposal))) return proposal;
    }
    return null;
  }

  const MASK = "••••••••";
  const UNREADABLE = "The app sent an answer this page could not read.";
  const LOST = "The page got no answer it could read from the app. Nothing is known about what the server did.";
  const SIMULATED = "docker run --rm -p 127.0.0.1:3000:3000 -e CSI_SOURCE=simulated " +
    "-e RUVIEW_ALLOW_UNAUTHENTICATED=1 ghcr.io/ruvnet/wifi-densepose:sha-ce8d296";

  const isRecord = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const text = value => (typeof value === "string" ? value : null);
  const number = value => (typeof value === "number" && Number.isFinite(value) ? value : null);
  const flag = value => (typeof value === "boolean" ? value : null);
  const part = value => (isRecord(value) ? value : null);

  // Being configured and being reachable are independent.
  function parseState(value) {
    if (!isRecord(value) || typeof value.configured !== "boolean" || typeof value.reachable !== "boolean") {
      throw new Error(UNREADABLE);
    }
    const problem = part(value.problem);
    const recording = part(value.recording);
    const state = {
      configured: value.configured,
      reachable: value.reachable,
      problem: problem && text(problem.kind) ? { kind: problem.kind, message: text(problem.message) || "" } : null,
      status: part(value.status),
      info: part(value.info),
      latest: part(value.latest),
      nodes: Array.isArray(value.nodes) ? value.nodes.filter(isRecord) : null,
      vitals: part(value.vitals),
      recording: recording && text(recording.id) ?
        { id: recording.id, startedHere: recording.started_here === true, watermark: text(recording.watermark) } : null,
    };
    if ("pose" in value) state.pose = Array.isArray(value.pose?.persons) ? part(value.pose) : null;
    if ("training" in value) {
      const training = part(value.training);
      state.training = text(training?.phase) || flag(training?.active) !== null ? training : null;
    }
    if ("adaptive" in value) state.adaptive = flag(value.adaptive?.loaded) !== null ? part(value.adaptive) : null;
    return state;
  }

  function parseRecordings(value) {
    if (!isRecord(value)) throw new Error(UNREADABLE);
    const problem = part(value.problem);
    return {
      problem: problem && text(problem.kind) ? { kind: problem.kind, message: text(problem.message) || "" } : null,
      recordings: Array.isArray(value.recordings) ?
        value.recordings.filter(row => isRecord(row) && typeof row.id === "string") : null,
    };
  }

  // Only live_verified can light the live indicator.
  const SOURCES = new Map([
    ["synthetic", { label: "Simulation", live: false }],
    ["live_verified", { label: "Live", live: true }],
    ["live_unverified", { label: "Live, not verified", live: false }],
    ["stale", { label: "Stale", live: false }],
    ["disconnected", { label: "Waiting for frames", live: false }],
  ]);
  function sourceLabel(sourceState) {
    const known = typeof sourceState === "string" ? SOURCES.get(sourceState) : undefined;
    if (known) return { label: known.label, live: known.live, raw: null };
    return { label: "Unknown", live: false, raw: typeof sourceState === "string" ? sourceState : null };
  }

  // Measure age on the page's clock from the last successful read.
  function freshness(readAtMs, nowMs) {
    if (readAtMs === null) return { stale: false, text: "" };
    const age = Math.max(0, nowMs - readAtMs);
    const seconds = Math.floor(age / 1000);
    const ago = seconds === 1 ? "1 second ago" : seconds + " seconds ago";
    return age > STALE_MS ? { stale: true, text: "Stale. Last read " + ago + "." } : { stale: false, text: "As of " + ago + "." };
  }

  function connectionLine(view) {
    if (view.loading) return "Connecting…";
    if (!view.configured) return "No RuView server is set up.";
    if (view.problem && !view.reachable) return view.problem.message || "The RuView server is not reachable.";
    const version = view.info && text(view.info.version);
    const connected = version ? "Connected to RuView " + version + "." : "Connected to a RuView server.";
    return view.problem ? connected + " " + view.problem.message : connected;
  }

  // Zero is a valid reading. Keep missing values distinct.
  function shown(value, unit, digits) {
    const n = number(value);
    if (n === null) return null;
    const rounded = typeof digits === "number" ? n.toFixed(digits) : String(n);
    return unit ? rounded + " " + unit : rounded;
  }
  const percent = value => (number(value) === null ? null : Math.round(value * 100) + "%");
  const yesNo = value => (flag(value) === null ? null : value ? "yes" : "no");

  function latestRows(latest) {
    if (!latest || latest.state !== "fresh") return [];
    return [
      ["Motion", text(latest.motion_level)],
      ["Presence", yesNo(latest.presence)],
      ["Confidence", percent(latest.confidence)],
      ["Mean signal", shown(latest.mean_rssi, "dBm", 1)],
      ["Posture", text(latest.posture)],
      ["Signal quality", shown(latest.signal_quality_score, "", 2)],
      ["Quality verdict", text(latest.quality_verdict)],
      ["Nodes in this reading", shown(latest.node_count)],
      ["Reading age at the server", shown(latest.age_ms, "ms", 0)],
    ];
  }
  function latestNote(latest) {
    if (!latest) return "The server did not give a reading.";
    if (latest.state === "no_data") return "The server has no reading yet.";
    if (latest.state === "stale") {
      const seconds = number(latest.age_ms) === null ? null : Math.round(latest.age_ms / 1000);
      return "The server's newest reading is " + (seconds === null ? "more than ten" : seconds) + " seconds old.";
    }
    return "";
  }

  function nodeRows(nodes) {
    return (nodes || []).map(node => [
      shown(node.node_id),
      text(node.status),
      shown(node.last_seen_ms, "ms ago"),
      shown(node.rssi_dbm, "dBm", 1),
      text(node.motion_level),
      node.person_count_valid === false ? null : shown(node.person_count),
      flag(node.position_configured) === null ? null : node.position_configured ? "configured" : "default",
    ]);
  }

  function vitalRows(vitals) {
    if (!vitals) return [];
    return [
      ["Breathing", shown(vitals.breathing_rate_bpm, "per minute", 1)],
      ["Heart rate", shown(vitals.heart_rate_bpm, "per minute", 1)],
      ["Breathing confidence", percent(vitals.breathing_confidence)],
      ["Heartbeat confidence", percent(vitals.heartbeat_confidence)],
      ["Signal quality", percent(vitals.signal_quality)],
    ];
  }
  function vitalsNote(vitals) {
    if (!vitals) return "The server did not give vital signs.";
    if (vitals.withheld === true) return "The server is in privacy mode and withholds vital signs.";
    if (vitals.authority === "abstained") {
      const why = text(vitals.abstention_reason);
      return "The server is not publishing vital signs" + (why ? ": " + why + "." : ".");
    }
    return "";
  }

  function poseRows(pose) {
    const people = [], points = [];
    for (const person of pose.persons.filter(isRecord)) {
      const id = shown(person.id);
      const keys = Array.isArray(person.keypoints) ? person.keypoints.filter(isRecord) : null;
      people.push([id, text(person.pose), text(person.zone), percent(person.confidence), shown(keys?.length)]);
      for (const point of keys || []) {
        points.push([id, text(point.name), shown(point.x, "", 1), shown(point.y, "", 1), percent(point.confidence)]);
      }
    }
    const note = [];
    const responseTime = when(pose.timestamp);
    if (text(pose.source)) note.push("Pose data from " + pose.source + ".");
    if (number(pose.total_persons) !== null) note.push(pose.total_persons === 1 ? "1 person reported." : pose.total_persons + " people reported.");
    if (responseTime) note.push("Server replied at " + responseTime + ".");
    if (pose.partial === true) note.push("Only some of the pose data can be shown.");
    else if (!people.length) note.push("The server returned no poses.");
    return { people, points, note: note.join(" ") };
  }

  function trainingRows(training, adaptive) {
    const rows = [];
    if (training) {
      rows.push(["Phase", text(training.phase)], ["Training active", yesNo(training.active)]);
      if (training.phase !== "idle") {
        rows.push(["Epoch", shown(training.epoch)], ["Planned epochs", shown(training.total_epochs)],
          ["Training loss", shown(training.train_loss)], ["Best epoch", shown(training.best_epoch)],
          ["Training data", text(training.data_source)], ["Degraded", yesNo(training.degraded)]);
      }
    } else rows.push(["Training progress", "Unavailable"]);
    rows.push(["Adaptive model loaded", yesNo(adaptive?.loaded)]);
    if (adaptive?.loaded === true) {
      rows.push(["Adaptive model version", shown(adaptive.version)],
        ["Frames used for training", shown(adaptive.trained_frames)],
        ["Adaptive training accuracy", percent(adaptive.accuracy)]);
    }
    return rows;
  }

  function bytes(value) {
    const n = number(value);
    if (n === null) return null;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    return (n / (1024 * 1024)).toFixed(1) + " MB";
  }
  function when(epochSeconds) {
    const n = number(epochSeconds);
    if (n === null) return null;
    const d = new Date(n * 1000);
    const two = v => String(v).padStart(2, "0");
    return d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate()) + " " + two(d.getHours()) + ":" + two(d.getMinutes());
  }
  const recordingRows = list => (list || []).map(row => [row.id, shown(row.frames), bytes(row.size_bytes), when(row.modified_epoch)]);
  const startOutcomes = {
    started: "Server reported start",
    refused: "Server refused",
    failed: "Start failed",
    unanswered: "Unanswered",
  };
  const validAttempt = row => isRecord(row) && text(row.name) && Number.isSafeInteger(row.requested_at);

  function stopWording(recording, notice) {
    if (notice) {
      const last = recording ? "Last reported name: " + recording.id + ". RuView cannot confirm it is still active. " : "";
      return { button: "Stop active recording", note: last + notice };
    }
    if (!recording) {
      return { button: "Stop recording", note: "The server cannot say whether it is recording. Stop ends whichever recording is active on it." };
    }
    return recording.startedHere ?
      { button: "Stop " + recording.id, note: "Recording " + recording.id + ", started here. The server stops whichever recording is active." } :
      { button: "Stop " + recording.id, note: "The server reported " + recording.id + ", which was not started here. Stop ends whichever recording is active." };
  }

  function recorderOutcome(reply, started, notice) {
    if (!isRecord(reply) || flag(reply.success) === null) return UNREADABLE;
    if (reply.success === true) {
      const name = text(reply.recording_id) || "";
      if (!started) return "Stopped " + name + (number(reply.duration_secs) === null ? "." : " after " + reply.duration_secs + " seconds.");
      return "Recording " + name + "." + (text(reply.watermark) ? " The server marks it " + reply.watermark + "." : "");
    }
    const said = text(reply.error);
    if (said === "recording already in progress" && text(reply.recording_id)) {
      if (notice) return "The server reported that it was already recording " + reply.recording_id + ".";
      return "The server is already recording " + reply.recording_id + ". Stop that one first.";
    }
    return said ? "The server said: " + said : "The server refused and gave no reason.";
  }

  // A failed capability check doesn't establish that an operation is unavailable.
  const operationKey = "Available means a read succeeded or the server advertised the command in its Allow header. " +
    "Unavailable means the server returned 404. Unknown means the check was inconclusive.";

  function walkthrough(doc) {
    const topic = doc.createElement("details");
    const title = doc.createElement("summary");
    title.textContent = "RuView walkthrough";
    topic.appendChild(title);
    const steps = doc.createElement("ol");
    steps.className = "field-note";
    const setup = doc.createElement("li");
    setup.textContent = "Start your RuView server. To try a simulation instead, run this Docker command on the computer running Cyber Controller. " +
      "Keep it on 127.0.0.1 because it allows access without a token.";
    const example = doc.createElement("pre");
    example.className = "mono ruview-command";
    example.textContent = SIMULATED;
    setup.appendChild(example);
    steps.appendChild(setup);
    for (const step of [
      "In RuView, enter the server address and a token if required. For the simulation, use http://127.0.0.1:3000 and leave the token blank.",
      "To keep a separate profile, enter a new profile name. Choose Save. To switch back, select a saved profile and choose Use profile.",
      "Wait for the connection message. Check Source and the age of the latest reading. The example should say Simulation. If readings go stale, check that the server is still running.",
      "Choose Check server operations. It tests reads and asks about commands without running them. " + operationKey,
      "In Recordings, check support for Start and Stop before you record. The server can still refuse a command.",
      "For calibration, choose an attached node. The simulation has none. Use Check calibration to read the measured state.",
    ]) {
      const item = doc.createElement("li");
      item.textContent = step;
      steps.appendChild(item);
    }
    topic.appendChild(steps);
    return topic;
  }

  function mount(doc, root, deps) {
    const el = (tag, className, content) => {
      const node = doc.createElement(tag);
      if (className) node.className = className;
      if (content !== undefined) node.textContent = content;
      return node;
    };
    const view = { loading: true, configured: false, reachable: false, problem: null, info: null, status: null,
      latest: null, nodes: null, vitals: null, recording: null, recordingNotice: null, readAt: null, recordings: null, recordingsProblem: null };
    // After an uncertain start or stop, the prior recorder state may
    // be wrong. Wait for a definite reply before showing it again.
    let timer = null, busy = false, running = false, announced = "", unsure = false, capabilityRequest = 0;

    function card(title, id) {
      const box = el("div", "card ruview-card");
      const heading = el("h3");
      heading.appendChild(el("span", "t", title));
      const side = el("span", "r ruview-fresh");
      heading.appendChild(side);
      box.appendChild(heading);
      if (id) box.id = id;
      return { box, side };
    }
    function field(labelText, id, type) {
      const wrap = el("div", "ruview-field");
      const label = el("label", "", labelText);
      label.htmlFor = id;
      const input = el("input", "field mono");
      input.id = id;
      input.type = type;
      input.autocomplete = "off";
      input.spellcheck = false;
      wrap.appendChild(label);
      wrap.appendChild(input);
      return { wrap, input };
    }
    function cell(row, value, tag) {
      const td = el(tag || "td");
      if (value === null || value === undefined || value === "") {
        td.appendChild(el("span", "ruview-dash", "—"));
        td.appendChild(el("span", "visually-hidden", "unknown"));
      } else td.textContent = value;
      row.appendChild(td);
    }
    function table(caption, headings) {
      const scroll = el("div", "ruview-scroll");
      scroll.tabIndex = 0;
      scroll.setAttribute("role", "region");
      scroll.setAttribute("aria-label", caption);
      const tableEl = el("table");
      if (headings) {
        const head = el("thead"), row = el("tr");
        headings.forEach(h => row.appendChild(el("th", "", h)));
        head.appendChild(row);
        tableEl.appendChild(head);
      }
      const body = el("tbody");
      tableEl.appendChild(body);
      scroll.appendChild(tableEl);
      return { scroll, body };
    }
    function fill(shownTable, rows, labelled) {
      const body = shownTable.body;
      shownTable.scroll.hidden = rows.length === 0;      // no headings over nothing
      body.textContent = "";
      rows.forEach(values => {
        const row = el("tr");
        values.forEach((value, at) => cell(row, value, labelled && at === 0 ? "th" : "td"));
        body.appendChild(row);
      });
    }

    // A saved profile can refer to a server on another machine.
    const server = card("Server");
    const form = el("form", "ruview-form");
    const address = field("RuView server address", "ruview-url", "text");
    address.input.placeholder = "http://127.0.0.1:8080";
    const profileWrap = el("div", "ruview-field");
    const profileLabel = el("label", "", "Profile name");
    profileLabel.htmlFor = "ruview-profile";
    const profileInput = el("textarea", "field mono");
    profileInput.id = "ruview-profile";
    profileInput.rows = 1;
    profileWrap.appendChild(profileLabel);
    profileWrap.appendChild(profileInput);
    const profileList = el("select", "field", "");
    profileList.setAttribute("aria-label", "Saved RuView profiles");
    const useProfile = el("button", "btn sm", "Use profile");
    useProfile.type = "button";
    const token = field("Token, if the server wants one", "ruview-token", "password");
    const save = el("button", "btn sm", "Save");
    save.type = "submit";
    form.appendChild(profileWrap);
    form.appendChild(profileList);
    form.appendChild(useProfile);
    form.appendChild(address.wrap);
    form.appendChild(token.wrap);
    form.appendChild(save);
    const connection = el("div", "kv ruview-connection");
    connection.setAttribute("role", "status");
    connection.setAttribute("aria-live", "polite");
    const formNote = el("div", "footnote ruview-form-note");
    formNote.setAttribute("role", "status");
    const intro = el("div", "ruview-intro");
    intro.appendChild(el("p", "", "RuView is a Wi-Fi sensing server that you run yourself, on this computer or on your network. " +
      "It reads signal data from Wi-Fi hardware and reports presence and motion, and breathing and heart rate once it is calibrated. " +
      "This view shows what your server reports and lets you record and calibrate."));
    const guide = walkthrough(doc);
    server.box.appendChild(form);
    server.box.appendChild(formNote);
    server.box.appendChild(connection);
    server.box.appendChild(intro);
    server.box.appendChild(guide);

    const capabilities = card("Server operations");
    const checkCapabilities = el("button", "btn sm", "Check server operations");
    checkCapabilities.type = "button";
    const capabilityNote = el("div", "footnote");
    capabilityNote.setAttribute("role", "status");
    const capabilityTable = table("Server operations", ["Operation", "Kind", "Availability"]);
    capabilities.box.appendChild(checkCapabilities);
    capabilities.box.appendChild(capabilityNote);
    capabilities.box.appendChild(capabilityTable.scroll);

    const catalog = card("Models and LoRA profiles");
    const refreshCatalog = el("button", "btn sm", "Refresh catalog");
    refreshCatalog.type = "button";
    const catalogNote = el("div", "footnote");
    catalogNote.setAttribute("role", "status");
    const inspect = el("select", "field");
    inspect.setAttribute("aria-label", "Inspect catalog entry");
    const catalogTable = table("Available catalog entries", ["Type", "Name", "Size", "Last modified"]);
    catalog.box.appendChild(refreshCatalog);
    catalog.box.appendChild(catalogNote);
    catalog.box.appendChild(inspect);
    catalog.box.appendChild(catalogTable.scroll);
    let catalogRequest = 0;
    let entries = [];

    function showCatalog(note, rows = []) {
      catalogNote.textContent = note;
      entries = rows;
      inspect.hidden = rows.length === 0;
      inspect.textContent = "";
      const all = el("option", "", "Inspect all available entries");
      all.value = "";
      inspect.appendChild(all);
      rows.forEach(([kind, name], index) => {
        const option = el("option", "", kind + " · " + name);
        option.value = String(index);
        inspect.appendChild(option);
      });
      inspect.value = "";
      fill(catalogTable, rows, false);
    }
    inspect.addEventListener("change", () => {
      const row = entries[inspect.value];
      fill(catalogTable, row ? [row] : entries, false);
    });

    function showCatalogReply(reply) {
      const models = Array.isArray(reply.models) ? reply.models.filter(row => text(row?.id)) : null;
      const profiles = Array.isArray(reply.profiles) ? reply.profiles.filter(row => text(row?.name)) : null;
      const active = text(reply.active);
      const modelsPartial = reply.models_partial || models?.length !== reply.models?.length;
      const profilesPartial = reply.profiles_partial || profiles?.length !== reply.profiles?.length;
      let selection = "the model selection was unknown.";
      if (reply.active_known === true && reply.active === null) selection = "no model was selected.";
      if (reply.active_known === true && active) {
        const absent = models && !modelsPartial && !models.some(row => row.id === active);
        selection = "the selected model was " + active + (absent ? " (not listed)." : ".");
      }
      function availability(label, rows, partial) {
        if (!rows) return "The " + label + " list was unavailable.";
        if (partial) return "The " + label + " list was incomplete (" + rows.length + " shown).";
        return "RuView listed " + rows.length + " " + label + (rows.length === 1 ? "." : "s.");
      }
      const note = ["At the last check,", selection, "RuView does not report the selected LoRA profile.",
        availability("model", models, modelsPartial), availability("LoRA profile", profiles, profilesPartial)];
      const rows = (models || []).map(row => ["Model", row.id, bytes(row.size_bytes), when(row.modified_epoch)]);
      for (const row of profiles || []) rows.push(["LoRA profile", row.name, null, null]);
      showCatalog(note.join(" "), rows);
    }

    // Source and freshness answer different questions.
    const source = card("Source");
    const sourceLine = el("div", "kv ruview-source");
    const sourceNote = el("div", "footnote");
    source.box.appendChild(sourceLine);
    source.box.appendChild(sourceNote);

    // Keep measurements from the same read together.
    const latest = card("Latest reading");
    const latestNoteEl = el("div", "footnote");
    const latestTable = table("Latest reading");
    latest.box.appendChild(latestNoteEl);
    latest.box.appendChild(latestTable.scroll);
    const nodes = card("Nodes");
    const nodesNote = el("div", "footnote");
    const nodesTable = table("Nodes", ["Node", "Status", "Last frame", "Signal", "Motion", "People", "Position"]);
    nodes.box.appendChild(nodesNote);
    nodes.box.appendChild(nodesTable.scroll);
    const vitals = card("Vital signs");
    const vitalsNoteEl = el("div", "footnote");
    const vitalsTable = table("Vital signs");
    vitals.box.appendChild(vitalsNoteEl);
    vitals.box.appendChild(vitalsTable.scroll);

    const pose = card("Pose");
    const poseNote = el("div", "footnote");
    const poseTable = table("Pose", ["Person", "Pose", "Zone", "Confidence", "Keypoints"]);
    const details = el("details");
    const keypoints = table("Pose keypoints", ["Person", "Keypoint", "X", "Y", "Confidence"]);
    details.appendChild(el("summary", "", "Keypoints in image coordinates"));
    details.appendChild(keypoints.scroll);
    pose.box.appendChild(poseNote);
    pose.box.appendChild(poseTable.scroll);
    pose.box.appendChild(details);

    const training = card("Model training");
    const trainingNote = el("div", "footnote");
    const trainingTable = table("Model training");
    training.box.appendChild(trainingNote);
    training.box.appendChild(trainingTable.scroll);

    const calibration = card("Calibration");
    const calibrationNode = el("select", "field");
    calibrationNode.setAttribute("aria-label", "Calibration node");
    const begin = el("button", "btn sm", "Start calibration");
    const finish = el("button", "btn sm", "Finish calibration");
    const check = el("button", "btn sm", "Check calibration");
    const outcome = el("div", "footnote");
    const measurement = el("div", "kv");
    outcome.setAttribute("role", "status");
    measurement.setAttribute("role", "status");
    calibration.box.appendChild(el("p", "footnote", "Choose a node and keep the room empty during capture. " +
      "Check progress, then finish when both minimums are met. An acknowledgement alone does not confirm calibration."));
    calibration.box.appendChild(calibrationNode);
    for (const button of [begin, finish, check]) {
      button.type = "button";
      calibration.box.appendChild(button);
    }
    calibration.box.appendChild(outcome);
    calibration.box.appendChild(measurement);
    let profileRevision = 0, capture = null, listedNodes = null;

    function calibrationControls() {
      const ids = !view.loading && view.reachable && view.nodes ?
        view.nodes.map(node => node.node_id).filter(id => Number.isInteger(id) && id >= 0 && id <= 255) : [];
      if (listedNodes !== ids.join(",")) {
        listedNodes = ids.join(",");
        const selected = calibrationNode.value;
        calibrationNode.textContent = "";
        calibrationNode.appendChild(el("option", "", ids.length ? "Choose a node" : "No nodes available")).value = "";
        ids.forEach(id => { calibrationNode.appendChild(el("option", "", "Node " + id)).value = String(id); });
        calibrationNode.value = ids.some(id => String(id) === selected) ? selected : "";
      }
      begin.disabled = check.disabled || !calibrationNode.value;
      finish.disabled = check.disabled || !capture;
    }
    calibrationNode.addEventListener("change", calibrationControls);

    // Exact names can collide with recordings started elsewhere.
    const recordings = card("Recordings");
    const recorder = el("form", "ruview-form");
    const name = field("Name for a new recording", "ruview-recording-id", "text");
    const exact = field("Use this exact name", "ruview-recording-exact", "checkbox");
    const fitLimit = () => { name.input.maxLength = nameLimit(exact.input.checked); };
    const nameNote = el("div", "footnote", "Up to " + nameLimit(false) + " characters, or " + nameLimit(true) +
      " with Use this exact name. Blanks at the ends are removed.");
    const exactNote = el("div", "footnote", "Without it, the app adds _ and six characters that no recording on the " +
      "server's list has. A recording another program starts under that same name between the app's look at the list " +
      "and the start can still be written over: only the server could rule that out. " +
      "With it, the name goes as typed, and a name already on the list is refused. If another program records under " +
      "that name at the same moment, the server writes over that recording and still answers that it started.");
    const start = el("button", "btn sm", "Start");
    start.type = "submit";
    const redraw = el("button", "btn sm", "New ending");
    redraw.type = "button";
    const preview = el("div", "kv mono");
    preview.id = "ruview-recording-preview";
    preview.setAttribute("role", "status");
    let proposal = null;
    let noEnding = false, historyBlocked = false;
    function previewName() {
      fitLimit();
      const id = (name.input.value || "").trim();
      const fits = id.length > 0 && id.length <= name.input.maxLength;
      redraw.hidden = !fits || exact.input.checked;
      if (!fits) proposal = null;
      else if (exact.input.checked) proposal = { id, exact: true };
      else proposal = suggestName(id, view.recordings, proposal);
      noEnding = fits && !proposal;
      start.disabled = noEnding || historyBlocked;
      preview.textContent = proposal ? "Proposed name: " + proposedName(proposal) : "";
      if (noEnding) preview.textContent = "No unused ending found. Choose New ending to try again.";
    }
    name.input.addEventListener("input", previewName);
    exact.input.addEventListener("change", previewName);
    redraw.addEventListener("click", previewName);
    const stop = el("button", "btn sm", "Stop recording");
    stop.type = "button";
    const refresh = el("button", "btn sm", "Refresh list");
    refresh.type = "button";
    recorder.appendChild(name.wrap);
    recorder.appendChild(exact.wrap);
    recorder.appendChild(redraw);
    recorder.appendChild(start);
    recorder.appendChild(stop);
    recorder.appendChild(refresh);
    const stopNote = el("div", "footnote");
    stopNote.id = "ruview-stop-note";
    const recorderAvailability = el("div", "footnote");
    recorderAvailability.id = "ruview-recorder-availability";
    const capacity = el("div", "kv");
    capacity.id = "ruview-recording-capacity";
    capacity.setAttribute("role", "status");
    start.setAttribute("aria-describedby", preview.id + " " + recorderAvailability.id + " " + capacity.id);
    stop.setAttribute("aria-describedby", stopNote.id + " " + recorderAvailability.id);
    const recorderStatus = el("div", "kv ruview-recorder-status");
    recorderStatus.setAttribute("role", "status");
    const recordingsNote = el("div", "footnote");
    const recordingsTable = table("Recordings", ["Name", "Frames", "Size", "Last written"]);
    recordings.box.appendChild(recorder);
    recordings.box.appendChild(stopNote);
    recordings.box.appendChild(preview);
    recordings.box.appendChild(recorderAvailability);
    recordings.box.appendChild(nameNote);
    recordings.box.appendChild(exactNote);
    recordings.box.appendChild(recorderStatus);
    recordings.box.appendChild(el("h4", "", "Recordings reported by RuView"));
    recordings.box.appendChild(recordingsNote);
    recordings.box.appendChild(recordingsTable.scroll);
    recordings.box.appendChild(el("div", "footnote", "Recordings are removed on the server. This server version cannot delete one on request."));

    const history = card("Local recording requests");
    history.box.hidden = true;
    const historyTable = table("Local Start requests", ["Requested name", "Requested at", "Outcome"]);
    const refreshHistory = el("button", "btn sm", "Refresh local history");
    refreshHistory.type = "button";
    refreshHistory.addEventListener("click", loadHistory);
    history.box.appendChild(capacity);
    history.box.appendChild(el("div", "footnote", "This app keeps Start requests across all servers, including failed " +
      "and unanswered requests. An unanswered request may have started a recording. " +
      "The app saves no recording files here. Only RuView can report which files it holds."));
    history.box.appendChild(refreshHistory);
    history.box.appendChild(historyTable.scroll);

    const live = [source, latest, nodes, vitals];
    const grid = el("div", "ruview-grid");
    [server, capabilities, catalog, source, latest, nodes, calibration, vitals, pose, training, recordings, history].forEach(c => grid.appendChild(c.box));
    root.appendChild(grid);

    function showOperations(note, operations = []) {
      const status = row => ["available", "unavailable"].includes(row?.status) ? row.status : "unknown";
      const command = name => status(operations.find(row => row.kind === "command" && row.name === name));
      fill(capabilityTable, operations.map(row => [text(row.name), text(row.kind), status(row)]), false);
      capabilityNote.textContent = note;
      recorderAvailability.textContent = operations.length ?
        "At the last check, Start recording was " + command("Start recording") + " and Stop recording was " + command("Stop recording") + "." :
        note;
    }
    function resetOperations() {
      profileRevision += 1;
      previewName();
      Object.assign(view, { pose: null, training: null, adaptive: null });
      details.open = false;
      capture = null;
      check.disabled = false;
      outcome.textContent = "";
      measurement.textContent = "Calibration has not been checked.";
      capabilityRequest += 1;
      showOperations("Choose Check server operations to check support without running commands.");
      catalogRequest += 1;
      showCatalog("Refresh to inspect entries without changing the server selection.");
    }
    resetOperations();

    function render() {
      const line = connectionLine(view);
      if (line !== announced) { connection.textContent = line; announced = line; }
      intro.hidden = view.loading || view.configured;
      capabilities.box.hidden = !view.configured;
      catalog.box.hidden = !view.configured;
      const connected = view.configured && view.readAt !== null;
      [...live, calibration, pose, training, recordings].forEach(c => { c.box.hidden = !view.configured; });
      calibrationControls();
      const fresh = freshness(view.readAt, deps.now());
      function showAge(c, available) {
        c.side.textContent = available ? fresh.text : "";
        c.box.classList.toggle("ruview-stale", available && fresh.stale);
      }
      live.forEach(c => showAge(c, connected));
      showAge(pose, !!view.pose);
      showAge(training, !!(view.training || view.adaptive));
      const label = sourceLabel(view.status && view.status.source_state);
      sourceLine.textContent = view.status ? label.label + (label.raw !== null ? " (" + label.raw + ")" : "") : "—";
      sourceLine.classList.toggle("ruview-live", !!view.status && label.live && !fresh.stale);
      const reading = view.status && text(view.status.source);
      sourceNote.textContent = view.status ? (reading ? "The server reads from: " + reading + "." : "The server did not name what it reads from.") : "";
      latestNoteEl.textContent = view.reachable || view.latest ? latestNote(view.latest) : "";
      fill(latestTable, latestRows(view.latest), true);
      const nodeList = nodeRows(view.nodes);
      nodesNote.textContent = view.nodes === null ? (connected ? "The server did not give its nodes." : "") :
        nodeList.length ? "" : "The server lists no nodes. A simulated source has none.";
      fill(nodesTable, nodeList, false);
      vitalsNoteEl.textContent = connected ? vitalsNote(view.vitals) : "";
      fill(vitalsTable, vitalRows(view.vitals), true);
      const poses = view.pose && poseRows(view.pose);
      poseNote.textContent = poses ? poses.note : connected ? "The server did not report pose data." : "";
      fill(poseTable, poses ? poses.people : [], false);
      fill(keypoints, poses ? poses.points : [], false);
      details.hidden = !poses || !poses.points.length;
      const hasTraining = view.training || view.adaptive;
      trainingNote.textContent = connected && !hasTraining ? "The server did not report training results." : "";
      fill(trainingTable, hasTraining ? trainingRows(view.training, view.adaptive) : [], true);
      const wording = stopWording(view.recording, view.recordingNotice);
      stop.textContent = wording.button;
      stopNote.textContent = wording.note;
      const list = recordingRows(view.recordings);
      recordingsNote.textContent = view.recordingsProblem ? view.recordingsProblem.message :
        view.recordings === null ? "" : list.length ? "" : "The server has no recordings.";
      fill(recordingsTable, list, false);
    }

    const headers = { "Content-Type": "application/json", "X-CSRF-Token": deps.csrf };
    const getJSON = (path, onResponse) => deps.fetch(path, { credentials: "same-origin" }).then(r => {
      if (onResponse) onResponse(r);
      return r.json();
    });
    const postJSON = (path, body) => deps.fetch(path, { method: "POST", credentials: "same-origin", headers, body: JSON.stringify(body || {}) })
      .then(r => r.json().then(data => ({ ok: r.ok, data })));

    async function checkCalibration(command) {
      if (check.disabled) return;
      const revision = profileRevision;
      check.disabled = true;
      calibrationControls();
      measurement.textContent = "Checking calibration…";
      if (command) {
        outcome.textContent = "Requesting " + command + "…";
        let result;
        try {
          result = command === "start" ?
            await postJSON("/api/ruview/calibration/start", { node_id: Number(calibrationNode.value) }) :
            await postJSON("/api/ruview/calibration/stop", { capture });
        } catch {
          result = null;
        }
        if (revision !== profileRevision) return;
        const ack = result?.data?.acknowledged;
        if (ack === true && result.ok) outcome.textContent = "RuView acknowledged the " + command + " request.";
        else if (ack === false) outcome.textContent = text(result.data.error) || "RuView refused the " + command + " request.";
        else outcome.textContent = "The " + command + " request may have reached RuView. Its outcome is unknown.";
      }
      capture = null;
      try {
        const state = await getJSON("/api/ruview/calibration/status");
        if (revision !== profileRevision) return;
        if (!["none", "uncalibrated", "collecting", "fresh", "stale", "expired"].includes(state?.status)) {
          throw new Error(UNREADABLE);
        }
        const nodes = Array.isArray(state.source_node_ids) ? state.source_node_ids.filter(Number.isInteger) : [];
        const value = n => shown(n) || "unknown";
        measurement.textContent = "Last measured state: " + state.status + "." +
          (nodes.length ? " Nodes: " + nodes.join(", ") + "." : "") +
          (state.status === "none" ? "" : " Frames: " + value(state.frame_count) + " (minimum " + value(state.min_frames) +
            "). Seconds: " + value(state.elapsed_s) + " (minimum " + value(state.min_duration_s) + ").");
        if (["collecting", "uncalibrated"].includes(state.status)) capture = text(state.capture);
      } catch {
        if (revision === profileRevision) measurement.textContent = "Measured calibration state unknown. Check again.";
      }
      if (revision === profileRevision) {
        check.disabled = false;
        calibrationControls();
      }
    }
    begin.addEventListener("click", () => { if (!begin.disabled) checkCalibration("start"); });
    finish.addEventListener("click", () => { if (!finish.disabled) checkCalibration("finish"); });
    check.addEventListener("click", () => checkCalibration());

    function showProfiles(reply) {
      const names = Array.isArray(reply.profiles) ? reply.profiles.filter(name => typeof name === "string") : [];
      profileList.textContent = "";
      profileList.appendChild(el("option", "", "Choose a saved profile"));
      names.forEach(name => {
        const option = el("option", "", name);
        option.value = name;
        profileList.appendChild(option);
      });
      profileList.value = text(reply.active) || "";
      profileInput.value = text(reply.active) || "";
      profileList.hidden = useProfile.hidden = names.length === 0;
    }

    function take(reply) {
      const next = parseState(reply);
      if (view.loading && !next.configured) guide.open = true;
      if (view.configured && !next.configured) resetOperations();
      view.loading = false;
      view.configured = next.configured;
      view.reachable = next.reachable;
      view.problem = next.problem;
      view.recording = unsure ? null : next.recording;
      view.recordingNotice = text(reply.recording_notice);
      if (!next.configured) {
        Object.assign(view, { info: null, status: null, latest: null, nodes: null, vitals: null, readAt: null, recordings: null, recordingsProblem: null });
      } else if (next.reachable) {
        // Missing fields must not retain values from a previous reading.
        Object.assign(view, { info: next.info, status: next.status, latest: next.latest, nodes: next.nodes, vitals: next.vitals,
          pose: next.pose, training: next.training, adaptive: next.adaptive, readAt: deps.now() });
      }
    }
    function poll() {
      timer = null;
      if (!running || busy) return;
      busy = true;
      const revision = profileRevision;
      getJSON("/api/ruview/state").then(reply => {
        if (revision === profileRevision) take(reply);
      }).catch(() => {
        if (revision !== profileRevision) return;
        view.loading = false;
        view.problem = { kind: "app", message: "This page could not read the app. The values shown are the last ones read." };
        view.reachable = false;
      }).then(() => {
        busy = false;
        render();
        if (running) timer = deps.setTimeout(poll, POLL_MS);
      });
    }
    let historyRequest = 0;
    async function loadHistory() {
      const revision = ++historyRequest;
      history.box.hidden = false;
      try {
        const reply = await getJSON("/api/ruview/recordings?local=1");
        if (revision !== historyRequest) return;
        const { requests, limit, remaining, last_refusal: refusal } = reply;
        if (!Array.isArray(requests) || !Number.isSafeInteger(limit) || limit < 1 ||
            remaining !== limit - requests.length || remaining < 0 ||
            (refusal != null && (remaining !== 0 || !validAttempt(refusal))) ||
            !requests.every(row => validAttempt(row) && (row.outcome === undefined ||
              (typeof row.outcome === "string" && Object.hasOwn(startOutcomes, row.outcome))))) {
          throw new Error(UNREADABLE);
        }
        historyBlocked = remaining === 0;
        capacity.textContent = requests.length + " of " + limit + " Start requests kept. " +
          (historyBlocked ? "No space left. Start is unavailable." : remaining + " remaining.");
        if (refusal) {
          capacity.textContent += " Last local refusal at " + when(refusal.requested_at) +
            ". Start for " + refusal.name + " was not sent.";
        }
        fill(historyTable, requests.map(row => [
          row.name, when(row.requested_at), startOutcomes[row.outcome] || "Outcome unknown",
        ]).reverse(), false);
      } catch {
        if (revision !== historyRequest) return;
        historyBlocked = true;
        capacity.textContent = "Local history is unavailable. Refresh it before starting a recording.";
        fill(historyTable, [], false);
      }
      start.disabled = noEnding || historyBlocked;
    }
    function loadRecordings() {
      return getJSON("/api/ruview/recordings").then(parseRecordings).then(reply => {
        view.recordings = reply.recordings;
        view.recordingsProblem = reply.problem;
      }).catch(() => { view.recordingsProblem = { kind: "app", message: UNREADABLE }; }).then(render);
    }
    function loadConfig() {
      return getJSON("/api/ruview/config", response => {
        if (response.headers?.get("X-RuView-Local-History") === "1") loadHistory();
      }).then(reply => {
        if (!isRecord(reply)) return;
        address.input.value = text(reply.url) || "";
        token.input.value = reply.token_set === true ? MASK : "";
        showProfiles(reply);
      }).catch(() => {});
    }

    form.addEventListener("submit", event => {
      event.preventDefault();
      formNote.textContent = "Saving…";
      const profileName = profileInput.value.trim();
      const sent = { url: address.input.value, token: token.input.value };
      if (profileName && sent.url.trim()) sent.name = profileName;
      postJSON("/api/ruview/config", sent).then(result => {
        if (!result.ok) { formNote.textContent = text(result.data && result.data.error) || "The address could not be saved."; return; }
        address.input.value = text(result.data.url) || "";
        token.input.value = result.data.token_set === true ? MASK : "";
        showProfiles(result.data);
        const problem = text(result.data.problem);
        const runOnly = result.data.run_only === true;
        formNote.textContent = runOnly ?
          "In use now, but not written to disk. This change will be lost when the app closes. " + (problem || "") :
          (problem ? (address.input.value ? "Saved." : "Saved. Address cleared.") + " " + problem :
            address.input.value ? "Saved." : "Cleared.");
        formNote.style.color = runOnly ? "var(--red)" : "";
        Object.assign(view, { loading: true, readAt: null, recordings: null, recordingsProblem: null });
        resetOperations();
        render();
        if (timer !== null) deps.clearTimeout(timer);
        poll();
        if (address.input.value) loadRecordings();
      }).catch(() => { formNote.textContent = "The address could not be saved."; });
    });
    useProfile.addEventListener("click", () => {
      if (!profileList.value) return;
      postJSON("/api/ruview/profile/select", { name: profileList.value }).then(result => {
        if (!result.ok) { formNote.textContent = text(result.data.error) || "The profile could not be selected."; return; }
        address.input.value = text(result.data.url) || "";
        token.input.value = result.data.token_set === true ? MASK : "";
        showProfiles(result.data);
        formNote.textContent = result.data.run_only === true ? "In use now, but not written to disk." : "Profile selected.";
        Object.assign(view, { loading: true, readAt: null, recordings: null, recordingsProblem: null });
        resetOperations();
        render();
        if (timer !== null) deps.clearTimeout(timer);
        poll();
        loadRecordings();
      }).catch(() => { formNote.textContent = "The profile could not be selected."; });
    });
    checkCapabilities.addEventListener("click", () => {
      const requestId = ++capabilityRequest;
      showOperations("Checking server operations…");
      getJSON("/api/ruview/capabilities").then(reply => {
        if (requestId !== capabilityRequest) return;
        if (!Array.isArray(reply.operations)) throw new Error(UNREADABLE);
        const operations = reply.operations.filter(isRecord);
        if (!operations.length) throw new Error(UNREADABLE);
        showOperations(operationKey, operations);
      }).catch(() => {
        if (requestId === capabilityRequest) showOperations("The app could not check this server's operations.");
      });
    });
    refreshCatalog.addEventListener("click", () => {
      const requestId = ++catalogRequest;
      showCatalog("Reading the catalog…");
      getJSON("/api/ruview/catalog").then(reply => {
        if (requestId !== catalogRequest) return;
        if (!isRecord(reply) || reply.error) throw new Error(UNREADABLE);
        showCatalogReply(reply);
      }).catch(() => {
        if (requestId === catalogRequest) showCatalog("The app could not read the catalog.");
      });
    });
    function doubt() {
      unsure = true;
      view.recording = null;
      render();
      if (timer !== null) deps.clearTimeout(timer);
      poll();
      return loadRecordings();
    }
    function recorderCall(path, body, started) {
      recorderStatus.textContent = started ? "Starting…" : "Stopping…";
      if (started && body.exact) {
        exact.input.checked = false;
        if (proposal) previewName();
        else fitLimit();
      }
      const draft = proposal;
      postJSON(path, body).then(result => {
        if (started && !history.box.hidden) loadHistory();
        const data = result.data;
        // A failure that may have started or stopped a recording carries what the app now knows of it.
        const unknown = !result.ok && isRecord(data) && "recording" in data;
        if (!result.ok && !unknown) { recorderStatus.textContent = text(data && data.error) || "The server could not be asked."; return; }
        recorderStatus.textContent = (unknown ? text(data.error) || UNREADABLE : recorderOutcome(data, started, view.recordingNotice)) +
          (text(data.note) && data.note !== view.recordingNotice ? " " + data.note : "");
        if (started && data.success === true && draft === proposal && name.input.value.trim() === body.id) {
          name.input.value = "";
          previewName();
        }
        if (unknown) return doubt();
        unsure = false;
        const known = part(data.recording);
        view.recording = known && text(known.id) ? { id: known.id, startedHere: known.started_here === true, watermark: text(known.watermark) } : null;
        render();
        return loadRecordings();
      }, () => {
        // The server may have acted even if its reply was lost or unreadable.
        if (started && !history.box.hidden) loadHistory();
        if (!started) {
          recorderStatus.textContent = LOST + " The recording may have stopped. Press Stop again to stop whatever the server is recording then.";
          return doubt();
        }
        const sent = body.exact || body.ending ? "\"" + proposedName(body) + "\"" : "under a name that starts with \"" + body.id + "_\"";
        recorderStatus.textContent = LOST + " The server may have begun recording " + sent + ". Refresh the list of recordings before you start again.";
        return doubt();
      });
    }
    recorder.addEventListener("submit", event => {
      event.preventDefault();
      if (start.disabled) return;
      const typed = name.input.value.trim();
      if (typed.length > nameLimit(exact.input.checked)) {
        recorderStatus.textContent = exact.input.checked ? "A recording name can have up to " + nameLimit(true) + " characters." :
          "With the seven characters the app adds, a name can have up to " + nameLimit(false) + " characters. " +
          "Shorten it, or tick Use this exact name.";
        return;
      }
      if (proposal && (proposal.id !== typed || !!proposal.exact !== !!exact.input.checked)) {
        previewName();
        return;
      }
      const request = proposal || (exact.input.checked ? { id: typed, exact: true } : { id: typed });
      recorderCall("/api/ruview/recording/start", request, true);
    });
    stop.addEventListener("click", () => recorderCall("/api/ruview/recording/stop", {}, false));
    refresh.addEventListener("click", () => {
      loadRecordings();
      if (!history.box.hidden) loadHistory();
    });

    function syncVisibility() {
      const visible = deps.visible();
      if (visible && !running) {
        running = true;
        loadConfig().then(() => { poll(); loadRecordings(); });
      } else if (!visible && running) {
        running = false;
        if (timer !== null) { deps.clearTimeout(timer); timer = null; }
      }
    }
    render();
    return { syncVisibility, render, view: () => view };
  }

  return {
    POLL_MS, STALE_MS, MASK, parseState, parseRecordings, sourceLabel, freshness, connectionLine, shown,
    latestRows, latestNote, nodeRows, vitalRows, vitalsNote, recordingRows, stopWording, recorderOutcome, bytes, when, walkthrough, mount,
  };
});
