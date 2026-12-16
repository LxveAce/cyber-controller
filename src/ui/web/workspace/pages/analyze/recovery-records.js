(function (root) {
  'use strict';

  const kinds = new Map([
    ['file', 'Capture file'], ['hashline', 'Inline hashline'], ['pmkid', 'Inline PMKID'],
    ['missing', 'No file'],
  ]);
  const states = new Map([
    ['requested', 'Requested'], ['accepted', 'Accepted'], ['running', 'Running'],
    ['stopping', 'Stopping'], ['completed', 'Completed'], ['failed', 'Failed'],
    ['interrupted', 'Interrupted'], ['cancelled', 'Cancelled'], ['recovered', 'Already cracked'],
    ['denied', 'Authorization required'],
  ]);
  const state = value => states.get(value) || 'State unknown';
  const fields = [
    ['id', 'Record', 'integer'], ['kind', 'Capture', 'string'],
    ['state', 'Result', 'string'], ['privacy', 'Private fields', 'string'],
  ].map(([id, label, type]) => ({ id, label, type, unit: null, cardinality: 'one', nullable: false }));

  function preview(fixture) {
    if (fixture?.synthetic !== true || !Array.isArray(fixture.captures)) return null;
    const ids = new Set();
    const captures = [];
    for (const row of fixture.captures) {
      if (!Number.isSafeInteger(row?.id) || row.id < 0 || ids.has(row.id)) return null;
      ids.add(row.id);
      captures.push({ id: row.id, kind: kinds.get(row.kind) || 'Unknown',
        state: state(row.state), privacy: 'Redacted' });
    }
    const tools = fixture.tools || {};
    return {
      captures, exportFailed: fixture.exportFailed === true,
      run: fixture.running === true ? 'Running' : fixture.running === false ? 'Idle' : 'State unknown',
      optional: tools.optional === true ? 'Detected' : tools.optional === false ? 'Missing tool' : 'Unknown',
      installed: tools.installed === true,
      history: Array.isArray(fixture.history) ? fixture.history.map(row => state(row?.state)) : [],
      imports: { capture: '', wordlist: '' },
    };
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const { documentId } = context;
    function add(parent, tag, text, className) {
      const el = doc.createElement(tag);
      if (className) el.className = className;
      if (text) el.textContent = text;
      if (tag === 'button') el.type = 'button';
      parent.append(el);
      return el;
    }
    const page = add(host, 'section', '', 'recovery-records');
    page.setAttribute('aria-label', 'Recovery records');
    let current = { ...context, revision: -1 };
    let capabilities = context.capabilities || {};
    let data, grid, result, dialog, toolState, engine, destroyed = false;
    const prefix = 'recovery-records.';
    const commands = new Map();

    function report(message) {
      result.textContent = message;
    }

    function cancelConfirmation() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
    }

    function open(title, cancelText = 'Close', onCancel) {
      cancelConfirmation();
      const box = dialog = add(page, 'dialog');
      box.setAttribute('aria-label', title);
      const top = add(box, 'div', '', 'rr-line');
      const stop = add(top, 'button', 'STOP ALL', 'emergency');
      stop.onclick = () => {
        cancelConfirmation();
        if (current.requestStop) current.requestStop();
        else doc.getElementById('stop-all').click();
      };
      add(top, 'h2', title);
      const close = add(top, 'button', cancelText);
      close.onclick = () => {
        cancelConfirmation();
        onCancel?.();
      };
      box.oncancel = event => {
        event.preventDefault();
        close.click();
      };
      add(box, 'p', 'Synthetic fixture · Revision ' + current.revision, 'ws-secondary');
      box.showModal();
      close.focus();
      return box;
    }

    function reason(key) {
      const blocked = current.registry.reason(prefix + key, current);
      if (blocked) return blocked;
      if (key === 'exclusion' || key === 'copy') return 'System policy is unavailable in this preview.';
      if (key === 'stop' && data.run !== 'Running') return 'Fixture run · ' + data.run;
      if (key === 'load' && (!grid?.state().actionable || grid.state().keys.length !== 1)) {
        return 'Select one visible capture.';
      }
      if (key === 'install' && data.installed) return 'Installed in the fixture.';
      if (key === 'enable' && data.optional === 'Detected') return 'Already detected in the fixture.';
      if (key === 'lab' && !current.emit) return 'Navigation unavailable.';
      return '';
    }

    function sync(key) {
      const button = commands.get(key)?.button;
      if (!button) return;
      button.title = reason(key);
      button.disabled = !!button.title;
      button.setAttribute('aria-description', button.title);
    }

    function control(parent, key, action) {
      const item = current.registry.commands.find(c => c.id === prefix + key);
      if (!item?.roles.includes(current.role) || !item.hosts.includes(current.host)) return;
      const review = item.confirmation === 'required';
      const label = item.label + (review ? ' · ' + item.dangerClass.join(' + ') : '');
      const button = add(parent, 'button', label, review ? 'ws-danger' : '');
      commands.set(key, { button, action, label });
      button.onclick = () => invoke(item.id);
      sync(key);
      return button;
    }

    function invoke(id, keys) {
      if (destroyed || !id.startsWith(prefix)) return;
      const key = id.slice(prefix.length);
      if (data && !dialog && ['install', 'enable', 'copy', 'exclusion'].includes(key)) {
        if (current.registry.reason(id, current)) return;
        invoke(prefix + (key === 'install' ? 'catalog' : 'tools'));
        commands.get(key)?.button.focus();
        return;
      }
      const command = commands.get(key);
      if (!command?.button.isConnected || reason(key) || (dialog && !dialog.contains(command.button))) return;
      const event = { id, documentId, revision: current.revision,
        registryRevision: current.registry.revision, request: {} };
      if (current.registry.resolve(event, current).handler === id) command.action(command.label, keys);
    }

    function choose(label, key) {
      const box = open(label, 'Cancel', () => report('Import cancelled. Selection unchanged.'));
      const title = key === 'capture' ? 'Capture' : 'Wordlist';
      const field = add(box, 'label', title + ' ');
      const picker = add(field, 'select');
      add(picker, 'option', 'Sample A');
      add(picker, 'option', 'Sample B');
      if (data.imports[key]) picker.value = data.imports[key];
      add(box, 'p', 'Only sample records are available. No file will be read.');
      add(box, 'button', 'Import sample').onclick = () => {
        if (dialog !== box) return;
        data.imports[key] = picker.value;
        cancelConfirmation();
        report(title + ' · ' + data.imports[key] + ' selected for preview.');
      };
    }

    function review(key, description, approve, apply) {
      const box = open(commands.get(key).label, 'Cancel', () => report('Review cancelled.'));
      add(box, 'p', description);
      add(box, 'button', approve, 'ws-danger').onclick = () => {
        if (dialog !== box || reason(key)) return;
        cancelConfirmation();
        apply();
      };
    }

    function inventory() {
      const box = open('Optional external engines');
      add(box, 'p', 'Built-in engine · No installation required.');
      add(box, 'p', 'Sample engine · Version 1 · ' + data.optional);
      add(box, 'p', 'Windows Defender may flag optional tools as potentially unwanted. ' +
        'Changing exclusions can reduce protection.', 'ws-danger');
      add(box, 'p', 'System policy · Redacted. Policy changes and copying are unavailable here.');
      const line = add(box, 'div', '', 'rr-line');
      control(line, 'copy');
      control(line, 'exclusion');
      control(line, 'enable', () => review('enable',
        'Mark the sample engine as detected in this preview. System settings stay unchanged.',
        'Preview enable', () => {
          data.optional = 'Detected';
          engine.options[1].disabled = false;
          toolState.textContent = 'Sample engine · Detected';
          toolState.className = 'ws-valid';
          report('Installation preview complete. No software installed.');
        }));
      add(box, 'p', 'Installation progress · ' + (data.optional === 'Detected' ? 'Complete' : 'Not started'));
    }

    function catalog() {
      const box = open('Wordlist catalog');
      add(box, 'p', 'Catalog options · Synthetic samples only');
      add(box, 'p', 'Sample A · 12 KB · Installed ✓');
      const line = add(box, 'div', '', 'rr-line');
      add(line, 'span', 'Sample B · 24 KB');
      const button = control(line, 'install', () => review('install',
        'Mark Sample B as installed for this preview. No download or file changes.',
        'Preview install', () => {
          data.installed = true;
          report('Sample B · Installed ✓ in the fixture only.');
        }));
      if (data.installed && button) button.textContent = 'Installed ✓ · WRITES';
      add(box, 'p', 'Download progress · ' + (data.installed ? 'Complete' : 'Not started'));
    }

    function exportPreview(keys) {
      const rows = keys ? data.captures.filter(row => keys.includes(row.id)) : data.captures;
      if (!rows.length) return report('Export · No captures available.');
      const count = rows.length + (rows.length === 1 ? ' record' : ' records');
      review('export', 'Export captures · ' + count + ' · ' +
        rows.map(row => row.id).join(', ') + '. Private fields are redacted. No file will be written.',
        'Preview export', () => {
          if (data.exportFailed) return report('Export failed. No file written.');
          report('Export · ' + count + ' · Redacted. No file written.');
        });
    }

    function loadCapture() {
      const { keys } = grid.state();
      const row = data.captures.find(item => item.id === keys[0]);
      report('Record ' + row.id + ' · ' + row.kind + ' · ' + row.state + ' · Private contents redacted.');
    }

    function mountCaptures(parent) {
      const rows = data.captures;
      const line = add(parent, 'div', '', 'rr-line');
      add(line, 'h2', 'Captured Handshakes');
      control(line, 'load', loadCapture);
      control(line, 'export', (_, keys) => exportPreview(keys));
      add(parent, 'p', commands.has('load') && current.capabilities.local
        ? 'Saved capture records · Double-click a row or press Enter to inspect it.'
        : 'Saved capture records · Read-only preview.', 'ws-secondary');
      const table = add(parent, 'div', '', 'rr-grid');
      const { revision } = current;
      grid = root.CCGrid.mount(table, {
        documentId, revision, label: 'Captured Handshakes', table: 'recovery.captures',
        fields, schemaVersion: 1, rowKey: 'id', sort: [{ id: 'id', direction: 'asc' }],
        density: host.closest('[data-density]')?.dataset.density,
        post(_path, request) {
          const { cursor, limit, sort, requestRevision } = request;
          const [{ id, direction }] = sort;
          const sorted = [...rows].sort((a, b) => {
            const order = id === 'id' ? a.id - b.id : a[id].localeCompare(b[id]);
            return direction === 'asc' ? order : -order;
          });
          return { valid: true, revision, requestRevision, matched: rows.length, total: rows.length,
            page: sorted.slice(cursor, cursor + limit), nextCursor: null };
        },
        emit(event) {
          if (destroyed || revision !== current.revision) return;
          if (event.type === 'export') {
            const blocked = reason('export');
            if (blocked) return report(blocked);
            return invoke(prefix + 'export', event.keys);
          }
          if (event.type === 'copy') return report('Copy preview · ' + event.text);
          if (event.type === 'filterByValue' || event.type === 'addToFilter') {
            report('Filter preview · ' + event.expression);
          }
          if (event.type === 'status') sync('load');
          current.emit?.(event);
        },
      });
      function inspect(event) {
        const cell = event.target.closest('[role="gridcell"]');
        if (!cell) return;
        const index = Number(cell.parentElement.getAttribute('aria-rowindex')) - 2;
        grid.select(index);
        invoke(prefix + 'load');
      }
      table.onkeydown = event => {
        if (event.key === 'Enter') inspect(event);
      };
      table.addEventListener('click', event => {
        if (event.detail === 2) inspect(event);
      }, true);
    }

    function render() {
      const banner = add(page, 'div', '', 'rr-line rr-banner');
      add(banner, 'strong', 'Synthetic fixture', 'ws-warning');
      add(banner, 'span', 'No live tools, devices or files');
      add(banner, 'span', 'Authorization required for recovery', 'ws-danger');
      control(banner, 'lab', () => current.emit({ type: 'navigate', page: 'recovery',
        documentId, revision: current.revision }));
      const layout = add(page, 'div', '', 'rr-layout');
      const captures = add(layout, 'section');
      const tools = add(layout, 'section', '', 'rr-tools');
      add(tools, 'h2', 'Tools');
      const line = add(tools, 'div', '', 'rr-line');
      const label = add(line, 'label', 'Engine ');
      engine = add(label, 'select');
      add(engine, 'option', 'Built-in');
      add(engine, 'option', 'Sample engine').disabled = data.optional !== 'Detected';
      engine.disabled = current.role !== 'operator' || !current.capabilities.local;
      if (engine.disabled) engine.setAttribute('aria-description', 'Requires a local operator.');
      engine.onchange = () => report('Engine preview · ' + engine.value);
      toolState = add(tools, 'p', 'Sample engine · ' + data.optional,
        data.optional === 'Detected' ? 'ws-valid' : 'ws-warning');
      control(tools, 'tools', inventory);
      control(tools, 'catalog', catalog);
      if (current.role === 'operator') {
        add(tools, 'h3', 'Import');
        control(tools, 'capture', label => choose(label, 'capture'));
        control(tools, 'wordlist', label => choose(label, 'wordlist'));
      }
      const log = add(page, 'section', '', 'rr-log');
      const heading = add(log, 'div', '', 'rr-line');
      add(heading, 'h2', 'Log');
      add(heading, 'span', 'Tool output · Redacted', 'ws-secondary');
      const run = add(heading, 'span', 'Fixture run · ' + data.run);
      control(heading, 'stop', () => {
        data.run = 'Stop requested';
        run.textContent = 'Fixture run · ' + data.run;
        sync('stop');
        report('Stop requested · Final state unknown.');
      });
      result = add(log, 'p', 'Select a record to inspect its status.', 'rr-result');
      result.setAttribute('role', 'status');
      add(log, 'h3', 'History');
      if (!data.history.length) add(log, 'p', 'No history in this fixture.');
      for (const [index, entry] of data.history.entries()) {
        const row = add(log, 'div', '', 'rr-history ws-data');
        add(row, 'span', 'Run ' + (index + 1), 'ws-secondary');
        add(row, 'span', entry);
        add(row, 'span', 'Redacted', 'ws-secondary');
      }
      mountCaptures(captures);
    }

    function reset() {
      cancelConfirmation();
      grid?.destroy();
      grid = null;
      data = null;
      commands.clear();
      page.replaceChildren();
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      reset();
      capabilities = next.capabilities || capabilities;
      current = { ...current, ...next, context: 'document', capabilities: {
        ...capabilities, fixture: capabilities.fixture ?? next.fixture?.synthetic === true,
      } };
      if (current.status === 'denied' || !['operator', 'viewer'].includes(current.role)) {
        return add(page, 'p', 'Access denied. Check your session.');
      }
      if (current.status === 'stale' || current.connected === false) {
        return add(page, 'p', 'Stale records. Reopen the fixture.');
      }
      if (current.status === 'loading') return add(page, 'p', 'Loading recovery records…');
      if (current.status === 'failed') return add(page, 'p', 'Records failed to load. Reopen the fixture.');
      if (current.status !== 'unavailable' && current.registry && root.CCGrid &&
          !current.registry.reason(prefix + 'tools', current)) data = preview(next.fixture);
      if (!data) {
        return add(page, 'p', 'Records unavailable. Open a synthetic fixture with the workspace kit.');
      }
      render();
    }

    doc.addEventListener('cancelConfirmation', cancelConfirmation);
    doc.addEventListener('deviceChanged', cancelConfirmation);
    update(context);
    return { update, invoke, cancelConfirmation, destroy() {
      destroyed = true;
      reset();
      doc.removeEventListener('cancelConfirmation', cancelConfirmation);
      doc.removeEventListener('deviceChanged', cancelConfirmation);
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, preview });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCRecoveryRecords = api;
})(globalThis);
