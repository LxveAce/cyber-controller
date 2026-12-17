(function (root) {
  'use strict';

  const sources = {
    hostradio: 'Host radio', boards: 'Connected boards', scanners: 'Scanner nodes',
    aircraft: 'Aircraft', lora: 'LoRa radios',
  };
  const counters = {
    wifi: 'Wi-Fi', ble: 'BLE', bt: 'Classic BT', aircraft: 'Aircraft', mesh: 'Mesh',
    alerts: 'Alerts', stored: 'Stored', pending: 'Pending', rows: 'Rows',
    placed: 'Placed', unplaced: 'Unplaced', ignored: 'Ignored', dropped: 'Dropped',
  };
  const modes = { start: 'Drive session', all: 'Multiple boards', single: 'Single board' };
  const stopAction = { start: 'save', all: 'stopAll', single: 'stop' };
  const states = {
    running: 'Recording', waiting: 'Waiting for GPS', paused: 'Paused', stopping: 'Saving drive',
    stopped: 'Stopped', discarded: 'Discarded', interrupted: 'Interrupted', failed: 'Failed',
    uncertain: 'Storage uncertain', requested: 'Requested', accepted: 'Accepted', completed: 'Completed',
  };
  const join = (...values) => values.filter(Boolean).join(' · ');
  const count = value => value ?? 'Unknown';

  function gpsText(position = {}, previous) {
    const { usable, reason, satellites, age_seconds, quality } = position;
    const lost = previous === true || ['silent', 'stale'].includes(reason);
    const status = usable === true ? (previous === false ? 'GPS recovered' : 'GPS ready') :
      usable === false ? (lost ? 'GPS lost' : 'No Fix') : 'GPS unknown';
    return join(status, usable === true && quality, usable !== true && reason,
      satellites != null && satellites + ' satellites', age_seconds != null && age_seconds + ' s ago');
  }

  function result(row) {
    if (row.started === false) return join('Start failed', row.error);
    if (row.started !== true) return join('Unknown', row.error);
    if (row.stale) return join('Silent', row.silent_s != null && row.silent_s + ' s');
    if (row.first_at == null) return 'Waiting for sightings';
    return row.silent_s != null ? 'Last sighting ' + row.silent_s + ' s ago' : 'Started';
  }

  function choices(fixture) {
    const ports = fixture.drive.board_ports || [];
    const devices = fixture.devices || [];
    return ports.map(port => {
      const matching = devices.filter(device => device.port === port);
      const device = matching[0] || {};
      const owner = device.owners?.join(', ') || device.owner;
      const blocked = ports.indexOf(port) !== ports.lastIndexOf(port) || matching.length > 1 ?
        'Ambiguous board' : device.connected === false ? 'Disconnected' :
          device.busy || (owner && !device.shared) ? join('Busy', owner) :
            device.available === false ? device.reason || 'Unavailable' : '';
      return { port, id: device.id ?? port, blocked };
    });
  }

  function validate(line, mode, boards, gps, preflight = {}) {
    let data;
    try { data = JSON.parse(line); } catch { return 'Custom request. Check the JSON.'; }
    const serial = mode !== 'start';
    const keys = serial ? ['ports', 'baud', 'gps', 'gps_baud', 'file'] : ['name', 'sources', 'ports'];
    if (!data || Object.keys(data).length !== keys.length || !keys.every(k => Object.hasOwn(data, k))) {
      return 'Custom request. Check the fields.';
    }
    if (preflight.ok === false) return preflight.reason || 'Drive checks failed.';
    if (!serial) {
      if (typeof data.name !== 'string' || data.name.length > 64) return 'Check the session name.';
      if (!Array.isArray(data.sources) || !data.sources.length ||
          new Set(data.sources).size !== data.sources.length) return 'Choose at least one source.';
      for (const key of data.sources) {
        if (typeof key !== 'string' || !Object.hasOwn(sources, key)) return 'Unknown source.';
        const check = preflight.sources?.[key];
        if (check?.ok === false) return check.reason || sources[key] + ' unavailable.';
      }
    }
    const ports = data.ports;
    if (!Array.isArray(ports) || new Set(ports).size !== ports.length ||
        ports.some(p => !boards.some(b => b.port === p && !b.blocked))) return 'Check the selected boards.';
    if (serial || data.sources.includes('boards')) {
      if (!ports.length) return 'Choose at least one connected board.';
    } else if (ports.length) return 'Enable Connected boards.';
    if (!serial) return '';
    if (mode === 'single' && ports.length !== 1) return 'Choose one board.';
    if (![data.baud, data.gps_baud].every(n => Number.isSafeInteger(n) && n > 0)) return 'Check baud rates.';
    if (data.gps !== '' && (!gps.includes(data.gps) || ports.includes(data.gps))) return 'Check the GPS port.';
    if (typeof data.file !== 'string' || !/^[\w -]+\.csv$/i.test(data.file)) return 'Use a simple CSV file name.';
    return '';
  }

  function recent(live, record, show) {
    if (!record || !live?.rows) return [];
    const latest = new Map();
    for (const row of live.rows) {
      if (row.session_id !== record || (show === 'wifi' && row.kind !== 'wifi') ||
          (show === 'ble' && !['ble', 'bt'].includes(row.kind))) continue;
      const key = row.kind + '/' + (row.address ?? row.seq);
      const old = latest.get(key);
      if (!old || row.heard_at >= old.heard_at) latest.set(key, row);
    }
    return [...latest.values()].sort((a, b) => b.heard_at - a.heard_at || a.seq - b.seq).slice(0, 30);
  }

  function add(parent, tag, text = '', style = '') {
    const node = parent.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function field(parent, label, value, options) {
    const wrap = add(parent, 'label', label);
    const input = add(wrap, options ? 'select' : 'input');
    input.setAttribute('aria-label', label);
    if (options) {
      for (const [key, text] of Object.entries(options)) add(input, 'option', text).value = key;
    }
    input.value = value;
    return input;
  }

  function table(parent, label, headings, rows, numeric) {
    const grid = add(parent, 'table');
    grid.setAttribute('aria-label', label);
    const head = add(add(grid, 'thead'), 'tr');
    const style = i => numeric.includes(i) ? 'ws-number' : '';
    headings.forEach((name, i) => add(head, 'th', name, style(i)).scope = 'col');
    const body = add(grid, 'tbody');
    for (const row of rows) {
      const tr = add(body, 'tr');
      row.forEach((value, i) => {
        const cell = add(tr, 'td', count(value), style(i));
        cell.dataset.label = headings[i];
        if (value == null || /^(Start failed|Silent|Unplaced|Unknown)/.test(value)) cell.classList.add('ws-warning');
      });
    }
  }

  function mount(host, context) {
    const { documentId, simulate, emit, requestStop } = context;
    const doc = host.ownerDocument;
    const page = add(host, 'section', '', 'ws-drive');
    page.setAttribute('aria-label', 'Drive session');
    const notice = add(page, 'p', '', 'ws-warning');
    notice.setAttribute('role', 'status');
    const body = add(page, 'div', '', 'drive-body');
    const controls = new Map();
    const history = new Map();
    let current = { ...context, revision: -1 };
    let pending, dialog, fixture, previousFix, submitted, draft, destroyed = false;
    let show = 'all', mode = 'start', startKey, stopKey;

    function cancel() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
    }
    doc.addEventListener('cancelConfirmation', cancel);
    doc.addEventListener('deviceChanged', cancel);
    page.addEventListener('input', cancel);

    function sync() {
      for (const control of controls.values()) {
        const { item, button, blocked, navigate } = control;
        const reason = current.registry.reason(item.id, current) || blocked() ||
          (navigate ? !emit && 'Navigation unavailable.' :
            item.id !== 'drive.browse' && !simulate ? 'Fixture simulator unavailable.' :
              pending && item.dangerClass[0] !== 'STOP' ? 'Waiting for a fixture reply.' : '');
        button.disabled = !!reason;
        button.title = reason || '';
        button.setAttribute('aria-description', button.title);
        if (control.run) {
          control.run.disabled = button.disabled;
          control.run.title = button.title;
          control.run.setAttribute('aria-description', button.title);
          control.error.textContent = reason || (control.custom ? 'Custom request. Review the command before starting.' : '');
        }
      }
    }

    function command(parent, key, request = () => ({}), consequence = '', blocked = () => '', navigate) {
      const id = 'drive.' + key;
      const item = current.registry.commands.find(c => c.id === id);
      if (!item?.roles.includes(current.role) || !item.hosts.includes(current.host)) return;
      const review = item.confirmation === 'required';
      const label = join(item.label, review && item.dangerClass.join(' · '));
      const button = add(parent, 'button', label, review ? 'ws-danger' : '');
      button.onclick = () => invoke(id);
      controls.set(id, { item, button, request, consequence, blocked, navigate, key });
      return button;
    }

    function invoke(id) {
      const control = controls.get(id);
      if (!control || destroyed || dialog) return;
      sync();
      const { item, button, request, consequence, navigate, key } = control;
      if (button.disabled) return;
      const { registry, revision } = current;
      const event = Object.freeze({ id, documentId, revision, registryRevision: registry.revision,
        request: Object.freeze(request()) });
      if (registry.resolve(event, current).handler !== id) return;
      if (navigate) return emit({ type: 'navigate', ...navigate, documentId, revision });
      if (item.confirmation === 'none' && key !== 'browse') return submit(event, control);

      const review = dialog = add(page, 'dialog');
      const title = key === 'discard' ? 'Discard drive' : key === 'browse' ? 'Save WiGLE CSV' : item.label;
      review.setAttribute('aria-label', title);
      add(review, 'button', 'STOP ALL', 'emergency').onclick = () => {
        cancel();
        if (requestStop) requestStop();
        else doc.getElementById('stop-all')?.click();
      };
      add(review, 'h2', join(title, item.dangerClass.join(' · ')));
      add(review, 'p', join('Synthetic fixture', 'Revision ' + revision, consequence));
      const output = key === 'browse' ? field(review, 'CSV path', draft.file) : null;
      if (output) output.oninput = e => e.stopPropagation();
      else add(review, 'code', event.request.literal || JSON.stringify(event.request));
      const actions = add(review, 'div', '', 'drive-line');
      const back = add(actions, 'button', 'Cancel');
      back.onclick = cancel;
      review.oncancel = e => { e.preventDefault(); cancel(); };
      add(actions, 'button', output ? 'Select' : button.textContent, output ? '' : 'ws-danger').onclick = () => {
        if (dialog !== review) return;
        if (output) {
          draft.file = output.value;
          cancel();
          render(fixture);
          controls.get(id).button.focus();
          return;
        }
        cancel();
        sync();
        if (!button.disabled && JSON.stringify(request()) === JSON.stringify(event.request) &&
            current.registry.resolve(event, current) === item) submit(event, control);
      };
      review.showModal();
      back.focus();
    }

    async function submit(event, control) {
      pending = event;
      sync();
      const label = control.button.textContent;
      notice.textContent = join(label, 'Waiting for fixture reply');
      try {
        const reply = await simulate(event);
        if (pending !== event) return;
        if (reply?.ok !== true || reply.fixture?.synthetic !== true || !reply.fixture.drive) {
          notice.textContent = join(label, reply?.ok === false ? 'Fixture request failed.' : 'Result unknown.');
          return;
        }
        if (event.request.literal) {
          history.set(control.key, event.request.literal);
          submitted = { record: reply.fixture.drive.session?.id, line: event.request.literal, label };
        }
        render(reply.fixture);
        notice.textContent = join('Synthetic fixture', label, reply.message);
      } catch {
        if (pending === event) notice.textContent = join(label, 'Result unknown. Check the fixture.');
      } finally {
        if (pending === event) {
          pending = null;
          sync();
          const next = { pause: 'resume', resume: 'pause' }[control.key] || stopKey || startKey;
          (controls.get(event.id) || controls.get('drive.' + next))?.button.focus();
        }
      }
    }

    function setup(parent, local, boards) {
      const serial = mode !== 'start';
      const { gps_ports = [], preflight } = fixture;
      const form = add(parent, 'div', '', 'drive-form');
      const top = add(form, 'div', '', 'drive-line');
      if (local) {
        const select = field(top, 'Recording mode', mode, modes);
        select.onchange = () => {
          mode = select.value;
          draft = null;
          render(fixture);
          body.querySelector('select').focus();
        };
      }
      const data = draft || { name: '', sources: [], ports: [], file: 'survey.csv',
        baud: 115200, gps: '', gps_baud: 9600 };
      const fields = {};
      const sourceBoxes = new Map(), boardBoxes = new Map();
      function check(parent, label, checked, blocked) {
        const wrap = add(parent, 'label');
        const box = add(wrap, 'input');
        box.type = 'checkbox';
        box.checked = checked && !blocked;
        box.disabled = !!blocked;
        add(wrap, 'span', join(label, blocked));
        return box;
      }
      if (!serial) {
        fields.name = field(top, 'Session name', data.name);
        fields.name.maxLength = 64;
        const row = add(form, 'div', '', 'drive-line');
        for (const [key, label] of Object.entries(sources)) {
          sourceBoxes.set(key, check(row, label, data.sources.includes(key),
            key === 'boards' && !local && 'Local only'));
        }
        add(form, 'p', 'Active scans send probe requests from this computer or scanner nodes.', 'ws-warning');
      } else {
        command(top, 'refresh');
        add(form, 'h3', 'Serial ports');
      }
      const pick = add(form, 'div', '', 'drive-line');
      if (mode === 'single') {
        const options = Object.fromEntries(boards.filter(b => !b.blocked).map(b => [b.port, b.port]));
        fields.board = field(pick, 'ESP32 (Marauder)', data.ports[0] || '', { '': 'Select board', ...options });
      } else {
        for (const { port, blocked } of boards) {
          boardBoxes.set(port, check(pick, port, data.ports.includes(port), blocked));
        }
      }
      if (!boards.length) add(pick, 'span', 'No connected boards. Check Inputs.', 'ws-warning');
      if (serial) {
        fields.baud = field(pick, 'Dev baud', data.baud);
        fields.gps = field(pick, 'GPS (NMEA)', data.gps,
          { '': 'None', ...Object.fromEntries(gps_ports.map(p => [p, p])) });
        fields.gps_baud = field(pick, 'GPS baud', data.gps_baud);
        add(form, 'h3', 'Output (WiGLE CSV)');
        const out = add(form, 'div', '', 'drive-line');
        fields.file = field(out, 'Output CSV', data.file);
        command(out, 'browse', undefined, 'Choose a fixture CSV name.');
        add(out, 'span', 'Only observations with a fix can appear in the CSV.', 'ws-secondary');
      }
      const bar = add(parent, 'div', '', 'drive-line');
      const line = add(bar, 'textarea', '', 'ws-data');
      line.rows = 2;
      line.setAttribute('aria-label', 'Command');
      const copy = add(bar, 'button', 'Copy');
      copy.onclick = async () => {
        try {
          await doc.defaultView.navigator.clipboard.writeText(line.value);
          notice.textContent = 'Command copied.';
        } catch {
          line.select();
          notice.textContent = 'Use Ctrl+C to copy the selected command.';
        }
      };
      const last = add(bar, 'button', 'History');
      last.disabled = !history.has(mode);
      last.title = last.disabled ? 'No submitted request in this mode.' : 'Reload the last submitted request.';
      last.setAttribute('aria-description', last.title);
      const start = command(bar, mode, () => ({ literal: line.value }),
        serial ? 'Log passive beacon metadata and GPS positions to a fixture CSV.' :
          'Start the selected inputs and record their observations. Active scans can transmit probes.',
        () => validate(line.value, mode, boards, gps_ports, preflight));
      if (!start) return;
      startKey = mode;
      const action = controls.get('drive.' + mode);
      const run = add(bar, 'button', join('Run', ...action.item.dangerClass), 'ws-danger');
      run.onclick = start.onclick;
      action.run = run;
      const error = add(parent, 'p', '', 'ws-warning');
      error.setAttribute('role', 'status');
      action.error = error;
      const checked = boxes => [...boxes].filter(([, box]) => box.checked).map(([key]) => key);
      function refresh() {
        pick.hidden = !serial && !sourceBoxes.get('boards').checked;
        const ports = fields.board ? (fields.board.value ? [fields.board.value] : []) :
          pick.hidden ? [] : checked(boardBoxes);
        draft = serial ? { ports, baud: Number(fields.baud.value), gps: fields.gps.value,
          gps_baud: Number(fields.gps_baud.value), file: fields.file.value } :
          { name: fields.name.value.trim(), sources: checked(sourceBoxes), ports };
        line.value = JSON.stringify(draft);
        action.custom = false;
        sync();
      }
      function edit() {
        action.custom = true;
        sync();
      }
      last.onclick = () => { line.value = history.get(mode); edit(); line.focus(); };
      line.oninput = edit;
      form.oninput = refresh;
      refresh();
      for (const input of form.querySelectorAll('input, select')) {
        if (!current.capabilities.fixture) input.disabled = true;
      }
    }

    function results(parent, drive, local) {
      const { session, counts = {}, position, boards = [], warnings = [] } = drive;
      const status = add(parent, 'section', '', 'drive-results');
      const line = add(status, 'div', '', 'drive-line drive-heading');
      add(line, 'h3', 'Live status');
      add(line, 'strong', join('Fix', gpsText(position, previousFix)),
        position?.usable ? 'ws-valid' : 'ws-warning').setAttribute('role', 'status');
      add(line, 'span', 'Total APs ' + count(drive.total_aps));
      if (position?.usable === false && drive.active && drive.state !== 'paused') {
        add(status, 'p', 'New observations stay unplaced until GPS recovers.', 'ws-warning');
      }
      for (const warning of warnings) add(status, 'p', warning.text, 'ws-warning');
      const stats = add(status, 'dl');
      for (const [key, label] of Object.entries(counters)) {
        const pair = add(stats, 'div');
        add(pair, 'dt', label);
        const warning = counts[key] == null || (['dropped', 'unplaced'].includes(key) && counts[key] > 0);
        add(pair, 'dd', count(counts[key]), warning ? 'ws-warning' : '');
      }
      if (local && boards.length) {
        add(status, 'h3', 'Board status');
        table(status, 'Board status', ['Board', 'Result', 'Wi-Fi', 'BLE', 'Classic BT', 'First sightings', 'APs logged'],
          boards.map(b => [b.port, result(b), b.wifi, b.ble, b.bt, b.firsts, b.aps]), [2, 3, 4, 5, 6]);
      }
      if (!session?.id) return;
      const feed = add(parent, 'section');
      const header = add(feed, 'div', '', 'drive-line drive-heading');
      add(header, 'h3', 'Recent observations');
      const filter = field(header, 'Show', show, { all: 'All', wifi: 'Wi-Fi', ble: 'Bluetooth' });
      const entries = add(feed, 'div');
      function display() {
        show = filter.value;
        entries.replaceChildren();
        const rows = recent(fixture.live, session.id, show);
        if (fixture.live?.dropped) add(entries, 'p', 'Live list missed ' + fixture.live.dropped + ' observations.', 'ws-warning');
        if (!rows.length) {
          add(entries, 'p', show === 'all' ? 'No observations yet.' : 'No matches. Choose All.');
          return;
        }
        table(entries, 'Recent observations', ['Band', 'Name', 'Security', 'Channel', 'Signal', 'Location'],
          rows.map(r => [r.band ? r.band + ' GHz' : counters[r.kind], r.name || r.address, r.auth, r.channel,
            r.rssi == null ? null : (r.rssi_estimated ? '~' : '') + r.rssi + ' dBm',
            r.placed === true ? 'Placed' : r.placed === false ? 'Unplaced' : null]), [3, 4]);
      }
      filter.onchange = display;
      display();
      if (!local) return;
      const log = add(parent, 'section');
      add(log, 'h3', 'Survey log');
      if (submitted?.record === session.id) add(log, 'code', join(submitted.label, submitted.line));
      for (const entry of drive.log || []) add(log, 'div', entry, 'ws-data');
      if (!drive.log?.length) add(log, 'p', 'No log entries.', 'ws-secondary');
      const parts = session.parts || [];
      if (drive.active) return;
      const kept = session.state === 'stopped';
      const outcome = kept ? 'Kept' : session.state === 'discarded' ? 'Discarded' : 'Storage uncertain';
      add(log, 'strong', outcome + ' parts (' + parts.length + ')');
      for (const part of parts) {
        add(log, 'div', join(part.filename, session.state === 'discarded' ? 'discarded' : part.state,
          count(part.rows) + ' rows', count(part.bytes) + ' bytes'));
      }
      const files = parts.filter(p => kept && p.state === 'complete' && p.rows > 0 && /\.csv$/i.test(p.filename));
      const share = add(log, 'div', '', 'drive-line');
      const file = field(share, 'Saved CSV', files[0]?.filename || '', files.length ?
        Object.fromEntries(files.map(p => [p.filename, p.filename])) : { '': 'No complete CSV' });
      const provider = field(share, 'Upload provider', 'wigle', { wigle: 'WiGLE', wdgwars: 'WDG Wars' });
      command(share, 'upload', () => ({ record: session.id, file: file.value, provider: provider.value }),
        'Sharing would disclose recorded networks and locations to the selected provider. This fixture sends nothing.',
        () => !file.value && 'Choose a saved CSV.');
    }

    function render(next) {
      controls.clear();
      body.replaceChildren();
      startKey = stopKey = null;
      const { host, registry, role, connected, status, denied } = current;
      const inputs = registry?.commands.find(c => c.id === 'drive.inputs');
      const allowed = inputs?.roles.includes(role) && inputs.hosts.includes(host);
      if (!allowed || denied || status === 'denied' || next?.synthetic !== true ||
          !next.drive || ['loading', 'failed'].includes(status)) {
        fixture = draft = submitted = null;
        history.clear();
        notice.textContent = denied || status === 'denied' || (inputs && !allowed) ? 'Access denied. Sign in again.' :
          !inputs ? 'Drive controls are not connected in this build.' :
          status === 'loading' ? 'Loading Drive.' : status === 'failed' ? 'Drive failed. Reload the fixture.' :
            'Drive unavailable. Load a synthetic fixture.';
        return;
      }
      const { drive } = next;
      const { session, active, state } = drive;
      const record = session?.id;
      if (fixture !== next) {
        previousFix = record && record === fixture?.drive.session?.id ? fixture.drive.position?.usable : undefined;
      }
      const stale = connected === false || status === 'stale';
      const local = role === 'operator' && next.hostradio?.local === true &&
        current.grants?.local !== false && drive.can_select_boards !== false;
      current = { ...current, context: 'drive', capabilities: { fixture: !stale, local } };
      const boards = local ? choices(next) : [];
      if (!local) {
        mode = 'start';
        draft = submitted = null;
        history.clear();
      } else if (draft && fixture) {
        const before = choices(fixture);
        draft.ports = draft.ports.filter(port => boards.some(b => b.port === port && !b.blocked &&
          before.some(old => old.port === port && old.id === b.id)));
      }
      fixture = next;
      const title = add(body, 'div', '', 'drive-line');
      add(title, 'h2', 'Drive session');
      add(title, 'span', join('Synthetic fixture', 'No device or file activity',
        role === 'viewer' && 'Read only', stale && 'Stale snapshot. Reconnect to refresh.'), 'ws-warning');
      command(title, 'inputs', undefined, '', undefined, { page: 'drive', pane: 'inputs' });
      command(title, 'map', () => ({ record }), '', () => !record && 'Choose a recording.',
        { page: 'map', record, split: true });
      add(body, 'p', 'Lawful, owner-authorized use only. Passive recording logs broadcast Wi-Fi beacon metadata ' +
        'and GPS positions. It does not deauthenticate devices or capture traffic.', 'ws-secondary');
      const bar = add(body, 'div', '', 'drive-line drive-heading');
      const label = active === false && !session ? 'Drive idle' : states[state] || 'State unknown';
      add(bar, 'strong', join(label, session?.name, record)).setAttribute('role', 'status');
      if (active && record && state !== 'stopping' && role === 'operator') {
        const target = () => ({ record });
        const paused = state === 'paused';
        if (paused || ['running', 'waiting'].includes(state)) {
          command(bar, paused ? 'resume' : 'pause', target,
            paused ? 'Resume the selected inputs. Active scans may transmit probes.' :
              'Pause recording and keep the observations already collected.');
        }
        stopKey = stopAction[session.mode] || 'save';
        command(bar, stopKey, target);
        command(bar, 'discard', () => ({ record, confirm_discard: true }),
          'Discard this recording and all its local parts. This fixture removes no files.');
      } else if (active === false && role === 'operator') {
        setup(body, local, boards);
      }
      results(body, drive, local);
      sync();
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      cancel();
      pending = null;
      notice.textContent = '';
      current = { ...current, ...next, grants: next.capabilities ?? current.grants };
      render(next.fixture);
    }

    page.addEventListener('keydown', event => {
      if (dialog || event.defaultPrevented || event.altKey || event.metaKey) return;
      const key = event.key === 'F5' && !event.ctrlKey ? (event.shiftKey ? stopKey : startKey) :
        event.key === 'Enter' && event.ctrlKey && !event.shiftKey ? startKey : null;
      if (!key || controls.get('drive.' + key)?.button.disabled !== false) return;
      event.preventDefault();
      if (!event.repeat) invoke('drive.' + key);
    });
    update(context);
    return { update, invoke, cancelConfirmation: cancel, destroy() {
      destroyed = true;
      pending = null;
      cancel();
      doc.removeEventListener('cancelConfirmation', cancel);
      doc.removeEventListener('deviceChanged', cancel);
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, gpsText, result, choices, validate, recent });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCDrive = api;
})(globalThis);
