(function (root) {
  'use strict';

  const labels = {
    hostradio: 'Host radios', boards: 'Connected boards', scanners: 'Scanner nodes',
    aircraft: 'Aircraft', lora: 'LoRa radios',
  };
  const usable = (names, sources) => names.filter(name => sources[name]?.ok === true);
  const toggle = value => value === true ? 'On' : value === false ? 'Off' : 'Unknown';
  const count = n => n == null ? 'Unknown' : n + (n === 1 ? ' entry' : ' entries');
  const policy = { representative: 'Representative', full: 'All rows' };

  function readFilter(value) {
    const entries = [];
    let offset = 0;
    for (const line of value.split('\n')) {
      const entry = line.trim();
      if (entry) {
        const length = [...entry].length;
        if (entries.length === 64 || length > 64) {
          const start = offset + line.indexOf(entry);
          return { diagnostic: { start, end: start + length,
            message: 'Use at most 64 entries of up to 64 characters each.' } };
        }
        entries.push(entry);
      }
      offset += [...line].length + 1;
    }
    return { entries };
  }

  function add(parent, tag, text = '', style = '') {
    const node = parent.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  function mount(host, context) {
    const page = add(host, 'section', '', 'drive-inputs');
    page.setAttribute('aria-label', 'Recording preferences');
    const { documentId } = context;
    let state = { ...context, revision: -1 };
    let unmounted = false;

    function update(snapshot) {
      if (unmounted || snapshot.documentId !== documentId || !Number.isSafeInteger(snapshot.revision)
          || snapshot.revision <= state.revision) return;
      state = { ...state, ...snapshot };
      page.replaceChildren();
      const { fixture, registry, role, status, revision, connected } = state;
      const allowed = registry?.commands.some(item => item.id === 'drive-inputs.preferences'
        && item.roles.includes(role) && item.hosts.includes(state.host));
      if (!allowed || state.denied || status === 'denied') {
        add(page, 'p', 'Recording preferences require operator access.', 'ws-warning');
        return;
      }
      if (status === 'loading') {
        add(page, 'p', 'Loading recording preferences.');
        return;
      }
      const review = fixture?.review;
      if (root.CCDriveInputs?.version !== 1 || !root.CCQuery || fixture?.synthetic !== true
          || !fixture.drive || !review?.requested?.drive || !review.sources || status === 'failed') {
        add(page, 'p', 'Review unavailable. Refresh the Drive inputs fixture.', 'ws-warning');
        return;
      }
      const { requested, current, sources, issues = [] } = review;
      const stale = connected === false || status === 'stale';
      const title = add(page, 'div', '', 'di-line di-title');
      add(title, 'h3', 'Recording preferences');
      add(title, 'span', 'Synthetic fixture · No device activity', 'ws-secondary');
      const undo = add(title, 'button', 'Undo pending changes');
      undo.type = 'button';
      const session = fixture.drive.session;
      add(page, 'p', stale ? 'Stale snapshot. Reconnect to edit.' :
        (current ? (session?.name || session?.id || 'Current recording') + ' stays unchanged.' :
          'No active recording.') + ' Preview only. Nothing starts or saves here.',
      'di-warning ' + (stale ? 'ws-warning' : 'ws-secondary'));
      const form = add(page, 'form');
      form.onsubmit = event => event.preventDefault();
      const table = add(form, 'table');
      table.setAttribute('aria-label', 'Recording choices');
      table.style.width = '100%';
      table.style.tableLayout = 'fixed';
      table.style.borderCollapse = 'collapse';
      const head = add(add(table, 'thead'), 'tr');
      for (const label of ['Preference', 'Current', 'Requested', 'Next session', 'Availability now']) {
        add(head, 'th', label).scope = 'col';
      }
      const body = add(table, 'tbody');
      const rows = [];
      function field(label, before, type, value) {
        const row = add(body, 'tr');
        add(row, 'th', label).scope = 'row';
        add(row, 'td', current ? before ?? 'Unknown' : 'Inactive', 'ws-secondary');
        const cell = add(row, 'td');
        cell.style.paddingBlock = 'var(--ws-gap-xs)';
        const input = add(cell, ['select', 'textarea'].includes(type) ? type : 'input');
        input.setAttribute('aria-label', label);
        input.disabled = stale;
        if (input.tagName === 'INPUT') input.type = type;
        if (type === 'checkbox') input.checked = value;
        else {
          input.style.width = '100%';
          if (type === 'select') {
            for (const [key, name] of Object.entries(policy)) add(input, 'option', name).value = key;
          }
          input.value = value;
        }
        const item = { input, next: add(row, 'td'), note: add(row, 'td', '', 'ws-secondary'), value };
        rows.push(item);
        return item;
      }
      const inputs = Object.entries(labels).map(([name, label]) => {
        const item = field(label, toggle(current?.sources.includes(name)), 'checkbox',
          requested.sources.includes(name));
        const source = sources[name];
        item.note.textContent = source?.ok === true ? 'Available' : source?.reason || 'Unknown';
        if (source?.ok !== true) item.note.className = 'ws-warning';
        return { name, ...item };
      });
      const countries = ['scanners', 'lora'].map(name => {
        const item = field(name === 'scanners' ? 'Scanner country' : 'LoRa country',
          current?.[name]?.country || 'Off', 'text', requested[name].country);
        item.input.maxLength = 2;
        return { name, ...item };
      });
      const hidden = field('Log hidden networks', toggle(current?.hostradio?.log_hidden),
        'checkbox', requested.hostradio.log_hidden);
      const logging = field('Rows', policy[current?.drive.row_policy], 'select', requested.drive.row_policy);
      const part = field('Rows per part', current?.drive.part_rows, 'number', requested.drive.part_rows);
      part.input.min = 1;
      const filter = field('Ignore filter', count(current?.drive.ignore_count), 'textarea',
        requested.drive.ignore.join('\n'));
      filter.note.textContent = 'One name or address per line';
      const error = add(form, 'p');
      const summary = add(page, 'p', '', 'di-fix');
      summary.setAttribute('role', 'status');
      add(page, 'p', 'Enter applies the filter. Shift+Enter adds a line. Escape restores the filter.',
        'di-warning ws-secondary');
      let applied = filter.value;

      function compare() {
        if (unmounted || revision !== state.revision) return;
        const selected = inputs.filter(item => item.input.checked).map(item => item.name);
        const ready = usable(selected, sources);
        const problems = [...issues];
        if (!selected.length) problems.push('Choose at least one input.');
        for (const { name, input, next } of inputs) {
          const blocked = input.checked && !ready.includes(name);
          next.textContent = !input.checked ? 'Off' : blocked ? 'Unavailable' : 'Include';
          next.className = blocked ? 'ws-warning' : '';
        }
        for (const { name, input, next, note } of countries) {
          const code = input.value.toUpperCase();
          const valid = /^[A-Z]{2}$/.test(code) || (name === 'scanners' && code === '01');
          const invalid = !valid && (selected.includes(name) || code || name === 'scanners');
          if (invalid) problems.push('Check the country for ' + labels[name] + '.');
          next.textContent = invalid ? 'Invalid' : ready.includes(name) ? code : 'Not used';
          note.textContent = invalid ? 'Use a country code' : 'Check at start';
        }
        hidden.next.textContent = ready.includes('hostradio') ? toggle(hidden.input.checked) : 'Not used';
        logging.next.textContent = policy[logging.input.value];
        const size = part.input.valueAsNumber;
        const validSize = Number.isSafeInteger(size) && size > 0;
        part.next.textContent = validSize ? String(size) : 'Invalid';
        if (!validSize) problems.push('Use a positive whole number of rows.');
        const { entries, diagnostic } = readFilter(filter.input.value);
        filter.next.textContent = diagnostic ? 'Invalid' : count(entries.length);
        filter.input.setAttribute('aria-invalid', String(!!diagnostic));
        if (diagnostic) {
          root.CCQuery.showDiagnostic(error, { diagnostic });
        } else {
          error.textContent = '';
          error.removeAttribute('role');
        }
        const pending = rows.some(({ input, value }) => input.type === 'checkbox'
          ? input.checked !== value : input.value !== String(value));
        undo.disabled = stale || !pending;
        undo.title = stale ? 'Reconnect to edit.' : pending ? '' : 'No pending changes.';
        undo.setAttribute('aria-description', undo.title);
        const blocked = ready.length !== selected.length;
        summary.className = 'di-fix' + (blocked || diagnostic || problems.length ? ' ws-warning' : '');
        summary.textContent = [pending ? 'Pending changes' : 'No pending changes',
          ready.length + ' of ' + selected.length + ' requested inputs usable',
          blocked && 'Resolve unavailable inputs before starting.', ...problems].filter(Boolean).join(' · ');
        return !diagnostic;
      }

      form.oninput = compare;
      filter.input.onkeydown = event => {
        if (event.isComposing || event.shiftKey || !['Enter', 'Escape'].includes(event.key)) return;
        event.preventDefault();
        event.stopPropagation();
        if (event.key === 'Escape') filter.input.value = applied;
        if (compare()) applied = filter.input.value;
      };
      undo.onclick = () => {
        for (const { input, value } of rows) {
          if (input.type === 'checkbox') input.checked = value;
          else input.value = value;
        }
        applied = filter.value;
        compare();
        inputs[0].input.focus();
      };
      compare();
    }
    update(context);
    return { update, unmount() { unmounted = true; page.remove(); } };
  }

  if (typeof module === 'object' && module.exports) module.exports = { usable, readFilter };
  else root.WorkspaceRoutes.registerExtension('drive-inputs', 'options', mount);
})(globalThis);
