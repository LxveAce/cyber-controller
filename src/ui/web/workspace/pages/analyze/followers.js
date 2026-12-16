(function (root) {
  'use strict';

  const catalog = {
    pages: ['followers'], contexts: ['followers'], roles: ['operator', 'viewer'],
    capabilities: ['fixture'],
    handlers: ['followers.view', 'followers.threshold', 'followers.ignore', 'followers.restore']
  };
  const schema = {
    label: 'Repeated device observations', schemaVersion: 1, rowKey: 'device',
    sort: [{ id: 'persistence', direction: 'desc' }, { id: 'device', direction: 'asc' }],
    fields: [
      ['device', 'Device', 'string', 240],
      ['label', 'Label', 'string', 282],
      ['persistence', 'Persistence', 'number', 144],
      ['windows', 'Windows', 'number', 144]
    ].map(([id, label, type, width]) => ({
      id, label, type, width, unit: null, cardinality: 'one', nullable: id === 'label'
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

  function expression({ threshold, ignored }, filter) {
    const terms = ['persistence >= ' + threshold.toFixed(2)];
    if (ignored.size) {
      const values = [...ignored].map(device => JSON.stringify(device));
      terms.push('not (device in {' + values.join(', ') + '})');
    }
    if (filter) terms.push('(' + filter + ')');
    return terms.join(' and ');
  }

  function observations(reply, request) {
    if (reply.status === 'denied') return { status: 'denied' };
    if ((reply.documentId != null && reply.documentId !== request.documentId) ||
        (reply.revision != null && reply.revision !== request.revision) ||
        (reply.requestRevision != null && reply.requestRevision !== request.requestRevision)) {
      return { status: 'stale' };
    }
    if ((reply.status && reply.status !== 'ready') || reply.valid === false) return reply;
    if (!Array.isArray(reply.page)) return { status: 'failed' };
    if (reply.page.some(row => row?.stale || row?.expired)) return { status: 'stale' };
    if (reply.page.some(row => !validDevice(row?.device) ||
        (row.label != null && typeof row.label !== 'string') || !fraction(row.persistence) ||
        !Number.isSafeInteger(row.windows) || row.windows < 0)) return { status: 'failed' };
    return reply;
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
    const { documentId } = context;
    const page = add(host, 'section', null, 'followers');
    page.dataset.workspace = '';
    page.setAttribute('aria-label', 'Follower / Tail Detection');
    const storageKey = 'workspace.followers.preview';
    let current;
    let grid;
    let closed = false;
    let prefs;
    let storage;
    let filter = '';

    function update(next) {
      if (closed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= (current?.revision ?? -1)) return;
      grid?.destroy();
      grid = null;
      current = { ...current, ...next };
      const state = current;
      const { registry, revision, fixture } = state;
      page.replaceChildren();
      if (state.theme) page.dataset.theme = state.theme;
      if (state.density) page.dataset.density = state.density;
      const banner = add(page, 'div', null, 'followers-line');
      add(banner, 'h2', 'Follower / Tail Detection');
      add(banner, 'span', 'Tail Detect · Synthetic observations', 'ws-warning');
      const message = text => add(page, 'p', text, 'ws-warning').setAttribute('role', 'status');
      if (state.denied || fixture?.status === 'denied' || !catalog.roles.includes(state.role)) {
        return message('Access denied. Check your permissions.');
      }
      if (state.capabilities?.fixture !== true || fixture?.synthetic !== true) {
        return message('Device observations unavailable. Open synthetic observations.');
      }
      if (fixture.documentId !== documentId || fixture.revision !== revision || fixture.status === 'stale') {
        return message('Stale observations. Reopen the document.');
      }
      const reason = name => registry.reason('followers.' + name, state);
      function resolve(name, request = {}) {
        if (closed || current !== state || reason(name)) return false;
        return registry.resolve({ id: 'followers.' + name, documentId, revision,
          registryRevision: registry.revision, request }, state);
      }
      if (!resolve('view')) return message(reason('view'));
      if (fixture.status === 'loading') return message('Loading observations…');
      if (fixture.status === 'failed') return message('Could not load observations. Reopen the document.');
      if (fixture.status === 'noDevice') return message('No device observations. Open a saved group.');
      if (fixture.status === 'unavailable' || typeof state.post !== 'function') {
        return message('Device observations unavailable. Open another document.');
      }

      if (!prefs) {
        try {
          storage = state.storage ?? root.sessionStorage;
          prefs = preferences(JSON.parse(storage.getItem(storageKey)));
        } catch {
          storage = null;
          prefs = preferences();
        }
      }
      add(page, 'p', 'Persistence is the fraction of recent time windows in which a device appeared. ' +
        'A score of 0.50 means half. This view never confirms a follower and never acts on a device.');
      const controls = add(page, 'div', null, 'followers-line followers-controls');
      const label = add(controls, 'label', 'Minimum persistence');
      const slider = add(label, 'input');
      Object.assign(slider, { type: 'range', min: '0', max: '1', step: '0.01', value: prefs.threshold });
      const score = add(controls, 'output', null, 'ws-data');
      score.setAttribute('aria-label', 'Min persistence');
      disable(slider, reason('threshold'));
      const summary = add(controls, 'span', null, 'ws-status');
      summary.setAttribute('role', 'status');
      const scope = add(page, 'p', '', 'ws-secondary ws-status');
      function showScope() {
        scope.textContent = storage ? 'Minimum persistence and ignored personal devices apply only to this tab.' :
          'Tab storage unavailable. The threshold and ignored devices may reset on reload.';
        if (reason('threshold')) scope.textContent += ' ' + reason('threshold');
      }
      showScope();

      const applied = add(page, 'div', null, 'followers-line');
      const clause = add(applied, 'code');
      const clear = add(applied, 'button', 'Clear filter');
      clear.onclick = () => {
        if (closed || current !== state) return;
        filter = '';
        reload();
        slider.focus();
      };
      const table = add(page, 'div', null, 'followers-table');
      const actions = add(page, 'div', null, 'followers-line followers-actions');
      const ignore = add(actions, 'button', 'Ignore');
      const selection = add(actions, 'span');
      const ignored = add(page, 'details');
      const disclosure = add(ignored, 'summary');
      const restore = add(ignored, 'div', null, 'followers-line');
      add(page, 'p', 'Method by ArgeliusLabs/Chasing-Your-Tail-NG (MIT).', 'ws-secondary ws-status');

      function renderIgnored() {
        disclosure.textContent = 'Ignored personal devices (' + prefs.ignored.size + ')';
        restore.replaceChildren();
        if (!prefs.ignored.size) add(restore, 'span', 'No personal devices ignored.', 'ws-secondary');
        else if (reason('restore')) add(restore, 'span', reason('restore'), 'ws-warning');
        for (const device of prefs.ignored) {
          const button = add(restore, 'button', 'Restore ' + device);
          disable(button, reason('restore'));
          button.onclick = () => {
            if (!prefs.ignored.has(device) || !resolve('restore', { device })) return;
            prefs.ignored.delete(device);
            save();
            disclosure.focus();
          };
        }
      }

      function showFilter() {
        applied.hidden = !filter;
        clause.textContent = filter;
      }

      function reload() {
        showFilter();
        return grid.load({ expression: expression(prefs, filter) });
      }

      function save() {
        try {
          storage?.setItem(storageKey, JSON.stringify({ threshold: prefs.threshold, ignored: [...prefs.ignored] }));
        } catch {
          storage = null;
        }
        showScope();
        renderIgnored();
        reload();
      }
      function showMinimum() {
        score.textContent = Number(slider.value).toFixed(2);
        slider.setAttribute('aria-valuetext', score.textContent);
      }
      showMinimum();
      slider.oninput = showMinimum;
      slider.onchange = () => {
        const minimum = Number(slider.value);
        if (!resolve('threshold', { min_persistence: minimum })) return;
        prefs.threshold = minimum;
        showMinimum();
        save();
      };

      function selected() {
        const result = grid?.state();
        if (!result?.actionable || result.keys.length !== 1) return;
        return result.page.find(row => row.device === result.keys[0]);
      }
      ignore.onclick = () => {
        const row = selected();
        if (!row || !resolve('ignore', { device: row.device })) return;
        const result = grid.state();
        grid.select(result.start + result.page.indexOf(row), { toggle: true });
        prefs.ignored.add(row.device);
        save();
        disclosure.focus();
      };

      function receive(event) {
        if (closed || current !== state) return;
        if (event.type === 'filterByValue' || event.type === 'addToFilter') {
          filter = event.type === 'addToFilter' && filter ?
            '(' + filter + ') and ' + event.expression : event.expression;
          reload();
          return;
        }
        state.emit?.(event);
        if (event.type !== 'status') return;
        const { status, matched } = event;
        const messages = {
          loading: 'Loading observations…',
          noRows: 'Nothing keeps reappearing near you right now.',
          noMatches: 'No devices match these filters. Lower the minimum or restore a device.',
          stale: 'Stale observations. Retry to refresh.',
          denied: 'Access denied. Check your permissions.',
          unavailable: 'Device observations unavailable. Retry to refresh.',
          noDevice: 'No device observations. Open a saved group.',
          failed: 'Could not load observations. Retry to refresh.',
          invalid: 'Invalid filter. The previous results remain visible.'
        };
        summary.textContent = status === 'ready' ? matched + (matched === 1 ? ' device shown' : ' devices shown') :
          messages[status] || messages.failed;
        const row = status === 'ready' && selected();
        const blocked = reason('ignore') || (!row && 'Select one visible device to ignore.');
        disable(ignore, blocked);
        selection.textContent = blocked || 'Mark selected as mine (ignore) · ' + row.device +
          ' · Persistence ' + row.persistence.toFixed(2) + ' · ' + row.windows +
          (row.windows === 1 ? ' window' : ' windows');
        if (status === 'denied') {
          applied.hidden = true;
          ignored.hidden = true;
        } else if (['ready', 'noRows', 'noMatches'].includes(status)) {
          showFilter();
          ignored.hidden = false;
        }
      }

      renderIgnored();
      showFilter();
      grid = root.CCGrid.mount(table, {
        ...schema, documentId, revision, density: state.density, table: state.table ?? 'tails',
        expression: expression(prefs, filter), emit: receive,
        async post(url, request) {
          const reply = await state.post(url, request);
          return observations(reply, request);
        }
      });
      return grid.ready;
    }

    return { ready: update(context), update, destroy() {
      closed = true;
      grid?.destroy();
      page.remove();
    } };
  }

  const api = { version: 1, mount, catalog, schema, preferences, expression, observations };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCFollowers = api;
})(globalThis);
