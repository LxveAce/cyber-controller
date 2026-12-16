(function (root) {
  'use strict';

  const hardware = {
    position: 'GPS', hostradio: 'Wi-Fi adapters', host_ble: 'Host Bluetooth', deepscan: 'Deep scan',
    boards: 'Connected boards', scanners: 'Scanner nodes', sdr: 'SDR receivers',
    receiver_owner: 'Receiver use', listen: 'Audio', aircraft: 'Aircraft', lora: 'LoRa radios',
  };
  const join = (...parts) => parts.filter(Boolean).join(' · ');
  const count = n => n ?? 'Unknown';

  function locationText(position = {}) {
    const { usable, source, age_seconds, satellites, reason, state } = position;
    const fix = usable === true ? 'Usable' : usable !== false ? 'Unknown' :
      state === 'off' ? 'Off' : ['stale', 'silent'].includes(reason) ? 'Location lost' : 'No usable fix';
    return join(fix, source, usable !== true && (reason || state)?.replaceAll('_', ' '),
      satellites != null && satellites + ' satellites',
      age_seconds != null && Math.round(age_seconds) + ' s ago');
  }

  function boardResult(row) {
    let result = 'Unknown';
    if (row.started === false) result = 'Start failed';
    if (row.started === true) {
      result = row.stale ? 'Silent for ' + count(row.silent_s) + ' s' :
        row.first_at == null ? 'Waiting for sightings' : 'Last sighting ' + count(row.silent_s) + ' s ago';
    }
    return join(result, 'Wi-Fi ' + count(row.wifi), 'BLE ' + count(row.ble),
      row.bt != null && 'Classic BT ' + row.bt, 'First sightings ' + count(row.firsts),
      row.first_at != null && 'First at ' + new Date(row.first_at * 1000).toUTCString());
  }

  function boardRows({ drive, devices = [] }) {
    const byPort = new Map(devices.map(d => [d.port, d]));
    const ports = drive.active ? (drive.boards || []).map(row => row.port) :
      [...new Set([...byPort.keys(), ...(drive.board_ports || [])])];
    if (byPort.size !== devices.length || new Set(ports).size !== ports.length ||
        new Set(devices.map(d => d.id ?? d.port)).size !== devices.length) {
      throw Error('Duplicate board identity. Refresh the board list.');
    }
    return ports.map((port, i) => {
      const device = byPort.get(port) || {};
      const owners = (device.owners || [device.owner]).filter(Boolean).join(', ');
      const busy = device.busy || (owners && device.shared !== true);
      const unavailable = device.connected === false ? 'Disconnected' :
        busy ? 'Busy' : device.available === false ? 'Unavailable' :
        !drive.active && !drive.board_ports?.includes(port) ? 'Unavailable' : '';
      const status = join(unavailable || (device.shared ? 'Shared' : drive.active ? '' : 'Ready'),
        owners || (busy && 'Owner unknown'), device.reason);
      const row = drive.active && drive.boards[i];
      return { id: device.id ?? port, port, firmware: device.firmware || 'Unknown', status,
        eligible: drive.active === false && !unavailable, result: row && boardResult(row),
        warning: !!unavailable || (row && (!row.started || row.stale)) };
    });
  }

  function preferences(fields) {
    const positive = (value, label, limit = Number.MAX_SAFE_INTEGER) => {
      const n = Number(value);
      if (!Number.isSafeInteger(n) || n < 1 || n > limit) throw Error('Check ' + label + '.');
      return n;
    };
    const ignore = fields.ignore.split('\n').map(line => line.trim()).filter(Boolean);
    if (ignore.length > 64 || ignore.some(line => [...line].length > 64)) {
      throw Error('Use up to 64 entries of at most 64 characters each.');
    }
    const port = fields.port.trim();
    if (fields.source === 'nmea' && (!port || port.length > 59 || /[\r\n\0]/.test(port))) {
      throw Error('Enter an NMEA port.');
    }
    const host = fields.gpsd_host.trim();
    if (!host || host.length > 253 || /\s/.test(host)) throw Error('Check gpsd host.');
    return { row_policy: fields.row_policy, part_rows: positive(fields.part_rows, 'Rows per part'),
      ignore: ignore.join('\n'), source: fields.source === 'nmea' ? 'nmea:' + port : fields.source,
      baud: positive(fields.baud, 'Baud'), gpsd_host: host,
      gpsd_port: positive(fields.gpsd_port, 'gpsd port', 65535) };
  }

  function health(value) {
    if (!value || typeof value !== 'object') return join('Missing', value || 'no status');
    let state = 'Unknown';
    if (value.stalled || ['stale', 'stalled', 'error', 'rejected'].includes(value.state)) state = 'Stalled';
    else if (value.busy || value.running || value.listening || value.state === 'busy') state = 'Busy';
    else if (value.ok === false || value.available === false || value.state === 'missing') state = 'Missing';
    else if (value.state === 'off') state = 'Off';
    else if (value.adapters_checked === false) state = 'Adapters not checked';
    else if (value.jobs) state = 'Jobs ' + value.jobs.length;
    else if (value.ok || value.available) state = 'Ready';
    return join(state, value.owner, value.radio_id, value.reason || value.error || value.detail);
  }

  function add(parent, tag, text, style) {
    const node = parent.ownerDocument.createElement(tag);
    if (style) node.className = style;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function field(parent, name, value, options) {
    const label = add(parent, 'label', name, 'di-field');
    const node = add(label, Array.isArray(options) ? 'select' : options === 'textarea' ? 'textarea' : 'input');
    if (Array.isArray(options)) {
      for (const [key, title] of options) add(node, 'option', title).value = key;
    } else if (options === 'number') {
      node.type = 'number';
      node.min = 1;
    }
    node.value = value ?? '';
    node.setAttribute('aria-label', name);
    return node;
  }

  function mount(host, context) {
    const { documentId, simulate, emit, requestStop } = context;
    const doc = host.ownerDocument;
    const page = add(host, 'section', '', 'drive-inputs');
    page.setAttribute('aria-label', 'Sources');
    const body = add(page, 'div');
    const notice = add(page, 'p', '', 'di-notice');
    notice.setAttribute('role', 'status');
    const commands = new Map();
    const selected = new Map();
    let current = { ...context, revision: -1, context: 'document', capabilities: {} };
    let access, pending, dialog, draft, destroyed = false;

    function cancelReview() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
      notice.textContent = 'Cancelled. Review the current inputs.';
    }

    doc.addEventListener('cancelConfirmation', cancelReview);
    doc.addEventListener('deviceChanged', cancelReview);
    page.addEventListener('input', cancelReview);

    function command(parent, key, request = () => ({}), reason = () => '', consequence = '') {
      const id = 'drive-inputs.' + key;
      const item = current.registry.commands.find(c => c.id === id);
      if (!item || !item.roles.includes(current.role) || !item.hosts.includes(current.host)) return;
      const risk = item.confirmation === 'required';
      const label = join(item.label, risk && item.dangerClass.join(' + '));
      const button = add(parent, 'button', label, risk ? 'ws-danger' : '');
      button.type = 'button';
      button.onclick = () => invoke(id);
      const navigation = key === 'drive' || key === 'map';
      function sync() {
        let blocked = current.registry.reason(id, access);
        if (!blocked && navigation) blocked = !emit && 'Navigation unavailable.';
        if (!blocked && !navigation) {
          if (!simulate) blocked = 'Fixture controls unavailable.';
          else if (pending && item.dangerClass[0] !== 'STOP') blocked = 'Wait for the fixture reply.';
          else blocked = reason();
        }
        button.disabled = !!blocked;
        button.title = blocked || '';
        button.setAttribute('aria-description', button.title);
      }
      commands.set(id, { button, item, request, consequence, sync, navigation, key });
      sync();
    }

    function syncButtons() {
      for (const control of commands.values()) control.sync();
    }
    page.addEventListener('change', syncButtons);

    function invoke(id) {
      const control = commands.get(id);
      if (!control || destroyed || dialog) return;
      const { button, item, request, consequence, sync, navigation, key } = control;
      sync();
      if (button.disabled) return;
      const { registry, revision } = current;
      let event;
      try {
        event = Object.freeze({ id, documentId, revision, registryRevision: registry.revision,
          request: Object.freeze(request()) });
        if (registry.resolve(event, access).handler !== id) throw Error('Command unavailable.');
      } catch (error) {
        notice.textContent = error.message;
        return;
      }
      if (navigation) return emit({ type: 'navigate', page: key, documentId, revision });
      if (item.confirmation === 'none') return submit(event, control);
      dialog = add(page, 'dialog');
      dialog.setAttribute('aria-label', 'Review ' + item.label);
      const stop = add(dialog, 'button', 'STOP ALL', 'emergency');
      stop.onclick = () => {
        cancelReview();
        if (requestStop) requestStop();
        else doc.getElementById('stop-all').click();
      };
      add(dialog, 'h2', button.textContent);
      add(dialog, 'p', join('Synthetic fixture', 'Revision ' + revision, consequence));
      const masked = item.outputs.flatMap(output => output.redact);
      for (const [name, value] of Object.entries(event.request)) {
        add(dialog, 'div', join(name.replaceAll('_', ' '), masked.includes(name) ? 'Private' : String(value)));
      }
      const actions = add(dialog, 'div', '', 'di-line');
      const cancel = add(actions, 'button', 'Cancel');
      cancel.onclick = cancelReview;
      dialog.oncancel = e => { e.preventDefault(); cancelReview(); };
      const review = dialog;
      add(actions, 'button', button.textContent, 'ws-danger').onclick = () => {
        if (dialog !== review) return;
        cancelReview();
        submit(event, control);
      };
      dialog.showModal();
      cancel.focus();
    }

    async function submit(event, control) {
      pending = event;
      syncButtons();
      const label = control.button.textContent;
      notice.textContent = join(label, 'Waiting for fixture reply');
      try {
        const reply = await simulate(event);
        if (pending !== event) return;
        if (reply?.fixture?.synthetic !== true || !reply.fixture.drive || reply.ok !== true) {
          notice.textContent = join(label, reply?.ok === false ? 'Fixture request failed.' :
            'Result unknown. Refresh to check.');
          return;
        }
        if (control.key === 'preferences') draft = null;
        render(reply.fixture);
        notice.textContent = join('Synthetic fixture', label, control.key === 'preferences'
          ? 'Saved for the next drive.' : 'Updated.');
      } catch {
        if (pending === event) notice.textContent = join(label, 'Result unknown. Refresh to check.');
      } finally {
        if (pending === event) {
          pending = null;
          syncButtons();
          const next = { bluetoothStart: 'bluetoothStop', bluetoothStop: 'bluetoothStart',
            deepStart: 'deepStop', deepStop: 'deepStart' }[control.key];
          (commands.get(event.id) || commands.get('drive-inputs.' + next))?.button.focus();
        }
      }
    }

    function boards(parent, data, local) {
      const { drive } = data;
      const line = add(parent, 'div', '', 'di-line di-title');
      add(line, 'h3', 'Boards');
      const summary = add(line, 'span', '', 'ws-secondary');
      if (!local) {
        add(parent, 'p', 'Board inputs require a local operator.');
        return;
      }
      command(line, 'refresh');
      const rows = boardRows(data);
      const before = selected.size;
      for (const [id, port] of selected) {
        if (!rows.some(r => r.id === id && r.port === port && r.eligible)) selected.delete(id);
      }
      function selection() {
        summary.textContent = selected.size + ' selected';
        emit?.({ type: 'selectionChanged', documentId, revision: current.revision, ports: [...selected.values()] });
      }
      if (before !== selected.size) {
        selection();
        notice.textContent = 'Board availability changed. Check your selection.';
      }
      if (drive.active) {
        summary.textContent = join(drive.session?.name || drive.session?.id || 'Unknown recording',
          drive.state, 'Placed ' + count(drive.counts?.placed), 'Unplaced ' + count(drive.counts?.unplaced));
      } else {
        summary.textContent = selected.size + ' selected';
        add(parent, 'p', 'Tick each board to include. Firmware comes from Devices.', 'ws-secondary');
      }
      if (!rows.length) add(parent, 'p', drive.active ? 'No board results.' : 'No boards. Connect a device and refresh.');
      for (const row of rows) {
        const entry = add(parent, 'div', '', 'di-board');
        const name = add(entry, 'div', '', 'di-line');
        if (!drive.active) {
          const label = add(name, 'label', '', 'di-line');
          const box = add(label, 'input');
          box.type = 'checkbox';
          box.checked = selected.has(row.id);
          box.disabled = !row.eligible || !access.capabilities.fixture;
          box.setAttribute('aria-description', row.status);
          box.onchange = () => {
            if (box.checked) selected.set(row.id, row.port);
            else selected.delete(row.id);
            selection();
          };
          add(label, 'strong', row.port);
        } else add(name, 'strong', row.port);
        add(name, 'span', 'Firmware ' + row.firmware, 'ws-secondary');
        add(name, 'span', row.status, row.warning ? 'ws-warning' : '');
        if (row.result) add(entry, 'div', row.result, row.warning ? 'ws-warning' : 'ws-secondary');
      }
      for (const warning of drive.warnings || []) add(parent, 'p', warning.text, 'ws-warning');
    }

    function recording(parent, prefs) {
      add(parent, 'h3', 'Recording preferences');
      if (!prefs?.drive || !prefs.gps) {
        add(parent, 'p', 'Preferences unavailable. Refresh to check.');
        return;
      }
      const { drive, gps } = prefs;
      const nmea = gps.source.startsWith('nmea:');
      const values = draft || { row_policy: drive.row_policy, part_rows: drive.part_rows,
        ignore: drive.ignore.join('\n'), source: nmea ? 'nmea' : gps.source,
        port: nmea ? gps.source.slice(5) : '', baud: gps.baud ?? 9600,
        gpsd_host: gps.gpsd_host, gpsd_port: gps.gpsd_port };
      const rows = add(parent, 'div', '', 'di-fields');
      const row_policy = field(rows, 'Rows', values.row_policy, [['representative', 'Representative'], ['full', 'All']]);
      const part_rows = field(rows, 'Rows per part', values.part_rows, 'number');
      add(parent, 'h4', 'GPS + output');
      const form = add(parent, 'div', '', 'di-fields');
      const source = field(form, 'GPS source', values.source,
        [['auto', 'Automatic'], ['off', 'Off'], ['gpsd', 'gpsd'], ['nmea', 'NMEA']]);
      const port = field(form, 'NMEA port', values.port);
      const baud = field(form, 'Baud', values.baud, 'number');
      const gpsd_host = field(form, 'gpsd host', values.gpsd_host);
      const gpsd_port = field(form, 'gpsd port', values.gpsd_port, 'number');
      gpsd_port.max = 65535;
      const ignore = field(parent, 'Ignore names or addresses, one per line', values.ignore, 'textarea');
      const fields = { row_policy, part_rows, source, port, baud, gpsd_host, gpsd_port, ignore };
      function read() {
        return Object.fromEntries(Object.entries(fields).map(([name, node]) => [name, node.value]));
      }
      parent.oninput = () => { draft = read(); };
      command(parent, 'preferences', () => {
        const request = preferences(read());
        if (!access.capabilities.local && !/^(localhost|127\.0\.0\.1|::1)$/i.test(request.gpsd_host)) {
          throw Error('Set a network GPS service at this computer.');
        }
        return request;
      }, undefined,
        'Replace recording preferences for the next drive. All boards share the GPS port.');
    }

    function radios(parent, radio) {
      const { wifi = {}, ble = {}, deepscan: deep = {}, adapters = [], capabilities = [] } = radio;
      const line = add(parent, 'div', '', 'di-line di-title');
      add(line, 'h3', 'Host radios');
      command(line, 'adapters', undefined, () => !wifi.available && 'Wi-Fi unavailable.');
      const status = add(parent, 'div', '', 'di-adapters');
      status.setAttribute('aria-label', 'Adapter status');
      if (radio.health?.restoration_uncertain) {
        add(status, 'p', 'Adapter restoration uncertain. Check the adapter on this computer.', 'ws-warning');
      }
      add(status, 'p', join(wifi.reason, wifi.fallback,
        wifi.adapters_checked === false ? 'Refresh adapters to check availability.' :
          !adapters.length && 'No Wi-Fi adapters found.'));
      const choices = [['', 'Choose an adapter']];
      const capability = name => capabilities.find(c => c.interface === name);
      for (const adapter of adapters) {
        const name = adapter.interface;
        choices.push([name, name]);
        const worker = wifi.workers?.find(w => w.interface === name);
        const listener = deep.listeners?.find(l => l.interface === name);
        const role = listener ? deep.running && !listener.error ? 'Listening' : 'Stopped' :
          worker ? 'Sweeping' : adapter.connected ? 'Connected' : 'Idle';
        const cap = capability(name);
        const activity = listener ? join('Frames ' + count(listener.frames), 'Dropped ' + count(listener.dropped),
          listener.error) : worker ? join('Observations ' + count(worker.count), worker.freshness, worker.error) :
          adapter.reason;
        add(status, 'p', join(name, adapter.label, adapter.band_label || adapter.bands?.join(', '),
          role, activity, 'Deep scan ' + (cap?.reason || (cap?.available ? 'ready' : radio.capabilities_reason || 'unknown'))));
      }
      add(parent, 'p', 'An active scan sends probe requests from this computer or scanner nodes.', 'ws-warning');
      const sweep = add(parent, 'div', '', 'di-line');
      const wifiAdapter = field(sweep, 'Wi-Fi adapter', '', choices);
      command(sweep, 'sweep', () => ({ adapter: wifiAdapter.value }),
        () => !wifi.available ? 'Wi-Fi unavailable.' : !wifiAdapter.value && 'Choose a Wi-Fi adapter.',
        'An active scan sends probe requests.');
      const bluetooth = add(parent, 'div', '', 'di-line');
      add(bluetooth, 'strong', 'Bluetooth LE');
      add(bluetooth, 'span', join(ble.running ? ble.restarts ? 'Running after restart' : 'Listening' :
        ble.running === false ? 'Off' : 'Unknown', ble.reason, 'Observations ' + count(ble.observations),
        ble.malformed != null && 'Malformed ' + ble.malformed, ble.restarts != null && 'Restarts ' + ble.restarts));
      if (ble.running) command(bluetooth, 'bluetoothStop');
      else command(bluetooth, 'bluetoothStart', undefined,
        () => !ble.available && 'Bluetooth unavailable.', 'Bluetooth discovery can transmit.');
      add(parent, 'p', join('Deep scan', deep.requested && 'Requested ' + deep.plan,
        deep.running ? 'Listening' : deep.running === false ? 'Off' : 'Unknown',
        deep.reason || deep.error, deep.fallback, deep.counts && 'Networks ' + count(deep.counts.networks)));
      const scan = add(parent, 'div', '', 'di-line');
      const plan = field(scan, 'Plan', deep.plan || 'balanced', [['balanced', 'balanced'], ['flock', 'flock']]);
      const adapter = field(scan, 'Adapter', deep.running ? deep.adapter || 'auto' : '',
        [...choices, ['auto', 'auto']]);
      if (deep.running) {
        plan.disabled = adapter.disabled = true;
        plan.title = adapter.title = 'Stop deep scan to change inputs.';
        command(scan, 'deepStop');
      } else command(scan, 'deepStart', () => ({ adapter: adapter.value, plan: plan.value }), () => {
        if (!deep.available || !adapters.length) return deep.reason || 'Deep scan unavailable.';
        if (!adapter.value) return 'Choose an adapter.';
        const cap = capability(adapter.value);
        return cap?.available === false && (cap.reason || 'Adapter unavailable.');
      });
      add(parent, 'p', radio.tshark_configured == null ? 'Refresh adapters to check the tshark path.' :
        radio.tshark_configured ? 'Custom tshark path configured.' : 'Using tshark on PATH.', 'ws-secondary');
      const paths = add(parent, 'div', '', 'di-line');
      const path = field(paths, 'tshark', '');
      path.placeholder = 'Full local path';
      command(paths, 'savePath', () => {
        if (!path.value.trim()) throw Error('Enter the full path to tshark.');
        return { path: path.value.trim() };
      }, undefined, 'Set the local program path for deep scan.');
      command(paths, 'clearPath', undefined, () => radio.tshark_configured === false && 'No custom path.',
        'Use tshark on PATH instead of the configured program.');
    }

    function render(fixture) {
      commands.clear();
      body.replaceChildren();
      const { role, registry, host, denied, connected } = current;
      const allowed = registry?.commands.some(c => c.id === 'drive-inputs.drive' &&
        c.roles.includes(role) && c.hosts.includes(host));
      if (denied || current.status === 'denied' || !allowed || fixture?.synthetic !== true || !fixture.drive) {
        selected.clear();
        draft = null;
        notice.textContent = denied || current.status === 'denied' || !allowed ? 'Access denied. Sign in again.' :
          current.status === 'loading' ? 'Loading Drive inputs.' :
            'Drive inputs unavailable. Load a synthetic fixture.';
        return;
      }
      const { drive, hostradio = {}, prefs } = fixture;
      const stale = connected === false || current.status === 'stale';
      const local = hostradio.local === true && current.capabilities?.local !== false && role === 'operator';
      access = { ...current, capabilities: { ...current.capabilities, local, fixture: !stale } };
      const boardAccess = local && drive.can_select_boards !== false;
      if (!boardAccess) selected.clear();
      if (role !== 'operator') draft = null;
      const title = add(body, 'div', '', 'di-line di-heading');
      add(title, 'h2', 'Sources');
      add(title, 'span', join('Synthetic fixture', 'No device activity',
        role === 'viewer' && 'Read only', stale && 'Stale snapshot. Reconnect to refresh.'),
      'ws-warning');
      command(title, 'drive');
      command(title, 'map');
      add(body, 'p', 'Lawful, owner-authorized use only. Selected boards share one GPS and one recording. ' +
        'Passive beacon logging excludes deauthentication and payload capture.', 'di-warning ws-warning');
      const layout = add(body, 'div', '', 'di-layout');
      const group = add(layout, 'section');
      const fix = add(group, 'p', join('Shared GPS', locationText(drive.position),
        drive.position?.usable === false && 'New observations stay unplaced.'),
      drive.position?.usable ? 'di-fix' : 'di-fix ws-warning');
      fix.setAttribute('role', 'status');
      try {
        boards(group, fixture, boardAccess);
      } catch (error) {
        selected.clear();
        add(group, 'p', error.message, 'ws-warning');
      }
      const equipment = add(layout, 'section');
      add(equipment, 'h3', 'Hardware');
      const details = add(equipment, 'dl');
      const services = { hostradio: hostradio.wifi, host_ble: hostradio.ble,
        deepscan: hostradio.deepscan, ...fixture.hardware };
      for (const [key, name] of Object.entries(hardware)) {
        const status = key === 'position' ? locationText(drive.position) : health(services[key]);
        const pair = add(details, 'div');
        add(pair, 'dt', name);
        add(pair, 'dd', status, /^(Missing|Stalled|Unknown|Location lost|No usable)/.test(status) ? 'ws-warning' : '');
      }
      if (role === 'operator') recording(add(layout, 'section'), prefs);
      if (local) radios(add(layout, 'section'), hostradio);
      else add(layout, 'p', 'Host radios require a local operator.');
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      cancelReview();
      pending = null;
      notice.textContent = '';
      current = { ...current, ...next, context: 'document' };
      render(next.fixture);
    }

    update(context);
    return { update, invoke, cancelConfirmation: cancelReview, destroy() {
      destroyed = true;
      pending = null;
      cancelReview();
      doc.removeEventListener('cancelConfirmation', cancelReview);
      doc.removeEventListener('deviceChanged', cancelReview);
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, boardRows, locationText, preferences });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCDriveInputs = api;
})(globalThis);
