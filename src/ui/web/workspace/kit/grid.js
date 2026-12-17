(function (root) {
    'use strict';

    const limit = 128;
    const label = field => field.unit ? field.label + ' (' + field.unit + ')' : field.label;
    const display = value => value == null ? 'Unknown' :
        Array.isArray(value) ? value.map(display).join(', ') : String(value);
    const visible = columns => columns.filter(c => !c.hidden);
    const clamp = (value, max) => Math.max(0, Math.min(value, max));
    const nextSort = (sort, id) => [{
        id, direction: sort[0]?.id === id && sort[0].direction === 'asc' ? 'desc' : 'asc'
    }];

    function encode(value, csv) {
        let text = display(value);
        if (typeof value !== 'number' && /^[\s\uFEFF]*[=+@-]/u.test(text)) text = "'" + text;
        if (!csv) return text.replace(/[\r\n\t]+/g, ' ');
        return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
    }

    function createGrid(options, redraw = () => {}) {
        const { documentId, table, schemaVersion, rowKey, fields, post, emit } = options;
        const key = row => row[rowKey];
        const initialColumns = () => fields.map(field => ({ width: 144, ...field }))
            .sort((a, b) => Number(!!b.pinned) - Number(!!a.pinned));
        let columns = initialColumns();
        let view = { revision: options.revision, expression: options.expression ?? '',
            sort: options.sort ?? [], start: 0, page: [], matched: 0, total: 0, nextCursor: null };
        let status = 'loading';
        let diagnostic;
        let generation = 0;
        let requestRevision = 0;
        let selected = new Map((options.keys ?? []).map(id => [id, null]));
        let anchor;
        const event = (type, data) => emit({ type, documentId, revision: view.revision, ...data });

        function state() {
            const hidden = [...selected.values()].filter(item => !item).length;
            return { ...view, columns, status, diagnostic, keys: [...selected.keys()], hidden,
                actionable: status === 'ready' && selected.size > 0 && !hidden };
        }

        function notify(type) {
            const snapshot = state();
            redraw(snapshot);
            if (type === 'select') event(type, { keys: snapshot.keys, hidden: snapshot.hidden });
            if (type === 'columns') event(type, { columns });
            event('status', { status, matched: view.matched, total: view.total,
                selected: selected.size, hidden: snapshot.hidden, actionable: snapshot.actionable });
        }

        async function read(query, cursor) {
            const request = { documentId, table, schemaVersion, revision: query.revision,
                expression: query.expression, sort: query.sort, cursor, limit,
                requestRevision: ++requestRevision };
            const reply = await post('/api/work/query', request);
            if ((reply.revision != null && reply.revision !== request.revision) ||
                (reply.requestRevision != null && reply.requestRevision !== request.requestRevision)) {
                return { status: 'stale' };
            }
            if (reply.status && reply.status !== 'ready') return reply;
            if (reply.valid === false) return { status: 'invalid', diagnostic: reply.diagnostic };
            if (reply.revision !== request.revision) return { status: 'stale' };
            const { page, matched, total, nextCursor } = reply;
            if (reply.valid !== true || !Array.isArray(page) || page.length > limit ||
                !Number.isSafeInteger(matched) || matched < 0 ||
                !Number.isSafeInteger(total) || total < matched ||
                page.length > Math.max(0, matched - query.start) ||
                (!page.length && query.start < matched)) return { status: 'failed' };
            const ids = page.map(key);
            if (new Set(ids).size !== page.length ||
                ids.some(id => !Number.isSafeInteger(id) && !(typeof id === 'string' && id.length))) {
                return { status: 'failed' };
            }
            return { page, matched, total, nextCursor };
        }

        function unavailable(reply) {
            status = reply.status;
            diagnostic = reply.diagnostic;
            if (status === 'denied') {
                selected.clear();
                anchor = undefined;
                view = { ...view, start: 0, page: [], matched: 0, total: 0, nextCursor: null };
            }
        }

        async function load(change = {}) {
            if (change.revision < view.revision) return;
            const ticket = ++generation;
            const reset = ['expression', 'sort', 'revision'].some(k => k in change);
            const { revision = view.revision, expression = view.expression, sort = view.sort,
                start = change.expression != null || change.sort ? 0 : view.start } = change;
            const query = { revision, expression, sort, start };
            const cursor = !reset && start === view.start + view.page.length ?
                view.nextCursor ?? start : start;
            status = 'loading';
            diagnostic = null;
            notify();
            try {
                const reply = await read(query, cursor);
                if (ticket !== generation) return;
                if (reply.status) {
                    unavailable(reply);
                    return;
                }
                if (start > 0 && start >= reply.matched) {
                    return load({ ...query, start: Math.max(0, reply.matched - limit) });
                }
                const anchorKey = view.page[anchor - view.start]?.[rowKey];
                view = { ...query, ...reply };
                status = view.matched ? 'ready' : view.total ? 'noMatches' : 'noRows';
                if (reset) {
                    for (const id of selected.keys()) selected.set(id, null);
                    anchor = undefined;
                }
                view.page.forEach((row, offset) => {
                    if (selected.has(key(row))) selected.set(key(row), { row, index: start + offset });
                    if (reset && key(row) === anchorKey) anchor = start + offset;
                });
                if (change.sort) event('sort', { sort });
                return true;
            } catch {
                if (ticket === generation) status = 'failed';
            } finally {
                if (ticket === generation) notify(selected.size ? 'select' : null);
            }
        }

        function sort(id) {
            return load({ sort: nextSort(view.sort, id) });
        }

        async function select(index, { toggle, range } = {}) {
            const row = view.page[index - view.start];
            if (!row || status !== 'ready') return;
            if (!range || anchor == null) {
                if (!toggle) selected.clear();
                if (toggle && selected.has(key(row))) selected.delete(key(row));
                else selected.set(key(row), { row, index });
                anchor = index;
            } else {
                const ticket = ++generation;
                const next = new Map();
                const end = Math.max(index, anchor);
                let start = Math.min(index, anchor);
                let cursor = start;
                try {
                    while (start <= end) {
                        const cached = start >= view.start && start < view.start + view.page.length;
                        if (!cached && status !== 'loading') {
                            status = 'loading';
                            notify();
                        }
                        const part = cached ? view : await read({ ...view, start }, cursor);
                        if (ticket !== generation) return;
                        if (part.status || !part.page.length || part.matched !== view.matched) {
                            unavailable(part.status ? part : { status: 'stale' });
                            notify();
                            return;
                        }
                        for (const item of part.page.slice(cached ? start - view.start : 0)) {
                            if (start > end) break;
                            next.set(key(item), { row: item, index: start++ });
                        }
                        cursor = part.nextCursor ?? start;
                    }
                    selected = next;
                    status = 'ready';
                } catch {
                    if (ticket !== generation) return;
                    status = 'failed';
                }
            }
            notify('select');
        }

        function column(id, action) {
            const next = columns.map(c => ({ ...c }));
            const field = next.find(c => c.id === id);
            const shown = visible(next);
            if (!field || (action === 'hide' && shown.length === 1)) return;
            switch (action) {
                case 'hide': field.hidden = true; break;
                case 'show': field.hidden = false; break;
                case 'pin': case 'unpin':
                    field.pinned = action === 'pin';
                    next.sort((a, b) => Number(!!b.pinned) - Number(!!a.pinned));
                    break;
                case 'wider': field.width += 8; break;
                case 'narrower': field.width = Math.max(44, field.width - 8); break;
                case 'left': case 'right': {
                    const other = shown[shown.indexOf(field) + (action === 'left' ? -1 : 1)];
                    if (!other || !!other.pinned !== !!field.pinned) return;
                    const i = next.indexOf(field);
                    const j = next.indexOf(other);
                    [next[i], next[j]] = [other, field];
                    break;
                }
                case 'reset': break;
                default: return;
            }
            columns = action === 'reset' ? initialColumns() : next;
            notify('columns');
        }

        function output(csv) {
            if (!state().actionable) return false;
            const shown = visible(columns);
            const rows = [...selected.values()].sort((a, b) => a.index - b.index);
            const lines = rows.map(({ row }) => shown.map(c => encode(row[c.id], csv))
                .join(csv ? ',' : '\t'));
            if (csv) lines.unshift(shown.map(c => encode(label(c), true)).join(','));
            event(csv ? 'export' : 'copy', { text: lines.join(csv ? '\r\n' : '\n'),
                keys: rows.map(item => key(item.row)), fields: shown.map(c => c.id) });
            return true;
        }

        function filter(id, append) {
            if (selected.size !== 1 || !state().actionable) return;
            const value = selected.values().next().value.row[id];
            if (value == null || Array.isArray(value)) return;
            const field = fields.find(f => f.id === id);
            const literal = field.type === 'ip' ? value : JSON.stringify(value);
            event(append ? 'addToFilter' : 'filterByValue', { id, value, expression: id + ' == ' + literal });
        }

        return { state, load, select, sort, column, filter,
            copy: () => output(false), export: () => output(true),
            destroy: () => { generation++; } };
    }

    function mount(host, options) {
        function sortArrow(ascending) {
            const ns = 'http://www.w3.org/2000/svg';
            const svg = document.createElementNS(ns, 'svg');
            svg.setAttribute('viewBox', '0 0 20 20');
            svg.setAttribute('aria-hidden', 'true');
            const path = document.createElementNS(ns, 'path');
            path.setAttribute('d', 'M10 18V2 M4 8L10 2L16 8');
            if (!ascending) path.setAttribute('transform', 'rotate(180 10 10)');
            svg.append(path);
            return svg;
        }

        function element(parent, tag, className, text) {
            const el = document.createElement(tag);
            if (className) el.className = className;
            if (text != null) el.textContent = text;
            parent.append(el);
            return el;
        }

        function button(parent, text, action) {
            const el = element(parent, 'button', '', text);
            el.type = 'button';
            el.onclick = action;
            return el;
        }

        function disable(el, reason) {
            el.disabled = !!reason;
            el.title = reason || '';
            if (reason) el.setAttribute('aria-description', reason);
            else el.removeAttribute('aria-description');
        }

        const root = element(host, 'section', 'cc-grid');
        root.setAttribute('aria-label', options.label ?? options.table);
        root.dataset.density = options.density ?? 'default';
        const bar = element(root, 'div', 'cg-bar');
        const columns = button(bar, 'Columns', () => {
            tools.hidden = !tools.hidden;
            columns.setAttribute('aria-expanded', String(!tools.hidden));
        });
        columns.setAttribute('aria-expanded', 'false');
        const copy = button(bar, 'Copy', () => grid.copy());
        const save = button(bar, 'Export', () => grid.export());
        const byValue = button(bar, 'Filter by this value', () => grid.filter(fieldId, false));
        const add = button(bar, 'Add to filter', () => grid.filter(fieldId, true));
        const form = element(bar, 'form');
        if (options.outputOnly) {
            for (const control of [columns, byValue, add, form]) control.hidden = true;
        }
        const rowLabel = element(form, 'label', '', 'Row ');
        const input = element(rowLabel, 'input');
        input.type = 'number';
        input.min = '1';
        input.required = true;
        const go = element(form, 'button', '', 'Go');
        form.onsubmit = e => {
            e.preventDefault();
            move(input.valueAsNumber - 1);
        };
        input.onkeydown = e => {
            if (e.key === 'Escape') {
                e.preventDefault();
                focusCell();
            }
        };

        const tools = element(root, 'div', 'cg-bar');
        tools.hidden = true;
        const picker = element(tools, 'select');
        picker.setAttribute('aria-label', 'Column');
        const actions = new Map();
        for (const [name, op] of [['Pin', 'pin'], ['Hide', 'hide'], ['Move left', 'left'],
            ['Move right', 'right'], ['Narrower', 'narrower'], ['Wider', 'wider'], ['Reset', 'reset']]) {
            const control = button(tools, name, () => grid.column(picker.value, control.dataset.op));
            control.dataset.op = op;
            actions.set(op, control);
        }
        picker.onchange = updateTools;

        const viewport = element(root, 'div', 'cg-viewport');
        viewport.setAttribute('role', 'grid');
        viewport.setAttribute('aria-label', options.label ?? options.table);
        viewport.setAttribute('aria-multiselectable', 'true');
        viewport.tabIndex = -1;
        const track = element(viewport, 'div', 'cg-track');
        const surface = element(track, 'div', 'cg-surface');
        const header = element(surface, 'div', 'cg-row cg-header');
        header.setAttribute('role', 'row');
        header.setAttribute('aria-rowindex', '1');
        const body = element(surface, 'div', 'cg-body');
        body.setAttribute('role', 'rowgroup');
        const footer = element(root, 'div', 'cg-status');
        const summary = element(footer, 'span');
        summary.setAttribute('role', 'status');
        const retry = button(footer, 'Retry', () => load(lastChange));

        let current;
        let shown;
        let first = 0;
        let active = 0;
        let fieldId;
        let lastChange = {};
        let rows = 1;
        let step = 1;
        let gridWidth;
        const grid = createGrid(options, render);

        function updateTools() {
            const field = current.columns.find(c => c.id === picker.value);
            const index = shown.indexOf(field);
            const pin = actions.get('pin');
            const hide = actions.get('hide');
            pin.textContent = field.pinned ? 'Unpin' : 'Pin';
            pin.dataset.op = field.pinned ? 'unpin' : 'pin';
            hide.textContent = field.hidden ? 'Show' : 'Hide';
            hide.dataset.op = field.hidden ? 'show' : 'hide';
            disable(hide, !field.hidden && shown.length === 1 && 'Keep one column visible');
            disable(actions.get('narrower'), field.width <= 44 && 'Minimum width');
            for (const [op, adjacent] of [['left', index - 1], ['right', index + 1]]) {
                disable(actions.get(op), (field.hidden || !shown[adjacent] ||
                    !!shown[adjacent].pinned !== !!field.pinned) && 'No adjacent column in this group');
            }
        }

        function cells(el, row, index) {
            let offset = 0;
            for (const field of shown) {
                const cell = element(el, 'div', 'cg-cell');
                cell.style.width = field.width + 'px';
                if (field.pinned && offset + field.width <= gridWidth - 44) {
                    cell.classList.add('cg-fixed');
                    cell.style.left = offset + 'px';
                    offset += field.width;
                }
                if (['number', 'integer'].includes(field.type)) cell.classList.add('cg-number');
                if (!row) {
                    cell.setAttribute('role', 'columnheader');
                    const sort = button(cell, label(field), () => load({ sort: nextSort(current.sort, field.id) }));
                    sort.title = field.pinned ? 'Pinned. Sort by ' + label(field) : label(field);
                    if (current.sort[0]?.id === field.id) {
                        const ascending = current.sort[0].direction === 'asc';
                        cell.setAttribute('aria-sort', ascending ? 'ascending' : 'descending');
                        sort.append(sortArrow(ascending));
                    }
                    continue;
                }
                cell.setAttribute('role', 'gridcell');
                cell.tabIndex = index === active && field.id === fieldId ? 0 : -1;
                cell.title = cell.textContent = display(row[field.id]);
                cell.onclick = e => {
                    active = index;
                    fieldId = field.id;
                    grid.select(index, { toggle: e.ctrlKey || e.metaKey, range: e.shiftKey });
                    focusCell();
                };
            }
        }

        function focusCell() {
            const cell = body.querySelector('[tabindex="0"]');
            if (!cell) return;
            cell.focus({ preventScroll: true });
            if (cell.classList.contains('cg-fixed')) return;
            const fixed = [...header.querySelectorAll('.cg-fixed')].reduce((w, el) => w + el.offsetWidth, 0);
            const left = cell.offsetLeft - viewport.scrollLeft;
            if (left < fixed) viewport.scrollLeft += left - fixed;
            else if (left + cell.offsetWidth > viewport.clientWidth) {
                viewport.scrollLeft += left + cell.offsetWidth - viewport.clientWidth;
            }
        }

        function measure() {
            const height = parseFloat(getComputedStyle(root).getPropertyValue('--cg-row'));
            rows = Math.max(1, Math.min(limit, Math.floor((viewport.clientHeight - header.offsetHeight) / height)));
            const distance = Math.max(0, current.matched - rows);
            // A million touch rows exceed the browser's maximum element height.
            const pixels = Math.min(distance * height, 16_000_000);
            step = pixels / distance || height;
            track.style.height = viewport.clientHeight + pixels + 'px';
            first = clamp(first, distance);
        }

        function drawRows() {
            const focused = body.contains(document.activeElement);
            body.replaceChildren();
            const selected = new Set(current.keys);
            active = Math.max(first, Math.min(active, first + rows - 1, current.matched - 1));
            for (let i = first; i < first + rows; i++) {
                const row = current.page[i - current.start];
                if (!row) break;
                const el = element(body, 'div', 'cg-row');
                el.setAttribute('role', 'row');
                el.setAttribute('aria-rowindex', i + 2);
                el.setAttribute('aria-selected', selected.has(row[options.rowKey]));
                cells(el, row, i);
            }
            if (focused) focusCell();
        }

        function render(state) {
            const previous = current;
            current = state;
            if (previous?.columns !== state.columns || previous?.sort !== state.sort ||
                gridWidth !== viewport.clientWidth) {
                gridWidth = viewport.clientWidth;
                shown = visible(state.columns);
                if (!shown.some(c => c.id === fieldId)) fieldId = shown[0].id;
                const choice = picker.value;
                picker.replaceChildren();
                for (const field of state.columns) {
                    const option = element(picker, 'option', '', label(field));
                    option.value = field.id;
                    option.selected = choice === field.id;
                }
                updateTools();
                const focused = [...header.children].findIndex(c => c.contains(document.activeElement));
                header.replaceChildren();
                cells(header);
                header.children[focused]?.firstChild.focus({ preventScroll: true });
                track.style.width = shown.reduce((n, c) => n + c.width, 0) + 'px';
            }
            measure();
            const { status, matched, total, hidden, keys, expression, diagnostic } = state;
            const messages = {
                loading: 'Loading rows', noDevice: 'No device. Choose a device.',
                noRows: 'No rows. Refresh when data arrives.', noMatches: 'No matches. Change the filter.',
                unavailable: 'Unavailable. Check the data source.', denied: 'Access denied. Check permissions.',
                stale: 'Stale rows. Refresh the table.', failed: 'Could not load rows. Try again.',
                invalid: 'Invalid filter' + (diagnostic ? ' at ' + diagnostic.start + ' to ' + diagnostic.end : '') +
                    '. Showing ' + (expression || 'all rows') + '.'
            };
            viewport.setAttribute('aria-busy', status === 'loading');
            viewport.setAttribute('aria-rowcount', matched + 1);
            viewport.setAttribute('aria-colcount', shown.length);
            input.max = String(matched);
            if (document.activeElement !== input) input.value = matched ? String(active + 1) : '';
            const reason = status !== 'ready' ? messages[status] || messages.failed :
                hidden ? 'Selection hidden. Show the selected rows.' : !keys.length ? 'Select rows first' : '';
            disable(copy, reason);
            disable(save, reason);
            const selected = state.page[active - state.start];
            const value = selected?.[fieldId];
            const filterReason = reason || (keys.length !== 1 || selected?.[options.rowKey] !== keys[0] ||
                value == null || Array.isArray(value)) && 'Select one cell with a single value';
            disable(byValue, filterReason);
            disable(add, filterReason);
            disable(go, status !== 'ready' && reason);
            retry.hidden = ['ready', 'loading', 'invalid'].includes(status);
            summary.textContent = [messages[status], matched.toLocaleString() + ' of ' + total.toLocaleString(),
                keys.length + ' selected', hidden && hidden + ' hidden',
                shown.find(c => c.id === fieldId).label].filter(Boolean).join(' · ');
            drawRows();
        }

        async function load(change = {}) {
            lastChange = change;
            const oldKey = current?.page[active - current.start]?.[options.rowKey];
            if (!await grid.load(change) || current.status !== 'ready') return;
            if (change.sort || change.expression != null) active = first = 0;
            if (change.start != null) active = first = current.start;
            if (change.revision != null) {
                const found = current.page.findIndex(row => row[options.rowKey] === oldKey);
                if (found >= 0) active = current.start + found;
            }
            await show(active);
        }

        async function show(index) {
            first = clamp(Math.max(index - rows + 1, Math.min(first, index)), current.matched - rows);
            viewport.scrollTop = Math.round(first * step);
            if (first < current.start || Math.min(first + rows, current.matched) >
                current.start + current.page.length) {
                const start = Math.max(0, first - Math.floor((limit - rows) / 2));
                lastChange = { start };
                if (!await grid.load(lastChange)) return false;
                if (scrollPosition() !== first) {
                    syncScroll();
                    return false;
                }
            } else {
                render(current);
            }
            return true;
        }

        async function move(index, range = false) {
            if (current.status !== 'ready') return;
            active = clamp(index, current.matched - 1);
            if (!await show(active)) return;
            if (current.status === 'ready') await grid.select(active, { range });
            focusCell();
        }

        function scrollPosition() {
            return clamp(Math.round(viewport.scrollTop / step), current.matched - rows);
        }

        function syncScroll() {
            if (current.status !== 'ready') return;
            const top = scrollPosition();
            if (top === first) return;
            first = top;
            active = Math.max(top, Math.min(active, top + rows - 1));
            show(top);
        }
        viewport.onscroll = syncScroll;
        body.onkeydown = e => {
            if (e.altKey || e.metaKey || e.ctrlKey && e.shiftKey) return;
            const targets = { ArrowUp: active - 1, ArrowDown: active + 1, Home: 0,
                End: current.matched - 1, PageUp: active - rows, PageDown: active + rows };
            if (e.ctrlKey && e.key.toLowerCase() === 'g') {
                input.focus();
                input.select();
            } else if (e.ctrlKey && e.key.toLowerCase() === 'c') {
                if (!grid.copy()) return;
            } else if (e.ctrlKey || current.status !== 'ready') return;
            else if (Object.hasOwn(targets, e.key)) move(targets[e.key], e.shiftKey);
            else if (e.key === ' ') grid.select(active, { toggle: true, range: e.shiftKey });
            else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
                const i = shown.findIndex(c => c.id === fieldId);
                fieldId = shown[clamp(i + (e.key === 'ArrowLeft' ? -1 : 1), shown.length - 1)].id;
                render(current);
                focusCell();
            } else return;
            e.preventDefault();
        };

        const observer = new ResizeObserver(() => {
            render(current);
            if (current.status === 'ready') show(first);
        });
        observer.observe(viewport);
        return { ...grid, load, sort: id => load({ sort: nextSort(current.sort, id) }), ready: load(), destroy() {
            observer.disconnect();
            grid.destroy();
            root.remove();
        } };
    }

    const api = { createGrid, mount };
    if (typeof module === 'object' && module.exports) module.exports = api;
    else root.CCGrid = api;
})(globalThis);
