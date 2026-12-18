WorkspaceRoutes.registerExtension('scanner-nodes', 'partners', function mount(root, context) {
  'use strict';

  function add(parent, tag, text = '', className = '') {
    const node = root.ownerDocument.createElement(tag);
    node.className = className;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const view = add(root, 'div', '', 'scanner-nodes partner-sessions');
  const header = add(view, 'div', '', 'sn-head');
  const session = add(header, 'strong');
  const refresh = add(header, 'button', 'Refresh partners');
  const controls = add(view, 'div', '', 'sn-line');
  const mode = add(add(controls, 'label', 'Partner mode'), 'select');
  for (const name of ['Biscuit', 'JCMK']) add(mode, 'option', name).value = name;
  mode.value = 'Biscuit';
  const label = add(add(controls, 'label', 'Local label'), 'input');
  label.maxLength = 32;
  label.autocomplete = 'off';
  const start = add(controls, 'button', 'Start partner session · WRITES');
  const stop = add(controls, 'button', 'Stop partner session');
  const preview = add(view, 'div', '', 'sn-line ws-secondary');
  const notice = add(view, 'div', '', 'sn-line');
  notice.setAttribute('role', 'status');
  const reports = add(view, 'div');
  const remembered = add(view, 'div', '', 'sn-line ws-secondary');

  let current, state, busy, unavailable;
  function draft() {
    const valid = /^[A-Za-z0-9][A-Za-z0-9 _-]{0,31}$/.test(label.value) && label.value.trim() === label.value;
    const editable = !unavailable && state?.active === false && !busy;
    label.disabled = mode.disabled = !editable;
    refresh.disabled = !!unavailable || !!busy;
    stop.disabled = !!unavailable || !!busy || state?.active === false;
    start.disabled = !editable || !valid;
    preview.textContent = valid
      ? 'Identity preview · ' + mode.value + ' / ' + label.value + ' · Receive only. No label is sent.'
      : editable ? 'Enter 1–32 letters, digits, spaces, underscores or hyphens. Start with a letter or digit.' : '';
    if (current.requests) {
      current.requests['partners.start'] = editable && valid ? {mode: mode.value, label: label.value} : {};
      current.requests['partners.status'] = {};
      current.requests['partners.stop'] = {};
    }
  }

  function show(result) {
    state = result;
    session.textContent = result.active ? 'Active · ' + result.mode + ' / ' + result.label : 'Stopped';
    if (result.mode) mode.value = result.mode;
    label.value = result.label;
    notice.textContent = (result.linked ? 'Hub linked' : 'No hub linked') +
      ' · Checked ' + stamp(result.checked_at) +
      (result.active ? ' · Stop to change the identity.' : ' · Choose a mode and local label to start.');
    reports.replaceChildren();
    if (!result.receivers.length) {
      add(reports, 'div', 'No compatible reports in this session.', 'sn-line ws-secondary');
    }
    for (const row of result.receivers) {
      const head = add(reports, 'div', '', 'sn-line');
      add(head, 'strong', row.source + ' · ' + row.mode);
      add(head, 'span', row.state, row.state === 'Contact lost' ? 'ws-warning' : '');
      add(head, 'span', 'Foreign origin ' + row.origin + ' via ' + row.via, 'ws-data');
      const line = add(reports, 'div', '', 'sn-line');
      add(line, 'strong', row.accepted + ' accepted');
      add(line, 'span', row.quarantined + ' quarantined', row.quarantined ? 'ws-warning' : '');
      if (row.bad_lines) add(line, 'span', row.bad_lines + ' damaged on link', 'ws-warning');
      add(line, 'span', row.last_contact == null ? 'No confirmed contact' :
        'Last contact ' + stamp(row.last_contact) + ' · ' + row.kind + ' #' + row.seq);
    }
    remembered.textContent = 'Remembered labels only · ' +
      (result.remembered.map(node => node.label + ' (' + node.id + ')').join(', ') || 'None') +
      ' · Labels cannot verify a link or identity.';
  }

  function stamp(seconds) {
    return new Date(seconds * 1000).toISOString().replace('T', ' ').slice(0, 19) + ' UTC';
  }

  async function run(action) {
    const snapshot = current;
    if (!current || unavailable || busy) return;
    const request = action === 'start' ? {mode: mode.value, label: label.value} : {};
    busy = true;
    draft();
    notice.textContent = 'Waiting for the workspace…';
    try {
      const reply = await snapshot.attempt('partners.' + action, request);
      if (current !== snapshot) return;
      if (reply.state === 'done') show(reply.result);
      else if (reply.state === 'refused') {
        if (action !== 'start') unknown();
        notice.textContent = 'Request refused or cancelled. Refresh partners to check the session.';
      }
      else unknown();
    } catch {
      if (current === snapshot) unknown();
    } finally {
      if (current === snapshot) {
        busy = false;
        draft();
      }
    }
  }

  function unknown() {
    state = null;
    session.textContent = 'Session unknown';
    notice.textContent = 'Refresh partners to check the session.';
    reports.replaceChildren();
    remembered.textContent = '';
  }

  function update(snapshot) {
    current = {...context, ...snapshot};
    busy = false;
    unknown();
    label.value = '';
    mode.value = 'Biscuit';
    const sample = current.fixture?.synthetic && current.fixture.partners;
    unavailable = current.role !== 'operator' || current.status === 'denied' ? 'Access denied.' :
      ['stale', 'failed', 'loading'].includes(current.status) ? 'Session unavailable. Reopen Scanner nodes.' :
      current.fixture || current.synthetic || !current.connected ? 'Offline. Session controls unavailable.' :
      current.registry?.reason('partners.status', current);
    if (sample && current.role === 'operator' && !['denied', 'loading', 'stale', 'failed'].includes(current.status)) {
      show(sample);
      notice.textContent = 'Offline preview · ' + notice.textContent;
    } else if (unavailable) notice.textContent = unavailable;
    draft();
  }

  mode.addEventListener('change', draft);
  label.addEventListener('input', draft);
  for (const [button, action] of [[refresh, 'status'], [start, 'start'], [stop, 'stop']]) {
    button.type = 'button';
    button.addEventListener('click', () => run(action));
  }
  update(context);
  return {update, unmount() { current = null; root.replaceChildren(); }};
});
