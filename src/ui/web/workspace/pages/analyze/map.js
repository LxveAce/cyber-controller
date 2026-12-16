(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(require('../../kit/grid.js'), require('../../kit/tree-split.js'));
  } else root.CCMap = factory(root.CCGrid, root.CCTreeSplit);
})(globalThis, function (grids, split) {
  'use strict';

  const layers = { wifi: 'Wi-Fi', ble: 'BLE', bt: 'Bluetooth', aircraft: 'Aircraft',
    mesh: 'Mesh', alert: 'Alerts', gps: 'GPS', camera: 'Camera' };
  const fields = [
    ['id', 'Record'], ['kind', 'Layer'], ['label', 'Point'], ['session', 'Session'],
    ['lat', 'Latitude', 'number', '°'], ['lon', 'Longitude', 'number', '°'],
    ['count', 'Count', 'integer'], ['first', 'First seen (UTC)'], ['last', 'Last seen (UTC)'],
    ['utc', 'GPS time (UTC)']
  ].map(([id, label, type = 'string', unit = null]) =>
    ({ id, label, type, unit, cardinality: 'one', nullable: id !== 'id' }));
  const states = {
    loading: 'Loading map…', noRows: 'No rows. Choose another session.',
    noMatches: 'No matches. Choose All layers or another session.',
    unavailable: 'Map unavailable. Choose another fixture.',
    denied: 'Access denied. Check your role.', stale: 'Stale snapshot. Refresh the map.',
    failed: 'Map failed. Check the fixture and refresh.'
  };
  const valid = p => Number.isFinite(p?.lat) && Math.abs(p.lat) <= 90 &&
    Number.isFinite(p.lon) && Math.abs(p.lon) <= 180;
  const position = p => valid(p) ? p.lat.toFixed(5) + ', ' + p.lon.toFixed(5) : 'No position';
  const clamp = (x, low, high) => Math.max(low, Math.min(high, x));

  function gpsState(gps, source, drive) {
    if (source === 'off') return { text: 'off' };
    const fix = source === 'board' ? gps : drive && {
      has_fix: drive.valid && drive.usable, sure: drive.sure, stale: drive.stale,
      age_s: drive.age_seconds, port: drive.source, why: drive.reason,
      lat: drive.latitude, lon: drive.longitude
    };
    if (!fix || fix.device === false) return { text: 'no device' };
    const age = Number.isFinite(fix.age_s) && fix.age_s >= 0 ? fix.age_s + ' s old' : 'age unknown';
    const why = fix.why ? ' · ' + fix.why : '';
    if (fix.stale) return { text: 'stale fix · ' + age };
    if (!fix.has_fix || !valid(fix)) return { text: 'no fix' + why };
    if (fix.sure !== true) return { text: 'uncertain fix · ' + age + why };
    return { fix, text: (fix.port || 'GPS') + ' · sure fix · ' + age };
  }

  function parseBounds(text) {
    const parts = text.split(',').map(s => s.trim());
    if (parts.length !== 4 || parts.some(s => !/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(s))) return null;
    const [s, w, n, e] = parts.map(Number);
    return s >= -90 && s <= n && n <= 90 && w >= -180 && w <= e && e <= 180 ? [s, w, n, e] : null;
  }

  function localRows(log) {
    function stamp(value) {
      if (!/^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d{1,9})?Z?$/.test(value)) return null;
      const iso = value.replace(' ', 'T').replace(/Z$/, '');
      const date = new Date(iso + 'Z');
      return Number.isFinite(date.getTime()) && date.toISOString().startsWith(iso.slice(0, 19))
        ? iso.replace('T', ' ') : null;
    }
    return log.rows.flatMap((row, i) => {
      const read = name => row[log.columns.indexOf(name)];
      if (read('source') !== 'Local file (unverified)') return [];
      const coord = v => typeof v === 'string' && v.trim() ? Number(v) : v;
      const point = { lat: coord(read('lat')), lon: coord(read('lon')) };
      const first = stamp(read('first_seen')), last = stamp(read('last_seen'));
      const time = /^([01]\d|2[0-3])([0-5]\d)([0-5]\d(?:\.\d{1,9})?)$/.exec(read('utc'));
      const utc = time ? time.slice(1).join(':') : null;
      return valid(point) && (first || last || utc)
        ? [{ ...point, id: 'log-' + i, kind: 'gps', first, last, utc, label: 'GPS ' + (i + 1) }] : [];
    });
  }

  function extent(rows, center, zoom) {
    const points = rows.filter(valid);
    if (center) points.push(center);
    if (!points.length) points.push({ lat: -90, lon: -180 }, { lat: 90, lon: 180 });
    const lat = points.map(p => p.lat), lon = points.map(p => p.lon);
    const north = Math.max(...lat), south = Math.min(...lat);
    const east = Math.max(...lon), west = Math.min(...lon);
    const y = center?.lat ?? (north + south) / 2, x = center?.lon ?? (east + west) / 2;
    const scale = Math.max(0.01, Math.cos(y * Math.PI / 180));
    const vertical = Math.max(north - y, y - south) * 2;
    const horizontal = Math.max(east - x, x - west) * 2 * scale;
    const height = Math.max(0.002, vertical, horizontal * 2 / 3) * 1.5 / 2 ** zoom;
    const width = height * 1.5 / scale;
    return { north: y + height / 2, west: x - width / 2, width, height,
      xy: p => [0.5 + (p.lon - x) / width, 0.5 + (y - p.lat) / height] };
  }

  function add(parent, tag, text, style) {
    const node = parent.ownerDocument.createElement(tag);
    if (style) node.className = style;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function draw(host, view, rows, tracks, outline, heat, fix, selected, pointButton) {
    const box = add(host, 'div', null, 'geo-plot');
    function svg(parent, name, attrs) {
      const el = host.ownerDocument.createElementNS('http://www.w3.org/2000/svg', name);
      for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
      parent.append(el);
      return el;
    }
    const base = svg(box, 'svg', { viewBox: '0 0 720 480', 'aria-hidden': true, preserveAspectRatio: 'none' });
    const xy = p => {
      const [x, y] = view.xy(p);
      return [720 * x, 480 * y];
    };
    for (const line of outline || []) {
      if (line.every(valid)) svg(base, 'polygon', { points: line.map(xy).join(' '), class: 'geo-land' });
    }
    for (let i = 1; i < 6; i++) {
      const x = i * 120;
      svg(base, 'line', { x1: x, x2: x, y1: 0, y2: 480 });
      if (i % 2) svg(base, 'text', { x, y: 20, 'text-anchor': 'middle' }).textContent =
        (view.west + view.width * i / 6).toFixed(4) + '°';
    }
    for (let i = 1; i < 4; i++) {
      const y = i * 120;
      svg(base, 'line', { x1: 0, x2: 720, y1: y, y2: y });
      svg(base, 'text', { x: 8, y: y - 4 }).textContent = (view.north - view.height * i / 4).toFixed(4) + '°';
    }
    for (const track of tracks) {
      let last;
      for (const p of track.points) {
        if (valid(last) && valid(p) && !p.gap_before) {
          const [x1, y1] = xy(last), [x2, y2] = xy(p);
          svg(base, 'line', { x1, y1, x2, y2, class: 'geo-track' });
        }
        last = p;
      }
    }
    if (heat) {
      const cells = new Map();
      for (const row of heat) {
        const [x, y] = xy(row).map(n => Math.floor(n / 40) * 40);
        const key = x + ',' + y;
        cells.set(key, { x, y, count: (cells.get(key)?.count || 0) + 1 });
      }
      for (const { x, y, count } of cells.values()) {
        svg(base, 'rect', { x, y, width: 40, height: 40, class: count > 1 ? 'geo-hot' : 'geo-warm' });
      }
    }
    if (fix) {
      const [cx, cy] = xy(fix);
      svg(base, 'circle', { cx, cy, r: 8, class: 'geo-fix' });
      svg(base, 'text', { x: cx + 12, y: cy + 4 }).textContent = 'GPS';
    }
    rows.forEach((row, i) => {
      if (!valid(row)) return;
      const [x, y] = view.xy(row);
      if (x < 0 || y < 0 || x > 1 || y > 1) return;
      const marker = pointButton(box, row, i);
      marker.className = 'geo-marker';
      marker.style.left = x * 100 + '%';
      marker.style.top = y * 100 + '%';
      marker.textContent = i + 1;
      marker.setAttribute('aria-label', 'Point ' + (i + 1) + ' · ' + (row.label || 'Unnamed'));
      marker.title = marker.getAttribute('aria-label');
      marker.setAttribute('aria-pressed', row.id === selected);
    });
  }

  function mount(root, initial) {
    const page = add(root, 'section', null, 'geo-map');
    page.setAttribute('aria-label', 'Map');
    const doc = root.ownerDocument;
    let current, grid, data, gps, message, selected, focusKey, observer, ratio;
    let panel = initial.subtab === 'map-flock' ? 'cameras' : 'layers';
    let pane = 'Map', linked = true, session = '', layer = '', provider = 'outline', source = 'board';
    let center = null, zoom = 0, follow = false, area = null, bbox = '';
    let survey = '', log = '', trail = '', listed = false, preview = '', plotted = '', route = '';
    let logRows = [];
    let logOpen = false, retried = false, start = 0, notice = '';

    const reason = key => current.registry.reason('map.' + key, current);
    const descriptor = key => current.registry.commands.find(c => c.id === 'map.' + key);
    function act(key, request, run) {
      const id = 'map.' + key;
      const item = current.registry.resolve({ id, documentId: current.documentId, revision: current.revision,
        registryRevision: current.registry.revision, request }, current);
      if (item.handler !== id || item.dangerClass[0] !== 'READ') throw Error('Invalid map command');
      run();
    }

    function button(parent, text, action, key, disabled) {
      const node = add(parent, 'button', text);
      node.type = 'button';
      node.dataset.key = key;
      if (disabled) {
        node.disabled = true;
        node.title = disabled;
        node.setAttribute('aria-description', disabled);
      }
      const owner = grid;
      node.onclick = () => {
        if (owner !== grid || node.disabled || !page.contains(node)) return;
        focusKey = key;
        action();
      };
      return node;
    }

    function command(parent, key, run, disabled, request = () => ({})) {
      return button(parent, descriptor(key).label, () => act(key, request(), run), key, reason(key) || disabled);
    }

    function choice(parent, label, choices, value, change, disabled) {
      const field = add(parent, 'label', label);
      const select = add(field, 'select');
      for (const [id, name] of choices) add(select, 'option', name).value = id;
      select.value = value;
      select.dataset.key = label;
      if (disabled) {
        select.disabled = true;
        select.title = disabled;
      }
      select.onchange = () => {
        focusKey = label;
        change(select.value);
      };
    }

    function input(parent, label, value, change, disabled) {
      const node = add(add(parent, 'label', label), 'input');
      node.value = value;
      node.autocomplete = 'off';
      node.spellcheck = false;
      node.dataset.key = label;
      node.disabled = !!disabled;
      node.oninput = () => change(node.value);
      return node;
    }

    function resetView() {
      zoom = start = 0;
      center = null;
      selected = null;
      reload();
    }

    function problem(text) {
      notice = text;
      message.textContent = text;
    }

    const line = parent => add(parent, 'div', null, 'geo-line');
    const hasPreview = () => panel === 'layers' && !!(plotted || route);
    const showingLog = () => panel === 'cameras' && logOpen;
    function previewControls() {
      const box = add(page, 'details', null, 'geo-preview');
      box.open = hasPreview() || listed || !!survey;
      add(box, 'summary', 'Preview on the offline map');
      const files = line(box);
      const blocked = reason('survey');
      const path = input(files, 'Full local file path', survey, value => { survey = value; }, blocked);
      path.placeholder = 'Synthetic file name';
      if (descriptor('browse').hosts.includes(current.host)) {
        command(files, 'browse', () => {
          survey = path.value = data.surveys[0].name;
          problem('Synthetic picker · ' + survey);
        }, !data.surveys?.length && 'No survey fixtures.');
      }
      command(files, 'survey', () => {
        if (!data.surveys?.some(file => file.name === survey)) return problem('Select a reviewed survey fixture.');
        plotted = survey;
        preview = '';
        notice = 'Survey preview · ' + plotted;
        resetView();
      }, null, () => ({ file: survey }));
      add(files, 'span', blocked || 'WiGLE CSV, ESP32-DIV CSV, Kismet NetXML or database · No file access.',
        'ws-secondary ws-status');
      const trails = line(box);
      command(trails, 'list', () => {
        listed = true;
        trail = data.trails?.[0]?.name || '';
        notice = trail ? 'Choose a saved trail.' : 'No saved trails.';
        render();
      });
      const names = listed ? (data.trails || []).map(item => [item.name, item.name]) : [];
      choice(trails, 'Saved trail', names, trail, value => { trail = value; }, !names.length && 'List saved trails first.');
      function plot(name) {
        route = name;
        preview = '';
        notice = 'Trail preview · ' + name;
        resetView();
      }
      command(trails, 'trail', () => plot(trail), !trail && 'List saved trails first.', () => ({ name: trail }));
      command(trails, 'drive', () => plot('Drive'), !data.driveTrail?.points?.length && 'Load a trail in Drive first.');
      if (hasPreview()) {
        const controls = line(box);
        add(controls, 'span', [plotted, route].filter(Boolean).join(' · '));
        choice(controls, 'Preview layer', [['', 'All local layers'], ['wifi', 'Survey only'], ['gps', 'Trail only']],
          preview, value => { preview = value; resetView(); });
        command(controls, 'sessions', () => {
          plotted = route = preview = survey = trail = notice = '';
          listed = false;
          resetView();
        });
      }
    }

    function reviewLog() {
      logRows = [];
      logOpen = false;
      if (!data.log || data.log.name !== log) return 'Choose a reviewed GeoJSON fixture.';
      if (!Number.isSafeInteger(data.log.bytes) || data.log.bytes < 0 || data.log.bytes > 16 * 1024 * 1024 ||
          data.log.rows.length + (data.log.rejected || 0) > 5000) return 'Log exceeds the preview limits.';
      logOpen = true;
      logRows = localRows(data.log);
      const count = logRows.length;
      return (count ? count + ' local GPS rows (unverified).' : 'No timestamped local GPS rows to show.') +
        ' Skipped ' + (data.log.rows.length - count + (data.log.rejected || 0)) + '.';
    }

    function cameraControls() {
      const controls = line(page);
      add(controls, 'span', 'Awareness · OSINT · Passive preview. No transmission or device control.', 'ws-secondary');
      const tracking = command(controls, 'follow', () => {
        follow = !follow;
        logOpen = false;
        if (follow) area = null;
        notice = follow ? 'Following synthetic GPS.' : 'Follow GPS off.';
        resetView();
      }, !follow && !gps.fix && gps.text);
      tracking.setAttribute('aria-pressed', follow);
      const areaInput = input(controls, 'Bounding box S,W,N,E', bbox, value => { bbox = value; });
      areaInput.placeholder = 'S,W,N,E';
      command(controls, 'load', () => {
        const bounds = parseBounds(bbox);
        if (!bounds) return problem('Enter four ordered decimal degrees within latitude and longitude limits.');
        area = bounds;
        follow = logOpen = false;
        notice = 'Camera preview · ' + bbox;
        resetView();
      }, null, () => ({ bbox }));
      const local = line(page);
      add(local, 'h3', 'Local GPS log and heatmap');
      const blocked = reason('log');
      input(local, 'Full local path', log, value => {
        log = value;
        if (logOpen) {
          logOpen = false;
          focusKey = 'Full local path';
          resetView();
        }
      }, blocked);
      command(local, 'log', () => {
        retried = false;
        notice = reviewLog();
        if (!logOpen) return problem(notice);
        resetView();
      }, null, () => ({ file: log }));
      command(local, 'clear', () => {
        log = notice = '';
        logOpen = false;
        resetView();
      });
      add(local, 'span', blocked || 'GeoJSON · 16 MiB · 5,000 features · Fixture names only.', 'ws-secondary ws-status');
    }

    function tools() {
      const title = line(page);
      add(title, 'h2', 'Map');
      for (const key of ['layers', 'cameras']) {
        const tab = command(title, key, () => {
          panel = key;
          notice = '';
          resetView();
        });
        tab.setAttribute('aria-pressed', key === panel);
      }
      command(title, 'split', () => { linked = !linked; pane = 'Map'; render(); })
        .setAttribute('aria-pressed', linked);
      add(title, 'span', 'Synthetic fixture · Offline simulation', 'ws-warning');
      const controls = line(page);
      if (panel === 'layers' && !hasPreview()) {
        choice(controls, 'Session', [['', 'All sessions'], ...data.geo.sessions.map(s => [s.id, s.id])],
          session, value => { session = value; notice = ''; resetView(); });
        choice(controls, 'Layer', [['', 'All layers'], ...Object.entries(layers).filter(([id]) => id !== 'camera')],
          layer, value => { layer = value; notice = ''; resetView(); });
      }
      choice(controls, 'Provider', [['outline', 'Offline outline'], ['grid', 'Grid only'],
        ...(data.providers || []).map(p => [p.id, p.label])], provider, value => { provider = value; render(); });
      command(controls, 'zoom-in', () => {
        center = grid.state().page.find(p => p.id === selected && valid(p)) || center;
        zoom++;
        render();
      }, zoom >= 8 && 'Maximum zoom.');
      command(controls, 'zoom-out', () => { zoom--; render(); }, zoom <= -2 && 'Minimum zoom.');
      command(controls, 'fit', () => { center = null; zoom = 0; render(); });
      command(controls, 'refresh', () => { notice = 'Refreshed synthetic snapshot.'; reload(); });
      if (!hasPreview() && !showingLog()) {
        const nav = line(page);
        choice(nav, 'Map GPS source', [['board', 'Connected board'], ['drive', 'Drive GPS'], ['off', 'Off']],
          source, value => { source = value; center = null; follow = false; reload(); });
        command(nav, 'center', () => { center = gps.fix; render(); }, !gps.fix && gps.text);
        add(nav, 'span', 'GPS: ' + gps.text, gps.fix ? 'ws-valid' : 'ws-warning');
      }
      if (panel === 'cameras') cameraControls();
      message = add(page, 'div', notice, 'geo-notice ws-status ws-warning');
      message.setAttribute('role', 'status');
    }

    function splitPanes() {
      const tabs = line(page);
      tabs.setAttribute('role', 'tablist');
      tabs.setAttribute('aria-label', 'Map split');
      const box = add(page, 'div', null, 'geo-split');
      const list = add(box, 'section');
      const bar = add(box, 'div', null, 'geo-divider');
      const map = add(box, 'section');
      bar.setAttribute('role', 'separator');
      bar.setAttribute('aria-orientation', 'vertical');
      bar.setAttribute('aria-label', 'Records width');
      bar.tabIndex = 0;
      bar.dataset.key = 'width';
      bar.title = 'Resize records. Double-click to reset.';
      const panes = [list, map];
      const names = ['Records', 'Map'];
      const buttons = names.map((name, i) => {
        panes[i].setAttribute('aria-label', name);
        const tab = button(tabs, name, () => { pane = name; arrange(); }, name);
        tab.setAttribute('role', 'tab');
        tab.onkeydown = event => {
          const index = { Home: 0, End: 1, ArrowLeft: 1 - i, ArrowRight: 1 - i }[event.key];
          if (index == null) return;
          event.preventDefault();
          buttons[index].click();
          buttons[index].focus();
        };
        return tab;
      });
      const style = doc.defaultView.getComputedStyle(box);
      const token = name => parseFloat(style.getPropertyValue('--ws-' + name));
      let bounds;
      function arrange() {
        bounds = linked && style.getPropertyValue('--ws-details-mode').trim() !== 'tabs' &&
          split.layout(box.clientWidth, ratio ?? token('packet-tree') / 100,
            token('list-min'), token('pane-min'), token('splitter-target'));
        tabs.hidden = !linked || !!bounds;
        bar.hidden = !bounds;
        panes.forEach((item, i) => {
          item.hidden = !bounds && (linked ? names[i] !== pane : !i);
          buttons[i].tabIndex = pane === names[i] ? 0 : -1;
          buttons[i].setAttribute('aria-selected', pane === names[i]);
          if (tabs.hidden) item.removeAttribute('role');
          else item.setAttribute('role', 'tabpanel');
        });
        list.style.flexBasis = bounds ? bounds.size + 'px' : '100%';
        if (!bounds) return;
        for (const [key, value] of [['min', bounds.min], ['max', bounds.max], ['now', bounds.size]]) {
          bar.setAttribute('aria-value' + key, value);
        }
      }
      function resize(size) {
        ratio = size == null ? null : clamp(size, bounds.min, bounds.max) / bounds.available;
        arrange();
        current.onEvent?.({ type: 'resize', documentId: current.documentId, revision: current.revision, ratio });
      }
      bar.onkeydown = event => {
        const step = token('splitter-step');
        const size = { ArrowLeft: bounds.size - step, ArrowRight: bounds.size + step,
          Home: bounds.min, End: bounds.max }[event.key];
        if (size == null) return;
        event.preventDefault();
        resize(size);
      };
      bar.ondblclick = () => resize(null);
      bar.onpointerdown = e => bar.setPointerCapture(e.pointerId);
      bar.onpointermove = e => {
        if (bounds && bar.hasPointerCapture(e.pointerId)) resize(e.clientX - box.getBoundingClientRect().left);
      };
      observer = new doc.defaultView.ResizeObserver(arrange);
      observer.observe(box);
      arrange();
      return { list, map };
    }

    function pointButton(parent, row, index) {
      const key = (parent.classList.contains('geo-plot') ? 'marker-' : 'row-') + row.id;
      const pick = button(parent, row.label || 'Unnamed', () => act('point', { record: String(row.id) }, () => {
        if (zoom && valid(row)) center = row;
        grid.select(start + index);
      }), key, reason('point'));
      pick.setAttribute('aria-pressed', selected === row.id);
      return pick;
    }

    function records(list, view) {
      const rows = view.page;
      const head = line(list);
      add(head, 'h3', showingLog() ? 'GPS log' : hasPreview() ? 'Preview' :
        panel === 'cameras' ? 'Cameras' : data.live ? 'Live records · Simulation' : 'Session records');
      add(head, 'span', view.matched + ' records', 'ws-secondary ws-status');
      if (!rows.length) return;
      const table = add(list, 'table', null, showingLog() ? 'geo-log' : '');
      table.setAttribute('role', 'grid');
      table.setAttribute('aria-label', 'Linked records');
      table.setAttribute('aria-rowcount', view.matched + 1);
      const header = add(add(table, 'thead'), 'tr');
      header.setAttribute('aria-rowindex', 1);
      const columns = showingLog() ? ['Point', 'GPS time (UTC)', 'Latitude', 'Longitude'] :
        ['Point', 'Layer', 'Position', 'Count'];
      columns.forEach((name, i) => add(header, 'th', name, i >= 2 ? 'ws-number' : ''));
      const body = add(table, 'tbody');
      const active = Math.max(0, rows.findIndex(p => p.id === selected));
      rows.forEach((row, i) => {
        const tr = add(body, 'tr');
        tr.setAttribute('aria-selected', row.id === selected);
        tr.setAttribute('aria-rowindex', start + i + 2);
        const cell = add(tr, 'td');
        const pick = pointButton(cell, row, i);
        pick.textContent = (i + 1) + ' · ' + pick.textContent;
        pick.tabIndex = i === active ? 0 : -1;
        tr.onclick = e => { if (!pick.contains(e.target)) pick.click(); };
        tr.onkeydown = e => {
          if (e.ctrlKey || e.altKey || e.metaKey || e.shiftKey) return;
          const last = rows.length - 1;
          const target = { ArrowUp: Math.max(0, i - 1), ArrowDown: Math.min(last, i + 1),
            Home: 0, End: last, PageUp: 0, PageDown: last }[e.key];
          if (target == null) return;
          e.preventDefault();
          body.children[target].querySelector('button').click();
        };
        if (showingLog()) {
          add(tr, 'td', row.utc || 'Unknown', 'ws-data');
          add(tr, 'td', row.lat.toFixed(5), 'ws-number ws-data');
          add(tr, 'td', row.lon.toFixed(5), 'ws-number ws-data');
        } else {
          add(tr, 'td', layers[row.kind] || 'Unknown');
          add(tr, 'td', position(row), 'ws-number ws-data' + (valid(row) ? '' : ' ws-warning'));
          add(tr, 'td', row.count ?? 'Unknown', 'ws-number ws-data');
        }
      });
      const nav = line(list);
      function move(offset) {
        start = offset;
        selected = null;
        reload();
      }
      command(nav, 'previous', () => move(Math.max(0, start - pageSize())), !start && 'First page.');
      add(nav, 'span', (start + 1) + '–' + (start + rows.length) + ' of ' + view.matched);
      command(nav, 'next', () => move(start + rows.length), view.nextCursor == null && 'Last page.');
    }

    function chart(map, view) {
      const rows = view.page;
      const head = line(map);
      add(head, 'h3', showingLog() ? 'Local GPS heatmap' : 'Offline map');
      const tracks = tracksForView();
      const fix = hasPreview() || showingLog() ? null : gps.fix;
      const points = showingLog() ? logRows : [...rows, ...tracks.flatMap(track => track.points)];
      if (fix) points.push(fix);
      const count = rows.filter(valid).length;
      const merged = rows.every(row => Number.isInteger(row.count)) ?
        rows.reduce((sum, row) => sum + row.count - 1, 0) : 'Unknown';
      add(head, 'span', count + ' positioned · ' + merged + ' merged · ' + tracks.length +
        (tracks.length === 1 ? ' GPS track' : ' GPS tracks'),
        'ws-status ws-secondary');
      const outline = retried && showingLog() ? data.retryOutline : data.outline;
      const cache = data.providers?.find(p => p.id === provider);
      const bounds = extent(points, panel === 'cameras' && follow && !showingLog() ? fix : center, zoom);
      draw(map, bounds, rows, tracks, provider === 'grid' ? null : outline,
        showingLog() ? logRows : null, fix, selected, pointButton);
      const status = line(map);
      status.classList.add('ws-status');
      if (cache) add(status, 'span', 'No cached tiles · ' + cache.attribution, 'ws-warning');
      if (provider === 'grid') add(status, 'span', 'Grid only');
      else if (outline?.length) add(status, 'span', 'Synthetic outline');
      else {
        add(status, 'span', 'Outline unavailable · Grid only', 'ws-warning');
        if (showingLog()) command(status, 'retry', () => { retried = true; render(); });
      }
      if (showingLog()) add(status, 'span', 'Brighter squares contain more rows.');
      else if (panel === 'cameras') add(status, 'span',
        data.flock?.attribution || '© OpenStreetMap contributors · ODbL (via the Overpass API)');
      if (tracks.length) add(status, 'span', 'GPS track', 'geo-key');
      add(status, 'span', 'Zoom ×' + 2 ** zoom, 'ws-data');
    }

    function render() {
      const view = grid.state();
      if (view.status === 'loading') return;
      observer?.disconnect();
      page.replaceChildren();
      tools();
      if (view.status !== 'ready') {
        const empty = panel === 'cameras' ? 'No cameras in this area. Try another area.' :
          hasPreview() ? 'No points. Choose another preview layer.' : states.noRows;
        const state = view.status === 'noRows' ? empty : states[view.status] || states.unavailable;
        problem(notice && (showingLog() || (panel === 'cameras' && !follow && !area)) ? notice :
          [notice, state].filter(Boolean).join(' '));
      }
      const { list, map } = splitPanes();
      records(list, view);
      chart(map, view);
      const row = view.page.find(p => p.id === selected);
      const detail = line(page);
      detail.classList.add('geo-detail');
      detail.setAttribute('role', 'status');
      if (row) {
        list.querySelector('tr[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
        add(detail, 'h3', row.label || 'Unnamed');
        add(detail, 'span', 'Record ' + row.id + ' · ' + (row.session || layers[row.kind] || 'Unknown'));
        add(detail, 'span', position(row), 'ws-data');
        if (showingLog()) {
          add(detail, 'span', 'First seen (UTC) ' + (row.first || 'Unknown'));
          add(detail, 'span', 'Last seen (UTC) ' + (row.last || 'Unknown'));
          add(detail, 'span', 'GPS time (UTC) ' + (row.utc || 'Unknown'));
        } else add(detail, 'span', 'Count ' + (row.count ?? 'Unknown'));
      } else add(detail, 'span', selected != null ? 'Selection hidden.' : 'Select a record or a numbered point.');
      if (panel === 'layers') previewControls();
      const target = Array.from(page.querySelectorAll('[data-key]')).find(n => n.dataset.key === focusKey);
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: 'nearest' });
      focusKey = null;
    }

    function tracksForView() {
      if (panel === 'cameras') return [];
      if (hasPreview()) {
        const track = route === 'Drive' ? data.driveTrail : data.trails?.find(t => t.name === route);
        return preview !== 'wifi' && track ? [track] : [];
      }
      return (data.geo.tracks || []).filter(t => !session || t.session === session);
    }

    function pointsForView() {
      if (showingLog()) return logRows;
      if (panel === 'cameras') {
        if (follow && !gps.fix) { notice = 'Follow GPS paused · ' + gps.text; return []; }
        if (!follow && !area) { notice = 'Enter an area or follow GPS to load cameras.'; return []; }
        if (!data.flock?.cameras) { notice = 'Camera fixture unavailable. Retry with another area.'; return []; }
        const [s, w, n, e] = follow ? [gps.fix.lat - 0.02, gps.fix.lon - 0.02,
          gps.fix.lat + 0.02, gps.fix.lon + 0.02] : area;
        return data.flock.cameras.map((p, i) => ({ ...p, id: p.id ?? 'camera-' + i, kind: 'camera' }))
          .filter(p => valid(p) && p.lat >= s && p.lat <= n && p.lon >= w && p.lon <= e);
      }
      if (hasPreview()) {
        const points = data.surveys?.find(item => item.name === plotted)?.points || [];
        const trailRows = tracksForView().flatMap(t => t.points.map((p, i) => ({
          ...p, id: 'trail-' + i, kind: 'gps', label: 'Fix ' + (i + 1)
        })));
        return preview === 'gps' ? trailRows : [...points, ...trailRows];
      }
      return data.geo.points.filter(p => (!session || session === p.session) && (!layer || layer === p.kind));
    }

    const pageSize = () => showingLog() ? 25 : 128;

    function reload() {
      grid?.destroy();
      gps = gpsState(data.gps, source, data.drive?.position);
      const rows = pointsForView();
      const size = pageSize();
      if (start >= rows.length) start = 0;
      const total = !hasPreview() && panel === 'layers' ? data.geo.points.length : rows.length;
      grid = grids.createGrid({
        documentId: current.documentId, revision: current.revision, table: 'geo', schemaVersion: 1,
        rowKey: 'id', fields, keys: selected == null ? [] : [selected],
        post: async (_, q) => {
          const end = q.cursor + Math.min(size, q.limit);
          return { valid: true, revision: q.revision, requestRevision: q.requestRevision,
            page: rows.slice(q.cursor, end), total, matched: rows.length, nextCursor: end < rows.length ? end : null };
        },
        emit: event => current.onEvent?.(event)
      }, view => {
        selected = view.keys[0] ?? null;
        render();
      });
      grid.load({ start });
    }

    function update(next) {
      if (current && (next.documentId !== current.documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision || !page.parentNode)) return;
      focusKey = page.contains(doc.activeElement) ? doc.activeElement.dataset.key : null;
      grid?.destroy();
      observer?.disconnect();
      page.replaceChildren();
      data = next.fixture;
      logRows = [];
      current = { ...current, ...next, context: 'map', capabilities: {
        ...(next.capabilities ?? current?.capabilities), fixture: data?.synthetic === true
      } };
      notice = '';
      center = null;
      const denied = current.denied || !current.registry || data?.status === 'denied';
      const missing = data?.synthetic !== true || !Array.isArray(data.geo?.points) || !Array.isArray(data.geo?.sessions);
      let unavailable = states.unavailable;
      if (denied) unavailable = states.denied;
      else if (data?.synthetic === true) {
        unavailable = reason('open') || (current.connected === false ? states.stale : states[data.status]) ||
          (missing && states.unavailable);
      }
      if (unavailable) {
        selected = null;
        area = null;
        follow = listed = logOpen = false;
        plotted = route = survey = trail = log = bbox = '';
        add(page, 'p', unavailable, 'geo-line ws-warning').setAttribute('role', 'status');
        return;
      }
      if (reason('survey')) survey = plotted = '';
      if (reason('list')) listed = false;
      if (reason('trail')) trail = '';
      if (reason(route === 'Drive' ? 'drive' : 'trail')) route = '';
      if (reason('log') || !data.log) { logOpen = false; log = ''; }
      else if (logOpen) notice = reviewLog();
      if (reason('follow')) follow = false;
      if (reason('load')) area = null;
      if (session && !data.geo.sessions.some(s => s.id === session)) session = '';
      if (Object.hasOwn(next, 'recordId')) {
        selected = next.recordId;
        const index = pointsForView().findIndex(row => row.id === selected);
        start = Math.floor(Math.max(0, index) / pageSize()) * pageSize();
      }
      reload();
    }

    update(initial);
    return { update, destroy() {
      observer?.disconnect();
      grid?.destroy();
      page.remove();
    } };
  }

  return Object.freeze({ version: 1, mount, gpsState, parseBounds, localRows, extent });
});
