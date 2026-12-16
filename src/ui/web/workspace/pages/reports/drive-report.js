(function (root) {
  'use strict';

  const catalog = {
    pages: ['drive-report'], contexts: ['drive-report'], roles: ['operator', 'viewer'],
    capabilities: ['fixture'],
    handlers: ['drive-report.view', 'drive-report.read', 'drive-report.compare',
      'drive-report.refresh', 'drive-report.cancel']
  };

  const sessions = [
    { id: 'morning', name: 'Morning loop', state: 'stopped',
      parts: [{ kind: 'wigle', index: 1, filename: 'loop-01.csv' }] },
    { id: 'evening', name: 'Evening loop', state: 'stopped' },
    { id: 'archive', name: 'Archive', state: 'incomplete' }
  ];
  const laps = [
    { band: '2.4', morning: 12, evening: 9, shared: 7, channel: 6 },
    { band: '5', morning: 8, evening: 10, shared: 6, channel: 36 },
    { band: '6', morning: 0, evening: 1, shared: 0, channel: 5 }
  ];

  function fixtureGet(path) {
    const [pathname, search] = path.split('?');
    const query = new URLSearchParams(search);
    const missing = { state: 'missing', message: 'Saved record unavailable. Choose another session or refresh sessions.' };
    if (pathname === '/api/drive/sessions') {
      return { rows: query.get('cursor') === '0' ? sessions : [], next_cursor: sessions.length };
    }
    if (pathname === '/api/drive/compare') {
      const a = query.get('a');
      const b = query.get('b');
      if (a === b || ![a, b].every(id => id === 'morning' || id === 'evening')) return missing;
      const bands = laps.map(row => ({
        band: row.band, a: row[a], b: row[b], shared: row.shared,
        union: row[a] + row[b] - row.shared, shared_fraction: row[a] ? row.shared / row[a] : null,
        a_per_minute: row[a] / 2, b_per_minute: row[b] / 2, regression: row[b] < row[a]
      }));
      return { state: 'ok', a, b, bands, regression: bands.some(row => row.regression) };
    }
    const session = sessions.find(item => pathname === '/api/drive/sessions/' + item.id + '/report');
    const partial = query.has('part');
    if (!session || session.id === 'archive' ||
        (partial && (session.id !== 'morning' || query.get('part') !== '1'))) return missing;
    const wifi = partial ? 5 : 20;
    const rows = partial ? 9 : 64;
    const distance = session.id === 'morning' ? 1.25 : 1.5;
    return {
      state: partial ? 'damaged' : 'ok', id: session.id, name: session.name,
      message: partial ? 'Some observations are damaged or missing.' : '',
      part: partial ? 1 : null, rows, damaged_rows: partial ? 2 : 0, truncated: false,
      overview: { devices: wifi + 3, wifi, bluetooth: 3, ble: 2, bt: 1 },
      wigle: { networks: wifi + 3, with_gps: wifi + 3 },
      grade: 'B', score: 82,
      security: [{ mode: 'WPA2', count: wifi * 0.6, share: 0.6 },
        { mode: 'WPA3', count: wifi * 0.4, share: 0.4 }],
      signal: {
        bins: ['≥ -50', '-60 to -51', '-70 to -61', '-80 to -71', '-90 to -81', '< -90']
          .map((label, i) => ({ label, count: [1, 2, 1, 1, 0, 0][i] * wifi / 5 })),
        bands: laps.filter(row => partial ? row.band === '2.4' : row[session.id])
          .map(row => ({ band: row.band, count: partial ? wifi : row[session.id],
            channels: [{ channel: row.channel, count: partial ? wifi : row[session.id] }] }))
      },
      journey: partial
        ? { duration_s: 20, distance_km: null, moving_s: null, average_kmh: null, top_kmh: null,
          per_km: null, per_minute: null, busiest_minute: null }
        : { duration_s: 120, distance_km: distance, moving_s: 100, average_kmh: distance * 36,
          top_kmh: 62, per_km: 23 / distance, per_minute: 11.5,
          busiest_minute: { time_utc: session.id === 'morning' ? 28800 : 64800, count: 12 } },
      findings: ['40% of Wi-Fi networks advertised WPA3.']
    };
  }

  function add(parent, tag, text, className) {
    const node = parent.ownerDocument.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    parent.append(node);
    return node;
  }

  const number = (value, digits = 1) => Number.isFinite(value)
    ? value.toLocaleString(undefined, { maximumFractionDigits: digits }) : 'Unknown';
  const percent = value => Number.isFinite(value) ? number(100 * value) + '%' : 'Unknown';
  const bandName = value => value && value !== 'unknown' ? value + ' GHz' : 'Unknown';

  function section(parent, title) {
    const panel = add(parent, 'section');
    add(panel, 'h3', title);
    return panel;
  }

  function metrics(panel, pairs) {
    const list = add(panel, 'dl');
    for (const [label, value] of pairs) {
      const item = add(list, 'div');
      add(item, 'dt', label, 'ws-secondary');
      add(item, 'dd', value, 'ws-data');
    }
  }

  function table(panel, label, headers, rows) {
    const grid = add(panel, 'table');
    grid.setAttribute('aria-label', label);
    const head = add(add(grid, 'thead'), 'tr');
    for (const header of headers) add(head, 'th', header).scope = 'col';
    const body = add(grid, 'tbody');
    for (const [key, ...values] of rows) {
      const row = add(body, 'tr');
      add(row, 'th', key).scope = 'row';
      for (const value of values) add(row, 'td', value, 'ws-data');
    }
  }

  function showReport(output, data) {
    const { overview, signal, journey, wigle } = data;
    const summary = section(output, 'Overview');
    const scope = data.part == null ? 'Whole session' : 'WiGLE part ' + data.part;
    add(summary, 'p', scope + ' · ' + data.name + ' · ' + data.id);
    if (data.truncated) add(summary, 'p', 'Device limit reached. Counts are partial.', 'ws-warning');
    metrics(summary, [
      ['Devices', number(overview.devices)], ['Wi-Fi', number(overview.wifi)],
      ['Bluetooth', number(overview.bluetooth)], ['BLE', number(overview.ble)], ['Classic', number(overview.bt)],
      ['Usable rows', number(data.rows)], ['Damaged rows', number(data.damaged_rows)],
      ['WiGLE networks', number(wigle.networks)], ['With GPS', number(wigle.with_gps)]
    ]);

    const route = section(output, 'Journey');
    if (data.state === 'damaged' || [journey.distance_km, journey.moving_s, journey.duration_s,
      journey.average_kmh, journey.top_kmh].some(value => !Number.isFinite(value))) {
      add(route, 'p', 'Partial journey. Missing measurements appear as Unknown.', 'ws-warning');
    }
    metrics(route, [
      ['Duration (s)', number(journey.duration_s)], ['Distance (km)', number(journey.distance_km, 3)],
      ['Moving (s)', number(journey.moving_s)], ['Average (km/h)', number(journey.average_kmh)],
      ['Top (km/h)', number(journey.top_kmh)], ['Devices per km', number(journey.per_km)],
      ['Devices per minute', number(journey.per_minute)]
    ]);
    const peak = journey.busiest_minute;
    if (peak) add(route, 'p', 'Busiest minute ' + new Date(peak.time_utc * 1000).toISOString().slice(11, 16) +
      ' UTC · ' + number(peak.count) + ' discoveries');
    add(route, 'p', 'Estimates use saved observations. Compaction can omit intermediate points.', 'ws-secondary');

    const columns = add(output, 'div', '', 'drive-report-columns');
    const left = add(columns, 'div');
    const security = section(left, 'Security');
    add(security, 'p', data.grade ? 'Grade ' + data.grade + ' · ' + number(data.score) + '/100' : 'No Wi-Fi grade');
    add(security, 'p', 'Advertised capabilities cannot verify network security.', 'ws-secondary');
    const strength = section(columns, 'Signal');
    if (overview.wifi) {
      table(security, 'Advertised security', ['Mode', 'Networks', 'Share'],
        data.security.map(row => [row.mode, number(row.count), percent(row.share)]));
      add(strength, 'p', 'Strongest reading per Wi-Fi device', 'ws-secondary');
      table(strength, 'Signal distribution', ['Signal (dBm)', 'Devices', 'Share of Wi-Fi'],
        signal.bins.map(bin => [bin.label, number(bin.count),
          percent(Number.isFinite(bin.count) ? bin.count / overview.wifi : null)]));
      table(strength, 'Channel distribution', ['Band', 'Devices', 'Top channels (devices)'],
        signal.bands.map(row => [bandName(row.band), number(row.count),
          row.channels.map(c => c.channel + ' (' + number(c.count) + ')').join(', ') || 'Unknown']));
    } else {
      add(strength, 'p', 'No Wi-Fi readings in this selection.');
    }
    const findings = section(left, 'Findings');
    if (!data.findings.length) add(findings, 'p', 'No findings in these observations.');
    for (const text of data.findings) add(findings, 'p', text);
  }

  function showComparison(output, data) {
    const panel = section(output, 'Wi-Fi comparison');
    add(panel, 'p', 'Whole sessions · A ' + data.a + ' · B ' + data.b);
    const fields = [
      ['A', 'a'], ['B', 'b'], ['Combined', 'union'], ['Shared', 'shared'],
      ['Share of A in B', 'shared_fraction', percent], ['A/min', 'a_per_minute'], ['B/min', 'b_per_minute']
    ];
    table(panel, 'Wi-Fi comparison', ['Band', ...data.bands.map(row => bandName(row.band))],
      fields.map(([label, key, format = number]) => [label, ...data.bands.map(row => format(row[key]))]));
    const fewer = data.bands.filter(row => row.regression).map(row => bandName(row.band));
    if (fewer.length) add(panel, 'p', 'Fewer networks in B on ' + fewer.join(', ') + '.', 'ws-warning');
    add(panel, 'p', 'Only Wi-Fi records with valid frequencies count. Rates use first sightings over at least one minute.', 'ws-secondary');
    if (data.bands.some(row => row.a === 0)) {
      add(panel, 'p', 'Share is unknown where A recorded no networks.', 'ws-secondary');
    }
  }

  function render(page, context, signal) {
    const { registry, documentId, revision, fixtureGet: get = fixtureGet } = context;
    function reason(id) {
      return registry ? registry.reason('drive-report.' + id, context) : 'Report unavailable.';
    }
    function resolve(id, request = {}) {
      if (signal.aborted || reason(id)) return false;
      return registry.resolve({ id: 'drive-report.' + id, request, documentId, revision,
        registryRevision: registry.revision }, context);
    }
    const view = resolve('view');
    if (!view) {
      page.textContent = reason('view');
      return;
    }

    const heading = add(page, 'div', '', 'drive-report-row');
    add(heading, 'h2', view.label);
    add(heading, 'strong', 'Synthetic fixture', 'ws-warning');
    add(heading, 'span', 'Saved examples only. No live data.', 'ws-secondary');
    const controls = add(page, 'div', '', 'drive-report-row');
    function selector(label) {
      return add(add(controls, 'label', label), 'select');
    }
    const a = selector('Session A');
    const part = selector('WiGLE part');
    const b = selector('Compare with B');
    const run = add(controls, 'button');
    const refresh = add(controls, 'button');
    const cancel = add(controls, 'button');
    const hint = add(page, 'p', '', 'ws-secondary');
    const status = add(page, 'p', '', 'ws-status');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-label', 'Report status');
    const output = add(page, 'div', '', 'drive-report-output');
    let records = [];
    let pending;

    function command(button, key, unavailable = '') {
      const id = 'drive-report.' + key;
      button.type = 'button';
      button.dataset.command = id;
      button.textContent = registry.commands.find(item => item.id === id)?.label || 'Unavailable';
      button.title = reason(key) || unavailable;
      button.disabled = Boolean(button.title);
    }

    function state(name, message) {
      page.dataset.state = name;
      status.textContent = message;
      output.setAttribute('aria-busy', String(Boolean(pending)));
      const compare = Boolean(b.value);
      a.disabled = !records.length;
      b.disabled = records.length < 2;
      part.disabled = compare || part.options.length < 2;
      command(run, compare ? 'compare' : 'read', a.value ? '' : 'Choose a saved session.');
      run.setAttribute('aria-disabled', String(run.disabled || Boolean(pending)));
      command(refresh, 'refresh');
      command(cancel, 'cancel', pending ? '' : 'No read in progress.');
      hint.textContent = [
        compare ? 'Comparisons use whole sessions.' : part.disabled ? 'No WiGLE parts available.' : '',
        b.disabled ? 'Comparison needs two saved sessions.' : '',
        run.title, refresh.title, cancel.disabled && pending ? cancel.title : ''
      ].filter(Boolean).join(' ');
      hint.hidden = !hint.textContent;
    }

    function stop() {
      pending?.abort();
      pending = null;
      output.replaceChildren();
    }
    signal.addEventListener('abort', stop, { once: true });

    function option(select, value, label) {
      add(select, 'option', label).value = value;
    }
    function chooseA() {
      const selected = records.find(item => item.id === a.value);
      part.replaceChildren();
      option(part, '', 'Whole session');
      for (const item of selected?.parts || []) {
        if (item.kind === 'wigle') option(part, item.index, item.filename);
      }
      b.replaceChildren();
      option(b, '', 'No comparison');
      for (const item of records) {
        if (item !== selected) option(b, item.id, item.name + ' · ' + item.id);
      }
      selection();
    }
    function selection() {
      stop();
      if (b.value) part.value = '';
      if (!records.length) state('empty', 'No saved sessions. Refresh sessions to check again.');
      else state('ready', b.value ? 'Ready to compare saved sessions.' : 'Ready to read the saved report.');
    }

    async function load(key, request, message, read, display) {
      if (!resolve(key, request)) return;
      stop();
      pending = new AbortController();
      const active = pending.signal;
      state('loading', message);
      try {
        const result = await read(active);
        if (active.aborted) return;
        pending = null;
        display(result);
      } catch {
        if (active.aborted) return;
        stop();
        state('failed', 'Unable to read the saved data. Refresh sessions and try again.');
      }
    }

    function list() {
      const previous = a.value;
      return load('refresh', {}, 'Loading sessions…', async active => {
        const items = [];
        let cursor = 0;
        while (!active.aborted) {
          const page = await get('/api/drive/sessions?cursor=' + cursor + '&limit=500', active);
          items.push(...page.rows);
          if (!page.rows.length || !(page.next_cursor > cursor)) break;
          cursor = page.next_cursor;
        }
        return items;
      }, items => {
        records = items;
        a.replaceChildren();
        for (const item of records) option(a, item.id, item.name + ' · ' + item.id);
        a.value = records.find(item => item.id === previous)?.id ||
          records.find(item => item.state === 'stopped')?.id || records[0]?.id || '';
        chooseA();
      });
    }

    function readReport() {
      if (pending || !a.value) return;
      const id = encodeURIComponent(a.value);
      const compare = Boolean(b.value);
      const request = compare ? { a: a.value, b: b.value } : { session: a.value, part: part.value };
      const path = compare ? '/api/drive/compare?a=' + id + '&b=' + encodeURIComponent(b.value)
        : '/api/drive/sessions/' + id + '/report' + (part.value ? '?part=' + encodeURIComponent(part.value) : '');
      return load(compare ? 'compare' : 'read', request,
        compare ? 'Comparing sessions…' : 'Reading saved observations…', active => get(path, active), data => {
          if (data.state === 'ok' || (!compare && data.state === 'damaged' && data.overview)) {
            if (compare) showComparison(output, data);
            else showReport(output, data);
          }
          const ready = compare ? 'Comparison ready.' : 'Report ready.';
          state(data.state, data.message || (data.state === 'ok' ? ready : 'Report unavailable. Refresh sessions.'));
        });
    }

    a.addEventListener('change', chooseA, { signal });
    part.addEventListener('change', selection, { signal });
    b.addEventListener('change', selection, { signal });
    run.addEventListener('click', readReport, { signal });
    refresh.addEventListener('click', list, { signal });
    cancel.addEventListener('click', () => {
      if (!pending || !resolve('cancel')) return;
      stop();
      state('cancelled', 'Cancelled.');
      (run.disabled ? refresh : run).focus();
    }, { signal });
    if (reason('refresh')) state('unavailable', reason('refresh'));
    else list();
  }

  function mount(host, initial) {
    const page = add(host, 'section', '', 'drive-report');
    page.setAttribute('aria-label', 'Drive report');
    if (!host.closest('[data-workspace]')) page.dataset.workspace = '';
    let context = { revision: -1, capabilities: {} };
    let life;
    function update(next) {
      if (!page.parentNode || next.documentId !== initial.documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= context.revision) return;
      life?.abort();
      life = new AbortController();
      context = { ...context, ...next, context: 'drive-report' };
      page.replaceChildren();
      render(page, context, life.signal);
    }
    update(initial);
    return { update, destroy() { life?.abort(); page.remove(); } };
  }

  const api = { version: 1, catalog, mount, fixtureGet };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCDriveReport = api;
})(globalThis);
