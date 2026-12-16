(function (root) {
  'use strict';

  const pageSize = 25;
  const names = {
    source: 'Source', lat: 'Latitude', lon: 'Longitude', mac: 'MAC', ssid: 'SSID',
    oui: 'OUI', detection_method: 'Detection method', rssi: 'RSSI', channel: 'Channel',
    frequency: 'Frequency', utc: 'UTC', first_seen: 'First seen', last_seen: 'Last seen', count: 'Count'
  };
  const numeric = new Set(['lat', 'lon', 'rssi', 'channel', 'frequency', 'count']);
  const count = value => Number.isSafeInteger(value) && value >= 0;

  function cameraTable(data) {
    const { columns, rows, rejected, digest } = data;
    if (!Array.isArray(columns) || !columns.length || new Set(columns).size !== columns.length ||
        !columns.every(id => Object.hasOwn(names, id)) || !Array.isArray(rows) ||
        !count(rejected) || rows.length + rejected > 5000 || !digest || typeof digest !== 'string') {
      throw Error('Invalid review');
    }
    const fields = ['row', ...columns].map(id => ({
      id, label: names[id] || 'Row', type: id === 'row' || numeric.has(id) ? 'number' : 'string',
      unit: null, cardinality: 'one', nullable: id !== 'row'
    }));
    const records = rows.map((values, index) => {
      if (!Array.isArray(values) || values.length !== columns.length) throw Error('Invalid row');
      const record = { row: index + 1 };
      columns.forEach((id, i) => {
        const value = values[i];
        record[id] = value == null || value === '' ? null : numeric.has(id) ? Number(value) : value;
        if (record[id] != null && (numeric.has(id) ? !Number.isFinite(record[id]) :
          typeof record[id] !== 'string')) throw Error('Invalid field');
      });
      return record;
    });
    return { fields, records };
  }

  function cacheStatus(total, loaded, missing) {
    const failed = total - loaded - missing;
    if (!total) return 'No tiles in view.';
    if (loaded === total) return 'Complete · All ' + total + ' tiles cached.';
    if (missing === total) return 'No tiles cached for this area · ' + missing + ' missing.';
    return (loaded ? 'Partial' : 'Could not load tiles') + ' · ' + loaded + ' of ' + total +
      ' cached · ' + missing + ' missing · ' + failed + ' failed.' + (failed ? ' Press Show to retry.' : '');
  }

  function visiblePlan(plan, viewport) {
    if (!plan.ok) return plan;
    const tiles = plan.tiles.filter(({ px }) => px.left < viewport.width && px.top < viewport.height &&
      px.left + px.size > 0 && px.top + px.size > 0);
    return { ...plan, tiles };
  }

  function tileReview(plan, missing) {
    const { tiles, zoom, provider } = plan;
    const first = tiles[0], last = tiles.at(-1);
    return { action: 'review', provider, zoom, bounds: [first.x, first.y, last.x, last.y], missing };
  }

  function confirmation(data, request) {
    if (!data || data.provider !== request.provider || typeof data.review !== 'string' ||
        !data.review || data.count !== request.missing.length || !count(data.cap) ||
        data.count < 1 || data.count > data.cap || data.cap > 64 || !data.attribution) return null;
    return { review: data.review, count: data.count };
  }

  function add(parent, tag, text, style) {
    const el = parent.ownerDocument.createElement(tag);
    if (text != null) el.textContent = text;
    if (style) el.className = style;
    parent.append(el);
    return el;
  }

  function status(parent, text) {
    const el = add(parent, 'div', text, 'mf-status');
    el.setAttribute('role', 'status');
    return el;
  }

  function field(parent, label, tag = 'input') {
    const el = add(add(parent, 'label', label), tag);
    el.autocomplete = 'off';
    el.spellcheck = false;
    return el;
  }

  function disable(button, reason) {
    button.disabled = !!reason;
    button.title = reason || '';
    button.setAttribute('aria-description', button.title);
  }

  function drawing(parent, label) {
    const svg = parent.ownerDocument.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', label);
    parent.append(svg);
    return svg;
  }

  function mount(host, initial) {
    const page = add(host, 'section', '', 'map-files');
    page.setAttribute('aria-label', 'Map files');
    const { documentId } = initial;
    let revision = -1, closed = false, dispose;

    function update(next) {
      if (closed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= revision) return;
      revision = next.revision;
      dispose?.();
      page.replaceChildren();
      const ctx = { ...next, revision };
      const { fixture, registry, capabilities } = ctx;
      if (ctx.denied || ctx.status === 'denied' || !['viewer', 'operator'].includes(ctx.role)) {
        return status(page, 'Access denied. Check your permissions.');
      }
      if (ctx.status && ctx.status !== 'ready') {
        return status(page, ctx.status === 'loading' ? 'Loading maps…' : 'Maps ' + ctx.status + '. Reopen the document.');
      }
      if (!registry || !capabilities?.fixture || fixture?.synthetic !== true) {
        return status(page, 'Maps unavailable. Open a synthetic map fixture.');
      }
      if (fixture.documentId !== documentId || fixture.revision !== revision) {
        return status(page, 'Stale map data. Reload the document.');
      }
      dispose = render(page, ctx);
    }

    update(initial);
    return { update, destroy() {
      closed = true;
      dispose?.();
      page.remove();
    } };
  }

  function render(page, ctx) {
    const { registry, documentId, revision, fixture } = ctx;
    const doc = page.ownerDocument;
    const life = new AbortController();
    const { signal } = life;
    const id = key => 'map-files.' + key;
    const reason = key => registry.reason(id(key), ctx);
    const resolve = (key, request) => registry.resolve({
      id: id(key), documentId, revision, registryRevision: registry.revision, request
    }, ctx);
    const bar = add(page, 'div', null, 'mf-bar');
    const notice = status(page);
    let dialog;

    function cancel() {
      dialog?.close();
      dialog?.remove();
      dialog = null;
    }
    doc.addEventListener('cancelConfirmation', cancel, { signal });
    doc.addEventListener('deviceChanged', cancel, { signal });
    page.addEventListener('input', cancel, { signal });

    function ask(item, detail, opener, run) {
      const box = dialog = add(page, 'dialog');
      box.setAttribute('aria-label', item.label);
      add(box, 'h2', item.label + ' · ' + item.dangerClass.join(' + '), 'ws-danger');
      add(box, 'p', 'Synthetic preview · Revision ' + revision);
      add(box, 'p', detail);
      const actions = add(box, 'div', null, 'mf-line');
      const back = add(actions, 'button', 'Cancel');
      back.onclick = cancel;
      add(actions, 'button', item.label).onclick = () => {
        if (dialog !== box || signal.aborted || opener.disabled) return;
        cancel();
        run();
      };
      add(actions, 'button', 'STOP ALL', 'emergency').onclick = () => {
        cancel();
        if (ctx.requestStop) ctx.requestStop();
        else doc.getElementById('stop-all')?.click();
      };
      box.onclose = () => {
        if (box === dialog) cancel();
        if (!signal.aborted && opener.isConnected && !dialog) opener.focus();
      };
      box.showModal();
      back.focus();
    }

    function button(parent, key, act, request = () => ({}), detail, label) {
      const item = registry.commands.find(command => command.id === id(key));
      const risk = item?.confirmation === 'required';
      const node = add(parent, 'button', label || item?.label || 'Unavailable');
      node.type = 'button';
      node.dataset.command = id(key);
      if (risk) add(node, 'span', item.dangerClass.join(' + '), 'ws-danger ws-status');
      node.block = why => disable(node, reason(key) || why);
      node.block();
      node.onclick = () => {
        if (signal.aborted || dialog || node.disabled || !node.isConnected) return;
        notice.textContent = '';
        const data = request();
        const run = async () => {
          try {
            resolve(key, data);
            await act(data);
          } catch {
            if (!signal.aborted) notice.textContent = 'Command failed. Check the current selection and retry.';
          }
        };
        if (risk) ask(item, detail(data), node, run);
        else run();
      };
      return node;
    }

    const ui = { ctx, fixture, signal, button, cancel, reason, resolve };
    const offline = button(bar, 'offline', () => select(false));
    const files = button(bar, 'files', () => select(true));
    add(bar, 'span', 'Synthetic preview · No files written or provider contacted', 'ws-secondary');
    const mapPanel = add(page, 'section');
    const filePanel = add(page, 'section');
    mapPanel.hidden = filePanel.hidden = true;
    let maps, camera;
    function select(isFile) {
      cancel();
      offline.setAttribute('aria-pressed', String(!isFile));
      files.setAttribute('aria-pressed', String(isFile));
      mapPanel.hidden = isFile;
      filePanel.hidden = !isFile;
      if (isFile) {
        maps?.stop?.();
        camera ??= cameraFiles(filePanel, ui);
      } else {
        camera?.invalidate();
        maps ??= offlineMaps(mapPanel, ui);
      }
    }
    if (offline.disabled) notice.textContent = offline.title;
    else {
      resolve('offline', {});
      select(false);
    }
    return () => {
      life.abort();
      cancel();
      maps?.stop?.();
      camera?.invalidate();
    };
  }

  function offlineMaps(panel, ui) {
    const { button, fixture, resolve, signal } = ui;
    const outline = root.CCMapOutline;
    if (!outline || !fixture.fetch) {
      status(panel, 'Offline map reader unavailable. Reload the workspace.');
      return {};
    }
    const modes = add(panel, 'div', null, 'mf-line');
    modes.setAttribute('role', 'group');
    modes.setAttribute('aria-label', 'Offline map mode');
    const coarse = button(modes, 'coarse', () => mode(false));
    const cached = button(modes, 'tiles', () => mode(true));
    const overview = add(panel, 'div');
    const tiles = add(panel, 'div');
    const line = add(overview, 'div', null, 'mf-line');
    const area = field(line, 'Area');
    area.placeholder = 'South, west, north, east';
    const show = button(line, 'area', data => renderer.area(outline.parseBbox(data.area)),
      () => ({ area: area.value }));
    button(line, 'world', () => { area.value = ''; renderer.reset(); });
    const retry = button(line, 'retry', () => renderer.retry());
    retry.hidden = true;
    area.onkeydown = e => { if (e.key === 'Enter') show.click(); };
    const message = status(overview);
    const svg = drawing(overview, 'Offline country and coastline overview');
    svg.setAttribute('viewBox', '0 0 360 180');
    const group = svg.ownerDocument.createElementNS(svg.namespaceURI, 'g');
    svg.append(group);
    add(overview, 'p', 'Natural Earth · public domain · Countries and coastlines only. No streets or location fix.');
    const renderer = outline.create({
      width: 360, height: 180, group, status: message, stroke: 'var(--ws-secondary)',
      load: abort => outline.boundedLoad(fixture.fetch, '/api/maps/world-outline', {},
        8 * 1024 * 1024, AbortSignal.any([abort, signal])),
      onState(state) {
        retry.hidden = !['error', 'unavailable'].includes(state);
        svg.setAttribute('aria-busy', String(state === 'loading'));
        if (state === 'ready') {
          const bounds = renderer.state().bbox.join(', ');
          message.textContent = group.childElementCount ? 'Offline outline · ' +
            (bounds === outline.WORLD.join(', ') ? 'World' : bounds) :
            'No coastlines or borders in this area. Try World.';
        }
      }
    });
    let cache;
    function mode(raster) {
      coarse.setAttribute('aria-pressed', String(!raster));
      cached.setAttribute('aria-pressed', String(raster));
      tiles.hidden = !raster;
      overview.hidden = raster;
      if (raster) {
        cache ??= cachedTiles(tiles, ui, show => {
          overview.hidden = !show || coarse.disabled;
          if (show && !coarse.disabled) renderer.open();
        });
      } else {
        cache?.stop?.();
        renderer.open();
      }
    }
    if (coarse.disabled) {
      overview.hidden = tiles.hidden = true;
      status(panel, coarse.title);
    } else {
      resolve('coarse', {});
      mode(false);
    }
    return { stop: () => cache?.stop?.() };
  }

  function cachedTiles(panel, ui, fallback) {
    const { button, fixture, signal, cancel, reason } = ui;
    const raster = root.CCMapRaster;
    if (!raster || !root.CCMapRasterLoader) {
      status(panel, 'Tile reader unavailable. Reopen the workspace.');
      return {};
    }
    const loader = root.CCMapRasterLoader.createLoader({ fetch: fixture.fetch });
    const line = add(panel, 'div', null, 'mf-line');
    const provider = field(line, 'Provider', 'select');
    const sources = raster.providerList();
    for (const p of sources.providers) add(provider, 'option', p.label).value = p.id;
    provider.value = sources.default;
    const area = field(line, 'Area');
    area.placeholder = 'South, west, north, east';
    const inputs = () => ({ area: area.value, provider: provider.value });
    const show = button(line, 'show', read, inputs);
    const stopButton = button(line, 'stop', stop);
    button(line, 'reset', () => { area.value = ''; reset(); });
    const msg = status(panel);
    const svg = drawing(panel, 'Cached raster tiles');
    const credit = add(panel, 'p', null, 'mf-credit');
    add(panel, 'p', 'Show reads the local cache. Blank squares mark gaps. Only Download once would share your IP address and area with the provider. The app stores up to 64 tiles per request, each at most 1 MiB, in its local map-tiles folder.');
    const actions = add(panel, 'div', null, 'mf-line');
    const review = button(actions, 'source', submit, () => ({
      provider: view.provider, zoom: view.zoom, bounds: JSON.stringify(view.bounds), missing: JSON.stringify(view.missing)
    }), () => 'Save ' + provider.selectedOptions[0].textContent + ' in settings and review ' +
      view.missing.length + ' missing tiles for ' + area.value + ' at zoom ' + view.zoom + '.');
    const download = button(actions, 'download', submit, () => ({ ...view.confirmed }),
      data => 'Share this area and your IP address with the provider. Store up to ' + data.count +
        ' MiB in the local map-tiles folder. ' + feedback.textContent);
    const feedback = status(panel);
    const result = status(panel);
    let view;
    const viewer = raster.createViewer({
      async load(p, z, x, y, abort) {
        const current = view;
        const tile = await loader.loadTile(p, z, x, y, abort);
        if (!current || current !== view || abort.aborted) return null;
        if (tile.status === 'missing') current.missing.push([x, y]);
        return tile.status === 'ok' ? tile.url : null;
      },
      onTile({ px }, url) {
        const image = svg.ownerDocument.createElementNS(svg.namespaceURI, 'image');
        for (const [key, value] of Object.entries({ x: px.left, y: px.top, width: px.size, height: px.size, href: url })) {
          image.setAttribute(key, value);
        }
        svg.append(image);
      },
      onStatus({ total, pending }) {
        if (pending) msg.textContent = 'Reading cache… ' + (total - pending) + ' of ' + total;
      }
    });

    function stop() {
      cancel();
      if (view?.reading) msg.textContent = 'Stopped. Press Show to read the cache again.';
      viewer.cancel();
      view = null;
      stopButton.block('No cache read in progress.');
      review.block('Show an area with missing tiles first.');
      download.hidden = true;
      download.block('Review the source first.');
      feedback.textContent = result.textContent = '';
    }

    function reset() {
      stop();
      fallback(false);
      svg.setAttribute('hidden', '');
      svg.replaceChildren();
      credit.textContent = raster.getProvider(provider.value)?.attribution || 'Unknown provider';
      msg.textContent = 'Enter south, west, north, east to check coverage.';
    }

    async function read(input) {
      reset();
      svg.removeAttribute('hidden');
      const viewport = { width: svg.clientWidth, height: svg.clientHeight };
      const bbox = root.CCMapOutline.parseBbox(input.area);
      const plan = visiblePlan(raster.planView({ bbox, viewport, provider: input.provider }), viewport);
      if (!plan.ok || !plan.tiles.length) {
        svg.setAttribute('hidden', '');
        msg.textContent = 'Check the provider and area. Use south, west, north, east within the map bounds.';
        return;
      }
      svg.setAttribute('viewBox', [0, 0, viewport.width, viewport.height].join(' '));
      credit.textContent = plan.attribution + ' · Zoom ' + plan.zoom;
      const current = view = { ...tileReview(plan, []), reading: true };
      stopButton.block();
      const report = await viewer.show(plan);
      if (report.cancelled || current !== view) return;
      current.reading = false;
      stopButton.block('No cache read in progress.');
      msg.textContent = cacheStatus(report.total, report.loaded, current.missing.length);
      if (!report.loaded) {
        svg.setAttribute('hidden', '');
        msg.textContent += ' See the coarse overview.';
        fallback(true);
      }
      if (current.missing.length) {
        review.block(!fixture.post && 'Review unavailable.');
        feedback.textContent = reason('source') || (!fixture.post ? 'Review unavailable.' : '');
      }
    }

    async function submit(data) {
      const current = view;
      const saving = !data.review;
      const body = saving ? { action: 'review', ...data, bounds: JSON.parse(data.bounds),
        missing: JSON.parse(data.missing) } : { action: 'download', ...data, confirm: true };
      current.confirmed = null;
      review.block('Press Show for a new review.');
      download.hidden = true;
      download.block('Review the source first.');
      feedback.textContent = saving ? 'Reviewing source…' : 'Simulating download…';
      try {
        const reply = await fixture.post('/api/maps/tile-cache', body);
        if (current !== view || signal.aborted) return;
        if (reply.error) {
          feedback.textContent = ({
            not_here: 'Use the local app.', storage: 'Check the local map-tiles folder.',
            settings: 'Could not save settings. Check storage.', stale: 'Review expired. Press Show again.',
            busy: 'Download busy. Press Show when it finishes.'
          })[reply.error] || 'Review unavailable. The offline map is still available.';
        } else if (saving) {
          current.confirmed = confirmation(reply, body);
          if (!current.confirmed) throw Error('Invalid review');
          feedback.textContent = provider.selectedOptions[0].textContent + ' · ' + reply.attribution +
            ' · Area ' + area.value + ' · Zoom ' + body.zoom + ' · ' + reply.count + ' of ' +
            reply.cap + ' allowed · Up to ' + reply.count + ' MiB on disk.';
          download.hidden = false;
          download.block();
        } else {
          const { saved, cached, failed } = reply;
          if (![saved, cached, failed].every(count) || saved + cached + failed !== body.count) throw Error('Invalid result');
          feedback.textContent = '';
          result.textContent = 'Simulation · ' + saved + ' saved · ' + cached + ' already cached · ' +
            failed + ' not saved. Press Show to refresh.';
        }
      } catch {
        if (current === view) feedback.textContent = 'Result unknown. Press Show to check the cache again.';
      }
    }

    area.onkeydown = e => { if (e.key === 'Enter') show.click(); };
    area.oninput = provider.onchange = reset;
    reset();
    return { stop };
  }

  function cameraFiles(panel, ui) {
    const { button, fixture, signal, ctx, cancel } = ui;
    add(panel, 'h2', 'Local camera files');
    add(panel, 'p', 'Review a GeoJSON file up to 16 MiB and 5,000 features. File records are unverified. Community entries stay separate from device observations.');
    const line = add(panel, 'div', null, 'mf-line');
    const inspect = button(line, 'folder', request);
    const path = field(line, 'Full local path');
    const review = button(line, 'review', request, () => ({ path: path.value }));
    const message = status(panel, 'Inspect the data folder or enter a local .geojson or .json file.');
    const listing = add(panel, 'div', null, 'mf-list');
    const preview = add(panel, 'div');
    let ticket = 0, grid;
    path.oninput = invalidate;
    path.onkeydown = event => { if (event.key === 'Enter') review.click(); };
    if (!fixture.post || !root.CCGrid) {
      inspect.block('File reader unavailable.');
      review.block('File reader unavailable.');
    }
    if (review.disabled) {
      path.disabled = true;
      message.textContent = review.title;
    }

    function invalidate() {
      ticket++;
      cancel();
      grid?.destroy();
      grid = null;
      listing.replaceChildren();
      preview.replaceChildren();
      message.textContent = review.disabled ? review.title : '';
    }

    async function request(data) {
      invalidate();
      const current = ticket;
      const file = data.path;
      if (file != null && (!/^(?:[a-z]:[\\/]|\/(?!\/)).+\.(geo)?json$/i.test(file) ||
          /[\0\r\n]/.test(file))) {
        message.textContent = 'Enter the full path to a local .geojson or .json file.';
        path.focus();
        return;
      }
      message.textContent = file ? 'Reading GeoJSON…' : 'Checking data folder…';
      try {
        const response = await fixture.post('/api/maps/camera-file',
          file ? { action: 'review', path: file } : { action: 'folder' });
        if (signal.aborted || current !== ticket) return;
        if (response.ok !== true) {
          message.textContent = response.message || 'File unavailable. Check local access.';
        } else if (file) display(response, file, current);
        else list(response);
      } catch {
        if (current === ticket) message.textContent = 'Could not read the result. Review the file again.';
      }
    }

    function list({ folder, files, truncated }) {
      message.textContent = folder + (truncated ? ' · List limited to 200 entries.' : '') +
        (files.length ? '' : ' · No GeoJSON, JSON or CSV files listed.');
      files.slice(0, 200).forEach(({ name, size }, index) => {
        const row = add(listing, 'div', null, 'mf-line');
        if (/^[^\\/\0\r\n:]+\.(geo)?json$/i.test(name)) {
          button(row, 'choose', () => {
            invalidate();
            path.value = folder + '/' + name;
            path.focus();
          }, () => ({ index }), null, name);
        } else add(row, 'span', name);
        add(row, 'span', (count(size) ? size : 'Unknown') + ' bytes', 'ws-secondary');
      });
    }

    function display(data, file, current) {
      const { records, fields } = cameraTable(data);
      message.textContent = records.length + ' camera rows · ' + data.rejected + ' rejected features';
      if (data.attribution) add(preview, 'p', data.attribution, 'mf-credit');
      if (!records.length) {
        message.textContent += ' · No rows. Choose another file.';
        return;
      }
      const pager = add(preview, 'div', null, 'mf-line');
      let start = 0;
      const previous = button(pager, 'previous', () => paginate(start - pageSize));
      const range = status(pager);
      const next = button(pager, 'next', () => paginate(start + pageSize));
      const host = add(preview, 'div', null, 'mf-table');
      const selected = status(preview);
      const note = 'The CSV includes locations and identifiers from all pages and stays in the app’s local folder.';
      add(preview, 'p', note);
      const save = button(preview, 'save', async request => {
        if (path.value !== file || current !== ticket) return;
        save.block('Saving CSV…');
        feedback.textContent = 'Saving CSV…';
        try {
          const reply = await fixture.post('/api/maps/camera-file', { action: 'export', ...request });
          if (current !== ticket) return;
          feedback.textContent = reply.ok && reply.saved ? 'Simulation · Saved to ' + reply.saved :
            reply.message || 'Save failed. Review the file again.';
        } catch {
          if (current === ticket) feedback.textContent = 'Save result unknown. Check the export folder.';
        } finally {
          save.block('Review the file again before another export.');
        }
      }, () => ({ path: file, digest: data.digest }),
      () => 'Save all ' + records.length + ' rows from ' + file + '? ' + note);
      const feedback = status(preview);

      function paginate(offset) {
        grid?.destroy();
        start = offset;
        const end = Math.min(start + pageSize, records.length);
        previous.block(!start && 'First page.');
        next.block(end === records.length && 'Last page.');
        range.textContent = 'Rows ' + (start + 1) + ' to ' + end + ' of ' + records.length;
        selected.textContent = '';
        grid = root.CCGrid.mount(host, {
          documentId: ctx.documentId, revision: ctx.revision, density: ctx.density,
          label: 'Camera file · ' + range.textContent, table: 'maps.camera', schemaVersion: 1,
          rowKey: 'row', fields, sort: [{ id: 'row', direction: 'asc' }],
          post(route, query) {
            if (route !== '/api/work/query' || query.expression) return { status: 'unavailable' };
            const [{ id, direction }] = query.sort;
            const page = records.slice(start, end).sort((a, b) => {
              const order = a[id] < b[id] ? -1 : a[id] > b[id] ? 1 : 0;
              return direction === 'asc' ? order : -order;
            });
            return { valid: true, page, matched: page.length, total: page.length, nextCursor: null,
              revision: query.revision, requestRevision: query.requestRevision };
          },
          emit(event) {
            if (event.text || event.expression) selected.textContent = 'Preview · ' + (event.text || event.expression);
            if (event.type === 'status') ctx.emit?.({ ...event, total: records.length, dropped: data.rejected });
          }
        });
      }
      paginate(0);
    }
    return { invalidate };
  }

  const api = Object.freeze({ version: 1, mount, cameraTable, cacheStatus, visiblePlan, tileReview, confirmation });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCMapFiles = api;
})(globalThis);
