(function (root, factory) {
    "use strict";
    if (typeof module === "object" && module.exports) {
        module.exports = factory(require("../../kit/registry.js"), require("../../kit/run-bar.js"),
            require("../../kit/grid.js"), require("../../kit/query.js"));
    } else root.CCHosts = factory(root.CCCommandRegistry, root.CCRunBar, root.CCGrid, root.CCQuery);
})(globalThis, function (commands, runs, grids, query) {
    "use strict";

    const scenarios = {
        scan: "Read fixture",
        intrusive: "This scan is intrusive",
        impact: "This scan can take a service down"
    };
    const catalog = {
        pages: ["hosts"], contexts: ["hosts"], roles: ["operator", "viewer"],
        capabilities: ["fixture", "local"],
        handlers: ["scan", "intrusive", "impact", "open", "inventory", "check", "import",
            "stop", "compare", "export", "delete-scan", "delete-survey"].map(name => "hosts." + name)
    };

    function createRegistry({ slug, ...manifest }) {
        if (slug !== "hosts") throw new Error("Invalid Hosts & services slug");
        return commands.createRegistry({ ...manifest, revision: "hosts-fixture-v1", disabled: {} }, catalog);
    }

    const fields = [
        { id: "target", label: "Target", required: true },
        { id: "profile", label: "Profile", options: ["Inventory", "Services", "Survey", "Sweep"] },
        { id: "engine", label: "Engine", options: ["Fixture reader"] },
        { id: "ports", label: "Ports" },
        { id: "discover", label: "Find live hosts first", options: ["", "Yes", "No"] },
        { id: "identify", label: "Identify services", options: ["", "Yes", "No"] },
        { id: "service", label: "Service" },
        { id: "address", label: "Address" },
        { id: "seconds", label: "Stop after (seconds)" },
        { id: "targets", label: "Targets" }
    ];
    const defaults = Object.fromEntries(fields.map(f => [f.id, f.options?.[0] ?? ""]));
    function format(values) {
        return JSON.stringify(Object.fromEntries(Object.entries(values).filter(([, value]) => value !== "")));
    }
    function parse(line) {
        const data = JSON.parse(line);
        if (!data || Array.isArray(data) || typeof data !== "object" ||
            !data.target || !data.profile || !data.engine) return null;
        return { ...defaults, ...data };
    }

    const tables = {
        Hosts: [["address", "Address", "ip"], ["name", "Name"], ["state", "State"], ["vendor", "Vendor"]],
        Services: [["address", "Address", "ip"], ["port", "Port", "number"], ["protocol", "Protocol"],
            ["service", "Service"], ["state", "State"]],
        Sightings: [["name", "Name"], ["kind", "Kind"], ["seen", "Last seen", "timestamp"]]
    };
    function schema(tab) {
        return [...tables[tab], ["id", "ID"]].map(([id, label, type = "string"]) => ({
            id, label, type, unit: null, cardinality: "one", nullable: id !== "id", hidden: id === "id"
        }));
    }

    function mount(host, options) {
        const { registry, documentId, fixture, role, stopAll, onEvent = () => {} } = options;
        const doc = host.ownerDocument;
        const access = {
            documentId, context: "hosts", role, host: options.host,
            capabilities: { fixture: fixture?.synthetic === true, local: options.local === true }
        };
        const descriptor = name => registry.commands.find(item => item.id === "hosts." + name);
        const reason = name => registry.reason("hosts." + name, access);
        function resolve(name, request, revision) {
            const id = "hosts." + name;
            const item = registry.resolve({ id, request, revision, documentId,
                registryRevision: registry.revision }, { ...access, revision });
            if (item.handler !== id || item.page !== "hosts") throw new Error("Handler unavailable");
            return item;
        }

        function add(parent, tag, text = "", className = "") {
            const node = doc.createElement(tag);
            node.textContent = text;
            node.className = className;
            parent.append(node);
            return node;
        }
        function button(parent, label, action) {
            const node = add(parent, "button", label);
            node.type = "button";
            node.onclick = action;
            return node;
        }
        function select(parent, label, entries) {
            const control = add(add(parent, "label", label), "select");
            control.setAttribute("aria-label", label);
            for (const [value, text] of entries) add(control, "option", text).value = value;
            return control;
        }
        function disable(node, why) {
            node.disabled = Boolean(why);
            node.title = why || "";
            if (why) node.setAttribute("aria-description", why);
            else node.removeAttribute("aria-description");
        }
        const page = add(host, "section", "", "hosts-page");
        page.setAttribute("aria-label", "Hosts & services");
        page.setAttribute("data-workspace", "");
        const workspace = host.closest("[data-theme], [data-density]");
        page.dataset.theme = workspace?.dataset.theme || "dark";
        page.dataset.density = workspace?.dataset.density || "default";
        if (reason("open") || !fixture?.synthetic) {
            add(page, "p", reason("open") || "Synthetic fixture unavailable.", "ws-warning").role = "alert";
            return { update: () => false, destroy: () => page.remove() };
        }

        const records = new Map(fixture.scans.map(scan => [scan.runId, structuredClone(scan)]));
        let revision = options.revision ?? 0;
        let bar, grid, current, pending, selected;
        let tab = "Raw output";
        let sequence = 0;
        let disposed = false;
        const emit = (type, detail) => onEvent({ ...detail, type, documentId, revision });
        const nav = add(page, "div", "", "hosts-nav");
        const compose = button(nav, "Scan", () => show(null));
        const inventory = button(nav, descriptor("inventory").label, () => act("inventory", {}));
        const scans = select(nav, "Scans", []);
        scans.onchange = () => scans.value ? act("open", { runId: scans.value }) : show(null);
        const imported = button(nav, (descriptor("import")?.label || "Import Nmap XML…") + " · WRITES",
            () => act("import", { file: fixture.imported.file }));
        const mode = select(nav, "Job", Object.entries(scenarios).map(([key, label]) =>
            [key, key === "scan" ? label : label + " · TX"]));
        for (const option of mode.options) disable(option, reason(option.value));
        mode.onchange = () => buildBar(mode.value);
        add(nav, "strong", "Offline simulation · Synthetic data", "ws-warning");
        const notice = add(page, "div", "", "hosts-notice");
        notice.role = "status";
        const error = add(page, "div", "", "ws-danger hosts-notice");
        error.role = "alert";
        const composer = add(page, "div", "", "hosts-composer");
        const actions = add(page, "div", "", "hosts-actions");
        const summary = add(actions, "span", "", "ws-secondary");
        summary.role = "status";
        const finish = button(actions, "Finish replay", () => {
            update({ ...fixture.complete, ...key(), state: "completed", exit: 0 });
            tabButtons[tabNames.indexOf(tab)].focus();
        });
        const formats = select(actions, "Export format", ["JSON", "CSV", "XML"].map(f => [f, f]));
        const exportButton = button(actions, descriptor("export").label,
            () => act("export", { runId: current.runId, format: formats.value }));
        const remove = button(actions, "", () => act(deleteAction(), { runId: current.runId }));
        const layout = add(page, "div", "", "hosts-layout");
        const index = add(layout, "nav", "", "hosts-index");
        index.setAttribute("aria-label", "Hosts and services");
        const results = add(layout, "section", "", "hosts-results");
        results.setAttribute("aria-label", "Scan results");
        const tabs = add(results, "div", "", "hosts-tabs");
        tabs.role = "tablist";
        tabs.setAttribute("aria-label", "Results");
        const raw = add(results, "div", "", "hosts-raw");
        const saved = add(results, "div", "", "hosts-saved");
        const panel = add(results, "div", "", "hosts-panel");
        const tabNames = ["Raw output", "Hosts", "Services", "Changes", "Host", "Sightings"];
        const tabButtons = tabNames.map((name, i) => {
            const item = button(tabs, name, () => activate(name));
            item.role = "tab";
            item.onkeydown = e => {
                const target = { ArrowRight: (i + 1) % tabNames.length,
                    ArrowLeft: (i + tabNames.length - 1) % tabNames.length,
                    Home: 0, End: tabNames.length - 1 }[e.key];
                if (target == null) return;
                e.preventDefault();
                tabButtons[target].click();
                tabButtons[target].focus();
            };
            return item;
        });

        const dialog = add(page, "dialog", "", "hosts-review");
        const heading = add(dialog, "h2");
        const details = add(dialog, "pre");
        const controls = add(dialog, "div", "", "hosts-actions");
        const cancel = button(controls, "Cancel", dismiss);
        cancel.autofocus = true;
        const confirm = button(controls, "", () => {
            const action = pending;
            dismiss();
            if (action && action.revision === revision) act(action.name, action.request, true);
        });
        confirm.className = "ws-danger";
        const emergency = button(controls, "STOP ALL", () => { dismiss(); stopAll(); });
        emergency.className = "ws-danger";
        disable(emergency, !stopAll && "Emergency handler unavailable");
        dialog.oncancel = e => { e.preventDefault(); dismiss(); };

        function dismiss() {
            pending = null;
            if (dialog.open) dialog.close();
            bar?.dismiss();
        }

        function act(name, request, reviewed = false) {
            const command = resolve(name, request, revision);
            const { runId, older, format } = request;
            if (command.confirmation === "required" && !reviewed) {
                const verb = command.label + " · " + command.dangerClass.join(" · ");
                pending = { revision, request, name };
                heading.textContent = name.startsWith("delete-") ? "Delete this " + name.slice(7) + "?" : verb;
                dialog.setAttribute("aria-label", heading.textContent);
                details.textContent = ["Revision " + revision, "Synthetic data only",
                    runId || request.file || "Fixture location",
                    name.startsWith("delete-") ? "Simulate removal. The recording will stay in memory." :
                        name === "import" ? "Load the example recording into this session." :
                            "Simulate a program location check. No program will run."].join("\n");
                confirm.textContent = verb;
                dialog.showModal();
                cancel.focus();
                return;
            }
            switch (name) {
            case "inventory": show(fixture.inventory); break;
            case "open": show(records.get(runId)); break;
            case "import":
                records.set(fixture.imported.runId, fixture.imported);
                show(fixture.imported);
                notice.textContent = "Imported the synthetic XML example.";
                break;
            case "check":
                notice.textContent = "Fixture check only. Nmap availability is unknown.";
                break;
            case "compare":
                compare(records.get(older));
                break;
            case "export":
                emit("export", { runId, format, synthetic: true });
                notice.textContent = format + " export simulated for " + runId + ". No file written.";
                break;
            case "delete-scan":
            case "delete-survey":
                notice.textContent = command.label + " simulated. Recording retained.";
                break;
            }
        }

        function key() {
            const { revision, runId } = bar.job;
            return { documentId, revision, runId };
        }

        function update(event) {
            if (disposed || !bar?.active || event.documentId !== documentId ||
                event.revision !== bar.job.revision || event.runId !== bar.job.runId) return false;
            const { frames = [], snapshot = current, state, exit } = event;
            const terminal = ["completed", "failed", "interrupted"].includes(state);
            if (!terminal && !bar.update({ ...key(), state, rows: snapshot.hosts,
                startedAt: bar.job.startedAt ?? Date.now() })) return false;
            for (const frame of frames) {
                const data = frame.loss ? frame : { channel: frame.channel, bytes: new TextEncoder().encode(frame.text) };
                bar.append({ ...data, ...key() });
            }
            const record = { ...structuredClone(snapshot), runId: event.runId, state, profile: bar.job.inputs.profile,
                output: bar.stream.export(event.runId), literal: bar.job.literal, badge: bar.badge, exit };
            if (terminal) {
                records.set(event.runId, record);
                bar.update({ ...key(), state, exit, rows: snapshot.hosts });
                if (bar.job?.runId !== event.runId) return true;
            }
            current = record;
            refresh();
            return true;
        }

        function buildBar(name) {
            bar?.destroy();
            raw.replaceChildren();
            revision++;
            const descriptorForJob = descriptor(name);
            composer.replaceChildren();
            const adapter = {
                parse, format,
                validate(request) {
                    const { target, seconds } = request.inputs;
                    return request.revision === revision && !reason("stop") &&
                        Boolean(resolve(name, request.inputs, request.revision)) &&
                        fixture.targets.includes(target) && (!seconds || /^[1-9]\d*$/.test(seconds));
                },
                submit(request) {
                    resolve(name, request.inputs, request.revision);
                    const runId = "example-" + (++sequence);
                    bar.update({ documentId, revision: request.revision, runId, state: "accepted",
                        acceptedAt: Date.now() });
                    selected = null;
                    notice.textContent = "";
                    tab = "Raw output";
                    update({ ...fixture.partial, ...key(), state: "running" });
                },
                cancel(event) {
                    resolve("stop", { runId: event.runId }, event.revision);
                    update({ ...event, state: "interrupted" });
                }
            };
            bar = runs.mount(composer, {
                documentId, revision, adapter, stopAll, inputs: { ...defaults, target: fixture.targets[0] },
                descriptor: { ...descriptorForJob, fields, consequence: scenarios[name] + ". Synthetic replay only." },
                context: { scope: "Offline simulation", objects: ["Synthetic recording"] },
                copy: options.copy, save: options.save,
                onEvent(event) {
                    if (event.type === "requestChanged") {
                        revision = event.revision;
                        if (pending) dismiss();
                        if (current) show(null);
                    }
                    onEvent(event);
                }
            });
            const form = composer.querySelector(".rb-form");
            const more = add(form, "details", "", "hosts-more");
            add(more, "summary", "Options");
            const advanced = add(more, "div", "", "hosts-options");
            add(advanced, "span", "These fields describe the request. The recording stays the same.", "ws-secondary");
            advanced.append(...Array.from(form.querySelectorAll("label")).slice(3));
            const missing = add(advanced, "details");
            add(missing, "summary", "Nmap is installed but was not found");
            const location = add(add(missing, "label", "Nmap location"), "input");
            location.type = "password";
            location.autocomplete = "off";
            location.placeholder = "Fixture only";
            disable(location, reason("check"));
            const check = button(missing, "Check · ADMIN", () => act("check", { location: "masked" }));
            disable(check, reason("check"));
            location.oninput = () => { if (pending) dismiss(); };
            const line = composer.querySelector(".rb-command input");
            line.setAttribute("aria-label", "Command");
            line.title = "Edit the JSON fixture request";
            form.querySelector("input").placeholder = fixture.targets[0];
            raw.append(composer.querySelector(".rb-tools"), composer.querySelector(".rb-output"));
            raw.classList.add("run-bar");
            raw.querySelector("strong").textContent = "Output";
            const stop = [...composer.querySelectorAll(".rb-command button")].find(b => b.textContent === "Stop");
            bar.subscribe(change => {
                if (change === "output") return;
                const profile = bar.draft.inputs.profile;
                stop.textContent = profile === "Survey" ? "Stop listening" :
                    profile === "Sweep" ? "Stop sweep" : descriptor("stop").label;
                if (bar.active) more.open = false;
                if (bar.active && form.contains(doc.activeElement)) stop.focus();
                if (bar.error && !fixture.targets.includes(bar.draft.inputs.target)) {
                    composer.querySelector(".rb-message").textContent =
                        "Choose a synthetic target · " + fixture.targets.join(", ");
                }
            });
            show(null);
        }

        function show(record) {
            dismiss();
            notice.textContent = error.textContent = "";
            selected = null;
            current = record || null;
            composer.hidden = Boolean(record) || !bar;
            if (!record && bar?.job && !bar.active) bar.reload(0);
            tab = record === fixture.inventory ? "Hosts" : "Raw output";
            refresh();
        }

        function deleteAction() {
            return current?.profile === "Survey" ? "delete-survey" : "delete-scan";
        }

        function refresh() {
            if (pending) dismiss();
            const active = bar?.active;
            const hasRun = Boolean(current?.runId);
            const draft = !current;
            const archived = composer.hidden;
            const hosts = current?.hosts ?? [];
            const services = current?.services ?? [];
            const partial = current && current.state !== "completed";
            const state = draft ? "Ready to read the fixture. Choose Run to begin." :
                [current.file && "File " + current.file, current.runId && "Run " + current.runId,
                    current.state, partial && "Partial results", hosts.length + " hosts",
                    services.length + " service records", current.exit != null && "Exit " + current.exit]
                    .filter(Boolean).join(" · ");
            summary.textContent = state;
            summary.className = partial ? "ws-warning" : "ws-secondary";
            const busy = active && "Stop the current replay first.";
            disable(compose, busy || reason("scan"));
            disable(inventory, busy || reason("inventory"));
            disable(mode, busy || reason("scan"));
            disable(imported, busy || reason("import") || (!fixture.imported && "No example file."));
            scans.replaceChildren();
            add(scans, "option", active ? current.runId : "Choose recording").value = "";
            for (const item of records.values()) add(scans, "option", item.runId + " · " + item.state).value = item.runId;
            if (archived && hasRun) scans.value = current.runId;
            disable(scans, busy || (!records.size && "No scans recorded."));
            finish.hidden = !active;
            formats.parentElement.hidden = exportButton.hidden = remove.hidden = !hasRun;
            disable(exportButton, reason("export"));
            remove.textContent = (descriptor(deleteAction())?.label ||
                (current?.profile === "Survey" ? "Delete survey" : "Delete scan")) + " · ERASES";
            disable(remove, busy || reason(deleteAction()));
            if (!selected || !hosts.some(row => row.id === selected)) selected = hosts[0]?.id;
            drawIndex(hosts, services);
            activate(tab);
        }

        function drawIndex(hosts, services) {
            index.replaceChildren();
            function group(label, rows, columns, open) {
                const title = add(index, "h3", label);
                add(title, "span", rows.length, "ws-secondary");
                const header = add(index, "div", "", "hosts-link");
                for (const column of columns) add(header, "span", column);
                if (!rows.length) add(index, "p", "No " + label.toLowerCase() + " yet", "ws-secondary");
                for (const [id, ...values] of rows) {
                    const link = button(index, "", () => open(id));
                    link.className = "hosts-link";
                    if (label === "Hosts" && id === selected) link.setAttribute("aria-current", "true");
                    for (const value of values) add(link, "span", value ?? "Unknown");
                    link.onkeydown = e => {
                        const next = e.key === "ArrowUp" ? link.previousElementSibling :
                            e.key === "ArrowDown" ? link.nextElementSibling : null;
                        if (next?.tagName === "BUTTON") {
                            e.preventDefault();
                            next.focus();
                        }
                    };
                }
            }
            group("Hosts", hosts.map(h => [h.id, h.address, h.name]), ["Address", "Name"], openHost);
            const groups = new Map();
            for (const row of services) {
                const port = (row.port ?? "Unknown") + "/" + (row.protocol ?? "Unknown");
                const key = JSON.stringify([port, row.service]);
                if (!groups.has(key)) groups.set(key, { port, name: row.service, addresses: new Set() });
                if (row.address) groups.get(key).addresses.add(row.address);
            }
            group("Services", [...groups.values()].map(s =>
                [s.name, s.port, s.name, s.addresses.size || "Unknown"]), ["Port", "Service", "Hosts"], name => {
                activate("Services");
                if (name != null) applyFilter(query.filterByValue(schema("Services")[3], name));
                tabButtons[2].focus();
            });
        }

        function openHost(id) {
            selected = id;
            drawIndex(current.hosts, current.services);
            activate("Host");
            tabButtons[4].focus();
        }

        function activate(name) {
            tab = name;
            grid?.destroy();
            grid = null;
            panel.replaceChildren();
            tabButtons.forEach((item, i) => {
                item.setAttribute("aria-selected", String(name === tabNames[i]));
                item.tabIndex = name === tabNames[i] ? 0 : -1;
            });
            raw.hidden = name !== "Raw output" || composer.hidden;
            saved.hidden = name !== "Raw output" || !composer.hidden;
            panel.hidden = name === "Raw output";
            const visible = !raw.hidden ? raw : !saved.hidden ? saved : panel;
            visible.role = "tabpanel";
            visible.setAttribute("aria-label", name);
            if (!current || !Object.hasOwn(tables, name)) {
                const total = current?.hosts.length ?? 0;
                emit("status", { run: current?.runId, shown: total, total,
                    selected: selected ? 1 : 0, field: "address", dropped: null });
            }
            if (!saved.hidden) {
                saved.replaceChildren();
                if (current?.literal) add(saved, "code", current.badge + " · " + current.literal);
                const frames = current?.output?.frames || [];
                const output = add(saved, "pre", frames.length ? "" : "No recorded output.");
                output.tabIndex = 0;
                for (const frame of frames) add(output, "div", frame.channel + "  " + frame.text,
                    frame.loss ? "ws-warning" : "");
            } else if (name === "Host") {
                const row = current?.hosts.find(h => h.id === selected);
                if (!row) return add(panel, "p", "Select a host to see its details.");
                add(panel, "h3", row.name ?? "Unknown");
                add(panel, "p", [row.address, row.state, row.vendor].map(v => v ?? "Unknown").join(" · "));
                add(panel, "h3", "Ports of " + row.address);
                const ports = current.services.filter(s => s.address === row.address);
                if (!ports.length) add(panel, "p", "Unknown");
                for (const p of ports) add(panel, "p", [p.port, p.protocol, p.service, p.state]
                    .map(v => v ?? "Unknown").join(" · "), "ws-data");
                add(panel, "h3", "Route to " + row.address);
                add(panel, "p", row.route?.join(" → ") || "Unknown", "ws-data");
            } else if (name === "Changes") {
                const older = [...records.values()].filter(s => s.runId !== current?.runId && s.state === "completed");
                const row = add(panel, "div", "", "hosts-actions");
                const previous = select(row, "Older scan", older.map(s => [s.runId, s.runId]));
                const compareButton = button(row, descriptor("compare").label,
                    () => act("compare", { runId: current.runId, older: previous.value }));
                const why = reason("compare") || (!current?.runId || current.state !== "completed"
                    ? "Choose a completed scan to compare." : !older.length && "Choose another completed scan.");
                disable(compareButton, why);
                add(panel, "div", why || "", "hosts-changes");
            } else if (Object.hasOwn(tables, name)) {
                if (!current) return add(panel, "p", "Run the fixture or open a recording.");
                if (current === fixture.inventory) add(panel, "h3", "Hosts in the inventory");
                drawGrid(name);
            }
        }

        function compare(older) {
            const changes = panel.querySelector(".hosts-changes");
            changes.replaceChildren();
            for (const [label, left, right] of [["Hosts added", current, older], ["Hosts gone", older, current]]) {
                const known = new Set(right.hosts.map(h => h.address));
                const addresses = left.hosts.map(h => h.address).filter(address => !known.has(address));
                add(changes, "h3", label);
                add(changes, "p", addresses.join(", ") || "None", "ws-data");
            }
        }

        function applyFilter(expression) {
            const input = panel.querySelector("input[type=search]");
            input.value = expression;
            return grid.load({ expression });
        }

        function drawGrid(name) {
            const fields = schema(name);
            const rows = current[name.toLowerCase()] ?? [];
            const row = add(panel, "div", "", "hosts-actions");
            const input = add(add(row, "label", "Filter " + name.toLowerCase()), "input");
            input.type = "search";
            const apply = () => applyFilter(input.value);
            button(row, "Apply", apply);
            button(row, "Clear", () => applyFilter(""));
            input.onkeydown = e => {
                if (e.key === "Enter") apply();
                if (e.key === "Escape") input.value = grid.state().expression;
            };
            if (name === "Hosts") {
                const down = add(add(row, "label", "Show hosts that are down"), "input");
                down.type = "checkbox";
                down.checked = true;
                down.onchange = () => applyFilter(down.checked ? "" : 'state != "down"');
            }
            const container = add(panel, "div", "", "hosts-grid");
            const table = (current.runId || "inventory") + "." + name.toLowerCase();
            grid = grids.mount(container, {
                label: name, documentId, revision, table, schemaVersion: 1, fields, rowKey: "id",
                density: page.dataset.density,
                post: (path, request) => fixture.post(path, request, rows),
                emit(event) {
                    if (event.type === "filterByValue" || event.type === "addToFilter") {
                        const field = fields.find(f => f.id === event.id);
                        applyFilter(query.addToFilter(event.type === "filterByValue" ? "" :
                            grid.state().expression, field, event.value));
                    } else if (event.type === "copy" || event.type === "export") {
                        const output = event.type === "copy" ? options.copy : options.save;
                        if (output) Promise.resolve(output(event.text)).catch(() => {
                            error.textContent = "Could not save the selection.";
                        });
                        else notice.textContent = "Selection available in the simulation only.";
                    }
                    onEvent(event);
                }
            });
            if (name === "Hosts") container.addEventListener("keydown", event => {
                if (!["Enter", " "].includes(event.key) || event.shiftKey || event.ctrlKey ||
                    !event.target.matches('[role="gridcell"]')) return;
                const state = grid.state();
                if (state.status !== "ready") return;
                const index = Number(event.target.parentElement.getAttribute("aria-rowindex")) - 2;
                const host = state.page[index - state.start];
                if (host) {
                    event.preventDefault();
                    event.stopPropagation();
                    openHost(host.id);
                }
            }, true);
        }

        function start() {
            return !disposed && !composer.hidden && bar.start();
        }
        function stop() {
            return !disposed && !composer.hidden && bar.stop();
        }
        page.addEventListener("keydown", e => {
            if (e.defaultPrevented || e.isComposing || e.altKey || e.metaKey) return;
            if (e.ctrlKey && e.shiftKey && e.key === "F12" && stopAll) {
                e.preventDefault();
                dismiss();
                if (!e.repeat) stopAll();
                return;
            }
            if (dialog.open || bar?.review) return;
            if (e.key === "End" && e.target.matches(".rb-output")) {
                const resume = raw.querySelector(".rb-tools button");
                if (resume.textContent === "Resume scroll") resume.click();
                return;
            }
            const editing = e.target.matches("input,select,textarea");
            const form = e.target.closest(".rb-form,.rb-command");
            if (!e.ctrlKey && !e.shiftKey && e.key === "/" && !editing && grid) {
                panel.querySelector("input[type=search]").focus();
            } else if (!composer.hidden && !e.ctrlKey && e.key === "F5") {
                if (!e.repeat) (e.shiftKey ? stop : start)();
            } else if (!composer.hidden && !e.shiftKey && e.key === "Enter" &&
                (e.ctrlKey || (form && e.target.matches('input:not([type="password"])')))) {
                if (!e.repeat) start();
            } else if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === "f" && !composer.hidden) {
                activate("Raw output");
                raw.querySelector("input").focus();
            } else return;
            e.preventDefault();
        });
        composer.addEventListener("keydown", e => {
            if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === "f" && !bar.review) activate("Raw output");
        }, true);
        doc.addEventListener("cancelConfirmation", dismiss);
        if (!reason("scan")) buildBar("scan");
        else {
            mode.parentElement.hidden = true;
            show(records.values().next().value ?? fixture.inventory);
        }
        return {
            start, stop, update, get job() { return bar?.job; },
            destroy() {
                disposed = true;
                doc.removeEventListener("cancelConfirmation", dismiss);
                dismiss();
                grid?.destroy();
                bar?.destroy();
                page.remove();
            }
        };
    }

    return { version: 1, createRegistry, mount, parse, format, schema };
});
