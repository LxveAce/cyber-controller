(function (root) {
  'use strict';

  const fields = [
    ['ssid', 'SSID'], ['mac', 'MAC'], ['target_type', 'Type'], ['vendor', 'Vendor'],
    ['rssi', 'RSSI', 'number', 'dBm'], ['channel', 'Channel', 'number'],
    ['device_source', 'Source'], ['last_seen', 'Last seen', 'timestamp'],
    ['age', 'Age', 'number', 's'],
  ].map(([id, label, type = 'string', unit]) => ({
    id, label, type, unit, nullable: true, cardinality: 'one', hidden: id === 'age',
  }));
  const commands = new Map([['', 'write'], ['lab-only', 'lab'], ['illegal-tx', 'restricted']]);
  const join = (...parts) => parts.filter(Boolean).join(' · ');
  const value = x => x == null || x === '' ? 'Unknown' : String(x);
  const keyOf = row => row.target_type + ':' + row.mac;
  const unique = (list, matches) => {
    const found = list.filter(matches);
    return found.length === 1 ? found[0] : null;
  };

  function selectedTarget(pool, row) {
    if (!row || keyOf(row) !== row.key) return null;
    const target = pool.get(row.key);
    if (!target || target.device_source !== row.device_source || target.ssid !== row.ssid ||
        target.extra?.index !== row.extra?.index || target.extra?.ap_mac !== row.extra?.ap_mac) {
      return null;
    }
    return target;
  }

  function refusal(fixture, target, board, action) {
    const offer = unique(fixture.offers, o => o.target === keyOf(target));
    if (!offer || !board.port || !board.firmware ||
        unique(offer.boards, b => b.port === board.port) !== board ||
        !action.name || unique(board.actions, a => a.name === action.name) !== action) {
      return 'Target or device identity changed. Refresh the pool.';
    }
    if (!commands.has(action.danger)) return 'Unknown action classification. Refresh the pool.';
    if (action.needs_argument) return 'This action needs an argument. Open the device console.';
    if (!Array.isArray(action.lines) || !action.lines.length || action.lines.length > 8 ||
        action.lines.some(line => typeof line !== 'string' || !line.trim())) {
      return 'Action lines unavailable. Refresh the pool.';
    }
    if (action.uses_index === false && !action.check && !action.doubt && !action.names?.length) return '';
    const index = target.extra?.index;
    const row = unique(fixture.boardRows || [], r => r.port === board.port && r.row === index);
    const address = target.target_type === 'client' ? target.extra?.ap_mac : target.mac;
    if (action.uses_index !== true || !Number.isSafeInteger(index) || index < 0 ||
        target.device_source !== board.port || !row || row.firmware !== board.firmware ||
        !address || row.mac?.toLowerCase() !== address.toLowerCase() ||
        action.names?.some(n => n.row === index && n.name != null && n.name !== target.ssid)) {
      return 'Board row identity is stale or unknown. Refresh and select the target again.';
    }
    return '';
  }

  function outcome(reply, request) {
    const unknown = 'Result unknown. Check the simulated record before trying again.';
    if (!reply) return unknown;
    if (reply.status === 'sent') {
      if (reply.port !== request.port || reply.action !== request.action ||
          JSON.stringify(reply.lines) !== request.lines) return unknown;
      return join('Sent. Device effect unconfirmed.', reply.note);
    }
    if (reply.status === 'partly' || reply.status === 'unknown') {
      const state = reply.status === 'partly' ? 'Partial write' : 'Uncertain write';
      return join(state, value(reply.written) + ' of ' + value(reply.of) + ' lines written', reply.error);
    }
    if (reply.sent === 0) return join('No action lines sent.', reply.error);
    if (reply.label) return join('Review required', reply.label);
    return reply.error ? join('Refused', reply.error) : unknown;
  }

  function add(parent, tag, text, style) {
    const el = parent.ownerDocument.createElement(tag);
    if (style) el.className = style;
    if (text != null) el.textContent = text;
    parent.append(el);
    return el;
  }

  function summary(parent, fixture) {
    const { freshness: f = {}, channels: c = {}, targets, dropped } = fixture;
    const occupancy = Object.entries(c.per_channel || {}).filter(([ch]) => ch >= 1 && ch <= 14)
      .map(([ch, n]) => 'Ch ' + ch + ' × ' + value(n)).join(', ');
    const stats = add(parent, 'dl', '', 'ta-stats');
    for (const [name, text] of [
      ['Shared Target Pool', join(targets.length + ' targets', value(dropped) + ' dropped')],
      ['Pool freshness', join(value(f.fresh) + ' live', value(f.recent) + ' aging', value(f.stale) + ' stale')],
      ['Last seen', join('Newest ' + value(f.newest_age_sec) + ' s', 'Oldest ' + value(f.oldest_age_sec) + ' s')],
      ['Clearest 2.4 GHz channel', join(value(c.recommend_24), 'Overlap load ' + value(c.recommend_24_load))],
      ['2.4 GHz occupancy', value(occupancy)],
    ]) {
      const group = add(stats, 'div');
      add(group, 'dt', name, 'ws-secondary');
      add(group, 'dd', text);
    }
  }

  function mount(host, context) {
    const { documentId, simulate, queryFixture, emit } = context;
    const doc = host.ownerDocument;
    const page = add(host, 'section', '', 'target-actions');
    page.setAttribute('aria-label', 'Target actions');
    const body = add(page, 'div');
    const notice = add(page, 'p', '', 'ta-notice');
    notice.setAttribute('role', 'status');
    const receipt = add(page, 'p', '', 'ta-notice');
    receipt.setAttribute('role', 'status');
    const controls = new Map();
    let current = { ...context, revision: -1 };
    let grid, fixture, pool, dialog, pending, destroyed = false;

    function cancel() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
      notice.textContent = 'Review cancelled.';
    }

    function invalidate() {
      cancel();
      if (pending) {
        pending = null;
        notice.textContent = 'Selection changed. Previous result unknown.';
      }
    }

    function sync() {
      for (const control of controls.values()) {
        const reason = current.registry.reason(control.item.id, current) || control.reason ||
          (!simulate && 'Simulator unavailable.') || (pending && 'Waiting for a simulated result.');
        control.button.disabled = !!reason;
        control.button.title = reason || '';
        control.button.setAttribute('aria-description', reason || '');
      }
    }

    function command(parent, key, request, reason, detail = '') {
      const id = 'target-actions.' + key;
      const item = current.registry.commands.find(c => c.id === id);
      if (!item || !item.roles.includes(current.role) || !item.hosts.includes(current.host)) return;
      const review = item.confirmation === 'required';
      const label = join(item.label, review && item.dangerClass.join(' + '), ...item.qualifiers);
      const button = add(parent, 'button', label, review ? 'ws-danger' : '');
      button.type = 'button';
      button.onclick = () => {
        if (controls.get(id)?.button === button) invoke(id);
      };
      controls.set(id, { item, button, reason, request, detail, key });
      return button;
    }

    function resolve(control, event) {
      sync();
      if (controls.get(event.id) !== control || control.button.disabled || destroyed) return false;
      try {
        return current.registry.resolve(event, current).handler === event.id;
      } catch {
        notice.textContent = 'Review expired. Refresh the pool.';
        return false;
      }
    }

    function invoke(id) {
      const control = controls.get(id);
      if (control) return start(control, control.request);
    }

    function start(control, request) {
      if (dialog || pending || destroyed) return;
      const event = Object.freeze({ documentId, revision: current.revision, id: control.item.id,
        registryRevision: current.registry.revision, request: Object.freeze(request) });
      if (!resolve(control, event)) return;
      if (control.item.confirmation === 'none') return submit(control, event);
      review(control, event);
    }

    function review(control, event, question) {
      const { request } = event;
      const modal = dialog = add(page, 'dialog');
      const title = question ? 'Review uncertain row' : request.action ? 'Confirm dangerous command' :
        control.key === 'clear' ? 'Clear Target Pool' : 'Export targets to CSV';
      modal.setAttribute('aria-label', title);
      const top = add(modal, 'div', '', 'ta-line');
      add(top, 'button', 'STOP ALL', 'emergency').onclick = () => {
        cancel();
        if (context.requestStop) context.requestStop();
        else doc.getElementById('stop-all')?.click();
      };
      add(top, 'h2', title);
      add(modal, 'p', control.button.textContent, 'ws-danger');
      const detail = request.selection ? 'Export selected rows only. No file will be written.' : control.detail;
      add(modal, 'p', join('Simulation only', 'Revision ' + event.revision, detail));
      if (request.selection) add(modal, 'pre', request.selection);
      if (question) add(modal, 'p', question, 'ws-warning');
      if (request.action) add(modal, 'pre', request.lines);
      let file;
      if (control.key === 'export') {
        file = add(add(modal, 'label', 'Simulated file name '), 'input');
        file.value = request.file;
      }
      const bar = add(modal, 'div', '', 'ta-line');
      const back = add(bar, 'button', 'Cancel');
      back.onclick = cancel;
      modal.oncancel = e => { e.preventDefault(); cancel(); };
      const verb = question ? 'Acknowledge row and simulate' : request.action ? 'Simulate action' :
        file ? 'Simulate export' : 'Clear All';
      add(bar, 'button', verb, 'ws-danger').onclick = () => {
        if (modal !== dialog || !resolve(control, event)) return;
        if (file && !file.value.trim()) return file.focus();
        const next = file ? Object.freeze({ ...event,
          request: Object.freeze({ ...request, file: file.value.trim() }) }) : event;
        cancel();
        submit(control, next);
      };
      modal.showModal();
      back.focus();
    }

    async function submit(control, event) {
      if (!resolve(control, event)) return;
      pending = event;
      sync();
      const { request } = event;
      const label = join('Simulation', control.button.textContent, request.port, request.action, request.target);
      const confirmation = WorkspaceRoutes.confirmationSignal(doc);
      notice.textContent = join(label, 'Waiting for result.');
      try {
        const reply = await simulate(event);
        if (event !== pending) return;
        if (request.action) {
          if (reply?.number_doubt === true && reply.label && !request.acknowledge_number_doubt) {
            if (confirmation.aborted) {
              notice.textContent = 'Review cancelled.';
              return;
            }
            const next = Object.freeze({ ...event, request: Object.freeze({
              ...request, acknowledge_number_doubt: true,
            }) });
            review(control, next, reply.label);
            notice.textContent = join(label, outcome(reply, request));
            return;
          }
          notice.textContent = '';
          receipt.textContent = join(label, outcome(reply, request), request.lines);
          receipt.classList.toggle('ws-warning', reply?.status !== 'sent');
        } else if (reply?.ok === true) {
          if (control.key === 'refresh' || control.key === 'clear') {
            if (reply.fixture?.synthetic !== true || !Array.isArray(reply.fixture.targets)) {
              notice.textContent = join(label, 'Pool state unknown. Refresh again.');
              return;
            }
            render(reply.fixture);
          }
          notice.textContent = join(label, reply.message || 'Completed.', request.file);
        } else notice.textContent = join(label, reply?.error || 'Result unknown.');
      } catch {
        if (event === pending) notice.textContent = join(label, 'Result unknown. Refresh to check.');
      } finally {
        if (event === pending) {
          pending = null;
          sync();
          if (!dialog) controls.get(event.id)?.button.focus();
        }
      }
    }

    function selection(parent, state) {
      invalidate();
      parent.replaceChildren();
      for (const [id, control] of controls) {
        if (!control.button.isConnected) controls.delete(id);
      }
      const key = state.keys[0];
      const row = state.actionable && state.keys.length === 1 &&
        unique(state.page, row => row.key === key);
      const target = selectedTarget(pool, row);
      const reason = state.hidden ? 'Selection hidden. Show the selected row.' :
        row && !target ? 'Target identity changed. Refresh the pool.' :
        !target ? 'Select one visible target.' : '';
      const title = add(parent, 'div', '', 'ta-line ta-heading');
      add(title, 'h3', target ? 'Actions for ' + value(target.ssid) : 'Target actions');
      add(title, 'span', target ? join(target.key, 'Source ' + value(target.device_source)) : reason,
        'ws-secondary');
      const tools = add(parent, 'div', '', 'ta-line');
      const request = { target: key };
      command(tools, 'macro', request, reason);
      command(tools, 'operate', { ...request, port: target?.device_source },
        reason || (!target.device_source && 'Source device unknown.'));
      command(tools, 'mac', request, reason || (!target.mac && 'MAC unknown.'));
      command(tools, 'ssid', request, reason || (!target.ssid && 'SSID unknown.'));
      if (!target || current.role !== 'operator') return;
      const offer = unique(fixture.offers || [], o => o.target === key);
      const options = offer?.boards.flatMap(board => board.actions.map(action => ({ board, action })));
      if (!options?.length) {
        add(parent, 'p', offer?.none || 'Action list unavailable. Refresh the pool.', 'ws-warning');
        return;
      }
      const line = add(parent, 'div', '', 'ta-line');
      const picker = add(add(line, 'label', 'Device and action '), 'select');
      picker.setAttribute('aria-label', 'Device and action');
      for (const { board, action } of options) {
        const kind = action.danger === '' ? 'WRITES' : commands.has(action.danger) ? 'TX' : 'Unknown';
        add(picker, 'option', join(board.port, board.firmware, action.name, kind, action.danger));
      }
      const button = add(line, 'div');
      const details = add(parent, 'div', '', 'ta-details');
      function showAction() {
        invalidate();
        button.replaceChildren();
        details.replaceChildren();
        for (const name of commands.values()) controls.delete('target-actions.' + name);
        const { board, action } = options[picker.selectedIndex];
        const problem = refusal(fixture, target, board, action);
        const description = join(action.category, action.description);
        const identity = join(key, target.ssid, board.port, board.firmware, action.name,
          action.uses_index && 'Row ' + value(target.extra?.index));
        const names = action.names?.map(n => 'Row ' + n.row + ' · ' + value(n.name)).join('\n');
        const warnings = join(action.doubt, action.label, names, action.check);
        add(details, 'p', description);
        if (warnings) add(details, 'p', warnings, 'ws-warning');
        if (problem) add(details, 'p', problem, 'ws-danger');
        const name = commands.get(action.danger);
        if (!name) return;
        const lines = JSON.stringify(action.lines);
        const run = command(button, name, { target: key, port: board.port, action: action.name,
          lines, acknowledge_number_doubt: false }, problem, join(identity, description, warnings));
        if (run && lines) add(details, 'pre', join(run.textContent, lines));
        sync();
      }
      picker.onchange = showAction;
      showAction();
    }

    function render(data) {
      grid?.destroy();
      grid = null;
      controls.clear();
      body.replaceChildren();
      receipt.textContent = '';
      fixture = null;
      pool = null;
      const { registry, role, host, status, denied, connected } = current;
      const refresh = registry?.commands.find(c => c.id === 'target-actions.refresh');
      if (denied || status === 'denied' || !refresh || !refresh.roles.includes(role) || !refresh.hosts.includes(host)) {
        notice.textContent = !denied && status !== 'denied' && !refresh
          ? 'Target actions are not connected in this build.' : 'Access denied. Check your permissions.';
        return;
      }
      if (status === 'loading' || status === 'failed' || status === 'unavailable' || data?.synthetic !== true ||
          !Array.isArray(data.targets) || !queryFixture) {
        notice.textContent = status === 'loading' ? 'Loading targets.' :
          status === 'failed' ? 'Could not load targets. Refresh the pool.' :
            'Target actions unavailable. Load a synthetic pool.';
        return;
      }
      fixture = structuredClone(data);
      const rows = fixture.targets.map(t => ({ ...t, key: keyOf(t),
        ssid: t.extra?.name_incomplete ? null : t.ssid }));
      pool = new Map(rows.map(t => [t.key, t]));
      if (rows.some(t => !t.mac || !t.target_type) || pool.size !== rows.length) {
        notice.textContent = 'Target identity missing or duplicated. Refresh the pool.';
        return;
      }
      const stale = connected === false || status === 'stale';
      current.capabilities = { ...current.capabilities, fixture: !stale };
      const head = add(body, 'div', '', 'ta-line ta-heading');
      add(head, 'h2', 'Target Pool');
      add(head, 'span', join('Simulation only', 'No device activity', role === 'viewer' && 'Read only',
        stale && 'Stale snapshot. Reconnect to refresh.'), 'ws-warning');
      command(head, 'refresh', {});
      const count = rows.length;
      const empty = !count && 'No targets in the shared pool yet. Load a scan.';
      command(head, 'export', { count, file: 'cyber-controller-targets.csv', selection: '' }, empty,
        'Export all ' + count + ' targets, including hidden rows. No file will be written.');
      command(head, 'clear', { count }, empty,
        'Clear all ' + count + ' targets from the simulated shared pool, including hidden rows.');
      summary(body, fixture);
      if (empty) add(body, 'p', empty);
      const form = add(body, 'form', '', 'ta-line ta-filter');
      const expression = add(form, 'input');
      expression.placeholder = 'Filter by SSID, MAC, or type…';
      expression.setAttribute('aria-label', 'Display filter');
      add(form, 'button', 'Apply');
      const reset = add(form, 'button', 'Clear filter');
      reset.type = 'button';
      const label = add(form, 'label');
      const live = add(label, 'input');
      live.type = 'checkbox';
      label.append(' Live view (45 s)');
      const list = add(body, 'div', '', 'ta-pool');
      const panel = add(body, 'section', '', 'ta-panel');
      panel.setAttribute('aria-label', 'Selection review');
      const queryRows = structuredClone(rows);
      function apply() {
        const text = expression.value.trim();
        const filter = !live.checked ? text : text ? '(' + text + ') and age <= 45' : 'age <= 45';
        return grid.load({ expression: filter });
      }
      form.onsubmit = e => { e.preventDefault(); apply(); };
      live.onchange = apply;
      reset.onclick = () => { expression.value = ''; live.checked = false; apply(); };
      expression.onkeydown = e => {
        if (e.key === 'Escape') {
          expression.value = grid.state().expression;
          live.checked = false;
        }
      };
      list.onkeydown = e => {
        if (e.shiftKey && e.key === 'F10') {
          e.preventDefault();
          panel.querySelector('select,button:enabled')?.focus();
        }
      };
      grid = root.CCGrid.mount(list, {
        documentId, revision: current.revision, label: 'Shared Target Pool', density: current.density,
        table: 'targets', schemaVersion: 1, rowKey: 'key', fields, sort: [],
        post: (url, query) => queryFixture(url, query, queryRows),
        emit(event) {
          if (event.type === 'status' && grid) {
            selection(panel, grid.state());
            sync();
            emit?.({ ...event, dropped: fixture.dropped });
          } else if (event.type === 'filterByValue' || event.type === 'addToFilter') {
            const old = expression.value.trim();
            expression.value = event.type === 'addToFilter' && old ?
              '(' + old + ') and ' + event.expression : event.expression;
            apply();
          } else if (event.type === 'export') {
            const control = controls.get('target-actions.export');
            if (!control || stale) {
              notice.textContent = 'Export requires an operator and a current pool.';
              return;
            }
            start(control, { ...control.request, count: event.keys.length,
              selection: JSON.stringify({ targets: event.keys, fields: event.fields }) });
          } else if (event.type === 'copy') {
            if (!stale) emit?.(event);
          } else emit?.(event);
        },
      });
      sync();
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      invalidate();
      notice.textContent = '';
      current = { ...current, ...next, context: 'document' };
      render(next.fixture);
    }

    doc.addEventListener('cancelConfirmation', cancel);
    doc.addEventListener('deviceChanged', invalidate);
    update(context);
    return { update, invoke, cancelConfirmation: cancel, destroy() {
      destroyed = true;
      invalidate();
      grid?.destroy();
      controls.clear();
      doc.removeEventListener('cancelConfirmation', cancel);
      doc.removeEventListener('deviceChanged', invalidate);
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, refusal, outcome });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCTargetActions = api;
})(globalThis);
