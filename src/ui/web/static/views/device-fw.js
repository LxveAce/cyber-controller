window.CCViews = window.CCViews || {};
window.CCViews["device-fw"] = function (ctx) {
  "use strict";
  const {
    replacePickerRows, devicePickerRow, getJSON, appendLine, ensureSocket, postJSON,
    notifyDesktop
  } = ctx;

  // ── firmware card: how a flash ended ──
  // The final event decides the card's words. `note` is the desktop notification title.
  function flashEnding(d) {
    if (d.success === true && d.wrote === true) {
      if (d.verified === true) {
        return { text: "✔ Flashed and verified", cls: "ok", note: "Flash complete" };
      }
      if (/^Copied to .+\. The app cannot see whether the board took the file\.$/.test(d.message)) {
        return { text: "File copied. Board acceptance unknown", cls: "ok", note: "File copied" };
      }
      // Only esptool names a chip on success. A tool's exit code confirms no board contents.
      if (d.chip === "") {
        return { text: "Tool finished. Board contents unverified", cls: "ok", note: "Tool finished",
                 detail: "The tool finished without reporting an error. The app did not verify the board." };
      }
      return { text: "✔ Flashed", cls: "ok", note: "Flash complete",
               hint: "The write finished. The app did not verify the board contents." };
    }
    if (d.success === false && d.wrote === false && d.verified === false &&
        d.choose_from && d.choose_from.length) {
      return { text: "Choose the build for your board, then press Flash", cls: "", note: "Choose a build",
               choose: true };
    }
    if (d.success === false && d.wrote === false && d.verified === false) {
      return { text: "✖ Nothing was written", cls: "er", note: "Nothing was written" };
    }
    return { text: "⚠ Write may have happened. Check the board before retrying", cls: "er",
             note: "Write may have happened. Check the board before retrying" };
  }

  const buildPickers = new WeakMap();
  function offerBuilds(select, builds, chip) {
    buildPickers.get(select).show({ variants: builds, chip: chip, restricted: true });
    select.focus();
  }
  // The card compares a version read from the board once the release list arrives.
  let releaseListed = function () {};

  function buildFacts(build, chip) {
    const label = build.label ? build.name + " — " + build.label : build.name;
    const language = build.language || (/(?:^|[. _-])pt[-_]br(?:$|[. _-])/i.test(label) ? "Brazilian Portuguese" :
      /portugu[eê]s/i.test(label) ? "Portuguese" : "");
    const mode = build.mode || (/(?:^|[. _-])node[-_ ](?:mode|relay)\b/i.test(label) ? "Node relay" :
      /-rid\.bin$/i.test(build.name) ? "Detector" : "");
    return [label, build.chip || chip, language, mode, build.kept];
  }

  function initBuildPicker(select) {
    const row = select.parentElement;
    const details = row?.querySelector(".fw-builds");
    const filter = row?.querySelector(".fw-filter");
    const count = row?.querySelector(".fw-count");
    const table = row?.querySelector(".fw-table");
    const body = row?.querySelector(".fw-options");
    const status = row?.querySelector(".fw-lookup");
    const retry = row?.querySelector(".fw-retry");
    let choices = [];
    let retryTimer;
    let listing;

    function filterChoices() {
      const terms = filter.value.trim().toLowerCase().split(/\s+/);
      let matches = 0;
      let pinned = false;
      choices.forEach(function (choice) {
        const selected = choice.option.value === select.value;
        const match = terms.every(term => choice.search.includes(term));
        if (match) matches++;
        else if (selected) pinned = true;
        choice.tr.hidden = choice.option.hidden = !selected && !match;
        choice.button.textContent = selected ? "Selected" : "Choose";
        choice.button.disabled = selected;
      });
      table.hidden = !matches && !pinned;
      const result = matches ? matches + " of " + choices.length + " builds" : "No matching builds.";
      count.textContent = choices.length ? result + (pinned ? " Selected build also shown." : "") : "";
    }

    function addBuild(facts, option) {
      const tr = document.createElement("tr");
      facts.forEach(function (fact, index) {
        const cell = document.createElement(index ? "td" : "th");
        if (!index) cell.scope = "row";
        cell.textContent = fact || "—";
        tr.appendChild(cell);
      });
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn sm";
      button.addEventListener("click", function () {
        select.value = option.value;
        filterChoices();
        select.focus();
      });
      tr.appendChild(document.createElement("td")).appendChild(button);
      body.appendChild(tr);
      choices.push({ tr, button, option, search: facts.join(" ").toLowerCase() });
    }

    function showBuilds(data) {
      const selected = data.restricted ? "" : select.value;
      const previous = listing;
      if (data.fetched === false && previous?.variants.length) {
        data = { ...data, variants: previous.variants, asked: previous.asked };
      }
      const builds = data.variants;
      select.dataset.release = data.release || "";
      listing = data;
      const empty = data.fetched === false ? "Build list unavailable." : "No builds to choose from.";
      select.dataset.loaded = "1";
      select.innerHTML = "";
      const first = document.createElement("option");
      first.value = "";
      first.textContent = data.restricted ? "Choose a build…" :
        builds.length ? "No build chosen" : data.problem || empty;
      select.appendChild(first);
      choices = [];
      if (body) body.textContent = "";
      builds.forEach(function (build) {
        const known = data.restricted && previous?.variants.find(item => item.name === build.name);
        const facts = buildFacts(build, data.chip || known?.chip);
        const option = document.createElement("option");
        option.value = build.name;
        option.textContent = !data.chip && facts[1] ? facts[0] + " (" + facts[1] + ")" : facts[0];
        select.appendChild(option);
        if (body) addBuild(facts, option);
      });
      select.value = builds.some(build => build.name === selected) ? selected : "";
      if (document.getElementById("fw-version")?.dataset.profile === select.dataset.profile) {
        releaseListed();
      }
      if (!details) return;
      if (data.restricted) filter.value = "";
      lookupStatus(data, empty, selected && !select.value);
      filterChoices();
    }

    function lookupStatus(data, empty, selectionLost) {
      const notes = [];
      if (data.restricted) {
        notes.push(data.chip ? "Builds for " + data.chip + "." : "Builds for this firmware.");
      } else if (!data.variants.length) notes.push(empty);
      else if (data.fetched === false) notes.push("Lookup failed. Showing the previous builds.");
      if (selectionLost) notes.push("Your previous build is no longer listed.");
      if (data.asked) {
        const cached = data.not_asked || data.fetched === false;
        notes.push((cached ? "Cached list from " : "List from ") + data.asked + ".");
      }
      if (data.not_asked) notes.push("Release lookup unavailable (" + data.not_asked + ").");
      if (data.note) notes.push(data.note);
      if (data.problem) notes.push(data.problem);
      if (data.wait_until) notes.push("Retry after " + data.wait_until + ".");
      status.textContent = notes.join(" ");
      if (retryTimer) clearTimeout(retryTimer);
      retry.hidden = !data.not_asked && data.fetched !== false;
      const delay = Date.parse(data.wait_until) - Date.now();
      retry.disabled = delay > 0;
      if (retry.disabled) retryTimer = setTimeout(function () { retry.disabled = false; }, delay);
    }

    function lookupBuilds() {
      if (select.dataset.loaded === "loading" || listing?.restricted || Date.parse(listing?.wait_until) > Date.now()) return;
      select.dataset.loaded = "loading";
      if (status) status.textContent = "Looking up builds…";
      if (retry) retry.hidden = true;
      const url = "/api/variants?profile=" + encodeURIComponent(select.dataset.profile);
      getJSON(url).catch(() => null).then(function (data) {
        // A flash can narrow the choices while the release request is still in flight.
        if (select.dataset.loaded !== "loading") return;
        showBuilds(Array.isArray(data?.variants) ? data : { variants: [], fetched: false });
      });
    }

    buildPickers.set(select, { show: showBuilds, lookup: lookupBuilds });
    select.addEventListener("focus", function () { if (!select.dataset.loaded) lookupBuilds(); });
    if (!details) return;
    details.addEventListener("toggle", function () {
      if (details.open && !select.dataset.loaded) lookupBuilds();
      if (!details.open) {
        filter.value = "";
        filterChoices();
      }
    });
    filter.addEventListener("input", filterChoices);
    select.addEventListener("change", filterChoices);
    retry.addEventListener("click", lookupBuilds);
  }

  const VERSION = /^v[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}$/;
  // What the card offers for the version a board runs against the listed release. The server
  // reads a version only from a board the app knows runs Marauder, so an update is offered only
  // after it answered the read. There an older or unknown version is offered the app alone
  // first, with a full flash beside it. `refused` is why the read was refused, or "".
  function versionOffer(version, release, why, refused) {
    if (refused === "not_marauder") {
      return { text: "Version not read. The app does not know this board as a Marauder board, " +
        "so no update is offered. To put Marauder on it, flash it in full from its row." };
    }
    if (refused === "stale_read") {
      return { text: "Version not read. The connection or the board on this port changed " +
        "while it was read, so no update is offered. Read the version again." };
    }
    if (refused) {
      return { text: "Version not read. " + why + " An update needs the version read first. " +
        "A full flash sets up any board.", full: true };
    }
    // Only the board's own reply to the read offers an update. A full flash stays, with its own
    // review.
    if (!VERSION.test(version || "")) {
      return { text: "Running version unknown. " + (why || "No matching reply.") +
        " An update needs a version the board answered. A full flash sets up any board.",
        full: true };
    }
    if (!VERSION.test(release || "")) {
      return { text: "Running " + version + ". The listed release is unknown. Retry the build lookup to compare." };
    }
    const current = version.slice(1).split(".").map(Number);
    const target = release.slice(1).split(".").map(Number);
    const i = current.findIndex((part, index) => part !== target[index]);
    if (i < 0) return { text: "Running " + version + ". Up to date with the listed release." };
    if (current[i] > target[i]) {
      return { text: "Running " + version + ", newer than the listed release " + release + "." };
    }
    return { text: "Running " + version + ", older than the listed release " + release + ".",
      update: true, full: true };
  }

  // What an update writes and what it leaves, in Marauder's words for where it keeps things:
  // its settings are /settings.json on SPIFFS (esp32_marauder/settings.cpp of v1.21.1, 61-193).
  const UPDATE_WRITES = "Writes the build into the app partition that the board's own " +
    "partition table gives, and empties the data that says which slot to start, so the board " +
    "starts the new version, even one that last started another slot.";
  const UPDATE_KEEPS = "Not written: the bootloader, the partition table, NVS, the SPIFFS " +
    "partition where Marauder keeps its settings, and the SD card. Marauder adds any setting " +
    "the new version knows of when it starts.";

  function initFirmware() {
    var portsBody = document.getElementById("fw-ports");
    var portMsg = document.getElementById("fw-port-msg");
    var logEl = document.getElementById("fw-log");
    var bar = document.getElementById("fw-bar");
    if (!portsBody) return;
    var fwPort = null;
    const readVersion = document.getElementById("fw-version");
    const running = document.getElementById("fw-running");
    const updateButton = document.getElementById("fw-update");
    const fullButton = document.getElementById("fw-full");
    const updateNote = document.getElementById("fw-update-note");
    let versionRequest = 0;
    // The last version read on the selected port: { port, version, why, refused, token, board }.
    // `token` names the reading to the server, which takes an update offered from it only on the
    // connection and the board read. `board` is the port's row in the device list as it was read.
    let reading = null;
    let devices = [];
    const boardOf = port => {
      const row = devices.find(d => d.port === port);
      return row ? { connected: Boolean(row.connected), firmware: row.firmware || "" } : null;
    };

    function versionPicker() {
      return Array.from(document.querySelectorAll(".fw-variant")).find(
        select => select.dataset.profile === readVersion?.dataset.profile);
    }

    function showRunning() {
      if (!running) return;
      const picker = versionPicker();
      const release = picker?.dataset.release || "";
      let offer = { text: running.textContent };
      if (reading) {
        // The release comes with the build list, which the read asks for when it has none.
        if (!VERSION.test(release) && picker && !picker.dataset.loaded) buildPickers.get(picker)?.lookup();
        offer = versionOffer(reading.version, release, reading.why, reading.refused);
        // Without the server's name for the reading there is nothing to hold an update to.
        if (!reading.token) offer = { ...offer, update: false };
        if (reading.version && picker?.dataset.loaded === "loading") {
          offer = { text: "Running " + reading.version + ". Looking up the listed release…" };
        }
      }
      running.textContent = offer.text;
      if (updateButton) {
        updateButton.hidden = !offer.update;
        updateButton.textContent = VERSION.test(release) ? "Update to " + release : "Update the app alone";
      }
      if (fullButton) fullButton.hidden = !offer.full;
      if (updateNote) updateNote.textContent = offer.update ? "Update: " + UPDATE_WRITES + " " + UPDATE_KEEPS : "";
    }
    releaseListed = showRunning;

    function forgetReading(text) {
      reading = null;
      if (running) running.textContent = text;
      showRunning();
    }

    if (readVersion && running) readVersion.addEventListener("click", async function () {
      const port = fwPort;
      if (!port) {
        running.textContent = "Select a connected Marauder board first.";
        return;
      }
      const request = ++versionRequest;
      readVersion.disabled = true;
      forgetReading("Reading version…");
      try {
        const answer = await postJSON("/api/command", {
          port, command: "protocolinfo", read_version: true
        });
        if (request !== versionRequest) return;
        const why = answer.error ? String(answer.error).replace(/\.?$/, ".") : "";
        reading = { port, version: answer.running || null, why, refused: "",
          token: typeof answer.reading === "string" ? answer.reading : "", board: boardOf(port) };
      } catch (error) {
        if (request !== versionRequest) return;
        // A refused read is no reading of the board, and offers no update.
        const said = typeof error === "string" && error ? error.replace(/\.?$/, ".") : "";
        reading = { port, version: null, why: said || "Check the connection.",
          refused: error === "not_marauder" || error === "stale_read" ? error : "read" };
      } finally {
        if (request === versionRequest) readVersion.disabled = false;
      }
      showRunning();
    });

    // The update and the full flash are the row's own flash, in the mode each names.
    // An update names the reading it was offered from.
    function flashAs(mode, review, token) {
      const profile = readVersion?.dataset.profile;
      const flashButton = Array.from(document.querySelectorAll(".fw-flash")).find(
        button => button.dataset.profile === profile);
      const modeSelect = Array.from(document.querySelectorAll(".fw-mode")).find(
        select => select.dataset.profile === profile);
      if (!flashButton) return;
      if (modeSelect) {
        modeSelect.value = mode;
        showModeReview(modeSelect);
      }
      startFlash(flashButton, mode, "", review, token);
    }

    function updateReview() {
      const release = versionPicker()?.dataset.release || "";
      return (reading?.version ? "Running " + reading.version + "." : "The running version is unknown.") +
        " Update to " + (VERSION.test(release) ? release : "the chosen build") + ". " +
        UPDATE_WRITES + "\n\n" + UPDATE_KEEPS + "\n\nIf the table has no place for the build, " +
        "nothing is written and a full flash is offered.";
    }
    if (updateButton) updateButton.addEventListener("click", function () {
      if (!reading?.token || reading.port !== fwPort) return;
      flashAs("app", updateReview(), reading.token);
    });
    if (fullButton) fullButton.addEventListener("click", function () { flashAs("full"); });

    // Search and category filters only affect visibility. Opening a
    // matching group must leave the firmware selection alone.
    (function () {
      var search = document.getElementById("fw-search");
      var catSel = document.getElementById("fw-cat");
      var noMatch = document.getElementById("fw-nomatch");
      var collapseBtn = document.getElementById("fw-collapse-all");
      var rows = Array.prototype.slice.call(document.querySelectorAll(".fwrow[data-name]"));
      var groups = Array.prototype.slice.call(document.querySelectorAll(".fwgroup"));
      function syncCollapseButton() {
        if (!collapseBtn) return;
        var visibleGroups = groups.filter(function (g) { return g.style.display !== "none"; });
        var anyOpen = visibleGroups.some(function (g) { return g.open; });
        collapseBtn.textContent = anyOpen ? "Collapse all" : "Expand all";
        collapseBtn.disabled = !visibleGroups.length;
      }
      syncCollapseButton();
      if (!rows.length) return;
      groups.forEach(function (g) { g.addEventListener("toggle", syncCollapseButton); });
      function apply() {
        var q = ((search && search.value) || "").trim().toLowerCase();
        var cat = (catSel && catSel.value) || "";
        var filtering = !!(q || cat);
        var shown = 0;
        rows.forEach(function (r) {
          var ok = (!q || r.dataset.name.indexOf(q) !== -1) && (!cat || r.dataset.cat === cat);
          r.style.display = ok ? "" : "none";
          if (ok) shown++;
        });
        // A match inside a collapsed group would be invisible during a search.
        groups.forEach(function (g) {
          var any = Array.prototype.some.call(g.querySelectorAll(".fwrow"), function (r) {
            return r.style.display !== "none";
          });
          g.style.display = any ? "" : "none";
          if (filtering && any) g.open = true;
        });
        if (noMatch) noMatch.style.display = shown ? "none" : "";
        syncCollapseButton();
      }
      if (search) search.addEventListener("input", apply);
      if (catSel) catSel.addEventListener("change", apply);
      if (collapseBtn) collapseBtn.addEventListener("click", function () {
        var anyOpen = groups.some(function (g) { return g.open && g.style.display !== "none"; });
        groups.forEach(function (g) { g.open = !anyOpen; });
        syncCollapseButton();
      });
    })();

    window.__fwSyncPorts = function (devs) {
      devices = devs;
      // An offer is of the connection it was read on. Any change the list shows ends it.
      if (reading?.token) {
        const now = boardOf(reading.port);
        reading.board ||= now;
        if (!now?.connected || now.firmware !== reading.board?.firmware) {
          forgetReading("The connection on " + reading.port + " changed. Read the version again.");
        }
      }
      replacePickerRows(portsBody, devs.length ? devs.map(function (d) {
        return devicePickerRow(d, fwPort);
      }).join("") : '<tr><td class="off">no ports — plug in a device</td></tr>');
    };
    portsBody.addEventListener("click", function (e) {
      var row = e.target.closest("tr.dev-row");
      if (!row || !row.dataset.port) return;
      versionRequest++;
      forgetReading("");
      if (readVersion) readVersion.disabled = false;
      fwPort = row.dataset.port;
      portsBody.querySelectorAll(".dev-row").forEach(function (r) {
        r.classList.toggle("sel", r === row);
        r.querySelector(".device-pick").setAttribute("aria-pressed", String(r === row));
      });
      if (portMsg) portMsg.textContent = "target: " + fwPort;
    });

    document.querySelectorAll(".fw-variant").forEach(initBuildPicker);

    var statusEl = document.getElementById("fw-status");
    var pctEl = document.getElementById("fw-pct");
    var bootCallout = document.getElementById("fw-bootcallout");
    var modeResult = document.getElementById("fw-mode-result");
    var modeRetry = document.getElementById("fw-mode-retry");
    var retryJob = null;
    var jobs = new Set();
    var current = {};
    var latest;

    const jobList = document.getElementById("fw-jobs");
    const controls = new Map();

    function trackWork(key, label, port, work) {
      if (!jobList || controls.has(key) || typeof port !== "string" ||
          typeof work !== "string" || !work.trim()) return;
      const name = label + (port ? " on " + port : " (no serial port)") + " · " + work;
      const row = document.createElement("div");
      row.className = "field-row";
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn sm";
      button.textContent = "Cancel " + name;
      const status = document.createElement("span");
      status.className = "field-note";
      const dismiss = document.createElement("button");
      dismiss.type = "button";
      dismiss.className = "btn sm";
      dismiss.textContent = "Dismiss";
      dismiss.hidden = true;
      row.append(button, status, dismiss);
      jobList.appendChild(row);
      const control = { row, button, status, dismiss, name, requested: false };
      controls.set(key, control);
      dismiss.addEventListener("click", function () {
        if (controls.get(key) === control) controls.delete(key);
        row.remove();
      });
      if (!ctx.socket || ctx.socket.connected === false) lostProgress(control);

      button.addEventListener("click", async function () {
        if (controls.get(key) !== control || button.disabled) return;
        if (!window.confirm("Cancel " + name + "?\n\nA write already in progress will continue. " +
            "Keep the board connected until the final result.")) return;
        control.requested = true;
        button.disabled = true;
        status.textContent = "Requesting a safe stop…";
        try {
          const reply = await postJSON("/api/cancel", { port, work });
          if (controls.get(key) !== control) return;
          if (reply.cancel_requested === true && reply.work === work && reply.port === port) {
            status.textContent = "Stop requested. Waiting for the final result…";
            return;
          }
        } catch (error) {
          if (controls.get(key) !== control) return;
          if (error === "confirm_required") {
            status.textContent = "The write continues. Interrupting it could leave the board unable to start until flashed again. Wait for the final result.";
            return;
          }
          if (error === "cannot_stop") {
            status.textContent = "This job cannot stop safely. Keep the board connected until it finishes.";
            return;
          }
          if (error === "not_running") {
            status.textContent = "No matching job is running. Wait for the result or retry when progress resumes.";
            button.disabled = false;
            return;
          }
        }
        status.textContent = "Stop request unconfirmed. Check progress or try again.";
        button.disabled = false;
      });
    }

    function lostProgress(control) {
      if (control.warning) return;
      control.warning = document.createElement("span");
      control.warning.className = "field-warn";
      control.warning.textContent = "Lost progress. The outcome is unknown. Check the board before retrying.";
      control.row.appendChild(control.warning);
      control.dismiss.hidden = false;
    }

    function finishWork(key, d) {
      const control = controls.get(key);
      if (!control) return;
      controls.delete(key);
      const { row, button, status, dismiss, name } = control;
      if (!control.requested) {
        row.remove();
        return;
      }
      const result = d.busy ? "Busy. Did not start." :
        d.stopped === "cancelled" ? "Cancelled." :
        d.success === true ? "Finished." : "Failed. Check the board before retrying.";
      status.textContent = name + " · " + result;
      button.remove();
      control.warning?.remove();
      dismiss.hidden = false;
    }

    const modeReview = {
      "": "The profile chooses the mode and may erase the whole flash. Settings and user data are not guaranteed to remain.",
      app: "App only leaves the boot files in place and requests no full erase. It does not promise to preserve settings or user data. A profile requiring an erase is refused.",
      full: "Full requests the app and boot files where available. It may replace boot files and erase settings and user data. A missing boot chain is refused."
    };
    function showModeReview(select) {
      const review = select.parentElement?.parentElement?.querySelector(".fw-mode-review");
      if (review) review.textContent = modeReview[select.value] || modeReview[""];
    }
    document.querySelectorAll(".fw-mode").forEach(function (select) {
      select.addEventListener("change", function () { showModeReview(select); });
    });

    const bootHelp = "For manual download mode, hold BOOT, tap EN/RST once, then release BOOT when the board connects.";
    const DL_MARKERS = ["failed to connect", "wrong boot mode", "no serial data received",
                        "invalid head of packet", "a fatal error occurred", "could not open",
                        "the board did not answer"];
    function isDownloadModeFail(message) {
      const line = (message || "").toLowerCase();
      return DL_MARKERS.some(marker => line.includes(marker));
    }

    const readHelp = new Map([
      ["no answer", "The board did not answer. Check the port and USB data cable. " + bootHelp],
      ["no port", "The port could not open. Close any serial monitor, reconnect the board and select its port."],
      ["no tool", "esptool could not start. Check its installation in Tools."],
      ["unknown chip", "The board answered. Check whether your esptool version supports this chip."],
      ["not read", "esptool could not read the board. Check the cable and port, then review the error in Flash output."],
      ["ended", "The read stopped. Press the board's reset button before you use it again."],
      ["cancelled", "The read was cancelled. Start again when ready."]
    ]);
    const resetNote = "[note] The work is done. esptool could not restart the board over its USB port. " +
                      "Press the board's reset button to start it.";
    const resetAfterStop = "Press the board's reset button before you use it again.";

    function showHelp(text) {
      if (!bootCallout) return;
      bootCallout.textContent = text || "";
      bootCallout.style.display = text ? "" : "none";
    }

    function recovery(job, d) {
      if (d.success === true) {
        if (job.reset && d.wrote === true && d.verified === true) return resetNote.slice(7);
        return "";
      }
      const advice = d.stopped && d.message && d.message.endsWith(resetAfterStop)
        ? resetAfterStop : readHelp.get(d.not_read);
      if (d.not_read !== "no answer" && (job.boot || isDownloadModeFail(d.message))) {
        return advice ? advice + " " + bootHelp : bootHelp;
      }
      return advice;
    }
    // Keep the raw esptool output in the log. Only phase changes belong in the status line.
    function phaseOf(msg) {
      var m = (msg || "").toLowerCase();
      if (m.indexOf("connecting") !== -1) return "Connecting to the board…";
      if (m.indexOf("chip is") !== -1 || m.indexOf("detecting chip") !== -1) return "Board detected — preparing…";
      if (m.indexOf("erasing") !== -1 || m.indexOf("erase") !== -1) return "Erasing flash…";
      if (m.indexOf("writing") !== -1 || m.indexOf("wrote ") !== -1) return "Writing firmware…";
      if (m.indexOf("hash of data verified") !== -1 || m.indexOf("verify") !== -1) return "Verifying…";
      if (m.indexOf("hard resetting") !== -1 || m.indexOf("leaving") !== -1) return "Finishing up…";
      return null;   // unrelated output leaves the current phase visible
    }
    function setStatusLine(text, cls) {
      if (!statusEl) return;
      statusEl.textContent = text;
      statusEl.style.color = cls === "ok" ? "var(--green)" : cls === "er" ? "var(--red)" : "var(--tx)";
    }

    function renderProgress(job) {
      if (bar) bar.style.width = job.percent || "0";
      if (pctEl) pctEl.textContent = job.transfer || job.percent || "";
      showHelp(job.boot ? bootHelp : "");
      setStatusLine(job.status, "");
    }

    function showJob(job) {
      current = job;
      renderProgress(job);
      if (logEl) {
        logEl.innerHTML = "";
        appendLine(logEl, "p", "[Flashing " + job.profile + " → " + (job.port || "device-finding tool") + "]");
        if (job.last) {
          appendLine(logEl, "rx", job.last);
          job.lastLine = logEl.lastChild;
        }
      }
    }

    function stopWatching(job) {
      if (job.timer) clearTimeout(job.timer);
      job.timer = null;
    }

    function flashRefused(job, reason) {
      stopWatching(job);
      jobs.delete(job);
      if (job === latest) latest = Array.from(jobs).pop();
      if (portMsg && (job.port === "" || fwPort === job.port)) {
        portMsg.textContent = job.profile + " on " + (job.port || "device-finding tool") + ": " + reason;
      }
      if (current !== job && jobs.has(current)) return;
      if (latest && jobs.has(latest)) {
        if (current !== latest) showJob(latest);
        return;
      }
      if (current !== job) return;
      setStatusLine(reason, "er");
      if (job.last !== reason) appendLine(logEl, "er", reason);
    }

    function startFlash(btn, retryMode, retryVariant, updating, readingToken) {
        var portless = btn.dataset.port === "none";
        if (!portless && !fwPort) { if (portMsg) { portMsg.textContent = "click a target port first"; portMsg.style.color = "var(--red)"; } return; }
        var targetPort = portless ? "" : fwPort;
        var profile = btn.dataset.profile;
        var picker = Array.from(document.querySelectorAll(".fw-variant")).find(function (sel) {
          return sel.dataset.profile === profile;
        });
        var variant = retryVariant || (picker ? picker.value : "");
        var modeSelect = Array.from(document.querySelectorAll(".fw-mode")).find(function (sel) {
          return sel.dataset.profile === profile;
        });
        var mode = retryMode || (modeSelect ? modeSelect.value : "");
        var backupChoice = Array.from(document.querySelectorAll(".fw-pre-backup")).find(function (input) {
          return input.dataset.profile === profile;
        });
        var preBackup = Boolean(backupChoice && backupChoice.checked);
        if (!Object.hasOwn(modeReview, mode)) return;
        var review = updating || modeReview[mode];
        var target = portless ? "the device found by its tool" : fwPort;
        // The name the app gives the board the list shows on the port. The flash is for that
        // board: another one put on the port after the confirmation gets nothing.
        var shownRow = portless ? null : devices.find(function (d) { return d.port === targetPort; });
        var shownBoard = shownRow && typeof shownRow.board === "string" ? shownRow.board : "";
        if (!window.confirm((updating ? "Update " + profile + " on " : "Flash " + profile + " to ") +
            target + "?\n\n" + review + (preBackup ? "\n\nFirst back up the board. A failed backup stops before flashing." : "") + "\n\nThis overwrites the device firmware and cannot be undone mid-write." + (portless ? "" : "\n\n" + bootHelp))) return;
        if (modeRetry) modeRetry.hidden = true;
        if (modeResult) modeResult.textContent = "";
        retryJob = null;
        // A flash on the port read ends the offer: whatever it does, the reading is of before.
        if (reading && reading.port === targetPort && reading.token) {
          reading.token = "";
          showRunning();
        }
        var job = { profile: profile, port: targetPort, picker: picker, button: btn, variant: variant,
                    mode: mode, early: [], status: "Starting…" };
        latest = job;
        jobs.add(job);
        if (portMsg) portMsg.textContent = "target: " + target;
        if (!jobs.has(current)) showJob(job);
        ensureSocket();
        var request = { port: job.port, profile_id: profile, variant: variant };
        if (preBackup) request.pre_backup = true;
        var driveChoice = portless ? window.CCUF2?.takeDrive() : "";
        if (driveChoice) request.uf2_drive = driveChoice;
        if (mode) request.mode = mode;
        if (readingToken) request.reading = readingToken;
        if (shownBoard) request.board = shownBoard;
        postJSON("/api/flash", request)
          .then(function (answer) {
            var early = job.early;
            job.early = null;
            job.id = answer.flash;
            job.portless = answer.port === "";
            job.timer = setTimeout(function () {
              if (!job.timer || current !== job) return;
              setStatusLine(job.portless ? "No response yet from the device-finding tool." :
                            "No response yet — the board may not be in download mode.", "er");
              showHelp(job.portless ? "" : bootHelp);
              appendLine(logEl, "er", job.portless ? "No progress yet. Check the tool and device connection." :
                         "No progress yet. If the flash fails to connect, hold BOOT and try again, or reconnect the cable.");
            }, 12000);
            if ((answer.profile && answer.profile !== profile) || (answer.port && answer.port !== job.port)) {
              stopWatching(job);
              jobs.delete(job);
              if (current === job) setStatusLine("The flash reply did not match the request.", "er");
              return;
            }
            if (job === latest && current !== job) showJob(job);
            trackWork(job, "flash " + profile, answer.port, job.id);
            early.forEach(function (event) { receiveFlash(job, event); });
            if (jobs.has(job) && current === job) appendLine(logEl, "tx", "flash started…");
          }, function (err) {
            if (err === "stale_read") {
              const changed = "The connection or the board on " + job.port + " changed after its " +
                "version was read. Nothing was written. Read the version again.";
              if (reading?.port === job.port) forgetReading(changed);
              flashRefused(job, changed);
              return;
            }
            flashRefused(job, "Couldn't start the flash: " + err);
          });
    }
    document.querySelectorAll(".fw-flash").forEach(function (btn) {
      btn.addEventListener("click", function () { startFlash(btn); });
    });
    if (modeRetry) modeRetry.addEventListener("click", function () {
      if (!retryJob) return;
      if (retryJob.port && fwPort !== retryJob.port) {
        modeResult.textContent = "Select the original target port before retrying.";
        return;
      }
      startFlash(retryJob.button, retryJob.mode, retryJob.variant);
    });

    function receiveFlash(job, d) {
      if (!jobs.has(job)) return;
      if ((d.flash || d.profile) && d.profile !== job.profile) return;
      // The worker can finish before the POST returns its ID.
      if (job.early) {
        job.early.push(d);
        return;
      }
      if (d.flash !== job.id) return;
      if (job.portless ? d.port && !String(d.port).endsWith(" (no port)") : d.port !== job.port) return;
      if (d.done || d.busy) finishWork(job, d);
      if (d.busy) {
        flashRefused(job, d.message || "Board busy");
        return;
      }
      stopWatching(job);
      if (d.done) {
        jobs.delete(job);
        finishFlash(job, d);
        return;
      }

      var msg = d.message || "";
      if (isDownloadModeFail(msg)) job.boot = true;
      if (/^\[(arriving|download)\]/.test(msg)) {
        job.status = "Downloading firmware…";
        var amount = msg.match(/\d+ MB (?:of \d+ MB|so far)$/);
        job.transfer = amount ? amount[0] : "";
        job.percent = "";
      } else {
        var phase = phaseOf(msg);
        if (phase) {
          job.status = phase;
          job.transfer = "";
        }
        if (msg === resetNote) job.reset = true;
        if (msg.startsWith("[error] could not extract the boot chain from the board zip")) {
          job.refusal = "The boot files could not be extracted. Check the board archive and available disk space.";
        } else if (msg.startsWith("[error] support files unavailable")) {
          job.refusal = "The boot files were unavailable. Check the download connection and available disk space.";
        }
        if (typeof d.percent === "number" && d.percent > 0 && d.percent <= 100) {
          if (job.transfer) job.status = "Writing firmware…";
          job.transfer = "";
          job.percent = d.percent + "%";
        }
      }
      if (msg) job.last = msg;
      if (job !== current) return;
      renderProgress(job);
      if (msg) {
        appendLine(logEl, "rx", msg);
        job.lastLine = logEl ? logEl.lastChild : null;
      }
    }

    function finishFlash(job, d) {
      // Any flash that may have written leaves the version read before it stale. Only one
      // that ended well and wrote says that the board was written.
      if (reading && reading.port === job.port && job.profile === readVersion?.dataset.profile &&
          d.wrote !== false) {
        forgetReading((d.success === true && d.wrote === true ? "The board was written." :
          "The board may have been written.") + " Connect and read the running version again.");
      }
      var ending = flashEnding(d);
      var message = d.message;
      if (d.success === false && d.wrote === false && job.refusal && (!message || message === "Flash failed")) {
        message = job.refusal;
      }
      if (ending.detail && (!message || message === "Flash complete")) message = ending.detail;
      var help = recovery(job, d);
      if (job === current) {
        if (modeResult) {
          var actual = d.mode || job.mode;
          modeResult.textContent = (actual && modeReview[actual] ? modeReview[actual] : "") +
            (d.try_mode === "app" || d.try_mode === "full" ?
              " The app offers " + (d.try_mode === "app" ? "app only" : "full boot chain") + " as another mode." : "");
        }
        retryJob = null;
        if (modeRetry) {
          modeRetry.hidden = true;
          if (d.success === false && d.wrote === false && job.variant &&
              (d.try_mode === "app" || d.try_mode === "full") && d.try_mode !== job.mode) {
            retryJob = { button: job.button, port: job.port, variant: job.variant, mode: d.try_mode };
            modeRetry.textContent = "Retry " + job.variant + " in " +
              (d.try_mode === "app" ? "app only" : "full boot chain") + " mode";
            modeRetry.hidden = false;
          } else if (d.try_mode && !job.variant && modeResult) {
            modeResult.textContent += " Choose an exact build before retrying in that mode.";
          }
        }
        if (message) {
          var kind = ending.cls || "rx";
          var lastLine = job.lastLine;
          if (lastLine && lastLine.parentNode === logEl && lastLine.textContent === d.message) {
            lastLine.className = kind;
            lastLine.textContent = message;
          } else appendLine(logEl, kind, message);
        }
        if (d.backup_name) appendLine(logEl, "rx", "Backup saved: " + d.backup_name);
        if (bar) bar.style.width = ending.cls === "ok" ? "100%" : "0";
        if (pctEl) pctEl.textContent = ending.cls === "ok" ? "100%" : "";
        setStatusLine(ending.text, ending.cls);
        if (ending.choose && job.picker) offerBuilds(job.picker, d.choose_from, d.chip);
        showHelp(help || ending.hint);
      }
      var target = d.port || "device";
      if (job.id) target = job.profile + " on " + target;
      if (d.success === true && d.chip && (help || ending.hint)) message = help || ending.hint;
      notifyDesktop(ending.note, target + (message ? " — " + message : ""));
    }

    function flashProgress(d) {
      if (!d) return;
      if (!current.profile && !d.flash && !d.profile && d.port === fwPort && d.done) {
        finishFlash(current, d);
        return;
      }
      jobs.forEach(function (job) { receiveFlash(job, d); });
    }

    ensureSocket();
    if (ctx.socket) {
      ctx.socket.on("flash_progress", flashProgress);
      ctx.socket.on("flash_busy", function (d) { flashProgress({ ...d, busy: true }); });
      const operations = {
        backup_progress: "backup", restore_progress: "restore",
        erase_progress: "erase", flash_file_progress: "file flash"
      };
      Object.entries(operations).forEach(function ([event, label]) {
        ctx.socket.on(event, function (d) {
          if (!d?.work || !d.port) return;
          const key = JSON.stringify([event, d.port, d.work]);
          if (d.done) finishWork(key, d);
          else trackWork(key, label, d.port, d.work);
        });
      });
      ctx.socket.on("disconnect", function () {
        controls.forEach(lostProgress);
      });
    }
  }
  initFirmware();
};
