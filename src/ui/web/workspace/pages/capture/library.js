(function (root) {
  'use strict';

  const pageSize = 20;
  const states = { stopped: 'Closed', incomplete: 'Interrupted', running: 'Running',
    waiting: 'Waiting', stopping: 'Stopping', discarded: 'Discarded' };
  const origins = { import: 'Imported', live: 'Recorded', recovered: 'Recovered' };
  const outcomes = { pending: 'Pending', retry: 'Retry needed', auth: 'Authentication needed',
    done: 'Uploaded', duplicate: 'Duplicate', rejected: 'Rejected', nothing: 'Nothing to upload' };
  const alignment = { aligned: 'Aligned', missing_pair: 'Missing annotation file',
    rate_mismatch: 'Sample rates differ', unknown_phone_time: 'Unknown start time' };
  const formats = { wigle: 'WiGLE', summary: 'Summary', csv: 'CSV', geojson: 'GeoJSON',
    kml: 'KML', gpx: 'GPX', json: 'JSON', aircraft: 'Aircraft ZIP', mesh: 'Mesh ZIP' };
  const scanNote = 'An active scan sends probe requests from this computer or scanner nodes.';
  const copies = 'Copies already sent to a service will remain there.';
  const count = n => Number.isSafeInteger(n) && n >= 0 ? n.toLocaleString('en-US') : 'Unknown';
  const label = (labels, key) => Object.hasOwn(labels, key) ? labels[key] : 'Unknown';

  function sessionInfo(session) {
    const closed = ['stopped', 'incomplete'].includes(session.state);
    const boards = session.sources?.some(s => s.family === 'board' && s.via === 'boards');
    const options = { ...formats };
    for (const part of session.parts || []) {
      if (part.kind === 'wigle') options['wigle:' + part.index] = 'WiGLE part ' + part.index;
    }
    return {
      state: label(states, session.state), origin: label(origins, session.origin),
      closed, boards, options, resume: closed && ['live', 'recovered'].includes(session.origin)
    };
  }

  function selectionReason(files, confirmed) {
    if (!files.length) return 'Choose at least one supported file.';
    if (new Set(files.map(f => f.name.toLowerCase())).size !== files.length) {
      return 'Save files with the same name in separate sessions.';
    }
    if (files.some(f => f.changed) && !confirmed) return 'Review and confirm the changed files.';
    return '';
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const { documentId } = context;
    const page = add(host, 'section', '', 'capture-library');
    page.setAttribute('aria-label', 'Capture library');
    if (!host.closest('[data-workspace]')) page.dataset.workspace = '';
    let current, registry, data, pending, destroyed = false;
    const buttons = new Map();

    function add(parent, tag, text, cls) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      if (cls) node.className = cls;
      parent.append(node);
      return node;
    }
    const line = parent => add(parent, 'div', '', 'lib-line');
    const note = (parent, text) => add(parent, 'p', text, 'ws-secondary');
    function status(parent, name, message = '') {
      const result = add(parent, 'p', message, 'lib-result');
      result.setAttribute('role', 'status');
      result.setAttribute('aria-label', name);
      return result;
    }
    function input(parent, title, type = 'text', value = '') {
      const field = add(add(parent, 'label', title), 'input');
      field.type = type;
      field.autocomplete = 'off';
      field.spellcheck = false;
      field.value = value;
      return field;
    }
    function choices(select, options, empty) {
      select.replaceChildren();
      for (const [value, text] of Object.entries(options)) add(select, 'option', text).value = value;
      select.disabled = !select.options.length;
      if (select.disabled) add(select, 'option', empty).value = '';
    }
    function select(parent, title, options, empty) {
      const control = add(add(parent, 'label', title), 'select');
      choices(control, options, empty);
      return control;
    }

    function cancelConfirmation() {
      if (!pending) return;
      const { dialog, opener } = pending;
      pending = null;
      dialog.close();
      dialog.remove();
      opener.focus();
    }

    function review(opener, item, description, accept) {
      const dialog = add(page, 'dialog', '', 'lib-review');
      dialog.setAttribute('aria-label', description.title || item.label);
      pending = { dialog, opener };
      const stop = add(dialog, 'button', 'STOP ALL', 'emergency');
      stop.onclick = () => {
        cancelConfirmation();
        context.stopAll();
      };
      add(dialog, 'h2', description.title || item.label);
      note(dialog, 'Synthetic preview · Revision ' + current.revision + ' · ' + item.dangerClass.join(' · '));
      add(dialog, 'p', description.detail);
      note(dialog, 'This simulation affects only the preview. No files or devices will change.');
      const actions = line(dialog);
      const cancel = add(actions, 'button', 'Cancel');
      cancel.autofocus = true;
      cancel.onclick = cancelConfirmation;
      const confirm = add(actions, 'button', description.verb || item.label, 'ws-danger');
      confirm.onclick = () => {
        if (pending?.dialog !== dialog) return;
        cancelConfirmation();
        accept();
      };
      dialog.oncancel = event => {
        event.preventDefault();
        cancelConfirmation();
      };
      dialog.onkeydown = event => {
        if (event.key !== 'Tab') return;
        if (event.shiftKey && doc.activeElement === stop || !event.shiftKey && doc.activeElement === confirm) {
          event.preventDefault();
          (event.shiftKey ? confirm : stop).focus();
        }
      };
      dialog.showModal();
      cancel.focus();
    }

    function disable(button, reason) {
      const message = button.title || reason;
      button.disabled = !!message;
      if (message) button.setAttribute('aria-description', message);
      else button.removeAttribute('aria-description');
    }

    function command(parent, key, run, draft = () => ({}), describe) {
      const id = 'library.' + key;
      const item = registry.commands.find(c => c.id === id && c.page === 'library');
      const button = add(parent, 'button', item?.label || 'Unavailable');
      button.type = 'button';
      button.dataset.command = id;
      if (!item || !item.roles.includes(current.role)) {
        button.hidden = true;
        return button;
      }
      const required = item.confirmation === 'required';
      if (required) add(button, 'span', item.dangerClass.join(' · '), 'ws-danger ws-status');
      const blocked = registry.reason(id, current) ||
        (required && (!describe || !context.stopAll) ? 'Review unavailable.' : '');
      button.title = blocked || '';
      disable(button);
      button.onclick = () => {
        if (destroyed || pending || button.disabled || !page.contains(button)) return;
        const request = draft();
        if (!request) return;
        const event = { id, documentId, revision: current.revision, registryRevision: registry.revision, request };
        if (registry.resolve(event, current) !== item) return;
        if (!required) return run(request);
        review(button, item, describe(request), () => {
          if (button.disabled || !page.contains(button) || registry.reason(id, current) ||
              JSON.stringify(request) !== JSON.stringify(draft())) return;
          registry.resolve(event, current);
          run(request);
        });
      };
      return button;
    }

    function filesPanel(panel) {
      const sessions = data.sessions?.rows;
      const header = line(panel);
      add(header, 'h2', 'Session library');
      const range = status(header, 'Session range');
      let offset = 0;
      function move(cursor) {
        offset = cursor;
        render();
        list.querySelector('summary')?.focus();
      }
      const prev = add(header, 'button', 'Previous');
      const next = add(header, 'button', 'Next');
      prev.onclick = () => move(offset - pageSize);
      next.onclick = () => move(offset + pageSize);
      note(panel, 'Files stay local until you choose a transfer. ' + copies);
      const list = add(panel, 'div', '', 'lib-sessions');
      function render() {
        list.replaceChildren();
        const rows = sessions?.slice(offset, offset + pageSize);
        disable(prev, !offset && 'First page.');
        disable(next, (!rows || offset + pageSize >= sessions.length) && 'No more sessions.');
        range.textContent = !rows ? 'Sessions unavailable. Refresh the snapshot.' :
          !rows.length ? 'No sessions saved. Preview an import.' :
          (offset + 1) + '–' + (offset + rows.length) + ' of ' + sessions.length;
        for (const session of rows || []) showSession(list, session);
      }
      render();
      const logs = data.logs;
      const logPane = add(panel, 'details');
      add(logPane, 'summary', 'Application logs · ' + count(logs?.files?.length));
      if (!logs?.files) note(logPane, 'Log list unavailable. Refresh the snapshot.');
      else {
        if (logs.elsewhere) note(logPane, 'The application writes logs elsewhere.');
        if (logs.full) add(logPane, 'p', 'Log storage full · ' + count(logs.not_written) + ' unwritten', 'ws-warning');
        for (const log of logs.files) {
          add(logPane, 'p', [log.name, count(log.size) + ' bytes',
            log.current ? 'Writing' : 'Closed', time(log.written)].join(' · '), 'ws-data');
        }
      }
      return () => { offset = 0; render(); };
    }

    function time(seconds) {
      return Number.isFinite(seconds) ? new Date(seconds * 1000).toUTCString() : 'Unknown';
    }

    function showSession(list, session) {
      const info = sessionInfo(session);
      const details = add(list, 'details');
      const summary = add(details, 'summary');
      const heading = add(summary, 'span', '', 'lib-summary');
      add(heading, 'strong', session.name || session.id);
      add(heading, 'span', info.state, session.state === 'incomplete' ? 'ws-warning' : '');
      add(heading, 'span', info.origin, 'ws-secondary');
      add(heading, 'span', count(session.counts?.rows) + ' rows', 'ws-number ws-data');
      const body = add(details, 'div', '', 'lib-body');
      note(body, 'Session ' + session.id + ' · ' + count(session.counts?.dropped) + ' dropped');
      for (const warning of session.warnings || []) add(body, 'p', warning.text, 'ws-warning');
      if (typeof session.outcomes === 'string') note(body, session.outcomes);
      if (info.boards) {
        const results = add(body, 'details');
        add(results, 'summary', 'Board results');
        if (!session.boards?.length) note(results, 'Board results unavailable.');
        for (const board of session.boards || []) {
          const state = !board.started ? 'Start failed' : board.stale ? 'Silent for ' + count(board.silent_s) + ' s' : 'Started';
          add(results, 'p', [board.port, state, 'Wi-Fi ' + count(board.wifi), 'BLE ' + count(board.ble),
            'Classic BT ' + count(board.bt), 'First sightings ' + count(board.firsts), time(board.first_at)].join(' · '));
        }
      }
      for (const file of session.parts || []) showFile(body, session, 'parts', file, info.closed);
      for (const file of session.files || []) showFile(body, session, 'originals', file, info.closed);
      if (!info.closed) return note(body, 'File actions require a closed or interrupted session.');
      if (current.role !== 'operator') return;
      const tools = line(body);
      const result = status(body, 'Session result');
      const ref = () => ({ session: session.id });
      if (info.resume) {
        const resume = command(tools, 'resume', () => {
          result.textContent = 'Simulated resume request · ' + session.id + ' · Run state unknown.';
        }, ref, () => ({ detail: 'Resume ' + session.id + ' with the saved sources. ' + scanNote }));
        if (info.boards && !(current.capabilities.madeHere && current.capabilities.localOnly)) {
          resume.title = 'Resume with the selected boards on the local computer.';
          disable(resume);
          note(body, resume.title);
        }
        note(body, scanNote);
      }
      const format = select(tools, 'Format', info.options);
      command(tools, 'download', request => {
        result.textContent = 'Simulated download · ' + info.options[request.format] + ' · ' + session.id;
      }, () => ({ ...ref(), format: format.value }), request => ({
        detail: 'Download ' + session.id + ' as ' + info.options[request.format] + '. This may include locations.'
      }));
      command(tools, 'erase', () => {
        result.textContent = 'Simulated deletion · ' + session.id + ' and all files retained.';
      }, ref, () => ({ title: 'Permanently delete local drive', verb: 'Delete drive',
        detail: 'Delete ' + session.id + ' and all its files? ' + copies }));
    }

    function showFile(parent, session, group, file, closed) {
      const name = file.filename || file.name;
      const box = add(parent, 'div', '', 'lib-file');
      const row = line(box);
      add(row, 'strong', name, 'ws-data');
      add(row, 'span', [file.kind, file.state || 'Imported', count(file.rows ?? file.rows_ok) + ' rows',
        count(file.bytes) + ' bytes'].join(' · '));
      if (file.rows_bad) add(box, 'p', count(file.rows_bad) + ' damaged rows', 'ws-warning');
      if (file.pair) note(box, 'Recording pair · ' + label(alignment, file.pair.alignment) +
        ' · ' + count(file.pair.header?.sample_rate) + ' Hz · ' + count(file.pair.annotations?.length) + ' annotations');
      note(box, file.privacy === 'shareable' ? 'Shareable format · Transfer requires a separate choice.' :
        'Local only · Ineligible for upload.');
      if (file.sha256) add(box, 'code', 'SHA-256 ' + file.sha256);
      const receipts = session.outcomes?.[name];
      if (!receipts) note(box, 'Upload history unknown.');
      else if (!Object.keys(receipts).length) note(box, 'No upload recorded.');
      else for (const [service, result] of Object.entries(receipts)) {
        add(box, 'p', [service, label(outcomes, result.state), result.detail,
          result.ref && 'Receipt ' + result.ref, time(result.time)].filter(Boolean).join(' · '));
      }
      if (!closed || file.state === 'active' || current.role !== 'operator') return;
      const message = status(box, 'File result');
      const ref = () => ({ session: session.id, group, file: name });
      const target = session.id + ' / ' + group + ' / ' + name;
      command(row, 'file', () => {
        message.textContent = 'Simulated download · ' + name;
      }, ref, () => ({ detail: 'Download a local copy of ' + target + '?' }));
      command(row, 'eraseFile', () => {
        message.textContent = 'Simulated deletion · ' + name + ' retained.';
      }, ref, () => ({ title: 'Permanently delete local file', verb: 'Delete file',
        detail: 'Delete ' + target + '? ' + copies }));
    }

    function logsPanel(panel) {
      add(panel, 'h2', 'Open a wardrive log');
      note(panel, 'Preview WiGLE CSV, ESP32-DIV CSV, Kismet NetXML or a Kismet database. Nothing is saved or uploaded.');
      const logs = data.surveys || [];
      const fields = line(panel);
      const path = input(fields, 'Full local file path', 'text',
        registry.reason('library.open', current) ? '' : logs[0]?.path || '');
      const find = () => logs.find(log => log.path === path.value);
      const browse = command(fields, 'browse', () => {
        path.value = logs[(logs.indexOf(find()) + 1) % logs.length]?.path || '';
        reset();
      });
      browse.hidden = current.host === 'browser' || browse.hidden;
      const open = command(fields, 'open', () => {
        reset();
        const log = find();
        const rejected = log.rejected_rows?.length ? ' · Rejected rows ' + log.rejected_rows.join(', ') : '';
        survey.textContent = log.ok ? [log.format, count(log.count) + ' unique points',
          count(log.rejected) + ' rejected rows'].join(' · ') + rejected +
          (log.skipped_oversize ? ' · ' + count(log.skipped_oversize) + ' over 64 KiB' : '') :
          log.message || 'Could not open the log. Choose another sample.';
      }, logRef);
      const survey = status(panel, 'Survey result');
      note(panel, 'Use the sample paths only. Text limit 16 MiB, database limit 256 MiB. Logs above 5,000 unique points are refused.');
      note(panel, 'Row numbers start at 1 after headers and skip blank lines. Close Kismet first. The reader checks up to 100,000 Wi-Fi rows and skips records over 64 KiB.');
      add(panel, 'h3', 'WiGLE CSV summary and coverage');
      const controls = line(panel);
      const nodes = input(controls, 'Nodes to plan for', 'number', '3');
      nodes.min = 1;
      nodes.max = 5000;
      command(controls, 'analyze', request => {
        reset();
        const log = find();
        const report = log.analyses?.[request.nodes];
        if (!report?.ok) {
          analysis.textContent = report?.message || 'No analysis for this sample. Choose a WiGLE CSV and a supported node count.';
          return;
        }
        const s = report.summary;
        analysis.textContent = 'Networks ' + count(s.networks) + ' · With GPS ' + count(s.with_gps) +
          ' · Mappable points ' + count(report.count);
        note(output, ['Open ' + count(s.open), 'WPA ' + count(s.wpa), 'WEP ' + count(s.wep),
          'Other or unknown ' + count(s.other),
          '2.4 GHz ' + count(s.band_24ghz), '5 GHz ' + count(s.band_5ghz)].join(' · '));
        if (s.rssi_strongest != null) note(output, 'Signal range ' + s.rssi_weakest + ' to ' + s.rssi_strongest + ' dBm');
        if (s.top_channels?.length) note(output, 'Busiest channels · ' +
          s.top_channels.map(([channel, n]) => 'ch' + channel + ' (' + count(n) + ')').join(', '));
        add(output, 'h3', 'Channel coverage plan');
        add(output, 'pre', report.plan || 'Unknown');
        if (!report.count || !report.digest) return note(output, 'Exports require verified data and a point with a location.');
        const risk = 'Exports include network names, addresses and locations.';
        note(output, risk);
        const actions = line(output);
        const saved = status(output, 'Save result');
        for (const format of ['KML', 'GPX', 'GeoJSON']) {
          command(actions, 'save' + format, () => {
            saved.textContent = 'Simulated local export · ' + format;
          }, () => ({ log: log.id, digest: report.digest }), () => ({
            detail: 'Save ' + log.id + ' as ' + format + '? ' + risk
          }));
        }
      }, () => {
        const log = logRef();
        if (!log) return;
        if (!Number.isInteger(nodes.valueAsNumber) || !nodes.checkValidity()) {
          analysis.textContent = 'Enter a whole number from 1 to 5,000.';
          nodes.focus();
          return;
        }
        return { ...log, nodes: nodes.valueAsNumber };
      });
      const analysis = status(panel, 'File analysis status');
      const output = add(panel, 'div', '', 'lib-body');
      function reset() {
        survey.textContent = analysis.textContent = '';
        output.replaceChildren();
      }
      function logRef() {
        const log = find();
        if (log) return { log: log.id };
        reset();
        survey.textContent = 'Unknown file. Use a sample path.';
        path.focus();
      }
      path.oninput = nodes.oninput = reset;
      path.onkeydown = event => {
        if (event.key === 'Enter' && !event.isComposing && !event.ctrlKey && !event.altKey && !event.metaKey) {
          event.preventDefault();
          open.click();
        }
      };
    }

    function trailsPanel(panel) {
      add(panel, 'h2', 'Drive trails');
      const trails = new Map((data.trails || []).map(t => [t.name, t.points]));
      let loaded;
      command(panel, 'list', () => {
        choices(session, Object.fromEntries((data.sessions?.rows || []).map(s => [s.id, s.id + ' · ' + sessionInfo(s).state])), 'No sessions');
        choices(saved, Object.fromEntries([...trails.keys()].map(name => [name, name])), 'No saved trails');
        disable(load, session.disabled && 'No sessions.');
        disable(open, saved.disabled && 'No saved trails.');
        result.textContent = 'Sample lists updated.';
      });
      const first = line(panel);
      const session = select(first, 'Drive session', {}, 'List sessions first');
      const load = command(first, 'snapshot', ({ session }) => {
        const track = data.tracks?.find(track => track.session === session);
        display(session, track?.points.map(p => [p.lat, p.lon]), track?.total, '');
      }, () => ({ session: session.value }));
      const second = line(panel);
      const saved = select(second, 'Saved trail', {}, 'List trails first');
      const open = command(second, 'trail', ({ name }) => {
        display(name, trails.get(name), trails.get(name)?.length, name);
      }, () => ({ name: saved.value }));
      const summary = status(panel, 'Trail summary', 'No trail loaded.');
      const preview = add(panel, 'details');
      add(preview, 'summary', 'View coordinates');
      const coordinates = add(add(preview, 'label', 'Latitude, longitude'), 'textarea');
      coordinates.readOnly = true;
      coordinates.rows = 6;
      const tools = line(panel);
      const name = input(tools, 'Trail name');
      name.maxLength = 80;
      const save = command(tools, 'saveTrail', request => {
        trails.set(request.name, loaded.points);
        choices(saved, Object.fromEntries([...trails.keys()].map(value => [value, value])), 'No saved trails');
        saved.value = request.name;
        disable(open);
        result.textContent = 'Saved in preview · ' + request.name + ' · ' + loaded.points.length + ' points.';
      }, () => {
        const value = name.value.trim();
        if (!value || value.length > 80) {
          result.textContent = 'Enter a trail name up to 80 characters long.';
          return;
        }
        return { source: loaded.source, name: value, replace: trails.has(value) };
      }, request => ({
        title: request.replace ? 'Replace the saved trail' : 'Save trail',
        verb: request.replace ? 'Replace trail' : 'Save trail',
        detail: (request.replace ? 'Replace ' : 'Save ') + request.name + ' with ' + loaded.points.length +
          ' GPS points from ' + request.source + '?'
      }));
      tools.hidden = save.hidden;
      note(panel, 'Trails stay on this computer. Use up to 80 characters and 5,000 points. Files over 1 MiB cannot open.');
      const result = status(panel, 'Trail result');
      preview.hidden = name.disabled = true;
      disable(load, 'List sessions first.');
      disable(open, 'List trails first.');
      disable(save, 'Load a trail first.');
      function display(source, points, total, title) {
        const valid = points?.length > 0 && points.length <= 5000;
        loaded = valid ? { source, points } : null;
        name.disabled = preview.hidden = !valid;
        disable(save, !valid && 'Load a trail first.');
        name.value = valid ? title : '';
        coordinates.value = valid ? points.map(pair => pair.join(', ')).join('\n') : '';
        summary.textContent = !valid ? 'No trail loaded.' : source + ' · ' +
          (total > points.length ? 'Sampled track · ' + points.length + ' of ' + total + ' GPS fixes' :
            points.length + ' points');
        result.textContent = valid ? 'Sample trail loaded.' : 'No usable GPS track. Choose another session or trail.';
      }
    }

    function importsPanel(panel, refreshFiles) {
      add(panel, 'h2', 'Import files');
      note(panel, 'Select sample files to preview. Saving groups them in one local session. No data is shared.');
      const samples = data.imports || [];
      const picker = line(panel);
      const chosen = select(picker, 'Choose files', Object.fromEntries(samples.map(f => [f.id, f.name])), 'No samples');
      chosen.multiple = true;
      command(picker, 'choose', ({ selection }) => {
        const ids = new Set(JSON.parse(selection));
        stage(samples.filter(f => ids.has(f.id)));
      }, () => ({ selection: JSON.stringify(Array.from(chosen.selectedOptions, o => o.value)) }));
      const paths = line(panel);
      const folder = input(paths, 'Local folder path', 'text',
        registry.reason('library.folder', current) ? '' : data.folder?.path || '');
      command(paths, 'folder', () => {
        stage(data.folder.files);
        result.textContent = count(data.folder.files.length) + ' files found · ' + count(data.folder.skipped) + ' skipped.';
      }, () => {
        if (folder.value && folder.value === data.folder?.path) return { folder: data.folder.id };
        result.textContent = 'Unknown folder. Use the sample folder.';
      });
      const result = status(panel, 'Import status');
      const preview = add(panel, 'div', '', 'lib-body');
      const items = add(preview, 'div');
      const name = input(preview, 'Session name');
      name.maxLength = 64;
      name.placeholder = 'Local import';
      const changed = input(preview, 'Save changed files in this new session', 'checkbox');
      const warning = add(preview, 'p', '', 'ws-warning');
      const actions = line(preview);
      let staged = [], serial = 0;
      const selected = () => staged.filter(f => f.selected);
      const save = command(actions, 'import', request => {
        const files = selected();
        const id = 'sample-import-' + ++serial;
        data.sessions.rows.unshift({ id, name: request.name, state: 'stopped', origin: 'import', files,
          counts: { rows: files.reduce((sum, file) => sum + file.rows_ok, 0) } });
        refreshFiles();
        staged = staged.filter(f => !files.some(saved => saved.sha256 === f.sha256));
        name.value = '';
        stage([]);
        result.textContent = 'Saved in preview · ' + id + '. Open Files to review.';
      }, () => ({ name: name.value.trim() || name.placeholder, changed: changed.checked,
        selection: JSON.stringify(selected().map(f => f.id)) }), request => ({
          detail: 'Create ' + request.name + ' from ' + selected().map(f => f.name).join(', ') +
            (request.changed ? ' including changed files?' : '?')
        }));
      command(actions, 'clear', () => {
        staged = [];
        name.value = '';
        stage([]);
        result.textContent = 'Preview cleared.';
        chosen.focus();
      });
      function updateSelection() {
        const files = selected();
        changed.parentElement.hidden = !files.some(f => f.changed);
        const reason = selectionReason(files, changed.checked);
        warning.textContent = !data.sessions?.rows ? 'Session library unavailable.' : reason;
        disable(save, warning.textContent);
      }
      changed.onchange = updateSelection;
      function stage(files) {
        staged.push(...files.map(f => ({ ...f, selected: true })));
        preview.hidden = !staged.length;
        items.replaceChildren();
        changed.checked = false;
        const saved = (data.sessions?.rows || []).flatMap(s => s.files || []);
        const seen = new Set(saved.map(f => f.sha256));
        for (const file of staged) {
          const unsupported = file.kind === 'unknown' || !file.sha256;
          const duplicate = file.duplicate || seen.has(file.sha256);
          if (!unsupported) seen.add(file.sha256);
          if (saved.some(f => f.name.toLowerCase() === file.name.toLowerCase())) file.changed = true;
          const row = line(items);
          const check = input(row, 'Include ' + file.name, 'checkbox');
          check.disabled = duplicate || unsupported;
          check.checked = file.selected = file.selected && !check.disabled;
          check.onchange = () => {
            file.selected = check.checked;
            changed.checked = false;
            updateSelection();
          };
          add(row, 'span', [file.kind, count(file.rows_ok) + ' valid rows', count(file.rows_bad) + ' damaged rows',
            ...(file.notes || [])].join(' · '));
          add(row, 'span', duplicate ? 'Duplicate. Skipped.' : unsupported ? 'Unsupported. Skipped.' :
            file.changed ? 'Changed since last import.' : '', 'ws-warning');
        }
        updateSelection();
        result.textContent = files.length ? 'Review the selected files before saving.' : 'Choose files to preview.';
      }
      preview.hidden = true;
      linkPanel(panel, stage);
    }

    function linkPanel(panel, stage) {
      add(panel, 'h3', 'Handheld setup link');
      note(panel, 'Setup uses plain HTTP. Use only a trusted local network. This preview uses a simulated peer and no credentials.');
      const peer = registry.reason('library.connect', current) ? null : data.peer;
      const fields = line(panel);
      const address = input(fields, 'IPv4 address', 'text', peer?.address || '');
      const port = input(fields, 'Port', 'number', '8642');
      const pin = input(fields, 'PIN', 'password');
      pin.readOnly = true;
      pin.placeholder = 'Simulated PIN';
      const actions = line(panel);
      const connect = command(actions, 'connect', () => {
        transition('connected', 'Simulated connection. Unlock to list sample logs.');
      }, () => {
        if (peer && address.value === peer.address && port.valueAsNumber === peer.port) {
          return { address: address.value, port: port.valueAsNumber };
        }
        message.textContent = 'Unknown peer. Use the sample address and port.';
      }, request => ({ detail: 'Connect to ' + request.address + ' on port ' + request.port + ' over plain HTTP?' }));
      const unlock = command(actions, 'unlock', refresh, () => ({}), () => ({
        detail: 'Unlock the sample peer at ' + peer.address + ' and list its logs. Setup uses plain HTTP.'
      }));
      const reload = command(actions, 'refresh', refresh);
      const disconnect = command(actions, 'disconnect', () => transition('offline', 'Disconnected.'));
      const message = status(panel, 'Link status');
      const logs = add(panel, 'div');
      function transition(state, text) {
        message.textContent = text;
        logs.replaceChildren();
        address.disabled = port.disabled = state !== 'offline';
        disable(connect, state !== 'offline' && 'Already connected.');
        disable(unlock, state === 'offline' ? 'Connect first.' : state === 'listed' && 'Already unlocked.');
        disable(reload, state !== 'listed' && 'Unlock the log list first.');
        disable(disconnect, state === 'offline' && 'Already disconnected.');
      }
      function refresh() {
        transition('listed', count(peer.logs.length) + ' sample logs. A file may still be active. Review it before saving.');
        for (const file of peer.logs) {
          const row = line(logs);
          add(row, 'span', file.name);
          command(row, 'preview', () => {
            stage([file]);
            message.textContent = 'Preview ready. Review the selection above.';
          }, () => ({ log: file.id }));
        }
      }
      transition('offline', peer ? 'Disconnected.' : 'No sample peer available.');
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          current && next.revision <= current.revision) return;
      cancelConfirmation();
      page.replaceChildren();
      if (page.hasAttribute('data-workspace')) {
        page.dataset.theme = next.theme || host.closest('[data-theme]')?.dataset.theme || 'dark';
        page.dataset.density = next.density || host.closest('[data-density]')?.dataset.density || 'default';
      }
      current = { ...next, context: 'document', capabilities: { ...next.capabilities } };
      registry = next.registry || context.registry;
      data = null;
      buttons.clear();
      if (!registry || !['browser', 'webview', 'qtwebengine'].includes(current.host) ||
          current.denied || !['operator', 'viewer'].includes(current.role)) {
        return status(page, 'Library status', 'Access denied. Choose an authorized document.');
      }
      if (next.synthetic !== true || !next.library) {
        return status(page, 'Library status', 'No library preview is available. Open Drive to check saved recordings.');
      }
      data = structuredClone(next.library);
      const bar = line(page);
      const tabs = line(bar);
      tabs.setAttribute('role', 'tablist');
      tabs.setAttribute('aria-label', 'Library');
      add(bar, 'span', 'Synthetic data · Offline preview', 'ws-warning ws-status');
      if (!current.capabilities.madeHere || !current.capabilities.localOnly) {
        note(page, 'Local file and link actions require access on this computer. Some also require local-only mode.');
      }
      const panels = new Map();
      function activate(key) {
        for (const [name, button] of buttons) {
          button.setAttribute('aria-selected', name === key);
          button.tabIndex = name === key ? 0 : -1;
          panels.get(name).hidden = name !== key;
        }
      }
      for (const [key, label] of Object.entries({ files: 'Files', logs: 'Wardrive logs',
        trails: 'Drive trails', imports: 'Import' })) {
        if (current.role !== 'operator' && (key === 'logs' || key === 'imports')) continue;
        const tab = add(tabs, 'button', label);
        tab.onclick = () => activate(key);
        tab.setAttribute('role', 'tab');
        const panel = add(page, 'section', '', 'lib-panel');
        panel.id = 'library-' + documentId + '-' + key;
        tab.setAttribute('aria-controls', panel.id);
        panel.setAttribute('role', 'tabpanel');
        panel.setAttribute('aria-label', tab.textContent);
        buttons.set(key, tab);
        panels.set(key, panel);
      }
      tabs.onkeydown = event => {
        const all = [...buttons.values()];
        const index = all.indexOf(event.target);
        const target = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: all.length - 1 };
        if (!Object.hasOwn(target, event.key)) return;
        event.preventDefault();
        const tab = all[(target[event.key] + all.length) % all.length];
        tab.focus();
        tab.click();
      };
      const refresh = filesPanel(panels.get('files'));
      if (panels.has('logs')) logsPanel(panels.get('logs'));
      if (panels.has('trails')) trailsPanel(panels.get('trails'));
      if (panels.has('imports')) importsPanel(panels.get('imports'), refresh);
      activate('files');
    }

    page.addEventListener('input', cancelConfirmation);
    doc.addEventListener('cancelConfirmation', cancelConfirmation);
    update(context);
    return { update, cancelConfirmation, destroy() {
      destroyed = true;
      cancelConfirmation();
      doc.removeEventListener('cancelConfirmation', cancelConfirmation);
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, sessionInfo, selectionReason });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCLibrary = api;
})(globalThis);
