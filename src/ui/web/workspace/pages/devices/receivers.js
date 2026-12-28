(function (root) {
  'use strict';

  const support = [
    ['RTL-SDR', 'Check samples, correct the clock, decode signals and view spectrum sweeps or a waterfall.'],
    ['HackRF', 'View sweeps and a waterfall. A receiver check confirms a response only. It cannot verify samples.'],
    ['PortaPack', 'An attached PortaPack cannot be identified separately from a HackRF.'],
    ['LoRa', 'See Devices / LoRa for radio status and Scan / LoRa packets for received packets.'],
  ];

  function powerText(power) {
    if (!Number.isFinite(power?.mw) || power.mw < 0 || !Number.isFinite(power.age_s) ||
        power.age_s < 0 || typeof power.stale !== 'boolean') return 'Unknown';
    const reading = power.mw + ' mW · ' + power.age_s + ' s ago';
    return power.stale ? 'Stale · Last reading ' + reading : reading;
  }

  function adapterStatus(radio, name) {
    if (!radio.wifi?.available) return 'Unavailable';
    const capability = radio.capabilities?.find(c => c.interface === name);
    const state = capability?.available === true ? 'Ready' :
      capability?.available === false ? 'Unavailable' : 'Unknown';
    return [state, capability?.reason || radio.capabilities_reason].filter(Boolean).join(' · ');
  }

  function inventory({ sdr, radioInputs = [], loadTrace = [] }) {
    const ids = new Set();
    const { owners, operations } = sdr.state;
    const windows = new Map();
    for (const record of loadTrace) {
      const previous = windows.get(record.source);
      if (!previous || record.end_ms > previous.end_ms) windows.set(record.source, record);
    }
    return sdr.receivers.rows.map(row => {
      if (!row.id || ids.has(row.id)) throw Error('Ambiguous receiver identity');
      ids.add(row.id);
      const owner = Object.hasOwn(owners, row.id) ? owners[row.id] : row.owner;
      const reader = radioInputs.find(input => input.receiver_id === row.id);
      const operation = operations.find(op => op.receiver_id === row.id);
      const shared = reader?.consumers.length > 1;
      const busy = shared ? 'Shared reader · ' + reader.consumers.join(' · ')
        : operation ? 'In use · ' + operation.kind
        : owner ? 'In use · ' + owner
        : reader?.consumers.length ? 'In use · ' + reader.consumers[0]
        : owner === null ? '' : 'Owner unknown';
      return { ...row, owner, busy, operation, reader, load: reader && windows.get(reader.source) };
    });
  }

  function mount(host, context) {
    const { documentId, simulate } = context;
    let current = { ...context, revision: context.revision - 1 };
    let pending, destroyed = false;
    let refresh;

    function add(parent, tag, text, cls) {
      const node = host.ownerDocument.createElement(tag);
      if (text != null) node.textContent = text;
      if (cls) node.className = cls;
      parent.append(node);
      return node;
    }

    const page = add(host, 'section', null, 'receivers');
    page.setAttribute('aria-label', 'Devices / Receivers');
    const bar = add(page, 'div', null, 'rx-bar');
    const status = add(bar, 'span');
    status.setAttribute('role', 'status');
    const result = add(page, 'p', '', 'rx-result');
    result.setAttribute('role', 'status');
    const columns = add(page, 'div', null, 'rx-columns');
    const devices = add(columns, 'div');
    const details = add(columns, 'div');

    function fact(parent, label, value, style) {
      const line = add(parent, 'div', null, 'rx-fact');
      add(line, 'span', label, 'ws-secondary');
      add(line, 'span', value ?? 'Unknown', style);
    }

    function reason() {
      return current.registry.reason('receivers.refresh', current) ||
        (current.connected === false && 'Reconnect to refresh.') ||
        (!simulate && 'Preview controls unavailable.') ||
        (pending && 'Wait for the current request.');
    }

    function enable() {
      if (!refresh) return;
      const why = reason();
      refresh.disabled = !!why;
      refresh.title = why || '';
      refresh.setAttribute('aria-description', why || refresh.textContent);
    }

    async function invoke(action) {
      if (destroyed || !refresh || action !== 'refresh') return;
      const blocked = reason();
      if (blocked) {
        result.textContent = blocked;
        return;
      }
      const { registry, revision } = current;
      const event = Object.freeze({ id: 'receivers.refresh', registryRevision: registry.revision,
        documentId, revision, request: Object.freeze({}) });
      if (registry.resolve(event, current).handler !== event.id) throw Error('Unexpected receiver handler');
      const focused = host.ownerDocument.activeElement === refresh;
      pending = event;
      result.textContent = 'Refreshing…';
      enable();
      try {
        const reply = await simulate(event);
        if (pending !== event) return;
        if (reply?.fixture?.synthetic === true) {
          render(reply.fixture);
          result.textContent = 'Preview refreshed.';
        } else {
          result.textContent = 'Result unknown. Refresh to check.';
        }
      } catch (error) {
        if (pending !== event) return;
        if ([401, 403].includes(error.status)) return render(null, 'Access denied. Sign in again.');
        result.textContent = error.status === 409 ? 'Busy. Refresh to check the owner.'
          : 'Result unknown. Refresh to check.';
      } finally {
        if (pending === event) {
          pending = null;
          enable();
          if (focused && host.ownerDocument.activeElement === host.ownerDocument.body) refresh?.focus();
        }
      }
    }

    function receiver(row, local) {
      const section = add(devices, 'section');
      const heading = add(section, 'h2', row.product || row.kind);
      add(heading, 'span', row.busy || 'Idle', row.busy ? 'ws-warning' : 'ws-secondary');
      const rtl = row.kind === 'rtlsdr';
      const identity = [row.label, row.id, row.index == null ? null : 'Index ' + row.index,
        local && row.serial, row.tuner].filter(Boolean);
      fact(section, 'Receiver', identity.join(' · '), 'ws-data');
      const check = row.last_check;
      const loss = check?.sample_loss;
      const verdict = typeof check?.ok === 'boolean' ? (check.ok ? 'Passed' : 'Failed') : 'Unknown';
      fact(section, 'Last check', [verdict, check?.detail, loss == null ? '' : 'Sample loss ' + loss]
        .filter(Boolean).join(' · '), check?.ok === false ? 'ws-warning' : '');
      if (row.reader) {
        const { source, power } = row.reader;
        const load = row.load;
        fact(section, 'Reader', [source, row.operation?.kind, row.owner].filter(Boolean).join(' · '));
        fact(section, 'Power', powerText(power), power?.stale === false ? '' : 'ws-warning');
        if (load) {
          const percent = n => n == null ? 'Unknown' : n + '%';
          fact(section, 'Load', 'CPU ' + percent(load.cpu_percent) + ' · Queue ' +
            (load.queue_depth ?? 'Unknown') + ' · Storage ' + percent(load.storage_percent));
          fact(section, 'Reader loss', (load.counter_reset ? 'Unknown · Counter reset' :
            load.reader_loss ?? 'Unknown') + ' · ' + load.start_ms + '–' + load.end_ms + ' ms');
        }
      }
      const pendingPpm = row.ppm_pending;
      if (rtl) {
        const ppm = n => Number.isInteger(n) ? n + ' ppm' : 'Unknown';
        fact(section, 'Correction', 'Applied ' + ppm(row.ppm_applied) + ' · Pending ' +
          (pendingPpm === null ? 'none' : ppm(pendingPpm)));
        if (row.measurement) fact(section, 'Clock', row.measurement.detail,
          row.measurement.ok === false ? 'ws-warning' : '');
      }
    }

    function adapters(radio) {
      add(details, 'h2', 'Host adapters');
      if (!radio?.available) {
        fact(details, 'Host radio', 'Unavailable. Refresh to check.', 'ws-warning');
        return;
      }
      if (radio.health?.restoration_uncertain) {
        fact(details, 'Restoration', 'Uncertain. Check the adapter on this computer.', 'ws-warning');
      }
      if (!radio.wifi?.available || !radio.adapters?.length) {
        fact(details, 'Wi-Fi', radio.wifi?.reason || (radio.wifi?.adapters_checked ?
          'No adapters found.' : 'Unavailable. Refresh to check.'), 'ws-warning');
      }
      for (const adapter of radio.adapters || []) {
        const state = adapterStatus(radio, adapter.interface);
        fact(details, adapter.interface, state, state.startsWith('Ready') ? '' : 'ws-warning');
      }
      const ble = radio.ble;
      fact(details, 'Bluetooth', [ble?.available ? (ble.running ? 'Listening' : 'Off') : 'Unavailable',
        ble?.reason].filter(Boolean).join(' · '), ble?.available ? '' : 'ws-warning');
    }

    function render(fixture, problem) {
      refresh = null;
      bar.replaceChildren(status);
      devices.replaceChildren();
      details.replaceChildren();
      result.textContent = '';
      status.textContent = problem || 'No receiver data. Open Receiver checks to look for receivers.';
      if (problem || fixture?.synthetic !== true) return;
      const { sdr, hostradio } = fixture;
      let rows;
      try {
        rows = inventory(fixture);
      } catch {
        status.textContent = 'Receiver inventory unavailable. Reopen Receivers to try again.';
        return;
      }
      const local = sdr.state.local === true && current.role === 'operator';
      status.textContent = ['Offline preview', 'Receivers ' + rows.length,
        'Active decoders ' + (sdr.state.active ?? 'Unknown'), current.role === 'viewer' && 'Read only',
        !local && current.role === 'operator' && 'Checks and settings are local only',
        current.connected === false && 'Stale · Reconnect to refresh'].filter(Boolean).join(' · ');
      refresh = add(bar, 'button', 'Refresh');
      refresh.type = 'button';
      refresh.onclick = () => invoke('refresh');
      if (!rows.length) add(devices, 'p', 'No receivers detected. Refresh to check again.', 'rx-result');
      if (!sdr.state.available) add(devices, 'p', 'Decoder service unavailable.', 'rx-result ws-warning');
      for (const row of rows) receiver(row, local);
      add(devices, 'h2', 'Receive support in this app');
      for (const [name, text] of support) fact(devices, name, text);
      adapters(hostradio);
      enable();
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      pending = null;
      current = { ...current, ...next, context: 'document' };
      const denied = current.denied || !['operator', 'viewer'].includes(current.role) ||
        !current.registry.commands.some(item => item.id === 'receivers.refresh' &&
          item.hosts.includes(current.host) && item.roles.includes(current.role));
      render(next.fixture, denied ? 'Access denied. Sign in again.' : null);
    }

    update(context);
    return { update, invoke, destroy() {
      destroyed = true;
      pending = null;
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, inventory, powerText, adapterStatus });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCReceivers = api;
})(globalThis);
