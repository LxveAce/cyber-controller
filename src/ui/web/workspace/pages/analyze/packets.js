(function (root) {
    'use strict';

    const catalog = {
        pages: ['packets'], contexts: ['packets'], roles: ['operator', 'viewer'], capabilities: [],
        handlers: ['packets.view', 'packets.focus', 'packets.apply', 'packets.clear']
    };
    const schema = {
        label: 'Packets', schemaVersion: 1, rowKey: 'frame.number',
        sort: [{ id: 'frame.number', direction: 'asc' }],
        fields: [
            ['frame.number', 'No.', 'number'],
            ['frame.time', 'Time (UTC)', 'string'],
            ['ip.src', 'Source', 'ip'],
            ['ip.dst', 'Destination', 'ip'],
            ['frame.protocol', 'Protocol', 'string'],
            ['frame.len', 'Bytes', 'number'],
            ['frame.info', 'Info', 'string', 282]
        ].map(([id, label, type, width = 144]) => ({
            id, label, type, width, unit: null, cardinality: 'one',
            nullable: id !== 'frame.number', pinned: id === 'frame.number'
        }))
    };

    function flatten(fields, length) {
        const rows = [];
        function visit(field, parent) {
            const { start, end, derived } = field;
            const known = !derived && Number.isSafeInteger(start) && Number.isSafeInteger(end)
                && start >= 0 && start < end;
            const truncated = !!field.truncated || (known && end > length);
            const span = known && !truncated ? { start, end } : null;
            const row = { ...field, parent, span, truncated, depth: parent ? parent.depth + 1 : 1 };
            rows.push(row);
            field.children?.forEach(child => visit(child, row));
        }
        fields.forEach(field => visit(field, null));
        return rows;
    }

    function covering(rows, start, end) {
        let best;
        for (const row of rows) {
            const span = row.span;
            if (!span || start < span.start || end > span.end) continue;
            const size = span.end - span.start;
            const prior = best ? best.span.end - best.span.start : Infinity;
            if (size < prior || (size === prior && row.depth > best.depth)) best = row;
        }
        return best;
    }

    // A capture's own table names every decoded field. The frame columns and addresses show first.
    const shown = /^(frame\.(number|time|protocols|len)|(ipv4|ipv6)\.(src|dst)|(udp|tcp)\.(src|dst)_?port)$/;
    function columns(options) {
        if (!options.columns?.length) return schema.fields;
        return options.columns.map(field => ({ width: 144, ...field, pinned: field.id === options.rowKey,
            hidden: !shown.test(field.id) }));
    }

    function make(parent, tag, className, text) {
        const el = document.createElement(tag);
        if (className) el.className = className;
        if (text != null) el.textContent = text;
        parent.append(el);
        return el;
    }

    const hex = (n, width = 2) => n.toString(16).padStart(width, '0');

    function inspect(tree, dump, range, record, changed) {
        const { bytes, fields } = record;
        const rows = flatten(fields, bytes.length);
        const expanded = new Set();
        const octets = [];
        const ascii = [];
        let selected = rows[0];
        let anchor = 0;
        let cursor = 0;

        function showRange(span, reason) {
            range.textContent = reason;
            if (span) {
                const { start, end } = span;
                range.textContent = 'Offset 0x' + hex(start, 4) + ' to 0x' + hex(end - 1, 4)
                    + ' · ' + (end - start) + (end - start === 1 ? ' byte' : ' bytes');
            }
            octets.forEach((node, i) => {
                const marked = !!span && i >= span.start && i < span.end;
                node.setAttribute('aria-selected', marked);
                node.tabIndex = i === cursor ? 0 : -1;
                ascii[i].classList.toggle('marked', marked);
            });
            changed(selected?.id, span);
        }

        function selectField(row, focus) {
            selected = row;
            if (row.span) anchor = cursor = row.span.start;
            showRange(row.span, row.derived ? 'Derived field · No byte range' :
                row.truncated ? 'Truncated field · Range unavailable' : 'Byte range unknown');
            octets[cursor]?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
            drawTree(focus);
        }

        function drawTree(focus) {
            const visible = rows.filter(row => {
                for (let p = row.parent; p; p = p.parent) if (!expanded.has(p)) return false;
                return true;
            });
            tree.replaceChildren();
            visible.forEach((row, index) => {
                const item = make(tree, 'div', 'packet-field');
                const branch = !!row.children?.length;
                const open = expanded.has(row);
                item.setAttribute('role', 'treeitem');
                item.setAttribute('aria-level', row.depth);
                item.setAttribute('aria-selected', row === selected);
                item.tabIndex = row === (selected || rows[0]) ? 0 : -1;
                item.style.setProperty('--depth', row.depth - 1);
                const arrow = make(item, 'span', 'packet-arrow');
                if (branch) {
                    item.setAttribute('aria-expanded', open);
                    const ns = 'http://www.w3.org/2000/svg';
                    const icon = document.createElementNS(ns, 'svg');
                    icon.setAttribute('viewBox', '0 0 20 20');
                    icon.setAttribute('aria-hidden', 'true');
                    const path = document.createElementNS(ns, 'path');
                    path.setAttribute('d', open ? 'M4 7L10 13L16 7' : 'M7 4L13 10L7 16');
                    icon.append(path);
                    arrow.append(icon);
                }
                make(item, 'span', '', row.label);
                if (row.value != null) make(item, 'span', '', row.value);
                if (row.truncated) make(item, 'span', 'ws-warning', 'Truncated');
                if (row.derived) make(item, 'span', 'ws-secondary', 'Derived');
                function toggle() {
                    if (open) expanded.delete(row);
                    else expanded.add(row);
                }
                item.onclick = event => {
                    if (branch && arrow.contains(event.target)) toggle();
                    selectField(row, true);
                };
                item.onkeydown = event => {
                    const targets = { ArrowDown: visible[index + 1], ArrowUp: visible[index - 1],
                        Home: visible[0], End: visible.at(-1), Enter: row, ' ': row };
                    let next = row;
                    if (event.key === 'ArrowRight' && branch) {
                        if (open) next = visible[index + 1];
                        else toggle();
                    } else if (event.key === 'ArrowLeft') {
                        if (open) toggle();
                        else next = row.parent;
                    } else if (Object.hasOwn(targets, event.key)) next = targets[event.key];
                    else return;
                    event.preventDefault();
                    if (next) selectField(next, true);
                };
            });
            const active = tree.querySelector('[tabindex="0"]');
            if (focus) active?.focus();
            if (selected) active?.scrollIntoView({ block: 'nearest' });
        }

        function selectByte(index, extend) {
            cursor = Math.max(0, Math.min(index, bytes.length - 1));
            if (!extend) anchor = cursor;
            const start = Math.min(anchor, cursor);
            const end = Math.max(anchor, cursor) + 1;
            selected = covering(rows, start, end);
            for (let p = selected?.parent; p; p = p.parent) expanded.add(p);
            drawTree(false);
            showRange({ start, end });
            octets[cursor].focus();
        }

        dump.replaceChildren();
        const ruler = make(dump, 'div', 'packet-line ws-secondary');
        ruler.setAttribute('aria-hidden', 'true');
        make(ruler, 'span', 'packet-offset');
        for (let i = 0; i < 16; ++i) make(ruler, 'span', 'packet-octet', hex(i));
        for (let start = 0; start < bytes.length; start += 16) {
            const line = make(dump, 'div', 'packet-line');
            make(line, 'span', 'packet-offset ws-secondary', hex(start, 4));
            const group = make(line, 'div', 'packet-hex');
            const chars = make(line, 'div', 'packet-ascii');
            chars.setAttribute('aria-hidden', 'true');
            for (let i = start; i < Math.min(start + 16, bytes.length); ++i) {
                const byte = bytes[i];
                const node = make(group, 'span', 'packet-octet', hex(byte));
                const char = make(chars, 'span', '', byte >= 32 && byte <= 126 ? String.fromCharCode(byte) : '.');
                node.dataset.offset = i;
                node.setAttribute('role', 'option');
                node.setAttribute('aria-label', 'Offset ' + i + ', hex ' + hex(byte));
                node.onclick = char.onclick = event => selectByte(i, event.shiftKey);
                node.onkeydown = event => {
                    const targets = { ArrowLeft: i - 1, ArrowRight: i + 1, ArrowUp: i - 16,
                        ArrowDown: i + 16, Home: 0, End: bytes.length - 1, ' ': i };
                    if (!Object.hasOwn(targets, event.key)) return;
                    event.preventDefault();
                    selectByte(targets[event.key], event.shiftKey);
                };
                octets.push(node);
                ascii.push(char);
            }
        }
        if (!bytes.length) dump.textContent = 'No captured bytes.';
        if (selected) selectField(selected, false);
        else {
            tree.textContent = 'No decoded fields.';
            showRange(null, 'Select a byte.');
        }
    }

    function mount(host, options) {
        const { registry, documentId, emit } = options;
        let current = { ...options, context: 'packets', capabilities: {} };
        const page = make(host, 'section', 'packets');
        page.setAttribute('aria-label', 'Analyze packets');
        const reason = id => registry.reason('packets.' + id, current);
        function resolve(id, request = {}) {
            return registry.resolve({ id: 'packets.' + id, registryRevision: registry.revision,
                documentId, revision: current.revision, request }, current);
        }
        // The app supplies the open capture's table. Tests supply a fixture.
        const opened = () => current.fixture === true || typeof current.table === 'string';
        function unavailable() {
            const denied = current.denied || reason('view');
            if (!denied && opened()) return false;
            page.textContent = denied ? 'Access denied. Check permissions.' :
                'No capture open. Choose a capture file under Capture frames.';
            return true;
        }
        if (unavailable()) {
            return { update: () => false, destroy: () => page.remove() };
        }
        resolve('view');
        const filter = make(page, 'div', 'packet-filter');
        const focus = registry.commands.find(command => command.id === 'packets.focus');
        const label = make(filter, 'label', '', focus.label);
        const input = make(label, 'input', 'ws-data');
        input.placeholder = 'Filter displayed rows';
        if (!reason('focus')) input.setAttribute('aria-keyshortcuts', focus.shortcut);
        input.value = options.expression ?? '';
        const suggestions = make(filter, 'datalist');
        suggestions.id = 'packet-filter-fields';
        input.setAttribute('list', suggestions.id);
        const picker = make(filter, 'select');
        picker.setAttribute('aria-label', 'Insert field');
        make(picker, 'option', '', 'Fields').value = '';
        const fields = columns(options);
        for (const field of fields) {
            make(picker, 'option', '', field.id);
            make(suggestions, 'option', '', field.label).value = field.id;
        }
        picker.onchange = () => {
            input.setRangeText(picker.value, input.selectionStart, input.selectionEnd, 'end');
            picker.value = '';
            input.focus();
            draft();
        };
        const validity = make(filter, 'span', 'ws-status');
        validity.setAttribute('role', 'status');
        const history = make(filter, 'select');
        history.setAttribute('aria-label', 'Filter history');
        make(history, 'option', '', 'History').value = '';
        history.onchange = () => {
            input.value = history.value;
            history.value = '';
            input.focus();
            draft();
        };
        function button(id) {
            const descriptor = registry.commands.find(command => command.id === 'packets.' + id);
            const control = make(filter, 'button', '', descriptor.label);
            control.disabled = !!reason(id);
            if (control.disabled) {
                control.title = reason(id);
                control.setAttribute('aria-description', control.title);
            }
            control.onclick = () => apply(id);
            return control;
        }
        const submit = button('apply');
        button('clear');
        const evidence = make(filter, 'span', 'packet-evidence ws-status');
        function showEvidence() {
            const { file, dropped } = current;
            evidence.textContent = (current.fixture === true ? 'Synthetic · ' : '') + 'Read only · ' +
                (file ?? 'Capture') + ' · ';
            make(evidence, 'span', dropped === 0 ? '' : 'ws-warning', (dropped ?? 'Unknown') + ' dropped');
        }
        showEvidence();
        const diagnostic = make(page, 'div');
        diagnostic.id = 'packet-filter-error';
        input.setAttribute('aria-describedby', diagnostic.id);
        const table = make(page, 'div', 'packet-list');
        const tabs = make(page, 'div', 'packet-tabs');
        tabs.setAttribute('role', 'tablist');
        tabs.setAttribute('aria-label', 'Frame details');
        const details = make(page, 'div', 'packet-details');
        function switchTab(index) {
            details.dataset.tab = index;
            Array.from(tabs.children).forEach((tab, i) => {
                tab.setAttribute('aria-selected', i === index);
                tab.tabIndex = i === index ? 0 : -1;
            });
        }
        const [left, right] = ['Packet details', 'Bytes'].map((title, i) => {
            const tab = make(tabs, 'button', '', title);
            tab.setAttribute('role', 'tab');
            tab.onclick = () => switchTab(i);
            tab.onkeydown = event => {
                if (!['ArrowRight', 'ArrowLeft'].includes(event.key)) return;
                event.preventDefault();
                switchTab(1 - i);
                tabs.children[1 - i].focus();
            };
            const pane = make(details, 'section');
            pane.setAttribute('aria-label', title);
            const heading = make(pane, 'h2', 'ws-header', title);
            return { pane, heading };
        });
        switchTab(0);
        const frame = make(left.heading, 'span', 'ws-status');
        const byteStatus = make(right.heading, 'span', 'ws-status', 'Hex / ASCII');
        const tree = make(left.pane, 'div', 'packet-tree ws-data');
        tree.setAttribute('role', 'tree');
        tree.setAttribute('aria-label', 'Packet fields');
        const dump = make(right.pane, 'div', 'packet-dump ws-data');
        dump.setAttribute('role', 'listbox');
        dump.setAttribute('aria-label', 'Captured bytes');
        dump.setAttribute('aria-multiselectable', 'true');
        const range = make(right.pane, 'div', 'packet-range ws-status');
        range.setAttribute('role', 'status');

        let grid;
        let selection;
        let field;
        let submitted = input.value;
        let closed = false;
        function status() {
            const { revision, file, dropped } = current;
            const state = grid.state();
            const counted = state.revision === revision && (state.total > 0 || state.status === 'noRows');
            emit({ type: 'document', documentId, revision, document: {
                file, dropped, selected: state.keys.length, field,
                shown: counted ? state.matched : null, total: counted ? state.total : null
            } });
        }

        function reset(message) {
            selection = field = undefined;
            frame.textContent = range.textContent = '';
            byteStatus.textContent = 'Hex / ASCII';
            tree.textContent = message;
            dump.replaceChildren();
        }

        async function select(key) {
            if (selection?.key === key) return;
            reset('Loading fields…');
            const request = { documentId, revision: current.revision, key };
            selection = request;
            frame.textContent = 'Frame ' + key;
            try {
                const record = await options.detail(request);
                if (closed || selection !== request) return;
                if (record.documentId !== documentId || record.revision !== current.revision || record.key !== key) {
                    reset('Stale details. Select the frame again.');
                    return;
                }
                const missing = record.original - record.captured;
                const notes = [];
                if (missing > 0) notes.push(missing + ' bytes not captured');
                if (record.bytesWithheld) notes.push(record.bytesWithheld + ' bytes not shown');
                if (notes.length) byteStatus.textContent = notes.join(' · ');
                inspect(tree, dump, range, record, (id, span) => {
                    field = id;
                    status();
                    emit({ type: 'field', ...request, field, span });
                });
            } catch {
                if (!closed && selection === request) reset('Details unavailable. Select the frame again.');
            }
        }

        function draft() {
            const state = grid.state();
            const valid = input.value === state.expression &&
                ['ready', 'noMatches', 'noRows'].includes(state.status);
            validity.textContent = valid ? 'Valid' : 'Pending';
            validity.className = valid ? 'ws-valid' : 'ws-secondary';
            input.removeAttribute('aria-invalid');
            diagnostic.textContent = '';
        }

        function receive(event) {
            if (closed) return;
            if (event.type === 'filterByValue' || event.type === 'addToFilter') {
                const column = fields.find(f => f.id === event.id);
                input.value = event.type === 'filterByValue' ? root.CCQuery.filterByValue(column, event.value)
                    : root.CCQuery.addToFilter(input.value, column, event.value);
                draft();
                input.focus();
                return;
            }
            if (event.revision === current.revision) emit(event);
            if (event.type !== 'status') return;
            if (event.status === 'loading') {
                validity.textContent = 'Pending';
                validity.className = 'ws-secondary';
                return;
            }
            const state = grid.state();
            if (state.status === 'invalid') {
                if (input.value !== submitted) {
                    draft();
                    return;
                }
                validity.textContent = 'Invalid';
                validity.className = 'ws-danger';
                input.setAttribute('aria-invalid', 'true');
                root.CCQuery.showDiagnostic(diagnostic, { ...state, result: state.page, applied: state.expression });
            } else if (['ready', 'noMatches', 'noRows'].includes(state.status)) {
                draft();
                if (state.expression && !Array.from(history.options).some(o => o.value === state.expression)) {
                    make(history, 'option', '', state.expression);
                }
                if (state.actionable && state.keys.length === 1) select(state.keys[0]);
                else reset(state.hidden ? 'Selection hidden. Change the filter.' : 'Select one frame.');
            } else {
                if (state.status === 'denied') {
                    input.value = '';
                    history.length = 1;
                    diagnostic.textContent = '';
                }
                validity.textContent = 'Unavailable';
                reset('Details unavailable. Check the table status.');
            }
            status();
        }

        function apply(id) {
            const clear = id === 'clear';
            resolve(id, clear ? {} : { expression: input.value });
            if (clear) input.value = '';
            submitted = input.value;
            diagnostic.textContent = '';
            return grid.load({ expression: submitted });
        }

        input.oninput = draft;
        input.onkeydown = event => {
            if (event.key === 'Enter') submit.click();
            else if (event.key === 'Escape') {
                input.value = grid.state().expression;
                draft();
                if (grid.state().status !== 'ready') grid.load();
            } else return;
            event.preventDefault();
        };
        function shortcut(event) {
            if (event.key !== focus.shortcut || reason('focus') || !page.getClientRects().length ||
                event.ctrlKey || event.altKey || event.metaKey ||
                event.target.isContentEditable || event.target.closest('input,textarea,select,dialog')) return;
            resolve('focus');
            input.focus();
            event.preventDefault();
        }
        document.addEventListener('keydown', shortcut);
        function close() {
            if (closed) return;
            closed = true;
            document.removeEventListener('keydown', shortcut);
            grid.destroy();
        }
        reset('Select one frame.');
        grid = root.CCGrid.mount(table, { ...schema, fields, rowKey: options.rowKey || schema.rowKey,
            documentId, revision: current.revision, table: options.table,
            expression: options.expression, keys: options.keys, density: options.density,
            post: options.post, emit: receive });
        return {
            ready: grid.ready,
            update(next) {
                if (closed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
                    next.revision <= current.revision) return;
                current = { ...current, ...next };
                if (unavailable()) return close();
                reset('Loading fields…');
                showEvidence();
                return grid.load({ revision: current.revision });
            },
            destroy() {
                close();
                page.remove();
            }
        };
    }

    const api = { version: 1, mount, flatten, covering, schema, catalog };
    if (typeof module === 'object' && module.exports) module.exports = api;
    else root.CCPackets = api;
})(globalThis);
