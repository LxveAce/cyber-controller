(function (root) {
  'use strict';

  const pageSize = 20;
  const states = { stopped: 'Closed', incomplete: 'Interrupted', running: 'Running',
    waiting: 'Waiting', stopping: 'Stopping', discarded: 'Discarded' };
  const origins = { import: 'Imported', live: 'Recorded', recovered: 'Recovered' };
  const outcomes = { pending: 'Pending', retry: 'Retry needed', auth: 'Authentication needed',
    unconfirmed: 'Answered without confirming',
    done: 'Uploaded', duplicate: 'Duplicate', rejected: 'Rejected', nothing: 'Nothing to upload' };
  const alignment = { aligned: 'Aligned', missing_pair: 'Missing annotation file',
    rate_mismatch: 'Sample rates differ', unknown_phone_time: 'Unknown start time' };
  const formats = { wigle: 'WiGLE', summary: 'Summary', csv: 'CSV', geojson: 'GeoJSON',
    kml: 'KML', gpx: 'GPX', json: 'JSON', aircraft: 'Aircraft ZIP', mesh: 'Mesh ZIP' };
  const copies = 'Copies already sent to a service will remain there.';
  const count = n => Number.isSafeInteger(n) && n >= 0 ? n.toLocaleString('en-US') : 'Unknown';
  const label = (labels, key) => Object.hasOwn(labels, key) ? labels[key] : 'Unknown';

  function sessionInfo(session) {
    const closed = ['stopped', 'incomplete'].includes(session.state);
    const boards = session.sources?.some(s => s.family === 'board' && s.via === 'boards');
    const options = { ...formats };
    for (const part of session.parts || []) {
      if (part.kind === 'wigle') options['wigle:' + part.index] = 'WiGLE part ' + part.index;
    }
    return {
      state: label(states, session.state), origin: label(origins, session.origin),
      closed, boards, options, resume: closed && ['live', 'recovered'].includes(session.origin)
    };
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const { documentId } = context;
    const page = add(host, 'section', '', 'capture-library');
    page.setAttribute('aria-label', 'Capture library');
    if (!host.closest('[data-workspace]')) page.dataset.workspace = '';
    let current, registry, data, destroyed = false;

    function add(parent, tag, text, cls) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      if (cls) node.className = cls;
      parent.append(node);
      return node;
    }
    const line = parent => add(parent, 'div', '', 'lib-line');
    const note = (parent, text) => add(parent, 'p', text, 'ws-secondary');
    function status(parent, name, message = '') {
      const result = add(parent, 'p', message, 'lib-result');
      result.setAttribute('role', 'status');
      result.setAttribute('aria-label', name);
      return result;
    }
    function disable(button, reason) {
      const message = button.title || reason;
      button.disabled = !!message;
      if (message) button.setAttribute('aria-description', message);
      else button.removeAttribute('aria-description');
    }

    function filesPanel(panel) {
      const sessions = data.sessions?.rows;
      const header = line(panel);
      add(header, 'h2', 'Session library');
      const range = status(header, 'Session range');
      let offset = 0;
      function move(cursor) {
        offset = cursor;
        render();
        list.querySelector('summary')?.focus();
      }
      const prev = add(header, 'button', 'Previous');
      const next = add(header, 'button', 'Next');
      prev.onclick = () => move(offset - pageSize);
      next.onclick = () => move(offset + pageSize);
      note(panel, 'Files stay local until you choose a transfer. ' + copies);
      const list = add(panel, 'div', '', 'lib-sessions');
      function render() {
        list.replaceChildren();
        const rows = sessions?.slice(offset, offset + pageSize);
        disable(prev, !offset && 'First page.');
        disable(next, (!rows || offset + pageSize >= sessions.length) && 'No more sessions.');
        range.textContent = !rows ? 'Sessions unavailable. Refresh the snapshot.' :
          !rows.length ? 'No sessions saved.' :
          (offset + 1) + '–' + (offset + rows.length) + ' of ' + sessions.length;
        for (const session of rows || []) showSession(list, session);
      }
      render();
      const logs = data.logs;
      const logPane = add(panel, 'details');
      add(logPane, 'summary', 'Application logs · ' + count(logs?.files?.length));
      if (!logs?.files) note(logPane, 'Log list unavailable. Refresh the snapshot.');
      else {
        if (logs.elsewhere) note(logPane, 'The application writes logs elsewhere.');
        if (logs.full) add(logPane, 'p', 'Log storage full · ' + count(logs.not_written) + ' unwritten', 'ws-warning');
        for (const log of logs.files) {
          add(logPane, 'p', [log.name, count(log.size) + ' bytes',
            log.current ? 'Writing' : 'Closed', time(log.written)].join(' · '), 'ws-data');
        }
      }
      return () => { offset = 0; render(); };
    }

    function time(seconds) {
      return Number.isFinite(seconds) ? new Date(seconds * 1000).toUTCString() : 'Unknown';
    }

    function showSession(list, session) {
      const info = sessionInfo(session);
      const details = add(list, 'details');
      const summary = add(details, 'summary');
      const heading = add(summary, 'span', '', 'lib-summary');
      add(heading, 'strong', session.name || session.id);
      add(heading, 'span', info.state, session.state === 'incomplete' ? 'ws-warning' : '');
      add(heading, 'span', info.origin, 'ws-secondary');
      add(heading, 'span', count(session.counts?.rows) + ' rows', 'ws-number ws-data');
      const body = add(details, 'div', '', 'lib-body');
      note(body, 'Session ' + session.id + ' · ' + count(session.counts?.dropped) + ' dropped');
      for (const warning of session.warnings || []) add(body, 'p', warning.text, 'ws-warning');
      if (typeof session.outcomes === 'string') note(body, session.outcomes);
      if (info.boards) {
        const results = add(body, 'details');
        add(results, 'summary', 'Board results');
        if (!session.boards?.length) note(results, 'Board results unavailable.');
        for (const board of session.boards || []) {
          const state = !board.started ? 'Start failed' : board.stale ? 'Silent for ' + count(board.silent_s) + ' s' : 'Started';
          add(results, 'p', [board.port, state, 'Wi-Fi ' + count(board.wifi), 'BLE ' + count(board.ble),
            'Classic BT ' + count(board.bt), 'First sightings ' + count(board.firsts), time(board.first_at)].join(' · '));
        }
      }
      for (const file of session.parts || []) showFile(body, session, file);
      for (const file of session.files || []) showFile(body, session, file);
    }

    function showFile(parent, session, file) {
      const name = file.filename || file.name;
      const box = add(parent, 'div', '', 'lib-file');
      const row = line(box);
      add(row, 'strong', name, 'ws-data');
      add(row, 'span', [file.kind, file.state || 'Imported', count(file.rows ?? file.rows_ok) + ' rows',
        count(file.bytes) + ' bytes'].join(' · '));
      if (file.rows_bad) add(box, 'p', count(file.rows_bad) + ' damaged rows', 'ws-warning');
      if (file.pair) note(box, 'Recording pair · ' + label(alignment, file.pair.alignment) +
        ' · ' + count(file.pair.header?.sample_rate) + ' Hz · ' + count(file.pair.annotations?.length) + ' annotations');
      note(box, file.privacy === 'shareable' ? 'Shareable format · Transfer requires a separate choice.' :
        'Local only · Ineligible for upload.');
      if (file.sha256) add(box, 'code', 'SHA-256 ' + file.sha256);
      const receipts = session.outcomes?.[name];
      if (!receipts) note(box, 'Upload history unknown.');
      else if (!Object.keys(receipts).length) note(box, 'No upload recorded.');
      else for (const [service, result] of Object.entries(receipts)) {
        const reference = result.state === 'unconfirmed' ? 'Job ' : 'Receipt ';
        add(box, 'p', [service, label(outcomes, result.state), result.detail,
          result.ref && reference + result.ref, time(result.time)].filter(Boolean).join(' · '));
      }
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          current && next.revision <= current.revision) return;
      page.replaceChildren();
      if (page.hasAttribute('data-workspace')) {
        page.dataset.theme = next.theme || host.closest('[data-theme]')?.dataset.theme || 'dark';
        page.dataset.density = next.density || host.closest('[data-density]')?.dataset.density || 'default';
      }
      current = { ...next, context: 'document', capabilities: { ...next.capabilities } };
      registry = next.registry || context.registry;
      data = null;
      if (!registry || !['browser', 'webview', 'qtwebengine'].includes(current.host) ||
          current.denied || !['operator', 'viewer'].includes(current.role)) {
        return status(page, 'Library status', 'Access denied. Choose an authorized document.');
      }
      if (next.synthetic !== true || !next.library) {
        return status(page, 'Library status', 'No library preview is available. Open Drive to check saved recordings.');
      }
      data = structuredClone(next.library);
      const bar = line(page);
      add(bar, 'span', 'Synthetic data · Offline preview', 'ws-warning ws-status');
      filesPanel(add(page, 'section', '', 'lib-panel'));
    }

    update(context);
    return { update, destroy() {
      destroyed = true;
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, sessionInfo });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCLibrary = api;
})(globalThis);
