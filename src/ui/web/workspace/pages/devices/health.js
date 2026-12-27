(function (root) {
  'use strict';

  const destinations = Object.freeze({
    files: '/work/capture/library', drive: '/work/capture/drive',
    hardware: '/work/capture/drive?pane=inputs', decoders: '/work/capture/decoders',
    spectrum: '/work/scan/spectrum', receiver: '/work/devices/receivers',
    updates: '/work/settings/updates', os: '/work/devices/os-images',
  });
  const labels = {
    refresh: 'Refresh', files: 'Review drive files', drive: 'Check drive status', decoders: 'Active decoders',
    spectrum: 'Spectrum sweep', receiver: 'Receiver check', updates: 'Update notice', os: 'Check OS status',
    hardware: 'View Drive hardware', home: 'Return to Home', dismiss: 'Dismiss', recovery: 'Open recovery',
  };
  const fields = [
    ['port', 'Port'], ['firmware', 'Firmware'], ['link', 'Link'], ['readiness', 'Readiness'],
    ['uptime', 'Uptime', 's'], ['signal', 'Signal', 'dBm'], ['seen', 'Last Seen'],
  ].map(([key, label, suffix]) => ({
    id: 'device.' + key, label, type: suffix ? 'number' : 'string', unit: suffix ?? null,
    nullable: key !== 'port', cardinality: 'one', pinned: key === 'port',
  }));
  const text = value => typeof value === 'string' && value.trim() ? value.trim() : null;
  const amount = value => Number.isFinite(value) && value >= 0;
  const join = parts => parts.filter(Boolean).join(' · ');

  function row(device) {
    return {
      'device.port': device.port,
      'device.firmware': text(device.firmware) || text(device.firmware_version),
      'device.link': device.connected === true ? 'Connected' :
        device.connected === false ? 'Disconnected' : null,
      'device.readiness': text(device.readiness?.label),
      'device.uptime': amount(device.uptime) ? device.uptime : null,
      'device.signal': Number.isFinite(device.signal_strength) ? device.signal_strength : null,
      'device.seen': text(device.last_seen),
    };
  }

  function gps(fix) {
    const age = amount(fix?.age_s) ? fix.age_s + ' s old' : null;
    if (fix?.stale) return join(['Stale fix', age]);
    if (fix?.has_fix === false) return 'No Fix';
    if (fix?.has_fix !== true) return 'Unknown';
    const sure = fix.sure === true && age;
    return join([sure ? 'Fix acquired' : 'Uncertain fix', text(fix.port), age, !sure && text(fix.why)]);
  }

  function metrics(system) {
    function reading(label, percent, used, total, suffix) {
      const stale = label === 'CPU' && system.cpu_stale;
      const known = !stale && amount(percent) && percent <= 100;
      const value = stale ? 'Stale' : known ? percent + '%' : 'Unknown';
      const risk = known && label === 'Battery' ? 100 - percent : percent;
      const tone = !known ? 'ws-warning' : risk >= 85 ? 'ws-danger' : risk >= 60 ? 'ws-warning' : '';
      let detail = '';
      if (suffix && (amount(used) || amount(total))) {
        detail = (amount(used) ? used : 'Unknown') + ' / ' + (amount(total) ? total : 'Unknown') + ' ' + suffix;
      } else if (label === 'Battery') {
        detail = !known ? 'No reading' : risk >= 60 ? 'Low battery' : 'Charge remaining';
      } else if (label === 'CPU' && known) detail = percent.toFixed(1) + '% in use';
      return { label, value, detail, tone };
    }
    return [
      reading('CPU', system.cpu_percent),
      reading('RAM', system.memory_percent, system.memory_used_mb, system.memory_total_mb, 'MB'),
      reading('Disk', system.disk_percent, system.disk_used_gb, system.disk_total_gb, 'GB'),
      reading('Battery', system.battery_percent),
    ];
  }

  const openStates = ['waiting', 'running', 'stopping'];
  function recovery(rows, live) {
    const states = [...openStates, 'stopped', 'incomplete', 'discarded'];
    if (!Array.isArray(rows) || !rows.every(r => states.includes(r?.state))) {
      return { available: false, ids: [], summary: 'Saved drive history unavailable. Try Refresh.' };
    }
    const recent = rows.slice(0, 20);
    const open = recent.some(r => openStates.includes(r.state));
    const active = live?.active === true ? text(live.session?.id) : null;
    const pending = open && live?.active !== false && !active;
    const ids = recent.filter(r => ['live', 'recovered'].includes(r.origin) && text(r.id) &&
      r.id !== active && (r.state === 'incomplete' || (!pending && openStates.includes(r.state))))
      .map(r => r.id);
    const summary = rows.length ? join([rows.length > 20 ? 'Latest 20 drives' : 'Saved drives',
      recent.filter(r => r.origin === 'recovered').length + ' recovered',
      recent.filter(r => r.state === 'incomplete').length + ' incomplete']) : 'No saved drives.';
    return { available: true, ids, summary, pending, check: open && live?.active !== false };
  }

  function connections(devices, health, scanners, radio, host) {
    const messages = [];
    const ports = new Map();
    function note(port, report) {
      if (!text(port) || port.endsWith('(no port)')) return;
      if (!ports.has(port)) ports.set(port, new Set());
      ports.get(port).add(report);
    }
    if (!devices) messages.push('Device status unavailable.');
    else if (!devices.length) messages.push('No devices detected.');
    for (const d of devices || []) {
      note(d.port, d.connected === false ? 'Present, disconnected' :
        d.connected !== true ? 'Connection unknown' :
        d.port_state === 'gated' ? 'Waiting at prompt' :
        d.health === 'no-reply' ? 'Possible stall, no reply' : 'Connected');
      if (d.connected === true && typeof d.link?.vbus === 'boolean') {
        note(d.port, 'Last reported USB power ' + (d.link.vbus ? 'present' : 'absent'));
      }
    }
    if (!Array.isArray(health?.busy_ports) || !Array.isArray(health?.held_ports)) {
      messages.push('Board port reservations unavailable.');
    }
    if (Array.isArray(health?.busy_ports)) for (const port of health.busy_ports) note(port, 'Held by a board job');
    if (Array.isArray(health?.held_ports)) {
      for (const port of health.held_ports) note(port, 'A board tool may still hold this port');
    }
    if (scanners?.available === true && Array.isArray(scanners.links) && Array.isArray(scanners.nodes)) {
      for (const link of scanners.links) note(link?.port, 'Held by a scanner');
      if (Array.isArray(scanners.candidates)) {
        for (const item of scanners.candidates) if (item?.in_use === true) note(item.port, 'In use outside Scanners');
      }
      for (const node of scanners.nodes) {
        if (node?.link_state !== 'lost' || !amount(node.last_heard_at) || !node.last_heard_at || !text(node.id)) continue;
        const link = scanners.links.find(l => l?.node_id === node.id);
        if (link) note(link.port, 'Scanner link lost');
        else messages.push('Scanner ' + node.id + ' · link lost');
      }
    } else messages.push('Scanner links unavailable.');
    for (const [port, reports] of ports) messages.push(join([port, ...reports]));

    if (radio?.owners && typeof radio.owners === 'object' && !Array.isArray(radio.owners) &&
        Array.isArray(radio.operations)) {
      const uses = new Map();
      for (const [id, owner] of Object.entries(radio.owners)) {
        if (text(owner)) uses.set(id, 'Reserved by a radio job');
      }
      for (const op of radio.operations) {
        if (text(op?.receiver_id)) uses.set(op.receiver_id,
          op.kind === 'spectrum' ? 'Held for a spectrum sweep' :
          op.kind === 'calibrate' ? 'Held for calibration' :
          op.kind === 'check' ? 'Held for a receiver check' : 'Reserved by a radio job');
      }
      for (const [id, use] of uses) messages.push('Receiver ' + id + ' · ' + use);
    } else messages.push('Receiver reservations unavailable.');

    if (host?.wifi && host.ble && host.deepscan) {
      const services = [['Wi-Fi', host.wifi], ['Bluetooth LE', host.ble], ['Deep scan', host.deepscan]];
      messages.push(join(services.map(([name, service]) => name + (service.available === true ?
        ' available' : service.available === false ? ' unavailable' : ' unknown'))));
      if (host.health?.restoration_uncertain) messages.push('Adapter restoration unresolved. Check Host radios in Drive.');
      if (host.ble.restarts > 0) messages.push(join(['Bluetooth LE', host.ble.restarts + ' restarts',
        host.ble.running === true ? 'Running' : host.ble.running === false ? 'Stopped' : 'Unknown']));
      if (host.deepscan.requested && !host.deepscan.running) messages.push('Deep scan requested but off. Check Host radios in Drive.');
    } else messages.push('Host radio status unavailable.');
    return messages;
  }

  const updates = new Map([
    ['idle', ''], ['downloading', 'Downloading and checking the update.'],
    ['staged', 'Downloaded and checked. Installation pending.'],
    ['handed_over', 'Check the running version after restart to confirm installation.'],
    ['going_back', 'Check the running version after restart to confirm the change.'],
    ['failed', 'Installation failed. The running program was unchanged.'],
  ]);
  const tabStages = new Map([['launch', 'Workspace startup'], ['panel', 'Panel failure']]);
  const launcherStages = new Map([['startup', 'Application startup'], ['desktop', 'Desktop window'],
    ['browser', 'Browser launch'], ['shutdown', 'Shutdown']]);

  function mount(host, context) {
    const doc = host.ownerDocument;
    const { documentId } = context;
    let current = { ...context, revision: -1 };
    let generation = 0, accessoryRequest = 0, historyRequest = 0;
    let destroyed = false;
    let grid, sample;
    let lastOffer = '';
    let faults = [];
    try {
      const saved = JSON.parse(root.sessionStorage.getItem('cc.home.faults'));
      if (Array.isArray(saved)) faults = saved.slice(0, 20).filter(f => tabStages.has(f?.stage) && amount(f.at))
        .map(({ stage, at }) => ({ stage, at }));
    } catch {}

    function add(parent, tag, label, style) {
      const node = doc.createElement(tag);
      if (style) node.className = style;
      if (label) node.textContent = label;
      parent.append(node);
      return node;
    }

    const page = add(host, 'section', '', 'health');
    page.setAttribute('aria-label', 'Inventory health');
    const alert = add(page, 'div', '', 'health-line ws-warning');
    alert.setAttribute('role', 'alert');
    alert.hidden = true;
    const bar = add(page, 'div', '', 'health-bar');
    const title = add(bar, 'h2', 'Home');
    title.tabIndex = -1;
    const status = add(bar, 'span', '', 'ws-secondary');
    status.setAttribute('role', 'status');

    function reason(key) {
      const why = key === 'refresh' && current.registry.reason('health.refresh', current);
      if (why) return why;
      if (current.denied || !['viewer', 'operator'].includes(current.role)) return 'Access denied. Sign in again.';
      if (key === 'refresh' && current.connected === false) return 'Reconnect to refresh.';
      if (Object.hasOwn(destinations, key) && (!current.navigate || !current.router)) {
        return 'Navigation unavailable.';
      }
      return null;
    }

    function button(parent, key) {
      const node = add(parent, 'button');
      node.type = 'button';
      node.dataset.healthAction = key;
      node.onclick = () => invoke(key);
      return node;
    }

    function commands() {
      for (const node of page.querySelectorAll('[data-health-action]')) {
        const key = node.dataset.healthAction;
        node.textContent = labels[key];
        const why = reason(key);
        node.disabled = !!why;
        node.title = why || '';
        if (why) node.setAttribute('aria-description', why);
        else node.removeAttribute('aria-description');
      }
    }

    button(bar, 'refresh');
    const body = add(page, 'div');
    const top = add(body, 'div', '', 'health-columns');
    const panel = (parent, label, tag = 'section') => {
      const section = add(parent, tag, '', 'health-section');
      add(section, tag === 'details' ? 'summary' : 'h3', label);
      return section;
    };
    const startup = panel(top, 'Startup recovery', 'details');
    const summary = startup.firstChild;
    const recoveryText = add(startup, 'div', '', 'health-line');
    recoveryText.setAttribute('role', 'status');
    const recoveryButtons = add(startup, 'div', '', 'health-line');
    button(recoveryButtons, 'files');
    button(recoveryButtons, 'dismiss');
    const work = panel(top, 'Active work');
    const jobs = add(work, 'div', '', 'health-line');
    jobs.setAttribute('role', 'status');
    const system = panel(body, 'System Health');
    const readings = add(system, 'div', '', 'health-readings');
    const boards = panel(body, 'Device Health');
    const hint = add(boards, 'p', '', 'health-line ws-secondary');
    const table = add(boards, 'div', '', 'health-grid');
    const detail = add(boards, 'p', '', 'health-line');
    const accessories = panel(body, 'Accessories and connections', 'details');
    const lines = add(accessories, 'div', '', 'health-lines');
    lines.setAttribute('role', 'status');
    button(add(accessories, 'div', '', 'health-line'), 'hardware');
    const history = panel(body, 'Fault history', 'details');
    const columns = add(history, 'div', '', 'health-columns');
    const tab = add(panel(columns, 'This tab'), 'div', '', 'health-line');
    const launcher = add(panel(columns, 'Launcher'), 'div', '', 'health-line');
    launcher.setAttribute('role', 'status');

    function showFaults(target, list, stages) {
      target.replaceChildren();
      if (!Array.isArray(list) || !list.every(f => stages.has(f?.stage) && amount(f.at) &&
          f.at > 0 && Number.isFinite(new Date(f.at * 1000).getTime()))) {
        target.textContent = 'History unavailable. Try Refresh.';
        return;
      }
      if (!list.length) target.textContent = 'No faults recorded.';
      for (const f of list.slice(0, 20)) {
        add(target, 'p', join([new Date(f.at * 1000).toLocaleString(), stages.get(f.stage)]));
      }
      if (list.length >= 20) add(target, 'p', target === tab ? 'First 20 faults in this tab.' : 'Latest 20 faults.');
    }

    function panelFailed() {
      if (destroyed || current.denied || !alert.hidden) return;
      if (faults.length < 20) {
        faults.unshift({ stage: doc.readyState === 'loading' ? 'launch' : 'panel', at: Date.now() / 1000 });
        try { root.sessionStorage.setItem('cc.home.faults', JSON.stringify(faults)); } catch {}
      }
      showFaults(tab, faults, tabStages);
      alert.textContent = 'A workspace panel failed.';
      button(alert, 'home');
      alert.hidden = false;
      commands();
      alert.scrollIntoView({ block: 'nearest' });
    }

    function stop(message) {
      generation++;
      sample = null;
      grid?.destroy();
      grid = null;
      for (const node of [alert, recoveryText, jobs, readings, hint, detail, lines, tab, launcher]) {
        node.replaceChildren();
      }
      alert.hidden = body.hidden = true;
      summary.textContent = 'Startup recovery';
      lastOffer = '';
      status.textContent = message;
      commands();
    }

    function denied() {
      current = { ...current, denied: true };
      stop('Access denied. Sign in again.');
    }

    async function read(url, ticket) {
      try {
        const result = await current.get(url);
        if (result?.status !== 'denied' && ![401, 403].includes(result?.status)) return result;
        if (ticket === generation) denied();
      } catch (error) {
        if (ticket === generation && [401, 403].includes(error?.status)) denied();
      }
      return null;
    }

    async function loadAccessories() {
      const request = ++accessoryRequest;
      if (!accessories.open || !sample || current.connected === false) return;
      const ticket = generation;
      lines.textContent = 'Checking accessories…';
      const [scanners, host] = await Promise.all([
        read('/api/scanners/state', ticket), read('/api/hostradio/state?brief=1', ticket),
      ]);
      if (ticket !== generation || request !== accessoryRequest || !accessories.open) return;
      lines.replaceChildren();
      for (const message of connections(sample.devices, sample.ports, scanners, sample.radio, host)) {
        add(lines, 'p', message);
      }
    }

    async function loadHistory() {
      const request = ++historyRequest;
      if (!history.open || !sample || current.connected === false) return;
      const ticket = generation;
      launcher.textContent = 'Checking launcher history…';
      const data = await read('/api/logs', ticket);
      if (ticket === generation && request === historyRequest && history.open) {
        showFaults(launcher, data?.launcher_faults, launcherStages);
      }
    }
    accessories.ontoggle = loadAccessories;
    history.ontoggle = loadHistory;

    function showSystem(data) {
      readings.replaceChildren();
      for (const metric of metrics(data || {})) {
        const box = add(readings, 'div', '', 'health-metric');
        add(box, 'span', metric.label);
        add(box, 'strong', metric.value, 'ws-number ws-data ' + metric.tone);
        add(box, 'span', metric.detail, 'ws-secondary ws-status');
      }
      const location = add(readings, 'div', '', 'health-metric');
      add(location, 'span', 'GPS');
      const fix = data?.gps;
      add(location, 'span', gps(fix), fix?.has_fix && !fix.stale && fix.sure === true && amount(fix.age_s)
        ? 'ws-valid' : 'ws-warning');
    }

    function showWork(drives, radio, install) {
      const { ids, pending, available, check } = drives;
      const interrupted = ids.length ? ids.length + ' interrupted' : '';
      summary.textContent = join(['Startup recovery', interrupted, pending && 'Status pending']);
      recoveryText.textContent = drives.summary;
      if (pending) add(recoveryText, 'p', 'Live drive status pending. Check Drive before resuming.', 'ws-warning');
      if (ids.length) add(recoveryText, 'p', 'Interrupted drives · ' + ids.join(', ') +
        '. Review these IDs in the session library before choosing Resume.', 'ws-warning');
      const offer = JSON.stringify([ids, pending, available]);
      if (offer !== lastOffer) startup.open = true;
      lastOffer = offer;

      jobs.replaceChildren();
      const ops = Array.isArray(radio?.operations) ? radio.operations : [];
      const known = radio?.available === true && Number.isSafeInteger(radio.active) && radio.active >= 0;
      const missing = [];
      if (!available || pending) missing.push('Drive');
      if (!known || !Array.isArray(radio?.operations)) missing.push('Radio');
      if (!updates.has(install?.phase)) missing.push('Updates');
      const notice = join([text(install?.not_applied) ||
        (text(install?.last_update_not_applied) && 'The previous update failed to apply.'), updates.get(install?.phase)]);
      function action(key, description) {
        const item = add(jobs, 'div', '', 'health-job');
        button(item, key);
        if (description) add(item, 'span', description);
      }
      if (check) action('drive');
      if (known && radio.active) action('decoders', String(radio.active));
      if (ops.some(op => op?.kind === 'spectrum')) action('spectrum');
      if (ops.some(op => ['calibrate', 'check'].includes(op?.kind))) action('receiver');
      if (notice) action('updates', notice);
      if (current.osPhase && current.osPhase !== 'idle') {
        action('os', current.osPhase === 'ready' ? 'Review OS image' :
          current.osPhase === 'paused' ? 'Status pending' : 'OS work in progress');
      }
      if (missing.length) {
        add(jobs, 'p', 'Some jobs could not be checked. Unavailable · ' + missing.join(', '), 'ws-warning');
        button(jobs, 'recovery');
      } else if (!jobs.childElementCount) jobs.textContent = 'No active jobs reported.';
    }

    async function showDevices(devices, ticket) {
      if (!devices) {
        hint.textContent = 'Device health unavailable. Try Refresh.';
        return;
      }
      if (!devices.length || devices.every(d => d.connected === false)) {
        hint.textContent = 'No connected devices. Connect a board in Inventory to see its health.';
      } else hint.textContent = '';
      if (!devices.length) {
        current.emit({ type: 'status', documentId, revision: current.revision, status: 'noDevice',
          matched: 0, total: 0, selected: 0, hidden: 0, actionable: false });
        return;
      }
      const index = new Map(devices.map(d => [d.port, d]));
      if (index.size !== devices.length) {
        hint.textContent = 'Device ports are ambiguous. Try Refresh.';
        return;
      }
      const tableRef = current.tableRef || 'health';
      const { post, emit, revision } = current;
      async function query(url, request) {
        const { expression, schemaVersion, limit } = request;
        const sort = request.sort.map(({ id, direction }) => ({ field: id, direction }));
        // The grid can seek by offset. The query service only accepts continuation cursors.
        let skip = typeof request.cursor === 'number' ? request.cursor : 0;
        let cursor = typeof request.cursor === 'string' ? request.cursor : null;
        while (ticket === generation) {
          const count = skip ? Math.min(skip, limit) : limit;
          let result;
          try {
            result = await post(url, { tableRef, schemaVersion, expression, sort, cursor, limit: count, revision });
          } catch (error) {
            if (![401, 403].includes(error?.status)) throw error;
            return { status: 'denied' };
          }
          if (result.status || !result.valid || result.revision !== revision) return result;
          if (result.total !== index.size || result.page.some(item => {
            const d = index.get(item['device.port']);
            if (!d) return true;
            const expected = row(d);
            return fields.some(f => (item[f.id] ?? null) !== expected[f.id]);
          })) return { status: 'stale' };
          if (!skip) return result;
          if (!result.nextCursor || !result.page.length || result.page.length > count) break;
          cursor = result.nextCursor;
          skip -= result.page.length;
        }
        return { status: 'stale' };
      }
      table.hidden = false;
      grid = root.CCGrid.mount(table, {
        documentId, revision, label: 'Device Health', table: tableRef, rowKey: 'device.port',
        fields, schemaVersion: 1, density: current.density, expression: current.expression,
        sort: [{ id: 'device.port', direction: 'asc' }], post: query,
        emit(event) {
          if (ticket !== generation) return;
          if (event.status === 'denied') return denied();
          if (event.type === 'select') {
            const selected = !event.hidden && event.keys.length === 1 && index.get(event.keys[0]);
            detail.textContent = selected ? join([selected.port, text(selected.readiness?.label),
              text(selected.readiness?.summary) || 'Readiness unavailable']) : '';
          }
          if (event.type === 'status' && (!event.actionable || event.hidden)) detail.textContent = '';
          emit(event);
        },
      });
      await grid.ready;
    }

    async function refresh() {
      const ticket = ++generation;
      const get = url => read(url, ticket);
      sample = null;
      grid?.destroy();
      grid = null;
      table.hidden = true;
      body.hidden = false;
      body.inert = false;
      summary.textContent = 'Startup recovery';
      recoveryText.textContent = 'Checking saved drives…';
      jobs.textContent = 'Checking jobs…';
      hint.textContent = 'Checking devices…';
      readings.textContent = 'Checking system health…';
      detail.textContent = lines.textContent = launcher.textContent = '';
      status.textContent = 'Checking health…';
      showFaults(tab, faults, tabStages);
      commands();
      const [system, inventory, ports, saved, radio, install] = await Promise.all([
        get('/api/system-health'), get('/api/devices'), get('/api/health'),
        get('/api/drive/sessions?cursor=0&limit=21'), get('/api/sdr/state'), get('/api/updates/install'),
      ]);
      if (ticket !== generation) return;
      const rows = saved?.rows;
      const live = Array.isArray(rows) && rows.slice(0, 20).some(r => openStates.includes(r?.state))
        ? await get('/api/drive/state') : null;
      if (ticket !== generation) return;
      const devices = Array.isArray(inventory) && inventory.every(d => text(d?.port)) ? inventory : null;
      sample = { devices, ports, radio };
      showSystem(system);
      showWork(recovery(rows, live), radio, install);
      const incomplete = !system || !devices || !Array.isArray(ports?.held_ports) || !Array.isArray(ports?.busy_ports);
      status.textContent = incomplete ? 'Some health readings unavailable. Try Refresh.' : 'Home ready';
      commands();
      await Promise.all([showDevices(devices, ticket), loadAccessories(), loadHistory()]);
    }

    async function invoke(key) {
      if (destroyed || reason(key)) return;
      const revision = current.revision;
      if (key === 'refresh') {
        const event = { id: 'health.refresh', documentId, revision,
          registryRevision: current.registry.revision, request: {} };
        if (current.registry.resolve(event, current).handler !== event.id) throw Error('Unexpected health handler');
        return refresh();
      }
      if (key === 'home') {
        alert.hidden = true;
        title.focus();
      } else if (key === 'dismiss' || key === 'recovery') {
        startup.open = key === 'recovery';
        summary.focus();
      } else if (Object.hasOwn(destinations, key)) {
        try {
          const target = current.router.resolve(destinations[key]);
          await current.navigate(target.href, target);
        } catch {
          if (revision === current.revision && !destroyed && !current.denied) {
            status.textContent = 'Destination unavailable. Check your access and try again.';
          }
        }
      }
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      const roleChanged = next.role && next.role !== current.role;
      current = { ...current, ...next, context: 'document' };
      if (current.denied) return denied();
      const unavailable = current.registry.reason('health.refresh', current);
      if (unavailable) return stop(unavailable);
      if (current.connected === false) {
        if (!sample || roleChanged) return stop('Offline. Reconnect to read health.');
        generation++;
        body.inert = true;
        status.textContent = 'Stale snapshot. Reconnect to refresh.';
        commands();
        return;
      }
      return refresh();
    }

    root.addEventListener('error', panelFailed);
    root.addEventListener('unhandledrejection', panelFailed);
    return {
      ready: update(context), update, invoke,
      filter: expression => grid?.load({ expression }),
      destroy() {
        destroyed = true;
        generation++;
        root.removeEventListener('error', panelFailed);
        root.removeEventListener('unhandledrejection', panelFailed);
        grid?.destroy();
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount, destinations, fields, row, gps, metrics, recovery, connections });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCHealth = api;
})(globalThis);
