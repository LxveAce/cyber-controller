(function (root) {
  'use strict';

  const command = 'followers.refresh';
  const storageKey = 'workspace.followers';
  const size = 128;
  const schema = {
    label: 'Repeated device observations', schemaVersion: 1, rowKey: 'device',
    fields: [
      ['device', 'Device', 'string', 240],
      ['label', 'Label', 'string', 282],
      ['persistence', 'Persistence', 'number', 144],
      ['windows', 'Windows', 'number', 144]
    ].map(([id, label, type, width]) => ({
      id, label, type, width, unit: null, cardinality: 'one', nullable: false
    }))
  };
  const validDevice = value => typeof value === 'string' && !!value.trim();
  const fraction = value => Number.isFinite(value) && value >= 0 && value <= 1;

  function preferences(saved) {
    return {
      threshold: fraction(saved?.threshold) ? Number(saved.threshold.toFixed(2)) : 0.5,
      ignored: new Set(Array.isArray(saved?.ignored) ? saved.ignored.filter(validDevice) : [])
    };
  }

  function observations(result, request) {
    if (result?.kind !== 'tailSightings' || result.offset !== request.offset ||
        result.minPersistence !== request.minPersistence) return 'stale';
    const { numWindows, windowSeconds, devices } = result;
    const { rows, total, next } = devices || {};
    if (![numWindows, windowSeconds].every(n => Number.isSafeInteger(n) && n > 0) ||
        !Number.isSafeInteger(total) || total < 0 || !Array.isArray(rows) ||
        rows.length !== Math.min(size, Math.max(0, total - request.offset))) return 'failed';
    const end = request.offset + size;
    if (end < total ? next?.$offer !== command || next.fixed?.offset !== end ||
        next.fixed.minPersistence !== request.minPersistence : next !== null) return 'failed';
    const keys = new Set();
    for (const row of rows) {
      if (row?.expired || row?.stale) return 'stale';
      if (!validDevice(row?.device) || keys.has(row.device) || typeof row.label !== 'string' ||
          !fraction(row.persistence) || !Number.isSafeInteger(row.windows) ||
          row.windows < 0 || row.windows > numWindows) return 'failed';
      keys.add(row.device);
    }
    return 'ready';
  }

  function add(parent, tag, text, className) {
    const node = parent.ownerDocument.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function disable(control, reason) {
    control.disabled = !!reason;
    control.title = reason || '';
    if (reason) control.setAttribute('aria-description', reason);
    else control.removeAttribute('aria-description');
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const workspace = doc.getElementById('document');
    const page = add(host, 'section', null, 'followers');
    page.dataset.workspace = '';
    page.setAttribute('aria-label', 'Followers');
    let current, retire, prefs, storage;
    let closed = false;

    function loadPreferences(session) {
      let saved;
      try {
        storage = session ? root.sessionStorage : null;
        saved = JSON.parse(storage?.getItem(storageKey) || 'null');
      } catch (error) {
        if (!(error instanceof SyntaxError)) storage = null;
      }
      prefs = preferences(session && saved?.session === session ? saved : null);
    }

    function build(owner) {
      const life = new AbortController();
      const { signal } = life;
      let timer, grid, pending, result, failed = false;
      let filters = [];
      const reason = () => owner.denied || owner.registry.reason(command, owner);
      const banner = add(page, 'div', null, 'followers-line');
      add(banner, 'h2', 'Followers');
      const refresh = add(banner, 'button', 'Refresh sightings');
      const explanation = add(page, 'p');
      add(page, 'p', 'Repeated sightings cannot confirm a follower, identify a person or establish intent. ' +
        'This page takes no action against devices.', 'ws-warning');
      const controls = add(page, 'div', null, 'followers-line followers-controls');
      const label = add(controls, 'label', 'Minimum persistence');
      const slider = add(label, 'input');
      Object.assign(slider, { type: 'range', min: '0', max: '1', step: '0.01', value: prefs.threshold });
      const score = add(controls, 'output', null, 'ws-data');
      const previous = add(controls, 'button', 'Previous');
      const next = add(controls, 'button', 'Next');
      const summary = add(page, 'p', '', 'ws-status');
      summary.setAttribute('role', 'status');
      const scope = add(page, 'p', '', 'ws-secondary ws-status');
      add(page, 'p', 'Column sorts and value filters apply to this page. Each refresh ranks all sightings again.');
      const applied = add(page, 'div', null, 'followers-line');
      const clause = add(applied, 'span');
      const clear = add(applied, 'button', 'Clear filter');
      const table = add(page, 'div', null, 'followers-table');
      const actions = add(page, 'div', null, 'followers-line followers-actions');
      const ignore = add(actions, 'button', 'Ignore');
      const selection = add(actions, 'span');
      const ignored = add(page, 'details');
      const disclosure = add(ignored, 'summary');
      const restore = add(ignored, 'div', null, 'followers-line');
      add(page, 'p', 'Method by ArgeliusLabs/Chasing-Your-Tail-NG (MIT).', 'ws-secondary ws-status');

      function showScope() {
        scope.textContent = storage ? 'The minimum and ignored devices apply only to this tab.' :
          'Tab storage unavailable. Your choices may reset on reload.';
      }

      function save() {
        try {
          storage?.setItem(storageKey, JSON.stringify({ session: owner.receiptKey,
            threshold: prefs.threshold, ignored: [...prefs.ignored] }));
        } catch {
          storage = null;
          showScope();
        }
      }

      function renderIgnored() {
        disclosure.textContent = 'Ignored personal devices (' + prefs.ignored.size + ')';
        restore.replaceChildren();
        if (!prefs.ignored.size) add(restore, 'span', 'No personal devices ignored.');
        for (const device of prefs.ignored) {
          const button = add(restore, 'button', 'Restore ' + device);
          button.onclick = () => {
            if (signal.aborted || reason() || !prefs.ignored.delete(device)) return;
            save();
            renderIgnored();
            redraw();
            disclosure.focus();
          };
        }
      }

      function selected() {
        const state = grid?.state();
        if (!result || !state?.actionable || state.keys.length !== 1) return;
        return state.page.find(row => row.device === state.keys[0]);
      }

      function receive(event) {
        if (signal.aborted || !result) return;
        if (event.type === 'filterByValue' || event.type === 'addToFilter') {
          const value = event.id === 'persistence' ? Number(event.value) : event.value;
          if (event.type === 'filterByValue') filters = [];
          filters.push({ id: event.id, value });
          redraw();
          return;
        }
        owner.emit?.(event);
        if (event.type !== 'status') return;
        const row = selected();
        disable(ignore, reason() || (!row && 'Select one visible device to ignore.'));
        selection.textContent = row ? row.device + ' · Persistence ' + row.persistence : ignore.title;
        if (event.status === 'loading') return;
        const { offset, devices: { total, rows } } = result;
        const message = total ? (offset + 1) + '–' + (offset + rows.length) + ' of ' + total +
          ' meeting the minimum. ' + event.matched + ' visible on this page.' +
          (event.matched ? '' : ' Filters or ignored devices hide every row on this page.') :
          'No sightings meet the minimum. 0 visible on this page.';
        if (summary.textContent !== message) summary.textContent = message;
        table.hidden = !event.matched;
      }

      function visible(row) {
        return !prefs.ignored.has(row.device) && filters.every(({ id, value }) => row[id] === value);
      }

      function localPage(url, request) {
        const rows = result.devices.rows;
        const page = rows.filter(visible);
        const [sort] = request.sort;
        if (sort) {
          const sign = sort.direction === 'asc' ? 1 : -1;
          page.sort((a, b) => a[sort.id] === b[sort.id] ? 0 : a[sort.id] < b[sort.id] ? -sign : sign);
        }
        return { valid: true, revision: request.revision, requestRevision: request.requestRevision,
          total: rows.length, matched: page.length, nextCursor: null,
          page: page.map(row => ({ ...row, persistence: row.persistence.toFixed(2) })) };
      }

      async function redraw() {
        applied.hidden = !filters.length;
        clause.textContent = filters.map(({ id, value }) => id + ' = ' + value).join(' and ');
        if (!result) return;
        table.hidden = false;
        if (!grid) {
          grid = root.CCGrid.mount(table, { ...schema, table: 'sightings', documentId: owner.documentId,
            revision: owner.revision, density: page.dataset.density, emit: receive, post: localPage });
          return grid.ready;
        }
        const current = grid.state();
        const visibleKeys = new Set(result.devices.rows.filter(visible).map(row => row.device));
        current.page.forEach((row, index) => {
          if (current.keys.includes(row.device) && !visibleKeys.has(row.device)) {
            grid.select(index, { toggle: true });
          }
        });
        // Loading temporarily disables selection actions, which can drop keyboard focus.
        const focused = doc.activeElement;
        await grid.load({ revision: owner.revision });
        if (doc.activeElement === doc.body && page.contains(focused)) focused.focus({ preventScroll: true });
      }

      clear.onclick = () => {
        filters = [];
        redraw();
        slider.focus();
      };
      ignore.onclick = () => {
        const row = selected();
        if (signal.aborted || reason() || !row) return;
        prefs.ignored.add(row.device);
        save();
        renderIgnored();
        redraw();
        disclosure.focus();
      };

      function showMinimum() {
        score.textContent = Number(slider.value).toFixed(2);
        slider.setAttribute('aria-valuetext', score.textContent);
      }
      slider.oninput = showMinimum;
      slider.onchange = () => {
        showMinimum();
        prefs.threshold = Number(slider.value);
        save();
        read(0);
      };

      function resetRows() {
        grid?.destroy();
        grid = result = null;
        table.hidden = true;
        previous.disabled = next.disabled = ignore.disabled = true;
        selection.textContent = '';
        owner.emit?.({ type: 'document', document: { shown: 0, total: 0, selected: 0 } });
      }

      function fail(status) {
        clearTimeout(timer);
        pending = null;
        failed = true;
        resetRows();
        refresh.textContent = 'Retry';
        if (status === 'denied') {
          filters = [];
          redraw();
          restore.replaceChildren();
          disclosure.textContent = '';
          ignored.hidden = controls.hidden = actions.hidden = true;
          summary.textContent = 'Access denied. Check your permissions.';
        } else {
          summary.textContent = status === 'stale' ? 'Stale observations. Retry to refresh.' :
            'Sightings unavailable. Retry to refresh.';
        }
      }

      function clearRaw(data) {
        if (data && owner.document?.result === data) {
          owner.document.result = null;
          doc.getElementById('work-raw')?.replaceChildren();
        }
      }

      function schedule() {
        clearTimeout(timer);
        if (!doc.hidden && !signal.aborted && !failed && !pending) {
          timer = setTimeout(() => read(), 5000);
        }
      }

      function accept(data) {
        const state = observations(data, owner.requests[command]);
        if (state !== 'ready') return fail(state);
        if (reason()) return fail('denied');
        pending = null;
        failed = false;
        if (data.offset && !data.devices.rows.length) return read(0);
        result = data;
        if (ignored.hidden) renderIgnored();
        ignored.hidden = controls.hidden = actions.hidden = false;
        refresh.textContent = 'Refresh sightings';
        previous.disabled = !data.offset;
        next.disabled = !data.devices.next;
        explanation.textContent = 'Persistence is the fraction of recent time windows with at least one sighting. ' +
          (data.numWindows === 4 && data.windowSeconds === 300 ?
            'A device seen in two of four five-minute windows scores 0.50.' :
            'The tracker uses ' + data.numWindows + ' windows of ' + data.windowSeconds + ' seconds each.');
        return redraw().then(schedule);
      }

      function refusal(message) {
        fail(/denied|access|permission|sign in|forbidden|command unavailable/i.test(message) ?
          'denied' : 'failed');
      }

      async function read(offset = owner.requests[command]?.offset || 0) {
        if (signal.aborted) return;
        clearTimeout(timer);
        const request = { minPersistence: prefs.threshold, offset };
        owner.requests[command] = request;
        if (reason()) return fail('denied');
        if (owner.connected === false) return fail('failed');
        if (result?.offset !== offset || result.minPersistence !== prefs.threshold) resetRows();
        if (!result) summary.textContent = 'Loading sightings…';
        pending = request;
        let reply;
        try {
          reply = await owner.attempt(command, request);
        } catch {
          if (pending === request) fail('failed');
          return;
        }
        clearRaw(reply?.result);
        if (pending !== request) return;
        if (reply?.state !== 'done') return refusal(reply?.reason);
        return accept(reply.result);
      }

      refresh.onclick = () => read();
      previous.onclick = () => read(Math.max(0, result.offset - size));
      next.onclick = () => read(result.devices.next.fixed.offset);
      // The shell announces both palette results and our own before attempt resolves.
      workspace?.addEventListener('result', ({ detail }) => {
        if (detail?.kind !== 'tailSightings') return;
        clearRaw(detail);
        const request = owner.requests[command];
        if (detail.minPersistence === request.minPersistence && detail.offset === request.offset) accept(detail);
      }, { signal });
      for (const type of ['workspaceCommandRefused', 'workspaceCommandUnknown']) {
        workspace?.addEventListener(type, ({ detail }) => {
          if (detail === command) refusal(doc.getElementById('command-announcement')?.textContent);
        }, { signal });
      }
      doc.addEventListener('visibilitychange', () => {
        clearTimeout(timer);
        if (!doc.hidden && !failed && !pending) read();
      }, { signal });
      const appearance = ({ theme, density }) => {
        page.dataset.theme = theme;
        page.dataset.density = density;
        const view = table.querySelector('.cc-grid');
        if (view) view.dataset.density = density;
      };
      appearance(owner);
      const unsubscribe = owner.appearance?.subscribe(appearance);
      showMinimum();
      showScope();
      renderIgnored();
      applied.hidden = true;
      queueMicrotask(() => read(0));
      return () => {
        life.abort();
        pending = null;
        clearTimeout(timer);
        unsubscribe?.();
        grid?.destroy();
        page.replaceChildren();
      };
    }

    function update(next) {
      if (closed || (next.documentId === current?.documentId && next.revision < current.revision)) return;
      const owner = { ...current, ...next };
      if (current && ['documentId', 'revision', 'role', 'host', 'connected', 'denied', 'receiptKey']
        .every(key => owner[key] === current[key]) && owner.registry === current.registry &&
        owner.capabilities === current.capabilities) return;
      retire?.();
      if (!prefs || current.receiptKey !== owner.receiptKey) loadPreferences(owner.receiptKey);
      current = owner;
      retire = build(owner);
    }
    update(context);
    return { update, destroy() {
      closed = true;
      retire?.();
      page.remove();
    } };
  }

  const api = { version: 1, mount, schema, preferences, observations };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCFollowers = api;
})(globalThis);
