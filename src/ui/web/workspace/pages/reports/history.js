(function (root) {
  'use strict';

  const pageSize = 10;
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const number = n => count(n) ? n.toLocaleString() : 'Unknown';
  const join = (...parts) => parts.filter(Boolean).join(' · ');
  const topics = new Map([
    ['target.added', 'Target added'], ['target.updated', 'Target updated'],
    ['target.removed', 'Target removed'], ['target.cleared', 'Target list cleared'],
    ['route.refused', 'Rule refused'], ['route.fired', 'Rule fired'],
    ['route.uncertain', 'Rule outcome uncertain'],
  ]);
  const outcomes = new Set(['success', 'sent', 'failed', 'partial', 'unknown', 'skipped', 'held']);
  const tabs = ['history', 'stream', 'activity', 'logs'];
  const labels = { actions: 'Action history', events: 'Target and rule events', stream: 'Cross-Comm bus events' };
  const fileName = name => typeof name === 'string' && /^[a-z0-9_-][a-z0-9_.-]*$/i.test(name);

  function pageOf(log, through = 0, offset = 0, limit = pageSize) {
    if (!count(log?.latest) || !Array.isArray(log.records) || log.kept === false) return null;
    if (log.latest < through) through = 0;
    const retained = log.records.length;
    const visible = log.records.filter(row => row.sequence > through).reverse();
    const start = offset < visible.length ? offset : 0;
    return { through, start, retained, hidden: retained - visible.length, total: visible.length,
      rows: visible.slice(start, start + limit) };
  }

  function chainStatus(check) {
    if (count(check?.records) && check.whole === false && count(check.first_bad) &&
        check.first_bad < check.records) {
      return { tone: 'ws-danger', text: 'Chain check failed at record ' + (check.first_bad + 1) +
        ' of ' + check.records + ', counting from the oldest. Review the original log.' };
    }
    if (check?.whole !== true || check.first_bad !== -1 || !count(check.records) ||
        !count(check.unread) || !count(check.unchecked) ||
        check.unchecked > check.unread || check.unread > check.records) {
      return { tone: 'ws-warning', text: 'Chain status unknown. Refresh the log and check again.' };
    }
    if (check.unread || !check.records) {
      return { tone: 'ws-warning', text: check.records ?
        join('Incomplete check', check.unread + ' unread', check.unchecked + ' unchecked') :
        'No records to check.' };
    }
    return { tone: 'ws-valid', text: 'Chain intact across ' + check.records +
      ' records. A rewritten log can have a valid chain.' };
  }

  function sessionSummary(data) {
    const totals = data?.totals;
    const counts = new Map([['http_command', 0], ['http_broadcast', 0], ['socket_command', 0]]);
    const unavailable = 'Session activity unavailable. Read session activity again.';
    if (data?.schema !== 'cc.session-activity.v1' || data.scope !== 'runtime' ||
        data.observations !== 'writer_returns_only' || data.state !== 'available' ||
        !Array.isArray(data.records) || !totals || typeof totals.saturated !== 'boolean' ||
        ![totals.recorded, totals.evicted, totals.dropped].every(n => count(n) && n <= 2147483647) ||
        data.records.length !== Math.min(64, totals.recorded) ||
        totals.recorded !== totals.evicted + data.records.length) return unavailable;
    for (const [index, record] of data.records.entries()) {
      if (record?.outcome !== 'returned' || !counts.has(record.source) ||
          record.sequence !== totals.evicted + index + 1) return unavailable;
      counts.set(record.source, counts.get(record.source) + 1);
    }
    return join(totals.recorded + ' writes recorded', totals.evicted + ' evicted',
      totals.dropped + ' dropped', totals.saturated && 'Counts saturated',
      'Retained HTTP commands ' + counts.get('http_command'),
      'Broadcast writes ' + counts.get('http_broadcast'), 'Socket commands ' + counts.get('socket_command'));
  }

  const exportActions = new Set(['app_start', 'device_connect', 'device_disconnect', 'board_read',
    'log_cleared', 'log_chain_restarted', 'log_continued', 'activity_log_file_deleted', 'other']);

  function redactedExport(data) {
    const { chain, records, full, omitted, not_written: missed } = data || {};
    if (!Array.isArray(records) || !count(omitted) || typeof full !== 'boolean' ||
        !count(chain?.records) || chain.records !== records.length + omitted ||
        !count(chain.unread) || !count(chain.unchecked) || chain.unchecked > chain.unread ||
        chain.unread > omitted || typeof chain.whole !== 'boolean' ||
        (chain.whole ? chain.first_bad !== -1 || omitted !== chain.unread :
          !count(chain.first_bad) || chain.first_bad >= chain.records) ||
        (missed !== null && missed?.records !== null && !count(missed?.records))) return null;
    const safe = [];
    for (const row of records) {
      if (!exportActions.has(row?.action) || (row.at !== null &&
          (typeof row.at !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)?$/.test(row.at)))) return null;
      const item = { at: row.at, action: row.action };
      for (const key of ['records', 'records_removed', 'repeats']) {
        if (!Object.hasOwn(row, key)) continue;
        if (!count(row[key])) return null;
        item[key] = row[key];
      }
      safe.push(item);
    }
    const { whole, first_bad, unread, unchecked } = chain;
    return { records: safe, chain: { whole, first_bad, unread, unchecked, records: chain.records },
      omitted, full, not_written: missed && { records: missed.records } };
  }

  function displayRow(row, actions) {
    const at = Number.isFinite(row.at) ? new Date(row.at * 1000).toLocaleString() : null;
    const base = { sequence: row.sequence, at };
    if (actions) return { ...base, action: row.action, target: row.target || null, port: row.port || null,
      status: outcomes.has(row.status) ? row.status : 'unknown' };
    return { ...base, topic: topics.get(row.topic) || 'Event',
      event: join(count(row.count) && row.count + ' removed',
        row.words || join(row.rule, row.port, row.type, row.name, row.source),
        Number.isFinite(row.rssi) && row.rssi + ' dBm', row.reason) || null };
  }

  function add(parent, tag, text, style) {
    const node = parent.ownerDocument.createElement(tag);
    if (style) node.className = style;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function status(parent, label, text) {
    const line = add(parent, 'p', text, 'ws-secondary');
    line.setAttribute('role', 'status');
    line.setAttribute('aria-label', label);
    return line;
  }

  function disable(button, reason) {
    if (!reason) return;
    button.disabled = true;
    button.title = reason;
    button.setAttribute('aria-description', reason);
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const page = add(host, 'section', '', 'report-history');
    page.setAttribute('aria-label', 'Reports history');
    const heading = add(page, 'div', '', 'rh-heading');
    const tablist = add(heading, 'div', '', 'rh-line');
    tablist.setAttribute('role', 'tablist');
    tablist.setAttribute('aria-label', 'History views');
    add(heading, 'span', 'Synthetic fixture · Offline', 'ws-warning');
    const notice = status(page, 'History status', '');
    const integrity = add(page, 'div', '', 'rh-line rh-integrity');
    const panel = add(page, 'section');
    panel.setAttribute('role', 'tabpanel');
    const controls = new Map();
    const grids = [];
    const positions = new Map();
    let current = { ...context, revision: -1 }, fixture, dialog, destroyed = false;
    let active = 'history', checked, session, preview;

    function cancelConfirmation() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
    }

    function reset() {
      cancelConfirmation();
      for (const grid of grids) grid.destroy();
      grids.length = 0;
      controls.clear();
      for (const element of [tablist, integrity, panel]) element.replaceChildren();
    }

    function command(parent, key, run, reason, request = {}) {
      const id = 'history.' + key;
      const descriptor = current.registry.commands.find(item => item.id === id);
      if (!descriptor) return null;
      const classes = descriptor.confirmation === 'required' ? descriptor.dangerClass.join(' · ') : '';
      const button = add(parent, 'button', join(descriptor.label, classes), classes && 'ws-danger');
      button.type = 'button';
      disable(button, current.registry.reason(id, current) || reason ||
        (classes && !current.requestStop && 'Emergency control unavailable.'));
      const event = { id, request, documentId: current.documentId, revision: current.revision,
        registryRevision: current.registry.revision };
      button.onclick = () => {
        if (button.disabled || !page.contains(button) || destroyed || dialog) return;
        current.registry.resolve(event, current);
        if (classes) review(button, key, event, classes);
        else run(button);
      };
      controls.set(request.file ? id + '/' + request.file : id, button);
      return button;
    }

    function invoke(id, request = {}) {
      if (!current.registry?.commands.some(item => item.id === id)) return false;
      const button = controls.get(request.file ? id + '/' + request.file : id);
      if (!button || button.disabled || dialog || !page.contains(button)) return false;
      button.click();
      return true;
    }

    function review(opener, key, event, classes) {
      const file = event.request.file;
      const [title, verb, cancel, consequence] = {
        clear: ['Clear the activity log', 'Clear the log', 'Keep it',
          'This removes every activity record. The app tries to record the clear and how many records it removed.'],
        delete: ['Delete older file', 'Delete this older file', 'Keep file',
          'This permanently removes the oldest file and its records. The current file stays.'],
        remove: ['Remove the older application log file', 'Remove', 'Keep file',
          'Removing this file cannot be undone. The current file stays.'],
        download: ['Redacted activity log export', 'Download JSON', 'Cancel export',
          'The export includes times, action types and counts. The chain check covers the original log.'],
      }[key];
      opener.focus();
      const box = add(page, 'dialog');
      dialog = box;
      box.setAttribute('aria-label', title);
      const bar = add(box, 'div', '', 'rh-heading');
      const stop = add(bar, 'button', 'STOP ALL', 'emergency');
      stop.onclick = () => { cancelConfirmation(); current.requestStop(); };
      add(bar, 'h2', title);
      add(box, 'p', join(classes, file || 'Activity Log', 'Revision ' + event.revision), 'ws-danger');
      add(box, 'p', consequence);
      if (key === 'download') add(box, 'pre', JSON.stringify(preview, null, 2));
      const gated = key === 'delete' || key === 'clear';
      if (gated) {
        const label = add(box, 'label', 'Current admin password, or the recovery code');
        const field = add(label, 'input');
        field.type = 'password';
        field.autocomplete = 'off';
        disable(field, 'This preview accepts no credentials.');
      }
      add(box, 'p', 'Simulation only. No credentials are accepted and no files will change.', 'ws-warning');
      const buttons = add(box, 'div', '', 'rh-line');
      const keep = add(buttons, 'button', cancel);
      keep.onclick = cancelConfirmation;
      const confirm = add(buttons, 'button', join(verb, classes), 'ws-danger');
      disable(confirm, gated && fixture.accessProved !== true && 'Local access proof required in the fixture.');
      confirm.onclick = () => {
        if (dialog !== box || confirm.disabled) return;
        current.registry.resolve(event, current);
        cancelConfirmation();
        const result = fixture.results?.[key];
        const messages = {
          log_busy: 'Log busy. Nothing removed.', not_cleared: 'Clear failed. Nothing removed.',
          cleared_in_part: 'Partial clear. Some records may be gone. Refresh to check.',
          not_deleted: 'The file stayed. Refresh files to try again.',
          not_written: 'The change was not recorded.', unconfirmed: 'The write to disk is unconfirmed.',
          written: 'Change recorded.', denied: 'Access denied.', changed: 'The log changed. Review it again.',
          no_such_file: 'File unavailable. Refresh files to check.',
          current: 'The current log file must stay.',
          not_oldest: 'Only the oldest activity file is eligible.',
          no_longer_oldest: 'The oldest file changed. Refresh files and review again.',
          not_here: 'Use the app on the local computer in local-only mode.',
          unknown: 'Outcome unknown. Refresh to check.',
        };
        notice.textContent = join('Simulation', verb, file,
          Object.hasOwn(messages, result) ? messages[result] : 'No changes or downloads made.');
        current.emit?.({ ...event, type: 'simulation', synthetic: true, dangerClass: classes,
          ...(key === 'download' && { redacted: preview }) });
      };
      box.oncancel = e => { e.preventDefault(); cancelConfirmation(); };
      box.showModal();
      keep.focus();
    }

    function table(section, kind, rows, dropped) {
      if (!current.queryFixture || !root.CCGrid) {
        add(section, 'p', 'Grid unavailable. Open a synthetic query session.', 'ws-warning');
        return;
      }
      const actions = kind === 'actions';
      const columns = actions ? [['action', 'Action', 240], ['target', 'Target', 195],
        ['port', 'Device', 144], ['status', 'Status', 144]] :
        [['topic', 'Event', 225], ['event', 'Details', 360 + 240]];
      const fields = [['sequence', 'No.', 44 * 2], ['at', 'Local time', 225], ...columns]
        .map(([id, label, width]) => ({ id, label, width, type: id === 'sequence' ? 'integer' : 'string',
          unit: null, cardinality: 'one', nullable: id !== 'sequence' }));
      const safe = rows.map(row => displayRow(row, actions));
      const form = add(section, 'form', '', 'rh-line rh-filter');
      const filter = add(form, 'input');
      filter.setAttribute('aria-label', 'Filter ' + labels[kind]);
      filter.placeholder = 'Filter this page';
      add(form, 'button', 'Apply');
      const clear = add(form, 'button', 'Clear');
      clear.type = 'button';
      const grid = root.CCGrid.mount(add(section, 'div', '', 'rh-grid'), {
        documentId: current.documentId, revision: current.revision, density: current.density,
        label: labels[kind], table: 'history-' + kind, schemaVersion: 1, rowKey: 'sequence', fields,
        sort: [{ id: 'sequence', direction: 'desc' }],
        post: (url, query) => current.queryFixture(url, query, safe),
        emit(event) {
          if (event.type === 'filterByValue' || event.type === 'addToFilter') {
            filter.value = event.type === 'addToFilter' && filter.value ?
              '(' + filter.value + ') and ' + event.expression : event.expression;
            grid.load({ expression: filter.value });
          } else current.emit?.({ ...event, dropped });
        },
      });
      grids.push(grid);
      form.onsubmit = e => { e.preventDefault(); grid.load({ expression: filter.value }); };
      filter.onkeydown = e => { if (e.key === 'Escape') filter.value = grid.state().expression; };
      clear.onclick = () => { filter.value = ''; grid.load({ expression: '' }); };
    }

    function historyList(kind, log) {
      const section = add(panel, 'section', '', 'rh-section');
      section.setAttribute('aria-label', labels[kind]);
      const line = add(section, 'div', '', 'rh-heading');
      add(line, 'h2', labels[kind]);
      const pos = positions.get(kind);
      const view = pageOf(log, pos?.through, pos?.start, kind === 'stream' ? Infinity : pageSize);
      if (!view) {
        status(section, labels[kind], 'History unavailable. Refresh the fixture to try again.');
        return;
      }
      const { through, start, retained, hidden, total, rows } = view;
      positions.set(kind, { through, start });
      const actions = kind === 'actions', stream = kind === 'stream';
      const dropped = kind === 'events' ?
        log.targets?.dropped + log.rules?.dropped : log.dropped;
      add(line, 'span', join(retained + ' retained', hidden + ' hidden', number(dropped) + ' dropped'),
        hidden || dropped ? 'ws-warning' : 'ws-secondary');
      const bar = add(section, 'div', '', 'rh-line');
      const move = (offset, cutoff, focus) => {
        positions.set(kind, { through: cutoff, start: offset });
        render('history.' + kind + '.' + focus);
      };
      if (!stream) {
        command(bar, kind + '.newer', () => move(start - pageSize, through, 'older'),
          start === 0 && 'This is the newest page.');
        command(bar, kind + '.older', () => move(start + pageSize, through, 'newer'),
          start + rows.length >= total && 'This is the oldest page.');
      }
      command(bar, kind + '.clear', () => move(0, log.latest, 'restore'), !total && 'No visible rows.');
      if (hidden) command(bar, kind + '.restore', () => move(0, 0, 'clear'));
      status(bar, labels[kind] + ' rows', total ?
        (start + 1) + '–' + (start + rows.length) + ' of ' + total + ' · newest first' :
        hidden ? 'No new entries since you cleared this view.' : 'No rows this session.');
      if (kind === 'events') {
        add(section, 'p', ['targets', 'rules'].map(k => join(k === 'targets' ? 'Targets' : 'Rules',
          'limit ' + number(log[k]?.limit), number(log[k]?.dropped) + ' dropped',
          log[k]?.gap && 'gap')).join('   /   '), 'ws-secondary');
      } else if (actions) {
        add(section, 'p', 'Limit ' + number(log.limit) +
          ' actions. Sent means the app wrote to the device. The device result remains unconfirmed. Commands and raw details are omitted.', 'ws-secondary');
      }
      if (total) table(section, kind, rows, dropped);
    }

    function files(log, activity) {
      const section = add(panel, 'section', '', 'rh-section');
      const line = add(section, 'div', '', 'rh-heading');
      add(line, 'h2', activity ? 'Retained activity log files' : 'Application Logs');
      const key = activity ? 'files' : 'logs.refresh';
      command(line, key, () => refresh(key));
      const rows = log?.files;
      const summary = status(section, activity ? 'Retained files status' : 'File list status', '');
      if (!Array.isArray(rows)) {
        summary.textContent = 'File list unavailable. Select Refresh files to try again.';
        return;
      }
      summary.textContent = join(rows.length ? rows.length + ' retained files' : 'No retained files',
        activity && rows.length > 1 && 'Only the oldest file is eligible for deletion.',
        log.full && 'Log full', log.elsewhere && 'The active log is elsewhere.',
        log.not_written && 'Some entries were not written.');
      const list = add(section, 'ul');
      rows.forEach((file, index) => {
        const item = add(list, 'li', '', 'rh-line');
        const latest = file?.current === true || (activity && index === rows.length - 1);
        const valid = fileName(file?.name);
        add(item, 'span', valid ? file.name : 'Name withheld', 'ws-data');
        add(item, 'span', join(number(activity ? file?.bytes : file?.size) + ' bytes',
          latest && 'Current', activity && !index && !latest && 'Oldest'), 'ws-secondary');
        if (!valid || latest) return;
        if (activity && !index && log.storage === 'disk') {
          const verified = file.first === null || (typeof file.first === 'string' && file.first.length > 0);
          command(item, 'delete', null, !verified && 'Refresh to verify the oldest file.',
            { file: file.name, first: file.first ?? '', unreadable: file.first === null });
        } else if (!activity && file.current === false) {
          command(item, 'remove', null, '', { file: file.name });
        }
      });
    }

    function activityLog(log) {
      const section = add(panel, 'section', '', 'rh-section');
      add(section, 'h2', 'Activity Log', 'rh-heading');
      const bar = add(section, 'div', '', 'rh-line');
      command(bar, 'activity.refresh', () => refresh('activity.refresh'));
      const available = log?.kept === true && Array.isArray(log.records);
      const unavailable = 'Activity log unavailable. Refresh to try again.';
      if (available) {
        command(bar, 'review', () => {
          preview = redactedExport(fixture.export);
          render(preview ? 'cancel' : 'history.review');
          if (!preview) notice.textContent = 'Redacted export unavailable. Refresh and review again.';
        });
        command(bar, 'clear', null);
      }
      status(section, 'Activity status', !available ? (log?.kept === false ? 'No activity log kept.' : unavailable) :
        join(log.storage === 'disk' ? 'On disk' : 'In memory until the app closes',
          number(log.bytes) + ' of ' + number(log.limit_bytes) + ' bytes',
          log.records.length + ' recent records shown, newest first', number(log.unread) + ' unread'));
      if (available) {
        if (log.storage === 'disk') add(section, 'p',
          'The log is unencrypted and outside the vault. Anyone with access to these files can read it.', 'ws-warning');
        if (log.older_records) add(section, 'p', 'Older records may contain passwords from commands.', 'ws-danger');
        const warning = join(log.full && 'Log full. New entries may be missing.',
          log.not_written && number(log.not_written.records) + ' records not written.', log.message);
        if (warning) add(section, 'p', warning, 'ws-warning');
        status(section, 'Clearing status', current.registry.reason('history.clear', current) ||
          'Clearing the activity log affects every record. Clearing a view only hides rows.');
        if (preview) {
          const review = add(section, 'section', '', 'rh-review');
          add(review, 'h3', 'Redacted activity log export');
          const verdict = chainStatus(preview.chain);
          add(review, 'p', 'Original log · ' + verdict.text, verdict.tone);
          add(review, 'p', join(preview.records.length + ' records', preview.omitted + ' omitted',
            preview.full && 'Log full', preview.not_written && 'Missing writes'));
          add(review, 'pre', JSON.stringify(preview, null, 2));
          const buttons = add(review, 'div', '', 'rh-line');
          command(buttons, 'download', null);
          const cancel = add(buttons, 'button', 'Cancel export');
          cancel.onclick = () => { preview = null; render('history.review'); };
          controls.set('cancel', cancel);
        }
        const list = add(section, 'ol');
        for (const record of log.records) {
          const item = add(list, 'li', '', 'rh-line');
          add(item, 'time', record.at || 'Time unknown', 'ws-data');
          add(item, 'span', Object.hasOwn(log.words || {}, record.action) ?
            log.words[record.action] : 'Activity type withheld');
        }
      }
      const summary = add(panel, 'section', '', 'rh-section');
      const header = add(summary, 'div', '', 'rh-heading');
      add(header, 'h2', 'Current session activity');
      command(header, 'session', () => {
        session = sessionSummary(fixture.sessionActivity);
        render('history.session');
      });
      status(summary, 'Session activity', session ||
        'Counts completed writes, one per board in a broadcast. A write alone cannot confirm the device result.');
      files(available ? log : null, true);
    }

    function refresh(key) {
      if (key === 'refresh') {
        for (const kind of ['actions', 'events']) {
          const pos = positions.get(kind);
          if (pos) pos.start = 0;
        }
      } else if (key === 'activity.refresh' || key === 'files') {
        preview = checked = null;
      }
      render('history.' + key);
      notice.textContent = 'Reloaded synthetic snapshot · Revision ' + current.revision;
    }

    function render(focus) {
      reset();
      notice.textContent = '';
      for (const name of tabs) {
        const button = command(tablist, name, () => {
          active = name;
          preview = null;
          render('history.' + name);
        });
        if (!button) continue;
        button.setAttribute('role', 'tab');
        button.setAttribute('aria-selected', String(name === active));
        button.tabIndex = name === active ? 0 : -1;
        if (name === active) panel.setAttribute('aria-label', button.textContent);
      }
      const log = fixture.activityLog;
      command(integrity, 'check', () => {
        checked = chainStatus(fixture.chain);
        chain.className = checked.tone;
        chain.textContent = checked.text;
      }, log?.kept !== true && 'No activity log available.');
      const chain = status(integrity, 'Chain status', checked?.text ||
        (log?.kept === true ? 'Activity chain unchecked' : 'Activity log unavailable'));
      if (checked) chain.className = checked.tone;
      if (active === 'history') {
        const bar = add(panel, 'div', '', 'rh-line');
        command(bar, 'refresh', () => refresh('refresh'));
        add(bar, 'span', 'Session history stays in memory until restart. Clear hides rows here and leaves the activity log intact.', 'ws-secondary');
        const log = fixture.eventLog;
        historyList('actions', log?.kept === true ? log.actions : null);
        historyList('events', log?.kept === true ? log : null);
      } else if (active === 'stream') {
        add(panel, 'p', 'Offline replay. Clear hides events in this view only.', 'ws-secondary');
        historyList('stream', fixture.stream);
      } else if (active === 'activity') activityLog(log);
      else files(fixture.applicationLogs, false);
      if (focus) controls.get(focus)?.focus();
    }

    tablist.onkeydown = e => {
      const buttons = [...tablist.querySelectorAll('button:enabled')];
      const i = buttons.indexOf(e.target);
      const target = { ArrowRight: (i + 1) % buttons.length, ArrowLeft: (i + buttons.length - 1) % buttons.length,
        Home: 0, End: buttons.length - 1 }[e.key];
      if (buttons[target]) {
        e.preventDefault();
        buttons[target].click();
      }
    };
    page.onkeydown = e => {
      if (e.key !== '/' || e.ctrlKey || e.altKey || e.metaKey || dialog ||
          e.target.matches('input, textarea, select, [contenteditable]')) return;
      const filter = (e.target.closest('.rh-section') || panel).querySelector('.rh-filter input');
      if (filter) { e.preventDefault(); filter.focus(); }
    };

    function update(next) {
      if (destroyed || next.documentId !== context.documentId ||
          !count(next.revision) || next.revision <= current.revision) return;
      reset();
      const previous = fixture;
      fixture = next.fixture?.synthetic === true ? structuredClone(next.fixture) : null;
      current = { ...current, ...next, context: 'document' };
      checked = session = preview = null;
      if (fixture?.sessionId !== previous?.sessionId) positions.clear();
      if (fixture?.synthetic !== true) {
        notice.textContent = 'History unavailable. Open a marked synthetic session.';
        return;
      }
      const denied = 'Access denied. Check your workspace role.';
      const states = { loading: 'Loading history…', denied, stale: 'Stale snapshot. Refresh the session.',
        failed: 'History failed to load. Refresh the session.', noDevice: 'No device. Choose a synthetic session.' };
      if (fixture.status && fixture.status !== 'ready') {
        notice.textContent = Object.hasOwn(states, fixture.status) ? states[fixture.status] : 'History unavailable.';
        return;
      }
      const { registry, capabilities } = current;
      if (!registry || !capabilities?.fixture || registry.reason('history.' + active, current)) {
        notice.textContent = denied;
        return;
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

  const api = Object.freeze({ version: 1, mount, pageOf, displayRow, chainStatus, redactedExport, sessionSummary });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCHistory = api;
})(globalThis);
