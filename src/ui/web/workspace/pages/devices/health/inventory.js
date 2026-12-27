(function () {
  'use strict';

  const refreshId = 'health.refreshInventory';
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
    let generation = 0, destroyed = false, timer;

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

    function reset(message) {
      generation++;
      clearInterval(timer);
      age.textContent = '';
      body.replaceChildren();
      status.textContent = message;
    }

    function render(data, started) {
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
      add(choices, 'span', 'Change it in Settings, Preferences.');
      const ports = add(body, 'div', '', 'health-columns');
      const ownerLabels = new Map();
      const fields = [];
      for (const row of data.ports) {
        const panel = add(ports, 'section', '', 'health-section');
        add(panel, 'h3', row.port + ' · Accessory and HG HAT reports');
        const owners = row.owners.join(', ') || 'No owner reported';
        const owner = add(panel, 'p', '', 'health-line');
        ownerLabels.set(row.port, { owner, owners });
        for (const [field, label] of Object.entries(labels)) {
          const metric = add(panel, 'div', '', 'health-metric');
          add(metric, 'span', label);
          fields.push({ field, report: row.readings[field], value: add(metric, 'strong', ''),
            detail: add(metric, 'span', '', 'ws-status ws-secondary') });
        }
      }
      if (!data.ports.length) add(body, 'p', 'No ports reported. Refresh after connecting.', 'health-line');

      const elapsed = () => Math.max(0, (performance.now() - started) / 1000);
      const stale = () => elapsed() >= data.expires_s;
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
        status.textContent = stale() ? 'Owner report expired. Refresh reports to see current owners.' : '';
      }
      timer = setInterval(tick, 1000);
      tick();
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
      render(data, started);
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      current = { ...current, ...next, context: 'document' };
      return refresh();
    }

    update(context);
    return {
      update,
      unmount() {
        destroyed = true;
        reset('');
        reload.onclick = null;
        section.remove();
      },
    };
  }

  if (typeof module === 'object' && module.exports) module.exports = { display };
  else WorkspaceRoutes.registerExtension('health', 'inventory', mount);
})();
