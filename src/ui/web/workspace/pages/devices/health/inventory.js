(function () {
  'use strict';

  const refreshId = 'health.refreshInventory';
  const preferenceId = 'health.preferPort';
  const labels = { power: 'USB power', battery: 'Battery', clock: 'Clock' };
  const time = stamp => new Date(stamp * 1000).toISOString().replace('T', ' ').slice(0, 19) + ' UTC';

  function display(field, report, elapsed, expires) {
    if (!Number.isFinite(report?.age_s) || report.age_s < 0 ||
        !Number.isFinite(report.observed_at) || report.observed_at <= 0 ||
        report.observed_at > 8640000000000) return { value: 'Unknown', detail: 'No observation' };
    const age = report.age_s + elapsed;
    const raw = report.value;
    let value = 'Unknown';
    if (age < expires) {
      if (field === 'power' && typeof raw === 'boolean') value = raw ? 'Present' : 'Absent';
      if (field === 'battery' && Number.isFinite(raw) && raw >= 0 && raw <= 100) value = raw + '%';
      if (field === 'clock' && typeof raw === 'string' &&
          /^(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/.test(raw)) value = raw;
    }
    const detail = Math.floor(age) + ' s old · ' + time(report.observed_at);
    return { value, detail: age >= expires ? 'Expired · ' + detail : detail };
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const { documentId } = context;
    let current = { ...context, revision: -1 };
    let generation = 0, destroyed = false, timer, dialog;

    function add(parent, tag, text, style) {
      const node = doc.createElement(tag);
      if (style) node.className = style;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    const section = add(host, 'section', '', 'health');
    section.setAttribute('aria-label', 'Top board and shared ports');
    const bar = add(section, 'div', '', 'health-bar');
    const age = add(bar, 'span', '', 'ws-secondary ws-status');
    const reload = add(bar, 'button', '');
    reload.type = 'button';
    reload.onclick = refresh;
    const body = add(section, 'div', '');
    const status = add(section, 'p', '', 'health-line ws-secondary');
    status.setAttribute('role', 'status');

    function commandEvent(id, request) {
      return { id, documentId, revision: current.revision,
        registryRevision: current.registry.revision, request };
    }

    function dismiss() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
    }

    function reset(message) {
      generation++;
      dismiss();
      clearInterval(timer);
      age.textContent = '';
      body.replaceChildren();
      status.textContent = message;
    }

    function render(data, ticket, started) {
      const name = port => port || 'No preference';
      const choices = add(body, 'div', '', 'health-line');
      add(choices, 'span', 'At startup · ' + (data.startup === null ? 'Unknown' : name(data.startup)));
      const pending = add(choices, 'strong', '');
      function saved(port, runOnly) {
        if (runOnly) {
          pending.textContent = 'Next start unconfirmed · settings unavailable';
          return;
        }
        pending.textContent = (port === data.startup ? 'Next start' : 'Pending for next start') +
          ' · ' + name(port);
      }
      saved(data.next_start, data.run_only);
      const ports = add(body, 'div', '', 'health-columns');
      const ownerLabels = new Map();
      const fields = [];
      for (const row of data.ports) {
        const panel = add(ports, 'section', '', 'health-section');
        add(panel, 'h3', row.port + ' · Accessory and HG HAT reports');
        const owners = row.owners.join(', ') || 'No owner reported';
        const owner = add(panel, 'p', '', 'health-line');
        ownerLabels.set(row.port, { owner, owners, occupied: row.owners.length > 0 });
        for (const [field, label] of Object.entries(labels)) {
          const metric = add(panel, 'div', '', 'health-metric');
          add(metric, 'span', label);
          fields.push({ field, report: row.readings[field], value: add(metric, 'strong', ''),
            detail: add(metric, 'span', '', 'ws-status ws-secondary') });
        }
      }
      if (!data.ports.length) add(body, 'p', 'No ports reported. Refresh after connecting.', 'health-line');

      const controls = add(body, 'div', '', 'health-line');
      const label = add(controls, 'label', 'Preferred port on next start ');
      const select = add(label, 'select', '');
      for (const port of new Set(['', ...ownerLabels.keys(), data.next_start])) {
        const option = add(select, 'option', name(port));
        option.value = port;
        option.disabled = !!port && !ownerLabels.has(port);
      }
      select.value = data.next_start;
      const { registry } = current;
      const command = registry.commands.find(item => item.id === preferenceId);
      const save = add(controls, 'button', command?.label || 'Unavailable');
      save.type = 'button';
      const reason = registry.reason(preferenceId, current);
      let previous = data.next_start, saving = false;
      const elapsed = () => Math.max(0, (performance.now() - started) / 1000);
      const stale = () => elapsed() >= data.expires_s;
      function explain() {
        const owner = ownerLabels.get(select.value);
        const why = stale() ? 'Owner report expired. Refresh reports to see current owners.' :
          reason || (saving ? 'Saving preference…' : '');
        select.disabled = !!why;
        save.disabled = !!why || select.value === previous;
        save.title = why || (save.disabled ? 'Choose a different port first.' : '');
        save.setAttribute('aria-description', save.title);
        status.textContent = why || (owner?.occupied ? select.value + ' is in use by ' + owner.owners +
          '. Saving keeps the current owners connected.' :
          'This marks the preferred port in Terminal. Connections stay unchanged.');
      }
      select.onchange = explain;
      function tick() {
        const seconds = elapsed();
        age.textContent = 'Owners observed ' + Math.floor(seconds) + ' s ago · ' + time(data.observed_at);
        for (const { owner, owners } of ownerLabels.values()) {
          owner.textContent = stale() ? 'Owner unknown · last report · ' + owners : 'Current owners · ' + owners;
        }
        for (const { field, report, value, detail } of fields) {
          const shown = display(field, report, seconds, data.expires_s);
          value.textContent = shown.value;
          value.className = 'ws-number ws-data' + (shown.value === 'Unknown' ? ' ws-warning' : '');
          detail.textContent = shown.detail;
        }
        if (stale() && !select.disabled) {
          dismiss();
          explain();
        }
      }
      timer = setInterval(tick, 1000);
      tick();
      explain();
      save.onclick = () => {
        if (save.disabled || stale() || ticket !== generation) return;
        const port = select.value;
        const event = commandEvent(preferenceId, { port });
        const item = registry.resolve(event, current);
        if (item.handler !== preferenceId) throw Error('Unexpected preference handler');
        dialog = add(section, 'dialog', '');
        dialog.setAttribute('aria-label', item.label);
        const header = add(dialog, 'div', '', 'caption');
        add(header, 'h2', 'Review port preference · WRITES');
        const stop = add(header, 'button', 'STOP ALL', 'emergency');
        stop.onclick = () => { dismiss(); doc.getElementById('stop-all').click(); };
        const owners = ownerLabels.get(port)?.owners;
        add(dialog, 'p', 'Next start · ' + name(port) + (owners ? '. Current owners · ' + owners : '') +
          '. Terminal will mark this preference. No connection will change.', 'health-line');
        const actions = add(dialog, 'div', '', 'health-line');
        const cancel = add(actions, 'button', 'Cancel');
        cancel.autofocus = true;
        cancel.onclick = dismiss;
        dialog.oncancel = e => { e.preventDefault(); dismiss(); };
        dialog.onkeydown = e => {
          if (e.key === 'Escape') e.stopPropagation();
        };
        const review = dialog;
        add(actions, 'button', item.label).onclick = async () => {
          if (review !== dialog || ticket !== generation || port !== select.value || stale()) return;
          registry.resolve(event, current);
          dismiss();
          saving = true;
          reload.disabled = true;
          explain();
          let response;
          try {
            response = await current.post('/api/settings', { serial: { default_port: port } });
          } catch (error) {
            response = { status: error?.status };
          }
          if (ticket !== generation) return;
          if (denied(response)) return reset('Access denied. Sign in again.');
          reload.disabled = false;
          saving = false;
          if (response?.ok && !response.run_only && response.settings?.serial?.default_port === port) {
            saved(port);
            previous = port;
            explain();
          } else {
            saved(null, true);
            explain();
            status.textContent = 'Next start unconfirmed. Refresh reports and check the port.';
          }
        };
        dialog.showModal();
      };
    }

    function denied(result) {
      return ['denied', 401, 403].includes(result?.status);
    }

    async function refresh() {
      if (destroyed) return;
      reset('Checking reported status…');
      const { registry } = current;
      reload.disabled = true;
      reload.textContent = registry.commands.find(item => item.id === refreshId)?.label || 'Unavailable';
      if (current.denied || registry.reason('health.refresh', current) || registry.reason(refreshId, current)) {
        return reset('Access denied. Sign in again.');
      }
      if (current.connected === false) return reset('Offline. Reconnect to check accessory health.');
      const item = registry.resolve(commandEvent(refreshId, {}), current);
      if (item.handler !== refreshId) throw Error('Unexpected report handler');
      const ticket = generation, started = performance.now();
      let data;
      try {
        data = await current.get('/api/health/inventory');
      } catch (error) {
        data = { status: error?.status };
      }
      if (ticket !== generation) return;
      if (denied(data)) return reset('Access denied. Sign in again.');
      reload.disabled = false;
      if (!Array.isArray(data?.ports) || !Number.isFinite(data.observed_at) ||
          data.observed_at <= 0 || data.observed_at > 8640000000000 ||
          !data.ports.every(row => typeof row?.port === 'string' && Array.isArray(row.owners) &&
            row.readings && typeof row.readings === 'object') ||
          !Number.isFinite(data.expires_s) || data.expires_s <= 0) {
        return reset('Accessory reports unavailable. Refresh reports to try again.');
      }
      render(data, ticket, started);
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      current = { ...current, ...next, context: 'document' };
      return refresh();
    }

    doc.addEventListener('cancelConfirmation', dismiss);
    update(context);
    return {
      update,
      unmount() {
        destroyed = true;
        reset('');
        reload.onclick = null;
        doc.removeEventListener('cancelConfirmation', dismiss);
        section.remove();
      },
    };
  }

  if (typeof module === 'object' && module.exports) module.exports = { display };
  else WorkspaceRoutes.registerExtension('health', 'inventory', mount);
})();
