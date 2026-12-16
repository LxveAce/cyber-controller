WorkspaceRoutes.registerExtension('lora', 'lo-ra-health', function mount(root, context) {
  'use strict';

  const count = value => Number.isSafeInteger(value) && value >= 0 ? String(value) : 'Unknown';
  const reading = (value, suffix) => Number.isFinite(value) ? value + suffix : 'Unknown';

  function reception(state) {
    const health = state.health || {};
    const faults = health.counters || {};
    const retry = count(health.attempts) + ' of ' + count(health.limit);
    const rows = [
      ['Last signal (RSSI)', reading(health.rssi_dbm, ' dBm')],
      ['Last signal-to-noise ratio', reading(health.snr_db, ' dB')],
      ['Received frames', count(faults.received)],
      ['Connection losses', count(health.losses)],
      ['Successful reconnects', count(health.resumes)],
    ];
    const errors = [
      ['Header errors', count(faults.header_errors)],
      ['CRC errors', count(faults.crc_errors)],
      ['Receive timeouts', count(faults.rx_timeouts)],
      ['Empty buffers', count(faults.empty_buffers)],
      ['Retries used', retry],
    ];
    let notice = state.reason || '';
    if (health.phase === 'paused') {
      const cancel = state.session_id == null ? 'Stop listening cancels recovery.' : 'Drive controls recovery.';
      notice = (notice ? notice + ' ' : '') + 'Retrying ' + (state.radio_id || 'the selected radio') + ' only. ' + cancel;
    } else if (health.phase === 'selection') {
      notice = (notice || 'Reception stopped.') + ' Choose a USB radio, then select Listen.';
    } else if (health.phase === 'listening') {
      const action = health.resumes > 0 ? 'Reception resumed on ' : 'Listening on ';
      notice = action + (state.radio_id || 'the selected radio') + '.';
    }
    if (health.losses > 0) notice += (notice ? ' ' : '') + 'Queued messages will not be resent.';
    return { rows, errors, notice };
  }

  const doc = root.ownerDocument;
  const panel = doc.createElement('section');
  panel.className = 'lora';
  panel.setAttribute('aria-label', 'Radio health');
  const notice = doc.createElement('div');
  notice.setAttribute('role', 'status');
  notice.className = 'lr-note ws-warning';
  const summary = doc.createElement('div');
  summary.className = 'lr-summary';
  const refresh = doc.createElement('button');
  refresh.type = 'button';
  refresh.textContent = 'Refresh health';
  const line = doc.createElement('div');
  line.className = 'lr-line';
  line.append(refresh, notice);
  panel.append(line, summary);
  root.append(panel);

  function group(title, rows) {
    const section = doc.createElement('section');
    const heading = doc.createElement('h2');
    heading.textContent = title;
    section.append(heading);
    for (const [label, value] of rows) {
      const pair = doc.createElement('div');
      pair.className = 'lr-pair';
      const name = doc.createElement('span');
      name.className = 'ws-secondary';
      name.textContent = label;
      const data = doc.createElement('span');
      data.className = value.includes('Unknown') ? 'ws-data ws-warning' : 'ws-data';
      data.textContent = value;
      pair.append(name, data);
      section.append(pair);
    }
    return section;
  }

  let snapshot = { ...context, revision: -1 };
  let generation = 0;

  function clear(message) {
    notice.textContent = message;
    summary.replaceChildren();
  }

  async function readHealth() {
    const ticket = ++generation;
    clear('Checking reception…');
    try {
      const state = await snapshot.get('/api/lora/state');
      if (ticket !== generation) return;
      if (!state.available) return clear('Radio health unavailable.');
      const { rows, errors, notice: message } = reception(state);
      notice.textContent = message;
      summary.replaceChildren(group('Reception', rows), group('Session faults', errors));
    } catch (error) {
      if (ticket !== generation) return;
      clear([401, 403].includes(error.status) ? 'Access denied.' : 'Radio health unknown. Refresh to check.');
    }
  }

  function update(next) {
    if (!snapshot || next.documentId !== context.documentId ||
        !Number.isSafeInteger(next.revision) || next.revision <= snapshot.revision) return;
    snapshot = { ...snapshot, ...next, context: 'document' };
    generation++;
    const denied = snapshot.denied || snapshot.registry.reason('lora.refresh', snapshot);
    const reason = denied ? 'Access denied.' : snapshot.connected === false || snapshot.stale
      ? 'Radio health unknown. Reconnect and refresh.' : '';
    refresh.disabled = !!reason;
    refresh.title = reason;
    if (reason) return clear(reason);
    return readHealth();
  }

  refresh.onclick = () => {
    if (refresh.disabled) return;
    const { registry, documentId, revision } = snapshot;
    const command = registry.resolve({ id: 'lora.refresh', request: {}, documentId, revision,
      registryRevision: registry.revision }, snapshot);
    if (command.handler === 'lora.refresh' && command.page === 'lora' &&
        command.confirmation === 'none') return readHealth();
  };

  update(context);
  return { update, unmount() {
    generation++;
    snapshot = null;
    refresh.onclick = null;
    panel.remove();
  } };
});
