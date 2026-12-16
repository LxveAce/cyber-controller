(function (root) {
  'use strict';

  const catalog = {
    pages: ['incidents'], contexts: ['document'], roles: ['operator', 'viewer'],
    capabilities: ['fixture'],
    handlers: ['view', 'import', 'clear', 'preview', 'download', 'previous', 'next', 'export']
      .map(name => 'incidents.' + name)
  };
  const categories = ['EVILTWIN', 'BEACON_FORGE', 'DEAUTH_FORGE', 'DEAUTH_FLOOD',
    'PROBE_FLOOD', 'CSA_SPOOF', 'SSID_CONFUSION'];
  const malformed = ['invalid-json', 'invalid-field-set', 'invalid-string-field',
    'invalid-clock-field', 'not-an-object', 'line-exceeds-16KiB'];
  const maxBytes = 2 * 1024 * 1024;
  const pageSize = 100;
  const digest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const clock = n => count(n) && n <= 0xffffffff;
  const fields = [
    ['line', 'Line', 'integer'], ['status', 'Status', 'string'], ['category', 'Category', 'string'],
    ['ts', 'Claimed uptime', 'integer'], ['epoch', 'Claimed RTC', 'integer'], ['reason', 'Reason', 'string']
  ].map(([id, label, type]) => ({ id, label, type, unit: null, cardinality: 'one',
    nullable: id !== 'line' && id !== 'status' }));

  function exact(value, keys) {
    return value && Object.keys(value).length === keys.length && keys.every(k => Object.hasOwn(value, k));
  }

  function parseReport(original) {
    const report = JSON.parse(original);
    const { report_identity: file, coverage: c, clock_uncertainty: clocks } = report;
    const counts = ['total_lines', 'admitted', 'blank', 'malformed', 'unsupported'];
    if (!exact(report, ['format', 'report_identity', 'coverage', 'clock_uncertainty',
      'events', 'unsupported', 'malformed']) || report.format !== 'cc-incident-report-v1' ||
      !exact(file, ['file_sha256', 'file_bytes']) || !digest(file.file_sha256) ||
      !count(file.file_bytes) || file.file_bytes > maxBytes ||
      !exact(clocks, ['global_chronology', 'ts', 'epoch', 'peer']) ||
      clocks.global_chronology !== 'unsupported' ||
      !Object.values(clocks).every(v => typeof v === 'string') ||
      !exact(c, [...counts, 'truncated', 'truncation_reason', 'final_line_without_newline']) ||
      !counts.every(key => count(c[key])) || c.total_lines > 10000 ||
      typeof c.truncated !== 'boolean' || typeof c.final_line_without_newline !== 'boolean' ||
      (c.truncated ? typeof c.truncation_reason !== 'string' : c.truncation_reason !== null)) {
      throw new Error('Malformed report.');
    }
    const lines = new Map();
    for (const status of ['admitted', 'unsupported', 'malformed']) {
      const admitted = status === 'admitted';
      const entries = admitted ? report.events : report[status];
      if (!Array.isArray(entries) || entries.length !== c[status]) throw new Error('Invalid count.');
      for (const e of entries) {
        const valid = admitted
          ? exact(e, ['line', 'category', 'ts', 'epoch']) && categories.includes(e.category) &&
            clock(e.ts) && clock(e.epoch)
          : exact(e, ['line', 'reason']) && (status === 'unsupported'
            ? e.reason === 'unsupported-type' : malformed.includes(e.reason));
        if (!valid || !count(e.line) || e.line < 1 || e.line > c.total_lines || lines.has(e.line)) {
          throw new Error('Invalid incident line.');
        }
        lines.set(e.line, { status, category: null, reason: null, ts: null, epoch: null, ...e });
      }
    }
    if (lines.size + c.blank !== c.total_lines) throw new Error('Invalid coverage.');
    return { original, report, rows: [...lines.values()].sort((a, b) => a.line - b.line) };
  }

  function filterRows(rows, status, category, text) {
    if (Array.from(text).length > 256) throw new Error('Search is limited to 256 characters.');
    const query = text.trim().toLowerCase();
    return rows.filter(row => (status === 'all' || status === row.status) &&
      (category === 'all' || category === row.category) &&
      [row.status, row.category, row.reason].some(v => v?.toLowerCase().includes(query)));
  }

  const errors = {
    'unsupported-content-type': 'Choose a report that can be sent as raw bytes.',
    'length-required': 'The file length is unknown. Choose the file again.',
    'payload-too-large': 'Choose a report up to 2 MiB.',
    'incomplete-body': 'The upload ended early. Choose the file again.',
    'invalid-body': 'Could not read the file. Choose another report.'
  };

  async function importFile(context, file, signal) {
    if (file.size > maxBytes) throw new Error(errors['payload-too-large']);
    const csrf = context.csrf?.();
    if (!csrf || !context.fetch) throw new Error('Import unavailable. Reopen the session.');
    let response, text;
    try {
      response = await context.fetch('/api/incidents/import', {
        method: 'POST', credentials: 'same-origin', body: file, signal,
        headers: { 'Content-Type': 'application/octet-stream', 'X-CSRF-Token': csrf }
      });
      text = await response.text();
    } catch {
      throw new Error('Import failed. Choose the file again.');
    }
    if (!response.ok) {
      if ([401, 403].includes(response.status)) throw new Error('Access denied. Check permissions.');
      let code;
      try { code = JSON.parse(text)?.error; } catch { code = null; }
      throw new Error(Object.hasOwn(errors, code) ? errors[code] : 'Import rejected. Choose another report.');
    }
    try { return parseReport(text); } catch { throw new Error('Malformed report. Choose another file.'); }
  }

  function selection(caseReport, selected) {
    const sources = [];
    const verified = new Set();
    for (const { citation, kind, sha256, status } of caseReport.sources) {
      if (!selected.has(citation)) continue;
      if (!digest(citation) || !digest(sha256) || !['inventory', 'map', 'mesh', 'packet'].includes(kind) ||
          !['verified', 'changed', 'missing'].includes(status)) throw new Error('Invalid artifact.');
      sources.push({ citation, kind, sha256, status });
      if (status === 'verified') verified.add(citation);
    }
    const findings = [];
    for (const { record, source, kind, severity } of caseReport.findings) {
      if (!verified.has(source)) continue;
      if (!digest(record) || !['observation', 'discrepancy', 'correlation'].includes(kind) ||
          !['info', 'low', 'medium', 'high'].includes(severity)) throw new Error('Invalid finding.');
      findings.push({ record, source, kind, severity });
    }
    return { synthetic: true, sources, findings };
  }

  function add(parent, tag, text, className) {
    const element = parent.ownerDocument.createElement(tag);
    if (text != null) element.textContent = text;
    if (className) element.className = className;
    parent.append(element);
    return element;
  }

  function disable(control, reason) {
    control.disabled = !!reason;
    control.title = reason || '';
    if (reason) control.setAttribute('aria-description', reason);
    else control.removeAttribute('aria-description');
  }

  // Sortable clock headers would imply a shared time base across observations.
  function findings(parent, data, state, action) {
    const bar = add(parent, 'div', null, 'inc-line');
    function choice(label, options) {
      const select = add(add(bar, 'label', label), 'select');
      select.setAttribute('aria-label', label);
      for (const value of ['all', ...options]) add(select, 'option', value);
      select.onchange = filter;
      return select;
    }
    const status = choice('Status', ['admitted', 'unsupported', 'malformed']);
    const category = choice('Category', categories);
    const search = add(add(bar, 'label', 'Search'), 'input');
    search.type = 'search';
    search.autocomplete = 'off';
    search.placeholder = 'Status, category, reason';
    search.oninput = filter;
    const summary = add(bar, 'span', '', 'ws-secondary');
    summary.setAttribute('role', 'status');
    const region = add(parent, 'div', null, 'inc-scroll');
    region.tabIndex = 0;
    region.setAttribute('role', 'region');
    region.setAttribute('aria-label', 'Incident rows in physical line order');
    const table = add(region, 'table');
    const header = add(add(table, 'thead'), 'tr');
    for (const field of fields) {
      add(header, 'th', field.label, field.type === 'integer' ? 'ws-number' : '').scope = 'col';
    }
    const body = add(table, 'tbody');
    const pager = add(parent, 'div', null, 'inc-line');
    const prev = action(pager, 'previous', () => show(start - pageSize));
    const next = action(pager, 'next', () => show(start + pageSize));
    const message = add(pager, 'span', '', 'ws-secondary');
    let matches = data.rows;
    let start = 0;
    const grid = root.CCGrid.createGrid({
      documentId: state.documentId, revision: state.revision, table: 'incidents.lines',
      schemaVersion: 1, rowKey: 'line', fields, sort: [{ id: 'line', direction: 'asc' }],
      emit: event => state.emit?.(event.type, event),
      post(path, request) {
        const end = request.cursor + pageSize;
        return { valid: true, revision: request.revision, requestRevision: request.requestRevision,
          page: matches.slice(request.cursor, end), matched: matches.length, total: data.rows.length,
          nextCursor: end < matches.length ? end : null };
      }
    }, view => {
      if (view.status === 'loading') return;
      body.replaceChildren();
      for (const row of view.page) {
        const tr = add(body, 'tr');
        for (const field of fields) {
          const value = row[field.id] ?? (field.id === 'reason' ? '' : 'Unknown');
          add(tr, 'td', value, field.type === 'integer' ? 'ws-number' : '');
        }
      }
      region.scrollTop = 0;
      summary.textContent = view.matched + ' of ' + view.total + ' rows · Page ' +
        (1 + start / pageSize) + ' of ' + Math.max(1, Math.ceil(view.matched / pageSize));
      message.textContent = !view.total ? 'No rows. Check file coverage.' :
        !view.matched ? 'No matches. Adjust the filters.' : 'File order · Claimed clocks are unverified.';
      prev(start === 0 && 'First page.');
      next(start + pageSize >= view.matched && 'Last page.');
    });
    function show(offset) {
      if (offset < 0 || (offset && offset >= matches.length)) return;
      start = offset;
      grid.load({ start });
    }
    function filter() {
      try {
        matches = filterRows(data.rows, status.value, category.value, search.value);
      } catch (error) {
        search.setAttribute('aria-invalid', 'true');
        summary.textContent = error.message + ' Showing previous results.';
        return;
      }
      search.removeAttribute('aria-invalid');
      show(0);
    }
    show(0);
    return grid;
  }

  function artifacts(parent, report, action, save) {
    const section = add(parent, 'section', null, 'inc-artifacts');
    const bar = add(section, 'div', null, 'inc-line');
    add(bar, 'h3', 'Case artifacts');
    if (!report) {
      add(bar, 'span', 'No case attached to this report.', 'ws-secondary');
      return;
    }
    let available;
    try {
      const all = new Set(report.sources.map(s => s.citation));
      if (report.format !== 'cc-case-export/1' || all.size !== report.sources.length) throw new Error();
      available = selection(report, all);
    } catch {
      add(bar, 'span', 'Case unavailable. Check the artifact references and hashes.', 'ws-warning');
      return;
    }
    const selected = new Set();
    const summary = add(bar, 'span');
    summary.setAttribute('role', 'status');
    const updateExport = action(bar, 'export', (button, command) => {
      const output = selection(available, selected);
      save(button, command, 'cc-incident-artifacts.json', JSON.stringify(output, null, 2),
        output.sources.map(item => item.kind + ' · ' + item.status + ' · SHA-256 ' + item.sha256));
    });
    add(section, 'p', 'Export includes selected references and recorded hashes. ' +
      'Only verified artifacts contribute findings. Attachment files stay separate.', 'ws-secondary');
    function refresh() {
      const { sources, findings } = selection(available, selected);
      summary.textContent = sources.length + ' selected · ' + findings.length +
        (findings.length === 1 ? ' finding' : ' findings');
      updateExport(!selected.size && 'Select at least one artifact.');
    }
    const status = { verified: 'Verified', missing: 'Missing attachment', changed: 'Changed attachment' };
    for (const item of available.sources) {
      const label = add(section, 'label', null, 'inc-artifact');
      const box = add(label, 'input');
      box.type = 'checkbox';
      box.onchange = () => {
        if (box.checked) selected.add(item.citation);
        else selected.delete(item.citation);
        refresh();
      };
      add(label, 'strong', item.kind);
      const verified = item.status === 'verified';
      add(label, 'span', status[item.status], verified ? 'ws-valid' : 'ws-warning');
      add(label, 'code', 'SHA-256 ' + item.sha256);
    }
    refresh();
  }

  function mount(host, context) {
    const page = add(host, 'section', null, 'incidents');
    const doc = host.ownerDocument;
    page.setAttribute('aria-label', 'Incidents');
    if (!host.closest('[data-workspace]')) page.dataset.workspace = '';
    const { documentId } = context;
    let current, pending, grid, url, destroyed = false;

    function release() {
      pending?.abort();
      pending = null;
      grid?.destroy();
      grid = null;
      page.querySelector('dialog[open]')?.close();
      if (url) URL.revokeObjectURL(url);
      url = null;
    }

    function update(state) {
      if (destroyed || state.documentId !== documentId || !count(state.revision) ||
          state.revision <= (current?.revision ?? -1)) return;
      release();
      current = state;
      page.replaceChildren();
      const { fixture, registry, revision } = state;
      const title = add(page, 'div', null, 'inc-title inc-line');
      add(title, 'h2', 'Incidents – local report');
      const status = add(title, 'strong', '', 'ws-warning');
      status.setAttribute('role', 'status');
      const notice = text => { status.textContent = text; };
      if (state.denied || fixture?.status === 'denied' || !catalog.roles.includes(state.role)) {
        return notice('Access denied. Check permissions.');
      }
      if (!registry || !state.capabilities?.fixture || fixture?.synthetic !== true) {
        return notice('Incidents unavailable. Open a synthetic fixture.');
      }
      if (fixture.documentId !== documentId || fixture.revision !== revision || fixture.status === 'stale') {
        return notice('Stale report. Reopen the fixture.');
      }
      const reason = name => registry.reason('incidents.' + name, state);
      const resolve = name => registry.resolve({ id: 'incidents.' + name, documentId, revision,
        registryRevision: registry.revision, request: {} }, state);
      if (reason('view')) return notice(reason('view'));
      add(title, 'span', 'Synthetic fixture · Offline', 'ws-warning');
      if (fixture.status === 'loading') return notice('Loading report…');
      if (fixture.status === 'failed') return notice('Import failed. Reopen the fixture.');
      if (fixture.status === 'unavailable') return notice('Report unavailable. Choose another fixture.');

      function action(parent, name, run) {
        const item = registry.commands.find(c => c.id === 'incidents.' + name);
        const button = add(parent, 'button', item?.label || 'Unavailable');
        button.type = 'button';
        const risk = item?.confirmation === 'required' && item.dangerClass.join(' · ');
        if (risk) {
          add(button, 'span', risk, 'ws-warning ws-status').setAttribute('aria-hidden', 'true');
        }
        const setDisabled = why => {
          disable(button, reason(name) || why);
          if (risk && !button.disabled) button.setAttribute('aria-description', risk + ' a local JSON file.');
        };
        setDisabled();
        button.onclick = () => {
          if (current !== state || !button.isConnected || reason(name)) return;
          run(button, resolve(name));
        };
        return setDisabled;
      }

      const controls = add(page, 'div', null, 'inc-line');
      const input = registry.commands.find(c => c.id === 'incidents.import');
      const chooser = add(add(controls, 'label', input?.label || 'Import unavailable'), 'input');
      chooser.type = 'file';
      chooser.accept = '.jsonl,application/octet-stream';
      disable(chooser, reason('import') || (!state.fetch || !state.csrf) && 'Import adapter unavailable.');
      action(controls, 'clear', reset);
      const message = add(page, 'p', '', 'ws-secondary');
      message.setAttribute('role', 'status');
      const content = add(page, 'div', null, 'inc-content');
      const preview = add(page, 'section', null, 'inc-preview');
      add(preview, 'h3', 'Full report preview');
      const raw = add(preview, 'pre');
      raw.tabIndex = 0;
      raw.setAttribute('aria-label', 'Full report preview');
      let data;
      const setPreview = action(controls, 'preview', () => {
        raw.textContent = data.original;
        preview.hidden = false;
        raw.focus();
      });
      const setDownload = action(controls, 'download', (button, command) => {
        save(button, command, 'cc-incident-report.json', data.original,
          ['Full redacted report · SHA-256 of input ' + data.report.report_identity.file_sha256]);
      });

      function save(opener, command, filename, text, scope) {
        const dialog = add(page, 'dialog');
        dialog.setAttribute('aria-label', command.label);
        add(dialog, 'h2', command.label + ' · ' + command.dangerClass.join(' · '));
        add(dialog, 'p', 'Save ' + filename + ' on this computer. Synthetic fixture · Revision ' + revision);
        for (const line of scope) add(dialog, 'p', line, 'ws-data');
        const bar = add(dialog, 'div', null, 'inc-line');
        const stop = add(bar, 'button', 'STOP ALL', 'ws-danger');
        const cancel = add(bar, 'button', 'Cancel');
        const accept = add(bar, 'button', command.label);
        const close = () => dialog.close();
        doc.addEventListener('cancelConfirmation', close);
        page.addEventListener('change', close);
        dialog.onclose = () => {
          doc.removeEventListener('cancelConfirmation', close);
          page.removeEventListener('change', close);
          dialog.remove();
          if (opener.isConnected) opener.focus();
        };
        stop.onclick = () => {
          close();
          doc.getElementById('stop-all')?.click();
        };
        cancel.onclick = close;
        accept.onclick = () => {
          if (!dialog.open || current !== state || !opener.isConnected || opener.disabled) return;
          close();
          if (registry.reason(command.id, state)) return;
          if (url) URL.revokeObjectURL(url);
          const link = doc.createElement('a');
          url = URL.createObjectURL(new Blob([text], { type: 'application/json' }));
          link.href = url;
          link.download = filename;
          link.click();
          message.textContent = 'Download requested for ' + filename + '.';
        };
        dialog.showModal();
        cancel.focus();
      }

      function reset() {
        release();
        data = null;
        chooser.value = '';
        content.replaceChildren();
        preview.hidden = true;
        raw.textContent = '';
        setPreview('Choose a report first.');
        setDownload('Choose a report first.');
        notice('empty');
        message.textContent = 'Choose a synthetic incidents.jsonl file up to 2 MiB. ' +
          'The importer reads its bytes once. Source authenticity is unknown.';
      }

      function display(result, caseReport) {
        data = result;
        const { coverage: c, report_identity: file } = data.report;
        notice(c.total_lines ? 'ready' : 'empty');
        setPreview();
        setDownload();
        message.textContent = 'Preview and download include the full redacted report. Filters affect only the table.';
        const coverage = add(content, 'section', null, 'inc-coverage');
        const line = add(coverage, 'div', null, 'inc-line');
        add(line, 'h3', 'File coverage');
        add(line, 'span', file.file_bytes + ' bytes');
        add(line, 'code', 'SHA-256 ' + file.file_sha256);
        const numbers = add(coverage, 'div', null, 'inc-line');
        for (const [label, value] of [['lines processed', c.total_lines], ['admitted', c.admitted],
          ['blank', c.blank], ['unsupported', c.unsupported], ['malformed', c.malformed]]) {
          add(numbers, 'span', value + ' ' + label);
        }
        if (c.truncated) add(coverage, 'p', 'TRUNCATED · ' + c.truncation_reason, 'ws-warning');
        if (!c.admitted) add(coverage, 'p',
          'No admitted events. This is not an all-clear. Check coverage and rejected lines.', 'ws-warning');
        add(coverage, 'p', 'Source authenticity unknown. Global ordering unsupported across clocks.', 'ws-secondary');
        grid = findings(content, data, state, action);
        artifacts(content, caseReport, action, save);
      }

      chooser.onchange = async () => {
        const file = chooser.files[0];
        if (!file || current !== state || reason('import')) return;
        resolve('import');
        reset();
        const controller = new AbortController();
        pending = controller;
        notice('loading');
        message.textContent = 'Reading the selected report…';
        try {
          const result = await importFile(state, file, controller.signal);
          if (pending === controller) display(result);
        } catch (error) {
          if (pending !== controller) return;
          reset();
          notice('failed');
          message.textContent = error.message;
        } finally {
          if (pending === controller) pending = null;
        }
      };

      reset();
      if (fixture.reportText != null) {
        let result;
        try { result = parseReport(fixture.reportText); } catch {
          notice('failed');
          message.textContent = 'Malformed report. Choose another file.';
          return;
        }
        display(result, fixture.caseReport);
      }
    }

    update(context);
    return { update, destroy() {
      destroyed = true;
      release();
      page.remove();
    } };
  }

  const api = { version: 1, catalog, mount, parseReport, filterRows, importFile, selection };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCIncidents = api;
})(globalThis);
