(function (root, factory) {
    "use strict";
    if (typeof module === "object" && module.exports) {
        module.exports = factory(require("../../kit/registry.js"), require("../../kit/grid.js"),
            require("../../kit/query.js"));
    } else root.CCSensing = factory(root.CCCommandRegistry, root.CCGrid, root.CCQuery);
})(globalThis, function (commands, grids, query) {
    "use strict";

    const names = ["view", "use", "save", "operations", "catalog", "begin", "finish",
        "check", "ending", "start", "stop", "list", "history"];
    const id = name => "sensing." + name;
    function createRegistry({ slug, ...manifest }) {
        if (slug !== "sensing") throw Error("Invalid sensing slug");
        return commands.createRegistry({ ...manifest, revision: "sensing-preview-1", disabled: {} }, {
            pages: [slug], contexts: [slug], roles: ["viewer", "operator"],
            capabilities: ["fixture"], handlers: names.map(id)
        });
    }

    const rows = value => Array.isArray(value) ? value.filter(v => v && typeof v === "object") : [];
    const text = value => typeof value === "string" && value.trim() ? value : "Unknown";
    const number = (value, suffix = "") => Number.isFinite(value) ? value + suffix : "Unknown";
    const flag = value => typeof value === "boolean" ? value ? "Yes" : "No" : "Unknown";
    const time = seconds => Number.isFinite(seconds) && Math.abs(seconds) <= 8640000000000
        ? new Date(seconds * 1000).toISOString().replace("T", " ").slice(0, 19) + " UTC" : "Unknown";
    const fields = [
        ["node_id", "Node"], ["age", "Freshness"], ["presence", "Presence"],
        ["motion", "Motion", "number"], ["confidence", "Confidence", "number"], ["tier", "Tier"]
    ].map(([id, label, type = "string"]) => ({
        id, label, type, cardinality: "one", unit: null, nullable: id !== "node_id"
    }));

    function room(data) {
        const unknown = (message, accepted = []) => ({ result: "Unknown", message, accepted });
        if (data?.supported !== true || !Array.isArray(data.nodes)) {
            return unknown("Native CSI unavailable. Check the sensing provider.");
        }
        const nodes = data.nodes;
        if (!nodes.length) return unknown(rows(data.not_taken).length ?
            "No accepted sample. See rejected readings." : "Waiting for an accepted reading.");
        const seen = new Set();
        for (const n of nodes) {
            if (typeof n?.node_id !== "string" || !n.node_id.trim() || seen.has(n.node_id) ||
                typeof n.presence !== "boolean" || typeof n.fresh !== "boolean" ||
                n.occupied !== (n.fresh && n.presence)) return unknown("Inconsistent node readings.");
            seen.add(n.node_id);
        }
        const accepted = nodes.map(n => ({
            node_id: n.node_id, age: n.fresh ? "Fresh" : "Stale",
            presence: n.presence ? "Present" : "None detected",
            motion: Number.isFinite(n.motion) ? n.motion : null,
            confidence: Number.isFinite(n.confidence) ? n.confidence : null,
            tier: typeof n.tier === "string" && n.tier ? n.tier : null
        }));
        const fresh = nodes.filter(n => n.fresh).length;
        const occupied = nodes.filter(n => n.occupied).length;
        const s = data.summary;
        if (!fresh) return unknown("All readings are stale.", accepted);
        if (s?.total !== nodes.length || s.fresh !== fresh || s.occupied !== occupied ||
            s.any_occupied !== (occupied > 0)) return unknown("Summary does not match the readings.", accepted);
        const message = fresh + " of " + nodes.length + " fresh · " + occupied + " reporting presence";
        if (!occupied && fresh < nodes.length) return unknown(message + " · Other readings are stale.", accepted);
        return { result: occupied ? "Occupied" : "Clear", message, accepted };
    }

    function proposal(input, exact, suffix, list, history) {
        const base = input.trim();
        const name = exact ? base : base + "_" + suffix;
        if (!exact && base && !/^[0-9a-f]{6}$/.test(suffix)) return { reason: "Choose New ending." };
        if (!/^[a-z0-9][a-z0-9._-]*$/i.test(base) || /^(start|stop|list)$/i.test(base) ||
            name.length > 64) return { reason: "Choose a valid, non-reserved name." };
        if (!Array.isArray(list?.recordings) || list.problem || list.left_out ||
            list.recordings.some(r => typeof r?.id !== "string")) {
            return { name, reason: "Refresh the complete recording list before starting." };
        }
        if (list.recordings.some(r => r.id === name)) return { name, reason: "Name already in use." };
        if (!history) return { name, reason: "Refresh local history before starting." };
        if (!history.remaining) return { name, reason: "Local recording history is full." };
        return { name };
    }

    function mount(host, options) {
        const doc = host.ownerDocument;
        const { documentId, onEvent = () => {} } = options;
        const page = add(host, "section", "", "sensing");
        page.dataset.workspace = "";
        page.setAttribute("aria-label", "Sensing");
        let context = options, grid, previous, review, active = "Sense", destroyed = false;

        function add(parent, tag, content = "", cls = "") {
            const element = doc.createElement(tag);
            element.className = cls;
            element.textContent = content;
            parent.append(element);
            return element;
        }
        function button(parent, label, run) {
            const item = add(parent, "button", label);
            item.type = "button";
            item.onclick = run;
            return item;
        }
        function disable(item, reason) {
            item.disabled = Boolean(reason);
            item.title = reason || "";
            if (reason) item.setAttribute("aria-description", reason);
            else item.removeAttribute("aria-description");
        }
        function status(parent, message = "") {
            const line = add(parent, "p", message, "sense-note");
            line.setAttribute("role", "status");
            return line;
        }
        function panel(parent, title) {
            const box = add(parent, "section", "", "sense-panel");
            add(box, "h3", title);
            return box;
        }
        function facts(parent, values) {
            const list = add(parent, "dl");
            for (const [label, value] of Object.entries(values)) {
                add(list, "dt", label);
                add(list, "dd", value, value === "Unknown" ? "ws-warning" : "ws-data");
            }
        }
        function field(parent, label, type, value = "") {
            const wrap = add(parent, "label", label);
            const input = add(wrap, type === "select" ? "select" : "input");
            if (type === "select") input.setAttribute("aria-label", label);
            else input.type = type;
            input.autocomplete = "off";
            input.value = value;
            return input;
        }

        function render(snapshotKeys) {
            const { registry, revision, fixture, role, host: hostName } = context;
            const access = { role, documentId, revision, host: hostName, context: "sensing",
                capabilities: { fixture: fixture?.synthetic === true } };
            const reason = name => registry.reason(id(name), access);
            const valid = () => !destroyed && context.revision === revision;
            page.dataset.theme = context.theme || doc.body.dataset.theme || "dark";
            page.dataset.density = context.density || doc.body.dataset.density || "default";
            if (!access.capabilities.fixture || reason("view")) {
                previous = null;
                add(page, "p", access.capabilities.fixture ? "Sensing access denied." :
                    "Sensing unavailable. Open a synthetic fixture.", "ws-warning").role = "alert";
                return;
            }
            const { sensing, ruview, quality, post, replies = {} } = fixture;
            const reading = room(sensing);
            const available = ruview?.configured === true && ruview.reachable === true;
            const server = available ? ruview : {};
            const connection = available ? "Available in fixture" :
                ruview?.configured === false ? "No server configured" : "Provider unavailable";
            const unavailable = available ? "" : connection + ". Check the server profile.";
            const operator = !reason("save");
            const title = add(page, "div", "", "sense-title");
            add(title, "strong", "Synthetic fixture", "ws-warning");
            add(title, "span", "Offline replay · No live measurements or server changes");
            const tabs = add(page, "div", "", "sense-tabs");
            tabs.role = "tablist";
            tabs.setAttribute("aria-label", "Sensing views");
            const pages = new Map();
            function select(name, focus) {
                active = name;
                for (const [label, { tab, body }] of pages) {
                    tab.setAttribute("aria-selected", label === name);
                    tab.tabIndex = label === name ? 0 : -1;
                    body.hidden = label !== name;
                    if (focus && label === name) tab.focus();
                }
            }
            for (const name of ["Sense", "RuView", "Server", "Calibration", "Recordings"]) {
                const tab = button(tabs, name, () => select(name));
                tab.role = "tab";
                tab.id = "sense-tab-" + name;
                const body = add(page, "div", "", "sense-body");
                body.id = "sense-view-" + name;
                body.role = "tabpanel";
                body.tabIndex = 0;
                body.setAttribute("aria-labelledby", tab.id);
                tab.setAttribute("aria-controls", body.id);
                pages.set(name, { tab, body });
            }
            select(active);
            tabs.onkeydown = event => {
                const labels = [...pages.keys()];
                const at = labels.indexOf(active);
                const next = { ArrowLeft: at - 1, ArrowRight: (at + 1) % labels.length,
                    Home: 0, End: labels.length - 1 }[event.key];
                if (Number.isInteger(next)) {
                    event.preventDefault();
                    select(labels.at(next), true);
                }
            };
            function action(parent, name, request, apply, consequence) {
                const descriptor = registry.commands.find(c => c.id === id(name));
                const label = descriptor?.label || name;
                const risk = descriptor?.dangerClass.join(" + ");
                const item = button(parent, label + (risk === "READ" ? "" : " · " + risk), () => {
                    if (!valid() || item.disabled || review?.open) return;
                    const event = { id: id(name), request: request(), documentId, revision,
                        registryRevision: registry.revision };
                    const resolve = () => registry.resolve(event, access);
                    const command = resolve();
                    if (command.handler !== event.id || command.page !== "sensing") return;
                    if (command.confirmation === "none") return apply(event.request);
                    const dialog = add(page, "dialog");
                    review = dialog;
                    dialog.setAttribute("aria-label", label);
                    add(dialog, "h3", label + " · " + risk);
                    add(dialog, "p", "Synthetic fixture · Revision " + revision);
                    add(dialog, "p", consequence);
                    add(dialog, "code", JSON.stringify(event.request));
                    const controls = add(dialog, "div", "", "sense-row");
                    const cancel = button(controls, "Cancel", () => dialog.close());
                    cancel.autofocus = true;
                    button(controls, label, () => {
                        const unchanged = valid() && !item.disabled && dialog.open &&
                            JSON.stringify(request()) === JSON.stringify(event.request);
                        dialog.close();
                        if (unchanged && resolve() === command) apply(event.request);
                    });
                    button(controls, "STOP ALL", () => {
                        dialog.close();
                        options.stopAll();
                    }).className = "emergency";
                    dialog.onclose = () => {
                        dialog.remove();
                        if (review === dialog) review = null;
                        if (valid() && !review) item.focus();
                    };
                    dialog.showModal();
                });
                disable(item, reason(name));
                return item;
            }

            function nativeReadings(sense) {
                const top = panel(sense, "Wi-Fi Sense · presence & motion");
                const summary = add(top, "div", "", "sense-row");
                summary.role = "status";
                add(summary, "strong", "Room · " + reading.result, reading.result === "Unknown" ? "ws-warning" : "");
                add(summary, "span", reading.message);
                add(summary, "span", "RuView · " + connection, available ? "ws-secondary" : "ws-warning");
                add(top, "p", "Native CSI reports presence and motion only. A sensed person is never a scan target.", "ws-secondary");
                const snapshot = panel(sense, "Last accepted native CSI snapshot");
                const historical = !reading.accepted.length;
                if (!historical) previous = { rows: reading.accepted, checked: time(fixture.checked_at) };
                if (previous) {
                    const tools = add(snapshot, "div", "", "sense-row");
                    add(tools, "span", (historical ? "Historical · " : "") + "Checked " + previous.checked,
                        historical ? "ws-warning" : "ws-secondary");
                    const filter = field(tools, "Filter", "search");
                    const apply = () => grid.load({ expression: filter.value });
                    button(tools, "Apply", apply);
                    button(tools, "Clear", () => { filter.value = ""; apply(); });
                    filter.onkeydown = e => {
                        if (e.key === "Enter") apply();
                        if (e.key === "Escape") {
                            e.preventDefault();
                            filter.value = grid.state().expression;
                        }
                    };
                    const accepted = previous.rows;
                    grid = grids.mount(add(snapshot, "div", "", "sense-grid"), {
                        documentId, revision, fields, label: "Accepted readings", table: "sensing.nodes",
                        schemaVersion: 1, rowKey: "node_id", density: page.dataset.density, keys: snapshotKeys,
                        post: (path, request) => post(path, request, accepted),
                        emit(event) {
                            if (!valid()) return;
                            if (["filterByValue", "addToFilter"].includes(event.type)) {
                                filter.value = query.addToFilter(event.type === "addToFilter" ? grid.state().expression : "",
                                    fields.find(f => f.id === event.id), event.value);
                                apply();
                            }
                            onEvent(event);
                        }
                    });
                } else add(snapshot, "p", "Waiting for an accepted reading.");
                const lower = add(sense, "div", "", "sense-columns");
                const rejected = panel(lower, "Rejected readings");
                const rejects = rows(sensing?.not_taken);
                add(rejected, "p", "Latest rejection per port, newest first · Older entries omitted: " +
                    number(sensing?.not_taken_dropped), "ws-secondary");
                if (!rejects.length) add(rejected, "p", Array.isArray(sensing?.not_taken) ? "No rejections." : "Unknown");
                for (const r of rejects) {
                    const line = add(rejected, "div", "", "sense-row");
                    add(line, "strong", text(r.port), "ws-warning");
                    add(line, "span", text(r.words));
                    add(line, "span", time(r.said_at), "ws-secondary");
                }
                const cadence = panel(lower, "Recorded signal quality");
                add(cadence, "p", "Session time in seconds · Gaps interrupt the trend.", "ws-secondary");
                if (!rows(quality).length) add(cadence, "p", "Unknown");
                for (const w of rows(quality)) {
                    const line = add(cadence, "div", "", "sense-row");
                    add(line, "span", text(w.session) + " / " + text(w.source) + " · " + text(w.channel));
                    add(line, "span", number(w.start_s) + "–" + number(w.end_s) + " s", "ws-data");
                    add(line, "strong", text(w.state), w.state === "fresh" ? "" : "ws-warning");
                    add(line, "span", number(w.reading?.value, " " + text(w.unit)), "ws-data");
                    add(line, "span", "Trend " + number(w.trend), "ws-secondary");
                }
            }

            function providerReadings(provider) {
                const source = panel(provider, "Source");
                const sourceState = new Map([["synthetic", "Simulation"], ["stale", "Stale"],
                    ["disconnected", "Waiting for frames"], ["live_verified", "Recorded · verified source"],
                    ["live_unverified", "Recorded · unverified source"]]).get(server.status?.source_state);
                status(source, connection + " · " + (sourceState || "Unknown") + " · Checked " + time(server.read_at));
                if (ruview?.problem?.message) add(source, "p", text(ruview.problem.message), "ws-warning");
                const report = add(provider, "div", "", "sense-columns");
                const latest = panel(report, "Latest reading");
                const r = server.latest;
                if (r?.state === "fresh") {
                    facts(latest, { Motion: text(r.motion_level), Presence: flag(r.presence),
                        Confidence: number(r.confidence), "Mean signal": number(r.mean_rssi, " dBm"),
                        Posture: text(r.posture), "Signal quality": number(r.signal_quality_score),
                        "Quality verdict": text(r.quality_verdict), Nodes: number(r.node_count),
                        Age: number(r.age_ms, " ms") });
                } else add(latest, "p", r?.state === "stale" ? "Stale · " + number(r.age_ms, " ms") :
                    r?.state === "no_data" ? "Waiting for a reading." : "Unknown", "ws-warning");
                const nodes = panel(report, "Nodes");
                if (!rows(server.nodes).length) add(nodes, "p", Array.isArray(server.nodes) ? "No nodes." : "Unknown");
                for (const n of rows(server.nodes)) {
                    facts(nodes, { Node: number(n.node_id), Status: text(n.status),
                        "Last frame": number(n.last_seen_ms, " ms ago"), Signal: number(n.rssi_dbm, " dBm"),
                        Motion: text(n.motion_level), People: n.person_count_valid === false ? "Unknown" : number(n.person_count),
                        "Position configured": flag(n.position_configured) });
                }
                const vitals = panel(report, "Vital signs");
                const v = server.vitals;
                add(vitals, "p", "Synthetic estimates only. Do not use for medical decisions.", "ws-secondary");
                if (v?.withheld) add(vitals, "p", "Withheld for privacy.");
                else if (v?.authority === "abstained") add(vitals, "p", "Withheld · " + text(v.abstention_reason));
                else if (v) facts(vitals, { Breathing: number(v.breathing_rate_bpm, " / min"),
                    "Heart rate": number(v.heart_rate_bpm, " / min"), "Breathing confidence": number(v.breathing_confidence),
                    "Heartbeat confidence": number(v.heartbeat_confidence), "Signal quality": number(v.signal_quality) });
                else add(vitals, "p", "Unknown");
                const pose = panel(report, "Pose");
                const people = rows(server.pose?.persons);
                if (!people.length) add(pose, "p", Array.isArray(server.pose?.persons) ? "No poses reported." : "Unknown");
                if (server.pose?.partial) add(pose, "p", "Partial pose data.", "ws-warning");
                for (const p of people) {
                    facts(pose, { Person: number(p.id), Pose: text(p.pose), Zone: text(p.zone), Confidence: number(p.confidence) });
                    const points = add(pose, "details");
                    add(points, "summary", "Pose keypoints · Image coordinates");
                    if (!rows(p.keypoints).length) add(points, "p", "No keypoints reported.");
                    for (const k of rows(p.keypoints)) facts(points, { Keypoint: text(k.name),
                        X: number(k.x), Y: number(k.y), Confidence: number(k.confidence) });
                }
                const t = server.training, a = server.adaptive;
                facts(panel(report, "Model training"), { Phase: text(t?.phase), Active: flag(t?.active),
                    Epoch: number(t?.epoch), "Planned epochs": number(t?.total_epochs), Loss: number(t?.train_loss),
                    "Best epoch": number(t?.best_epoch), Data: text(t?.data_source), Degraded: flag(t?.degraded),
                    "Adaptive model loaded": flag(a?.loaded), Version: number(a?.version),
                    Frames: number(a?.trained_frames), Accuracy: number(a?.accuracy) });
            }

            const empty = () => ({});
            function serverSettings(settings) {
                const form = panel(settings, "Server");
                status(form, "Connection · " + connection);
                const guide = add(form, "details");
                add(guide, "summary", "RuView walkthrough");
                add(guide, "p", "Choose a saved profile or name a new one. Save previews changes in memory. " +
                    "Keep unauthenticated simulations on loopback. Never enter credentials here.");
                add(guide, "p", "Check server operations, then inspect the source and age in RuView. " +
                    "Check calibration separately. Recording support does not guarantee a successful start or stop.");
                const note = status(form);
                if (operator) {
                    const profiles = new Map(rows(fixture.profiles).map(p => [p.name, p.url]));
                    const profileRow = add(form, "div", "", "sense-row");
                    const choices = field(profileRow, "Saved RuView profiles", "select");
                    const edit = add(form, "div", "", "sense-row");
                    const profile = field(edit, "Profile name", "text", fixture.active || "");
                    profile.maxLength = 60;
                    const url = field(edit, "RuView server address", "text", profiles.get(profile.value) || "");
                    const token = field(edit, "Token, if the server wants one", "password");
                    disable(token, "Credentials are unavailable in offline replay.");
                    function choose(name) {
                        choices.replaceChildren();
                        add(choices, "option", "Choose a saved profile").value = "";
                        for (const key of profiles.keys()) add(choices, "option", key).value = key;
                        choices.value = name;
                        profile.value = name;
                        url.value = profiles.get(name) || "";
                    }
                    choose(profile.value);
                    const use = action(profileRow, "use", () => ({ name: choices.value }), req => {
                        choose(req.name);
                        note.textContent = "Selected " + req.name + " for this preview. Recorded evidence is unchanged.";
                    }, "Select this synthetic profile for the preview.");
                    const save = action(edit, "save", () => ({ name: profile.value.trim(), url: url.value.trim() }), req => {
                        profiles.set(req.name, req.url);
                        choose(req.name);
                        note.textContent = "Saved in this preview only. Recorded evidence is unchanged.";
                        validate();
                    }, "Save this synthetic profile in memory until the next snapshot.");
                    function validate() {
                        disable(use, reason("use") || (!choices.value && "Choose a saved profile."));
                        const problem = !profile.value.trim() ? "Enter a profile name." :
                            !profiles.has(profile.value.trim()) && profiles.size >= 12 ? "Profile list full." :
                            !/^https?:\/\/[a-z0-9.-]+\.invalid(?::\d{1,5})?$/i.test(url.value.trim()) ?
                                "Use a synthetic address such as https://example.invalid." : "";
                        disable(save, reason("save") || problem);
                        if (problem) note.textContent = problem;
                    }
                    choices.onchange = profile.oninput = url.oninput = () => { note.textContent = ""; validate(); };
                    validate();
                } else note.textContent = "Only operators can edit server profiles.";

                const columns = add(settings, "div", "", "sense-columns");
                const operations = panel(columns, "Server operations");
                const opNote = status(operations, "Check support without running commands.");
                const checks = add(operations, "div");
                const checkOps = action(operations, "operations", empty, () => {
                    checks.replaceChildren();
                    const list = rows(replies.operations);
                    opNote.textContent = list.length ? "Unknown means the check was inconclusive." : "Operations unknown.";
                    for (const op of list) facts(checks, { Operation: text(op.name), Kind: text(op.kind),
                        Availability: ["available", "unavailable"].includes(op.status) ? op.status : "Unknown" });
                });
                disable(checkOps, reason("operations") || unavailable);
                const catalog = panel(columns, "Models and LoRA profiles");
                const catalogNote = status(catalog, unavailable || "Refresh to inspect the recorded catalog.");
                const results = add(catalog, "div");
                const refresh = action(catalog, "catalog", empty, () => {
                    const data = replies.catalog;
                    results.replaceChildren();
                    const entries = [...rows(data?.models).map(m => ({ Model: text(m.id),
                        Size: number(m.size_bytes, " B"), Modified: time(m.modified_epoch) })),
                        ...rows(data?.profiles).map(p => ({ "LoRA profile": text(p.name) }))];
                    const partial = !Array.isArray(data?.models) || !Array.isArray(data?.profiles) ||
                        data.models_partial || data.profiles_partial;
                    catalogNote.textContent = (partial ? "Incomplete catalog" : entries.length + " entries") +
                        " · Selected model: " + (data?.active_known ? data.active === null ? "None" : text(data.active) : "Unknown") +
                        " · Selected LoRA profile unknown";
                    if (!entries.length) return;
                    const inspect = field(results, "Inspect catalog entry", "select");
                    add(inspect, "option", "All entries").value = "";
                    entries.forEach((entry, index) => { add(inspect, "option", Object.values(entry)[0]).value = index; });
                    const list = add(results, "div");
                    inspect.onchange = () => {
                        list.replaceChildren();
                        for (const entry of inspect.value ? [entries[inspect.value]] : entries) facts(list, entry);
                    };
                    inspect.onchange();
                });
                disable(refresh, reason("catalog") || unavailable);
            }

            function calibrate(body) {
                const calibration = panel(body, "Calibration");
                add(calibration, "p", "Keep the room empty during capture. Check both minimums before finishing. " +
                    "An acknowledgement alone cannot confirm calibration.");
                const actions = add(calibration, "div", "", "sense-row");
                const node = field(actions, "Calibration node", "select");
                add(node, "option", "Choose a node").value = "";
                for (const n of rows(server.nodes)) {
                    if (Number.isInteger(n.node_id) && n.node_id >= 0 && n.node_id <= 255) {
                        add(node, "option", "Node " + n.node_id).value = n.node_id;
                    }
                }
                const outcome = status(calibration, unavailable || "No calibration requested.");
                const measurement = status(calibration, "Measured state · Unknown");
                let capture;
                function measure(key) {
                    const reply = replies[key];
                    if (key !== "check") outcome.textContent = reply?.acknowledged === true ?
                        "Request acknowledged." : reply?.acknowledged === false ? "Request refused." : "Request outcome unknown.";
                    const m = reply?.measurement;
                    const known = ["none", "uncalibrated", "collecting", "fresh", "stale", "expired"].includes(m?.status);
                    measurement.textContent = known ? "Measured state · " + m.status + (m.status === "none" ? "" :
                        " · Frames " + number(m.frame_count) + " (minimum " + number(m.min_frames) +
                        ") · Seconds " + number(m.elapsed_s) + " (minimum " + number(m.min_duration_s) + ")") :
                        "Measured state · Unknown. Check calibration again.";
                    capture = ["collecting", "uncalibrated"].includes(m?.status) &&
                        typeof m.capture === "string" ? m.capture : "";
                    controls();
                }
                const begin = action(actions, "begin", () => ({ node_id: Number(node.value) }),
                    () => measure("begin"), "Preview starting calibration on the selected node.");
                const finish = action(actions, "finish", () => ({ capture }),
                    () => measure("finish"), "Preview finishing the measured capture.");
                const check = action(actions, "check", empty, () => measure("check"));
                function controls() {
                    disable(node, reason("begin") || unavailable || (node.length === 1 && "No nodes available."));
                    disable(begin, reason("begin") || unavailable || (!node.value && "Choose a node."));
                    disable(finish, reason("finish") || unavailable || (!capture && "Check for a measured capture first."));
                    disable(check, reason("check") || unavailable);
                }
                node.onchange = controls;
                controls();
            }

            function recordingControls(recordings) {
                const recorder = panel(recordings, "Recordings");
                add(recorder, "p", "Stop ends whichever recording is active, including one started elsewhere. " +
                    "The last reported name may be out of date.", "ws-warning");
                const controlsRow = add(recorder, "div", "", "sense-row");
                const input = field(controlsRow, "Name for a new recording", "text");
                const exact = field(controlsRow, "Use this exact name", "checkbox");
                disable(input, reason("start") || unavailable);
                disable(exact, reason("start") || unavailable);
                const preview = status(recorder);
                add(recorder, "p", "Use up to 57 letters, digits, dots, hyphens or underscores, or 64 for an exact name. " +
                    "Start with a letter or digit. A six-character ending reduces collisions. Even after a list check, " +
                    "a simultaneous start with the same name can overwrite a recording.", "ws-secondary");
                const recordStatus = status(recorder, unavailable || server.recording_notice ||
                    (server.recording?.id ? "Last reported · " + text(server.recording.id) +
                        (server.recording.started_here ? " · Started here" : " · Started elsewhere") : "Recording status unknown."));
                const lists = add(recordings, "div", "", "sense-columns");
                const reported = panel(lists, "Recordings reported by RuView");
                const files = add(reported, "div");
                const local = panel(lists, "Local recording requests");
                local.hidden = Boolean(reason("history"));
                const capacity = status(local);
                const attempts = add(local, "div");
                let history, list, suffix = "", draft;
                function suggest() {
                    const taken = new Set(rows(list?.recordings).map(r => r.id));
                    const prior = suffix;
                    for (let attempt = 0; attempt < 8; attempt++) {
                        suffix = crypto.getRandomValues(new Uint32Array(1))[0].toString(16).padStart(6, "0").slice(-6);
                        if (suffix !== prior && !taken.has(input.value.trim() + "_" + suffix)) break;
                        suffix = "";
                    }
                    updateName();
                }
                function updateName() {
                    input.maxLength = exact.checked ? 64 : 57;
                    draft = proposal(input.value, exact.checked, suffix, list, history);
                    disable(ending, reason("ending") || unavailable || (exact.checked && "Exact names have no ending.") ||
                        (!input.value.trim() && "Enter a recording name."));
                    disable(start, reason("start") || unavailable || draft.reason);
                    preview.textContent = reason("start") ? "Only operators can request recordings." :
                        [draft.name && "Proposed name · " + draft.name, draft.reason].filter(Boolean).join(" · ");
                }
                function record(key, req) {
                    const reply = replies[key];
                    const message = reply?.success === true ? "Server reported " + key + " · " +
                        text(reply.recording_id) : reply?.success === false ? "Server refused · " +
                        text(reply.error) : "Recording outcome unknown. Check the server before retrying.";
                    recordStatus.textContent = message;
                    if (key === "start") {
                        const outcome = reply?.success === true ? "started" : reply?.success === false ? "refused" : "unanswered";
                        showHistory({ ...history, remaining: history.remaining - 1, requests: [...history.requests,
                            { name: req.name, requested_at: fixture.checked_at, outcome }] });
                        updateName();
                    }
                }
                function showList(value) {
                    list = value;
                    files.replaceChildren();
                    if (!Array.isArray(list?.recordings) || list.problem || list.left_out) {
                        add(files, "p", unavailable || "Complete list unavailable.", "ws-warning");
                    } else if (!list.recordings.length) add(files, "p", "No recordings.");
                    for (const file of rows(list?.recordings)) facts(files, { Name: text(file.id),
                        Frames: number(file.frames), Size: number(file.size_bytes, " B"), "Last written": time(file.modified_epoch) });
                }
                function showHistory(value) {
                    attempts.replaceChildren();
                    history = value;
                    if (!Array.isArray(value?.requests) || !Number.isSafeInteger(value.limit) || value.limit < 1 ||
                        value.remaining !== value.limit - value.requests.length || value.remaining < 0 ||
                        value.requests.some(r => !r?.name || !Number.isSafeInteger(r.requested_at))) {
                        history = null;
                        capacity.textContent = "Local history unavailable. Refresh before starting.";
                        return;
                    }
                    capacity.textContent = value.requests.length + " of " + value.limit + " requests kept · " +
                        value.remaining + " remaining";
                    if (value.last_refusal) capacity.textContent += " · Last local refusal: " +
                        text(value.last_refusal.name) + " · " + time(value.last_refusal.requested_at);
                    for (const row of [...value.requests].reverse()) facts(attempts, { Name: text(row.name),
                        Requested: time(row.requested_at), Outcome: text(row.outcome) });
                }
                const ending = action(controlsRow, "ending", () => ({ id: input.value.trim() }), suggest);
                const start = action(controlsRow, "start", () => ({ name: draft.name, exact: exact.checked }),
                    req => record("start", req), "Preview a recording request. A concurrent start can overwrite the same name.");
                const stop = action(controlsRow, "stop", empty, req => record("stop", req));
                disable(stop, reason("stop") || unavailable);
                const refreshList = action(reported, "list", empty, () => {
                    showList(replies.list);
                    updateName();
                });
                disable(refreshList, reason("list") || unavailable);
                action(local, "history", empty, () => {
                    showHistory(history || replies.history);
                    updateName();
                });
                input.oninput = exact.onchange = suggest;
                showList(available ? fixture.list : null);
                if (!local.hidden) showHistory(fixture.history);
                updateName();
            }

            nativeReadings(pages.get("Sense").body);
            providerReadings(pages.get("RuView").body);
            serverSettings(pages.get("Server").body);
            calibrate(pages.get("Calibration").body);
            recordingControls(pages.get("Recordings").body);
        }

        function reset() {
            review?.close();
            review = null;
            grid?.destroy();
            grid = null;
            page.replaceChildren();
        }
        const life = new AbortController();
        doc.defaultView.addEventListener("keydown", e => {
            if (e.ctrlKey && e.shiftKey && e.key === "F12") review?.close();
        }, { capture: true, signal: life.signal });
        page.oninput = () => review?.close();
        render();
        return {
            update(next) {
                if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
                    next.revision <= context.revision) return false;
                const sameRole = !next.role || next.role === context.role;
                const keys = sameRole ? grid?.state().keys : [];
                if (!sameRole) previous = null;
                context = { ...context, ...next };
                reset();
                render(keys);
                return true;
            },
            destroy() {
                destroyed = true;
                life.abort();
                reset();
                page.remove();
            }
        };
    }
    return { version: 1, createRegistry, mount, room, proposal, fields };
});
