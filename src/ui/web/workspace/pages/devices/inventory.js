(function (root) {
  'use strict';

  const fields = [
    ['port', 'Port'], ['name', 'Device'], ['link', 'Link'], ['owner', 'Owner'],
    ['firmware', 'Firmware'], ['readiness', 'Readiness'], ['board', 'Board'],
    ['protocol', 'Protocol'], ['usb', 'VID:PID'],
  ].map(([key, label]) => ({
    id: 'device.' + key, label, type: 'string', unit: null, cardinality: 'one',
    nullable: !['port', 'link'].includes(key), pinned: key === 'port',
    hidden: ['board', 'protocol', 'usb'].includes(key),
  }));

  function indexDevices(devices) {
    const byPort = new Map();
    if (!Array.isArray(devices)) throw Error('Missing devices');
    for (const d of devices) {
      if (typeof d?.port !== 'string' || !d.port.trim() || byPort.has(d.port) ||
          typeof d.connected !== 'boolean' ||
          [d.name, d.firmware, d.owner].some(v => v != null && typeof v !== 'string')) {
        throw Error('Invalid device inventory');
      }
      byPort.set(d.port, structuredClone(d));
    }
    return byPort;
  }

  function row(d) {
    return {
      'device.port': d.port, 'device.name': d.name || null,
      'device.link': d.connected ? 'Connected' : 'Disconnected',
      'device.owner': d.owner || (d.busy ? 'Busy' : d.owner === null ? 'Free' : null),
      'device.firmware': d.firmware || null, 'device.readiness': d.readiness?.label || null,
      'device.board': d.board_type || null, 'device.protocol': d.protocol || null,
      'device.usb': d.vid && d.pid ? d.vid + ':' + d.pid : null,
    };
  }

  function busyReason(d) {
    if (d.owner) return 'Busy · ' + d.owner;
    return d.busy ? 'Busy · Owner unknown' : null;
  }

  function passiveReason(d) {
    if (!d) return 'Select one visible device.';
    if (busyReason(d)) return busyReason(d);
    if (!d.connected) return 'Connect the selected device first.';
    if (d.passive !== true || d.port_state === 'gated') return 'Passive capture unavailable.';
    return null;
  }

  function result(action, port, reply) {
    if (reply?.port !== port) return 'No matching result. Check the port and scan again.';
    if (action === 'board') {
      if (!reply.not_read && reply.chip?.trim()) {
        const size = Number.isSafeInteger(reply.flash_mb) && reply.flash_mb > 0
          ? reply.flash_mb + ' MB' : 'unknown';
        return 'Chip · ' + reply.chip + ' · Flash capacity ' + size;
      }
      const reset = ' Press reset before using the board again.';
      const messages = {
        'no port': 'Could not open the port.',
        'no answer': 'No answer. Check the cable and port, then hold BOOT while retrying.',
        'no tool': 'Could not start esptool.',
        'unknown chip': 'The chip was not recognized.',
        cancelled: 'Board read cancelled.' + (reply.said ? reset : ''),
        ended: 'Board read timed out.' + reset,
      };
      return messages[reply.not_read] || 'Could not read the chip. Check the selected port.';
    }
    if (reply.unknown) {
      const warning = action === 'connect' ? ' If automatic identification was enabled, ' +
        'an identification command may have been sent. It could count as a failed password attempt.' : '';
      return (action === 'connect' ? 'Connect ' : 'Disconnect ') + port +
        ' reply lost. The ownership change is unknown.' + warning;
    }
    const link = reply.connected ? ' The port is connected.' : ' The port is disconnected.';
    if (action === 'disconnect' && reply.ownership) {
      return (reply.ownership === 'released' ? 'Web released ' : 'Web had no ownership to release on ') +
        port + '.' + link;
    }
    if (action === 'disconnect' && reply.status === 'disconnected') return 'Disconnected ' + port + '.';
    if (action === 'aside' && reply.status === 'put_aside') {
      return 'Note put aside for ' + port + '. Nothing was sent to the board.';
    }
    if (action !== 'connect' || (!reply.ownership && reply.status !== 'connected')) {
      return 'Result unknown. Scan Ports to check.';
    }
    const probe = reply.probe;
    const owner = reply.ownership === 'acquired' ? 'Web acquired ' :
      reply.ownership === 'retained' ? 'Web retained ' : 'Web could not keep ';
    const lines = [reply.ownership ? owner + port + '.' + link : 'Connected ' + port + '.'];
    const gated = reply.gate || reply.state === 'gated' || probe?.gated;
    if (gated) {
      lines.push("Dead Man's Switch gate reported.");
    } else {
      lines.push(reply.identified ? 'Identified as ' + reply.firmware + '.' : 'Not identified yet.');
    }
    if (probe?.sent > 0 && (reply.ownership === 'lost' || gated)) {
      lines.push('An identification command was sent. It may count as a failed password attempt.');
    }
    if (probe === null || probe?.sent === 0) lines.push('No identification command sent.');
    else if (!Number.isSafeInteger(probe?.sent)) lines.push('Whether a command was sent is unknown.');
    else if (probe.stale) lines.push('The connection or firmware changed. Probe result discarded.');
    else if (!reply.identified) lines.push(probe.alive ? 'The board responded.' : 'No probe reply.');
    if (probe?.overtaken) lines.push('Another action overtook identification.');
    if (probe?.not_sure === 'two') lines.push('Firmware replies disagree.');
    if (probe?.note) lines.push(probe.note);
    return lines.join(' ');
  }

  function summary(data) {
    return Object.entries(data || {}).filter(([, v]) =>
      (typeof v === 'string' && v.trim()) || typeof v === 'boolean' || Number.isFinite(v))
      .map(([k, v]) => k + ' ' + v).join(' · ');
  }

  function mount(host, context) {
    const { documentId, emit, get, post } = context;
    let snapshot = { ...context, revision: context.revision - 1 };
    let devices = new Map();
    let grid, selected, pending, firstClick;
    let generation = 0;
    let status = 'loading';
    let destroyed = false;
    const doc = host.ownerDocument;
    const send = (type, data) => emit({ type, documentId, revision: snapshot.revision, ...data });

    function add(parent, tag, className, text) {
      const el = doc.createElement(tag);
      if (className) el.className = className;
      if (text != null) el.textContent = text;
      parent.append(el);
      return el;
    }

    const page = add(host, 'section', 'inventory');
    page.setAttribute('aria-label', 'Devices / Inventory');
    const bar = add(page, 'div', 'inv-bar');
    add(bar, 'h2', '', 'Devices');
    const buttons = new Map();
    function command(parent, action) {
      const b = add(parent, 'button');
      b.type = 'button';
      b.onclick = () => invoke(action);
      buttons.set(action, b);
      return b;
    }
    for (const action of ['scan', 'connect', 'disconnect', 'terminal', 'passive']) command(bar, action);
    const notice = add(page, 'div', 'inv-line ws-secondary');
    const message = add(page, 'div', 'inv-line');
    message.setAttribute('role', 'status');
    const warning = add(page, 'div', 'inv-line ws-warning');
    warning.setAttribute('role', 'alert');

    const tabs = add(page, 'div', 'inv-tabs');
    const split = add(page, 'div', 'inv-split');
    const list = add(split, 'div', 'inv-list');
    const table = add(list, 'div', 'inv-grid');
    const hint = add(list, 'div', 'inv-line ws-secondary');
    const info = add(list, 'div', 'inv-summary');
    const details = add(split, 'section', 'inv-details');
    details.setAttribute('aria-label', 'Selected Device');
    add(details, 'h2', '', 'Selected Device');
    const title = add(details, 'div', 'inv-title');
    const facts = add(details, 'div');
    const work = add(details, 'div', 'inv-line ws-warning');
    const aside = command(details, 'aside');
    const inspection = add(details, 'div', 'inv-inspect');
    const read = command(inspection, 'board');
    const note = add(inspection, 'p', 'ws-secondary',
      'Checks chip and flash capacity once. Disconnects the app from this port. Writes nothing to flash.');
    const boardResult = add(inspection, 'div');
    boardResult.setAttribute('role', 'status');

    for (const [pane, label] of [['list', 'Devices'], ['details', 'Selected Device']]) {
      const b = add(tabs, 'button', '', label);
      b.type = 'button';
      b.onclick = () => {
        split.dataset.pane = pane;
        for (const tab of tabs.children) tab.setAttribute('aria-pressed', tab === b);
      };
    }
    tabs.firstChild.click();

    function line(parent, label, value, style) {
      const pair = add(parent, 'div', 'inv-pair');
      add(pair, 'span', 'ws-secondary', label);
      add(pair, 'span', style, value || 'Unknown');
    }

    function showDevice(d) {
      facts.replaceChildren();
      work.textContent = '';
      inspection.hidden = !d;
      title.textContent = d ? d.port + ' · ' + (d.name || d.firmware || 'Device') : 'None selected';
      if (!d) {
        add(facts, 'p', 'inv-line ws-secondary', status === 'denied'
          ? 'Sign in again to load device details.' : 'Select a device to view its reported details.');
        return;
      }
      const data = row(d);
      const safety = status === 'ready' && snapshot.connected !== false ? snapshot.safety : null;
      const lamp = root.WorkspaceFrame.lamp(safety, snapshot.consent === true);
      const reported = d.connected ? 'Reported capabilities' : 'Previously reported capabilities';
      const caps = Array.isArray(d.runtime_capabilities)
        ? d.runtime_capabilities.filter(c => typeof c === 'string' && c.trim()).map(c => c.trim().toUpperCase()) : [];
      line(facts, 'Connection', [data['device.link'], d.port_state].filter(Boolean).join(' · '));
      if (d.arrival_note) add(facts, 'div', 'inv-line ws-warning', d.arrival_note);
      line(facts, 'Owner', data['device.owner'], busyReason(d) ? 'ws-warning' : '');
      line(facts, 'Readiness', [d.readiness?.label, d.readiness?.summary].filter(Boolean).join(' · '));
      line(facts, 'Operator consent', lamp.label, lamp.label === 'SAFE' ? 'ws-valid' : 'ws-warning');
      line(facts, 'Arm status', d.arm_state);
      line(facts, 'Health', d.health);
      line(facts, 'Firmware', d.firmware);
      line(facts, 'Board', d.board_type);
      line(facts, 'Detected chip', d.detected_chip);
      line(facts, 'Protocol', d.protocol);
      line(facts, 'VID:PID', data['device.usb'], 'ws-data');
      line(facts, reported, [...new Set(caps)].sort().join(', ') || 'No capabilities reported');
      add(facts, 'h3', '', d.connected ? 'Last reported details' : 'Previously reported details');
      const t = d.telemetry;
      const ops = t?.ops && ['ready', 'planned', 'attachable_unavailable']
        .map(key => t.ops[key] ?? '?').join('/');
      line(facts, 'Telemetry', [summary(t), ops && 'ops ' + ops, d.fw_banner].filter(Boolean).join(' · '));
      line(facts, 'Alert', [d.alert_count, summary(d.last_alert)].filter(v => v != null && v !== '').join(' · '));
      line(facts, 'Snapshot', summary(d.last_snapshot));
      line(facts, 'Relay Link', summary(d.link) || d.relayed_firmware || 'No relay link reported');
      if (d.connected && Array.isArray(safety?.app_work)) {
        work.textContent = safety.app_work.find(entry => entry?.port === d.port)?.words || '';
      }
    }

    function reason(action, d) {
      const denied = snapshot.registry.reason('inventory.' + action, { ...snapshot, context: 'document' });
      if (denied) return denied;
      if (snapshot.connected === false) return 'Reconnect the workspace.';
      if (pending) return 'Wait for the current request.';
      if (action === 'scan') return status === 'loading' ? 'Loading device inventory…' : null;
      if (status !== 'ready' || !d || !grid?.state().actionable) return 'Select one visible device.';
      if (action === 'terminal') {
        if (!context.openTerminal) return 'Serial Terminal unavailable.';
        return d.connected ? null : 'Connect this device first.';
      }
      if (action === 'aside') return work.textContent && context.confirm ? null : 'No review available.';
      if (action === 'disconnect' && typeof d.web_owned === 'boolean') {
        return d.web_owned ? null : 'Web does not own this port.';
      }
      if (busyReason(d)) return busyReason(d);
      if (action === 'passive') return passiveReason(d) || (!context.startPassive && 'Capture unavailable.');
      if (action === 'connect' && d.connected) return 'Already connected.';
      if (action === 'disconnect' && !d.connected) return 'Already disconnected.';
      return null;
    }

    function render() {
      const d = devices.get(selected);
      showDevice(d);
      for (const [action, button] of buttons) {
        const item = snapshot.registry.commands.find(c => c.id === 'inventory.' + action);
        button.hidden = !item || (button === aside && !work.textContent);
        if (!item) continue;
        const risk = item.confirmation === 'required' ? ' · ' + item.dangerClass.join(', ') : '';
        button.textContent = item.label + risk;
        const why = reason(action, d);
        button.disabled = !!why;
        button.title = why || '';
        button.setAttribute('aria-description', why || (button === read ? note.textContent : item.label));
      }
      hint.textContent = reason('passive', d) || 'Enter or double-click starts passive capture on ' + d.port + '.';
      info.replaceChildren();
      if (status === 'denied') return;
      line(info, 'System Health', snapshot.systemHealth);
      line(info, 'Cross-Comm', snapshot.pool?.count == null ? 'Shared pool: waiting for targets'
        : 'Shared pool · ' + snapshot.pool.count + ' targets');
      if (snapshot.pool?.status) add(info, 'div', 'inv-line ws-warning', snapshot.pool.status);
      line(info, 'Serial Terminal', d?.connected ? d.port + ' · Open Terminal in the dock'
        : 'Select a connected device to view serial output.');
    }

    function select(port) {
      if (port === selected) return;
      pending = null;
      selected = port;
      boardResult.textContent = message.textContent = '';
      const d = devices.get(port);
      send('deviceChanged', { deviceId: d?.id ?? port ?? null, port: port ?? null });
    }

    function clearAccess() {
      generation++;
      pending = null;
      grid?.destroy();
      grid = null;
      devices.clear();
      select(undefined);
      snapshot = { ...snapshot, safety: null, pool: null, systemHealth: null, devices: [] };
      status = 'denied';
      warning.textContent = message.textContent = boardResult.textContent = '';
      notice.textContent = 'Access denied. Sign in again.';
      render();
    }

    function onGrid(event) {
      if (destroyed || snapshot.connected === false) return;
      if (event.type === 'status') {
        if (event.status === 'denied') return clearAccess();
        status = event.status;
        if (status === 'ready' || status === 'noMatches' || status === 'noRows') {
          const keys = grid.state().keys;
          select(event.actionable && keys.length === 1 ? keys[0] : undefined);
        }
        render();
      }
      emit(event);
    }

    async function query(url, request) {
      const ticket = generation;
      const { expression, schemaVersion, limit, revision, sort } = request;
      const input = { tableRef: snapshot.tableRef || 'inventory', expression, schemaVersion,
        revision, sort: sort.map(({ id, direction }) => ({ field: id, direction })) };
      let skip = typeof request.cursor === 'number' ? request.cursor : 0;
      let cursor = typeof request.cursor === 'string' ? request.cursor : null;
      // The grid seeks by offset. The query service issues opaque continuation cursors.
      for (;;) {
        const count = skip ? Math.min(limit, skip) : limit;
        let reply;
        try {
          reply = await post(url, { ...input, cursor, limit: count });
        } catch (error) {
          if ([401, 403].includes(error.status)) return { status: 'denied' };
          throw error;
        }
        if (ticket !== generation) return { status: 'stale' };
        if (reply.status || !reply.valid || reply.revision !== revision) return reply;
        if (reply.total !== devices.size || reply.page.some(item => {
          const device = devices.get(item['device.port']);
          if (!device) return true;
          const expected = row(device);
          return fields.some(({ id }) => (item[id] ?? null) !== expected[id]);
        })) return { status: 'stale' };
        if (!skip) return reply;
        if (!reply.nextCursor || !reply.page.length || reply.page.length > count) return { status: 'stale' };
        skip -= reply.page.length;
        cursor = reply.nextCursor;
      }
    }

    async function refresh(rows, requested) {
      const ticket = ++generation;
      firstClick = null;
      status = 'loading';
      notice.textContent = 'Loading device inventory…';
      render();
      try {
        const next = indexDevices(rows ?? await get('/api/devices'));
        if (ticket !== generation) return;
        const previous = devices.get(selected);
        const current = next.get(selected);
        const replaced = previous && (!current || previous.id !== current.id ||
          previous.serial_number !== current.serial_number);
        const state = grid?.state();
        devices = next;
        const chosen = requested && [...devices.values()].find(d => (d.id ?? d.port) === requested);
        if (replaced || (requested !== undefined && chosen?.port !== selected)) {
          grid?.destroy();
          grid = null;
          select(undefined);
        }
        notice.textContent = devices.size
          ? 'Safety settings can connect boards on arrival. Opening a port can restart the board.'
          : 'No devices. Attach a board and choose Scan Ports.';
        if (grid) {
          await grid.load({ revision: snapshot.revision });
        } else {
          grid = root.CCGrid.mount(table, {
            documentId, revision: snapshot.revision, label: 'Device selection',
            table: 'inventory', schemaVersion: 1, fields, rowKey: 'device.port',
            density: snapshot.density, keys: chosen ? [chosen.port] : [],
            expression: state?.expression ?? snapshot.expression, sort: state?.sort ?? [],
            post: query, emit: onGrid,
          });
          await grid.ready;
        }
        if (ticket === generation) table.inert = false;
      } catch (error) {
        if (ticket !== generation) return;
        if ([401, 403].includes(error.status)) return clearAccess();
        status = devices.size ? 'stale' : 'unavailable';
        table.inert = true;
        notice.textContent = devices.size ? 'Stale inventory. Scan Ports to refresh.'
          : 'Device inventory unavailable. Try Scan Ports again.';
        render();
      }
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= snapshot.revision) return;
      snapshot = { ...snapshot, ...next, safety: next.safety };
      pending = null;
      boardResult.textContent = message.textContent = '';
      if (next.denied) return clearAccess();
      if (next.connected === false) {
        generation++;
        table.inert = true;
        status = 'stale';
        notice.textContent = 'Offline. Reconnect to refresh the inventory.';
        render();
        return;
      }
      const unknown = next.safety?.unlocks_not_known;
      if (Array.isArray(unknown) && unknown.every(n => typeof n?.words === 'string' && typeof n.port === 'string')) {
        warning.textContent = unknown.map(n => n.port + ' · ' + n.words).join('\n');
      }
      return refresh(next.devices, next.currentDevice);
    }

    async function invoke(action) {
      const d = devices.get(selected);
      const why = reason(action, d);
      if (destroyed || why) {
        message.textContent = why || '';
        return;
      }
      const port = d?.port;
      const request = action === 'scan' ? {} : { port };
      if (action === 'passive') request.mode = 'passive';
      const { registry } = snapshot;
      const event = Object.freeze({ id: 'inventory.' + action, registryRevision: registry.revision,
        documentId, revision: snapshot.revision, request: Object.freeze(request) });
      const item = registry.resolve(event, { ...snapshot, context: 'document' });
      if (item.handler !== event.id) throw Error('Unexpected inventory handler');
      if (action === 'scan') {
        message.textContent = '';
        return refresh();
      }
      const output = action === 'board' ? boardResult : message;
      const live = () => pending === event && !destroyed && selected === port;
      pending = event;
      output.setAttribute('role', 'status');
      output.textContent = item.label + ' · ' + port + '…';
      render();
      try {
        if (item.confirmation === 'required') {
          const consequence = action === 'connect'
            ? 'Opening the port can restart the board. An optional probe may count as a password attempt.'
            : action === 'disconnect' ? 'Release the Web connection. Other owners can keep the port open.'
              : 'This puts aside the note. It sends nothing to the board and stops nothing.';
          const approved = await context.confirm(item, event, consequence);
          if (!live()) return;
          if (approved !== true || status !== 'ready' || (action === 'aside' && !work.textContent)) {
            output.textContent = action === 'aside' ? 'Cancelled. The note is still shown.' : 'Cancelled.';
            return;
          }
        }
        if (action === 'terminal') {
          await context.openTerminal(event);
          if (live()) output.textContent = 'Serial Terminal · ' + port;
          return;
        }
        if (action === 'passive') {
          const reply = await context.startPassive(event);
          if (live()) output.textContent = reply?.owner ? 'Busy · ' + reply.owner
            : 'Passive capture · ' + port + ' · ' + (reply?.status || 'State unknown');
          return;
        }
        const paths = { connect: '/api/connect', disconnect: '/api/disconnect',
          board: '/api/board', aside: '/api/arm/remove-warning' };
        const reply = await post(paths[action], request);
        if (!live()) return;
        output.textContent = result(action, port, reply);
        if (action === 'aside') send('refreshSafety', { port });
        else await refresh();
      } catch (error) {
        if (!live()) return;
        if ([401, 403].includes(error.status)) return clearAccess();
        output.textContent = error.error || (error.status === 409 ? 'Port busy. Wait for the owner.'
          : error.status === 429 ? 'Too many requests. Try again later.'
          : item.label + ' · Result unknown. Scan Ports to check.');
        output.setAttribute('role', 'alert');
        if (action === 'connect' || action === 'disconnect') {
          send('connectionError', { port, action, message: output.textContent });
          await refresh();
        }
      } finally {
        if (pending === event) {
          pending = null;
          render();
        }
      }
    }

    function activate(e) {
      if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return;
      const cell = e.target.closest('[role="gridcell"]');
      if (!cell || status !== 'ready') return;
      const state = grid.state();
      const index = Number(cell.parentNode.getAttribute('aria-rowindex')) - 2;
      const port = state.page[index - state.start]?.['device.port'];
      if (e.type === 'click') {
        const same = firstClick === port;
        firstClick = e.detail === 1 ? port : null;
        if (e.detail !== 2 || !same) return;
      }
      if (!port || state.hidden || state.keys.length > 1 || selected && selected !== port) return;
      if (!selected) grid.select(index);
      e.preventDefault();
      invoke('passive');
    }
    table.onkeydown = e => {
      if (e.key === 'Enter' && !e.repeat) activate(e);
    };
    // Grid selection replaces the cell before the browser can dispatch dblclick.
    table.addEventListener('click', activate, true);

    const ready = update(context);
    return {
      ready, update, invoke, filter: expression => grid?.load({ expression }),
      destroy() {
        destroyed = true;
        pending = null;
        generation++;
        grid?.destroy();
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount, fields, row, indexDevices, passiveReason, result });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCInventory = api;
})(globalThis);
