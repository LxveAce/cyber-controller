(function (root) {
  'use strict';

  const catalog = {
    pages: ['evidence'], contexts: ['document'], roles: ['operator', 'viewer'],
    capabilities: ['fixture'],
    handlers: ['view', 'alerts', 'quiet', 'resume', 'dismiss', 'silence', 'add', 'export',
      'start', 'stopRecon', 'previous', 'next', 'close', 'follow', 'stop', 'reset',
      'sound', 'colder', 'hotter'].map(name => 'evidence.' + name)
  };
  const unknown = 'Unknown';
  const grades = new Map([['high', 'High'], ['medium', 'Medium'], ['low', 'Low'], ['none', 'None']]);
  const grade = value => grades.get(value) ?? unknown;
  const count = value => Number.isSafeInteger(value) && value >= 0 ? value : unknown;
  const signal = value => Number.isFinite(value) ? value + ' dBm' : unknown;
  const timestamp = value => Number.isFinite(value) && value >= 0 && value <= 8640000000000;
  const utc = value => timestamp(value) ? new Date(value * 1000).toISOString().replace('T', ' ')
    .replace(/\.\d+Z$/, ' UTC') : unknown;

  function age(asOf, seen) {
    if (!timestamp(asOf) || !timestamp(seen) || seen > asOf) return unknown;
    const seconds = Math.floor(asOf - seen);
    if (seconds >= 86400) return Math.floor(seconds / 86400) + ' d';
    if (seconds >= 3600) return Math.floor(seconds / 3600) + ' h';
    if (seconds >= 60) return Math.floor(seconds / 60) + ' min';
    return seconds + ' s';
  }

  function ordered(rows, id, direction) {
    const values = [...grades.values()];
    function value(row) {
      if (id === 'age') return row.seconds;
      if (id === 'grade') return row.grade === unknown ? null : values.indexOf(row.grade);
      return row[id];
    }
    return rows.sort((left, right) => {
      const a = value(left), b = value(right);
      if (a == null || b == null) return Number(a == null) - Number(b == null);
      const compare = a < b ? -1 : a > b ? 1 : 0;
      return direction === 'desc' ? -compare : compare;
    });
  }

  function devices(rows, asOf, show, order) {
    const keys = new Set();
    const result = [];
    for (const row of rows) {
      if (!row?.key || typeof row.key !== 'string' || keys.has(row.key)) {
        throw new Error('Missing or duplicate saved device key.');
      }
      keys.add(row.key);
      if (show === 'flagged' && !row.flagged) continue;
      const elapsed = age(asOf, row.last_seen);
      result.push({ key: row.key, device: row.name || row.address || unknown, kind: row.label,
        grade: grade(row.confidence), signal: Number.isFinite(row.rssi) ? row.rssi : null,
        age: elapsed, seconds: elapsed === unknown ? null : asOf - row.last_seen,
        seen: utc(row.last_seen), record: row });
    }
    if (order === 'signal') return ordered(result, 'signal', 'desc');
    return ordered(result, order === 'recent' ? 'age' : 'grade', 'asc');
  }

  function add(parent, tag, text, className) {
    const node = parent.ownerDocument.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    parent.append(node);
    return node;
  }

  const line = parent => add(parent, 'div', null, 'ev-line');

  function choice(parent, label, options) {
    const select = add(add(parent, 'label', label), 'select');
    for (const [key, text] of Object.entries(options)) add(select, 'option', text).value = key;
    return select;
  }

  function check(parent, text) {
    const label = add(parent, 'label');
    const input = add(label, 'input');
    input.type = 'checkbox';
    add(label, 'span', text);
    return input;
  }

  function facts(parent, row, asOf) {
    const list = add(parent, 'dl');
    const sources = row.sources?.map(s => [s.family, s.id, s.via].filter(Boolean).join(' '));
    const reference = row.reference;
    const entries = [
      ['Evidence', row.evidence?.join(' · ')], ['Sources', sources?.join(', ') || row.source],
      ['Grade', grade(row.confidence)], ['Age at save', age(asOf, row.last_seen)],
      ['First seen', utc(row.first_seen)], ['Last seen', utc(row.last_seen)],
      ['Observations', count(row.count)], ['Peak', signal(row.rssi_peak ?? row.best_rssi)],
      ['Clock', row.clock], ['State', row.state], ['Name', row.name], ['Transport', row.transport]
    ];
    if (row.vendor) entries.push(['Vendor', row.vendor]);
    if (row.incident) entries.push(['Incident', row.incident]);
    if (row.duplicate) entries.push(['Duplicate', 'Marked in saved report']);
    if (reference) entries.push(['Reference', reference.entry.name],
      ['Revision', reference.entry.revision], ['Evidence date', reference.entry.evidence_date],
      ['Reference issues', reference.issues.map(issue => issue.replaceAll('_', ' ')).join(', ') || 'None']);
    for (const [key, value] of entries) {
      const pair = add(list, 'div');
      add(pair, 'dt', key);
      add(pair, 'dd', value || value === 0 ? value : unknown, 'ws-data');
    }
  }

  function review(page, opener, command, detail, context, confirm) {
    const dialog = add(page, 'dialog');
    const title = detail.title || command.label;
    dialog.setAttribute('aria-label', title);
    add(dialog, 'h2', title);
    add(dialog, 'p', command.dangerClass.join(' · ') + ' · Synthetic preview · Revision ' +
      context.revision, 'ws-warning');
    add(dialog, 'p', detail.effect);
    add(dialog, 'p', 'Only the preview changes. Nothing is sent or saved.');
    const buttons = line(dialog);
    const stop = add(buttons, 'button', 'STOP ALL', 'ws-danger');
    const cancel = add(buttons, 'button', 'Cancel');
    const accept = add(buttons, 'button', detail.verb || command.label);
    stop.onclick = () => {
      dialog.close();
      if (context.stopAll) context.stopAll();
      else page.ownerDocument.getElementById('stop-all')?.click();
    };
    cancel.onclick = () => dialog.close();
    accept.onclick = () => {
      dialog.close();
      if (opener.isConnected) confirm();
    };
    const cancelReview = () => dialog.close();
    page.ownerDocument.addEventListener('cancelConfirmation', cancelReview);
    dialog.onclose = () => {
      page.ownerDocument.removeEventListener('cancelConfirmation', cancelReview);
      dialog.remove();
      if (opener.isConnected) opener.focus();
    };
    dialog.showModal();
    cancel.focus();
  }

  function mount(host, context) {
    const page = add(host, 'section', null, 'evidence');
    page.setAttribute('aria-label', 'Evidence');
    if (!host.closest('[data-workspace]')) page.dataset.workspace = '';
    const { documentId } = context;
    let current, grid, destroyed = false;
    let active = ({ 'alerts-recon': 'Recon', 'alerts-finder': 'Finder' })[context.route?.subtab] || 'Feed';

    function clear() {
      grid?.destroy();
      grid = null;
      page.querySelector('dialog[open]')?.close();
      page.replaceChildren();
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= (current?.revision ?? -1)) return;
      clear();
      current = { ...current, ...next, fixture: next.fixture };
      const state = current;
      const { registry, revision, fixture } = state;
      const notice = text => add(page, 'p', text, 'ws-warning').setAttribute('role', 'status');
      if (state.denied || fixture?.status === 'denied' || !catalog.roles.includes(state.role)) {
        return notice('Access denied. Check permissions.');
      }
      if (!registry || !state.capabilities?.fixture || fixture?.synthetic !== true) {
        return notice('Evidence unavailable. Open a synthetic fixture.');
      }
      if (fixture.documentId !== documentId || fixture.revision !== revision || fixture.status === 'stale') {
        return notice('Stale evidence. Reload the saved observations.');
      }
      const reason = name => registry.reason('evidence.' + name, state);
      function resolve(name, request) {
        return registry.resolve({ id: 'evidence.' + name, documentId, revision,
          registryRevision: registry.revision, request }, state);
      }
      if (reason('view')) return notice(reason('view'));
      const heading = line(page);
      add(heading, 'h2', resolve('view', {}).label);
      add(heading, 'strong', 'Synthetic fixture · Offline preview', 'ws-warning');
      add(heading, 'span', 'Saved ' + utc(fixture.asOf), 'ws-data');
      if (fixture.status === 'loading') return notice('Loading saved observations…');
      if (fixture.status === 'failed') return notice('Evidence failed to load. Reopen the fixture.');
      if (fixture.status === 'unavailable') return notice('No saved evidence available. Choose another file.');

      const tabs = line(page);
      tabs.setAttribute('role', 'tablist');
      tabs.setAttribute('aria-label', 'Evidence views');
      const panel = add(page, 'section');
      panel.setAttribute('role', 'tabpanel');
      const status = add(page, 'p', '', 'ev-status');
      status.setAttribute('role', 'status');
      const report = text => { status.textContent = text; };
      const { feed, recon, finder, asOf } = fixture;
      const changes = new Map();
      let muted = feed?.quiet, running = recon?.running, following, level = 0, volume = 'medium';
      const reset = new Set();

      function action(parent, name, run, prepare = () => ({ request: {} })) {
        const command = registry.commands.find(item => item.id === 'evidence.' + name);
        const blocked = reason(name);
        const button = add(parent, 'button', command?.label || 'Unavailable');
        if (command?.confirmation === 'required') {
          add(button, 'span', command.dangerClass.join(' · '), 'ws-warning ws-status');
        }
        if (blocked) {
          button.disabled = true;
          button.title = blocked;
          button.setAttribute('aria-description', blocked);
          return button;
        }
        button.onclick = () => {
          if (destroyed || current !== state || !button.isConnected) return;
          const detail = prepare();
          if (!detail) return;
          const resolved = resolve(name, detail.request);
          const apply = () => {
            if (!destroyed && current === state) run(detail.request, button);
          };
          if (resolved.confirmation === 'required') review(page, button, resolved, detail, state, apply);
          else apply();
        };
        return button;
      }

      function dock(parent) {
        action(parent, 'alerts', () => {
          const detail = { documentId, revision, pane: 'alerts' };
          if (page.ownerDocument.querySelector('.ws-dock')) {
            page.ownerDocument.dispatchEvent(new CustomEvent('openDock', { detail }));
          } else if (state.emit) state.emit('openDock', detail);
          else report('Alerts dock unavailable. Open Alerts from the status bar.');
        });
      }
      dock(heading);

      function exportBar(source, rows) {
        const bar = line(panel);
        const format = choice(bar, 'Format', { jsonl: 'JSON lines', csv: 'CSV' });
        const privateFields = check(bar, 'Include addresses and private details');
        add(privateFields.parentElement, 'span', 'SHARES', 'ws-warning ws-status');
        privateFields.disabled = !!reason('export');
        const preview = add(panel, 'output', '', 'ws-data');
        const button = action(bar, 'export', request => {
          preview.textContent = 'Preview only · ' + rows.length + ' ' + source + ' alerts · ' +
            (request.format === 'csv' ? 'CSV' : 'JSON lines') + ' · Private details ' +
            (request.addresses ? 'included' : 'excluded') + ' · No file written.';
        }, () => ({
          request: { source, format: format.value, addresses: privateFields.checked },
          effect: 'Export ' + rows.length + ' recent ' + source + ' alerts as ' +
            format.selectedOptions[0].textContent + (privateFields.checked ?
              ' with addresses and private details.' : ' without addresses or private details.')
        }));
        bar.onchange = () => { preview.textContent = ''; };
        if (!Array.isArray(rows) || !rows.length || button.disabled) {
          button.disabled = true;
          preview.textContent = reason('export') || 'No saved alerts to export.';
        }
      }

      function renderFeed() {
        if (!Array.isArray(feed?.rows)) return report('Feed unavailable. Open a saved drive.');
        const summary = line(panel);
        add(summary, 'h3', 'Recent drive alerts');
        add(summary, 'span', [feed.session_id || unknown, feed.rows.length + ' most recent',
          count(feed.dropped) + ' older', count(feed.input_dropped) + ' missed',
          count(feed.errors) + ' errors'].join(' · '), 'ws-secondary');
        const quiet = add(summary, 'div');
        function quietButton() {
          quiet.replaceChildren();
          action(quiet, muted ? 'resume' : 'quiet', () => {
            muted = !muted;
            quietButton();
            quiet.firstChild.focus();
            report(muted ? 'Preview · Quiet for 10 minutes.' : 'Preview · Notifications resumed.');
          }, () => ({ request: {}, effect: muted ? 'Resume drive notifications.' :
            'Silence drive notifications for 10 minutes. Current faults stay visible.' }));
        }
        quietButton();
        for (const [source, issue, total] of feed.gaps || []) {
          add(panel, 'p', [source, issue, count(total)].join(' · '), 'ws-warning');
        }
        if (!feed.rows.length) report('No drive alerts yet. Choose another saved drive.');
        for (const [index, row] of feed.rows.entries()) {
          const item = add(panel, 'details');
          item.open = index === 0;
          const title = add(add(item, 'summary'), 'span');
          add(title, 'strong', row.label || unknown);
          add(title, 'span', 'Grade ' + grade(row.confidence), 'ws-data');
          add(title, 'span', 'Age ' + age(asOf, row.last_seen), 'ws-data');
          add(title, 'span', signal(row.rssi_peak), 'ws-data');
          add(title, 'span', '× ' + count(row.count), 'ws-data');
          add(title, 'span', utc(row.time_utc), 'ws-data');
          add(title, 'span', row.state || unknown, row.state === 'stale' ? 'ws-warning' : '');
          facts(item, row, asOf);
          const actions = line(item);
          const output = add(item, 'output', changes.get(row.id), 'ws-secondary');
          function change(name, effect, result) {
            return action(actions, name, () => {
              output.textContent = 'Preview · ' + result;
              changes.set(row.id, output.textContent);
            }, () => {
              const replace = name === 'add' && feed.silenced >= 32;
              return { request: name === 'add' ? { record: row.id, replace } : { record: row.id },
                title: replace ? 'Replace the oldest silenced entry?' : undefined,
                verb: replace ? 'Replace entry' : undefined,
                effect: effect + ' ' + (row.label || unknown) + ' · ' + row.id +
                  (replace ? '. The list is full. The oldest entry would be replaced.' : '') };
            });
          }
          if (row.state !== 'dismissed') change('dismiss', 'Dismiss this alert.', 'Dismissed.');
          if (!row.incident && row.key && !row.key.startsWith('flood:')) {
            const silence = change('silence', 'Silence for this drive.', 'Silenced for this drive.');
            change('add', 'Silence on future drives.', 'Added to the silenced list.');
            item.onkeydown = event => {
              if (item.open && !event.defaultPrevented && !event.repeat && !event.isComposing &&
                  !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey &&
                  event.key.toLowerCase() === 'n' && !silence.disabled) {
                event.preventDefault();
                silence.click();
              }
            };
          }
          dock(actions);
        }
        exportBar('drive', feed.rows);
      }

      function renderRecon() {
        if (!Array.isArray(recon?.rows)) return report('Recon unavailable. Choose saved observations.');
        const controls = line(panel);
        const hostradio = check(controls, 'This computer');
        const boards = check(controls, 'Boards');
        const scanners = check(controls, 'Scanner nodes');
        const start = add(controls, 'div');
        function runButton() {
          start.replaceChildren();
          action(start, running ? 'stopRecon' : 'start', () => {
            running = !running;
            runButton();
            start.firstChild.focus();
            report(running ? 'Preview · Running with saved observations only.' : 'Preview · Stopped.');
          }, () => {
            if (running) return { request: {} };
            const selected = [hostradio, boards, scanners].filter(input => input.checked);
            if (!selected.length) {
              report('Select a source first.');
              return;
            }
            return { request: { hostradio: hostradio.checked, boards: boards.checked,
              scanners: scanners.checked }, effect: 'Active scans can send ordinary station traffic. ' +
                selected.map(input => input.parentElement.textContent).join(' · ') };
          });
        }
        runButton();
        add(panel, 'p', 'Use authorized sources only. Active scans can send ordinary station traffic.',
          'ws-warning');
        const options = line(panel);
        const show = choice(options, 'Show', { flagged: 'Flagged', all: 'All devices' });
        const order = choice(options, 'Order', { threat: 'Threat', signal: 'Signal', recent: 'Most recent' });
        const previous = action(options, 'previous', () => draw(offset - 50));
        const position = add(options, 'span', '', 'ws-data');
        const nextPage = action(options, 'next', () => draw(offset + 50));
        const table = add(panel, 'div', null, 'ev-grid');
        const details = add(panel, 'section');
        const fields = [
          ['device', 'Device'], ['kind', 'Kind'], ['grade', 'Grade'],
          ['signal', 'Signal', 'number', 'dBm'], ['age', 'Age'], ['seen', 'Last seen']
        ].map(([id, label, type = 'string', unit = null]) => ({
          id, label, type, unit, cardinality: 'one', nullable: true
        }));
        let offset, draft = '';
        function draw(start) {
          grid?.destroy();
          details.replaceChildren();
          report('');
          let rows;
          try {
            rows = devices(recon.rows, asOf, show.value, order.value);
          } catch {
            previous.disabled = nextPage.disabled = true;
            position.textContent = 'Invalid saved devices. Open another recording.';
            return;
          }
          offset = start;
          previous.disabled = !offset || !!reason('previous');
          nextPage.disabled = offset + 50 >= rows.length || !!reason('next');
          position.textContent = rows.length ? (offset + 1) + '–' + Math.min(offset + 50, rows.length) +
            ' of ' + rows.length : 'No devices';
          if (!rows.length) report('No matches. Try All devices or choose another recording.');
          grid = root.CCGrid.mount(table, {
            documentId, revision, label: 'Saved devices', table: 'evidence.devices',
            rowKey: 'key', schemaVersion: 1, fields, density: state.density,
            post(path, request) {
              const sort = request.sort[0];
              const sorted = sort ? ordered([...rows], sort.id, sort.direction) : rows;
              const page = sorted.slice(offset, offset + 50);
              return { revision, valid: true, matched: page.length, total: page.length,
                page, nextCursor: null };
            },
            emit(event) {
              if (event.type === 'copy' || event.type === 'export') {
                report('Preview only · ' + event.keys.length + ' selected · ' +
                  (event.type === 'export' ? 'CSV' : 'Tab-separated text'));
              }
              if (event.type === 'filterByValue' || event.type === 'addToFilter') {
                draft = event.type === 'addToFilter' && draft ? draft + ' and ' + event.expression :
                  event.expression;
                report('Filter draft · ' + draft + ' · Query service unavailable in this preview.');
              }
              if (event.type !== 'select') return;
              details.replaceChildren();
              if (event.hidden || event.keys.length !== 1) return;
              const row = rows.find(item => item.key === event.keys[0]);
              const heading = line(details);
              add(heading, 'h3', row.device);
              action(heading, 'close', () => {
                details.replaceChildren();
                table.querySelector('[role="gridcell"][tabindex="0"]')?.focus();
              });
              dock(heading);
              facts(details, row.record, asOf);
            }
          });
        }
        show.onchange = order.onchange = () => draw(0);
        draw(0);
        exportBar('recon', recon.history);
      }

      function renderFinder() {
        if (!finder?.length) return report('No saved Finder readings. Choose another recording.');
        const controls = line(panel);
        const device = choice(controls, 'Device', Object.fromEntries(finder.map(row =>
          [row.key, row.name || row.key])));
        if (following) device.value = following;
        const follow = action(controls, 'follow', request => {
          following = request.record;
          display();
        }, () => ({ request: { record: device.value } }));
        const stop = action(controls, 'stop', () => {
          following = null;
          display();
        });
        const clearPeak = action(controls, 'reset', request => {
          reset.add(request.record);
          display();
        }, () => ({ request: { record: following },
          effect: 'Reset the peak and trail for ' + device.selectedOptions[0].textContent + '.' }));
        const sound = action(controls, 'sound', () => {
          volume = { medium: 'high', high: 'low', low: 'off', off: 'medium' }[volume];
          display();
        });
        const colder = action(controls, 'colder', () => { level--; display(); });
        const hotter = action(controls, 'hotter', () => { level++; display(); });
        const result = add(panel, 'section');
        function display() {
          const row = finder.find(item => item.key === following);
          device.disabled = !!row;
          follow.disabled = !!row || !!reason('follow');
          stop.disabled = !row || !!reason('stop');
          clearPeak.disabled = !row || !!reason('reset');
          colder.disabled = level <= -7 || !!reason('colder');
          hotter.disabled = level >= 7 || !!reason('hotter');
          sound.textContent = 'Sound · ' + volume;
          result.replaceChildren();
          add(result, 'p', 'Meter adjustment ' + level + ' · Sound preview only. No audio plays.');
          if (!row) return report('Stopped. Choose a device to follow in the recording.');
          report('Saved reading · ' + (row.state || unknown) + ' · Age ' + age(row.age_s, 0));
          add(result, 'h3', row.name || row.key);
          const cleared = reset.has(row.key);
          add(result, 'p', ['Signal ' + signal(row.rssi), 'Peak ' + (cleared ? 'Reset' : signal(row.peak)),
            'Trend ' + (row.trend || unknown), 'Trail ' + (cleared ? 'Reset' : count(row.trail?.length))]
            .join(' · '), 'ws-data');
        }
        display();
      }

      const views = { Feed: renderFeed, Recon: renderRecon, Finder: renderFinder };
      function select(name) {
        grid?.destroy();
        grid = null;
        active = name;
        panel.replaceChildren();
        panel.setAttribute('aria-label', active);
        report('');
        for (const tab of tabs.children) {
          const selected = tab.textContent === active;
          tab.setAttribute('aria-selected', selected);
          tab.tabIndex = selected ? 0 : -1;
        }
        views[active]();
      }
      for (const name of Object.keys(views)) {
        const tab = add(tabs, 'button', name);
        tab.setAttribute('role', 'tab');
        tab.onclick = () => select(name);
      }
      tabs.onkeydown = event => {
        const index = Object.keys(views).indexOf(active);
        const target = { ArrowRight: (index + 1) % 3, ArrowLeft: (index + 2) % 3,
          Home: 0, End: 2 }[event.key];
        if (target == null) return;
        event.preventDefault();
        tabs.children[target].focus();
        tabs.children[target].click();
      };
      select(active);
    }
    update(context);
    return { update, destroy() {
      destroyed = true;
      clear();
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, catalog, age, devices, mount });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCEvidence = api;
})(globalThis);
