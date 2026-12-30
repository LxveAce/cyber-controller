(function (root, factory) {
    "use strict";
    if (typeof module === "object" && module.exports) {
        module.exports = factory(require("../../kit/grid.js"),
            require("../../kit/query.js"));
    } else root.CCSensing = factory(root.CCGrid, root.CCQuery);
})(globalThis, function (grids, query) {
    "use strict";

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
        if (s?.total !== nodes.length || s.fresh !== fresh || s.occupied !== occupied ||
            s.any_occupied !== (occupied > 0)) return unknown("Summary does not match the readings.");
        if (!fresh) return unknown("All readings are stale.", accepted);
        const message = fresh + " of " + nodes.length + " fresh · " + occupied + " reporting presence";
        if (!occupied && fresh < nodes.length) return unknown(message + " · Other readings are stale.", accepted);
        return { result: occupied ? "Occupied" : "Clear", message, accepted };
    }

    function proposal(input, exact, suffix, list, history) {
        const base = input.trim();
        const automatic = !exact && suffix == null;
        const name = exact || automatic ? base : base + "_" + suffix;
        if (!exact && !automatic && base && !/^[0-9a-f]{6}$/.test(suffix)) return { reason: "Choose New ending." };
        if (!/^[a-z0-9][a-z0-9._-]*$/i.test(base) || /^(start|stop|list)$/i.test(base) ||
            name.length > 64 || !exact && base.length > 57) return { reason: "Choose a valid, non-reserved name." };
        if (!history) return { name, reason: "Refresh local history before starting." };
        if (!history.remaining) return { name, reason: "Local recording history is full." };
        if (automatic) return { name: base + " + automatic ending" };
        if (!Array.isArray(list?.recordings) || list.problem || list.left_out ||
            list.recordings.some(r => typeof r?.id !== "string")) {
            return { name, reason: "Refresh the complete recording list before starting." };
        }
        if (list.recordings.some(r => r.id === name)) return { name, reason: "Name already in use." };
        return { name };
    }

    // The native snapshot has at most 256 nodes. Filter that exact snapshot, so the
    // verdict always describes the same room, even while the grid shows a subset.
    function nodePage(nodes, { expression, sort, cursor, limit, revision, requestRevision }) {
        const answer = { revision, requestRevision, total: nodes.length };
        let subset = nodes.slice(), rest = expression.trim(), depth = 0;
        const clause = /^(\w+)\s*==\s*("(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:e[+-]?\d+)?)/i;
        const invalid = { ...answer, valid: false, diagnostic: { start: 0, end: expression.length } };
        while (rest) {
            if (rest.startsWith("(")) {
                rest = rest.slice(1).trimStart();
                depth++;
                continue;
            }
            const match = rest.match(clause);
            if (!match) return invalid;
            const column = fields.find(f => f.id === match[1]);
            let value;
            try { value = JSON.parse(match[2]); } catch { return invalid; }
            if (!column || typeof value !== column.type) return invalid;
            subset = subset.filter(row => row[column.id] === value);
            rest = rest.slice(match[0].length).trimStart();
            while (rest.startsWith(")") && depth) {
                rest = rest.slice(1).trimStart();
                depth--;
            }
            if (rest && !/^and\s+\S/.test(rest)) return invalid;
            rest = rest.replace(/^and\s+/, "");
        }
        if (depth) return invalid;
        if (sort.length) {
            const { id, direction } = sort[0];
            const sign = direction === "asc" ? 1 : -1;
            subset.sort((a, b) => a[id] === b[id] ? 0 : a[id] == null ? 1 : b[id] == null ? -1 :
                a[id] < b[id] ? -sign : sign);
        }
        const start = Number(cursor);
        return { ...answer, valid: true, matched: subset.length, page: subset.slice(start, start + limit),
            nextCursor: start + limit < subset.length ? String(start + limit) : null };
    }

    function sourceLabel(server, elapsed) {
        if (!server?.configured) return server ? "No server configured" : "Server unknown";
        if (!server.reachable) return "Server unreachable";
        const { latest, status } = server;
        if (elapsed >= 10000 || latest?.state === "stale" || status?.source_state === "stale" ||
            (latest?.age_ms ?? 0) + elapsed >= 10000 || (status?.last_frame_age_ms ?? 0) + elapsed >= 10000)
            return "Stale";
        if (status?.waiting_for_frames || status?.source_state === "disconnected" ||
            latest?.state === "no_data") return "Waiting for frames";
        if (status?.source_state === "synthetic") return "Simulation";
        if (status?.source_state === "live_unverified") return "Unverified source";
        if (status?.source_state === "live_verified" && latest?.state === "fresh" &&
            Number.isFinite(latest.age_ms) && latest.age_ms >= 0) return "Live";
        return "Unknown source";
    }

    function mount(host, options) {
        const doc = host.ownerDocument;
        const { documentId, onEvent = () => {} } = options;
        const page = add(host, "section", "", "sensing");
        page.dataset.workspace = "";
        page.setAttribute("aria-label", "Sensing");
        let context = options, active = "Sense", destroyed = false, generation = 0, grid;
        let timer, ageTimer, refresh;
        page.setAttribute("role", "region");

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

        function build() {
            const operator = context.role === "operator";
            if (!operator && context.role !== "viewer") {
                add(page, "p", "Sensing access denied.", "ws-warning").role = "alert";
                return;
            }
            let server, selection, config, capture, list, history, lastNative, lastRead;
            let readingBusy = false, nativeBusy = false, configBusy = false;
            let historical = false, nativeCurrent = false;
            let edit = 0, writing = false, stopping = false, recorderVersion = 0;
            const tickets = new Map();
            const bodyOf = name => pages.get(name).body;
            const title = add(page, "div", "", "sense-title");
            const mounted = () => !destroyed && page.contains(title);
            const verdict = add(title, "strong", "Room · Unknown");
            const profileName = add(title, "span", operator ? "Reading profile…" : "Viewer");
            const source = add(title, "span", "Server unknown");
            const tabs = add(page, "div", "", "sense-tabs");
            tabs.role = "tablist";
            tabs.setAttribute("aria-label", "Sensing views");
            const pages = new Map();
            function select(name, focus) {
                active = name;
                if (name === "Recordings" && selection) refreshLists();
                if (name === "Calibration" && selection) checkCalibration();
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

            async function read(name, receive) {
                const epoch = generation;
                const ticket = Symbol();
                tickets.set(name, ticket);
                const reply = await context.attempt("sensing." + name, {});
                if (destroyed || epoch !== generation || tickets.get(name) !== ticket) return;
                const data = reply?.result;
                if (data?.selection && selection && data.selection !== selection &&
                    !["config", "reading"].includes(name)) {
                    refresh();
                    return;
                }
                deliver(reply, receive);
            }

            async function write(name, body, receive) {
                const reply = await context.attempt("sensing." + name, { ...body, selection });
                // A new document revision can retire a read, but the server may already have acted.
                if (mounted()) deliver(reply, receive);
            }

            function deliver(reply, receive) {
                receive(reply?.state === "done" ? reply.result : null, reply?.reason || (reply?.state === "unknown" ?
                    "Outcome unknown. Check the server before trying again." : "Cancelled."), reply?.state);
            }

            const sense = bodyOf("Sense");
            const top = panel(sense, "Wi-Fi Sense · presence and motion");
            const roomNote = status(top);
            button(top, "Refresh readings", () => refresh());
            add(top, "p", "Native CSI reports presence and motion only. A sensed person is never a scan target.");
            const snapshot = panel(sense, "Last accepted native CSI snapshot");
            const tools = add(snapshot, "div", "", "sense-row");
            const checked = add(tools, "span");
            const filter = field(tools, "Filter", "search");
            filter.placeholder = 'node_id == "West"';
            filter.maxLength = 1024;
            const apply = () => grid.load({ expression: filter.value });
            button(tools, "Apply", apply);
            button(tools, "Clear", () => { filter.value = ""; apply(); });
            filter.onkeydown = event => {
                if (event.key === "Enter") apply();
                if (event.key === "Escape") {
                    event.preventDefault();
                    filter.value = grid.state().expression;
                }
            };
            let accepted = [];
            grid = grids.mount(add(snapshot, "div", "", "sense-grid"), {
                documentId, revision: context.revision, fields, label: "Accepted readings",
                table: "sensing.nodes", schemaVersion: 1, rowKey: "node_id", density: context.density,
                post: (_, request) => nodePage(accepted, request),
                emit(event) {
                    if (["filterByValue", "addToFilter"].includes(event.type)) {
                        filter.value = query.addToFilter(event.type === "addToFilter" ?
                            grid.state().expression : "", fields.find(f => f.id === event.id), event.value);
                        apply();
                    } else onEvent(event);
                }
            });
            const lower = add(sense, "div", "", "sense-columns");
            const rejected = panel(lower, "Rejected readings");
            const rejectedRows = add(rejected, "div");
            const quality = panel(lower, "RuView signal quality");
            const signal = status(quality);
            add(quality, "p", "Check the frame gap before using a reading. RuView estimates do not change the room verdict.");

            function native(data, error) {
                const reading = room(data);
                verdict.textContent = "Room · " + reading.result;
                roomNote.textContent = data ? reading.message : error;
                nativeCurrent = reading.accepted.length > 0;
                if (nativeCurrent) {
                    const changed = JSON.stringify(accepted) !== JSON.stringify(reading.accepted);
                    accepted = reading.accepted;
                    lastNative = Date.now();
                    checked.textContent = "Checked " + time(lastNative / 1000);
                    if (changed) grid.load({ revision: context.revision });
                } else if (lastNative != null) {
                    checked.textContent = "Historical · " + time(lastNative / 1000);
                }
                if (!data?.supported) return;
                rejectedRows.replaceChildren();
                add(rejectedRows, "p", "Older entries omitted: " + number(data.not_taken_dropped));
                if (!data.not_taken.length) add(rejectedRows, "p", "No rejections.");
                for (const r of data.not_taken) {
                    const line = add(rejectedRows, "div", "", "sense-row");
                    add(line, "strong", text(r.port), "ws-warning");
                    add(line, "span", text(r.words));
                    add(line, "span", time(r.said_at), "ws-secondary");
                }
            }

            const provider = bodyOf("RuView");
            const timing = status(provider);
            const problem = status(provider);
            const readings = add(provider, "div");
            function providerReadings() {
                if (!server.reachable && server.configured) {
                    historical = readings.childElementCount > 0;
                    return;
                }
                historical = false;
                const open = [...readings.querySelectorAll("details")].map(row => row.open);
                const focus = [...readings.querySelectorAll("summary")].indexOf(doc.activeElement);
                readings.replaceChildren();
                if (!server?.reachable) return;
                const report = add(readings, "div", "", "sense-columns");
                const latest = panel(report, "Latest reading");
                const r = server.latest;
                if (r?.state === "fresh") {
                    facts(latest, { Motion: text(r.motion_level), Presence: flag(r.presence),
                        Confidence: number(r.confidence), "Mean signal": number(r.mean_rssi, " dBm"),
                        Posture: text(r.posture), "Signal quality": number(r.signal_quality_score),
                        "Quality verdict": text(r.quality_verdict), Nodes: number(r.node_count),
                        "Age at read": number(r.age_ms, " ms"), Tick: number(r.tick),
                        Variance: number(r.variance), "Motion power": number(r.motion_band_power),
                        "Breathing power": number(r.breathing_band_power), "Dominant frequency": number(r.dominant_freq_hz, " Hz") });
                } else add(latest, "p", r?.state === "stale" ? "Stale · " + number(r.age_ms, " ms") :
                    r?.state === "no_data" ? "Waiting for a reading." : "Unknown", "ws-warning");
                const nodes = panel(report, "Nodes");
                if (!rows(server.nodes).length) add(nodes, "p", Array.isArray(server.nodes) ? "No nodes." : "Unknown");
                for (const n of rows(server.nodes)) {
                    facts(nodes, { Node: number(n.node_id), Status: text(n.status),
                        "Last frame": number(n.last_seen_ms, " ms ago"), Signal: number(n.rssi_dbm, " dBm"),
                        CSI: text(n.csi_status), "Last CSI": number(n.csi_last_seen_ms, " ms ago"),
                        Motion: text(n.motion_level), People: n.person_count_valid === false ? "Unknown" : number(n.person_count),
                        "Position configured": flag(n.position_configured) });
                }
                const vitals = panel(report, "Vital signs");
                const v = server.vitals;
                add(vitals, "p", "Estimates only. Do not use for diagnosis or medical decisions.", "ws-secondary");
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
                readings.querySelectorAll("details").forEach((row, i) => { row.open = !!open[i]; });
                readings.querySelectorAll("summary")[focus]?.focus({ preventScroll: true });
            }

            const settings = bodyOf("Server");
            const form = panel(settings, "Server");
            const guide = add(form, "details");
            add(guide, "summary", "RuView walkthrough");
            add(guide, "p", "Get permission from everyone in the room before sensing or recording. " +
                "Choose a profile or save a local address. Keep unauthenticated simulations on loopback.");
            add(guide, "p", "Check operations and the source in RuView. Calibrate in an empty room, " +
                "then check both minimums. Switching servers or leaving this page never stops recording.");
            const saveNote = status(form);
            let profile, choices, url, token, use, save;
            if (operator) {
                const row = add(form, "div", "", "sense-row");
                choices = field(row, "Saved RuView profiles", "select");
                use = button(row, "Use profile · WRITES", () => changeProfile("use", { name: choices.value }));
                choices.onchange = controls;
                const inputs = add(form, "div", "", "sense-row");
                profile = field(inputs, "Profile name", "text");
                profile.maxLength = 60;
                url = field(inputs, "RuView server address", "url");
                url.maxLength = 2048;
                token = field(inputs, "Token, if the server wants one", "password");
                token.maxLength = 512;
                inputs.oninput = () => { edit++; };
                save = button(inputs, "Save · WRITES", () => changeProfile("save", {
                    name: profile.value.trim() || null, url: url.value.trim(), token: token.value
                }));
                add(form, "p", "Leave the mask to keep a token at the same address. " +
                    "A blank token removes it. Clear the name and address to disconnect.");
            } else saveNote.textContent = "Only operators can read or edit profiles.";

            function restoreToken() {
                token.value = config?.token_set ? "••••••" : "";
            }

            async function changeProfile(name, data) {
                writing = true;
                const before = edit;
                controls();
                try {
                    await write(name, data, (saved, why) => {
                        saveNote.textContent = !saved ? why : saved.run_only ?
                            "For this run only. " + text(saved.problem) : "Saved.";
                        if (saved) {
                            if (before === edit) edit = 0;
                            resetSelection();
                            readConfig().then(() => { if (!token.value) restoreToken(); });
                        }
                    });
                } finally {
                    restoreToken();
                    writing = false;
                    controls();
                    if (mounted() && doc.activeElement === doc.body) (name === "save" ? save : use).focus();
                }
            }

            function readConfig() {
                configBusy = true;
                return read("config", (data, why) => {
                    if (!data) {
                        saveNote.textContent = why;
                        return;
                    }
                    if (selection && selection !== data.selection) resetSelection();
                    config = data;
                    selection = data.selection;
                    profileName.textContent = "Profile · " + (data.active || "Unnamed") +
                        (data.url ? " · " + data.url : " · No server configured");
                    const chosen = choices.value;
                    choices.replaceChildren();
                    add(choices, "option", "Choose a saved profile").value = "";
                    for (const key of data.profiles) add(choices, "option", key).value = key;
                    choices.value = edit && data.profiles.includes(chosen) ? chosen : data.active;
                    if (!edit) {
                        profile.value = data.active;
                        url.value = data.url;
                        restoreToken();
                    }
                    controls();
                    readServer();
                    if (active === "Recordings") refreshLists();
                    if (active === "Calibration") checkCalibration();
                }).finally(() => { configBusy = false; });
            }

            const columns = add(settings, "div", "", "sense-columns");
            const operations = panel(columns, "Server operations");
            const opNote = status(operations, "Check support without running commands.");
            const checkOps = button(operations, "Check server operations", () => {
                read("operations", (data, why) => {
                    checks.replaceChildren();
                    opNote.textContent = !data ? why : data.operations.length ?
                        "Unknown means the check was inconclusive." : "No operations reported.";
                    for (const op of rows(data?.operations)) facts(checks, {
                        Operation: text(op.name), Kind: text(op.kind), Availability: text(op.status)
                    });
                });
            });
            const checks = add(operations, "div");
            const catalog = panel(columns, "Models and LoRA profiles");
            const catalogNote = status(catalog);
            const catalogButton = button(catalog, "Refresh catalog", () => {
                read("catalog", (data, why) => {
                    if (!data) {
                        results.replaceChildren();
                        catalogNote.textContent = why;
                        return;
                    }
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
            });
            const results = add(catalog, "div");

            const calibration = panel(bodyOf("Calibration"), "Calibration");
            add(calibration, "p", "Keep the room empty during capture. Check both minimums before finishing. " +
                "An acknowledgement alone cannot confirm calibration.");
            const actions = add(calibration, "div", "", "sense-row");
            const node = field(actions, "Calibration node", "select");
            node.onchange = controls;
            const begin = button(actions, "Start calibration · WRITES",
                () => calibrate("begin", { node_id: Number(node.value) }));
            const finish = button(actions, "Finish calibration · WRITES",
                () => calibrate("finish", { capture }));
            const check = button(actions, "Check calibration", checkCalibration);
            const outcome = status(calibration);
            const measurement = status(calibration, "Measured state · Unknown");
            function nodes() {
                const ids = [...new Set(rows(server?.nodes).map(n => n.node_id)
                    .filter(id => Number.isInteger(id) && id >= 0 && id <= 255))];
                if (node.length && node.dataset.ids === ids.join()) return;
                const selected = node.value;
                node.dataset.ids = ids.join();
                node.replaceChildren();
                add(node, "option", "Choose a node").value = "";
                for (const id of ids) add(node, "option", "Node " + id).value = id;
                if (selected && ids.includes(Number(selected))) node.value = selected;
            }
            function checkCalibration() {
                capture = null;
                controls();
                return read("check", (m, why) => {
                    measurement.textContent = !m ? "Measured state · Unknown. " + why :
                        "Measured state · " + m.status + " · Frames " + number(m.frame_count) +
                        " (minimum " + number(m.min_frames) + ") · Seconds " + number(m.elapsed_s) +
                        " (minimum " + number(m.min_duration_s) + ") · Nodes " +
                        (m.source_node_ids?.join(", ") || "Unknown");
                    capture = m?.capture;
                    controls();
                });
            }
            async function calibrate(name, body) {
                writing = true;
                controls();
                await write(name, body, (data, why) => {
                    outcome.textContent = !data ? why : [
                        data.acknowledged === true ? "Request acknowledged." :
                            data.acknowledged === false ? "Request refused." : "Acknowledgement uncertain.",
                        data.problem
                    ].filter(Boolean).join(" ");
                    checkCalibration();
                });
                writing = false;
                controls();
            }

            const recordings = bodyOf("Recordings");
            const recorder = panel(recordings, "Recordings");
            add(recorder, "p", "Get permission before recording. Leaving or switching servers never stops a recording.");
            const controlsRow = add(recorder, "div", "", "sense-row");
            const input = field(controlsRow, "Name for a new recording", "text");
            input.maxLength = 64;
            const exact = field(controlsRow, "Use this exact name", "checkbox");
            const ending = button(controlsRow, "New ending", suggest);
            const automatic = button(controlsRow, "Automatic ending", () => {
                suffix = null;
                controls();
            });
            const start = button(controlsRow, "Start · WRITES", () => record("start", {
                name: input.value.trim(), exact: exact.checked, ending: exact.checked ? null : suffix
            }));
            start.dataset.startCommand = "sensing.start";
            const preview = status(recorder);
            add(recorder, "p", "Start with a letter or digit. Use up to 57 letters, digits, dots, hyphens " +
                "or underscores, or 64 for an exact name. Concurrent starts can overwrite a recording. " +
                "An automatic ending may be unchecked if the list is incomplete.");
            const lastReported = status(recorder);
            const stopRow = add(recorder, "div", "", "sense-row");
            const stop = button(stopRow, "Stop recording · STOP", () => record("stop", {}));
            add(stopRow, "strong", "Stop ends whatever the server is recording, even if another program started it.", "ws-warning");
            const startStatus = status(recorder);
            const stopStatus = status(recorder);
            add(recorder, "p", "Neither a server file nor a local request proves current activity.");
            const lists = add(recordings, "div", "", "sense-columns");
            const reported = panel(lists, "Recordings reported by RuView");
            const listButton = button(reported, "Refresh list", readList);
            const files = add(reported, "div");
            const local = panel(lists, "Local recording requests");
            local.hidden = !operator;
            button(local, "Refresh local history", readHistory);
            const capacity = status(local);
            const attempts = add(local, "div");
            let suffix = null;
            input.oninput = exact.onchange = controls;
            function suggest() {
                const taken = new Set(rows(list?.recordings).map(r => r.id));
                const prior = suffix;
                for (let draw = 0; draw < 8; draw++) {
                    suffix = crypto.getRandomValues(new Uint32Array(1))[0].toString(16).padStart(6, "0").slice(-6);
                    if (suffix !== prior && !taken.has(input.value.trim() + "_" + suffix)) break;
                    suffix = "";
                }
                controls();
            }
            function readList() {
                return read("list", (value, why) => {
                    list = value;
                    files.replaceChildren();
                    if (!list?.recordings) add(files, "p", list?.problem?.message ||
                        (list ? "No server configured." : why), "ws-warning");
                    else if (list.left_out) add(files, "p", "Partial list · Rows omitted: " + list.left_out, "ws-warning");
                    else if (!list.recordings.length) add(files, "p", "No recordings.");
                    for (const file of rows(list?.recordings)) facts(files, { Name: text(file.id),
                        Frames: number(file.frames), Size: number(file.size_bytes, " B"), "Last written": time(file.modified_epoch) });
                    controls();
                });
            }
            function readHistory() {
                return read("history", (value, why) => {
                    history = value;
                    attempts.replaceChildren();
                    capacity.textContent = !value ? why : value.requests.length + " of " +
                        value.limit.toLocaleString("en-US") + " requests kept · " + value.remaining + " remaining";
                    if (value?.last_refusal) capacity.textContent += " · Last local refusal: " +
                        text(value.last_refusal.name) + " · " + time(value.last_refusal.requested_at);
                    for (const row of rows(value?.requests).reverse()) facts(attempts, {
                        Name: text(row.name), Requested: time(row.requested_at), Outcome: text(row.outcome)
                    });
                    controls();
                });
            }
            function refreshLists() {
                readList();
                if (operator) readHistory();
            }
            async function record(name, body) {
                if (name === "start") writing = true;
                else stopping = true;
                controls();
                const target = selection;
                const version = ++recorderVersion;
                await write(name, body, (data, why, state) => {
                    const overtaken = target !== selection || version !== recorderVersion;
                    recorderVersion++;
                    if (overtaken) {
                        lastReported.textContent = "Current recording unknown. Check the server.";
                    } else if (data?.outcome === "unknown" || state === "unknown") {
                        lastReported.textContent = "Last reported name unknown. Check the server and refresh the list.";
                    } else if (["stopped", "nothing recording"].includes(data?.outcome)) {
                        lastReported.textContent = "No current name known.";
                    } else if (data?.reported_id) {
                        lastReported.textContent = "Last reported · " + data.reported_id;
                    }
                    const message = {
                        started: "Recording started.", stopped: "Recording stopped.",
                        "already recording": "The server is already recording.",
                        "nothing recording": "The server was not recording.",
                        refused: "Request refused.", unknown: "Recording outcome unknown."
                    };
                    const reply = !data ? why : [
                        message[data.outcome], data.requested_id && "Requested · " + data.requested_id,
                        data.reported_id && "Reported · " + data.reported_id, data.watermark, data.note, data.problem
                    ].filter(Boolean).join(" ");
                    const line = name === "start" ? startStatus : stopStatus;
                    line.textContent = (target === selection ? "" : "Previous server · ") +
                        (name === "start" ? "Start reply · " : "Stop reply · ") + reply;
                    refreshLists();
                    readServer();
                });
                if (name === "start") {
                    writing = false;
                    exact.checked = false;
                } else stopping = false;
                controls();
            }

            function controls() {
                const unavailable = !selection || !(config?.url || server?.configured) ?
                    "Choose a server." : "";
                const denied = operator ? "" : "Only operators can do this.";
                const busy = writing ? "Waiting for a reply." : "";
                if (operator) {
                    const pending = !selection && "Read the current profile first.";
                    disable(use, busy || pending || (!choices.value && "Choose a saved profile."));
                    disable(save, busy || pending);
                }
                for (const item of [checkOps, catalogButton, check, listButton]) disable(item, unavailable);
                disable(node, denied || unavailable || (node.length <= 1 && "No reported nodes."));
                disable(begin, denied || busy || unavailable || (!node.value && "Choose a node."));
                disable(finish, denied || busy || unavailable || (!capture && "Check for a measured capture first."));
                disable(stop, denied || unavailable || (stopping && "Waiting for Stop."));
                if (mounted() && context.requests) {
                    if (operator && !unavailable) context.requests["sensing.stop"] = { selection };
                    else delete context.requests["sensing.stop"];
                }
                for (const item of [input, exact]) disable(item, denied || unavailable);
                for (const item of [ending, automatic]) disable(item, denied || unavailable ||
                    (exact.checked && "Exact names have no ending.") || (!input.value.trim() && "Enter a name."));
                const draft = proposal(input.value, exact.checked, suffix, list, history);
                disable(start, denied || unavailable || busy || (stopping && "Waiting for Stop.") || draft.reason);
                preview.textContent = denied || unavailable || [
                    draft.name && "Proposed name · " + draft.name, draft.reason
                ].filter(Boolean).join(" · ");
            }

            function resetSelection() {
                generation++;
                selection = config = server = history = list = capture = lastRead = null;
                historical = false;
                for (const el of [measurement, outcome, startStatus, stopStatus, lastReported, capacity, opNote,
                    catalogNote, checks, results, files, attempts, signal, problem, timing, readings]) el.replaceChildren();
                source.textContent = "Server unknown";
                profileName.textContent = operator ? "Reading profile…" : "Viewer";
                exact.checked = false;
                nodes();
                controls();
            }

            function age() {
                const elapsed = Math.max(0, Date.now() - lastRead);
                const label = sourceLabel(server, elapsed);
                source.textContent = "RuView · " + label;
                source.className = label === "Live" ? "ws-data" : "ws-warning";
                const measured = server?.latest?.age_ms;
                timing.textContent = [label, historical && "Historical readings",
                    server?.status?.source, server?.info?.version && "Version " + server.info.version,
                    "Read " + time(server?.read_at), "Measurement age " +
                    (Number.isFinite(measured) ? number(Math.round(measured + elapsed), " ms") : "Unknown"),
                    "Frame gap " + number(server?.status?.last_frame_age_ms, " ms")].filter(Boolean).join(" · ");
                if (nativeCurrent && Date.now() - lastNative >= 10000) native(null, "Native readings are stale.");
            }

            async function readServer() {
                if (readingBusy || !mounted()) return;
                readingBusy = true;
                const requestedAt = Date.now();
                const version = recorderVersion;
                const epoch = generation;
                try {
                    await read("reading", (data, why) => {
                        if (!data) {
                            problem.textContent = why;
                            historical = readings.childElementCount > 0;
                            lastRead = Date.now() - 10000;
                            age();
                            return;
                        }
                        if (selection !== data.selection) {
                            if (selection) resetSelection();
                            if (operator) {
                                readConfig();
                                return;
                            }
                            selection = data.selection;
                            if (active === "Recordings") refreshLists();
                            if (active === "Calibration") checkCalibration();
                        }
                        server = data;
                        lastRead = requestedAt;
                        problem.textContent = data.problem ?
                            (data.reachable ? "Partial reading · " : "") + data.problem.message : "";
                        signal.textContent = "Quality " + number(data.latest?.signal_quality_score) +
                            " · " + text(data.latest?.quality_verdict) + " · Frame gap " +
                            number(data.status?.last_frame_age_ms, " ms");
                        if (version === recorderVersion) lastReported.textContent = data.recording ?
                            "Last reported · " + data.recording.id +
                            (data.recording.started_here ? " · Started here" : " · Started elsewhere") :
                            "No current name known. Check the server before starting again.";
                        providerReadings();
                        age();
                        nodes();
                        controls();
                    });
                } finally {
                    readingBusy = false;
                    if (mounted() && selection && (generation !== epoch || version !== recorderVersion)) readServer();
                }
            }

            refresh = (manual = true) => {
                if (!nativeBusy) {
                    nativeBusy = true;
                    read("view", native).finally(() => { nativeBusy = false; });
                }
                if (operator && (manual || !selection)) {
                    if (!configBusy) readConfig();
                } else readServer();
            };
            select(active);
            nodes();
            controls();
            queueMicrotask(() => { if (mounted()) refresh(); });
            timer = setInterval(() => refresh(false), 2000);
            ageTimer = setInterval(age, 1000);
        }

        function clear() {
            generation++;
            if (context.requests) delete context.requests["sensing.stop"];
            refresh = null;
            clearInterval(timer);
            clearInterval(ageTimer);
            grid?.destroy();
            page.replaceChildren();
        }
        build();
        return {
            update(next) {
                if (destroyed || next.documentId !== documentId || next.revision < context.revision) return false;
                const roleChanged = next.role && next.role !== context.role;
                context = { ...context, ...next };
                generation++;
                if (roleChanged) {
                    clear();
                    build();
                } else if (refresh) queueMicrotask(() => refresh?.());
                return true;
            },
            destroy() {
                destroyed = true;
                clear();
                page.remove();
            }
        };
    }

    return { version: 1, mount, room, proposal, nodePage, sourceLabel };
});
