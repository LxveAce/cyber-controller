(function (root) {
  'use strict';

  const pageSize = 10;
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const number = n => count(n) ? n.toLocaleString() : 'Unknown';
  const join = (...parts) => parts.filter(Boolean).join(' · ');
  const topics = new Map([
    ['target.added', 'Target added'], ['target.updated', 'Target updated'],
    ['target.removed', 'Target removed'], ['target.cleared', 'Target list cleared'],
    ['route.refused', 'Rule refused'], ['route.fired', 'Rule fired'],
    ['route.uncertain', 'Rule outcome uncertain'],
  ]);
  const outcomes = new Set(['success', 'sent', 'failed', 'partial', 'unknown', 'skipped', 'held']);
  const tabs = ['history', 'stream', 'activity', 'logs'];
  const labels = { actions: 'Action history', events: 'Target and rule events', stream: 'Cross-Comm bus events' };

  function pageOf(log, through = 0, offset = 0, limit = pageSize) {
    if (!count(log?.latest) || !Array.isArray(log.records) || log.kept === false) return null;
    if (log.latest < through) through = 0;
    const retained = log.records.length;
    const visible = log.records.filter(row => row.sequence > through).reverse();
    const start = offset < visible.length ? offset : 0;
    return { through, start, retained, hidden: retained - visible.length, total: visible.length,
      rows: visible.slice(start, start + limit) };
  }

  function chainStatus(check) {
    if (count(check?.records) && check.whole === false && count(check.first_bad) &&
        check.first_bad < check.records) {
      return { tone: 'ws-danger', text: 'Chain check failed at record ' + (check.first_bad + 1) +
        ' of ' + check.records + ', counting from the oldest. Review the original log.' };
    }
    if (check?.whole !== true || check.first_bad !== -1 || !count(check.records) ||
        !count(check.unread) || !count(check.unchecked) ||
        check.unchecked > check.unread || check.unread > check.records) {
      return { tone: 'ws-warning', text: 'Chain status unknown. Refresh the log and check again.' };
    }
    if (check.unread || !check.records) {
      return { tone: 'ws-warning', text: check.records ?
        join('Incomplete check', check.unread + ' unread', check.unchecked + ' unchecked') :
        'No records to check.' };
    }
    return { tone: 'ws-valid', text: 'Chain intact across ' + check.records +
      ' records. A rewritten log can have a valid chain.' };
  }

  function sessionSummary(data, unavailable = 'Session activity unavailable. Read session activity again.') {
    const totals = data?.totals;
    const counts = new Map([['http_command', 0], ['http_broadcast', 0], ['socket_command', 0]]);
    if (data?.schema !== 'cc.session-activity.v1' || data.scope !== 'runtime' ||
        data.observations !== 'writer_returns_only' || data.state !== 'available' ||
        !Array.isArray(data.records) || !totals || typeof totals.saturated !== 'boolean' ||
        ![totals.recorded, totals.evicted, totals.dropped].every(n => count(n) && n <= 2147483647) ||
        data.records.length !== Math.min(64, totals.recorded) ||
        totals.recorded !== totals.evicted + data.records.length) return unavailable;
    for (const [index, record] of data.records.entries()) {
      if (record?.outcome !== 'returned' || !counts.has(record.source) ||
          record.sequence !== totals.evicted + index + 1) return unavailable;
      counts.set(record.source, counts.get(record.source) + 1);
    }
    return join(totals.recorded + ' writes recorded', totals.evicted + ' evicted',
      totals.dropped + ' dropped', totals.saturated && 'Counts saturated',
      'Retained HTTP commands ' + counts.get('http_command'),
      'Broadcast writes ' + counts.get('http_broadcast'), 'Socket commands ' + counts.get('socket_command'));
  }

  function redactedExport(data) {
    const { chain, records, full, omitted, not_written: missed } = data || {};
    if (!Array.isArray(records) || !count(omitted) || typeof full !== 'boolean' ||
        !count(chain?.records) || chain.records !== records.length + omitted ||
        !count(chain.unread) || !count(chain.unchecked) || chain.unchecked > chain.unread ||
        chain.unread > omitted || typeof chain.whole !== 'boolean' ||
        (chain.whole ? chain.first_bad !== -1 || omitted !== chain.unread :
          !count(chain.first_bad) || chain.first_bad >= chain.records) ||
        (missed !== null && missed?.records !== null && !count(missed?.records))) return null;
    const safe = [];
    for (const row of records) {
      if (typeof row?.action !== 'string' || !/^[a-z][a-z0-9_]*$/.test(row.action) || (row.at !== null &&
          (typeof row.at !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)?$/.test(row.at)))) return null;
      const item = { at: row.at, action: row.action };
      for (const key of ['records', 'records_removed', 'repeats']) {
        if (!Object.hasOwn(row, key)) continue;
        if (!count(row[key])) return null;
        item[key] = row[key];
      }
      safe.push(item);
    }
    const { whole, first_bad, unread, unchecked } = chain;
    return { records: safe, chain: { whole, first_bad, unread, unchecked, records: chain.records },
      omitted, full, not_written: missed && { records: missed.records } };
  }

  function displayRow(row, actions) {
    const at = Number.isFinite(row.at) ? new Date(row.at * 1000).toLocaleString() : null;
    const base = { sequence: row.sequence, at };
    if (actions) return { ...base, action: row.action, target: row.target || null, port: row.port || null,
      status: outcomes.has(row.status) ? row.status : 'unknown' };
    return { ...base, topic: topics.get(row.topic) || 'Event',
      event: join(count(row.count) && row.count + ' removed',
        row.words || join(row.rule, row.port, row.type, row.name || row.key, row.source),
        Number.isFinite(row.rssi) && row.rssi + ' dBm', row.reason) || null };
  }

  function add(parent, tag, text, style) {
    const node = parent.ownerDocument.createElement(tag);
    if (style) node.className = style;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function status(parent, label, text) {
    const line = add(parent, 'p', text, 'ws-secondary');
    line.setAttribute('role', 'status');
    line.setAttribute('aria-label', label);
    return line;
  }

  function disable(button, reason) {
    if (!reason) return;
    button.disabled = true;
    button.title = reason;
    button.setAttribute('aria-description', reason);
  }

  function button(parent, label, run, style) {
    const node = add(parent, 'button', label, style);
    node.type = 'button';
    node.onclick = run;
    return node;
  }

  // The workspace grid emits equality clauses joined with "and" for its column tools.
  function gridPage(rows, query) {
    const { expression, revision, sort, limit, cursor } = query;
    let hits = rows;
    if (expression) {
      const clause = /(\w+)\s*==\s*("(?:\\.|[^"\\])*"|\d+)/g;
      const invalid = { revision, valid: false, diagnostic: { start: 0, end: expression.length } };
      const rest = expression.replace(clause, '#').replace(/\s/g, '');
      if (!/^\(*#(?:\)?and#)*$/.test(rest) || rest.split('(').length !== rest.split(')').length) return invalid;
      for (const [, field, literal] of expression.matchAll(clause)) {
        if (rows.length && !Object.hasOwn(rows[0], field)) return invalid;
        let value;
        try { value = JSON.parse(literal); } catch { return invalid; }
        hits = hits.filter(row => row[field] === value);
      }
    }
    const order = sort?.[0], start = Number(cursor) || 0;
    if (order) hits = hits.slice().sort((left, right) => (order.direction === 'desc' ? -1 : 1) *
      String(left[order.id] ?? '').localeCompare(String(right[order.id] ?? ''), undefined, { numeric: true }));
    return { revision, valid: true, total: rows.length, matched: hits.length,
      page: hits.slice(start, start + limit), nextCursor: start + limit < hits.length ? String(start + limit) : null };
  }

  function historyList(parent, kind, context) {
    const section = add(parent, 'section', '', 'rh-section');
    section.setAttribute('aria-label', labels[kind]);
    const line = add(section, 'div', '', 'rh-heading');
    add(line, 'h2', labels[kind]);
    const counts = add(line, 'span');
    const detail = add(section, 'p', '', 'ws-secondary');
    const bar = add(section, 'div', '', 'rh-line');
    const stream = kind === 'stream', actions = kind === 'actions';
    let log, start = 0, through = 0, rows = [], grid;
    const newer = !stream && button(bar, 'Newer', () => move(start - pageSize, through, older));
    const older = !stream && button(bar, 'Older', () => move(start + pageSize, through, newer));
    const clear = button(bar, 'Clear view', () => move(0, log.latest, restore));
    const restore = button(bar, 'Show retained', () => move(0, 0, clear));
    const note = status(bar, labels[kind] + ' rows', '');
    const form = add(section, 'form', '', 'rh-line rh-filter');
    const filter = add(form, 'input');
    filter.setAttribute('aria-label', 'Filter ' + labels[kind]);
    filter.placeholder = 'Filter this page, e.g. sequence == 1';
    add(form, 'button', 'Apply');
    button(form, 'Clear', () => { filter.value = ''; grid.load({ expression: '' }); });
    const container = add(section, 'div', '', 'rh-grid');
    const list = stream && add(section, 'ol');
    const columns = actions ? [['action', 'Action', 240], ['target', 'Target', 195],
      ['port', 'Device', 144], ['status', 'Status', 144]] :
      [['topic', 'Event', 225], ['event', 'Details', 600]];
    const fields = [['sequence', 'No.', 88], ['at', 'Local time', 225], ...columns]
      .map(([id, label, width]) => ({ id, label, width, type: id === 'sequence' ? 'integer' : 'string',
        unit: null, cardinality: 'one', nullable: id !== 'sequence' }));
    form.onsubmit = e => { e.preventDefault(); grid.load({ expression: filter.value }); };
    filter.onkeydown = e => { if (e.key === 'Escape') filter.value = grid.state().expression; };
    section.onkeydown = e => {
      if (e.key === '/' && container.contains(e.target)) { e.preventDefault(); filter.focus(); }
    };

    function move(offset, cutoff, focus) {
      start = offset;
      through = cutoff;
      show(log);
      focus.focus();
    }

    function show(next) {
      if (next.latest < log?.latest) start = through = 0;
      log = next;
      section.hidden = false;
      const view = pageOf(log, through, start, stream ? Infinity : pageSize);
      ({ through, start } = view);
      const { total, hidden, retained } = view;
      const dropped = kind === 'events' ? log.targets.dropped + log.rules.dropped : log.dropped;
      counts.textContent = join(retained + ' retained', hidden + ' hidden',
        number(dropped) + (stream ? ' evicted' : ' dropped'), 'Latest ' + log.latest);
      counts.className = dropped || hidden ? 'ws-warning' : 'ws-secondary';
      const limits = (label, item) => join(label + ' limit ' + number(item.limit),
        number(item.dropped) + ' dropped', item.gap && 'Gap in ' + label.toLowerCase());
      detail.textContent = kind === 'events' ? join(limits('Targets', log.targets), limits('Rules', log.rules)) :
        'Limit ' + number(log.limit);
      clear.disabled = !total;
      restore.hidden = !hidden;
      note.textContent = total ? (start + 1) + '–' + (start + view.rows.length) + ' of ' + total + ' · newest first' :
        hidden ? 'No new entries since you cleared this view.' : 'No rows this session.';
      form.hidden = container.hidden = stream || !total;
      if (stream) {
        list.replaceChildren();
        for (const row of view.rows) add(list, 'li', join('#' + row.sequence, row.text), 'rh-line');
        return;
      }
      newer.disabled = start === 0;
      older.disabled = start + view.rows.length >= total;
      rows = view.rows.map(row => displayRow(row, actions));
      if (grid) grid.load({ start: 0 });
      else if (total) grid = root.CCGrid.mount(container, {
        documentId: context.documentId, revision: context.revision, density: context.density,
        label: labels[kind], table: 'history-' + kind, schemaVersion: 1, rowKey: 'sequence', fields,
        sort: [{ id: 'sequence', direction: 'desc' }], post: (_, query) => gridPage(rows, query),
        emit(event) {
          if (event.type === 'filterByValue' || event.type === 'addToFilter') {
            filter.value = event.type === 'addToFilter' && filter.value ?
              '(' + filter.value + ') and ' + event.expression : event.expression;
            grid.load({ expression: filter.value });
          } else if (event.type === 'copy' || event.type === 'export') context.selectedRows?.(event);
          else context.emit?.(event);
        },
      });
    }
    section.hidden = true;
    return { show, destroy: () => grid?.destroy() };
  }

  function listen(parent, context) {
    const feed = status(parent, 'Stream connection', 'Connecting…');
    const log = { latest: 0, limit: 200, records: [], dropped: 0 };
    const view = historyList(parent, 'stream', context);
    let gap = false, frame;
    function connection(text) {
      feed.textContent = join(text, gap && 'There was a gap. The number of missing events is unknown.');
    }
    function receive(text) {
      log.records.push({ sequence: ++log.latest, text });
      if (log.records.length > log.limit) { log.records.shift(); log.dropped++; }
      if (!frame) frame = root.requestAnimationFrame(() => { frame = null; view.show(log); });
    }
    view.show(log);
    const off = context.live?.on({
      target_discovered: t => receive(join('Target', t?.target_type || '?', t?.ssid || t?.mac || '?',
        t?.rssi != null && t.rssi + ' dBm')),
      device_connected: d => receive(join('Connected', d?.port || '?')),
      device_disconnected: d => receive(join('Disconnected', d?.port || '?')),
      connect: () => connection('Connected'),
      disconnect() { gap = true; connection('Disconnected. Waiting to reconnect.'); },
      connect_error() { gap = true; connection('Stream unavailable. Reopen the page to retry.'); },
    });
    if (!off) connection('Stream unavailable. Reopen the page to retry.');
    return () => { off?.(); root.cancelAnimationFrame(frame); };
  }

  function activityRows(parent) {
    const form = add(parent, 'form', '', 'rh-line rh-filters');
    const input = (name, type) => {
      const control = add(add(form, 'label', name), 'input');
      control.type = type;
      if (type === 'datetime-local') control.step = 'any';
      return control;
    };
    const action = input('Action', 'text'), port = input('Exact port', 'text');
    const from = input('From (local)', 'datetime-local'), to = input('Through (local)', 'datetime-local');
    add(form, 'button', 'Apply filters');
    button(form, 'Reset filters', () => { form.reset(); apply(); });
    add(parent, 'p', 'Filters apply only to these rows. Check, export and permanent clear cover the whole log.',
      'ws-secondary');
    const bar = add(parent, 'div', '', 'rh-line');
    const newer = button(bar, 'Newer', () => draw(start - pageSize));
    const older = button(bar, 'Older', () => draw(start + pageSize));
    const summary = status(bar, 'Matching activity', '');
    const rows = add(parent, 'ol');
    let records = [], matched = [], start = 0;
    function draw(offset) {
      start = offset;
      newer.disabled = !start;
      older.disabled = start + pageSize >= matched.length;
      summary.textContent = join(matched.length + ' matching of ' + records.length + ' returned',
        matched.length ? (start + 1) + '–' + Math.min(start + pageSize, matched.length) + ' · newest first' :
          records.length ? 'No matches.' : 'No activity recorded.');
      rows.replaceChildren();
      for (const row of matched.slice(start, start + pageSize)) {
        const item = add(rows, 'li', '', 'rh-line');
        add(item, 'time', row.at ? new Date(row.at).toLocaleString() : 'Time unknown', 'ws-data');
        add(item, 'span', join(row.action, row.words, row.port,
          count(row.repeats) && row.repeats + ' repeats'));
      }
    }
    function apply() {
      const low = from.value ? Date.parse(from.value) : -Infinity;
      const high = to.value ? Date.parse(to.value) : Infinity;
      if (low > high || Number.isNaN(low) || Number.isNaN(high)) {
        matched = [];
        draw(0);
        summary.textContent = 'Enter a valid time range. The end must be at or after the start.';
        return;
      }
      const term = action.value.trim().toLowerCase();
      matched = records.filter(row => {
        if (term && !row.action.toLowerCase().includes(term)) return false;
        if (port.value && row.port !== port.value) return false;
        if (!from.value && !to.value) return true;
        const at = Date.parse(row.at);
        return at >= low && at <= high;
      });
      draw(0);
    }
    form.onsubmit = e => { e.preventDefault(); apply(); };
    return data => { records = data; matched = []; apply(); };
  }

  function firstTab(context) {
    let subtab = context.route?.subtab;
    // A full navigation replaces the fragment with the canonical page address.
    const entry = root.navigation?.activation;
    if (!subtab && entry?.navigationType === 'replace' && entry.from?.url) {
      const url = new URL(entry.from.url);
      if (url.origin === root.location.origin && ['/', '/reform'].includes(url.pathname) &&
          /^#(?:subtab-)?xcomm[-/:](?:hist|stream)$/.test(url.hash)) {
        subtab = context.router.resolve(url.pathname + url.hash).subtab;
      }
    }
    return subtab === 'xcomm-stream' ? 'stream' : 'history';
  }

  async function digest(bytes) {
    const hash = await root.crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, '0')).join('');
  }

  function mount(host, context) {
    const page = add(host, 'section', '', 'report-history');
    page.setAttribute('aria-label', 'Reports history');
    const doc = host.ownerDocument;
    const workspace = host.closest('#document');
    let current, close, revise, closed = false;

    function build(owner) {
      const tablist = add(page, 'div', '', 'rh-heading');
      tablist.setAttribute('role', 'tablist');
      tablist.setAttribute('aria-label', 'History views');
      const names = ['History', 'Stream', 'Activity Log', 'Application Logs'];
      const panels = {}, buttons = {}, pending = new Map();
      const operation = status(page, 'Pending operation', '');
      let active, retired = false, preview, attachment, writing;
      for (const [index, key] of tabs.entries()) {
        const tab = buttons[key] = button(tablist, names[index], () => select(key));
        const panel = panels[key] = add(page, 'section', '', 'rh-section');
        tab.setAttribute('role', 'tab');
        panel.setAttribute('role', 'tabpanel');
        panel.setAttribute('aria-label', names[index]);
        panel.id = 'history-' + key;
        tab.setAttribute('aria-controls', panel.id);
        tab.onkeydown = e => {
          const target = { ArrowLeft: (index + 3) % 4, ArrowRight: (index + 1) % 4, Home: 0, End: 3 }[e.key];
          if (target == null) return;
          e.preventDefault();
          buttons[tabs[target]].click();
          buttons[tabs[target]].focus();
        };
      }

      function reason(key) {
        return owner.registry.reason('history.' + key, owner);
      }

      function command(parent, key, run) {
        const item = owner.registry.commands.find(c => c.id === 'history.' + key);
        if (!item) return;
        const danger = item.confirmation === 'required' && item.dangerClass.join(' · ');
        const control = button(parent, join(item.label, danger), run, danger && 'ws-danger');
        disable(control, reason(key));
        if (danger) {
          control.dataset.historyAct = key;
          if (writing) control.disabled = true;
        }
        return control;
      }

      function setWriting(key) {
        writing = key && { key, sent: false };
        operation.textContent = key ? 'Waiting for confirmation…' : '';
        for (const control of page.querySelectorAll('[data-history-act]')) {
          control.disabled = !!key || !!reason(control.dataset.historyAct);
        }
      }

      function sent({detail}) {
        if (writing && detail === 'history.' + writing.key) {
          writing.sent = true;
          const item = owner.registry.commands.find(c => c.id === detail);
          operation.textContent = 'Sent “' + item.label + '”. Waiting for a result…';
        }
      }

      function select(key) {
        if (active === key) return;
        if (active === 'activity') cancel();
        active = key;
        for (const name of tabs) {
          buttons[name].setAttribute('aria-selected', String(key === name));
          buttons[name].tabIndex = key === name ? 0 : -1;
          panels[name].hidden = key !== name;
        }
        if (key === 'history') refresh();
        if (key === 'activity') refreshActivity();
        if (key === 'logs') refreshLogs();
      }

      function clearRaw(result) {
        if (result && owner.document?.result === result) {
          owner.document.result = null;
          doc.getElementById('work-raw')?.replaceChildren();
        }
      }

      async function attempt(key, data = {}) {
        if (retired) return;
        const blocked = reason(key);
        if (blocked) return { state: 'refused', reason: blocked };
        try {
          const answer = await owner.attempt('history.' + key, data);
          clearRaw(answer.result);
          return answer;
        } catch { return { state: 'unknown' }; }
      }

      async function read(key, note, show, request = attempt(key)) {
        const ticket = {};
        pending.set(key, ticket);
        note.className = 'ws-secondary';
        note.textContent = 'Loading…';
        const reply = await request;
        if (retired || pending.get(key) !== ticket) return;
        pending.delete(key);
        const data = reply.state === 'done' && reply.result;
        if (data && data.kept !== false) {
          note.textContent = '';
          if (show(data) !== false) { note.dataset.loaded = 'yes'; return; }
        }
        note.className = 'ws-warning';
        note.textContent = join(note.dataset.loaded ? 'Stale data.' : 'Unavailable.',
          reply.reason || (data?.kept === false && 'No log is kept.'), 'Try again.');
      }

      const historyBar = add(panels.history, 'div', '', 'rh-line');
      command(historyBar, 'refresh', refresh);
      const historyStatus = status(historyBar, 'History status', '');
      const actions = historyList(panels.history, 'actions', owner);
      const events = historyList(panels.history, 'events', owner);
      function refresh() {
        read('refresh', historyStatus, data => { actions.show(data.actions); events.show(data); });
      }
      const unsubscribe = listen(panels.stream, owner);

      const bar = add(panels.activity, 'div', '', 'rh-line');
      const refreshButton = command(bar, 'activity.refresh', refreshActivity);
      command(bar, 'check', () => read('check', chain, data => {
        const verdict = chainStatus(data);
        chain.className = verdict.tone;
        chain.textContent = data.whole && data.unread ? verdict.text :
          join(verdict.text, number(data.unread) + ' unread', number(data.unchecked) + ' unchecked');
      }));
      const reviewButton = command(bar, 'review', review);
      const activityStatus = status(bar, 'Activity status', '');
      const totals = add(panels.activity, 'p');
      const warning = add(panels.activity, 'p', '', 'ws-warning');
      const chain = status(panels.activity, 'Chain status', '');
      const change = status(panels.activity, 'Activity change', '');
      const exportStatus = status(panels.activity, 'Export status', '');
      const box = add(panels.activity, 'section', '', 'rh-review');
      box.hidden = true;
      const recent = add(panels.activity, 'section', '', 'rh-section');
      recent.setAttribute('aria-label', 'Recent activity');
      recent.hidden = true;
      const display = activityRows(recent);
      const session = add(panels.activity, 'section', '', 'rh-section');
      const sessionBar = add(session, 'div', '', 'rh-heading');
      add(sessionBar, 'h2', 'Current session activity');
      command(sessionBar, 'session', () => read('session', sessionNote, data => {
        const summary = sessionSummary(data, null);
        if (!summary) return false;
        sessionSummaryLine.textContent = summary;
      }));
      const sessionNote = status(session, 'Session activity', '');
      const sessionSummaryLine = add(session, 'p');
      add(session, 'p', 'A returned write does not confirm what happened on the board.', 'ws-secondary');
      const files = add(panels.activity, 'section', '', 'rh-section');
      files.hidden = true;
      add(files, 'h2', 'Retained activity files · oldest first', 'rh-heading');
      const proof = add(add(files, 'label', 'Current admin password or recovery code (leave blank if no gate)'), 'input');
      proof.type = 'password';
      proof.autocomplete = 'off';
      disable(proof, reason('clear'));
      add(files, 'p', reason('clear') || 'Permanent clear removes all records, including hidden rows and new arrivals.',
        'ws-warning');
      const retained = add(files, 'ul');
      command(files, 'clear', () => mutate('clear', {}));

      function invalidate() {
        pending.delete('check');
        chain.className = 'ws-secondary';
        chain.textContent = '';
        chain.removeAttribute('data-loaded');
        proof.value = '';
        retirePreview();
      }

      function refreshActivity() {
        invalidate();
        read('activity.refresh', activityStatus, data => {
          totals.textContent = join(data.storage === 'disk' ? 'On disk' : 'In memory until the app closes',
            number(data.bytes) + ' of ' + number(data.limitBytes) + ' bytes',
            data.records.length + ' recent records', number(data.unread) + ' unread');
          warning.textContent = join(data.storage === 'disk' &&
            'The log is unencrypted and outside the vault. Anyone with access to these files can read it.',
            data.olderRecords && 'Older records may contain passwords from commands.',
            data.full && 'Log full.', data.notWritten && (data.notWritten.records === null ?
              'An unknown number of records were not written.' : number(data.notWritten.records) + ' records not written.'),
            data.message);
          recent.hidden = files.hidden = false;
          display(data.records);
          retained.replaceChildren();
          if (!data.files.length) add(retained, 'li', 'No retained files.');
          for (const file of data.files) {
            const row = add(retained, 'li', '', 'rh-line');
            add(row, 'span', file.name, 'ws-data');
            add(row, 'span', join(number(file.bytes) + ' bytes', file.start || 'Start unknown',
              file.end || 'End unknown', file.current ? 'Current' : file.eligible ? 'Oldest · Eligible' : 'Keep until oldest',
              file.first === null && 'No readable first record'));
            if (file.eligible) command(row, 'delete', () => mutate('delete', { file: file.name, first: file.first }));
          }
        });
      }

      const logsBar = add(panels.logs, 'div', '', 'rh-line');
      const logsButton = command(logsBar, 'logs.refresh', refreshLogs);
      const logStatus = status(logsBar, 'Application logs status', '');
      const removed = status(panels.logs, 'Application log change', '');
      const logs = add(panels.logs, 'div', '', 'rh-section');
      function refreshLogs() {
        read('logs.refresh', logStatus, data => {
          logs.replaceChildren();
          add(logs, 'p', join('Limit ' + number(data.limitBytes) + ' bytes',
            number(data.notWritten) + ' writes missed', data.elsewhere && 'The active log is elsewhere.',
            data.full && 'Log full.', data.message), data.full || data.notWritten ? 'ws-warning' : '');
          for (const event of data.launcherFaults) add(logs, 'p',
            join('Launcher fault', event.stage, new Date(event.at * 1000).toLocaleString()), 'ws-warning');
          if (!data.files.length) add(logs, 'p', 'No application logs here.');
          const list = add(logs, 'ul');
          for (const file of data.files) {
            const row = add(list, 'li', '', 'rh-line');
            add(row, 'span', file.name, 'ws-data');
            add(row, 'span', join(number(file.size) + ' bytes', 'Last write ' +
              new Date(file.written * 1000).toLocaleString(), file.current && 'Current'));
            if (!file.current) command(row, 'remove', () => mutate('remove', { file: file.name }));
          }
        });
      }

      async function mutate(key, data) {
        if (retired || writing) return;
        setWriting(key);
        const app = key === 'remove', line = app ? removed : change;
        if (!app) data.current = proof.value;
        proof.value = '';
        line.textContent = '';
        const reply = await attempt(key, data);
        if (!app) data.current = '';
        if (retired) return;
        const sent = writing.sent;
        setWriting(null);
        const result = reply.result;
        if (reply.state === 'refused' || reply.state === 'stale') {
          line.textContent = reply.reason ? join(sent ? 'No change made.' : 'No change was sent.', reply.reason) :
            'Cancelled. No change requested.';
          if (!reply.reason) return;
        } else if (reply.state !== 'done') {
          line.textContent = 'Outcome unknown. Check the refreshed list before trying again.';
        } else if (app) {
          line.textContent = 'Removed ' + result.deleted + '.';
        } else {
          const label = result.removed === 1 ? ' record removed' : ' records removed';
          line.textContent = result.partial ? result.message : join(number(result.removed) + label,
            count(result.lines) && result.lines + ' lines', 'Recording status ' + result.recorded, result.message);
        }
        if (app) { invalidate(); refreshLogs(); if (active === 'logs') logsButton?.focus(); }
        else { refreshActivity(); if (active === 'activity') refreshButton?.focus(); }
      }

      let pageReview, latestExport;
      function retirePreview() {
        latestExport = null;
        pending.delete('review');
        if (attachment) root.URL.revokeObjectURL(attachment);
        attachment = preview = null;
        box.hidden = true;
        box.replaceChildren();
        exportStatus.textContent = '';
        exportStatus.removeAttribute('data-loaded');
      }

      async function review() {
        retirePreview();
        const request = pageReview = attempt('review');
        await read('review', exportStatus, showPreview, request);
        if (pageReview === request) pageReview = null;
      }

      async function exported({detail}) {
        if (detail?.kind !== 'activityExport') return;
        clearRaw(detail);
        // The shell mirrors both page and palette reads. Only the latter should switch tabs.
        const ticket = latestExport = {};
        if (pageReview && (await pageReview).result === detail) return;
        if (retired || latestExport !== ticket) return;
        select('activity');
        retirePreview();
        if (showPreview(detail) === false) exportStatus.textContent = 'Export unavailable. Try again.';
      }

      function showPreview(data) {
        let safe;
        try { safe = redactedExport(JSON.parse(data.text)); } catch { return false; }
        if (!safe || !/^[a-f0-9]{64}$/.test(data.digest)) return false;
        preview = { bytes: new TextEncoder().encode(data.text), digest: data.digest };
        box.hidden = false;
        add(box, 'h2', 'Redacted activity log export');
        const verdict = chainStatus(safe.chain);
        add(box, 'p', 'Original log · ' + verdict.text, verdict.tone);
        add(box, 'p', join(safe.records.length + ' records · oldest first', safe.omitted + ' omitted',
          safe.full && 'Log full', safe.not_written && number(safe.not_written.records) + ' records not written.'));
        add(box, 'pre', data.text);
        const controls = add(box, 'div', '', 'rh-line');
        command(controls, 'download', download);
        button(controls, 'Cancel export', () => { retirePreview(); reviewButton.focus(); });
      }

      async function download() {
        if (!preview || writing || retired) return;
        const copy = preview;
        setWriting('download');
        const reply = await attempt('download', { digest: copy.digest });
        let message = reply.reason || 'Export cancelled.';
        try {
          if (copy !== preview || retired) return;
          if (reply.state === 'done' && reply.result.digest === copy.digest &&
              await digest(copy.bytes) === copy.digest) {
            if (copy !== preview || retired) return;
            if (attachment) root.URL.revokeObjectURL(attachment);
            attachment = root.URL.createObjectURL(new Blob([copy.bytes], { type: 'application/json' }));
            const link = add(box, 'a');
            link.download = 'activity-log.json';
            link.href = attachment;
            link.click();
            link.remove();
            exportStatus.textContent = 'Download requested.';
            return;
          }
          if (reply.state !== 'refused') message = 'Export could not be verified. Review it again.';
        } catch { message = 'Export could not be verified. Review it again.'; }
        finally { if (!retired) setWriting(null); }
        if (copy !== preview || retired) return;
        retirePreview();
        exportStatus.textContent = message;
        reviewButton.focus();
      }

      function cancel() {
        proof.value = '';
        retirePreview();
      }
      doc.addEventListener('cancelConfirmation', cancel);
      doc.addEventListener('deviceChanged', cancel);
      workspace?.addEventListener('workspaceCommandSent', sent);
      workspace?.addEventListener('result', exported);
      revise = next => {
        owner = next;
        pending.clear();
        invalidate();
        if (writing?.key === 'download') exportStatus.textContent = 'The page changed. Review the export again.';
        sessionNote.textContent = '';
        sessionSummaryLine.textContent = '';
        sessionNote.removeAttribute('data-loaded');
        queueMicrotask(() => {
          if (retired) return;
          if (active === 'history') refresh();
          if (active === 'activity' && !writing) refreshActivity();
          if (active === 'logs' && writing?.key !== 'remove') refreshLogs();
        });
      };
      // The shell finishes installing the new document revision after update returns.
      queueMicrotask(() => { if (!retired) select(firstTab(owner)); });
      return () => {
        retired = true;
        revise = null;
        workspace?.removeEventListener('workspaceCommandSent', sent);
        workspace?.removeEventListener('result', exported);
        doc.removeEventListener('cancelConfirmation', cancel);
        doc.removeEventListener('deviceChanged', cancel);
        if (writing) owner.emit?.('cancelConfirmation');
        cancel();
        unsubscribe();
        actions.destroy();
        events.destroy();
        page.replaceChildren();
      };
    }

    function update(next) {
      if (closed || (current && next.documentId === current.documentId && next.revision < current.revision)) return;
      const merged = { ...current, ...next };
      if (revise && merged.registry && ['documentId', 'host', 'role', 'connected'].every(k => current[k] === merged[k]) &&
          JSON.stringify(current.capabilities) === JSON.stringify(merged.capabilities) &&
          current.registry.commands.filter(c => c.id.startsWith('history.')).every(c =>
            current.registry.reason(c.id, current) === merged.registry.reason(c.id, merged))) {
        if (current.revision !== merged.revision || current.registry.revision !== merged.registry.revision) {
          revise(merged);
        }
        current = merged;
        return;
      }
      close?.();
      current = merged;
      if (!current.registry || current.connected === false || current.registry.reason('history.refresh', current)) {
        page.replaceChildren();
        status(page, 'History status', 'History unavailable. Reopen the page to check access.');
        close = () => page.replaceChildren();
        return;
      }
      close = build(current);
    }

    update(context);
    return { update, destroy() { closed = true; close?.(); close = null; page.remove(); } };
  }

  const api = Object.freeze({ version: 1, mount, pageOf, displayRow, chainStatus, redactedExport, sessionSummary });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCHistory = api;
})(globalThis);
