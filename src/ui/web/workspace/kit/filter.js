(function (root, factory) {
    "use strict";
    if (typeof module === "object" && module.exports) module.exports = factory(require("./query.js"));
    else root.CCFilter = factory(root.CCQuery);
})(globalThis, function (query) {
    "use strict";

    function complete(fields, text, start, end = start, picker = false) {
        let prefix = "";
        if (start === end) {
            const left = text.slice(0, start);
            prefix = left.match(/[\w.]*$/)[0];
            const before = left.slice(0, start - prefix.length);
            if (!picker && (!prefix || !/(?:^|\(|\b(?:and|or|not)\s+)\s*$/.test(before) ||
                (before.match(/\\.|"/g) || []).filter(char => char === '"').length % 2)) return [];
            start -= prefix.length;
            end += text.slice(end).match(/^[\w.]*/)[0].length;
        }
        return fields.filter(field => picker || field.id.startsWith(prefix)).map(field => ({
            value: field.id, start, end,
            label: [field.id, field.label, field.type, field.unit,
                field.cardinality === "many" && "repeated"].filter(Boolean).join(" · ")
        }));
    }

    function createFilter(context, render = () => {}) {
        const {documentId, revision, tableRef, schema, limit = 128, emit = () => {}} = context;
        const sort = (context.sort || []).map(({field, direction}) => ({field, direction}));
        const client = query.createQuery(context);
        const fields = new Map(schema.fields.map(field => [field.id, field]));
        let requestRevision = 0;
        let destroyed = false;
        let state = Object.freeze({
            documentId, revision, tableRef, requestRevision, status: "draft",
            expression: context.expression ?? "", applied: null, diagnostic: null, result: null,
            history: Object.freeze([...new Set((context.history || []).filter(item => item.trim()))])
        });

        function change(values, type) {
            state = Object.freeze({...state, diagnostic: null, ...values});
            render(state);
            if (type) emit(Object.freeze({type, ...state}));
            return state;
        }

        function edit(expression, type) {
            return change({expression, status: expression === state.applied ? "valid" : "draft"}, type);
        }

        async function submit(type, expression, cursor) {
            if (destroyed) return null;
            const pending = change({status: "pending", expression, requestRevision: ++requestRevision});
            const reply = await client.apply({
                tableRef, schemaVersion: schema.schemaVersion, expression, sort, cursor, limit,
                revision: pending.requestRevision
            });
            if (destroyed || pending.requestRevision !== requestRevision) return null;
            if (reply?.status === "denied") {
                return change({status: "denied", applied: null, result: null}, type);
            }
            if (state !== pending) return null;
            if (reply?.status !== "valid") {
                return change({status: reply?.status ?? "stale", diagnostic: reply?.diagnostic ?? null}, type);
            }
            const history = expression.trim() && !cursor
                ? Object.freeze([expression, ...state.history.filter(item => item !== expression)])
                : state.history;
            return change({status: "valid", applied: expression, result: reply.result, history}, type);
        }

        return {
            state: () => state,
            load: () => submit("apply", state.expression, context.cursor ?? null),
            edit,
            apply: (expression = state.expression) => submit("apply", expression, null),
            clear: () => submit("clear", "", null),
            restore: () => edit(state.applied ?? "", "restore"),
            next() {
                if (!state.result?.nextCursor || state.status === "pending" ||
                    state.expression !== state.applied) return null;
                return submit("apply", state.applied, state.result.nextCursor);
            },
            filterByValue: (id, value) => edit(query.filterByValue(fields.get(id), value)),
            addToFilter: (id, value) => edit(query.addToFilter(state.expression, fields.get(id), value)),
            destroy() { destroyed = true; }
        };
    }

    let sequence = 0;

    function mount(root, context) {
        const doc = root.ownerDocument;
        const id = "work-filter-" + ++sequence;
        const listeners = new AbortController();
        function element(tag, text, parent) {
            const node = doc.createElement(tag);
            node.textContent = text;
            parent.append(node);
            return node;
        }

        const panel = element("section", "", root);
        panel.className = "work-filter";
        panel.setAttribute("aria-label", "Display filter");
        const bar = element("div", "", panel);
        bar.className = "work-filter-bar";
        const label = element("label", "Display filter", bar);
        const input = element("input", "", bar);
        input.id = label.htmlFor = id;
        input.spellcheck = false;
        input.autocomplete = "off";
        input.placeholder = "Enter an expression";
        input.setAttribute("role", "combobox");
        input.setAttribute("aria-autocomplete", "list");
        input.setAttribute("aria-keyshortcuts", "/ Control+Space");
        const status = element("span", "", bar);
        status.setAttribute("role", "status");
        function button(name, action) {
            const control = element("button", name, bar);
            control.type = "button";
            control.onclick = action;
            return control;
        }
        const fields = button("Fields", () => show("Fields"));
        const history = button("History", () => show("History"));
        button("Apply", () => run("apply"));
        button("Clear", () => run("clear"));
        const diagnostic = element("div", "", panel);
        diagnostic.id = id + "-error";
        input.setAttribute("aria-describedby", diagnostic.id);
        const list = element("div", "", panel);
        list.id = id + "-list";
        list.setAttribute("role", "listbox");
        for (const control of [input, fields, history]) {
            control.setAttribute("aria-controls", list.id);
            control.setAttribute("aria-haspopup", "listbox");
        }

        let filter;
        let choices = [];
        let index = -1;

        function close() {
            choices = [];
            index = -1;
            list.hidden = true;
            list.replaceChildren();
            input.removeAttribute("aria-activedescendant");
            for (const control of [input, fields, history]) control.setAttribute("aria-expanded", "false");
        }

        function select(next) {
            if (index >= 0) list.children[index].setAttribute("aria-selected", "false");
            index = (next + choices.length) % choices.length;
            const option = list.children[index];
            option.setAttribute("aria-selected", "true");
            input.setAttribute("aria-activedescendant", option.id);
            option.scrollIntoView({block: "nearest"});
        }

        function choose(item) {
            input.setRangeText(item.value, item.start, item.end, "end");
            filter.edit(input.value);
            input.focus();
        }

        function show(mode) {
            close();
            const {value, selectionStart, selectionEnd} = input;
            choices = mode === "History"
                ? filter.state().history.map(text => ({label: text, value: text, start: 0, end: value.length}))
                : complete(context.schema.fields, value, selectionStart, selectionEnd, mode === "Fields");
            if (!choices.length) return;
            list.setAttribute("aria-label", mode);
            choices.forEach((item, i) => {
                const option = element("div", item.label, list);
                option.id = list.id + "-" + i;
                option.setAttribute("role", "option");
                option.setAttribute("aria-selected", "false");
                option.onmousedown = event => event.preventDefault();
                option.onclick = () => choose(item);
            });
            list.hidden = false;
            input.focus();
            input.setAttribute("aria-expanded", "true");
            if (mode !== "Completion") {
                (mode === "History" ? history : fields).setAttribute("aria-expanded", "true");
                select(0);
            }
        }

        function render(state) {
            close();
            if (input.value !== state.expression) input.value = state.expression;
            const error = state.diagnostic;
            const labels = {
                draft: "Draft", pending: "Applying…", failed: "Failed", denied: "Denied", stale: "Stale",
                valid: !state.result?.total ? "No rows" : !state.result.matched ? "No matches" :
                    "Valid · " + state.result.matched + " of " + state.result.total
            };
            panel.dataset.status = state.status;
            status.textContent = error ? "Invalid · " + (error.start + 1) : labels[state.status];
            input.setAttribute("aria-invalid", String(!!error));
            history.disabled = !state.history.length;
            history.title = history.disabled ? "Apply an expression to add it to history." : "Recent filters";
            fields.disabled = !context.schema.fields.length;
            fields.title = fields.disabled ? "No fields in this table." : "Insert a field";
            query.showDiagnostic(diagnostic, state);
            if (error && doc.activeElement === input) {
                // The server counts code points. Input selections count UTF-16 code units.
                const chars = Array.from(state.expression);
                const offset = point => chars.slice(0, point).join("").length;
                input.setSelectionRange(offset(error.start), offset(error.end));
            }
        }

        function run(action) {
            input.focus();
            return filter[action]();
        }

        input.oninput = event => {
            filter.edit(input.value);
            if (!event.isComposing) show("Completion");
        };
        input.onclick = close;
        input.onblur = close;
        input.onkeydown = event => {
            if (event.isComposing || event.altKey || event.metaKey) return;
            const key = event.key;
            if (event.ctrlKey && key === " ") show("Fields");
            else if (event.ctrlKey || event.shiftKey) return;
            else if (key === "Escape") {
                if (index >= 0) close();
                else filter.restore();
            } else if (key === "Enter") {
                if (index >= 0) choose(choices[index]);
                else filter.apply();
            } else if (key === "ArrowDown" || key === "ArrowUp") {
                if (!choices.length) return;
                select(key === "ArrowDown" ? index + 1 : index < 0 ? -1 : index - 1);
            } else {
                if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(key)) close();
                return;
            }
            event.preventDefault();
            event.stopPropagation();
        };

        doc.addEventListener("keydown", event => {
            if (event.key !== "/" || event.defaultPrevented || event.isComposing || event.ctrlKey ||
                event.altKey || event.metaKey || event.shiftKey || event.target.isContentEditable ||
                event.target.closest('input, textarea, select, [role="textbox"], [role="combobox"], [role="dialog"], dialog') ||
                !input.getClientRects().length) return;
            input.focus();
            if (doc.activeElement === input) event.preventDefault();
        }, {signal: listeners.signal});

        function start() {
            filter = createFilter(context, render);
            return filter.load();
        }

        return {
            ready: start(),
            state: () => filter.state(),
            focus: () => input.focus(),
            apply: () => run("apply"),
            clear: () => run("clear"),
            restore: () => run("restore"),
            next: () => filter.next(),
            filterByValue: (id, value) => { filter.filterByValue(id, value); input.focus(); },
            addToFilter: (id, value) => { filter.addToFilter(id, value); input.focus(); },
            update(snapshot) {
                if (listeners.signal.aborted || snapshot.documentId !== context.documentId ||
                    snapshot.revision <= context.revision) return null;
                const {applied, history} = filter.state();
                const sameTable = (snapshot.tableRef ?? context.tableRef) === context.tableRef &&
                    (snapshot.schema ?? context.schema).schemaVersion === context.schema.schemaVersion;
                filter.destroy();
                context = {
                    ...context,
                    cursor: null,
                    expression: sameTable ? applied : "",
                    history: sameTable ? history : [],
                    sort: sameTable ? context.sort : [],
                    ...snapshot
                };
                return start();
            },
            destroy() {
                listeners.abort();
                filter.destroy();
                panel.remove();
            }
        };
    }

    return Object.freeze({version: 1, createFilter, complete, mount});
});
