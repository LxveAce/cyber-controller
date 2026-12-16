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

  function outcome(action, request, reply) {
    const unknown = 'Result unknown. Refresh to check.';
    if (action === 'refresh') return reply?.fixture?.synthetic === true ? 'Fixture refreshed.' : unknown;
    if (action === 'stop') {
      if (reply?.id !== request.job_id) return unknown;
      return reply.state === 'stopping' ? 'Stopping · Awaiting confirmation.'
        : 'Operation state · ' + (reply.state || 'Unknown');
    }
    if (action === 'save' || action === 'clear') {
      if (request.name !== reply?.name) return unknown;
    } else if (action === 'apply' || action === 'reset') {
      if (request.ppm !== reply?.ppm_applied) return unknown;
    } else {
      if (typeof reply?.ok !== 'boolean') return unknown;
      return (reply.ok ? 'Passed' : 'Failed') + (reply.detail ? ' · ' + reply.detail : '') +
        (reply.sample_loss == null ? '' : ' · Sample loss ' + reply.sample_loss) +
        (reply.ppm_pending == null ? '' : ' · Pending ' + reply.ppm_pending + ' ppm');
    }
    if (reply.run_only) return 'This change lasts until the app closes.';
    if (request.name) return action === 'save' ? 'Program path saved.' : 'Automatic lookup restored.';
    return 'Applied ' + request.ppm + ' ppm.';
  }

  function mount(host, context) {
    const { documentId, simulate, confirm } = context;
    let current = { ...context, revision: context.revision - 1 };
    let pending, destroyed = false;
    const controls = [];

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

    function reason(control) {
      const { item, blocked } = control;
      const canInterrupt = item.id === 'receivers.stop' && pending?.request.job_id !== control.request.job_id;
      return current.registry.reason(item.id, current) ||
        (current.connected === false && 'Reconnect to refresh.') ||
        (!simulate && 'Fixture controls unavailable.') ||
        (pending && !canInterrupt && 'Wait for the current request.') ||
        (item.confirmation === 'required' && !confirm && 'Review unavailable.') ||
        (typeof blocked === 'function' ? blocked() : blocked);
    }

    function enable() {
      for (const control of controls) {
        const why = reason(control);
        const { button } = control;
        button.disabled = !!why;
        button.title = why || '';
        button.setAttribute('aria-description', why || control.target || button.textContent);
      }
    }

    function command(parent, action, target, request, blocked, consequence) {
      const item = current.registry.commands.find(c => c.id === 'receivers.' + action);
      if (!item || !item.roles.includes(current.role) || !item.hosts.includes(current.host)) return;
      const label = action === 'apply' ? 'Apply ' + request.ppm + ' ppm' : item.label;
      const risk = item.confirmation === 'required' ? ' · ' + item.dangerClass.join(', ') : '';
      const button = add(parent, 'button', label + risk, risk ? 'ws-warning' : '');
      button.type = 'button';
      const control = { button, action, item, target, request, blocked, consequence };
      controls.push(control);
      button.onclick = () => invoke(action, target);
    }

    async function invoke(action, target) {
      if (destroyed) return;
      const matches = controls.filter(c => c.action === action && (target == null || c.target === target));
      if (matches.length !== 1) {
        result.textContent = 'Choose the action beside the receiver or program.';
        return;
      }
      const control = matches[0];
      const blocked = reason(control);
      if (blocked) {
        result.textContent = blocked;
        return;
      }
      const { registry, revision } = current;
      const { item, request, consequence, button } = control;
      const event = Object.freeze({ id: item.id, registryRevision: registry.revision, documentId, revision,
        request: Object.freeze(typeof request === 'function' ? request() : request) });
      if (registry.resolve(event, current).handler !== event.id) throw Error('Unexpected receiver handler');
      const title = [button.textContent, control.target].filter(Boolean).join(' · ');
      const focused = host.ownerDocument.activeElement === button;
      pending = event;
      result.textContent = title + '…';
      enable();
      try {
        if (item.confirmation === 'required') {
          const approved = await confirm(item, event, consequence);
          if (pending !== event) return;
          if (approved !== true || (typeof request === 'function' && request().path !== event.request.path)) {
            result.textContent = 'Cancelled. Review the current request.';
            return;
          }
        }
        const reply = await simulate(event);
        if (pending !== event) return;
        if (reply?.fixture?.synthetic === true) render(reply.fixture);
        result.textContent = title + ' · ' + outcome(action, event.request, reply);
      } catch (error) {
        if (pending !== event) return;
        if ([401, 403].includes(error.status)) return render(null, 'Access denied. Sign in again.');
        result.textContent = title + (error.status === 409 ? ' · Busy. Refresh to check the owner.'
          : ' · Result unknown. Refresh to check.');
      } finally {
        if (pending === event) {
          pending = null;
          enable();
          if (focused && host.ownerDocument.activeElement === host.ownerDocument.body) {
            const next = controls.find(c => c.action === action && c.target === control.target && !c.button.disabled);
            (next || controls[0])?.button.focus();
          }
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
      const buttons = add(section, 'div', null, 'rx-actions');
      const blocked = !local ? 'Controls are local only.' : row.busy;
      const request = { receiver_id: row.id };
      command(buttons, rtl ? 'samples' : 'check', row.id, request, blocked);
      if (rtl) {
        command(buttons, 'measure', row.id, request, blocked);
        if (Number.isInteger(pendingPpm) && Math.abs(pendingPpm) <= 200 &&
            row.measurement?.ok === true && row.measurement.ppm_pending === pendingPpm) {
          command(buttons, 'apply', row.id, { ...request, ppm: pendingPpm }, blocked,
            'Save the measured correction of ' + pendingPpm + ' ppm for ' + row.id + '.');
        }
        if (Number.isInteger(row.ppm_applied) && row.ppm_applied !== 0) {
          command(buttons, 'reset', row.id, { ...request, ppm: 0 }, blocked,
            'Reset the saved correction for ' + row.id + ' to 0 ppm.');
        }
      }
      if (row.operation) command(buttons, 'stop', row.id, { job_id: row.operation.id });
    }

    function programs(data, local) {
      add(details, 'h2', 'Receiver programs');
      if (!data?.rows?.length) fact(details, 'Programs', 'Unavailable. Refresh to check.');
      for (const program of data?.rows || []) {
        const { name, path, available, version } = program;
        const section = add(details, 'section');
        fact(section, name, available ? version || 'Ready' : 'Missing', available ? '' : 'ws-warning');
        if (!local || !data.local) continue;
        fact(section, 'Location', path || 'Automatic', 'ws-data');
        const form = add(section, 'div', null, 'rx-actions');
        const label = add(form, 'label', name + ' path');
        const input = add(label, 'input');
        input.placeholder = 'Full local path';
        input.maxLength = 4096;
        input.autocomplete = 'off';
        input.oninput = enable;
        command(form, 'save', name, () => ({ name, path: input.value.trim() }),
          () => !input.value.trim() && 'Enter a full local path.',
          'Check and save the new local path for ' + name + '.');
        command(form, 'clear', name, { name, path: '' }, !path && 'Already using automatic lookup.',
          'Clear the configured path for ' + name + ' and use automatic lookup.');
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
      controls.length = 0;
      bar.replaceChildren(status);
      devices.replaceChildren();
      details.replaceChildren();
      result.textContent = '';
      status.textContent = problem || 'Receiver data unavailable. Load a synthetic fixture.';
      if (problem || fixture?.synthetic !== true) return;
      const { sdr, hostradio } = fixture;
      let rows;
      try {
        rows = inventory(fixture);
      } catch {
        status.textContent = 'Receiver inventory unavailable. Check the synthetic fixture.';
        return;
      }
      const local = sdr.state.local === true && current.role === 'operator';
      status.textContent = ['Synthetic fixture', 'Receivers ' + rows.length,
        'Active decoders ' + (sdr.state.active ?? 'Unknown'), current.role === 'viewer' && 'Read only',
        !local && current.role === 'operator' && 'Checks and settings are local only',
        current.connected === false && 'Stale · Reconnect to refresh'].filter(Boolean).join(' · ');
      command(bar, 'refresh', null, {});
      if (!rows.length) add(devices, 'p', 'No receivers detected. Refresh to check again.', 'rx-result');
      if (!sdr.state.available) add(devices, 'p', 'Decoder service unavailable.', 'rx-result ws-warning');
      for (const row of rows) receiver(row, local);
      add(devices, 'h2', 'Receive support in this app');
      for (const [name, text] of support) fact(devices, name, text);
      adapters(hostradio);
      programs(sdr.programs, local);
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
