(function (root) {
  'use strict';

  const files = {
    cameras: ['Open Flock scan (cameras.geojson)', 'cameras.geojson'],
    folder: ['Open data folder', 'Synthetic recordings'],
    export: ['Export cameras to CSV', 'cameras.csv'],
    osm: ['Import from OSM', 'The current map bounds would be shared with OpenStreetMap.'],
    wardrive: ['Import wardrive log', 'wardrive.csv'],
    save: ['Save drive trail', 'trail.geojson'],
    load: ['Load drive trail', 'trail.geojson']
  };
  const layers = ['world', 'flock', 'wifi', 'trail', 'streets', 'location', 'follow', 'unload'];
  const catalog = {
    pages: ['map'], contexts: ['map'], roles: ['operator', 'viewer'], capabilities: ['fixture', 'local'],
    handlers: ['view', 'recording', 'reset', 'center', 'pan', 'in', 'out', 'refresh', 'start',
      'stop', 'online', ...layers, ...Object.keys(files)].map(key => 'trails.' + key)
  };

  function positioned(point) {
    return Number.isFinite(point?.lat) && Math.abs(point.lat) <= 90 &&
      Number.isFinite(point.lon) && Math.abs(point.lon) <= 180 &&
      (point.sure === undefined || point.sure === true) &&
      (point.quality === undefined || ['2d', '3d', 'dgps'].includes(point.quality)) &&
      (point.reason === undefined || point.reason === 'placed');
  }

  const timed = p => Number.isFinite(p.time) && p.time >= 0 && p.time < 253402300800;
  const clock = seconds => new Date(seconds * 1000).toISOString().slice(11, 19);

  function analyze(track) {
    const segments = [], gaps = [];
    let previous, bounds = null, placed = 0, resets = 0, untimed = 0;
    for (const point of track.points) {
      if (!positioned(point)) {
        previous = null;
        continue;
      }
      placed++;
      const { lat, lon, time } = point;
      if (!bounds) bounds = [lat, lon, lat, lon];
      bounds[0] = Math.min(bounds[0], lat);
      bounds[1] = Math.min(bounds[1], lon);
      bounds[2] = Math.max(bounds[2], lat);
      bounds[3] = Math.max(bounds[3], lon);
      if (!timed(point)) untimed++;
      let split = !previous || track.snapshot_only || !timed(point) || !timed(previous);
      if (!split) {
        const seconds = time - previous.time;
        if (seconds > 30) gaps.push({ from: previous.time, to: time, seconds });
        if (seconds < 0) resets++;
        split = seconds > 30 || seconds < 0 || Math.abs(lon - previous.lon) > 180;
      }
      if (split) segments.push([]);
      segments.at(-1).push(point);
      previous = point;
    }
    const total = Number.isSafeInteger(track.total) && track.total >= track.points.length
      ? track.total : null;
    return { segments, gaps, bounds, placed, total, resets, untimed,
      unplaced: track.points.length - placed };
  }

  function add(parent, tag, text, style) {
    const node = parent.ownerDocument.createElement(tag);
    if (text != null) node.textContent = text;
    if (style) node.className = style;
    parent.append(node);
    return node;
  }

  function shape(parent, tag, attributes) {
    const el = parent.ownerDocument.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attributes)) el.setAttribute(key, value);
    parent.append(el);
    return el;
  }

  function draw(svg, data, track, show, zoom) {
    svg.replaceChildren();
    if (!data.bounds) return;
    const [south, west, north, east] = data.bounds;
    const scale = Math.max((east - west) / 320, (north - south) / 120, 0.000001);
    const x = p => 180 + (p.lon - (west + east) / 2) / scale;
    const y = p => 72 - (p.lat - (south + north) / 2) / scale;
    function line(points, style) {
      shape(svg, 'polyline', { class: style, points: points.map(p => x(p) + ',' + y(p)).join(' ') });
    }
    function dot(p, style, r, title) {
      const mark = shape(svg, 'circle', { class: style, cx: x(p), cy: y(p), r: r / zoom });
      shape(mark, 'title', {}).textContent = title;
    }
    for (const key of ['world', 'streets']) {
      if (!show[key]) continue;
      for (const path of track[key] || []) {
        if (path.every(positioned)) line(path, 'trail-' + key);
      }
    }
    if (show.trail) {
      for (const part of data.segments) {
        if (part.length > 1) line(part, 'trail-run');
        for (const p of part) {
          const end = p === part[0] || p === part.at(-1);
          dot(p, end ? 'trail-end' : 'trail-fix', end ? 3 : 2,
            (timed(p) ? clock(p.time) + ' UTC' : 'Unknown time') + ' · ' + p.lat + ', ' + p.lon);
        }
      }
    }
    if (show.flock) {
      for (const p of track.cameras || []) {
        if (positioned(p)) dot(p, p.count > 1 ? 'trail-many' : 'trail-one',
          p.count > 1 ? 4 : 3, 'Camera · Sightings ' + (p.count ?? 'Unknown'));
      }
    }
    if (show.wifi) {
      for (const p of track.wifi || []) {
        if (positioned(p)) shape(svg, 'rect', { class: 'trail-wifi', x: x(p) - 3 / zoom,
          y: y(p) - 3 / zoom, width: 6 / zoom, height: 6 / zoom });
      }
    }
    if (show.location && positioned(track.gps)) dot(track.gps, 'trail-gps', 6, 'My location (GPS)');
    return positioned(track.gps) ? [x(track.gps), y(track.gps)] : null;
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const page = add(host, 'section', null, 'trails');
    if (!host.closest('[data-workspace]')) page.dataset.workspace = '';
    page.setAttribute('aria-label', 'Trails');
    const { documentId } = context;
    const show = { world: true, flock: true, wifi: true, trail: true, streets: true,
      location: false, follow: false, unload: true };
    let current, dialog, disposed = false;
    let revisionEvents;
    function close() {
      dialog?.close();
      dialog = null;
    }
    function update(next) {
      if (disposed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= (current?.revision ?? -1)) return;
      close();
      revisionEvents?.abort();
      revisionEvents = new AbortController();
      current = { ...current, ...next, fixture: next.fixture };
      const state = current;
      const { fixture, revision, registry } = state;
      page.replaceChildren();
      if (state.theme) page.dataset.theme = state.theme;
      if (state.density) page.dataset.density = state.density;
      const notice = text => add(page, 'p', text, 'trail-bar ws-warning').setAttribute('role', 'status');
      if (state.denied || !catalog.roles.includes(state.role) || fixture?.status === 'denied') {
        return notice('Access denied. Check your workspace role.');
      }
      if (!state.capabilities?.fixture || fixture?.synthetic !== true || !registry) {
        return notice('Trails unavailable. Load a synthetic recording.');
      }
      if (fixture.documentId !== documentId || fixture.revision !== revision || fixture.status === 'stale') {
        return notice('Stale trail. Reload the recording.');
      }

      const commands = new Map(registry.commands.map(item => [item.id, item]));
      const reason = key => registry.reason('trails.' + key, state);
      function resolve(key, request = {}) {
        const id = 'trails.' + key;
        if (disposed || current !== state || reason(key)) return false;
        return registry.resolve({ id, request, documentId, revision,
          registryRevision: registry.revision }, state).handler === id;
      }
      if (!resolve('view')) return notice(reason('view') || 'Trails unavailable.');
      const label = key => {
        const item = commands.get('trails.' + key);
        return item.label + (item.confirmation === 'required' ? ' · ' + item.dangerClass.join(' · ') : '');
      };
      function button(parent, key, act, inputs = () => ({})) {
        const item = commands.get('trails.' + key);
        const node = add(parent, 'button', label(key), item.confirmation === 'required' ? 'ws-danger' : '');
        if (reason(key)) {
          node.disabled = true;
          node.title = reason(key);
          node.setAttribute('aria-description', node.title);
        }
        node.onclick = () => {
          const request = inputs();
          if (resolve(key, request)) act(request);
        };
        return node;
      }
      const bar = add(page, 'div', null, 'trail-bar trail-head');
      add(bar, 'h2', label('view'));
      add(bar, 'strong', 'Synthetic fixture · Offline', 'ws-warning');
      if (fixture.status === 'loading') return notice('Loading trails…');
      if (fixture.status === 'failed') return notice('Loading failed. Retry the recording.');
      if (fixture.status === 'unavailable' || !Array.isArray(fixture.tracks) ||
          fixture.tracks.some(row => !Array.isArray(row?.points))) {
        return notice('Tracks unavailable. Reload the recording.');
      }
      if (fixture.status === 'no_matches') return notice('No matches. Clear the filter.');
      if (!fixture.tracks.length) return notice('No trails. Choose another recording.');

      function choice(parent, title, values) {
        const select = add(add(parent, 'label', title), 'select');
        for (const value of values) add(select, 'option', value);
        return select;
      }
      const recording = choice(bar, label('recording'), fixture.tracks.map(row => row.session || 'Unknown'));
      recording.disabled = !!reason('recording');
      const count = add(bar, 'span', '', 'ws-data');
      const work = add(page, 'div', null, 'trail-work');
      const plot = add(work, 'div');
      const tools = add(plot, 'div', null, 'trail-bar');
      const svg = shape(plot, 'svg', { role: 'img', tabindex: 0, 'aria-label': 'Trail map' });
      const empty = add(plot, 'p', 'No position. Choose a recording with a GPS fix.', 'trail-empty ws-warning');
      add(plot, 'p', 'Drag or use arrows to pan. Scroll or use + and − to zoom. Home resets the view.',
        'trail-bar ws-secondary');
      const legend = add(plot, 'div', null, 'trail-bar trail-legend');
      const info = add(work, 'section', null, 'trail-info');
      add(info, 'h3', 'Trail bounds');
      const bounds = add(info, 'div', null, 'trail-block ws-data');
      add(info, 'h3', 'Continuity');
      const gaps = add(info, 'div', null, 'trail-block');
      gaps.setAttribute('role', 'status');
      add(info, 'h3', 'Map layers');
      const checks = add(info, 'div', null, 'trail-block trail-checks');
      let track, data, center, drag;
      let zoom = 1, cx = 180, cy = 72;
      function frame() {
        const width = 360 / zoom, height = 144 / zoom;
        svg.setAttribute('viewBox', [cx - width / 2, cy - height / 2, width, height].join(' '));
      }
      function reset(follow = false) {
        cx = 180;
        cy = 72;
        zoom = 1;
        frame();
        paint(follow);
      }
      function locate() {
        if (center) {
          [cx, cy] = center;
          frame();
        }
      }
      const toggles = {};
      function paint(follow = true) {
        const hasFix = positioned(track.gps) && !!data.bounds;
        toggles.location.disabled = !hasFix || !!reason('location');
        toggles.follow.disabled = !hasFix || !show.location || !!reason('follow');
        centerButton.disabled = !hasFix || !show.location || !!reason('center');
        gpsHint.textContent = !hasFix ? 'No GPS position.' :
          !show.location ? 'Enable My location to follow or center.' : '';
        if (show.unload && doc.hidden) {
          svg.replaceChildren();
          return;
        }
        center = draw(svg, data, track, show, zoom);
        if (follow && show.location && show.follow) locate();
      }
      for (const key of layers) {
        const row = add(checks, 'label');
        const box = toggles[key] = add(row, 'input');
        box.type = 'checkbox';
        box.checked = show[key];
        box.disabled = !!reason(key);
        row.append(label(key));
        box.onchange = () => {
          if (resolve(key, { enabled: box.checked })) show[key] = box.checked;
          box.checked = show[key];
          if (!show.location) toggles.follow.checked = show.follow = false;
          paint();
        };
      }
      const gpsHint = add(info, 'p', '', 'trail-block ws-secondary');
      function magnify(factor) {
        zoom = Math.min(16, Math.max(0.25, zoom * factor));
        paint(false);
        frame();
      }
      const zoomIn = button(tools, 'in', () => magnify(2));
      const zoomOut = button(tools, 'out', () => magnify(0.5));
      const home = button(tools, 'reset', () => reset());
      const centerButton = button(tools, 'center', locate);
      function pan(x, y) {
        if (!resolve('pan', { x, y })) return;
        cx += x / zoom;
        cy += y / zoom;
        frame();
      }
      svg.onkeydown = event => {
        if (event.ctrlKey || event.altKey || event.metaKey) return;
        const arrows = { ArrowLeft: [-8, 0], ArrowRight: [8, 0], ArrowUp: [0, -8], ArrowDown: [0, 8] };
        if (Object.hasOwn(arrows, event.key)) pan(...arrows[event.key]);
        else if (event.key === 'Home') home.click();
        else if (['+', '='].includes(event.key)) zoomIn.click();
        else if (event.key === '-') zoomOut.click();
        else return;
        event.preventDefault();
      };
      svg.onwheel = event => {
        if (event.ctrlKey || !event.deltaY) return;
        event.preventDefault();
        (event.deltaY < 0 ? zoomIn : zoomOut).click();
      };
      svg.onpointerdown = event => {
        svg.setPointerCapture(event.pointerId);
        drag = event;
      };
      svg.onlostpointercapture = () => { drag = null; };
      svg.onpointermove = event => {
        if (drag?.pointerId !== event.pointerId) return;
        const ratio = Math.max(360 / svg.clientWidth, 144 / svg.clientHeight);
        pan((drag.clientX - event.clientX) * ratio, (drag.clientY - event.clientY) * ratio);
        drag = event;
      };

      function operatorControls() {
        const actions = add(page, 'div', null, 'trail-bar trail-files');
        const options = add(page, 'div', null, 'trail-bar');
        const status = add(page, 'div', null, 'trail-bar trail-head');
        const live = add(status, 'strong', 'Idle');
        const messages = add(status, 'output', 'Live scan messages appear here. No device connected.');
        function preview(key, title, detail, apply, request = {}) {
          close();
          const review = dialog = add(page, 'dialog');
          review.setAttribute('aria-label', title);
          const head = add(review, 'div', null, 'trail-bar');
          add(head, 'button', 'STOP ALL', 'emergency').onclick = () => {
            close();
            if (state.requestStop) state.requestStop();
            else doc.getElementById('stop-all')?.click();
          };
          add(head, 'h3', title);
          add(review, 'p', label(key) + ' · Revision ' + revision, 'trail-block');
          add(review, 'p', 'Synthetic fixture · ' + track.session + ' · ' + detail, 'trail-block ws-data');
          add(review, 'p', 'Preview only. No file, network or device access.', 'trail-block ws-warning');
          const row = add(review, 'div', null, 'trail-bar');
          const cancel = add(row, 'button', 'Cancel');
          cancel.onclick = close;
          add(row, 'button', 'Preview ' + label(key)).onclick = () => {
            if (dialog !== review || !resolve(key, request)) return;
            close();
            messages.textContent = 'Synthetic preview · ' + title + ' · ' + detail;
            apply?.();
          };
          review.onclose = () => {
            if (dialog === review) dialog = null;
            review.remove();
          };
          review.showModal();
          cancel.focus();
        }
        for (const [key, [title, file]] of Object.entries(files)) {
          button(actions, key, () => {
            const summary = {
              save: data.placed + ' positions in ' + data.segments.length + ' segments',
              load: data.placed + ' positions', cameras: (track.cameras || []).length + ' cameras',
              export: (track.cameras || []).length + ' cameras', wardrive: (track.wifi || []).length + ' APs'
            };
            const layer = { cameras: 'flock', wardrive: 'wifi', load: 'trail' }[key];
            preview(key, title, [file, summary[key]].filter(Boolean).join(' · '), () => {
              if (layer && !show[layer]) toggles[layer].click();
              if (key === 'load') home.click();
            });
          });
        }
        const provider = choice(options, 'Tile provider', ['Offline fixture']);
        provider.disabled = true;
        provider.title = 'Only synthetic map layers are available.';
        button(options, 'online', () => preview('online', 'Online tiles',
          'Tile requests would share the visible area with the provider.'));
        const gps = choice(options, 'GPS:', ['Synthetic GPS', 'None']);
        const device = choice(options, 'Device:', ['Simulated device', 'No device']);
        const refresh = button(options, 'refresh', () => {
          messages.textContent = 'Synthetic fixture · No physical ports queried.';
        });
        const start = button(options, 'start', request => {
          preview('start', 'Start scan', request.gps + ' · ' + request.device, () => {
            live.textContent = 'Simulated scan';
            setRunning(true);
            stop.focus();
          }, request);
        }, () => ({ gps: gps.value, device: device.value }));
        function stopSimulation() {
          live.textContent = 'Idle';
          messages.textContent = 'Simulation stopped. No device command sent.';
          setRunning(false);
        }
        const stop = button(options, 'stop', () => {
          stopSimulation();
          start.focus();
        });
        doc.addEventListener('stopRequested', () => {
          if (!stop.hidden) stopSimulation();
        }, { signal: revisionEvents.signal });
        function setRunning(running) {
          start.hidden = running;
          stop.hidden = !running;
          recording.disabled = running || !!reason('recording');
          device.disabled = gps.disabled = running || !!reason('start');
          refresh.disabled = running || !!reason('refresh');
          start.disabled = !!reason('start') || !!reason('stop') || device.selectedIndex !== 0;
        }
        device.onchange = () => {
          setRunning(false);
          messages.textContent = device.selectedIndex ? 'No device. Select a simulated device.' : 'Simulation ready.';
        };
        setRunning(false);
        if (reason('start')) add(page, 'p', reason('start'), 'trail-bar ws-warning');
      }
      if (state.role === 'operator') operatorControls();
      add(page, 'p', 'Work in progress · No offline camera catalog. Camera layers use scan or file data. ' +
        'Online tiles are off. OSM imports and drive trails are for awareness only. © OpenStreetMap contributors (ODbL).',
        'trail-bar ws-secondary');

      function select(index) {
        track = fixture.tracks[index];
        data = analyze(track);
        count.textContent = track.points.length + ' of ' + (data.total ?? 'Unknown') + ' samples' +
          (data.total > track.points.length ? ' · Sampled' : '');
        bounds.replaceChildren();
        if (data.bounds) {
          const [s, w, n, e] = data.bounds.map(v => v.toFixed(5) + '°');
          add(bounds, 'p', 'Lat  ' + s + ' to ' + n);
          add(bounds, 'p', 'Lon  ' + w + ' to ' + e);
        } else add(bounds, 'p', 'Unknown');
        empty.hidden = !!data.bounds;
        svg.toggleAttribute('hidden', !data.bounds);
        for (const [key, control] of [['in', zoomIn], ['out', zoomOut], ['reset', home]]) {
          control.disabled = !data.bounds || !!reason(key);
          control.title = reason(key) || (data.bounds ? '' : 'No position.');
        }
        gaps.replaceChildren();
        add(gaps, 'p', data.placed + ' placed · ' + data.unplaced + ' without position');
        if (track.snapshot_only) add(gaps, 'p', 'Snapshots only. No route inferred.', 'ws-warning');
        else if (data.placed) add(gaps, 'p', data.segments.length + ' segments · Gaps over 30 s');
        if (data.untimed) add(gaps, 'p', data.untimed + ' with unknown time', 'ws-warning');
        if (data.resets) add(gaps, 'p', 'Clock resets · ' + data.resets, 'ws-warning');
        for (const gap of data.gaps) {
          add(gaps, 'p', clock(gap.from) + ' to ' + clock(gap.to) + ' UTC · ' +
            Number(gap.seconds.toFixed(3)) + ' s', 'ws-data ws-warning');
        }
        legend.replaceChildren();
        add(legend, 'span', '○ Segment ends');
        add(legend, 'span', '■ Wi-Fi APs', 'ws-valid');
        add(legend, 'span', '● Few sightings', 'trail-one');
        add(legend, 'span', '● Many sightings', 'ws-danger');
        if (!track.cameras?.length) add(legend, 'span', 'No detections loaded.', 'ws-secondary');
        if (!track.streets?.length) add(legend, 'span', 'No cached streets.', 'ws-secondary');
        reset(true);
      }
      recording.onchange = () => {
        const index = recording.selectedIndex;
        if (resolve('recording', { index })) select(index);
      };
      doc.addEventListener('visibilitychange', () => paint(), { signal: revisionEvents.signal });
      doc.addEventListener('cancelConfirmation', close, { signal: revisionEvents.signal });
      select(0);
    }

    update(context);
    return { update, destroy() {
      disposed = true;
      close();
      revisionEvents?.abort();
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, catalog, analyze });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCTrails = api;
})(globalThis);
