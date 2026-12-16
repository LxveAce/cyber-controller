(function (root) {
  'use strict';

  const active = job => ['starting', 'running', 'stopping'].includes(job.state);
  const finished = job => ['ended', 'failed'].includes(job.state);
  const count = value => Number.isSafeInteger(value) && value >= 0 ? value : 'Unknown';
  const time = seconds => Number.isFinite(seconds) && seconds >= 0 && seconds <= 8640000000000
    ? new Date(seconds * 1000).toISOString().slice(11, 19) : 'Unknown';
  const columns = [
    ['seq', 'Seq', 'integer'], ['time', 'Time', 'string', 'UTC'],
    ['frequency_hz', 'Frequency', 'integer', 'Hz'], ['model', 'Model', 'string'],
    ['device_id', 'ID', 'string'], ['rssi_db', 'RSSI', 'number', 'dB'],
    ['snr_db', 'SNR', 'number', 'dB'], ['fields', 'Fields', 'string']
  ].map(([id, label, type, unit]) => ({ id, label, type, unit, cardinality: 'one', nullable: id !== 'seq' }));

  function readStream(job, stream) {
    if (!Array.isArray(stream?.rows)) return { problem: 'No record stream. Load a fixture with records.' };
    const seen = new Set();
    const rows = [];
    let unknown = 0;
    for (const row of stream.rows) {
      if (row?.job_id !== job.id || count(row.seq) === 'Unknown' || seen.has(row.seq)) {
        return { problem: 'Invalid record stream. Check the job and sequence numbers.' };
      }
      seen.add(row.seq);
      const known = typeof row.model === 'string' && row.model.trim() && !/^unknown( frame)?$/i.test(row.model.trim());
      if (!known) unknown++;
      rows.push({ ...row, time: time(row.time_utc), model: known ? row.model : 'Unknown frame',
        device_id: row.device_id || null, fields: JSON.stringify(row.fields ?? undefined) });
    }
    return { rows, unknown };
  }

  function exportText(rows, format) {
    if (format === 'jsonl') return rows.map(row => JSON.stringify(row) + '\n').join('');
    if (format !== 'csv') throw new TypeError('Choose CSV or JSONL.');
    const keys = ['seq', 'job_id', 'time_utc', 'frequency_hz', 'rssi_db', 'snr_db', 'model', 'device_id', 'fields'];
    function cell(value) {
      if (typeof value === 'number') return String(value);
      let text = typeof value === 'object' && value ? JSON.stringify(value) : String(value ?? '');
      if (/^\s*[=+@-]/.test(text)) text = "'" + text;
      return '"' + text.replaceAll('"', '""') + '"';
    }
    return keys.join(',') + '\r\n' + rows.map(row => keys.map(k => cell(row[k])).join(',') + '\r\n').join('');
  }

  function requestFor(inputs, spec) {
    const { receiver_id, decoder, frequency_hz, gain_db } = inputs;
    const hz = spec?.options?.frequency_hz;
    const db = spec?.options?.gain_db;
    const frequency = Number(frequency_hz);
    const gain = gain_db === '' || gain_db === 'auto' ? 'auto' : Number(gain_db);
    if (!receiver_id || !decoder || decoder !== spec?.name || !hz || !db ||
        !/^\d+$/.test(frequency_hz) || !Number.isSafeInteger(frequency) ||
        !(frequency >= hz.min && frequency <= hz.max) ||
        (gain !== 'auto' && (!/^\d+(\.\d+)?$/.test(gain_db) || !(gain >= db.min && gain <= db.max)))) return null;
    return { receiver_id, decoder, options: { frequency_hz: frequency, gain_db: gain } };
  }

  function parseRequest(line) {
    const data = JSON.parse(line);
    if (!data || Object.keys(data).length !== 3 || !data.options || Object.keys(data.options).length !== 2) return null;
    const { frequency_hz, gain_db } = data.options;
    if (!Number.isSafeInteger(frequency_hz) || (gain_db !== 'auto' && !Number.isFinite(gain_db))) return null;
    return { receiver_id: data.receiver_id, decoder: data.decoder,
      frequency_hz: String(frequency_hz), gain_db: gain_db === 'auto' ? '' : String(gain_db) };
  }

  function add(parent, tag, text, cls) {
    const node = parent.ownerDocument.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function button(parent, label, action, reason) {
    const node = add(parent, 'button', label);
    node.type = 'button';
    node.onclick = action;
    if (reason) {
      node.disabled = true;
      node.title = reason;
      node.setAttribute('aria-description', reason);
    }
    return node;
  }

  function records(panel, ctx, job, stream) {
    const { rows, problem, unknown } = readStream(job, stream);
    const heading = add(panel, 'div', null, 'dc-line');
    add(heading, 'h2', 'Records · ' + job.id);
    add(heading, 'span', 'Shown ' + count(rows?.length) + ' · Records ' + count(job.records) +
      ' · Dropped ' + count(job.dropped) + ' · Unknown frames ' + count(unknown), 'ws-data');
    if (!rows?.length) {
      add(panel, 'p', problem || 'No records yet. Choose another job.', 'dc-note ws-warning');
      ctx.emit?.({ type: 'status', documentId: ctx.documentId, revision: ctx.revision,
        status: problem ? 'unavailable' : 'noRows', matched: rows?.length, total: job.records,
        selected: 0, dropped: job.dropped });
      return;
    }
    const host = add(panel, 'div', null, 'dc-grid');
    const detail = add(panel, 'p', '', 'dc-note ws-data');
    const indexed = new Map(rows.map(row => [row.seq, row]));
    return root.CCGrid.mount(host, {
      documentId: ctx.documentId, revision: ctx.revision, label: 'Decoder records',
      table: 'sdr.records', schemaVersion: 1, rowKey: 'seq', fields: columns,
      density: ctx.density, sort: [{ id: 'seq', direction: 'desc' }],
      post(path, query) {
        if (path !== '/api/work/query' || query.expression) return { status: 'unavailable' };
        const [{ id, direction }] = query.sort;
        const ordered = [...rows].sort((a, b) => {
          const x = a[id] ?? '', y = b[id] ?? '';
          return (direction === 'asc' ? 1 : -1) * (x < y ? -1 : x > y ? 1 : 0);
        });
        const end = query.cursor + query.limit;
        return { valid: true, revision: query.revision, requestRevision: query.requestRevision,
          page: ordered.slice(query.cursor, end), matched: rows.length, total: rows.length,
          nextCursor: end < rows.length ? end : null };
      },
      emit(event) {
        if (event.type === 'select') {
          const row = event.keys.length === 1 && !event.hidden && indexed.get(event.keys[0]);
          detail.textContent = row ? [row.model, row.fields || 'Fields unknown'].join(' · ') : '';
        }
        if (event.type === 'copy' || event.type === 'export') {
          if (event.type === 'copy' && ctx.copy) ctx.copy(event.text);
          else detail.textContent = event.text;
        }
        if (event.expression) detail.textContent = 'Filter preview only · ' + event.expression;
        ctx.emit?.(event.type === 'status' ? { ...event, dropped: job.dropped, total: job.records } : event);
      }
    });
  }

  function review(page, ctx, job, opener, confirm) {
    const dialog = add(page, 'dialog');
    const title = 'Delete ' + job.decoder + ' job ' + job.id + '?';
    dialog.setAttribute('aria-label', title);
    add(dialog, 'h2', title, 'ws-danger');
    add(dialog, 'p', 'ERASES · This would delete the job and its saved records. This preview keeps all data.');
    add(dialog, 'p', 'Receiver ' + job.receiver_id + ' · Records ' + count(job.records) + ' · Revision ' + ctx.revision);
    const actions = add(dialog, 'div', null, 'dc-actions');
    const cancel = button(actions, 'Cancel', () => dialog.close());
    const emergency = page.ownerDocument.getElementById('stop-all');
    button(actions, 'STOP ALL', () => {
      dialog.close();
      if (ctx.stopAll) ctx.stopAll();
      else emergency.click();
    }, !ctx.stopAll && !emergency && 'Stop controls unavailable in this preview.');
    button(actions, 'Delete · ERASES', () => {
      dialog.close();
      confirm();
    }).className = 'ws-danger';
    dialog.onclose = () => {
      if (dialog.isConnected) opener.focus();
      dialog.remove();
    };
    dialog.showModal();
    cancel.focus();
  }

  function render(page, ctx, current) {
    const { registry, fixture, documentId, revision } = ctx;
    function reason(action) {
      return registry.reason('decoders.' + action, ctx);
    }
    function resolve(action, request) {
      if (!current() || reason(action)) return null;
      const id = 'decoders.' + action;
      const event = { id, documentId, revision, registryRevision: registry.revision, request };
      return registry.resolve(event, ctx).handler === id ? event : null;
    }

    const sdr = fixture?.sdr;
    if (ctx.denied || !['operator', 'viewer'].includes(ctx.role)) {
      add(page, 'p', 'Access denied. Check your permissions.', 'dc-note ws-warning');
      return;
    }
    if (fixture?.synthetic !== true || !sdr || ctx.capabilities?.fixture !== true || !registry) {
      add(page, 'p', 'Decoders unavailable. Load a synthetic fixture.', 'dc-note ws-warning');
      return;
    }
    if (reason('records')) {
      add(page, 'p', reason('records'), 'dc-note ws-warning');
      return;
    }

    const { state = {} } = sdr;
    const readOnly = ctx.role === 'viewer' || ctx.readOnly || ctx.document?.readOnly || ctx.document?.file || ctx.refs?.file;
    const stale = ctx.connected === false;
    const jobs = new Map((sdr.jobs?.rows || []).map(job => [job.id, job]));
    const streams = new Map(Object.entries(sdr.records || {}));
    const receivers = (sdr.receivers?.rows || []).filter(r => r.kind === 'rtlsdr' && r.id);
    const specs = (sdr.decoders?.rows || []).filter(d => d.name && d.options?.frequency_hz && d.options.gain_db);
    const banner = add(page, 'div', null, 'dc-line');
    add(banner, 'strong', 'Synthetic fixture · No live reception', 'ws-warning');
    if (readOnly) add(banner, 'span', 'Read only');
    if (stale) add(banner, 'span', 'Stale snapshot. Reconnect to refresh.', 'ws-warning');
    const tools = add(page, 'div');
    const heading = add(page, 'div', null, 'dc-line');
    add(heading, 'h2', 'Decoder jobs');
    const notice = add(heading, 'span', '', 'ws-warning');
    notice.setAttribute('role', 'status');
    const list = add(page, 'ul', null, 'dc-jobs');
    const panel = add(page, 'section');
    panel.setAttribute('aria-label', 'Records');
    let bar, grid, selected, stamp, unsubscribe;

    function owner(id) {
      const reported = Object.hasOwn(state.owners || {}, id) ? state.owners[id] : receivers.find(r => r.id === id)?.owner;
      return reported || state.operations?.find(op => op.receiver_id === id)?.id ||
        Array.from(jobs.values()).find(job => job.receiver_id === id && active(job))?.id ||
        reported;
    }

    function select(id) {
      if (!jobs.has(id) || !resolve('records', { job_id: id })) return;
      selected = id;
      grid?.destroy();
      panel.replaceChildren();
      grid = records(panel, ctx, jobs.get(id), streams.get(id));
      for (const node of list.querySelectorAll('[aria-pressed]')) {
        node.setAttribute('aria-pressed', String(node.dataset.job === id));
      }
    }

    function exportJob(job, format) {
      if (!resolve('export', { job_id: job.id, format })) return;
      const text = exportText(streams.get(job.id).rows, format);
      const link = add(notice, 'a', 'Save ' + format.toUpperCase());
      link.download = 'synthetic-records.' + format;
      link.href = 'data:text/plain;charset=utf-8,' + encodeURIComponent(text);
      link.click();
      link.remove();
      notice.textContent = 'Requested ' + format.toUpperCase() + ' export · ' + job.id;
    }

    function canDelete(job) {
      return current() && !readOnly && !stale && !reason('delete') && state.can_delete === true &&
        finished(job) && jobs.get(job.id) === job && !!job.decoder && !!job.receiver_id &&
        owner(job.receiver_id) !== job.id;
    }

    function showJobs() {
      list.replaceChildren();
      if (!jobs.size) add(list, 'li', sdr.jobs?.rows ? 'No decoder jobs yet.' : 'Jobs unavailable. Check the fixture.', 'dc-note');
      for (const job of jobs.values()) {
        const item = add(list, 'li', null, 'dc-job');
        const identity = add(item, 'div');
        add(identity, 'strong', job.program || job.decoder);
        add(identity, 'span', ' · ' + job.id, 'ws-secondary');
        add(identity, 'div', job.receiver_id + ' · Started ' + time(job.started_at) + ' UTC', 'ws-data');
        const status = add(item, 'div');
        add(status, 'span', [job.state || 'State unknown', job.end_words].filter(Boolean).join(' · '),
          job.state === 'failed' ? 'ws-danger' : '');
        add(status, 'div', 'Records ' + count(job.records) + ' · Dropped ' + count(job.dropped), 'ws-data');
        const actions = add(item, 'div', null, 'dc-actions');
        const pick = button(actions, 'Records', () => select(job.id));
        pick.dataset.job = job.id;
        pick.setAttribute('aria-pressed', String(selected === job.id));
        if (!readOnly && active(job)) {
          button(actions, 'Stop decoder', () => job.id === bar?.job?.runId ? bar.stop() : stop(job),
            reason('stop') || (job.state === 'stopping' && 'Waiting for a stop report.') ||
            (stale && 'Reconnect first.') || (!ctx.simulate && 'Fixture controls unavailable.'));
        }
        const stream = readStream(job, streams.get(job.id));
        const blocked = reason('export') || stream.problem ||
          (stream.rows.length !== job.records && 'Load all records before exporting.');
        for (const format of ['csv', 'jsonl']) {
          button(actions, format.toUpperCase(), () => exportJob(job, format), blocked);
        }
        if (canDelete(job)) {
          const remove = button(actions, 'Delete · ERASES', () => {
            const request = { job_id: job.id };
            if (!resolve('delete', request)) return;
            review(page, ctx, job, remove, () => {
              if (canDelete(job) && resolve('delete', request)) {
                notice.textContent = 'Delete preview · ' + job.id + ' and its saved records kept.';
              }
            });
          });
          remove.className = 'ws-danger';
        }
      }
    }

    function stop(job) {
      const event = resolve('stop', { job_id: job.id });
      let reply;
      try {
        reply = event && ctx.simulate(event);
      } catch {
        notice.textContent = 'Stop failed. Check the fixture.';
        return 'state unknown';
      }
      const next = reply?.job;
      if (reply?.synthetic !== true || next?.id !== job.id || next.receiver_id !== job.receiver_id ||
          next.decoder !== job.decoder || !(finished(next) || next.state === 'stopping')) {
        notice.textContent = 'Stop unconfirmed. Check the fixture.';
        return 'state unknown';
      }
      jobs.set(job.id, next);
      showJobs();
      if (selected === job.id) select(job.id);
      return next.state === 'ended' ? 'interrupted' : next.state;
    }

    function mountBar() {
      const command = registry.commands.find(c => c.id === 'decoders.start');
      const blocked = reason('start') || reason('stop') || (state.local !== true && 'Start at this computer only.') ||
        (state.available !== true && 'Decoder service unavailable.') || (!receivers.length && 'No RTL-SDR receiver. Choose a saved job.') ||
        (!specs.length && 'No decoders available.') || (!ctx.simulate && 'Fixture controls unavailable.');
      if (blocked) return add(tools, 'p', blocked, 'dc-note ws-warning');
      const target = inputs => requestFor(inputs, specs.find(d => d.name === inputs.decoder));
      function problem(inputs) {
        if (!receivers.some(r => r.id === inputs.receiver_id)) return 'Choose a receiver.';
        const busy = owner(inputs.receiver_id);
        if (busy !== null) return busy ? 'Receiver in use by ' + busy : 'Receiver owner unknown.';
        if (!target(inputs)) return 'Check frequency and gain against the decoder limits.';
        return '';
      }
      function submit(draft) {
        const request = target(draft.inputs);
        const event = resolve('start', { receiver_id: request.receiver_id, decoder: request.decoder,
          frequency_hz: request.options.frequency_hz, gain_db: String(request.options.gain_db) });
        stamp = { documentId, revision: draft.revision };
        const reply = event && ctx.simulate(event);
        const job = reply?.job;
        if (reply?.synthetic !== true || !job?.id || jobs.has(job.id) || job.receiver_id !== request.receiver_id ||
            job.decoder !== request.decoder || job.options?.frequency_hz !== request.options.frequency_hz ||
            job.options.gain_db !== request.options.gain_db || !(active(job) || finished(job))) {
          notice.textContent = 'No matching synthetic result. Check the request.';
          return bar.update({ ...stamp, state: 'failed' });
        }
        stamp.runId = job.id;
        jobs.set(job.id, job);
        streams.set(job.id, reply.stream);
        for (const frame of reply.frames || []) bar.append({ ...frame, ...stamp });
        notice.textContent = bar.stream.length ? '' : 'Raw stream unavailable · ' + job.id;
        showJobs();
        select(job.id);
        const phases = { ended: 'completed', starting: 'accepted' };
        bar.update({ ...stamp, state: phases[job.state] || job.state });
      }

      bar = root.CCRunBar.mount(tools, {
        documentId, revision, copy: ctx.copy, save: ctx.save, stopAll: ctx.stopAll,
        descriptor: { ...command, fields: [
          { id: 'receiver_id', label: 'Receiver', required: true, options: ['', ...receivers.map(r => r.id)] },
          { id: 'decoder', label: 'Decoder', required: true, options: specs.map(d => d.name) },
          { id: 'frequency_hz', label: 'Frequency (Hz)', required: true },
          { id: 'gain_db', label: 'Gain (dB)' }
        ] },
        inputs: { receiver_id: fixture.receiver_id || '', decoder: specs[0].name,
          frequency_hz: specs[0].options.frequency_hz.default },
        adapter: {
          format: inputs => JSON.stringify(target(inputs) || undefined) || '',
          parse: parseRequest, validate: draft => current() && !problem(draft.inputs), submit,
          cancel() {
            const job = jobs.get(stamp.runId);
            bar.update({ ...stamp, state: job ? stop(job) : 'state unknown' });
          }
        }
      });
      const form = tools.querySelector('.rb-form');
      const picker = form.querySelector('select');
      for (const option of picker.options) option.value = option.textContent;
      picker.options[0].textContent = 'Choose a receiver';
      receivers.forEach((r, i) => { picker.options[i + 1].textContent = r.label || r.id; });
      const [hz, gain] = form.querySelectorAll('input');
      hz.inputMode = 'numeric';
      gain.inputMode = 'decimal';
      gain.placeholder = 'Auto';
      const start = button(form, command.label, bar.start);
      const note = tools.querySelector('.rb-message');
      function refresh() {
        const why = bar.job ? 'Load a new draft to edit.' : problem(bar.draft.inputs) || bar.error;
        start.disabled = Boolean(why);
        start.title = why;
        start.setAttribute('aria-description', why);
        if (!bar.job) note.textContent = why;
      }
      unsubscribe = bar.subscribe(refresh);
      refresh();
    }

    if (!readOnly && !stale) mountBar();
    showJobs();
    select(jobs.has(fixture.job_id) ? fixture.job_id : jobs.keys().next().value);
    return () => {
      unsubscribe?.();
      bar?.destroy();
      grid?.destroy();
      page.querySelector('dialog[open]')?.close();
    };
  }

  function mount(host, context) {
    const page = add(host, 'section', null, 'decoders');
    page.setAttribute('aria-label', 'Capture / Decoders');
    let snapshot, dispose, closed = false;
    function update(next) {
      if (closed || next.documentId !== context.documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= (snapshot?.revision ?? -1)) return;
      dispose?.();
      page.replaceChildren();
      const ctx = snapshot = { ...snapshot, ...next, fixture: next.fixture, context: 'document' };
      dispose = render(page, ctx, () => !closed && ctx === snapshot);
    }
    update(context);
    return { update, destroy() {
      closed = true;
      dispose?.();
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, readStream, requestFor, parseRequest, exportText });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCDecoders = api;
})(globalThis);
