(function (root) {
  'use strict';

  const slug = 'capture-packets';
  const start = slug + '.start';
  const stop = slug + '.stop';
  const count = n => Number.isSafeInteger(n) && n >= 0 ? n : null;
  const name = s => typeof s === 'string' && s.trim() ? s : null;
  const reasons = new Map([
    ['exhausted', 'End of input'], ['byte_limit', 'Byte limit reached'],
    ['frame_limit', 'Packet limit reached']
  ]);

  function requestFor(inputs) {
    const limit = value => /^(0|[1-9]\d*)$/.test(value) ? count(Number(value)) : null;
    return { interface: inputs.interface, max_frames: limit(inputs.max_frames), max_bytes: limit(inputs.max_bytes) };
  }

  function parse(line) {
    const data = JSON.parse(line);
    if (typeof data?.interface !== 'string' || count(data.max_bytes) == null ||
        count(data.max_frames) == null || Object.keys(data).length !== 3) return null;
    return { interface: data.interface, max_frames: String(data.max_frames), max_bytes: String(data.max_bytes) };
  }

  function total(rows, field) {
    let sum = 0;
    for (const row of rows) {
      if (count(row[field]) == null) return null;
      sum += row[field];
    }
    return count(sum);
  }

  function recording(reply, runId, ids, request) {
    if (reply?.synthetic !== true || reply.runId !== runId || !Array.isArray(reply.sources) ||
        reply.sources.length !== ids.length || !['running', 'completed', 'failed', 'interrupted'].includes(reply.state)) {
      return null;
    }
    const sources = new Map(reply.sources.map(row => [row?.source_id, row]));
    if (ids.some(id => !sources.has(id))) return null;
    const rows = ids.map(source_id => {
      const row = sources.get(source_id);
      return { source_id, frames: count(row.frames), captured_bytes: count(row.captured_bytes),
        reported_loss: count(row.reported_loss), limit_loss: count(row.limit_loss) };
    });
    if (total(rows, 'frames') > request.max_frames || total(rows, 'captured_bytes') > request.max_bytes) return null;
    return { rows, state: reply.state, recording: name(reply.recording), file: name(reply.file),
      reason: reasons.get(reply.stop_reason) };
  }

  function stopResult(reply, runId) {
    const matches = reply?.synthetic === true && reply.runId === runId;
    const sent = matches && reply.sent === true;
    const confirmed = sent && reply.stop_confirmed === true;
    return { sent, confirmed, state: confirmed ? 'completed' : 'state unknown' };
  }

  function add(parent, tag, text, cls) {
    const element = parent.ownerDocument.createElement(tag);
    if (cls) element.className = cls;
    if (text != null) element.textContent = text;
    parent.append(element);
    return element;
  }

  function metrics(parent, entries) {
    const list = add(parent, 'dl');
    for (const [label, value, warn] of entries) {
      const pair = add(list, 'div');
      add(pair, 'dt', label);
      add(pair, 'dd', value ?? 'Unknown', warn || value == null ? 'ws-warning' : '');
    }
  }

  function controls(page, ctx, interfaces) {
    const { documentId, revision, registry } = ctx;
    const descriptor = registry.commands.find(item => item.id === start);
    const ids = interfaces.map(item => item.source_id);
    const selected = id => id === 'all' ? ids : [id];
    const lifetime = new AbortController();
    const signal = lifetime.signal;
    let result;

    function resolve(id, request) {
      if (signal.aborted) return null;
      const event = Object.freeze({ id, documentId, revision, request: Object.freeze(request),
        registryRevision: registry.revision });
      return registry.resolve(event, ctx).handler === id ? event : null;
    }

    function problem(request) {
      if (request.max_frames == null || request.max_bytes == null) return 'Use nonnegative whole numbers for both limits.';
      for (const id of selected(request.interface)) {
        const item = interfaces.find(source => source.source_id === id);
        if (!item) return 'Choose a listed interface.';
        if (item.owner !== null) return id + (name(item.owner) ? ' is in use by ' + item.owner : ' has no ownership report.');
      }
      return '';
    }

    async function submit(draft) {
      keepFocus();
      const request = requestFor(draft.inputs);
      const event = resolve(start, request);
      const runId = 'fixture-' + revision + '-' + draft.revision;
      const key = { documentId, revision: draft.revision, runId };
      result = null;
      if (!event || problem(request)) return bar.update({ ...key, state: 'failed' });
      bar.update({ ...key, state: 'accepted', acceptedAt: Date.now() });
      let reply;
      try {
        reply = await ctx.simulate(event, signal, runId);
      } catch {
        reply = null;
      }
      if (signal.aborted || bar.job?.runId !== runId || bar.job.state !== 'accepted') return;
      result = recording(reply, runId, selected(request.interface), request);
      if (!result) return bar.update({ ...key, state: 'state unknown' });
      if (Array.isArray(reply.output)) {
        for (const frame of reply.output) bar.append({ ...frame, ...key });
      }
      bar.update({ ...key, state: result.state, rows: result.rows, files: result.file ? [result.file] : [],
        startedAt: reply.startedAt, exit: reply.exit ?? null });
    }

    async function cancel({ revision, runId }) {
      keepFocus();
      const event = resolve(stop, { runId });
      const reply = event && await ctx.simulate(event, signal, runId);
      if (!signal.aborted) bar.update({ documentId, revision, runId, ...stopResult(reply, runId) });
    }

    const tools = add(page, 'div');
    function keepFocus() {
      if (tools.contains(page.ownerDocument.activeElement)) tools.querySelector('.rb-command input').focus();
    }

    const bar = root.CCRunBar.mount(tools, {
      documentId, revision, copy: ctx.copy, save: ctx.save,
      descriptor: { ...descriptor, fields: [
        { id: 'interface', label: 'Interface', options: ['all', ...ids], required: true },
        { id: 'max_frames', label: 'Packet limit', required: true },
        { id: 'max_bytes', label: 'Byte limit', required: true }
      ] },
      inputs: { interface: 'all', max_frames: ctx.fixture.max_frames, max_bytes: ctx.fixture.max_bytes },
      adapter: {
        format: inputs => JSON.stringify(requestFor(inputs)), parse, submit, cancel,
        validate: draft => {
          const request = requestFor(draft.inputs);
          return !problem(request) && Boolean(resolve(start, request));
        }
      }
    });
    const all = tools.querySelector('option');
    all.value = 'all';
    all.textContent = 'All interfaces';
    const summary = add(page, 'section', null, 'cp-summary');
    summary.setAttribute('aria-label', 'Recording details');
    const notice = add(summary, 'div', null, 'cp-line');
    notice.setAttribute('role', 'status');
    const details = add(summary, 'div');
    const sources = add(page, 'div', null, 'cp-sources');

    function render() {
      const job = bar.job;
      const scope = selected((job || bar.draft).inputs.interface);
      const report = job && result;
      const unknown = job?.state === 'state unknown';
      notice.replaceChildren();
      details.replaceChildren();
      sources.replaceChildren();
      if (!job) {
        const issue = problem(requestFor(bar.draft.inputs)) || bar.error;
        add(notice, 'strong', issue || 'Ready to record', issue ? 'ws-warning' : '');
        add(notice, 'span', 'F5 starts recording. Shift+F5 requests a stop.', 'ws-secondary');
      } else {
        const message = {
          running: 'Recording', accepted: 'Waiting for recording data', stopping: 'Stop requested',
          completed: job.confirmed ? 'Stop confirmed' : report?.reason || 'Completed',
          failed: 'Recording failed', interrupted: 'Recording interrupted',
          'state unknown': job.stopRequestedAt != null
            ? 'Stop unconfirmed. Recording may continue.' : 'Recording state unknown. Check the fixture.'
        };
        add(notice, 'strong', message[job.state] || job.state, unknown || job.state === 'failed' ? 'ws-warning' : '');
        if (unknown && job.sent) add(notice, 'span', 'Stop request sent');
        add(notice, 'span', 'Run ' + job.runId);
        add(notice, 'span', report?.recording || 'Recording unknown');
        add(notice, 'span', 'File · ' + (report?.file || 'Unknown'));
        if (report) {
          const dropped = total(report.rows, 'reported_loss');
          const limited = total(report.rows, 'limit_loss');
          metrics(details, [['Packets recorded', total(report.rows, 'frames')],
            ['Bytes recorded', total(report.rows, 'captured_bytes')],
            ['Packets dropped', dropped, dropped > 0], ['Excluded by limit', limited, limited > 0]]);
        }
      }
      for (const item of interfaces) {
        const section = add(sources, 'section');
        const heading = add(section, 'h3', item.source_id);
        const included = scope.includes(item.source_id);
        const row = report?.rows.find(source => source.source_id === item.source_id);
        const status = !included ? 'Outside scope' : !job ? 'Selected' :
          unknown ? 'State unknown' : job.state === 'running' ? 'Recording' : job.state;
        add(heading, 'span', status, included && unknown ? 'ws-warning' : 'ws-secondary');
        if (row) metrics(section, [['Packets', row.frames], ['Bytes', row.captured_bytes],
          ['Reported drops', row.reported_loss, row.reported_loss > 0],
          ['Limit loss', row.limit_loss, row.limit_loss > 0]]);
        else add(section, 'p', item.owner === null ? 'No recording data.' :
          name(item.owner) ? 'In use by ' + item.owner : 'Owner unknown.', 'ws-secondary');
      }
    }

    const unsubscribe = bar.subscribe(change => { if (change !== 'output') render(); });
    render();
    return {
      invoke(id) {
        if (id === start) return bar.start();
        if (id === stop) return bar.stop();
        return false;
      },
      destroy() {
        lifetime.abort();
        unsubscribe();
        bar.destroy();
      }
    };
  }

  function mount(host, context) {
    const page = add(host, 'section', null, slug);
    page.setAttribute('aria-label', 'Capture / Packets');
    let revision = -1, active, destroyed = false;

    function update(next) {
      if (destroyed || next.documentId !== context.documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= revision) return;
      revision = next.revision;
      active?.destroy();
      active = null;
      page.replaceChildren();
      const ctx = { ...next, context: slug };
      const { fixture, registry } = ctx;
      const warn = text => add(page, 'p', text, 'cp-line ws-warning');
      if (ctx.denied || !['operator', 'viewer'].includes(ctx.role)) return warn('Access denied. Check your role.');
      if (ctx.connected === false) return warn('Stale snapshot. Reconnect to check the recording state.');
      if (ctx.loading) return warn('Loading capture interfaces…');
      if (fixture?.synthetic !== true || ctx.capabilities?.fixture !== true) {
        return warn('Capture unavailable. Load a synthetic capture fixture.');
      }
      warn('Synthetic fixture · No live capture or file writes');
      if (ctx.role === 'viewer' || ctx.readOnly || ctx.document?.readOnly || ctx.document?.file || ctx.refs?.file) {
        return warn('Read only. Open a capture document as an operator to record.');
      }
      const blocked = registry?.reason(start, ctx) || registry?.reason(stop, ctx);
      if (blocked) return warn(blocked);
      if (!registry || typeof ctx.simulate !== 'function') return warn('Capture unavailable. Load the fixture reader.');
      const interfaces = fixture.interfaces;
      if (!Array.isArray(interfaces) || !interfaces.length) return warn('No interfaces. Load a fixture with capture inputs.');
      const ids = interfaces.map(item => name(item?.source_id));
      if (ids.includes(null) || ids.includes('all') || new Set(ids).size !== ids.length) {
        return warn('Invalid interface list. Check the fixture.');
      }
      active = controls(page, ctx, interfaces);
    }

    update(context);
    return { update, invoke: id => active?.invoke(id) ?? false, destroy() {
      destroyed = true;
      active?.destroy();
      active = null;
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, recording, stopResult, requestFor });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCCapturePackets = api;
})(globalThis);
