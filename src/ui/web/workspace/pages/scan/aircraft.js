(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(require('../../kit/grid.js'), require('../../kit/run-bar.js'));
  } else root.CCAircraft = factory(root.CCGrid, root.CCRunBar);
})(globalThis, function (grids, runs) {
  'use strict';

  const sources = {
    '': 'Configured source', auto: 'Automatic', external: 'Local feed', file: 'Local file',
    http: 'Local HTTP', readsb: 'readsb', dump1090: 'dump1090', rtl_adsb: 'rtl_adsb'
  };
  const formats = { track: 'Track CSV', avr: 'Frames AVR', geojson: 'GeoJSON' };
  const categories = {
    A1: 'Light', A2: 'Small', A3: 'Large', A4: 'Large with strong wake', A5: 'Heavy',
    A6: 'High performance', A7: 'Helicopter', B1: 'Glider', B2: 'Balloon or airship',
    B3: 'Parachutist', B4: 'Ultralight', B6: 'Drone', B7: 'Spacecraft', C1: 'Emergency vehicle',
    C2: 'Service vehicle', C3: 'Obstacle', C4: 'Obstacle', C5: 'Obstacle'
  };
  const codes = { 7500: 'Hijack', 7600: 'Radio failure', 7700: 'Emergency' };
  const unknown = 'Unknown';
  const number = Number.isFinite;
  const measure = (value, suffix, digits = 0) => number(value) ? value.toFixed(digits) + suffix : unknown;
  const age = (now, stamp) => number(stamp) && number(now) && now >= stamp ? Math.floor(now - stamp) : null;
  const label = (value, names) => Object.hasOwn(names, value) ? value + ' · ' + names[value] : value || unknown;
  const valid = p => number(p?.lat) && Math.abs(p.lat) <= 90 && number(p.lon) && Math.abs(p.lon) <= 180;

  function observation(row, now) {
    const seconds = age(now, row.pos_time);
    const located = row.position_valid === true && valid(row);
    const stale = row.stale === true || (seconds !== null && seconds > 60);
    const usable = located && !stale && seconds !== null;
    return {
      ...row, heard: age(now, row.last_seen), seconds,
      position: stale ? 'Stale position' : usable ? measure(seconds, ' s') : unknown,
      coordinates: located ? row.lat.toFixed(5) + ', ' + row.lon.toFixed(5) : unknown,
      range: usable && number(row.distance_km) ? row.distance_km : null,
      bearing: usable && row.bearing != null ? row.bearing : unknown
    };
  }

  function samples(rows) {
    return rows.map((p, i) => {
      const prior = rows[i - 1];
      const elapsed = number(p.time_utc) && number(prior?.time_utc) ? p.time_utc - prior.time_utc : null;
      const gap = p.gap_before === true || (i > 0 &&
        (!valid(prior) || !valid(p) || elapsed === null || elapsed <= 0 || elapsed > 120));
      return { ...p, gap, elapsed };
    });
  }

  function add(parent, tag, text, cls) {
    const node = parent.ownerDocument.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function button(parent, text, click, reason) {
    const node = add(parent, 'button', text);
    node.type = 'button';
    node.onclick = click;
    if (reason) {
      node.disabled = true;
      node.title = reason;
      node.setAttribute('aria-description', reason);
    }
    return node;
  }

  function diagram(parent, points, receiver) {
    const fixes = points.filter(valid);
    if (!fixes.length) return add(parent, 'p', 'No positions received for this aircraft.');
    const center = valid(receiver) ? receiver : fixes[0];
    const scale = Math.cos(center.lat * Math.PI / 180);
    const east = p => ((p.lon - center.lon + 540) % 360 - 180) * scale;
    const north = p => p.lat - center.lat;
    const extent = Math.max(...fixes.map(p => Math.hypot(east(p), north(p)))) || 1;
    const x = p => 100 + 90 * east(p) / extent;
    const y = p => 100 - 90 * north(p) / extent;
    function shape(target, tag, attrs) {
      const node = target.ownerDocument.createElementNS('http://www.w3.org/2000/svg', tag);
      for (const [name, value] of Object.entries(attrs)) node.setAttribute(name, value);
      target.append(node);
      return node;
    }
    const svg = shape(parent, 'svg', { viewBox: '0 0 200 200', role: 'img',
      'aria-label': 'North-up route. Breaks indicate gaps in reception.' });
    for (const r of [45, 90]) shape(svg, 'circle', { cx: 100, cy: 100, r, class: 'air-ring' });
    shape(svg, 'text', { x: 100, y: 10, 'text-anchor': 'middle' }).textContent = 'N';
    if (valid(receiver)) shape(svg, 'path', { d: 'M94 100h12M100 94v12', class: 'air-fix' });
    points.forEach((p, i) => {
      if (!valid(p)) return;
      const prev = points[i - 1];
      if (prev && !p.gap) shape(svg, 'line', { x1: x(prev), y1: y(prev), x2: x(p), y2: y(p) });
      shape(svg, 'circle', { cx: x(p), cy: y(p), r: 2, class: 'air-point' });
    });
    const last = fixes.at(-1);
    shape(svg, 'circle', { cx: x(last), cy: y(last), r: 4, class: 'air-last' });
    add(parent, 'div', (valid(receiver) ? 'Cross marks receiver.' : 'No receiver fix.') +
      ' Large dot marks last sample.', 'ws-secondary');
  }

  function table(parent, headings, rows, numeric = []) {
    const node = add(parent, 'table');
    const head = add(add(node, 'thead'), 'tr');
    headings.forEach((name, i) => {
      add(head, 'th', name, numeric.includes(i) ? 'ws-number' : '').scope = 'col';
    });
    const body = add(node, 'tbody');
    for (const row of rows) {
      const line = add(body, 'tr');
      row.forEach((value, i) => {
        const cell = add(line, 'td', null, numeric.includes(i) ? 'ws-number ws-data' : '');
        if (typeof value === 'function') value(cell);
        else cell.textContent = value ?? unknown;
      });
    }
  }

  function paginate(parent, title, start, count, total, change) {
    if (total <= count) return;
    const nav = add(parent, 'nav', null, 'air-bar');
    nav.setAttribute('aria-label', title);
    button(nav, 'Previous', () => change(start - count), !start && 'First page.');
    add(nav, 'span', (start + 1) + '–' + Math.min(start + count, total) + ' of ' + total);
    button(nav, 'Next', () => change(start + count), start + count >= total && 'Last page.');
  }

  const fields = [
    ['icao', 'ICAO', 'string'], ['callsign', 'Callsign', 'string'], ['range', 'Range', 'number', 'km'],
    ['heard', 'Heard', 'number', 's'], ['position', 'Position', 'string']
  ].map(([id, label, type, unit]) => ({ id, label, type, unit, nullable: id !== 'icao', cardinality: 'one' }));

  function mount(host, initial) {
    const page = add(host, 'section', null, 'aircraft');
    page.setAttribute('aria-label', 'Scan / Aircraft');
    const { documentId } = initial;
    let current = { revision: -1 };
    let grid, bar, dialog, status, notice, actions, list, details, library, requestArea;
    let selected, source, viewer, capture;
    let routeOpen = false, filesOpen = false, nearest = false, destroyed = false;
    let pointStart = 0, fileStart = 0, serial = 0;
    const descriptor = name => current.registry.commands.find(item => item.id === 'aircraft.' + name);
    const reason = name => current.registry.reason('aircraft.' + name, current);

    function resolve(name, request) {
      const id = 'aircraft.' + name;
      const event = Object.freeze({ id, request: Object.freeze(request), documentId,
        registryRevision: current.registry.revision, revision: current.revision });
      if (current.registry.resolve(event, current).handler !== id) throw Error('Invalid aircraft handler');
      return event;
    }

    function action(parent, name, request, apply, options = {}) {
      const item = descriptor(name);
      if (!item?.roles.includes(current.role) || !item.hosts.includes(current.host)) return;
      const review = item.confirmation === 'required';
      const text = (options.label || item.label) + (review ? ' · ' + item.dangerClass.join(', ') : '');
      const snapshot = current;
      const control = button(parent, text, () => {
        if (destroyed || snapshot !== current || control.disabled || dialog.open || reason(name)) return;
        const event = resolve(name, request);
        if (!review) return apply(event);
        dialog.replaceChildren();
        const stop = button(dialog, 'STOP ALL', () => {
          dialog.close();
          current.stopAll();
        }, !current.stopAll && 'Emergency handler unavailable.');
        stop.className = 'ws-danger';
        add(dialog, 'h2', text);
        add(dialog, 'p', options.consequence);
        add(dialog, 'p', 'Synthetic fixture · Revision ' + event.revision + ' · ' + JSON.stringify(request), 'ws-data');
        const buttons = add(dialog, 'div', null, 'air-bar');
        const cancel = button(buttons, 'Cancel', () => dialog.close());
        button(buttons, text, () => {
          if (!dialog.open || destroyed || snapshot !== current || reason(name)) return;
          dialog.close();
          apply(resolve(name, request));
        }).className = 'ws-danger';
        dialog.showModal();
        cancel.focus();
      }, reason(name) || options.blocked);
      if (review) control.className = 'ws-danger';
      if (options.key) {
        control.setAttribute('aria-keyshortcuts', options.key);
        add(control, 'kbd', options.key).setAttribute('aria-hidden', 'true');
      }
      if (options.expanded != null) control.setAttribute('aria-expanded', options.expanded);
      return control;
    }

    function controls() {
      const { state, file } = current.fixture;
      const offline = current.connected === false;
      const blocked = offline && 'Reconnect to change the viewer.';
      status.textContent = ['Synthetic fixture', file ? 'Offline record · ' + file : 'Viewer simulation',
        current.role === 'viewer' && 'Read only', offline && 'Stale snapshot · Reconnect to refresh',
        state.detail, source, state.shared ? 'Shared with drive' : state.drive && 'Drive feed']
        .filter(Boolean).join(' · ');
      actions.replaceChildren();
      if (!file) {
        if (bar && !viewer) {
          const start = descriptor(state.drive ? 'join' : 'start');
          button(actions, start.label, () => {
            if (bar.job) bar.reload(0);
            bar.start();
          }, blocked || bar.error);
        }
        if (viewer) action(actions, 'close', {}, () => {
          if (bar?.active) bar.stop();
          else closeViewer();
        }, { blocked });
        const active = capture.active;
        action(actions, active ? 'finish' : 'capture', { on: !active }, () => {
          capture = active ? { active: false } : { active: true, name: 'Sample capture' };
          notice.textContent = active ? 'Simulation finished. No file saved.' : 'Simulating capture in memory.';
          controls();
          actions.querySelector('[aria-keyshortcuts="S"]')?.focus();
        }, { key: 'S', blocked: blocked || (!viewer && 'Start the viewer first.'),
          consequence: 'Simulate recording from ' + (source || 'the selected source') + '. No files will be written.' });
      }
      action(actions, 'captures', {}, () => {
        filesOpen = !filesOpen;
        controls();
        showFiles();
        actions.querySelector('[aria-keyshortcuts="L"]').focus();
      }, { key: 'L', expanded: filesOpen });
      if (!file) add(actions, 'span', capture.active ?
        [capture.name, measure(capture.points, ' points'), measure(capture.frames, ' frames'),
          measure(capture.bytes, ' bytes')].join(' · ') :
        capture.reason || 'Closing the viewer finishes an active capture.', capture.reason ? 'ws-warning' : 'ws-secondary');
    }

    function closeViewer() {
      viewer = false;
      capture = { active: false };
      source = '';
      if (!bar) composer(requestArea);
      notice.textContent = 'Viewer simulation closed. No file saved.';
      controls();
    }

    function composer(parent) {
      const join = current.fixture.state.drive;
      const name = join ? 'join' : 'start';
      const item = descriptor(name);
      if (!item?.roles.includes(current.role)) return;
      if (viewer || reason(name) || reason('close') || current.connected === false) {
        const why = reason(name) || reason('close') || 'Reconnect to start the viewer.';
        if (!viewer) button(parent, item.label, null, why);
        return;
      }
      const options = join ? ['auto'] : Object.keys(sources);
      bar = runs.mount(parent, {
        documentId, revision: current.revision, descriptor: { ...item,
          fields: [{ id: 'source', label: 'Source', options }] },
        inputs: { source: options[0] }, copy: current.copy, save: current.save, stopAll: current.stopAll,
        adapter: {
          validate: ({ inputs }) => options.includes(inputs.source) && !reason(name) && !reason('close'),
          submit({ inputs, revision }) {
            resolve(name, inputs);
            viewer = true;
            source = sources[inputs.source];
            const key = { documentId, revision, runId: 'simulation-' + (++serial) };
            bar.update({ ...key, state: 'running', startedAt: Date.now() });
            for (const frame of current.fixture.frames || []) {
              bar.append({ ...key, channel: frame.channel, ...(frame.loss ?
                { loss: frame.loss, count: frame.count } : { bytes: new TextEncoder().encode(frame.text) }) });
            }
            notice.textContent = 'Viewer simulation running.';
            controls();
          },
          cancel(event) {
            resolve('close', {});
            closeViewer();
            bar.update({ ...event, state: 'completed' });
          }
        }
      });
      for (const option of parent.querySelectorAll('.rb-form option')) {
        option.value = option.textContent;
        option.textContent = sources[option.value];
      }
      bar.subscribe(change => { if (change !== 'output') controls(); });
    }

    function showFiles() {
      library.replaceChildren();
      library.hidden = !filesOpen;
      if (!filesOpen) return;
      add(library, 'h2', 'Local captures');
      const files = current.fixture.captures;
      if (!files) return add(library, 'p', 'Captures unavailable. Load a fixture with saved files.');
      if (!files.length) return add(library, 'p', 'No saved captures.');
      const preview = add(library, 'div');
      table(library, ['Capture', 'Bytes', 'Files'], files.slice(fileStart, fileStart + 7).map(file => [
        file.stem, file.bytes, cell => {
          const buttons = add(cell, 'div', null, 'air-bar');
          const { stem, types } = file;
          for (const kind of Object.keys(formats)) {
            if (!types.includes(kind) && !(kind === 'geojson' && types.includes('track'))) continue;
            action(buttons, 'file', { stem, kind }, () => {
              preview.replaceChildren();
              add(preview, 'h3', 'Offline record · ' + stem + ' · ' + formats[kind]);
              add(preview, 'pre', file.contents?.[kind] ?? 'File unavailable. Check the fixture.');
            }, { label: formats[kind] });
          }
          if (!current.fixture.file) action(buttons, 'delete', { stem, confirm: true }, () => {
            notice.textContent = 'Delete · ERASES · Simulated for ' + stem + '. No files changed.';
          }, { consequence: 'Delete all local files for ' + stem + '? This simulation keeps the files.',
            blocked: current.connected === false && 'Reconnect to review this capture.' });
        }
      ]), [1]);
      paginate(library, 'Local captures', fileStart, 7, files.length, start => {
        fileStart = start;
        showFiles();
      });
    }

    function showRoute(parent, route) {
      add(parent, 'h3', 'North-up route');
      if (!route) return add(parent, 'p', 'Route unavailable. Choose a record with samples.');
      const points = samples(route.rows);
      const gaps = points.filter(p => p.gap).length;
      if (gaps) add(parent, 'div', gaps + (gaps === 1 ? ' time gap' : ' time gaps') +
        ' · No positions inferred across gaps.', 'air-note ws-warning');
      const layout = add(parent, 'div', null, 'air-route');
      diagram(add(layout, 'div', null, 'air-plot'), points, route.receiver);
      if (!points.length) return;
      const history = add(layout, 'section');
      add(history, 'h3', 'Sampled positions · newest first');
      const visible = points.reverse().slice(pointStart, pointStart + 8);
      table(history, ['Age', 'Altitude', 'Range'], visible.map(p => [
        cell => {
          add(cell, 'span', measure(age(current.fixture.now, p.time_utc), ' s'));
          if (p.gap) add(cell, 'div', 'Time gap' + (p.elapsed > 0 ? ' · ' + p.elapsed + ' s' : ''), 'ws-warning');
        }, measure(p.alt_ft, ' ft'), measure(p.distance_km, ' km', 1)
      ]), [0, 1, 2]);
      paginate(history, 'Sampled positions', pointStart, 8, points.length, start => {
        pointStart = start;
        showDetails();
      });
    }

    function showDetails() {
      details.replaceChildren();
      const { rows, routes, now } = current.fixture;
      const row = rows.find(a => a.icao === selected);
      if (!row) return add(details, 'p', selected ? 'Aircraft no longer listed. Select another aircraft.' :
        'Select an aircraft to see details.');
      const a = observation(row, now);
      const route = routes?.[a.icao];
      const heading = add(details, 'div', null, 'air-bar air-head');
      add(heading, 'h2', a.icao + ' · ' + (a.callsign || unknown));
      const toggle = action(heading, 'route', { icao: a.icao }, () => {
        routeOpen = !routeOpen;
        showDetails();
        details.querySelector('button').focus();
      }, { key: 'R', expanded: routeOpen, label: routeOpen ? 'Hide route' : undefined });
      if (a.position === 'Stale position') add(details, 'div',
        'Stale position · ' + (a.seconds === null ? 'Age unknown' : measure(a.seconds, ' s') + ' old') +
        ' · Current range and bearing unknown.', 'air-note ws-warning');
      if (routeOpen && toggle && !toggle.disabled) showRoute(details, route);
      const track = a.gs_kt !== 0 && number(a.track_deg);
      const headingValue = track ? a.track_deg : a.mag_heading_deg;
      const compass = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
      const facts = [
        ['Last position', a.coordinates], ['Position age', measure(a.seconds, ' s')],
        ['Distance', measure(a.range, ' km', 1)], ['Bearing', a.bearing],
        ['Source', a.source || unknown], ['Category', label(a.category, categories)],
        ['Squawk', label(a.squawk, codes)], ['Messages', a.messages],
        ['Barometric altitude', measure(a.alt_baro_ft, ' ft')], ['GNSS altitude', measure(a.alt_geom_ft, ' ft')],
        ['Ground speed', measure(a.gs_kt, ' kt')], ['Airspeed', measure(a.airspeed_kt, ' kt')],
        [track ? 'Track' : 'Magnetic heading', number(headingValue) ?
          Math.round(headingValue) % 360 + '° ' + compass[Math.round(headingValue / 45) % 8] : unknown],
        ['Vertical rate', a.vert_rate_fpm === 0 ? 'Level' : measure(a.vert_rate_fpm, ' ft/min')],
        ['First heard', measure(age(now, a.first_seen), ' s')], ['Last heard', measure(a.heard, ' s')],
        ['Peak signal', measure(a.rssi_strongest, ' dBFS', 1)], ['Weakest signal', measure(a.rssi_weakest, ' dBFS', 1)],
        ['Total positions', a.placements], ['Retained positions', route?.positions]
      ];
      const data = add(details, 'dl');
      for (const [name, value] of facts) {
        const pair = add(data, 'div');
        add(pair, 'dt', name);
        add(pair, 'dd', value ?? unknown, 'ws-data');
      }
    }

    function showList(view) {
      const focus = list.contains(host.ownerDocument.activeElement) ? host.ownerDocument.activeElement.dataset.icao : null;
      list.replaceChildren();
      const heading = add(list, 'div', null, 'air-bar air-head');
      add(heading, 'h2', current.fixture.file ? 'Aircraft' : 'Live aircraft · Simulation');
      action(heading, 'sort', { nearest: !nearest }, () => {
        nearest = !nearest;
        grid.load({ sort: order() }).then(() => list.querySelector('button')?.focus());
      }, { label: nearest ? 'Latest first' : undefined });
      if (view.status !== 'ready') {
        const states = { loading: 'Loading aircraft…', noRows: 'No aircraft heard yet.',
          noMatches: 'No matches. Clear the filter.', stale: 'Stale list. Reload the fixture.',
          denied: 'Access denied. Check your role.', failed: 'Could not load aircraft. Check the fixture.' };
        return add(list, 'p', states[view.status] || 'Aircraft unavailable. Select another fixture.');
      }
      table(list, fields.map(f => f.label), view.page.map((a, index) => [
        cell => {
          const pick = button(cell, a.icao, () => grid.select(view.start + index));
          pick.dataset.icao = a.icao;
          pick.setAttribute('aria-pressed', a.icao === selected);
          if (selected === a.icao) cell.parentElement.className = 'air-selected';
          if (focus === a.icao) pick.focus();
        }, a.callsign || unknown, measure(a.range, ' km', 1), measure(a.heard, ' s'),
        cell => add(cell, 'span', a.position, a.position === 'Stale position' ? 'ws-warning' : '')
      ]), [2, 3]);
      paginate(list, 'Aircraft', view.start, 7, view.total, start => grid.load({ start }));
      const dropped = current.fixture.dropped;
      add(list, 'div', [view.total + ' aircraft', measure(dropped, ' retired'),
        nearest ? 'Nearest first' : 'Latest first'].join(' · '), 'air-note ws-secondary');
    }

    function order() {
      return nearest ? [{ id: 'range', direction: 'asc' }] : [{ id: 'heard', direction: 'asc' }];
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      dialog?.close();
      bar?.destroy();
      grid?.destroy();
      bar = grid = null;
      page.replaceChildren();
      const fixture = next.fixture;
      current = { ...current, ...next, context: 'aircraft' };
      const open = current.registry && descriptor('open');
      const denied = current.denied || current.status === 'denied' ||
        (open && (!open.roles.includes(current.role) || !open.hosts.includes(current.host)));
      if (denied || !open || fixture?.synthetic !== true || !Array.isArray(fixture.rows) || !fixture.state) {
        selected = null;
        return add(page, 'p', denied ? 'Access denied. Check your role.' :
          !open ? 'Aircraft is not connected in this build.' :
          'Aircraft unavailable. Select a synthetic fixture.', 'ws-warning');
      }
      current.capabilities = { ...current.capabilities, fixture: true };
      if (reason('open')) return add(page, 'p', reason('open'));
      resolve('open', {});
      viewer = fixture.state.viewer === true;
      source = fixture.state.source;
      capture = fixture.state.capture || { active: false };
      fileStart = pointStart = 0;
      if (!fixture.rows.some(row => row.icao === selected)) {
        selected = null;
        routeOpen = false;
      }
      dialog = add(page, 'dialog');
      dialog.setAttribute('aria-label', 'Review aircraft action');
      status = add(page, 'div', null, 'air-note ws-warning');
      status.setAttribute('role', 'status');
      actions = add(page, 'div', null, 'air-bar');
      if (!fixture.file) {
        requestArea = add(page, 'div');
        composer(requestArea);
      }
      notice = add(page, 'div', '', 'air-note');
      notice.setAttribute('role', 'status');
      library = add(page, 'section');
      const columns = add(page, 'div', null, 'air-columns');
      list = add(columns, 'section');
      details = add(columns, 'section');
      controls();
      showFiles();
      showDetails();
      const rows = fixture.rows.map(row => observation(row, fixture.now));
      grid = grids.createGrid({
        documentId, revision: current.revision, table: 'aircraft', rowKey: 'icao', fields,
        schemaVersion: 1, sort: order(), keys: selected ? [selected] : [],
        post(path, query) {
          const sorted = rows.slice().sort((a, b) =>
            (query.sort[0].id === 'range' && (a.range ?? Infinity) - (b.range ?? Infinity)) ||
            (a.heard ?? Infinity) - (b.heard ?? Infinity) || a.icao.localeCompare(b.icao));
          const start = query.cursor ?? 0;
          return { valid: true, revision: query.revision, requestRevision: query.requestRevision,
            matched: rows.length, total: rows.length, page: sorted.slice(start, start + 7),
            nextCursor: start + 7 < rows.length ? start + 7 : null };
        },
        emit: event => current.onEvent?.(event)
      }, view => {
        if (view.status === 'ready' && selected !== view.keys[0]) {
          selected = view.keys[0];
          pointStart = 0;
        }
        showList(view);
        if (view.status === 'ready') showDetails();
      });
      grid.load();
    }

    page.onkeydown = e => {
      if (e.defaultPrevented || e.isComposing || e.altKey || e.metaKey || e.repeat || !grid) return;
      if (dialog.open) {
        if (e.ctrlKey && e.shiftKey && e.key === 'F12') {
          dialog.close();
          current.stopAll?.();
          e.preventDefault();
        }
        return;
      }
      if (e.ctrlKey || e.target.closest('input,select,textarea,[contenteditable]')) return;
      const shortcut = { s: 'S', l: 'L', r: 'R' }[e.key.toLowerCase()];
      if (shortcut) {
        e.preventDefault();
        page.querySelector('[aria-keyshortcuts="' + shortcut + '"]')?.click();
      } else if (e.key === 'F5' && bar) {
        e.preventDefault();
        if (e.shiftKey) bar.stop();
        else bar.start();
      } else if (e.target.dataset.icao) {
        const buttons = Array.from(list.querySelectorAll('[data-icao]'));
        const i = buttons.indexOf(e.target);
        const index = { ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: buttons.length - 1 }[e.key];
        if (index == null) return;
        e.preventDefault();
        buttons[index]?.focus();
      }
    };
    update(initial);
    return { update, destroy() {
      destroyed = true;
      dialog?.close();
      grid?.destroy();
      bar?.destroy();
      page.remove();
    } };
  }

  return Object.freeze({ version: 1, mount, observation, samples });
});
