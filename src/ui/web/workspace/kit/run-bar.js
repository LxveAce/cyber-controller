(function (root, factory) {
    "use strict";
    if (typeof module === "object" && module.exports) module.exports = factory();
    else root.CCRunBar = factory();
})(globalThis, function () {
    "use strict";

    const MASK = "••••";
    const classes = new Set(["READ", "TX", "WRITES", "ERASES", "SHARES", "ADMIN", "STOP"]);
    const terminal = new Set(["completed", "failed", "interrupted"]);
    const transitions = {
        requested: ["accepted", "running", "stopping", "state unknown"],
        accepted: ["running", "stopping", "state unknown"],
        running: ["stopping", "state unknown"],
        stopping: ["state unknown"],
        "state unknown": ["accepted", "running", "stopping"]
    };

    function freeze(value) {
        if (value && typeof value === "object" && !Object.isFrozen(value)) {
            Object.values(value).forEach(freeze);
            Object.freeze(value);
        }
        return value;
    }

    function snapshot(value) {
        return freeze(structuredClone(value));
    }

    function rawStream(hasPrivate = false) {
        const frames = [];
        const losses = { gap: 0, withheld: 0, truncated: 0 };
        const decoders = new Map();

        function append({ channel, bytes, loss, count, redacted }) {
            if (!["stdout", "stderr", "serial"].includes(channel)) return false;
            if (bytes != null) {
                if (loss != null || !(bytes instanceof Uint8Array) || !bytes.length) return false;
                if (hasPrivate && redacted !== true) {
                    return append({ channel, loss: "withheld", count: bytes.length });
                }
                if (!decoders.has(channel)) decoders.set(channel, new TextDecoder());
                const text = decoders.get(channel).decode(bytes, { stream: true });
                frames.push(freeze({ channel, bytes: Array.from(bytes), text }));
            } else {
                if (!Object.hasOwn(losses, loss) || !Number.isSafeInteger(count) || count <= 0) return false;
                losses[loss] += count;
                decoders.delete(channel);
                frames.push(freeze({ channel, loss, count, text: "[" + loss + " · " + count + " bytes]" }));
            }
            return true;
        }

        return {
            append,
            get length() { return frames.length; },
            at: index => frames[index],
            get losses() { return { ...losses }; },
            export: runId => freeze({ runId, losses: { ...losses }, frames: frames.slice() })
        };
    }

    function create({ documentId, revision = 0, descriptor, inputs = {}, context = {},
        adapter = {}, onEvent = () => {} }, syncPrivate) {
        const command = snapshot(descriptor);
        const { id, label, handler, fields, consequence, dangerClass: risks, qualifiers = [] } = command;
        if (!documentId || !Number.isSafeInteger(revision) || revision < 0 ||
            !Array.isArray(fields) || new Set(fields.map(f => f.id)).size !== fields.length ||
            fields.some(f => !f.id || !f.label || (f.private && f.options))) {
            throw new TypeError("Invalid run document");
        }
        const classified = Array.isArray(risks) && risks.length && risks.every(c => classes.has(c)) &&
            (risks.length === 1 || (!risks.includes("READ") && !risks.includes("STOP")));
        const badge = classified ? [...risks, ...qualifiers].join(" · ") : "Unclassified";
        const reviewRequired = classified && !["READ", "STOP"].includes(risks[0]);
        const hasPrivate = fields.some(f => f.private);
        const codec = adapter.format || adapter.parse ? adapter : { format: JSON.stringify, parse: JSON.parse };
        const history = [];
        const listeners = new Set();
        const notify = change => listeners.forEach(fn => fn(change));
        const stamp = () => ({ documentId, revision });
        const valuesOf = source => Object.fromEntries(fields.map(f => [f.id, String(source[f.id] ?? "")]));
        let values = valuesOf(inputs);
        let binding = snapshot(context);
        let literal;
        let custom = false;
        let review = null;
        let job = null;
        let stream = rawStream(hasPrivate);
        let restarting = false;
        let error = "";

        function publicFields() {
            return Object.fromEntries(fields.map(f => [f.id, f.private ? MASK : values[f.id]]));
        }

        function format() {
            try {
                literal = codec.format(publicFields());
                custom = typeof literal !== "string" || /[\r\n]/.test(literal);
            } catch {
                custom = true;
            }
            if (custom) literal = "";
        }
        format();

        function request() {
            return freeze({ ...stamp(), id, handler, inputs: { ...values }, literal, context: binding });
        }

        function problem() {
            if (!classified || !id || !handler || !label) return "Command unavailable. Check its registration.";
            if (custom) return "Custom request. Correct the line or edit the form.";
            if (!literal || fields.some(f => (f.required && !values[f.id]) ||
                (f.options && !f.options.includes(values[f.id])))) return "Check the request fields.";
            if (reviewRequired && (!consequence || !binding.scope || !Array.isArray(binding.objects) ||
                !binding.objects.length || binding.objects.some(object => typeof object !== "string" || !object))) {
                return "Select the objects and scope to review.";
            }
            if (typeof adapter.submit !== "function" || typeof adapter.cancel !== "function" ||
                typeof adapter.validate !== "function") return "Run handler unavailable.";
            try {
                if (adapter.validate(request()) === true) return "";
            } catch {
                return "Validation unavailable. Check the handler.";
            }
            return "Request denied or invalid. Check access and inputs.";
        }

        function draft() {
            return freeze({ ...stamp(), id, label, badge, literal: custom && hasPrivate ? MASK : literal,
                inputs: publicFields(), objects: binding.objects, scope: binding.scope,
                device: binding.device, consequence });
        }

        function changed() {
            revision++;
            review = null;
            error = "";
            restarting = false;
            if (syncPrivate) {
                for (const f of fields) if (f.private) syncPrivate(f.id, values[f.id]);
            }
            onEvent(freeze({ type: "requestChanged", ...draft() }));
            notify();
            return true;
        }

        function edit(field, value) {
            if (job || !fields.some(f => f.id === field)) return false;
            values[field] = String(value);
            format();
            return changed();
        }

        function editLiteral(line) {
            if (job) return false;
            literal = String(line);
            let parsed;
            try {
                parsed = codec.parse(literal);
            } catch {
                parsed = null;
            }
            custom = !parsed || typeof parsed !== "object" || Array.isArray(parsed) ||
                /[\r\n]/.test(literal) || Object.keys(parsed).length !== fields.length ||
                fields.some(f => !Object.hasOwn(parsed, f.id) || typeof parsed[f.id] !== "string" ||
                    (f.options && !f.options.includes(parsed[f.id])));
            if (!custom) {
                for (const f of fields) {
                    if (!f.private || parsed[f.id] !== MASK) values[f.id] = parsed[f.id];
                }
                if (hasPrivate) format();
            }
            return changed();
        }

        function setContext(next) {
            binding = snapshot(next);
            return changed();
        }

        function active() {
            return job && !terminal.has(job.state);
        }

        function reload(index) {
            if (active() || !history[index]) return false;
            const entry = history[index];
            job = null;
            values = valuesOf(entry.inputs);
            for (const f of fields) if (f.private) values[f.id] = "";
            literal = entry.literal;
            custom = false;
            stream = rawStream(hasPrivate);
            return changed();
        }

        function invoke(action, payload) {
            const key = submittedKey(job);
            function uncertain() {
                const expected = action === "submit" ? "requested" : "stopping";
                if (job?.revision === key.revision && job.state === expected) {
                    update({ ...key, runId: job.runId, state: "state unknown" });
                }
            }
            try {
                Promise.resolve(adapter[action](payload)).catch(uncertain);
            } catch {
                uncertain();
            }
        }

        function submit(consent) {
            const submitted = request();
            const requestedAt = Date.now();
            review = null;
            stream = rawStream(hasPrivate);
            job = freeze({ ...draft(), requestedAt, consent, state: "requested", runId: null,
                losses: stream.losses, sent: null, confirmed: null, exit: null, files: [], rows: [] });
            history.unshift(job);
            invoke("submit", freeze({ ...submitted, consent }));
            onEvent(freeze({ type: "submit", ...submittedKey(submitted), requestedAt, consent }));
            notify();
            return true;
        }

        function submittedKey(source) {
            return { documentId, revision: source.revision };
        }

        function start() {
            if (job || review) return false;
            error = problem();
            if (error) {
                notify();
                return false;
            }
            if (!reviewRequired) return submit(null);
            review = draft();
            notify();
            return true;
        }

        function confirm(pending) {
            if (!review || pending !== review) return false;
            error = problem();
            if (error) {
                review = null;
                notify();
                return false;
            }
            return submit({ revision, reviewedAt: Date.now(), badge });
        }

        function dismiss() {
            restarting = false;
            if (!review) return false;
            review = null;
            notify();
            return true;
        }

        function stop() {
            if (review) return dismiss();
            if (!active() || job.state === "stopping") return false;
            const event = freeze({ type: "cancel", ...submittedKey(job), runId: job.runId });
            job = freeze({ ...job, state: "stopping", stopRequestedAt: Date.now() });
            history[0] = job;
            invoke("cancel", event);
            onEvent(event);
            notify();
            return true;
        }

        function restart() {
            if (!job) return false;
            if (active()) {
                restarting = true;
                return job.state === "stopping" || stop();
            }
            job = null;
            stream = rawStream(hasPrivate);
            changed();
            return start();
        }

        function matches(event) {
            return active() && event.documentId === documentId && event.revision === job.revision &&
                (!job.runId || event.runId === job.runId);
        }

        function update(event) {
            if (!matches(event)) return false;
            const { state, runId } = event;
            if (state !== job.state && !terminal.has(state) && !transitions[job.state].includes(state)) return false;
            const next = { ...job, state, runId: runId ?? job.runId, losses: stream.losses };
            for (const key of ["acceptedAt", "startedAt", "endedAt", "exit", "sent", "confirmed", "files", "rows"]) {
                if (Object.hasOwn(event, key)) next[key] = snapshot(event[key]);
            }
            if (terminal.has(state)) {
                next.endedAt ??= Date.now();
                next.output = stream.export(next.runId);
            }
            if (state === "state unknown") restarting = false;
            job = freeze(next);
            history[0] = job;
            if (restarting && terminal.has(state)) restart();
            else notify();
            return true;
        }

        function append(event) {
            if (!matches(event) || !event.runId || !stream.append(event)) return false;
            job = freeze({ ...job, runId: event.runId, losses: stream.losses });
            history[0] = job;
            notify("output");
            return true;
        }

        return {
            edit, editLiteral, setContext, start, run: start, confirm, dismiss, reload,
            stop, restart, update, append, fields, badge, reviewRequired,
            subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
            get history() { return history.slice(); },
            get review() { return review; },
            get job() { return job; },
            get active() { return Boolean(active()); },
            get draft() { return draft(); },
            get error() { return job ? "" : (error || problem()); },
            get phase() {
                if (job) return "Frozen";
                if (review) return "Reviewed";
                if (custom) return "Custom";
                return this.error ? "Invalid" : "Draft";
            },
            get stream() { return stream; }
        };
    }

    function mount(root, options) {
        if (options.saved) return null;
        const controls = new Map();
        const bar = create(options, (id, value) => { controls.get(id).value = value; });
        const doc = root.ownerDocument;
        const container = doc.createElement("section");
        container.className = "run-bar";
        container.setAttribute("aria-label", "Run request");
        root.append(container);

        function add(parent, tag, text = "", name = "") {
            const element = doc.createElement(tag);
            element.className = name;
            element.textContent = text;
            parent.append(element);
            return element;
        }

        function button(parent, text, action) {
            const control = add(parent, "button", text);
            control.type = "button";
            control.onclick = action;
            return control;
        }

        function disable(control, reason) {
            control.disabled = Boolean(reason);
            control.title = reason || "";
            if (reason) control.setAttribute("aria-description", reason);
            else control.removeAttribute("aria-description");
        }

        const form = add(container, "div", "", "rb-form");
        for (const field of bar.fields) {
            const label = add(form, "label", field.label);
            const input = add(label, field.options ? "select" : "input");
            if (field.options) {
                for (const option of field.options) add(input, "option", option);
            } else if (field.private) {
                input.type = "password";
                input.autocomplete = "off";
                input.value = options.inputs?.[field.id] ?? "";
            }
            input.required = Boolean(field.required);
            input.oninput = () => bar.edit(field.id, input.value);
            controls.set(field.id, input);
        }

        const row = add(container, "div", "", "rb-command");
        add(row, "span", bar.badge, bar.reviewRequired ? "rb-risk" : "");
        const line = add(row, "input");
        line.setAttribute("aria-label", "Literal request");
        line.spellcheck = false;
        line.autocomplete = "off";
        line.oninput = () => bar.editLiteral(line.value);
        line.onblur = () => { if (bar.phase === "Custom") line.value = bar.draft.literal; };
        const copy = button(row, "Copy", async () => {
            try {
                await options.copy(bar.draft.literal);
                message.textContent = "Request copied";
            } catch {
                message.textContent = "Copy failed. Select the request to copy it.";
            }
        });
        const history = add(row, "select");
        history.setAttribute("aria-label", "History");
        history.onchange = () => {
            if (history.value !== "") bar.reload(Number(history.value));
            history.value = "";
        };
        const run = button(row, "Run", bar.start);
        const stop = button(row, "Stop", bar.stop);
        const restart = button(row, "Restart", bar.restart);
        const state = add(row, "strong");
        state.setAttribute("role", "status");
        const message = add(container, "div", "", "rb-message");
        message.setAttribute("role", "status");

        const tools = add(container, "div", "", "rb-tools");
        add(tools, "strong", "Raw output");
        const identity = add(tools, "span");
        const find = add(tools, "input");
        find.type = "search";
        find.placeholder = "Find";
        find.setAttribute("aria-label", "Find in raw output");
        const result = add(tools, "span");
        result.setAttribute("role", "status");
        let paused = false;
        function pause(value) {
            paused = value;
            follow.textContent = value ? "Resume scroll" : "Pause scroll";
            if (!paused) output.scrollTop = output.scrollHeight;
        }
        const follow = button(tools, "Pause scroll", () => pause(!paused));
        const save = button(tools, "Save output", async () => {
            try {
                await options.save(bar.stream.export(bar.job.runId));
                message.textContent = "Output saved";
            } catch {
                message.textContent = "Save failed. Try again.";
            }
        });
        const counts = add(tools, "span", "", "rb-counts");
        const output = add(container, "div", "", "rb-output");
        output.tabIndex = 0;
        output.setAttribute("role", "region");
        output.setAttribute("aria-label", "Raw output");

        let match = -1;
        function search() {
            const rows = output.children;
            if (match >= 0) rows[match]?.classList.remove("rb-match");
            const query = find.value.toLowerCase();
            if (query) {
                for (let i = 1; i <= rows.length; i++) {
                    const index = (match + i) % rows.length;
                    if (bar.stream.at(index).text.toLowerCase().includes(query)) {
                        match = index;
                        pause(true);
                        rows[index].classList.add("rb-match");
                        rows[index].scrollIntoView({ block: "nearest" });
                        result.textContent = "Frame " + (index + 1);
                        return;
                    }
                }
            }
            match = -1;
            result.textContent = query ? "No matches" : "";
        }
        find.oninput = () => {
            output.querySelector(".rb-match")?.classList.remove("rb-match");
            match = -1;
            search();
        };
        find.onkeydown = e => { if (e.key === "Enter") search(); };

        const dialog = add(container, "dialog");
        dialog.setAttribute("aria-label", "Review request");
        function emergency() {
            bar.dismiss();
            options.stopAll();
        }
        const all = button(dialog, "STOP ALL", emergency);
        all.className = "rb-risk";
        disable(all, !options.stopAll && "Emergency handler unavailable");
        const heading = add(dialog, "h2");
        const details = add(dialog, "div", "", "rb-details");
        const actions = add(dialog, "div", "", "rb-actions");
        const cancel = button(actions, "Cancel", bar.dismiss);
        const accept = button(actions, "");
        cancel.autofocus = true;
        dialog.oncancel = e => { e.preventDefault(); bar.dismiss(); };
        let opener;

        function renderDialog() {
            const review = bar.review;
            if (!review) {
                if (dialog.open) {
                    dialog.close();
                    (opener?.disabled ? stop : opener)?.focus();
                }
                return;
            }
            if (dialog.open) return;
            opener = doc.activeElement;
            heading.textContent = review.label + " · " + review.badge;
            details.textContent = [
                "Revision " + review.revision, "Objects · " + review.objects.join(", "),
                review.device && "Device · " + review.device, "Scope · " + review.scope,
                review.literal, review.consequence
            ].filter(Boolean).join("\n");
            accept.textContent = review.label + " · " + review.badge;
            accept.onclick = () => bar.confirm(review);
            dialog.showModal();
            cancel.focus();
        }

        let current;
        function renderOutput() {
            const stream = bar.stream;
            identity.textContent = bar.job?.runId ? "Run " + bar.job.runId : "";
            disable(save, !options.save ? "Save unavailable" : !bar.job?.runId && "No run ID yet.");
            if (current !== stream) {
                current = stream;
                output.replaceChildren();
                find.value = result.textContent = "";
                match = -1;
                pause(false);
            }
            while (output.childElementCount < stream.length) {
                const frame = stream.at(output.childElementCount);
                const part = add(output, "div", "", frame.loss ? "rb-loss" : "");
                add(part, "span", frame.channel);
                add(part, "code", frame.text);
            }
            const { gap, withheld, truncated } = stream.losses;
            counts.textContent = gap + " lost · " + withheld + " withheld · " + truncated + " truncated (bytes)";
            if (!paused) output.scrollTop = output.scrollHeight;
        }

        function render(change) {
            if (change === "output") return renderOutput();
            const { job, active, error, phase } = bar;
            const entries = bar.history;
            const draft = job || bar.draft;
            for (const field of bar.fields) {
                const control = controls.get(field.id);
                if (!field.private) control.value = draft.inputs[field.id];
                disable(control, job && "Submitted request. Load a draft to edit.");
            }
            line.type = phase === "Custom" && bar.fields.some(f => f.private) ? "password" : "text";
            if (phase !== "Custom" || doc.activeElement !== line) line.value = draft.literal;
            line.readOnly = Boolean(job);
            line.setAttribute("aria-invalid", String(Boolean(error)));
            disable(copy, !options.copy ? "Clipboard unavailable" : phase === "Custom" && "Correct the request first.");
            if (history.options.length !== entries.length + 1) {
                history.replaceChildren();
                add(history, "option", "History").value = "";
                entries.forEach((item, index) => {
                    add(history, "option", "r" + item.revision + " · " + item.badge + " · " + item.literal).value = index;
                });
            }
            disable(history, active ? "Stop the current run first." : !entries.length && "No requests yet.");
            run.textContent = job ? "New draft" : bar.reviewRequired ? "Run · " + bar.badge : "Run";
            run.hidden = active;
            run.onclick = job ? () => bar.reload(0) : bar.start;
            disable(run, error);
            stop.hidden = !active;
            disable(stop, job?.state === "stopping" && "Waiting for a stop report.");
            restart.hidden = !job;
            disable(restart, job?.state === "stopping" && "Waiting for a stop report.");
            state.textContent = job ? job.state : phase;
            message.textContent = error;
            renderOutput();
            renderDialog();
        }

        function keydown(e) {
            if (e.defaultPrevented || e.isComposing || e.altKey || e.metaKey) return;
            let action;
            if (e.ctrlKey && e.shiftKey && e.key === "F12" && options.stopAll) action = emergency;
            else if (dialog.open) {
                if (e.key === "Tab") {
                    const first = all.disabled ? cancel : all;
                    if (e.shiftKey && doc.activeElement === first) action = () => accept.focus();
                    if (!e.shiftKey && doc.activeElement === accept) action = () => first.focus();
                }
            } else if (!e.ctrlKey && e.key === "F5") action = e.shiftKey ? bar.stop : bar.start;
            else if (e.ctrlKey && !e.shiftKey && e.key === "Enter") action = bar.start;
            else if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === "f") action = () => find.focus();
            else if (e.key === "End" && e.target === output) action = () => pause(false);
            if (action) {
                e.preventDefault();
                if (!e.repeat) action();
            }
        }

        const unsubscribe = bar.subscribe(render);
        container.addEventListener("keydown", keydown);
        render();
        bar.destroy = () => {
            unsubscribe();
            bar.dismiss();
            container.remove();
        };
        return bar;
    }

    return { create, mount, rawStream, MASK };
});
