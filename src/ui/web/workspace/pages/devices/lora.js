(function (root) {
  'use strict';

  const plans = new Map([['all', 'All'], ['longfast', 'LongFast'], ['longturbo', 'LongTurbo'],
    ['meshcore', 'MeshCore']]);
  const networks = new Map([['meshtastic', 'Meshtastic'], ['meshcore', 'MeshCore'], ['lorawan', 'LoRaWAN']]);
  const fields = [
    ['node', 'Node'], ['network', 'Network'], ['origin', 'Origin'], ['hops', 'Hops'],
    ['signal', 'Best signal'], ['age', 'Age'], ['key', 'Node reference'],
  ].map(([id, label]) => ({ id: 'peer.' + id, label, type: 'string', unit: null, cardinality: 'one',
    nullable: ['origin', 'hops', 'signal', 'age'].includes(id), pinned: id === 'node', hidden: id === 'key' }));

  function peerRow(p, now = Date.now()) {
    const point = p.best;
    const age = Number.isFinite(p.last_seen) ? Math.floor(now / 1000 - p.last_seen) : null;
    return {
      'peer.key': p.network + ':' + p.node_id,
      'peer.node': p.name || p.node_id,
      'peer.network': networks.get(p.network) || 'Unknown',
      'peer.origin': p.origin ? p.origin + (p.via_mqtt ? ' · MQTT' : '') : null,
      'peer.hops': point?.hops == null ? null : point.hops === 0 ? 'Direct' : String(point.hops),
      'peer.signal': point ? (point.rssi ?? 'Unknown') + ' dBm · ' + (point.snr ?? 'Unknown') + ' dB SNR' : null,
      'peer.age': age == null || age < 0 ? null : age < 60 ? age + ' s' : Math.floor(age / 60) + ' min',
    };
  }

  function body({ radio_id, country, plan, lorawan }) {
    return { radio_id, country, networks: [plan], lorawan };
  }

  function parseLine(line) {
    let data;
    try { data = JSON.parse(line); } catch { return null; }
    if (!data || Object.keys(data).length !== 4 || typeof data.radio_id !== 'string' ||
        !/^(auto|lora:\d+-\d+)$/.test(data.radio_id) || typeof data.country !== 'string' ||
        !/^[A-Za-z]{2}$/.test(data.country) || typeof data.lorawan !== 'boolean' ||
        !Array.isArray(data.networks) || data.networks.length !== 1 || !plans.has(data.networks[0])) return null;
    return data;
  }

  function listeningStatus(state, lost) {
    if (state.available !== true) return state.message || (state.available === false ? 'LoRa unavailable' : 'Unknown');
    const label = state.running ? (state.session_id != null ? 'Drive listening' : 'Listening')
      : lost ? 'Listener lost' : state.running === false ? 'Off' : 'Unknown';
    return [label, state.radio_id, state.waiting_for_fix && 'Waiting for position', state.reason]
      .filter(Boolean).join(' · ');
  }

  function mount(host, context) {
    const { documentId, emit, get, post } = context;
    let snapshot = { ...context, revision: -1 };
    let phase = 'loading', state = {}, radios = new Map(), initialized = false, lost = false;
    let generation = 0, pending, destroyed = false, shellDevice;
    let grid, peers = new Map(), selected, dismissed;
    const doc = host.ownerDocument;

    function add(parent, tag, text, cls) {
      const el = doc.createElement(tag);
      if (cls) el.className = cls;
      if (text != null) el.textContent = text;
      parent.append(el);
      return el;
    }

    function button(parent, label, action) {
      const el = add(parent, 'button', label);
      el.type = 'button';
      el.onclick = action;
      return el;
    }

    function disable(el, reason) {
      el.disabled = !!reason;
      el.title = reason || '';
      if (reason) el.setAttribute('aria-description', reason);
      else el.removeAttribute('aria-description');
    }

    const page = add(host, 'section', null, 'lora');
    page.setAttribute('aria-label', 'Devices / LoRa');
    const top = add(page, 'div', null, 'lr-line lr-top');
    const tabs = add(top, 'div');
    tabs.setAttribute('role', 'tablist');
    tabs.setAttribute('aria-label', 'LoRa');
    const status = add(top, 'strong');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-label', 'Listening status');
    const refresh = button(top, '', () => invoke('refresh'));
    const warning = add(page, 'div', '', 'lr-note ws-warning');
    warning.setAttribute('role', 'alert');
    const notice = add(page, 'div', '', 'lr-note');
    notice.setAttribute('role', 'status');
    notice.setAttribute('aria-label', 'Radio notice');

    function panel(name) {
      const key = 'lora-' + name.toLowerCase();
      const tab = button(tabs, name, () => switchPane(tab));
      tab.id = documentId + '-' + key + '-tab';
      tab.setAttribute('role', 'tab');
      const pane = add(page, 'section');
      pane.id = documentId + '-' + key;
      pane.setAttribute('role', 'tabpanel');
      pane.setAttribute('aria-labelledby', tab.id);
      tab.setAttribute('aria-controls', pane.id);
      return { tab, pane, key };
    }
    const radio = panel('Radio'), nodes = panel('Nodes');
    function switchPane(active, announce = true) {
      for (const { tab, pane, key } of [radio, nodes]) {
        tab.tabIndex = tab === active ? 0 : -1;
        pane.hidden = tab !== active;
        tab.setAttribute('aria-selected', String(tab === active));
        if (announce && tab === active) emit({ type: 'subtabChanged', documentId,
          revision: snapshot.revision, subtab: key });
      }
      if (announce && !nodes.pane.hidden && phase === 'ready') return loadPeers(generation);
    }
    tabs.onkeydown = event => {
      const target = { ArrowLeft: event.target === radio.tab ? nodes.tab : radio.tab,
        ArrowRight: event.target === radio.tab ? nodes.tab : radio.tab, Home: radio.tab, End: nodes.tab }[event.key];
      if (!target || event.ctrlKey || event.metaKey || event.altKey) return;
      event.preventDefault();
      target.focus();
      switchPane(target);
    };

    const form = add(radio.pane, 'div', null, 'lr-line lr-form');
    function field(label, tag) {
      const control = add(add(form, 'label', label), tag);
      control.setAttribute('aria-label', label);
      return control;
    }
    const usb = field('USB radio', 'select');
    const country = field('Country code', 'input');
    country.maxLength = 2;
    country.size = 4;
    const plan = field('Plan', 'select');
    for (const [value, label] of plans) add(plan, 'option', label).value = value;
    const wan = field('LoRaWAN', 'input');
    wan.type = 'checkbox';
    const listen = button(form, '', () => invoke('listen'));
    const stop = button(form, '', () => invoke('stop'));
    const actions = { refresh, listen, stop };
    const command = add(radio.pane, 'div', null, 'lr-line lr-command');
    const badge = add(command, 'span', '', 'ws-secondary');
    const line = add(command, 'input', null, 'ws-data');
    line.setAttribute('aria-label', 'Literal request');
    line.spellcheck = false;
    const copy = button(command, 'Copy', async () => {
      const ticket = generation;
      try {
        await snapshot.copy(line.value);
        if (ticket === generation) notice.textContent = 'Request copied.';
      } catch {
        if (ticket === generation) notice.textContent = 'Select the request to copy it.';
      }
    });
    const history = add(command, 'select');
    history.setAttribute('aria-label', 'History');
    add(history, 'option', 'History').value = '';
    const run = button(command, 'Run', () => invoke('listen'));
    const hint = add(radio.pane, 'div', '', 'lr-note ws-secondary');
    const summary = add(radio.pane, 'div', null, 'lr-summary');
    const turns = add(summary, 'section');
    turns.setAttribute('aria-label', 'Listening plan');
    const facts = add(summary, 'section');
    const peerNotice = add(nodes.pane, 'div', '', 'lr-note ws-warning');
    peerNotice.setAttribute('role', 'status');
    const details = add(nodes.pane, 'section', null, 'lr-details');
    const table = add(nodes.pane, 'div', null, 'lr-grid');
    table.addEventListener('click', event => {
      if (event.target.matches('[role="gridcell"]')) dismissed = null;
    }, true);
    table.onkeydown = event => {
      if (event.key === 'Enter' && !event.repeat && event.target.matches('[role="gridcell"]')) {
        event.preventDefault();
        event.target.click();
      }
    };
    page.onkeydown = event => {
      if (event.defaultPrevented || event.repeat || event.altKey || event.metaKey) return;
      const action = event.key === 'F5' && !event.ctrlKey ? (event.shiftKey ? 'stop' : 'listen')
        : event.key === 'Enter' && event.ctrlKey && !event.shiftKey ? 'listen' : null;
      if (!action || radio.pane.hidden || reason(action)) return;
      event.preventDefault();
      invoke(action);
    };

    function request() {
      return { radio_id: usb.value, country: country.value.trim().toUpperCase(),
        plan: plan.value, lorawan: wan.checked };
    }

    function choices(value) {
      usb.replaceChildren();
      add(usb, 'option', 'Choose a radio').value = '';
      add(usb, 'option', 'Automatic').value = 'auto';
      for (const [id, label] of radios) add(usb, 'option', label).value = id;
      if (value && value !== 'auto' && !radios.has(value)) {
        add(usb, 'option', value + ' · Unavailable').value = value;
      }
      usb.value = value;
    }

    function syncLine() {
      line.value = JSON.stringify(body(request()));
      controls();
    }
    form.oninput = syncLine;
    line.oninput = () => {
      const data = parseLine(line.value);
      if (data) {
        choices(data.radio_id);
        country.value = data.country;
        plan.value = data.networks[0];
        wan.checked = data.lorawan;
      }
      controls();
    };
    history.onchange = () => {
      if (!history.value) return;
      line.value = history.value;
      history.value = '';
      line.oninput();
    };

    function access(action) {
      if (snapshot.denied) return 'Access denied.';
      return snapshot.registry.reason('lora.' + action, snapshot);
    }

    function locked() {
      if (snapshot.connected === false) return 'Reconnect to refresh LoRa status.';
      if (pending) return pending === 'listen' ? 'Starting…' : 'Stopping…';
      if (phase !== 'ready') return warning.textContent || 'Refresh LoRa status.';
      if (state.session_id != null) return 'The drive controls this radio.';
      if (typeof state.running !== 'boolean') return 'Listening status unknown. Refresh to check.';
      return '';
    }

    function reason(action) {
      const denied = access(action);
      if (denied) return denied;
      if (action === 'refresh') return phase === 'loading' || pending || snapshot.connected === false
        ? locked() : '';
      const blocked = locked();
      if (blocked) return blocked;
      if (action === 'stop') return state.running ? '' : 'No active listener.';
      if (state.running) return 'Stop listening before changing the plan.';
      if (!radios.size) return 'No supported USB radio detected. Connect a radio and refresh.';
      if (!usb.value) return 'Choose a USB radio.';
      if (usb.value !== 'auto' && !radios.has(usb.value)) return 'Selected radio unavailable. Choose a radio or refresh.';
      if (!/^[A-Za-z]{2}$/.test(country.value.trim())) return 'Enter a two-letter country code.';
      const literal = parseLine(line.value);
      if (!literal || literal.radio_id !== usb.value || literal.country.toUpperCase() !== request().country ||
          literal.networks[0] !== plan.value || literal.lorawan !== wan.checked) {
        return 'Custom request. Correct the line or edit the form.';
      }
      return '';
    }

    function controls() {
      for (const [action, el] of Object.entries(actions)) {
        const item = snapshot.registry.commands.find(c => c.id === 'lora.' + action);
        el.hidden = !item;
        el.textContent = item?.label || '';
        disable(el, reason(action));
      }
      command.hidden = listen.hidden;
      const blocked = access('listen') || locked() || (state.running && 'Stop listening to edit.');
      for (const el of [usb, country, plan, wan, line]) disable(el, blocked);
      disable(run, reason('listen'));
      disable(copy, !line.value ? 'No request to copy.' : !snapshot.copy && 'Select the request to copy it.');
      disable(history, blocked || (history.length < 2 && 'No previous requests.'));
      badge.textContent = parseLine(line.value) ? 'READ' : 'Custom';
      hint.textContent = reason('listen') || 'Listening saves your country, plan and LoRaWAN preference.';
      table.inert = phase !== 'ready';
    }

    function render() {
      status.textContent = phase === 'stale' ? 'Stale · Last status · ' + listeningStatus(state, lost)
        : phase === 'loading' ? 'Loading…' : phase === 'denied' ? 'Access denied' : listeningStatus(state, lost);
      status.className = lost || phase !== 'ready' ? 'ws-warning' : '';
      turns.replaceChildren();
      facts.replaceChildren();
      add(turns, 'h2', 'Listening plan');
      add(facts, 'h2', 'Receiver');
      if (state.running && state.turns?.length) {
        for (const turn of state.turns) {
          const now = state.current?.freq_hz === turn.freq_hz && state.current?.network === turn.network;
          const label = [now && 'Now', networks.get(turn.network) || 'Unknown', turn.label,
            Number.isFinite(turn.freq_hz) && turn.freq_hz / 1e6 + ' MHz',
            turn.dwell_s != null && turn.dwell_s + ' s', turn.receive_only && 'Receive only'];
          add(turns, 'div', label.filter(Boolean).join(' · '), now ? 'lr-current' : '');
        }
      } else add(turns, 'div', state.running ? 'Unknown' : 'No active plan reported.', 'ws-secondary');
      for (const [label, value] of [['Radio', state.radio_id || null], ['Nodes', state.nodes],
        ['Packets', state.packets], ['Dropped', state.dropped]]) {
        const row = add(facts, 'div', null, 'lr-pair');
        add(row, 'span', label, 'ws-secondary');
        add(row, 'span', value ?? 'Unknown', 'ws-data');
      }
      controls();
    }

    function showDetails() {
      details.replaceChildren();
      details.hidden = !selected;
      if (!selected) return;
      const p = peers.get(selected);
      const bar = add(details, 'div', null, 'lr-line');
      add(bar, 'h2', p ? [p.name, p.short_name, p.node_id, p.role].filter(Boolean).join(' · ')
        : 'This node is no longer in the list.');
      button(bar, 'Close details', () => {
        dismissed = selected;
        selected = null;
        showDetails();
        table.querySelector('[role="gridcell"][tabindex="0"]')?.focus();
      });
      if (!p) return;
      const time = t => Number.isFinite(t) ? new Date(t * 1000).toLocaleString() : 'Unknown';
      const place = pos => Number.isFinite(pos?.lat) && Number.isFinite(pos?.lon)
        ? pos.lat + ', ' + pos.lon : 'Unknown';
      add(details, 'div', 'First heard ' + time(p.first_seen) + ' · Last heard ' + time(p.last_seen) +
        ' · Count ' + (p.heard ?? 'Unknown'));
      add(details, 'div', 'Reported position ' + place(p.reported) + ' · Receiver at best signal ' + place(p.best));
    }

    function onGrid(event) {
      if (destroyed || phase !== 'ready') return;
      if (event.status === 'denied') return deny();
      if (event.type === 'select' && grid.state().status !== 'loading') {
        const key = event.keys.length === 1 ? event.keys[0] : null;
        if (key !== dismissed) dismissed = null;
        selected = key === dismissed || (event.hidden && peers.has(key)) ? null : key;
        showDetails();
      }
      emit(event);
    }

    async function query(url, request) {
      const ticket = generation;
      const { schemaVersion, expression, sort, limit, revision } = request;
      let cursor = typeof request.cursor === 'string' ? request.cursor : null;
      let offset = Number.isInteger(request.cursor) ? request.cursor : 0;
      const input = { tableRef: snapshot.tableRef || 'lora.nodes', schemaVersion, expression, revision,
        sort: sort.map(({ id, direction }) => ({ field: id, direction })) };
      // The grid seeks by row number while the server issues opaque cursors.
      do {
        const count = offset ? Math.min(offset, limit) : limit;
        let result;
        try {
          result = await post(url, { ...input, cursor, limit: count });
        } catch (error) {
          if (ticket !== generation) return { status: 'stale' };
          if ([401, 403].includes(error.status)) return { status: 'denied' };
          throw error;
        }
        if (ticket !== generation) return { status: 'stale' };
        if (result.status || !result.valid || result.revision !== revision) return result;
        if (result.total !== peers.size || result.page.some(row => !peers.has(row['peer.key']))) {
          return { status: 'stale' };
        }
        if (!offset) return result;
        if (!result.page.length || result.page.length > count) break;
        offset -= result.page.length;
        cursor = result.nextCursor;
      } while (cursor);
      return { status: 'stale' };
    }

    let peerRevision = 0;
    async function loadPeers(ticket) {
      const revision = ++peerRevision;
      table.inert = true;
      peerNotice.textContent = 'Loading nodes…';
      try {
        const result = await get('/api/lora/nodes?cursor=0&limit=500');
        if (ticket !== generation || revision !== peerRevision) return;
        const next = new Map();
        for (const peer of result.rows) {
          const key = peerRow(peer)['peer.key'];
          if (!peer.node_id || !peer.network || next.has(key)) throw Error('Invalid peer');
          next.set(key, peer);
        }
        peers = next;
        peerNotice.textContent = [result.dropped && result.dropped + ' updates omitted.',
          !peers.size && 'No nodes heard yet.'].filter(Boolean).join(' ');
        if (selected && !peers.has(selected)) showDetails();
        if (grid) await grid.load({ revision: snapshot.revision });
        else {
          grid = root.CCGrid.mount(table, { documentId, revision: snapshot.revision, fields,
            table: 'lora.nodes', rowKey: 'peer.key', schemaVersion: 1, label: 'Peer list',
            density: snapshot.density, post: query, emit: onGrid, expression: snapshot.expression });
          await grid.ready;
        }
        if (ticket === generation && revision === peerRevision) table.inert = false;
      } catch (error) {
        if (ticket !== generation || revision !== peerRevision) return;
        if ([401, 403].includes(error.status)) return deny();
        peerNotice.textContent = 'Nodes unavailable. Refresh to try again.';
      }
    }

    function clearPeers() {
      peerRevision++;
      grid?.destroy();
      grid = null;
      peers.clear();
      selected = dismissed = null;
      showDetails();
      peerNotice.textContent = '';
    }

    function deny() {
      generation++;
      phase = 'denied';
      state = {};
      lost = initialized = false;
      shellDevice = undefined;
      radios.clear();
      clearPeers();
      usb.replaceChildren();
      country.value = notice.textContent = line.value = '';
      wan.checked = false;
      plan.value = 'all';
      history.length = 1;
      warning.textContent = 'Access denied. Check your permissions and refresh.';
      render();
    }

    async function refreshState(stopped = false) {
      const ticket = ++generation;
      phase = 'loading';
      warning.textContent = 'Loading LoRa status…';
      render();
      try {
        const current = await get('/api/lora/state');
        if (ticket !== generation) return;
        if (!current.available) {
          state = current;
          phase = 'unavailable';
          warning.textContent = 'Check LoRa availability and refresh.';
          clearPeers();
          render();
          return;
        }
        const result = await get('/api/lora/radios?cursor=0&limit=500');
        if (ticket !== generation) return;
        const devices = new Map();
        for (const { id, label } of result.rows) {
          if (!/^lora:\d+-\d+$/.test(id) || devices.has(id)) throw Error('Invalid radio');
          devices.set(id, label || id);
        }
        if (state.radio_id !== current.radio_id || state.session_id !== current.session_id) clearPeers();
        lost = current.running === false && !stopped &&
          (lost || state.running === true || (current.ok === false && !!current.reason));
        state = current;
        radios = devices;
        phase = 'ready';
        warning.textContent = '';
        choices(usb.value || (initialized ? '' : state.radio_id || ''));
        if (!initialized) {
          country.value = state.country || '';
          const preset = state.networks?.length === 1 ? state.networks[0] : 'all';
          plan.value = plans.has(preset) ? preset : preset === 'meshtastic' ? 'longfast' : 'all';
          wan.checked = state.lorawan === true;
          initialized = true;
          syncLine();
        }
        render();
        if (!nodes.pane.hidden) await loadPeers(ticket);
      } catch (error) {
        if (ticket !== generation) return;
        if ([401, 403].includes(error.status)) return deny();
        phase = 'stale';
        warning.textContent = 'Could not read LoRa status. Refresh to try again.';
        render();
      }
    }

    async function invoke(action) {
      if (destroyed || !Object.hasOwn(actions, action) || reason(action)) return;
      const id = 'lora.' + action;
      const data = action === 'listen' ? request() : {};
      const event = { id, request: data, registryRevision: snapshot.registry.revision,
        documentId, revision: snapshot.revision };
      const item = snapshot.registry.resolve(event, snapshot);
      if (item.handler !== id || item.page !== 'lora' || item.confirmation !== 'none') return;
      if (action === 'refresh') return refreshState();
      const ticket = ++generation;
      pending = action;
      const start = action === 'listen';
      notice.textContent = start ? 'Starting…' : 'Stopping…';
      controls();
      if (start) {
        const literal = JSON.stringify(body(data));
        if (history.lastChild.value !== literal) add(history, 'option', literal).value = literal;
      }
      let stopped = false;
      try {
        const result = await post(start ? '/api/lora/listen' : '/api/lora/listen/stop', start ? body(data) : {});
        if (ticket !== generation) return;
        stopped = !start && result.ok === true;
        notice.textContent = result.reason || result.error || result.message ||
          (result.ok === true ? (start ? 'Listen request accepted.' : 'Stop requested.') : 'Request failed.');
      } catch (error) {
        if (ticket !== generation) return;
        if ([401, 403].includes(error.status)) return deny();
        notice.textContent = error.error || 'Request outcome unknown. Check listening status.';
      } finally {
        pending = null;
        if (ticket === generation || (!destroyed && phase === 'ready')) await refreshState(stopped);
        else if (!destroyed) controls();
      }
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= snapshot.revision) return;
      generation++;
      snapshot = { ...snapshot, ...next, context: 'document' };
      if (next.subtab || snapshot.revision === context.revision) {
        switchPane(next.subtab === nodes.key ? nodes.tab : radio.tab, false);
      }
      if (snapshot.denied || access('refresh')) return deny();
      if (snapshot.connected === false || next.stale) {
        phase = 'stale';
        warning.textContent = snapshot.connected === false ? 'Offline. Reconnect to refresh.' : 'Refresh LoRa status.';
        render();
        return;
      }
      if (snapshot.currentDevice !== shellDevice) {
        shellDevice = snapshot.currentDevice;
        choices(/^lora:\d+-\d+$/.test(shellDevice) ? shellDevice : '');
        syncLine();
      }
      notice.textContent = '';
      return refreshState();
    }

    const ready = update(context);
    return { ready, update, invoke, filter: expression => phase === 'ready' && grid?.load({ expression }), destroy() {
      destroyed = true;
      generation++;
      clearPeers();
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, fields, peerRow, parseLine, listeningStatus });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCLora = api;
})(globalThis);
