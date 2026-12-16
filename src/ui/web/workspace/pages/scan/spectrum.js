(function (root) {
  'use strict';

  const limit = 24;
  const mhz = hz => Number((hz / 1e6).toFixed(6)) + ' MHz';
  const reading = bin => mhz(bin.freq_hz) + ' · ' + bin.power_db.toFixed(1) + ' dB';
  const time = seconds => seconds == null ? 'Time unknown' :
    new Date(seconds * 1000).toISOString().slice(11, 19) + ' UTC';

  function validBand(band) {
    const { low_hz, high_hz } = band || {};
    return Number.isSafeInteger(low_hz) && Number.isSafeInteger(high_hz) &&
      low_hz > 0 && high_hz > low_hz && high_hz - low_hz <= 40000000;
  }

  function requestFor(receiver_id, band) {
    if (!receiver_id || !validBand(band)) return null;
    const { low_hz, high_hz } = band;
    const span = high_hz - low_hz;
    return { receiver_id, start_hz: low_hz, stop_hz: high_hz,
      bin_hz: Math.max(25000, Math.ceil(span / 200)), seconds: 8 };
  }

  function readSweep(result, request) {
    if (!result || !Array.isArray(result.rows) || !Array.isArray(result.peaks)) return null;
    const { start_hz, stop_hz, receiver_id, bin_hz, rows, state } = result;
    if (!receiver_id || !result.id || !Number.isSafeInteger(bin_hz) || bin_hz < 1 ||
        !validBand({ low_hz: start_hz, high_hz: stop_hz }) ||
        (request && (receiver_id !== request.receiver_id || start_hz !== request.start_hz ||
          stop_hz !== request.stop_hz || bin_hz !== request.bin_hz))) return null;
    const span = stop_hz - start_hz;
    const bins = [];
    const byFrequency = new Map();
    for (const row of rows) {
      if (!Array.isArray(row?.[1]) || !Number.isFinite(row[0]) ||
          row[0] < 0 || row[0] > 8640000000000) return null;
      for (const bin of row[1]) {
        const { freq_hz, width_hz, power_db } = bin || {};
        if (!Number.isSafeInteger(freq_hz) || freq_hz < start_hz || freq_hz > stop_hz ||
            !Number.isSafeInteger(width_hz) || width_hz <= 0 || !Number.isFinite(power_db)) continue;
        const offset = freq_hz - start_hz;
        const cell = { freq_hz, width_hz, power_db,
          left: Math.max(0, (offset - width_hz / 2) / span),
          right: Math.min(1, (offset + width_hz / 2) / span) };
        bins.push(cell);
        if (!byFrequency.has(freq_hz) || byFrequency.get(freq_hz).power_db < power_db) {
          byFrequency.set(freq_hz, cell);
        }
      }
    }
    const peaks = result.peaks.filter(peak => {
      const cell = byFrequency.get(peak?.freq_hz);
      return cell && cell.power_db === peak.power_db && cell.width_hz === peak.width_hz;
    }).slice(0, 8);
    const problem = !bins.length ? result.empty_reason || 'No measurement. Check the fixture.'
      : state !== 'ended' ? 'Incomplete sweep. ' + (result.empty_reason || state || 'State unknown.')
      : !peaks.length ? 'Strongest bin unknown.' : '';
    return { bins, peaks, problem, time: time(rows[0]?.[0]), range: mhz(start_hz) + ' to ' + mhz(stop_hz),
      start_hz, stop_hz, receiver: receiver_id, id: result.id };
  }

  function add(parent, tag, text, cls) {
    const node = parent.ownerDocument.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function button(parent, text, action) {
    const node = add(parent, 'button', text);
    node.type = 'button';
    node.onclick = action;
    return node;
  }

  function disable(node, reason) {
    node.disabled = !!reason;
    node.title = reason || '';
    if (reason) node.setAttribute('aria-description', reason);
    else node.removeAttribute('aria-description');
  }

  function plot(parent, sweep, strip = false) {
    const chart = add(parent, 'div', null, strip ? 'sp-strip' : 'sp-chart');
    chart.setAttribute('role', 'img');
    chart.setAttribute('aria-label', [sweep.range, sweep.time,
      sweep.problem || 'Peak ' + reading(sweep.peaks[0])].join(' · '));
    let floor = Infinity, top = -Infinity;
    for (const bin of sweep.bins) {
      floor = Math.min(floor, bin.power_db - 1);
      top = Math.max(top, bin.power_db);
    }
    for (const bin of sweep.bins) {
      const bar = add(chart, 'span');
      bar.title = reading(bin);
      bar.style.left = bin.left * 100 + '%';
      bar.style.width = (bin.right - bin.left) * 100 + '%';
      if (strip) bar.className = level(bin.power_db);
      else bar.style.height = (bin.power_db - floor) / (top - floor) * 100 + '%';
    }
  }

  function level(db) {
    return db >= -45 ? 'sp-high' : db >= -75 ? 'sp-mid' : 'sp-low';
  }

  function showSweep(parent, sweep, prefix) {
    parent.replaceChildren();
    if (!sweep) {
      add(parent, 'p', 'Sweep unavailable. Check the saved data.', 'ws-warning');
      return;
    }
    add(parent, 'h3', [prefix, sweep.id, sweep.time, sweep.receiver, sweep.range].join(' · '));
    if (sweep.problem) add(parent, 'p', sweep.problem, 'ws-warning');
    if (!sweep.bins.length) return;
    plot(parent, sweep);
    const axis = add(parent, 'div', null, 'sp-axis ws-data ws-secondary');
    add(axis, 'span', mhz(sweep.start_hz));
    add(axis, 'span', mhz(sweep.stop_hz));
    add(parent, 'h3', 'Strongest bins');
    const peaks = add(parent, 'div', null, 'sp-peaks ws-data');
    for (const bin of sweep.peaks) add(peaks, 'span', reading(bin));
  }

  function library(parent, saved, resolve) {
    const panel = add(parent, 'section', null, 'sp-library');
    add(panel, 'h2', 'Saved sweeps');
    if (!saved.length) {
      add(panel, 'p', 'No saved sweeps. Load a fixture with saved readings.');
      return;
    }
    const tools = add(panel, 'div', null, 'sp-line');
    const label = add(tools, 'label', 'Time and receiver');
    const picker = add(label, 'select');
    for (const item of saved) {
      const sweep = readSweep(item);
      const title = sweep ? [sweep.time, sweep.receiver, sweep.range, item.state, item.id].join(' · ')
        : 'Unreadable sweep';
      add(picker, 'option', title).value = item.id;
    }
    const delta = add(panel, 'p', 'Open two sweeps to compare peaks. Power is relative to each receiver.');
    delta.setAttribute('role', 'status');
    const slots = new Map();
    function open(slot = 'A') {
      const target = slots.get(slot);
      const id = picker.value;
      if (!target || !resolve('open', { id })) return;
      const sweep = readSweep(saved.find(item => item.id === id));
      target.peak = sweep && !sweep.problem ? sweep.peaks[0] : null;
      showSweep(target.node, sweep, slot);
      const [a, b] = Array.from(slots.values(), entry => entry.peak);
      delta.textContent = a && b ? 'B minus A · ' + (b.freq_hz - a.freq_hz) + ' Hz · ' +
        (b.power_db - a.power_db).toFixed(1) + ' dB relative to each receiver.'
        : 'Open two complete sweeps to compare peaks. Power is relative to each receiver.';
    }
    for (const slot of ['A', 'B']) {
      button(tools, 'Open ' + slot, () => open(slot));
      slots.set(slot, { node: add(panel, 'div', null, 'sp-slot') });
    }
    return open;
  }

  function heatmap(parent) {
    add(parent, 'h2', 'Local signal heatmap');
    add(parent, 'p', 'Choose a spot for the next peak in dB. Select it again to pause mapping.');
    const grid = add(parent, 'div', null, 'sp-map');
    const detail = add(parent, 'p', '', 'ws-data');
    detail.setAttribute('role', 'status');
    const cells = [];
    let selected;

    function refresh() {
      for (const cell of cells) {
        const { node, name, peak } = cell;
        node.setAttribute('aria-pressed', String(selected === cell));
        node.className = peak ? level(peak.power_db) : '';
        node.replaceChildren();
        add(node, 'span', name);
        add(node, 'span', peak ? peak.power_db.toFixed(1) : '—', 'ws-data');
      }
      detail.textContent = !selected ? 'No spot selected.' : selected.name + ' · ' +
        (selected.peak ? selected.time + ' · ' + reading(selected.peak) : 'No reading yet.');
    }

    for (let index = 0; index < 25; index++) {
      const name = 'ABCDE'[Math.floor(index / 5)] + (index % 5 + 1);
      const node = button(grid, '', () => {
        selected = selected === cell ? null : cell;
        refresh();
      });
      const cell = { node, name };
      cells.push(cell);
      node.tabIndex = index ? -1 : 0;
      node.onfocus = () => {
        for (const other of cells) other.node.tabIndex = other === cell ? 0 : -1;
      };
      node.onkeydown = event => {
        const next = { ArrowLeft: index - 1, ArrowRight: index + 1, ArrowUp: index - 5,
          ArrowDown: index + 5, Home: 0, End: 24 }[event.key];
        if (next == null) return;
        event.preventDefault();
        cells[next]?.node.focus();
      };
    }
    refresh();
    return {
      get spot() { return selected; },
      record(spot, sweep) {
        if (!spot || sweep.problem) return;
        spot.peak = sweep.peaks[0];
        spot.time = sweep.time;
        refresh();
      },
      reset() {
        selected = null;
        for (const cell of cells) cell.peak = null;
        refresh();
      }
    };
  }

  function controls(page, ctx, resolve) {
    const { sdr } = ctx.fixture;
    const receivers = (sdr.receivers?.rows || []).filter(r => ['rtlsdr', 'hackrf'].includes(r.kind));
    const bands = (sdr.bands?.rows || []).filter(validBand);
    const command = action => ctx.registry.commands.find(item => item.id === 'spectrum.' + action);
    const reason = action => ctx.registry.reason('spectrum.' + action, ctx);
    add(page, 'h2', 'Receive-only sweep');
    const blocked = ctx.connected === false ? 'Stale snapshot. Reconnect to refresh.'
      : !receivers.length ? 'No receivers detected. Open a saved sweep.'
      : sdr.state?.local !== true ? 'Receiver controls are local only.'
      : !bands.length ? 'No usable bands. Open a saved sweep.'
      : !ctx.simulate || !['check', 'start', 'stop'].every(command) ? 'Fixture controls unavailable.' : '';
    if (blocked) {
      add(page, 'p', blocked, 'ws-warning');
      return;
    }

    const tools = add(page, 'div');
    const columns = add(page, 'div', null, 'sp-columns');
    const left = add(columns, 'div');
    const chart = add(left, 'div');
    add(left, 'h2', 'Live waterfall · Simulation');
    const range = add(left, 'p', '', 'ws-data');
    const progress = add(left, 'p', 'No sweeps yet.');
    progress.setAttribute('role', 'status');
    const lines = add(left, 'div', null, 'sp-lines');
    const legend = add(left, 'div', null, 'sp-line ws-secondary');
    add(legend, 'span', 'Below −75 dB', 'sp-low');
    add(legend, 'span', '−75 to below −45 dB', 'sp-mid');
    add(legend, 'span', '−45 dB and above', 'sp-high');
    add(left, 'p', 'Newest first. Relative power does not identify transmitters.', 'ws-secondary');
    const map = heatmap(add(columns, 'div'));

    let waterfall, check, previous;
    function target(inputs) {
      const receiver = receivers.find(r => r.id === inputs.receiver_id);
      const band = bands.find(b => b.key === inputs.band);
      return requestFor(receiver?.id, band);
    }

    function unavailable(request) {
      if (!request) return 'Choose a receiver and band.';
      const id = request.receiver_id;
      const owners = sdr.state.owners || {};
      const operation = sdr.state.operations?.find(op => op.receiver_id === id);
      const owner = operation?.id ||
        (Object.hasOwn(owners, id) ? owners[id] : receivers.find(r => r.id === id).owner);
      return owner === null ? '' : owner ? 'Receiver in use by ' + owner : 'Receiver owner unknown.';
    }

    function parse(line) {
      const data = JSON.parse(line);
      const match = bands.find(band => {
        const expected = requestFor(data.receiver_id, band);
        return expected && Object.keys(data).length === Object.keys(expected).length &&
          Object.keys(expected).every(key => data[key] === expected[key]);
      });
      return match && { receiver_id: data.receiver_id, band: match.key };
    }

    async function submit(draft) {
      const request = target(draft.inputs);
      const event = resolve('check', request);
      const stamp = { documentId: ctx.documentId, revision: draft.revision };
      if (!event) return bar.update({ ...stamp, state: 'failed' });
      const spot = map.spot;
      const pending = check = new AbortController();
      chart.replaceChildren();
      progress.textContent = 'Checking the synthetic sweep…';
      try {
        const reply = await ctx.simulate(event, pending.signal);
        if (pending.signal.aborted) return;
        const sweep = reply?.synthetic === true && readSweep(reply.result, request);
        if (!sweep) throw Error();
        stamp.runId = sweep.id;
        for (const frame of reply.frames || []) bar.append({ ...frame, ...stamp });
        showSweep(chart, sweep, 'Snapshot');
        map.record(spot, sweep);
        progress.textContent = sweep.problem || 'Synthetic sweep complete.';
        bar.update({ ...stamp, state: sweep.problem ? 'failed' : 'completed' });
      } catch {
        if (pending.signal.aborted) return;
        progress.textContent = 'Sweep failed. Check the fixture and try again.';
        bar.update({ ...stamp, state: 'failed' });
      }
    }

    const bar = root.CCRunBar.mount(tools, {
      documentId: ctx.documentId, revision: ctx.revision, copy: ctx.copy, save: ctx.save,
      descriptor: { ...command('check'), fields: [
        { id: 'receiver_id', label: 'Receiver', options: ['', ...receivers.map(r => r.id)], required: true },
        { id: 'band', label: 'Band', options: bands.map(b => b.key), required: true }
      ] },
      inputs: { receiver_id: ctx.fixture.receiver_id || '', band: bands[0].key },
      adapter: {
        format: inputs => JSON.stringify(target(inputs) || undefined) || '', parse,
        validate: draft => !waterfall && !reason('check') && !unavailable(target(draft.inputs)),
        submit,
        cancel(stamp) {
          check?.abort();
          progress.textContent = 'Fixture check stopped.';
          bar.update({ ...stamp, state: 'interrupted' });
        }
      }
    });
    const form = tools.querySelector('.rb-form');
    const [receiver, band] = form.querySelectorAll('select');
    for (const option of form.querySelectorAll('option')) option.value = option.textContent;
    receiver.options[0].textContent = 'Choose a receiver';
    receivers.forEach((r, i) => { receiver.options[i + 1].textContent = r.label || r.id; });
    bands.forEach((b, i) => { band.options[i].textContent = b.title || b.key; });
    const snapshot = button(form, command('check').label, () => invoke('check'));
    const toggle = button(form, '', () => invoke(waterfall ? 'stop' : 'start'));
    const note = add(form, 'span', '', 'ws-warning');

    function refresh() {
      const request = target(bar.draft.inputs);
      const key = JSON.stringify(request);
      if (key !== previous) {
        previous = key;
        waterfall?.abort();
        waterfall = null;
        chart.replaceChildren();
        lines.replaceChildren();
        map.reset();
        progress.textContent = 'No sweeps yet.';
        range.textContent = request ? mhz(request.start_hz) + ' to ' + mhz(request.stop_hz) +
          ' · ' + request.bin_hz + ' Hz bins' : '';
      }
      const why = unavailable(request) || (bar.phase === 'Custom' && 'Correct the request.') ||
        (bar.active && 'Wait for the current sweep.');
      const action = waterfall ? 'stop' : 'start';
      note.textContent = why || reason('check') || reason(action) || '';
      disable(snapshot, reason('check') || why || (waterfall && 'Stop the waterfall first.'));
      toggle.textContent = command(action).label;
      disable(toggle, reason(action) || (!waterfall && (why || reason('stop'))));
    }

    function end(message) {
      waterfall?.abort();
      waterfall = null;
      progress.textContent = message;
      refresh();
    }

    async function start() {
      const request = target(bar.draft.inputs);
      const event = resolve('start', request);
      if (!event) return;
      const run = waterfall = new AbortController();
      lines.replaceChildren();
      progress.textContent = 'Waiting for the first fixture sweep…';
      refresh();
      let count = 0;
      try {
        const reply = await ctx.simulate(event, run.signal);
        if (run.signal.aborted) return;
        if (reply?.synthetic !== true) throw Error();
        for await (const result of reply.sweeps) {
          if (run.signal.aborted) return;
          const sweep = readSweep(result, request);
          if (!sweep || sweep.problem) return end(sweep?.problem || 'Incomplete sweep. Waterfall stopped.');
          map.record(map.spot, sweep);
          const line = add(lines, 'div', null, 'sp-line ws-data');
          add(line, 'span', sweep.time);
          plot(line, sweep, true);
          add(line, 'span', reading(sweep.peaks[0]));
          lines.prepend(line);
          progress.textContent = ++count + ' of ' + limit + ' sweeps complete.';
          if (count === limit) return end(progress.textContent);
        }
        if (!run.signal.aborted) end('Fixture ended. Sweeps complete · ' + count);
      } catch {
        if (!run.signal.aborted) end('Waterfall failed. Check the fixture.');
      }
    }

    function invoke(action) {
      refresh();
      if (action === 'check' && !snapshot.disabled) {
        if (bar.job) bar.reload(0);
        return bar.start();
      }
      if (toggle.disabled) return;
      if (action === 'start' && !waterfall) return start();
      if (action === 'stop' && waterfall && resolve('stop', {})) end('Waterfall stopped.');
    }

    function hidden() {
      if (page.ownerDocument.hidden && waterfall) end('Waterfall stopped.');
    }
    page.ownerDocument.addEventListener('visibilitychange', hidden);
    const unsubscribe = bar.subscribe(refresh);
    refresh();
    return { invoke, destroy() {
      page.ownerDocument.removeEventListener('visibilitychange', hidden);
      check?.abort();
      waterfall?.abort();
      unsubscribe();
      bar.destroy();
    } };
  }

  function mount(host, context) {
    const page = add(host, 'section', null, 'spectrum');
    page.setAttribute('aria-label', 'Scan / Spectrum');
    let current = { ...context, revision: context.revision - 1 };
    let run, open, destroyed = false;

    function update(next) {
      if (destroyed || next.documentId !== context.documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      run?.destroy();
      run = open = null;
      page.replaceChildren();
      const ctx = current = { ...current, ...next, fixture: next.fixture, context: 'document' };
      const { registry, revision, documentId, fixture } = ctx;
      if (ctx.denied || !['operator', 'viewer'].includes(ctx.role)) {
        add(page, 'p', 'Access denied. Check your permissions.', 'ws-warning');
        return;
      }
      if (fixture?.synthetic !== true || !fixture.sdr || !ctx.capabilities?.fixture) {
        add(page, 'p', 'Spectrum unavailable. Load a synthetic fixture.');
        return;
      }
      const blocked = registry.reason('spectrum.open', ctx);
      if (blocked) {
        add(page, 'p', blocked, 'ws-warning');
        return;
      }
      function resolve(action, request) {
        const id = 'spectrum.' + action;
        if (destroyed || current !== ctx || registry.reason(id, ctx)) return null;
        const event = Object.freeze({ id, documentId, revision, registryRevision: registry.revision,
          request: Object.freeze(request) });
        return registry.resolve(event, ctx).handler === id ? event : null;
      }
      add(page, 'p', 'Synthetic fixture · No live measurements' +
        (ctx.role === 'viewer' ? ' · Read only' : ''), 'sp-banner ws-warning');
      if (ctx.role === 'operator' && !ctx.document?.file && !ctx.refs?.file) {
        run = controls(page, ctx, resolve);
      }
      open = library(page, fixture.sdr.saved || [], resolve);
    }

    update(context);
    return { update, invoke(action, slot) {
      if (destroyed) return;
      if (action === 'open') return open?.(slot);
      return run?.invoke(action);
    }, destroy() {
      destroyed = true;
      run?.destroy();
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, readSweep, requestFor });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCSpectrum = api;
})(globalThis);
