(function (root) {
  'use strict';

  const unknown = 'Unknown';
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const seconds = n => Number.isFinite(n) && n >= 0 ? n + ' s' : unknown;
  const signal = n => Number.isFinite(n) ? n + ' dB' : unknown;
  const nodeName = n => n.long_name || n.short_name || n.node_id || 'Node ' + n.num;
  const direct = n => n.hops_away === 0 && n.via_mqtt === false;
  const namedPeer = n => n.num >= 4 && /^![0-9a-f]{8}$/i.test(n.node_id) &&
    parseInt(n.node_id.slice(1), 16) === n.num;
  const fields = [
    ['num', 'Node', 'number'], ['name', 'Name'], ['hardware', 'Hardware'], ['role', 'Role'],
    ['snr', 'Last-hop SNR', 'number', 'dB'], ['battery', 'Battery'], ['hops', 'Hops', 'number'],
    ['location', 'Location'],
  ].map(([id, label, type = 'string', unit = null]) =>
    ({ id, label, type, unit, cardinality: 'one', nullable: id !== 'num' }));

  function timestamp(epoch) {
    if (!Number.isFinite(epoch) || epoch <= 0) return unknown;
    const time = new Date(epoch * 1000);
    return Number.isFinite(time.getTime()) ? time.toISOString().replace('T', ' ').replace('.000Z', ' UTC') : unknown;
  }

  function battery(b) {
    const supply = b?.state === 'external' ? 'External power' :
      b?.state === 'percent' && count(b.percent) && b.percent <= 100 ? b.percent + '%' : unknown;
    return Number.isFinite(b?.voltage) ? supply + ' (' + b.voltage + ' V)' : supply;
  }

  function linkAge(graph, receiver, peer) {
    if (!Number.isFinite(graph?.at) || !Array.isArray(graph.edges) || !receiver || !namedPeer(peer)) return unknown;
    const sender = peer.node_id.slice(1).toLowerCase();
    let latest;
    for (const edge of graph.edges) {
      if (edge.receiver !== receiver || edge.network !== 'meshtastic' || edge.sender !== sender ||
          !Number.isFinite(edge.at) || edge.at < 0 || edge.at > graph.at) continue;
      if (!latest || edge.at >= latest.at) latest = edge;
    }
    if (!latest || latest.path !== 'direct' || latest.hops !== 0 || !direct(peer)) return unknown;
    return seconds(Math.floor(graph.at - latest.at));
  }

  function report(status, data, port) {
    if (status?.available !== true || !port || status.port !== port || !count(status.identity?.num) ||
        data?.available !== true || data.port !== port || data.my_node_num !== status.identity.num ||
        !Array.isArray(data.nodes) || !Array.isArray(data.channels)) return null;
    const local = data.nodes.find(n => n?.num === data.my_node_num);
    if (!local || data.nodes.some(n => !count(n?.num)) ||
        new Set(data.nodes.map(n => n.num)).size !== data.nodes.length) return null;
    const peers = data.nodes.filter(n => n !== local && !n.is_local);
    const channels = data.channels.filter(c => count(c?.index) && ['PRIMARY', 'SECONDARY'].includes(c.role));
    const destinations = peers.filter(namedPeer);
    return { local, peers, channels, destinations };
  }

  function inboxRows(data, port) {
    if (!port || data?.port !== port || !Array.isArray(data.messages) || data.kept !== data.messages.length ||
        data.messages.some(m => m?.port !== port || typeof m.id !== 'string' || !/^\d+$/.test(m.id)) ||
        new Set(data.messages.map(m => m.id)).size !== data.kept) return null;
    return data.messages.slice().reverse();
  }

  function outcome(result) {
    if (result?.gated) return 'Gate active. The node refused the message.';
    if (result?.error) return 'Message refused. ' + result.error;
    if (result?.state === 'sent') return 'Sent to node. Delivery unconfirmed.';
    if (result?.state === 'uncertain') return 'Send uncertain. Check the local list before retrying.';
    return 'Delivery unknown. Read messages again before retrying.';
  }

  const effects = {
    send: 'Transmit the message. A send to the node does not confirm delivery across the mesh.',
    remove: 'Remove this message from the local list only.',
    clear: 'Clear the entire local list for this port, including any new arrivals.',
    attach: 'Attach this node locally. This does not confirm wireless contact.',
    detach: 'Detach this node from the local gateway.',
    provision: 'Create a local entry for this node and role.',
    rotate: 'Replace the node key. The previous key will no longer work.',
    deprovision: 'Remove this node and its key from the local vault.',
  };

  function mount(host, context) {
    const doc = host.ownerDocument;
    const { documentId } = context;
    let current, grid, pending, destroyed = false;
    let reportingPort = '';
    let statusTicket = 0, inboxTicket = 0, nodeTicket = 0;

    function add(parent, tag, text, style) {
      const el = doc.createElement(tag);
      if (style) el.className = style;
      if (text != null) el.textContent = text;
      parent.append(el);
      return el;
    }

    const line = parent => add(parent, 'div', '', 'mesh-line');
    function notice(parent, text = '') {
      const el = add(parent, 'div', text, 'ws-status ws-secondary');
      el.setAttribute('role', 'status');
      return el;
    }
    function button(parent, label, click) {
      const b = add(parent, 'button', label);
      b.type = 'button';
      b.onclick = click;
      return b;
    }
    function field(parent, label, tag = 'input') {
      const el = add(add(parent, 'label', label), tag);
      el.autocomplete = 'off';
      return el;
    }
    function option(select, value, label) {
      add(select, 'option', label).value = value;
    }
    function disable(control, why) {
      control.disabled = !!why;
      control.title = why || '';
      control.setAttribute('aria-description', why || '');
    }

    const page = add(host, 'section', '', 'mesh-page');
    page.setAttribute('aria-label', 'Devices / Mesh');
    const bar = line(page);
    add(bar, 'h2', 'Meshtastic');
    const mode = add(bar, 'strong', '', 'ws-warning');
    const actions = line(bar);
    const state = notice(page);
    const statusBody = add(page, 'div');
    const messages = add(page, 'section');
    const managed = add(page, 'section');
    const dialog = add(page, 'dialog');
    const head = line(dialog);
    const heading = add(head, 'h2');
    const stop = button(head, 'STOP ALL', () => { dismiss(); current.stopAll(); });
    stop.className = 'emergency';
    const detail = add(dialog, 'div', '', 'mesh-detail');
    const review = line(dialog);
    const cancel = button(review, 'Cancel', () => dismiss());
    cancel.autofocus = true;
    const accept = button(review, '', confirm);
    accept.className = 'ws-danger';
    dialog.oncancel = e => { e.preventDefault(); dismiss(); };
    page.oninput = dismiss;
    function emergencyKey(e) {
      if (e.ctrlKey && e.shiftKey && e.key === 'F12') dismiss();
    }
    doc.defaultView.addEventListener('keydown', emergencyKey, true);

    function reason(name) {
      if (destroyed || current.denied) return 'Access denied.';
      if (current.connected === false) return 'Snapshot frozen. Reconnect the workspace.';
      if (current.fixture?.synthetic !== true) return 'Load a synthetic mesh fixture.';
      return current.registry.reason('mesh.' + name, current);
    }

    function resolve(name, request) {
      const { registry, revision } = current;
      const id = 'mesh.' + name;
      const event = Object.freeze({ id, documentId, revision, registryRevision: registry.revision,
        request: Object.freeze(request) });
      const item = registry.resolve(event, current);
      if (item.handler !== id || item.page !== 'mesh' ||
          item.confirmation !== (effects[name] ? 'required' : 'none')) throw Error('Invalid mesh command');
      return event;
    }

    function command(parent, name, click, why) {
      const item = current.registry.commands.find(c => c.id === 'mesh.' + name);
      if (!item) return null;
      const label = item.label + (item.confirmation === 'required' ? ' · ' + item.dangerClass.join(' · ') : '');
      const b = button(parent, label, () => {
        if (!b.disabled && !reason(name) && page.contains(b)) click(b);
      });
      if (item.confirmation === 'required') b.className = 'ws-danger';
      disable(b, reason(name) || why || (effects[name] && !current.fixture.replay && 'No simulation available.'));
      return b;
    }

    function dismiss() {
      pending = null;
      if (dialog.open) dialog.close();
      detail.textContent = '';
    }

    function ask(b, name, request, result, complete) {
      if (pending || reason(name)) return;
      const event = resolve(name, request);
      pending = { b, name, event, result, complete };
      heading.textContent = 'Confirm ' + b.textContent + '?';
      dialog.setAttribute('aria-label', heading.textContent);
      detail.textContent = ['Synthetic preview · Revision ' + event.revision,
        ...Object.entries(request).map(([key, value]) => key + ' · ' +
          (key === 'to' && !value ? 'Everyone on this channel' : JSON.stringify(value))),
        effects[name], 'Simulation only. No device or saved data will change.'].join('\n');
      accept.textContent = b.textContent;
      disable(stop, !current.stopAll && 'Emergency handler unavailable.');
      dialog.showModal();
      cancel.focus();
    }

    async function confirm() {
      if (!pending) return;
      const { b, name, event, result, complete } = pending;
      dismiss();
      if (!page.contains(b) || b.disabled || reason(name) || current.revision !== event.revision) return;
      current.registry.resolve(event, current);
      const snapshot = current;
      b.disabled = true;
      result.textContent = 'Simulating ' + b.textContent + '…';
      try {
        const reply = await current.fixture.replay(event);
        if (snapshot !== current || destroyed || !page.contains(b)) return;
        if (reply?.denied) return deny();
        if (name === 'send') {
          result.textContent = 'Simulation · ' + outcome(reply);
          if (reply?.state === 'sent' && !reply.error && !reply.gated) complete();
        } else if (reply?.status === 'ok') {
          result.textContent = 'Simulation · ' + b.textContent + ' · ' +
            (reply.removed === false || reply.detached === false ? 'No change.' : 'Completed.');
          complete();
        } else result.textContent = 'Simulation failed. Check the current list before retrying.';
      } catch (error) {
        if (snapshot !== current || destroyed || !page.contains(b)) return;
        if ([401, 403].includes(error.status)) return deny();
        result.textContent = 'Result unknown. Refresh before retrying.';
      } finally {
        b.disabled = false;
      }
    }

    function deny() {
      current = { ...current, denied: true };
      reset();
      state.textContent = 'Access denied. Check your workspace permissions.';
    }

    function reset() {
      statusTicket++;
      inboxTicket++;
      nodeTicket++;
      dismiss();
      grid?.destroy();
      grid = null;
      for (const el of [actions, statusBody, messages, managed]) el.replaceChildren();
    }

    function peersGrid(section, peers) {
      const rows = peers.map(n => ({ num: n.num, name: nodeName(n), hardware: n.hardware ?? null,
        role: n.role ?? null, snr: Number.isFinite(n.snr_db) ? n.snr_db : null,
        battery: battery(n.battery), hops: count(n.hops_away) ? n.hops_away : null, location: null }));
      const filters = line(section);
      const input = field(filters, 'Filter peers');
      input.type = 'search';
      const apply = expression => {
        input.value = expression;
        return grid.load({ expression });
      };
      button(filters, 'Apply', () => apply(input.value));
      button(filters, 'Clear', () => apply(''));
      input.onkeydown = e => {
        if (e.key === 'Enter') apply(input.value);
        if (e.key === 'Escape') input.value = grid.state().expression;
      };
      const table = add(section, 'div', '', 'mesh-grid');
      const { revision, fixture, density } = current;
      grid = root.CCGrid.mount(table, {
        documentId, revision, density, label: 'Mesh peers', table: 'mesh.peers', rowKey: 'num',
        schemaVersion: 1, fields, sort: [{ id: 'num', direction: 'asc' }],
        post: (path, request) => fixture.post(path, request, rows),
        emit(event) {
          if (!page.contains(table)) return;
          if (event.type === 'filterByValue' || event.type === 'addToFilter') {
            const field = fields.find(f => f.id === event.id);
            apply(root.CCQuery.addToFilter(event.type === 'filterByValue' ? '' :
              grid.state().expression, field, event.value));
          } else if (event.status === 'denied') deny();
          else current.emit?.(event);
        },
      });
      return grid.ready;
    }

    function topology(data, status) {
      const { peers, channels, local } = data;
      const section = add(statusBody, 'section');
      const title = line(section);
      add(title, 'h3', 'Active channels and mesh peers');
      add(title, 'span', channels.map(c => '#' + c.index + ' ' + (c.name || 'Unnamed') +
        ' · ' + c.role).join('   /   ') || 'No active channels reported.', 'ws-secondary');
      const split = add(section, 'div', '', 'mesh-split');
      const pane = add(split, 'div');
      const paths = add(split, 'section', '', 'mesh-paths');
      add(paths, 'h3', 'Mesh topology');
      if (!peers.length) {
        notice(pane, 'No other nodes reported. Refresh when a peer is available.');
        return;
      }
      for (const heard of [true, false]) {
        const group = peers.filter(n => direct(n) === heard);
        add(paths, 'h4', (heard ? 'Heard directly' : 'Direct link unknown') + ' (' + group.length + ')',
          heard ? '' : 'ws-warning');
        for (const n of group) {
          const details = add(paths, 'details');
          const summary = add(details, 'summary');
          add(summary, 'bdi', nodeName(n) + ' (' + n.num + ')');
          if (heard) add(summary, 'bdi', ' → ' + nodeName(local) + ' (' + local.num + ')');
          const age = linkAge(current.fixture.history, status.port, n);
          add(summary, 'span', ' · Link age ' + age, 'ws-secondary');
          const mqtt = n.via_mqtt === false ? 'No' : n.via_mqtt === true ? 'Yes' : unknown;
          add(details, 'div', [
            [n.node_id || unknown, n.short_name || unknown, n.hardware || unknown, n.role || unknown].join(' · '),
            'Hops ' + (count(n.hops_away) ? n.hops_away : unknown) + ' · MQTT ' + mqtt +
              (n.hops_away > 0 ? ' · Relay identities unknown' : ''),
            'Last-hop SNR ' + signal(n.snr_db) + ' · Battery ' + battery(n.battery),
            'Last heard (node clock) ' + timestamp(n.last_heard_epoch),
          ].join('\n'), 'mesh-detail ws-data');
        }
      }
      return peersGrid(pane, peers);
    }

    function owned(status) {
      const { identity, freshness, radio, mesh, readiness } = status;
      const facts = add(statusBody, 'dl', '', 'mesh-facts');
      const reading = (name, value) => {
        const pair = add(facts, 'div');
        add(pair, 'dt', name, 'ws-secondary');
        add(pair, 'dd', value ?? unknown, 'ws-data');
      };
      reading('Owned node', (identity.name || unknown) + ' · ' + identity.num + ' · ' + (identity.node_id || unknown));
      reading('Hardware', identity.hardware || unknown);
      reading('Port', status.port + ' · ' + (readiness?.transport || unknown));
      reading('Last heard', seconds(freshness?.age_s));
      reading('App clock', timestamp(freshness?.last_word_epoch));
      reading('Battery', battery(status.battery));
      reading('Battery measurement age', seconds(status.battery?.age_s));
      reading('Region', radio?.region);
      reading('Modem preset', radio?.custom ? 'Custom' : radio?.preset);
      reading('Peers known', mesh?.nodes_known);
      reading('Heard directly', mesh?.heard_directly);
      reading('Link SNR', status.link ? signal(status.link.snr_db) : 'Not measured for own node');
    }

    const read = (path, port) => current.fixture.get('/api/' + path +
      (port ? '?port=' + encodeURIComponent(port) : ''));

    async function refresh(port = reportingPort) {
      if (reason('refresh')) return;
      resolve('refresh', { port });
      const ticket = ++statusTicket;
      dismiss();
      grid?.destroy();
      grid = null;
      statusBody.replaceChildren();
      state.textContent = 'Reading mesh status…';
      reportingPort = port;
      try {
        const status = await read('mesh/status', port);
        if (ticket !== statusTicket) return;
        if (status?.denied) return deny();
        if (status?.available !== true || !count(status.identity?.num) || !status.port ||
            (port && status.port !== port)) {
          if (status?.reason === 'port-required') {
            state.textContent = 'Choose a reporting port.';
            const choices = line(statusBody);
            for (const choice of status.ports) {
              button(choices, choice, () => refresh(choice));
            }
          } else state.textContent = (status?.message || 'Mesh status unavailable.') + ' Check the node and refresh.';
          return;
        }
        reportingPort = status.port;
        owned(status);
        state.textContent = 'Reading mesh topology…';
        const data = await read('mesh/nodes', reportingPort);
        if (ticket !== statusTicket) return;
        if (data?.denied) return deny();
        const matched = report(status, data, reportingPort);
        if (!matched) {
          state.textContent = 'No matching peer report. Check the reporting node and refresh.';
          return;
        }
        state.textContent = 'Owned node ready · ' + reportingPort;
        await topology(matched, status);
      } catch (error) {
        if (ticket !== statusTicket) return;
        if ([401, 403].includes(error.status)) return deny();
        state.textContent = 'Could not read mesh status or topology. Try Refresh.';
      }
    }

    function compose(parent, port, data, status, reload, savedDraft) {
      if (reason('send')) return;
      const section = add(parent, 'section', '', 'mesh-compose');
      add(section, 'h3', 'Send a Meshtastic message');
      const controls = line(section);
      const channel = field(controls, 'Channel', 'select');
      for (const c of data.channels) option(channel, c.index, '#' + c.index + ' ' + (c.name || 'Unnamed'));
      const to = field(controls, 'Destination', 'select');
      option(to, '', 'Everyone on this channel');
      for (const n of data.destinations) option(to, n.node_id, nodeName(n) + ' (' + n.node_id + ')');
      const draft = field(section, 'Message (up to 233 UTF-8 bytes)', 'textarea');
      if (savedDraft?.text && savedDraft.port === port) {
        draft.value = savedDraft.text;
        channel.value = savedDraft.channel;
        to.value = savedDraft.destination;
      }
      draft.rows = 2;
      draft.placeholder = 'Type a message to the mesh…';
      const sendLine = line(section);
      const why = !data.channels.length ? 'No active channel reported.' :
        status.gated ? 'Gate active. Check the node before sending.' : '';
      const note = why || 'Sending to the node does not confirm delivery across the mesh.';
      const send = command(sendLine, 'send', b => {
        const text = draft.value;
        if (!text.trim() || new TextEncoder().encode(text).length > 233) {
          result.textContent = 'Enter a message of 1 to 233 UTF-8 bytes.';
          draft.focus();
          return;
        }
        if (!data.channels.some(c => String(c.index) === channel.value) || to.selectedIndex < 0 ||
            (to.value && !data.destinations.some(n => n.node_id === to.value))) {
          result.textContent = 'Choose an active channel and destination.';
          return;
        }
        ask(b, 'send', { port, channel: Number(channel.value), to: to.value, text }, result,
          () => {
            if (draft.value !== text) return;
            draft.value = '';
            reload(result.textContent);
          });
      }, why);
      const result = notice(sendLine, note);
      draft.onkeydown = e => {
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          if (!e.repeat) send.click();
        }
      };
    }

    function inbox() {
      const toolbar = line(messages);
      add(toolbar, 'h3', 'Meshtastic messages');
      const portField = field(toolbar, 'Inbox port');
      portField.placeholder = 'Choose a port';
      const readButton = command(toolbar, 'inbox', () => load());
      const info = notice(messages, reason('inbox') || 'Read messages to load the local list and destinations.');
      const feedback = notice(messages);
      const body = add(messages, 'div');
      function clear() {
        inboxTicket++;
        dismiss();
        body.replaceChildren();
        feedback.textContent = '';
        info.textContent = 'Read messages to refresh this port.';
      }
      portField.oninput = clear;
      portField.onkeydown = e => { if (e.key === 'Enter') readButton?.click(); };

      async function load(outcomeText = '') {
        if (reason('inbox')) return;
        const [channel, destination] = body.querySelectorAll('.mesh-compose select');
        const savedDraft = { text: body.querySelector('textarea')?.value, port: portField.value,
          channel: channel?.value, destination: destination?.value };
        clear();
        const ticket = inboxTicket;
        let port = portField.value.trim();
        resolve('inbox', { port });
        info.textContent = 'Reading messages…';
        feedback.textContent = outcomeText;
        try {
          let status = port ? null : await read('mesh/status');
          if (ticket !== inboxTicket) return;
          if (status?.denied) return deny();
          if (!port && status?.reason === 'port-required') {
            info.textContent = 'Choose a port to read its messages.';
            const choices = line(body);
            for (const choice of status.ports) {
              button(choices, choice, () => { portField.value = choice; load(); });
            }
            return;
          }
          port = port || status?.port;
          if (!port) {
            info.textContent = 'No Meshtastic node found. Enter a known port to read its local list.';
            return;
          }
          portField.value = port;
          const data = await read('mesh/messages', port);
          if (ticket !== inboxTicket) return;
          if (data?.denied) return deny();
          const rows = inboxRows(data, port);
          if (!rows) throw Error('Invalid inbox');
          info.textContent = port + ' · ' + data.kept + ' of ' + (data.limit ?? unknown) + ' kept. ' +
            (rows.length ? 'Newest first.' : 'No messages on this port.');
          const split = add(body, 'div', '', 'mesh-split');
          const list = add(split, 'div');
          const tools = line(list);
          add(tools, 'span', 'Older messages dropped since the last clear · ' + (data.dropped ?? unknown),
            data.dropped === 0 ? 'ws-secondary' : 'ws-warning');
          const reload = () => load(feedback.textContent);
          if (rows.length || data.dropped) command(tools, 'clear', b =>
            ask(b, 'clear', { port, confirm: true }, feedback, reload));
          if (rows.length) {
            const table = add(list, 'table');
            table.setAttribute('aria-label', 'Local messages');
            const header = add(add(table, 'thead'), 'tr');
            for (const label of ['Time and route', 'Message', 'Local actions']) add(header, 'th', label).scope = 'col';
            const entries = add(table, 'tbody');
            for (const m of rows) {
              const row = add(entries, 'tr');
              const from = m.direction === 'out' ? 'You' : m.from_id || unknown;
              const to = m.direct === true ? m.to_id || unknown : m.direct === false ? 'Everyone' : unknown;
              const route = add(row, 'th', timestamp(m.at) + '\n' + from + ' → ' + to +
                ' · Channel ' + (m.channel ?? unknown));
              route.scope = 'row';
              if (m.direction === 'out') add(route, 'div', outcome(m), 'ws-warning');
              add(row, 'td', m.text ?? unknown);
              command(add(row, 'td'), 'remove', b => ask(b, 'remove', { port, id: m.id }, feedback, reload));
            }
          }
          if (reason('send')) return;
          status ??= await read('mesh/status', port);
          if (ticket !== inboxTicket) return;
          if (status?.denied) return deny();
          const nodes = status?.available && status.port === port ? await read('mesh/nodes', port) : null;
          if (ticket !== inboxTicket) return;
          if (nodes?.denied) return deny();
          const matched = report(status, nodes, port);
          if (matched) compose(split, port, matched, status, load, savedDraft);
          else notice(split, 'Destinations unavailable. Check the node and read messages again.');
        } catch (error) {
          if (ticket !== inboxTicket) return;
          if ([401, 403].includes(error.status)) return deny();
          feedback.textContent = 'Could not read messages or destinations. Check the port and try again.';
        }
      }
    }

    async function manage() {
      if (current.role !== 'operator' || current.denied) return;
      const ticket = ++nodeTicket;
      managed.replaceChildren();
      const title = line(managed);
      add(title, 'h3', 'Provisioned Nodes');
      const status = notice(title, 'Checking vault and wireless availability…');
      const feedback = notice(managed);
      const body = add(managed, 'div');
      async function load() {
        body.replaceChildren();
        status.textContent = 'Reading vault status…';
        try {
          const data = await read('nodes-status');
          if (ticket !== nodeTicket) return;
          if (data?.denied) return deny();
          const wireless = data.usable === true ? 'Wireless node support available.' :
            data.usable === false ? data.why || 'Wireless nodes unavailable.' : 'Wireless availability unknown.';
          if (data.unlocked !== true) {
            status.textContent = (data.unlocked === false ? 'Node keys need an open vault. Set up the access gate in ' +
              'Settings, Access, or start the app again and unlock it.' :
              'Vault status unknown. Try Refresh.') + ' ' + wireless;
            return;
          }
          status.textContent = 'Vault unlocked · ' + wireless;
          const gateways = data.gateways.filter(g => typeof g?.port === 'string' && g.port.trim());
          const options = line(body);
          const gateway = field(options, 'Gateway', 'select');
          for (const g of gateways) option(gateway, g.port, g.name ? g.name + ' (' + g.port + ')' : g.port);
          if (!gateways.length) option(gateway, '', 'Open a gateway in Devices first');
          disable(gateway, !gateways.length && 'Open a gateway in Devices first.');
          add(options, 'span', 'Attaching locally does not confirm wireless contact.', 'ws-secondary');
          if (!data.rows.length) notice(body, 'No provisioned nodes yet.');
          for (const n of data.rows) {
            if (!count(n.node_id) || n.node_id > 65535) continue;
            const row = line(body);
            add(row, 'strong', 'Node ' + n.node_id);
            add(row, 'span', [n.label || 'Unlabelled', n.role || unknown, n.attached ?
              'Attached locally · ' + (n.port || unknown) : 'Detached'].join(' · '));
            for (const name of [n.attached ? 'detach' : 'attach', 'rotate', 'deprovision']) {
              command(row, name, b => {
                const request = { node_id: n.node_id };
                if (name === 'attach') request.gateway_port = gateway.value;
                ask(b, name, request, feedback, load);
              }, name === 'attach' && !gateways.length && 'Open a gateway in Devices first.');
            }
          }
          const form = line(body);
          const id = field(form, 'Node ID');
          id.inputMode = 'numeric';
          id.placeholder = '0–65535';
          const role = field(form, 'Role', 'select');
          for (const r of ['host', 'node']) option(role, r, r);
          const label = field(form, 'Label (optional)');
          label.maxLength = 64;
          command(form, 'provision', b => {
            if (!/^\d+$/.test(id.value.trim()) || Number(id.value) > 65535) {
              feedback.textContent = 'Node ID must be a whole number from 0 to 65535.';
              id.focus();
              return;
            }
            ask(b, 'provision', { node_id: Number(id.value), role: role.value, label: label.value.trim() },
              feedback, load);
          });
        } catch (error) {
          if (ticket !== nodeTicket) return;
          if ([401, 403].includes(error.status)) return deny();
          status.textContent = 'Vault status unknown. Try Refresh.';
        }
      }
      await load();
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !count(next.revision) ||
          (current && next.revision <= current.revision)) return;
      const previous = current;
      current = { ...current, ...next, context: 'document' };
      mode.textContent = current.fixture?.synthetic ? 'Synthetic data · Simulation only' : 'No fixture';
      if (current.denied || !current.registry || current.registry.reason('mesh.refresh', current)) return deny();
      if (current.connected === false) {
        if (previous?.role !== current.role || previous?.registry !== current.registry ||
            previous?.fixture !== current.fixture || previous?.port !== current.port) reset();
        dismiss();
        statusTicket++;
        inboxTicket++;
        nodeTicket++;
        page.inert = true;
        state.textContent = 'Offline · Snapshot frozen. Reconnect to refresh.';
        return;
      }
      page.inert = false;
      reset();
      if (reason('refresh')) {
        state.textContent = reason('refresh');
        return;
      }
      reportingPort = current.port || '';
      command(actions, 'refresh', () => { refresh(); manage(); });
      command(actions, 'choose', () => {
        resolve('choose', {});
        refresh('');
      });
      inbox();
      return Promise.all([refresh(), manage()]);
    }

    page.onkeydown = e => {
      if (e.key === '/' && grid && !dialog.open && !e.target.matches('input, textarea, select') &&
          !e.ctrlKey && !e.altKey && !e.metaKey) {
        e.preventDefault();
        statusBody.querySelector('input[type=search]').focus();
      }
    };
    const ready = update(context);
    return {
      ready, update, dismiss,
      destroy() {
        destroyed = true;
        reset();
        doc.defaultView.removeEventListener('keydown', emergencyKey, true);
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount, report, direct, linkAge, inboxRows, outcome, battery, fields });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCMesh = api;
})(globalThis);
