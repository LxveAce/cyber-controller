(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(require('../../kit/registry.js'), require('../../kit/grid.js'),
      require('../../kit/query.js'), require('../../kit/run-bar.js'));
  } else root.CCBle = factory(root.CCCommandRegistry, root.CCGrid, root.CCQuery, root.CCRunBar);
})(globalThis, function (commands, grids, query, runs) {
  'use strict';

  const modes = { disabled: 'Off', memory: 'Memory', persistent: 'Persistent disk' };
  const orders = {
    rssi: 'Strongest signal', age: 'Most recently seen', name: 'Name', hits: 'Most reports'
  };
  const labels = ['BLE Analyzer', 'BLE scan reports', 'BLE session history'];

  function createRegistry({ slug, ...manifest }) {
    if (slug !== 'ble') throw Error('Invalid BLE slug');
    return commands.createRegistry({ ...manifest, revision: 'ble-preview-1', disabled: {} }, {
      pages: [slug], contexts: [slug], roles: ['viewer', 'operator'], capabilities: ['fixture', 'local'],
      handlers: manifest.commands.map(item => item.id)
    });
  }

  const signal = value => Number.isFinite(value) ? value : null;
  const strength = value => signal(value) == null ? 'Unknown' : value + ' dBm';
  const count = n => n == null ? 'Unknown reports' : n + (n === 1 ? ' report' : ' reports');

  function age(now, time) {
    const stamp = typeof time === 'string' ? Date.parse(time) / 1000 : time;
    return Number.isFinite(now) && Number.isFinite(stamp) && stamp <= now ? Math.floor(now - stamp) : null;
  }

  function analyze(snapshot, after = -Infinity) {
    const rows = snapshot.rows.map(row => ({
      addr: row.addr, name: row.name || null, vendor: row.vendor || null,
      tracker: row.tracker == null ? null : row.tracker ? 'Yes' : 'No',
      hits: row.hits ?? null, rssi: signal(row.rssi), age: age(snapshot.now, row.last_seen)
    }));
    const fresh = rows.filter((row, i) => row.age !== null && snapshot.now - snapshot.rows[i].last_seen <= 30);
    const signals = fresh.map(row => row.rssi).filter(Number.isFinite);
    const stats = {
      Present: rows.some(r => r.age == null) ? 'Unknown' : fresh.length, Seen: rows.length,
      Trackers: rows.some(r => r.tracker == null) ? 'Unknown' : rows.filter(r => r.tracker === 'Yes').length,
      Named: rows.filter(r => r.name).length, Strongest: strength(signals.length ? Math.max(...signals) : null)
    };
    const samples = rows.map(row => ({ ...row, points: (snapshot.series?.[row.addr] || [])
      .filter(([t, v]) => Number.isFinite(t) && t > after && Number.isFinite(v) &&
        t >= snapshot.now - 60 && t <= snapshot.now) }));
    const newest = samples.reduce((last, row) => row.points.reduce((t, p) => Math.max(t, p[0]), last), after);
    const traces = samples.filter(row => row.points.length)
      .sort((a, b) => (b.rssi ?? -Infinity) - (a.rssi ?? -Infinity)).slice(0, 6);
    return { rows, stats, traces, newest };
  }

  function historyPage(page, previous) {
    if (!page || page.error || !page.status?.available) {
      const message = page?.status?.effective_mode === 'disabled' ? 'Session history is off.'
        : page?.error === 'denied' ? 'Access denied. Sign in again.'
        : page?.error === 'expired' ? 'History expired. Refresh from the oldest available report.'
        : 'History unavailable. Refresh to try again.';
      return { rows: [], message };
    }
    if (previous && previous.status.run_id !== page.status.run_id) {
      return { rows: [], message: 'Session changed. Refresh from the oldest available report.' };
    }
    const rows = [...(previous?.rows || []), ...page.rows];
    const trimmed = previous?.trimmed || rows.length > 256;
    const notices = [];
    if (trimmed) notices.push('Only the latest 256 loaded rows are shown. Earlier reports remain in history.');
    if (page.earliest_seq > 1) notices.push('Oldest retained report #' + page.earliest_seq + '.');
    const reasons = { invalid: 'malformed', queue_full: 'queue full', degraded_rejected: 'degraded',
      full_rejected: 'storage full', closing_rejected: 'session closing' };
    const rejected = Object.keys(reasons).filter(key => page.status.counters?.[key] > 0);
    if (rejected.length) notices.push('Reports refused (' + rejected.map(k => reasons[k]).join(', ') + ').');
    return { ...page, rows: rows.slice(-256), trimmed, message: notices.join(' ') };
  }

  function field(id, label, type = 'string', unit = '') {
    return { id, label, type, unit, cardinality: 'one', nullable: true };
  }
  const rssi = field('rssi', 'RSSI', 'number', 'dBm');
  const elapsed = field('age', 'Age', 'number', 's');
  const reported = field('label', 'Reported label');
  const source = field('source', 'Source');
  const tables = [
    { key: 'addr', name: 'ble.devices', fields: [
      field('name', 'Name'), field('addr', 'Address'), field('vendor', 'Vendor'),
      field('rssi', 'Signal', 'number', 'dBm'), field('tracker', 'Trk'), field('hits', 'Hits', 'number'), elapsed
    ] },
    { key: 'observation_id', name: 'ble.observations', fields: [
      reported, rssi, source, field('report', 'Report'), elapsed, field('observed_at', 'Observed', 'timestamp'),
      field('connection_epoch', 'Connection', 'number'), field('scan_epoch', 'Scan', 'number')
    ] },
    { key: 'seq', name: 'ble.history', fields: [
      field('seq', 'Report', 'number'), reported, rssi, source, field('kind', 'Kind'),
      elapsed, field('observed_at', 'Seen', 'timestamp')
    ] }
  ];

  function add(parent, tag, text = '', style = '') {
    const node = parent.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function button(parent, text, click) {
    const node = add(parent, 'button', text);
    node.type = 'button';
    node.onclick = click;
    return node;
  }

  function disable(node, why) {
    node.disabled = Boolean(why);
    node.title = why || '';
    node.setAttribute('aria-description', node.title);
  }

  function choice(parent, label, options, value) {
    const node = add(add(parent, 'label', label + ' '), 'select');
    for (const [id, text] of Object.entries(options)) add(node, 'option', text).value = id;
    node.value = value;
    return node;
  }

  function plot(parent, trace, newest) {
    const line = add(parent, 'div', '', 'ble-trace');
    add(line, 'strong', trace.name || 'Unknown');
    add(line, 'span', trace.addr, 'ws-data');
    const svg = line.ownerDocument.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 60 120');
    svg.setAttribute('preserveAspectRatio', 'none');
    svg.setAttribute('aria-hidden', 'true');
    const path = line.ownerDocument.createElementNS(svg.namespaceURI, 'path');
    const coords = trace.points.map(([t, v]) => (60 + t - newest) + ' ' + Math.min(120, Math.max(0, -v)));
    path.setAttribute('d', 'M' + coords[0] + ' L' + coords.join(' '));
    path.setAttribute('vector-effect', 'non-scaling-stroke');
    svg.append(path);
    line.append(svg);
    const values = trace.points.map(p => p[1]);
    add(line, 'span', Math.min(...values) + ' to ' + Math.max(...values) + ' dBm · ' +
      values.length + ' samples', 'ws-number');
    add(line, 'span', count(trace.hits) + ' · Last RSSI ' + strength(trace.rssi), 'ws-number');
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const page = add(host, 'section', '', 'ble-page');
    page.setAttribute('aria-label', 'Scan / BLE');
    const { documentId } = initial;
    let current = { documentId, revision: -1 };
    let preview;
    function update(next) {
      if (next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      preview?.destroy();
      preview = null;
      current = { ...current, ...next };
      page.replaceChildren();
      const denied = current.status === 'denied' || !['viewer', 'operator'].includes(current.role);
      const reason = denied ? 'Access denied. Sign in again.'
        : current.status === 'loading' ? 'Loading BLE reports…'
        : current.status === 'failed' ? 'Could not load reports. Reload the fixture.'
        : current.fixture?.synthetic !== true || current.status === 'unavailable'
          ? 'BLE unavailable. Load a marked synthetic fixture.'
          : current.registry?.reason('ble.refresh', access(current)) || (!current.registry && 'Registry unavailable.');
      if (reason) {
        current.fixture = null;
        add(page, 'p', reason, 'ws-warning').setAttribute('role', 'status');
        return;
      }
      preview = render(page, current);
    }
    function cancel() { preview?.cancel(); }
    doc.addEventListener('cancelConfirmation', cancel);
    doc.addEventListener('deviceChanged', cancel);
    update(initial);
    return { update, destroy() {
      doc.removeEventListener('cancelConfirmation', cancel);
      doc.removeEventListener('deviceChanged', cancel);
      preview?.destroy();
      page.remove();
    } };
  }

  function access(context) {
    return { ...context, context: 'ble', capabilities: { ...context.capabilities,
      fixture: context.fixture?.synthetic === true } };
  }

  function render(page, context) {
    const doc = page.ownerDocument;
    const { registry, documentId, revision, fixture, emit = () => {} } = context;
    const { post, ...sample } = fixture;
    const data = structuredClone(sample);
    const user = access(context);
    const stale = context.status === 'stale';
    const descriptor = key => registry.commands.find(c => c.id === 'ble.' + key);
    const blocked = key => registry.reason('ble.' + key, user) || (stale && 'Stale snapshot. Reload the fixture.');
    function resolve(key, request, rev = revision) {
      if (blocked(key)) throw Error(blocked(key));
      return registry.resolve({ id: 'ble.' + key, request, documentId, revision: rev,
        registryRevision: registry.revision }, { ...user, revision: rev });
    }

    const top = add(page, 'div', '', 'ble-line ble-heading');
    add(top, 'strong', 'Synthetic fixture · Offline preview', 'ws-warning');
    add(top, 'span', 'Reports are unverified. A nearby device can supply a misleading name or row.');
    const scan = add(page, 'details');
    const summary = add(scan, 'summary', 'Start · TX');
    const composer = add(scan, 'div');
    const notice = add(page, 'p', '', 'ble-notice');
    notice.setAttribute('role', 'status');
    const tablist = add(page, 'div', '', 'ble-line ble-tabs');
    tablist.setAttribute('role', 'tablist');
    tablist.setAttribute('aria-label', 'BLE views');
    const panel = add(page, 'section');
    panel.id = 'ble-panel';
    panel.setAttribute('role', 'tabpanel');
    const tabs = labels.map((label, index) => {
      const tab = button(tablist, label, () => show(index));
      tab.id = 'ble-tab-' + index;
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-controls', panel.id);
      tab.onkeydown = e => {
        const next = { ArrowRight: (index + 1) % labels.length, ArrowLeft: (index + labels.length - 1) % labels.length,
          Home: 0, End: labels.length - 1 }[e.key];
        if (next == null) return;
        e.preventDefault();
        show(next);
        tabs[next].focus();
      };
      return tab;
    });

    let dialog, bar, grid, filter, active = 0, sequence = 0;
    let analyzer = data.analyzer, signals = analyzer, paused = false, plotPaused = false;
    let after = -Infinity, order = 'rssi', drafts = [], selected = [];
    let history = historyPage(data.history);
    const filters = ['', '', ''];
    function cancel() {
      bar?.dismiss();
      if (dialog) {
        dialog.close();
        dialog.remove();
        dialog = null;
      }
    }

    function review(title, message, accept, run) {
      cancel();
      dialog = add(page, 'dialog');
      dialog.setAttribute('aria-label', title);
      const stop = button(dialog, 'STOP ALL', () => { cancel(); context.requestStop(); });
      stop.className = 'emergency';
      disable(stop, !context.requestStop && 'Emergency handler unavailable.');
      add(dialog, 'h2', title);
      add(dialog, 'p', message);
      const row = add(dialog, 'div', '', 'ble-line');
      const close = button(row, run ? 'Cancel' : 'Close', cancel);
      if (run) button(row, accept, () => { cancel(); run(); }).className = 'ws-danger';
      dialog.onkeydown = e => {
        if (e.key !== 'Tab') return;
        const first = stop.disabled ? close : stop;
        const last = row.lastElementChild;
        if (e.shiftKey ? doc.activeElement === first : doc.activeElement === last) {
          e.preventDefault();
          (e.shiftKey ? last : first).focus();
        }
      };
      dialog.oncancel = cancel;
      dialog.showModal();
      close.focus();
    }

    function action(parent, key, run, reason, title) {
      const item = descriptor(key);
      if (item.confirmation !== 'none') throw Error('Review required.');
      const node = button(parent, title || item.label, () => {
        if (node.disabled || !node.isConnected || blocked(key)) return;
        resolve(key, {});
        run();
      });
      node.dataset.command = item.id;
      disable(node, blocked(key) || reason);
      return node;
    }

    function change(parent, key, request, title, consequence, apply, reason) {
      const item = descriptor(key);
      const label = item.label + ' · ' + item.dangerClass.join(' · ');
      const node = button(parent, label, () => {
        if (reason || node.disabled || !node.isConnected || blocked(key)) return;
        const frozen = request();
        resolve(key, frozen);
        review(title, 'Synthetic fixture · Revision ' + revision + '\n' + JSON.stringify(frozen) +
          '\n' + consequence, label, () => {
          if (!node.isConnected || JSON.stringify(request()) !== JSON.stringify(frozen)) return;
          resolve(key, frozen);
          if (data.errors?.[key]) {
            notice.textContent = 'Fixture · ' + data.errors[key] + ' Refresh before trying again.';
            return;
          }
          apply(frozen);
        });
      });
      node.className = 'ws-danger';
      node.dataset.command = item.id;
      disable(node, blocked(key) || reason);
      return node;
    }

    function runBar() {
      const devices = data.devices || [];
      const reason = blocked('start') || blocked('stop') || (!devices.length && 'No device. Load a fixture with a device.');
      if (reason) {
        summary.textContent = 'Start · TX / Stop unavailable';
        add(composer, 'p', reason);
        return;
      }
      bar = runs.mount(composer, {
        documentId, revision, inputs: { device: devices[0] },
        descriptor: { ...descriptor('start'), fields: [{ id: 'device', label: 'Device', options: devices }],
          consequence: 'Bluetooth scans can transmit requests. This preview only replays synthetic data.' },
        context: { scope: 'Offline replay', objects: ['BLE fixture'] },
        stopAll: context.requestStop, copy: context.copy, save: context.save, onEvent: emit,
        adapter: {
          validate(request) {
            return devices.includes(request.inputs.device) && !!resolve('start', request.inputs, request.revision);
          },
          submit(request) {
            resolve('start', request.inputs, request.revision);
            const key = { documentId, revision: request.revision, runId: 'fixture-' + ++sequence };
            bar.update({ ...key, state: 'accepted', acceptedAt: Date.now() });
            bar.update({ ...key, state: 'running', startedAt: Date.now() });
            summary.textContent = 'Running · TX · ' + key.runId + ' · Stop';
            const replay = data.replay?.[request.inputs.device];
            for (const text of replay?.lines || []) {
              bar.append({ ...key, channel: 'stdout', bytes: new TextEncoder().encode(text) });
            }
            if (replay?.analyzer) data.analyzer = replay.analyzer;
            if (!paused) analyzer = data.analyzer;
            if (!plotPaused) signals = data.analyzer;
            if (active === 0) show(0);
            if (['completed', 'failed', 'interrupted', 'state unknown'].includes(replay?.state)) {
              bar.update({ ...key, state: replay.state, exit: replay.exit ?? null });
              summary.textContent = key.runId + ' · TX · ' + replay.state;
            }
          },
          cancel(event) {
            resolve('stop', { runId: event.runId }, event.revision);
            bar.update({ ...event, state: 'interrupted' });
            summary.textContent = event.runId + ' · TX · Interrupted';
          }
        }
      });
      bar.subscribe(() => {
        if (!bar.job) summary.textContent = 'Start · TX · Not scanning';
      });
      summary.textContent = 'Start · TX · Not scanning';
    }

    function table(rows, sort, selection = () => {}) {
      const { fields, key, name } = tables[active];
      const controls = add(panel, 'div', '', 'ble-line ble-filter');
      filter = add(add(controls, 'label', 'Display filter '), 'input');
      filter.value = filters[active];
      function apply(value) {
        filter.value = value;
        grid.load({ expression: value });
      }
      filter.onkeydown = e => {
        if (e.key === 'Enter') apply(filter.value);
        if (e.key === 'Escape') filter.value = grid.state().expression;
      };
      button(controls, 'Apply', () => apply(filter.value));
      button(controls, 'Clear filter', () => apply(''));
      const target = add(panel, 'div', '', 'ble-grid');
      grid = grids.mount(target, {
        documentId, revision, label: labels[active], table: name, schemaVersion: 1, rowKey: key, fields,
        sort, expression: filter.value, keys: active === 0 ? selected : [],
        density: page.closest('[data-density]')?.dataset.density,
        post: (url, request) => post ? post(url, request, rows) : { status: 'unavailable' },
        emit(event) {
          if (!target.isConnected) return;
          if (event.type === 'status' && grid) {
            const state = grid.state();
            filters[active] = state.expression;
            filter.setAttribute('aria-invalid', String(state.status === 'invalid'));
            selection(state);
          }
          if (event.type === 'filterByValue' || event.type === 'addToFilter') {
            const field = fields.find(f => f.id === event.id);
            apply(query.addToFilter(event.type === 'addToFilter' ? grid.state().expression : '', field, event.value));
          }
          if (event.type === 'copy' || event.type === 'export') {
            output(event.type, event.text);
          } else emit(event);
        }
      });
    }

    async function output(type, text) {
      const send = type === 'copy' ? context.copy : context.save;
      if (!send) {
        notice.textContent = 'Output unavailable in this preview.';
        return;
      }
      try {
        await send(text);
        notice.textContent = type === 'copy' ? 'Copied fixture data.' : 'Saved fixture data.';
      } catch {
        notice.textContent = 'Could not ' + type + ' fixture data.';
      }
    }

    function devices() {
      if (!analyzer) return add(panel, 'p', 'Analyzer unavailable. Open a fixture with signal data.');
      const { stats, rows } = analyze(analyzer);
      const metrics = add(panel, 'div', '', 'ble-line ble-metrics');
      for (const [name, value] of Object.entries(stats)) {
        const label = add(metrics, 'span', name + ' ');
        add(label, 'strong', value);
      }
      const tools = add(panel, 'div', '', 'ble-line');
      const sort = choice(tools, 'Sort devices by', orders, order);
      const ranking = () => [{ id: order, direction: ['name', 'age'].includes(order) ? 'asc' : 'desc' }];
      sort.onchange = () => {
        order = sort.value;
        grid.load({ sort: ranking() });
      };
      action(tools, paused ? 'resume' : 'pause', () => {
        paused = !paused;
        if (!paused) analyzer = data.analyzer;
        show(0, paused ? 'Analyzer paused. Reports continue.' : 'Analyzer resumed.');
      });
      action(tools, 'clear', () => {
        analyzer = { rows: [], now: analyzer.now };
        selected = [];
        show(0, 'Analyzer view cleared. Reports and history remain intact.');
      }, !rows.length && 'No devices to clear.');
      const help = action(tools, 'help', () => review('BLE Analyzer',
        'Present counts addresses heard within 30 seconds. Seen includes older devices. Trackers counts flagged addresses. Named counts devices with a name. Strongest uses only present devices with a signal. Hits counts reports per address. Unknown means no measurement was supplied.\nPause freezes this view. Clear leaves reports and session history intact.'), null, '?');
      help.setAttribute('aria-label', 'BLE Analyzer help');
      const select = action(tools, 'select', () => {
        const state = grid.state();
        selected = state.page.map(row => row.addr);
        show(0, 'Selected all addresses on this page.');
      }, 'Wait for devices.');
      const actions = action(tools, 'actions', () => {
        tray.hidden = !tray.hidden;
        actions.setAttribute('aria-expanded', String(!tray.hidden));
        if (!tray.hidden) tray.querySelector('button:enabled,select')?.focus();
      });
      actions.setAttribute('aria-expanded', 'false');
      const count = add(tools, 'span', '', 'ws-secondary');
      const tray = add(panel, 'div', '', 'ble-line ble-tray');
      tray.hidden = true;
      tray.onkeydown = e => {
        if (e.key === 'Escape') { tray.hidden = true; actions.setAttribute('aria-expanded', 'false'); actions.focus(); }
      };
      const details = add(panel, 'div', '', 'ble-selection');
      if (!rows.length) add(panel, 'p', 'No BLE targets yet. Start a BLE scan with a fixture device.');
      table(rows, ranking(), state => {
        selected = state.keys;
        count.textContent = selected.length + ' selected' + (state.hidden ? ' · ' + state.hidden + ' hidden' : '');
        disable(select, blocked('select') || (state.status !== 'ready' && 'No visible addresses.'));
        details.replaceChildren();
        if (selected.length || drafts.length) {
          add(details, 'strong', 'Local selection and device drafts');
          add(details, 'span', selected.join(', ') || 'No selection', 'ws-data');
          add(details, 'span', drafts.length ? drafts.map(d => d.device + ' (' + d.addresses.length + ')').join(', ')
            : 'No local device drafts.');
        }
        const why = !state.actionable && 'Select visible devices first.';
        tray.replaceChildren();
        action(tray, 'copy', () => output('copy', selected.join('\n')), why);
        action(tray, 'review', () => review('Review target actions',
          'Local preview only. Nothing is sent to a device.\n' + selected.join('\n')), why);
        action(tray, 'preview', () => review('Preview macro inputs', 'BLE address · ' + selected[0]),
          why || (selected.length !== 1 && 'Select one address.'));
        const device = choice(tray, 'Device', Object.fromEntries((data.devices || []).map(d => [d, d])), data.devices?.[0]);
        const draft = button(tray, descriptor('draft').label, () => {
          const request = { device: device.value, addresses: selected.join(',') };
          resolve('draft', request);
          drafts = [...drafts.filter(d => d.device !== device.value), { device: device.value, addresses: [...selected] }];
          show(0, 'Local draft saved. Nothing sent.');
        });
        disable(draft, blocked('draft') || why || (!device.value && 'No device available.'));
        action(tray, 'operate', () => emit({ type: 'openDraft', documentId, revision, drafts: structuredClone(drafts) }),
          (!drafts.length || !context.emit) && 'No draft or destination available.');
        action(tray, 'clearSelection', () => { selected = []; show(0, 'Local selection cleared.'); },
          !selected.length && 'No selection.');
        action(tray, 'clearDraft', () => { drafts = []; show(0, 'Local drafts cleared.'); },
          !drafts.length && 'No device drafts.');
      });
      const charts = add(panel, 'div', '', 'ble-line ble-heading');
      add(charts, 'h3', 'BLE signal history');
      const { traces, newest } = analyze(signals, after);
      action(charts, plotPaused ? 'resumePlot' : 'pausePlot', () => {
        plotPaused = !plotPaused;
        if (!plotPaused) signals = data.analyzer;
        show(0, plotPaused ? 'Plot paused. Reports continue.' : 'Plot resumed.');
      });
      action(charts, 'clearPlot', () => {
        after = newest;
        show(0, 'Plot cleared. Reports and history remain intact.');
      }, !traces.length && 'Waiting for signal data.');
      add(charts, 'span', traces.length ? 'Up to six strongest · Last 60 s · −120 to 0 dBm' : 'Waiting for signal data.', 'ws-secondary');
      for (const trace of traces) plot(panel, trace, newest);
    }

    function reports() {
      const { available, observations, message, dropped } = data.reports || {};
      const tools = add(panel, 'div', '', 'ble-line');
      action(tools, 'refresh', () => {
        if (data.refreshed) {
          data.reports = data.refreshed;
          data.refreshed = null;
        }
        show(1, 'Refreshed fixture reports.');
      });
      if (!available) return add(tools, 'span', 'Report collection unavailable. Refresh reports to retry.');
      add(tools, 'strong', count(observations.length) + ' · ' + (dropped ?? 'Unknown') + ' dropped');
      const scope = 'Session history and shared targets stay unchanged. This cannot be undone.';
      let id;
      const remove = change(tools, 'remove', () => ({ observation_id: id }), 'Confirm report removal',
        'Remove this BLE scan report? ' + scope, request => {
          data.reports.observations = observations.filter(r => r.observation_id !== request.observation_id);
          show(1, 'Removed report ' + request.observation_id + ' from the fixture.');
        });
      disable(remove, 'Select one report.');
      change(tools, 'clearReports', () => ({ reports: JSON.stringify(observations.map(r => r.observation_id)) }),
        'Confirm report removal', 'Clear all ' + observations.length + ' scan reports? ' + scope, () => {
          data.reports.observations = [];
          show(1, 'Cleared ' + count(observations.length) + ' from the fixture.');
        }, !observations.length && 'No reports to clear.');
      add(panel, 'p', observations.length ? 'Newest first. Repeated reports stay separate. Labels may mix names and addresses. The latest 200 reports stay until the app closes.'
        : 'No reports loaded. Start a fixture scan.');
      add(panel, 'p', scope, 'ws-secondary');
      if (message) add(panel, 'p', message, 'ws-warning');
      table(observations.slice().reverse().map(row => ({
        ...row, rssi: signal(row.rssi), label: row.label + (row.label_truncated ? ' … (truncated)' : ''),
        source: row.device_source, report: row.format === 'list' ? 'List entry ' + row.reported_index : 'Scan',
        age: age(data.now, row.observed_at)
      })), [], state => {
        id = state.actionable && state.keys.length === 1 ? state.keys[0] : null;
        disable(remove, blocked('remove') || (!id && 'Select one visible report.'));
      });
    }

    function storage() {
      const { status, segments } = data.storage || {};
      if (!status) return add(panel, 'p', 'Storage policy unavailable. Reload the fixture.', 'ws-warning');
      const controls = add(panel, 'div', '', 'ble-line');
      const mode = choice(controls, 'History storage', modes, data.choice || status.requested_mode);
      const ackLabel = add(controls, 'label');
      const ack = add(ackLabel, 'input');
      ack.type = 'checkbox';
      ackLabel.append(' I understand persistent BLE reports are stored as plaintext.');
      const save = change(controls, 'storage', () => ({ mode: mode.value, plaintext_ack: ack.checked }),
        'Save storage choice', 'Takes effect after restart. Persistent disk stores reports as plaintext.',
        request => {
          if (request.mode === 'persistent' && !request.plaintext_ack) return;
          data.choice = request.mode;
          show(2, data.storage.written === false ? 'Fixture settings could not be written. Choice applies to this run only.'
            : 'Fixture choice saved. ' + modes[request.mode] + ' takes effect after restart.');
        });
      function validate() {
        const reason = blocked('storage');
        disable(mode, reason);
        disable(ack, reason || (mode.value !== 'persistent' && 'Only required for persistent disk.'));
        disable(save, reason || (mode.value === 'persistent' && !ack.checked && 'Acknowledge plaintext storage first.'));
      }
      mode.onchange = () => { ack.checked = false; validate(); };
      ack.onchange = validate;
      validate();
      add(panel, 'p', 'Active storage · ' + (modes[status.effective_mode] || 'Unknown') +
        '. Changes apply after restart. Memory holds 4,096 reports. Disk holds four 16 MiB segments. Old segments stay until you delete them by name.');
      if (status.full || history.status?.full) {
        add(panel, 'p', status.storage === 'persistent'
          ? 'Disk history is full. New reports are refused until you delete an old named segment.'
          : 'Memory history is full. Existing reports stay intact. New reports are refused until you clear session history or restart.',
        'ws-warning').setAttribute('role', 'status');
      }
      if (segments?.length) {
        const group = add(panel, 'div', '', 'ble-line');
        group.setAttribute('role', 'group');
        group.setAttribute('aria-label', 'BLE history disk segments');
        for (const entry of segments) {
          add(group, 'code', entry.name + (entry.active ? ' (active)' : ''));
          change(group, 'segment', () => ({ name: entry.name }), 'Delete BLE history segment',
            'Delete this named segment? This cannot be undone.', () => {
              data.storage.segments = segments.filter(s => s.name !== entry.name);
              data.storage.status.full = false;
              data.history = data.afterDelete;
              history = historyPage(data.history);
              show(2, 'Deleted fixture segment ' + entry.name + '.');
            }, entry.active !== false && 'Cannot delete the active segment.');
        }
      }
    }

    function journal() {
      storage();
      const row = add(panel, 'div', '', 'ble-line ble-heading');
      add(row, 'strong', count(history.rows.length) + ' loaded · Oldest first');
      const { status, cursor, has_more: more } = history;
      for (const key of ['more', 'newer']) {
        const node = button(row, descriptor(key).label, () => {
          resolve(key, { cursor });
          const next = data.pages?.[cursor];
          if (!next) {
            notice.textContent = more ? 'Page unavailable. Refresh to retry.' : 'Caught up. No newer reports.';
            return;
          }
          const expired = next.reason === 'cursor_expired' ||
            (next.status?.available && next.status.run_id !== status.run_id);
          if (expired) data.history = data.restart || { error: 'expired' };
          history = expired ? historyPage(data.history) : historyPage(next, history);
          show(2, expired ? 'Session changed. Discarded the previous cursor.' : 'Checked for newer reports.');
        });
        disable(node, blocked(key) || (!cursor && 'Refresh history first.') ||
          (key === 'more' ? !more && 'Caught up.' : more && 'Load the remaining reports first.'));
      }
      action(row, 'oldest', () => {
        history = historyPage(data.history);
        show(2, 'Refreshed from the oldest available report.');
      });
      change(row, 'clearHistory', () => ({ run_id: status.run_id }), 'Clear all BLE session history from memory',
        'This includes reports you have not loaded. This cannot be undone.', () => {
          const empty = { ...status, full: false, kept: 0, counters: {}, run_id: null };
          data.storage.status = empty;
          data.history = { status: empty, rows: [], cursor: null, has_more: false };
          history = historyPage(data.history);
          show(2, 'Cleared all fixture reports from memory. Refresh to see new reports.');
        }, (status?.effective_mode !== 'memory' || !status.run_id || data.storage?.status.storage !== 'memory')
          && 'Only a current memory journal can be cleared.');
      if (history.message) add(panel, 'p', history.message, 'ws-warning');
      add(panel, 'p', history.rows.length ? 'Historical reports cannot select devices.' : 'No session history loaded.');
      table(history.rows.map(r => ({ seq: r.seq, label: r.label || null, rssi: signal(r.rssi),
        source: [r.source.port, r.source.firmware].filter(Boolean).join(' ') || null,
        kind: ({ ble_found: 'Found', ble_observation: 'Observation' })[r.kind] || r.kind,
        age: age(data.now, r.observed_at), observed_at: r.observed_at })), []);
    }

    function show(index, message = '') {
      const focus = panel.contains(doc.activeElement);
      grid?.destroy();
      grid = filter = null;
      active = index;
      notice.textContent = stale ? 'Stale snapshot. Reload the fixture.' : message;
      panel.replaceChildren();
      tabs.forEach((tab, i) => {
        tab.tabIndex = i === index ? 0 : -1;
        tab.setAttribute('aria-selected', String(i === index));
      });
      panel.setAttribute('aria-labelledby', tabs[index].id);
      [devices, reports, journal][index]();
      if (focus) tabs[index].focus();
    }

    page.onkeydown = event => {
      if (event.defaultPrevented || event.altKey || event.metaKey || event.isComposing || dialog || bar?.review) return;
      if (event.key === '/' && filter && !event.ctrlKey && !event.target.closest('input,select,textarea')) {
        event.preventDefault();
        filter.focus();
      } else if (bar && !event.ctrlKey && event.key === 'F5') {
        event.preventDefault();
        scan.open = true;
        if (!event.repeat) event.shiftKey ? bar.stop() : bar.start();
      }
    };
    runBar();
    show(0);
    return { cancel, destroy() {
      cancel();
      grid?.destroy();
      bar?.destroy();
      page.onkeydown = null;
    } };
  }

  return Object.freeze({ version: 1, createRegistry, analyze, historyPage, mount });
});
