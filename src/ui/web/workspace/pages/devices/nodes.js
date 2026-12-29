(function (root) {
  'use strict';

  const fields = [
    ['id', 'Node', 'number'], ['label', 'Label'], ['role', 'Role'],
    ['connected', 'Connected'], ['attached', 'Attached'], ['link', 'Wireless link'],
    ['tx_epoch', 'TX epoch', 'number'], ['rx_epoch', 'RX epoch', 'number'], ['port', 'Node port'],
  ].map(([key, label, type = 'string']) => ({
    id: 'node.' + key, label, type, unit: null, cardinality: 'one',
    nullable: key !== 'id', pinned: key === 'id',
  }));

  const NEEDS_VAULT = 'Node keys need an open vault. Set up the access gate in Settings, Access, ' +
    'or start the app again and unlock it.';
  const roles = ['host', 'node'];
  const validId = id => Number.isInteger(id) && id >= 0 && id <= 65535;
  const text = value => typeof value === 'string' && value.trim() ? value : null;
  const yesNo = value => value === true ? 'Yes' : value === false ? 'No' : null;
  const epoch = value => Number.isSafeInteger(value) && value >= 0 ? value : null;

  function row(node) {
    const attached = node.attached === true;
    const stale = node.stale === true || (attached && node.connected === false);
    let link = null;
    if (stale) link = 'Stale';
    else if (attached && node.connected === true) {
      if (node.verified === true) link = 'Verified';
      if (node.verified === false) link = 'Unverified';
    }
    return {
      'node.id': node.node_id, 'node.label': text(node.label),
      'node.role': roles.includes(node.role) ? node.role : null,
      'node.tx_epoch': epoch(node.tx_epoch), 'node.rx_epoch': epoch(node.rx_epoch),
      'node.connected': yesNo(node.connected), 'node.attached': yesNo(node.attached),
      'node.link': link, 'node.port': text(node.port),
    };
  }

  function readStatus(data) {
    const nodes = new Map();
    const gateways = new Map();
    const readiness = data.usable === true ? 'Wireless support available.'
      : data.usable === false ? text(data.why) || 'Wireless support unavailable.'
      : 'Wireless support unknown.';
    if (data.unlocked === false) return { nodes, gateways, readiness, unlocked: false };
    if (data.unlocked !== true || !Array.isArray(data.rows) || !Array.isArray(data.gateways)) {
      throw Error('Incomplete node status');
    }
    for (const node of data.rows) {
      if (!validId(node?.node_id) || nodes.has(node.node_id)) throw Error('Invalid node ID');
      nodes.set(node.node_id, row(node));
    }
    for (const gateway of data.gateways) {
      const port = text(gateway?.port);
      if (!port || port.startsWith('node:') || gateway.connected === false || gateway.stale === true) continue;
      if (gateways.has(port)) throw Error('Ambiguous gateway');
      const name = text(gateway.name);
      gateways.set(port, name && name !== port ? name + ' (' + port + ')' : port);
    }
    return { nodes, gateways, readiness, unlocked: true };
  }

  function draft(action, status, selected, gateway, input) {
    if (action === 'provision') {
      const id = Number(input.id);
      if (!/^\d+$/.test(input.id) || !validId(id)) return 'Enter a whole Node ID from 0 to 65535.';
      if (status.nodes.has(id)) return 'That node is already provisioned.';
      if (!roles.includes(input.role)) return 'Choose host or node.';
      if (input.label.length > 64) return 'Use up to 64 characters for the label.';
      return { node_id: id, role: input.role, label: input.label };
    }
    const node = status.nodes.get(selected);
    if (!node) return 'No node selected. Select one visible node.';
    if (action === 'attach') {
      if (node['node.attached'] !== 'No') return 'Select a detached node.';
      if (!status.gateways.size) return 'No connected gateway. Connect one in Inventory and refresh.';
      if (!status.gateways.has(gateway)) return 'Choose a connected gateway.';
      return { node_id: selected, gateway_port: gateway };
    }
    if (action === 'detach' && node['node.attached'] !== 'Yes') return 'Select an attached node.';
    if (['detach', 'rotate', 'deprovision'].includes(action)) return { node_id: selected };
    return 'Command unavailable.';
  }

  const consequences = {
    provision: 'Create the node and its key in the vault. The board still needs setup.',
    attach: 'Reserve a TX epoch and attach locally through the selected gateway. Wireless contact remains unconfirmed.',
    detach: 'Close the local link and save its receive state.',
    rotate: 'Replace the vault key. The old key stops working. The node must be re-flashed.',
    deprovision: 'Detach the node and delete it and its key from the vault.',
  };

  function result(action, reply) {
    const unknown = 'Result unknown. Refresh before trying again.';
    if (reply?.status !== 'ok') return unknown;
    if (action === 'deprovision') return reply.removed === true ? 'Node and key removed from the vault.'
      : reply.removed === false ? 'No node removed.' : unknown;
    if (action === 'detach') return reply.detached === true ? 'Detached locally.'
      : reply.detached === false ? 'No link detached.' : unknown;
    return {
      provision: 'Provisioned in the vault. Board setup remains unverified.',
      rotate: 'Key rotated in the vault. The node must be re-flashed.',
      attach: 'Attached locally. Wireless contact remains unconfirmed.',
    }[action] || unknown;
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const { documentId, emit, get, post } = initial;
    let context;
    let status;
    let grid;
    let phase;
    let pending;
    let generation = 0;
    let destroyed = false;

    function add(parent, tag, words, style) {
      const el = doc.createElement(tag);
      if (words) el.textContent = words;
      if (style) el.className = style;
      parent.append(el);
      return el;
    }

    const buttons = new Map();
    function command(parent, action) {
      const button = add(parent, 'button');
      button.type = action === 'provision' ? 'submit' : 'button';
      if (button.type === 'button') button.onclick = () => invoke(action);
      buttons.set(action, button);
    }

    function field(parent, label, tag) {
      const wrapper = add(parent, 'label', label);
      const control = add(wrapper, tag);
      control.setAttribute('aria-label', label);
      return control;
    }

    const page = add(host, 'section', '', 'nodes');
    page.setAttribute('aria-label', 'Devices / Nodes');
    const bar = add(page, 'div', '', 'nodes-bar');
    add(bar, 'h2', 'Wireless Nodes');
    const vault = add(bar, 'strong');
    vault.setAttribute('role', 'status');
    command(bar, 'refresh');
    const preview = add(page, 'div', '', 'nodes-line ws-warning');
    add(preview, 'strong', 'Preview · ');
    add(preview, 'span', 'The ESP32 sketches ship as source only. Local attachment does not confirm wireless contact. ');
    const availability = add(preview, 'span');
    const alert = add(page, 'div', '', 'nodes-line ws-warning');
    alert.setAttribute('role', 'alert');
    const message = add(page, 'div', '', 'nodes-line');
    message.setAttribute('role', 'status');

    const panel = add(page, 'div');
    const form = add(panel, 'form', '', 'nodes-bar');
    form.autocomplete = 'off';
    add(form, 'h3', 'Provision node');
    const id = field(form, 'Node ID', 'input');
    id.inputMode = 'numeric';
    id.placeholder = '0–65535';
    const role = field(form, 'Role', 'select');
    roles.forEach(name => add(role, 'option', name));
    const label = field(form, 'Label (optional)', 'input');
    label.maxLength = 64;
    command(form, 'provision');
    form.onsubmit = e => { e.preventDefault(); invoke('provision'); };
    const heading = add(panel, 'div', '', 'nodes-bar');
    add(heading, 'h3', 'Provisioned Nodes');
    const hint = add(heading, 'span', '', 'ws-secondary');
    const list = add(panel, 'div', '', 'nodes-grid');
    const controls = add(panel, 'div', '', 'nodes-bar');
    const gateway = field(controls, 'Gateway', 'select');
    for (const key of ['attach', 'detach', 'rotate', 'deprovision']) command(controls, key);
    const detail = add(panel, 'div', '', 'nodes-line');
    detail.setAttribute('role', 'status');

    const dialog = add(page, 'dialog');
    dialog.setAttribute('aria-label', 'Review node change');
    const header = add(dialog, 'div', '', 'nodes-bar');
    const stop = add(header, 'button', 'STOP ALL', 'emergency');
    const title = add(header, 'h2');
    const summary = add(dialog, 'div', '', 'nodes-line');
    const literal = add(dialog, 'code', '', 'nodes-line');
    const choices = add(dialog, 'div', '', 'nodes-bar');
    const cancel = add(choices, 'button', 'Cancel');
    cancel.autofocus = true;
    const accept = add(choices, 'button', '', 'ws-danger');

    function selection() {
      const view = grid?.state();
      if (view?.actionable && view.keys.length === 1) return view.keys[0];
    }

    function prepare(action) {
      const reason = context.registry.reason('nodes.' + action, context);
      if (reason) return reason;
      if (context.denied) return 'Access denied.';
      if (context.connected === false) return 'Reconnect the workspace.';
      if (phase === 'loading' || phase === 'writing') return 'Wait for the current request.';
      if (action === 'refresh') return {};
      if (phase !== 'ready') return alert.textContent || 'Refresh node status.';
      if (context.localOnly === false || context.madeHere === false) return 'Use this computer to change nodes.';
      return draft(action, status, selection(), gateway.value, {
        id: id.value.trim(), role: role.value, label: label.value,
      });
    }

    function render() {
      const locked = phase === 'locked';
      panel.hidden = !status?.unlocked;
      vault.textContent = locked ? 'Vault locked' : phase === 'ready' || phase === 'writing'
        ? 'Vault unlocked' : phase === 'loading' ? 'Loading node status…' : 'Vault status unknown';
      vault.className = phase === 'ready' ? 'ws-secondary' : 'ws-warning';
      availability.textContent = status?.readiness || '';
      const readOnly = phase !== 'ready' || !!context.registry.reason('nodes.provision', context);
      for (const el of [id, role, label]) el.disabled = readOnly;
      gateway.disabled = phase !== 'ready' || !status?.gateways.size ||
        !!context.registry.reason('nodes.attach', context);
      for (const [key, button] of buttons) {
        const item = context.registry.commands.find(c => c.id === 'nodes.' + key);
        button.hidden = !item;
        if (!item) continue;
        button.textContent = item.label + (item.confirmation === 'required' ? ' · ' + item.dangerClass.join(' + ') : '');
        button.classList.toggle('ws-danger', item.dangerClass.includes('ERASES'));
        const request = prepare(key);
        button.disabled = typeof request === 'string';
        button.title = button.disabled ? request : '';
        button.setAttribute('aria-description', button.title);
      }
      if (panel.hidden) return;
      const node = status.nodes.get(selection());
      hint.textContent = !status.nodes.size ? 'No nodes provisioned yet. Choose Provision to add one.'
        : !node ? 'Select one node to manage it.' : 'Node ' + node['node.id'] + ' · ' + (node['node.label'] || 'Unlabelled');
      hint.className = node ? 'ws-data' : 'ws-secondary';
      const stale = node?.['node.link'] === 'Stale';
      detail.className = stale ? 'nodes-line ws-warning' : 'nodes-line ws-secondary';
      detail.textContent = [
        stale && 'Stale link. Check the gateway before reattaching.',
        status.gateways.size ? 'Connected gateways · ' + status.gateways.size + '. Choose a gateway for Attach.'
          : 'No connected gateway. Connect one in Inventory and refresh.',
        node?.['node.attached'] === 'Yes' && 'Current gateway for node ' + selection() + ' · Unknown',
      ].filter(Boolean).join(' ');
    }

    function dismiss() {
      if (!pending) return;
      const opener = buttons.get(pending.action);
      pending = null;
      dialog.close();
      title.textContent = summary.textContent = literal.textContent = accept.textContent = '';
      opener.focus();
    }

    function cancelReview() {
      if (!pending) return;
      dismiss();
      message.textContent = 'Cancelled. No change requested.';
    }

    function clear(next, reason) {
      generation++;
      dismiss();
      grid?.destroy();
      grid = null;
      status = null;
      phase = next;
      form.reset();
      gateway.replaceChildren();
      hint.textContent = detail.textContent = '';
      if (next !== 'failed') message.textContent = '';
      alert.textContent = reason;
      render();
      emit({ type: 'status', documentId, revision: context.revision, status: next, selected: 0 });
    }

    function denied() {
      clear('denied', 'Access denied. Check access and refresh.');
    }

    async function query(url, request) {
      const ticket = generation;
      const { revision, schemaVersion, expression, limit, sort } = request;
      const input = { revision, schemaVersion, expression, tableRef: context.tableRef || 'nodes',
        sort: sort.map(({ id, direction }) => ({ field: id, direction })) };
      let offset = typeof request.cursor === 'number' ? request.cursor : 0;
      let cursor = typeof request.cursor === 'string' ? request.cursor : null;
      for (;;) {
        const count = offset ? Math.min(offset, limit) : limit;
        let reply;
        try {
          reply = await post(url, { ...input, cursor, limit: count });
        } catch (error) {
          if ([401, 403].includes(error.status)) return { status: 'denied' };
          if (error.status === 409) return { status: 'stale' };
          throw error;
        }
        if (generation !== ticket) return { status: 'stale' };
        if ((reply.status && reply.status !== 'ready') || !reply.valid || reply.revision !== revision) return reply;
        if (reply.total !== status.nodes.size || reply.page.length > count) return { status: 'stale' };
        const rows = reply.page.map(item => {
          const node = status.nodes.get(item['node.id']);
          if (node && fields.every(({ id }) => node[id] === (item[id] ?? null))) return node;
          return null;
        });
        if (rows.includes(null)) return { status: 'stale' };
        if (!offset) return { ...reply, page: rows };
        if (!reply.nextCursor || !rows.length) return { status: 'stale' };
        offset -= rows.length;
        cursor = reply.nextCursor;
      }
    }

    function onGrid(event) {
      if (destroyed || event.revision !== context.revision || context.connected === false) return;
      if (event.type === 'status') {
        if (event.status === 'denied') return denied();
        cancelReview();
        if (phase !== 'writing') {
          phase = ['ready', 'noMatches', 'noRows'].includes(event.status) ? 'ready' : event.status;
          alert.textContent = phase === 'stale' ? 'Stale node list. Refresh before making changes.'
            : phase === 'failed' ? 'Node list unavailable. Refresh to try again.' : '';
        }
        render();
      }
      emit(event);
    }

    async function refresh() {
      const ticket = ++generation;
      const { revision, density } = context;
      const previous = grid?.state();
      grid?.destroy();
      grid = null;
      phase = 'loading';
      alert.textContent = '';
      status = null;
      gateway.replaceChildren();
      render();
      try {
        const data = await get('/api/nodes-status');
        if (destroyed || ticket !== generation) return;
        const next = readStatus(data);
        if (!next.unlocked) {
          clear('locked', NEEDS_VAULT);
          availability.textContent = next.readiness;
          return;
        }
        status = next;
        add(gateway, 'option', status.gateways.size ? 'Choose gateway' : 'No connected gateway').value = '';
        for (const [port, name] of status.gateways) add(gateway, 'option', name).value = port;
        render();
        grid = root.CCGrid.mount(list, {
          documentId, revision, density, label: 'Provisioned Nodes', table: 'nodes',
          schemaVersion: 1, fields, rowKey: 'node.id', post: query, emit: onGrid,
          sort: previous?.sort || [{ id: 'node.id', direction: 'asc' }],
          expression: previous?.expression ?? context.expression ?? '',
        });
        await grid.ready;
      } catch (error) {
        if (ticket !== generation) return;
        if ([401, 403].includes(error.status)) return denied();
        clear('failed', 'Node status unavailable. Refresh to try again.');
      }
    }

    function resolve(event) {
      const item = context.registry.resolve(event, context);
      if (item.handler !== event.id) throw Error('Unexpected node handler');
      return item;
    }

    function invoke(action) {
      if (destroyed || pending) return;
      const request = prepare(action);
      if (typeof request === 'string') {
        message.textContent = request;
        return;
      }
      const event = Object.freeze({ documentId, revision: context.revision,
        id: 'nodes.' + action, registryRevision: context.registry.revision, request: Object.freeze(request) });
      const item = resolve(event);
      message.textContent = '';
      if (action === 'refresh') return refresh();
      if (item.confirmation !== 'required') return;
      pending = { action, event };
      title.textContent = buttons.get(action).textContent + ' · Node ' + request.node_id;
      summary.textContent = consequences[action];
      literal.textContent = 'Revision ' + event.revision + ' · ' + JSON.stringify(request);
      accept.textContent = item.label;
      dialog.showModal();
      cancel.focus();
    }

    async function submit() {
      if (!pending) return;
      const { action, event } = pending;
      const { request } = event;
      if (JSON.stringify(prepare(action)) !== JSON.stringify(request)) return cancelReview();
      const item = resolve(event);
      dismiss();
      const ticket = ++generation;
      const subject = item.label + ' · ' + item.dangerClass.join(' + ') + ' · Node ' + request.node_id;
      phase = 'writing';
      list.inert = true;
      message.textContent = subject + ' · Requested…';
      render();
      try {
        const reply = await post('/api/nodes/' + action, request);
        if (ticket !== generation) return;
        message.textContent = subject + ' · ' + result(action, reply);
        if (action === 'provision' && reply?.status === 'ok') form.reset();
      } catch (error) {
        if (ticket !== generation) return;
        if (error.status === 403 && error.error === 'vault is locked') {
          return clear('locked', NEEDS_VAULT);
        }
        if (error.status === 403 && error.error === 'not_here') {
          return clear('denied', 'Access denied. Use this computer to change wireless nodes.');
        }
        if (error.status === 403 && error.error === 'not_proved') {
          return clear('denied', 'Access denied. Verify access at the gate and refresh.');
        }
        if ([401, 403].includes(error.status)) return denied();
        const reason = {
          400: 'Check the node details and gateway.',
          409: 'The node or gateway may be busy or have changed.',
          429: 'Too many requests. Try again later.',
        }[error.status];
        message.textContent = subject + (reason ? ' failed. ' + reason : ' · Result unknown. Refresh before trying again.');
      } finally {
        if (ticket === generation) list.inert = false;
      }
      return refresh();
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          context && next.revision <= context.revision) return;
      const previous = context;
      context = { ...context, ...next, context: 'document' };
      cancelReview();
      generation++;
      list.inert = false;
      if (context.denied || context.registry.reason('nodes.refresh', context)) return denied();
      if (previous && (context.role !== previous.role || context.host !== previous.host)) clear('loading', '');
      if (context.connected === false) {
        phase = 'stale';
        list.inert = true;
        alert.textContent = 'Offline. Node and gateway status may be stale. Reconnect to refresh.';
        render();
        return;
      }
      phase = 'idle';
      return invoke('refresh');
    }

    stop.onclick = () => {
      cancelReview();
      if (initial.requestStop) initial.requestStop();
      else doc.getElementById('stop-all').click();
    };
    cancel.onclick = cancelReview;
    accept.onclick = submit;
    dialog.oncancel = e => { e.preventDefault(); cancelReview(); };
    dialog.onkeydown = e => {
      if (e.key !== 'Tab') return;
      if (e.shiftKey && doc.activeElement === stop || !e.shiftKey && doc.activeElement === accept) {
        e.preventDefault();
        (e.shiftKey ? accept : stop).focus();
      }
    };
    for (const el of [id, role, label, gateway]) {
      el.oninput = () => { cancelReview(); render(); };
    }
    doc.addEventListener('cancelConfirmation', cancelReview);
    doc.addEventListener('deviceChanged', cancelReview);
    const ready = update(initial);
    return {
      ready, invoke, update,
      filter(expression) {
        if (phase === 'ready' || phase === 'invalid') return grid.load({ expression });
      },
      destroy() {
        destroyed = true;
        generation++;
        dismiss();
        doc.removeEventListener('cancelConfirmation', cancelReview);
        doc.removeEventListener('deviceChanged', cancelReview);
        grid?.destroy();
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount, fields, row, readStatus, draft, result });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCNodes = api;
})(globalThis);
