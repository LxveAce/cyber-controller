(function (root) {
  'use strict';

  const stores = {
    backups: ['/api/backups', 'Completed backups'],
    files: ['/api/firmware-files', 'Stored firmware files'],
    downloads: ['/api/downloads', 'Kept download list'],
  };
  const jobs = {
    backup: ['/api/backup', 'backup_progress', 'backup'],
    restore: ['/api/restore', 'restore_progress', 'restore'],
    flash: ['/api/flash-file', 'flash_file_progress', 'flash-file'],
    erase: ['/api/erase', 'erase_progress', 'erase'],
    detect: ['/api/board/cyd', 'cyd_progress', 'cyd-detect'],
  };
  const reviews = {
    backup: ['Make backup', 'Save the entire flash on this computer. The copy can contain private data.'],
    restore: ['Restore backup', 'Overwrite everything on the selected board. Check the chip and backup first. Restore compatibility is unknown.'],
    delete: ['Delete backup', 'Delete the backup and its record from this computer. This cannot be undone.'],
    forget: ['Remove the kept download', 'You may need to download it again before flashing.'],
    remove: ['Remove the stored firmware file', 'Remove this local copy. This cannot be undone.'],
    keep: ['Bring in file', 'Save a local copy under a safe name.'],
    updates: ['Check for updates', 'Ask GitHub for the latest release of each known firmware kept here. This shares which releases you check.'],
    flash: ['Confirm file flash', 'Overwrite firmware. You cannot undo a write in progress.'],
    erase: ['Erase everything on the board', 'Erase the entire flash. This cannot be undone.'],
    detect: ['Detection overwrites the firmware', 'The temporary panel probe replaces the current firmware. Flash working firmware again afterward.'],
  };
  const checks = {
    ok: 'Matches the saved SHA-256.',
    mismatch: 'SHA-256 mismatch. Do not restore this backup.',
    no_meta: 'Metadata missing or unreadable.',
    no_sha: 'No saved SHA-256.',
    unreadable: 'Cannot read the file or its metadata.',
    missing: 'Backup missing. Refresh the list.',
  };
  const targets = {
    delete: 'backups', check: 'backups', compare: 'backups', restore: 'backups',
    flash: 'files', remove: 'files', forget: 'downloads',
  };
  const providers = {
    backups: 'get', files: 'get', downloads: 'get', coverage: 'get', check: 'post', updates: 'post',
    delete: 'remove', remove: 'remove', forget: 'remove',
  };
  const local = new Set(['backups', 'backup', 'check', 'delete', 'restore', 'external', 'compare',
    'detect', 'choose', 'inspect', 'keep']);
  const automatic = ['app', 'whole image', 'esp8266 image'];
  const localReason = 'Use this computer with remote access off.';
  const unknown = 'Unknown';
  const join = parts => parts.filter(Boolean).join(' · ');
  const bytes = n => Number.isSafeInteger(n) && n >= 0 ? n.toLocaleString() + (n === 1 ? ' byte' : ' bytes') : unknown;
  const safeName = name => typeof name === 'string' && !!name.trim() &&
    !/[\\/:<>"|?*\p{C}]/u.test(name) && !/[. ]$/.test(name);

  function ranges(spans) {
    if (!Array.isArray(spans)) return unknown;
    let last = 0;
    const out = [];
    for (const span of spans) {
      if (!Number.isSafeInteger(span?.start) || !Number.isSafeInteger(span.end) ||
          span.start < last || span.end <= span.start || span.end > 0x100000000) return unknown;
      out.push(`0x${span.start.toString(16)} to 0x${span.end.toString(16)} (${bytes(span.end - span.start)})`);
      last = span.end;
    }
    return out.length ? out.join(' · ') + ' (end excluded)' : 'None';
  }

  function comparison(data) {
    const match = data.target_match === true ? 'match' : data.target_match === false ? 'differ' : unknown;
    const verified = data.verified === true && data.target_match === true && data.issues?.length === 0;
    return join(['Target details ' + match, verified ? 'Changed ranges ' + ranges(data.changed) :
      'Differences unverified', 'Omitted from stored copy ' + ranges(data.omitted_left),
      'Omitted from external copy ' + ranges(data.omitted_right), 'Restore compatibility unknown']);
  }

  function placement(kind, place, here) {
    if (kind === 'intel hex') return 'Intel HEX carries addresses. This page cannot flash it.';
    if (!place) return automatic.includes(kind) ? '' : 'Enter a flash address.';
    if (!here) return localReason;
    if (!/^0x[0-9a-f]+$/i.test(place) || !Number.isSafeInteger(Number(place)) || Number(place) % 4096) {
      return 'Use a hexadecimal address on a 0x1000 boundary.';
    }
    return '';
  }

  function capacity(row) {
    if (row.size_detected === true) return 'Capacity detected';
    if (row.size_detected === false) return 'Estimated capacity. This copy may be incomplete.';
    return 'Capacity detection unknown';
  }

  function details(store, row) {
    if (store === 'downloads') return join([row.label || row.firmware, row.release, row.build,
      row.chip, bytes(row.size), row.when || 'Date unknown']);
    if (store === 'backups') return join([row.label, row.chip || unknown, bytes(row.size), row.taken,
      capacity(row), 'SHA-256 ' + (row.sha256 || unknown)]);
    return join([row.kind || unknown, row.chip || unknown, 'Version ' + (row.version || unknown),
      bytes(row.size), row.found, row.sha256 && 'SHA-256 ' + row.sha256,
      (row.ranges || ['intel hex', 'uf2'].includes(row.kind)) && 'File ranges ' + ranges(row.ranges)]);
  }

  function result(action, event) {
    if (event.done !== true) return { message: Number.isFinite(event.percent) && event.percent >= 0 &&
      event.percent <= 100 ? event.percent + '%' : 'In progress' };
    if (event.busy) return { message: 'Port busy. Try again when available.' };
    if (action === 'detect') {
      const panel = event.status === 'cyd' && event.variant ? 'CYD panel ' + event.variant :
        event.status === 'not_cyd' ? 'No CYD display found.' : 'Panel unknown. Choose manually.';
      if (event.firmware_changed === true) return { message: panel + ' · Firmware replaced. Flash working firmware again.' };
      if (event.firmware_changed === false) return { message: panel + ' · Firmware unchanged.' };
      return { message: panel + ' · Uncertain write. Check the board.', uncertain: true };
    }
    const state = event.stopped ? 'Stopped' : event.success === true ? 'Completed' :
      event.success === false ? 'Failed' : 'State unknown';
    if (action === 'backup') return { message: event.success === true ? join([state, event.name, bytes(event.size),
      capacity(event), 'SHA-256 ' + (event.sha256 || unknown)]) : state + '. Refresh backups before retrying.' };
    if (action === 'erase') {
      if (event.started === true && event.success === true) return { message: 'Erase completed.' };
      if (event.started === false) return { message: 'Erase did not start.' };
      return { message: 'Uncertain write. Check the board.', uncertain: true };
    }
    if (event.wrote === false) return { message: state + '. Nothing written.' };
    if (event.wrote === true && event.verified === true) return { message: state + '. Written and verified.' };
    return { uncertain: true, message: join([state, event.wrote === true && 'Written',
      'Uncertain write. Verification unconfirmed. Check the board.']) };
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const listeners = new AbortController();
    const { documentId } = initial;
    let current, pending, busy, device, here, incoming, external, destroyed = false;
    const buttons = new Map();
    const lists = {};
    const uncertain = new Map();

    function add(parent, tag, text = '', css = '') {
      const el = doc.createElement(tag);
      el.textContent = text;
      el.className = css;
      parent.append(el);
      return el;
    }
    const page = add(host, 'section', '', 'firmware-files');
    page.setAttribute('aria-label', 'Firmware files');
    const line = parent => add(parent, 'div', '', 'ff-line');
    function status(parent, label, css = '') {
      const el = add(parent, 'div', '', css);
      el.setAttribute('role', 'status');
      el.setAttribute('aria-label', label);
      return el;
    }
    function command(parent, action, output) {
      const button = add(parent, 'button');
      button.type = 'button';
      button.dataset.action = action;
      button.onclick = () => invoke(action);
      buttons.set(action, { button, output });
    }
    const notice = status(page, 'File status', 'ff-notice ws-warning');
    const warning = status(page, 'Write verification', 'ff-notice ws-warning');
    const body = add(page, 'div', '', 'ff-body');

    function section(label, refresh) {
      const box = add(body, 'section');
      box.setAttribute('aria-label', label);
      const top = line(box);
      add(top, 'h2', label);
      const output = status(box, label + ' status', 'ws-secondary');
      if (refresh) command(top, refresh, output);
      return { box, output };
    }

    function list(panel, store) {
      const select = add(panel.box, 'select');
      select.setAttribute('aria-label', stores[store][1]);
      const info = add(panel.box, 'div', '', 'ws-data');
      lists[store] = { select, info, rows: new Map(), output: panel.output };
      select.onchange = () => {
        dismiss();
        describe(store);
        render();
      };
    }
    function field(parent, title, max) {
      const label = add(parent, 'label', title);
      const input = add(label, 'input');
      input.maxLength = max;
      input.autocomplete = 'off';
      input.oninput = () => { dismiss(); render(); };
      return input;
    }

    const board = section('Selected board');
    const identity = add(board.box, 'div', '', 'ws-data');
    const actions = line(board.box);
    command(actions, 'erase', status(board.box, 'Erase result'));
    command(actions, 'detect', status(board.box, 'Detection result'));
    add(board.box, 'p', reviews.detect[1], 'ws-warning');

    const backups = section('Board backups', 'backups');
    const make = line(backups.box);
    const label = field(make, 'Backup label', 80);
    const progress = status(backups.box, 'Backup progress');
    command(make, 'backup', progress);
    add(backups.box, 'p', 'Backups stay on this computer. Estimated capacity can leave a copy incomplete.', 'ws-secondary');
    list(backups, 'backups');
    const tools = line(backups.box);
    const checked = status(backups.box, 'Backup result');
    command(tools, 'check', checked);
    command(tools, 'restore', progress);
    command(tools, 'delete', backups.output);
    const pick = line(backups.box);
    const outside = status(backups.box, 'External backup path');
    const difference = status(backups.box, 'Backup differences', 'ws-data');
    command(pick, 'external', outside);
    command(pick, 'compare', difference);

    const files = section('Your firmware files', 'files');
    const choose = line(files.box);
    const chosen = status(files.box, 'File selection');
    const inspected = status(files.box, 'Inspection', 'ws-data');
    command(choose, 'choose', chosen);
    command(choose, 'inspect', inspected);
    command(choose, 'keep', files.output);
    add(files.box, 'p', 'Local files up to 64 MB. After 30 seconds without data, the upload stops and saves nothing.', 'ws-secondary');
    list(files, 'files');
    const write = line(files.box);
    const address = field(write, 'Flash address', 18);
    const flashResult = status(files.box, 'Flash result');
    command(write, 'flash', flashResult);
    command(write, 'remove', files.output);
    const hint = add(files.box, 'p', '', 'ws-secondary');
    const coverage = status(files.box, 'Offline coverage');
    command(line(files.box), 'coverage', coverage);
    const definitions = add(files.box, 'details');
    add(definitions, 'summary', 'Shipped firmware definitions');
    const entries = add(definitions, 'ul');

    const downloads = section('Kept downloads', 'downloads');
    const storage = add(downloads.box, 'div', '', 'ws-warning');
    storage.setAttribute('role', 'alert');
    list(downloads, 'downloads');
    command(line(downloads.box), 'forget', downloads.output);
    add(downloads.box, 'p', 'Offline flashing uses kept downloads. The old Firmware Vault setting leaves earlier files in place.', 'ws-secondary');
    const updates = section('Firmware updates', 'updates');
    const releases = add(updates.box, 'ul');
    releases.setAttribute('aria-label', 'Firmware update list');

    function selected(store) {
      const list = lists[store];
      return list.rows.get(list.select.value);
    }

    function describe(store) {
      const row = selected(store);
      lists[store].info.textContent = row ? details(store, row) : '';
      if (store === 'backups') checked.textContent = difference.textContent = '';
      if (store === 'files') {
        address.value = '';
        address.placeholder = automatic.includes(row?.kind) ? 'Automatic placement' : 'Address required';
        hint.textContent = !row ? '' : row.kind === 'intel hex' ? placement(row.kind) :
          'A manual address writes the file as supplied. Available on this computer only.';
      }
    }

    function populate(store, rows) {
      const { select, output } = lists[store];
      const previous = select.value;
      const map = new Map();
      for (const row of rows) {
        if (!safeName(row?.name) || map.has(row.name)) throw Error('Invalid file list');
        map.set(row.name, row);
      }
      lists[store].rows = map;
      select.replaceChildren();
      for (const name of map.keys()) add(select, 'option', name).value = name;
      if (previous && !map.has(previous)) select.selectedIndex = -1;
      else if (previous) select.value = previous;
      output.textContent = rows.length ? stores[store][1] + ' · ' + rows.length :
        store === 'downloads' ? 'No kept downloads.' : 'No ' + stores[store][1].toLowerCase() + '.';
      describe(store);
    }

    function draft(action) {
      const id = 'firmware-files.' + action;
      const blocked = current.registry.reason(id, current);
      if (blocked) return blocked;
      if (busy) return 'Wait for the current request.';
      if (local.has(action) && !here) return localReason;
      const request = {};
      if (jobs[action]) {
        if (!device || typeof device.id !== 'string' || !device.id) return 'Select one board in Devices.';
        if (device.owner) return 'Busy · ' + device.owner;
        if (!current.boardJob) return 'Board progress unavailable. Reconnect first.';
        request.port = device.port;
        // The board reviewed: another one put on the port after the review gets nothing.
        request.board = device.id;
      }
      if (targets[action]) {
        const row = selected(targets[action]);
        if (!row) return 'Select a stored file first.';
        request.name = row.name;
        if (action === 'flash') {
          request.place = address.value.trim();
          const problem = placement(row.kind, request.place, here);
          if (problem) return problem;
        }
      }
      if (providers[action] && typeof current[providers[action]] !== 'function') return 'Service unavailable. Reconnect first.';
      if (action === 'backup') request.label = label.value.trim();
      if (action === 'external' || action === 'choose') {
        if (!current.chooseFile) return 'File chooser unavailable.';
      }
      if (action === 'compare') {
        if (!external) return 'Choose an external backup first.';
        if (!current.compareBackup) return 'Comparison unavailable.';
        request.ref = external.ref;
      }
      if (action === 'inspect' || action === 'keep') {
        if (!incoming) return 'Choose a firmware file first.';
        if (!current.firmwareFile) return 'File review unavailable.';
        request.ref = incoming.ref;
      }
      if (reviews[action] && !current.requestStop) return 'STOP ALL unavailable. Reconnect first.';
      return request;
    }

    function render() {
      for (const [action, { button }] of buttons) {
        const item = current.registry.commands.find(c => c.id === 'firmware-files.' + action);
        button.hidden = !item || !item.roles.includes(current.role) || !item.hosts.includes(current.host);
        if (button.hidden) continue;
        const risk = item.confirmation === 'required' ? item.dangerClass.join(' + ') : '';
        button.textContent = join([item.label, risk]);
        button.className = item.dangerClass.includes('ERASES') ? 'ws-danger' : '';
        const request = draft(action);
        button.disabled = typeof request === 'string';
        button.title = button.disabled ? request : '';
        button.setAttribute('aria-description', button.title);
      }
      for (const list of Object.values(lists)) list.select.disabled = !!busy || !list.rows.size;
      label.disabled = buttons.get('backup').button.hidden || buttons.get('backup').button.disabled;
      address.disabled = !!busy || !here || current.role !== 'operator' || !selected('files') ||
        selected('files').kind === 'intel hex';
      warning.textContent = join([...uncertain.values()]);
    }

    const dialog = add(page, 'dialog');
    const heading = line(dialog);
    const title = add(heading, 'h2');
    const stop = add(heading, 'button', 'STOP ALL', 'ws-danger');
    const scope = add(dialog, 'p', '', 'ws-data');
    const consequence = add(dialog, 'p', '', 'ws-warning');
    const controls = line(dialog);
    const cancel = add(controls, 'button', 'Cancel');
    const accept = add(controls, 'button', '', 'ws-danger');

    function dismiss(message = 'Review cancelled. Nothing sent.') {
      if (!pending) return;
      const { action } = pending;
      pending = null;
      dialog.close();
      scope.textContent = '';
      const { output, button } = buttons.get(action);
      output.textContent = message;
      button.focus();
    }
    doc.addEventListener('cancelConfirmation', () => dismiss(), { signal: listeners.signal });
    cancel.onclick = () => dismiss();
    dialog.oncancel = e => { e.preventDefault(); dismiss(); };
    stop.onclick = () => { dismiss(); current.requestStop(); };
    dialog.onkeydown = e => {
      if (e.ctrlKey && e.shiftKey && e.key === 'F12' && !e.altKey && !e.metaKey) {
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) stop.click();
      } else if (e.key === 'Tab') {
        e.preventDefault();
        const order = [stop, cancel, accept];
        order[(order.indexOf(doc.activeElement) + (e.shiftKey ? 2 : 1)) % 3].focus();
      }
    };

    function resolve(action) {
      const request = draft(action);
      if (typeof request === 'string') return;
      const { registry, revision } = current;
      const id = 'firmware-files.' + action;
      const event = { id, documentId, revision, registryRevision: registry.revision, request };
      const item = registry.resolve(event, current);
      if (item.handler !== id || item.page !== 'firmware' ||
          item.confirmation !== (reviews[action] ? 'required' : 'none')) return;
      return { action, event, item };
    }

    function invoke(action) {
      if (destroyed || body.hidden || pending || !buttons.has(action)) return;
      const command = resolve(action);
      if (!command) return;
      const { item, event } = command;
      if (item.confirmation === 'none') return execute(command);
      pending = command;
      const { request } = event;
      const risk = item.dangerClass.join(' + ');
      title.textContent = join([reviews[action][0], risk]);
      dialog.setAttribute('aria-label', title.textContent);
      scope.textContent = join([current.fixture && 'Synthetic fixture', 'Revision ' + event.revision,
        request.port && identity.textContent, request.name, request.label,
        request.name && details(targets[action], selected(targets[action])),
        action === 'keep' && join([incoming.name, bytes(incoming.size)]),
        action === 'flash' && (request.place ? 'As supplied at ' + request.place : 'Automatic placement'),
        action === 'restore' && checked.textContent,
        action === 'updates' && [...lists.downloads.rows.keys()].join(', ')]);
      consequence.textContent = reviews[action][1];
      accept.textContent = join([item.label, risk]);
      dialog.showModal();
      cancel.focus();
    }
    accept.onclick = () => {
      if (!pending) return;
      const command = pending;
      const next = resolve(command.action);
      if (!next || JSON.stringify(next.event) !== JSON.stringify(command.event)) return dismiss('Selection changed. Review again.');
      dismiss('');
      execute(command);
    };

    async function load(store, ticket) {
      const { output } = lists[store];
      output.textContent = 'Loading ' + stores[store][1].toLowerCase() + '…';
      try {
        const data = await current.get(stores[store][0]);
        if (ticket !== busy) return;
        if (!Array.isArray(data[store])) throw Error('Missing file list');
        populate(store, data[store]);
        if (store === 'downloads') storage.textContent = data.storage_warning || '';
      } catch (error) {
        if (ticket === busy) failed(store, error, output);
      }
    }

    async function chooseFile(action, ticket) {
      const isBackup = action === 'external';
      const { output } = buttons.get(action);
      if (isBackup) {
        external = null;
        difference.textContent = '';
      } else {
        incoming = null;
        inspected.textContent = '';
      }
      const reply = await current.chooseFile(isBackup ? 'backup' : 'firmware',
        { documentId, revision: current.revision });
      if (ticket !== busy) return;
      if (reply?.documentId !== documentId || reply.revision !== current.revision) {
        output.textContent = 'Selection expired. Choose again.';
      } else if (reply.state === 'cancelled') {
        output.textContent = 'Selection cancelled. No file chosen.';
      } else if (reply.state !== 'selected' || !safeName(reply.name) ||
          typeof reply.ref !== 'string' || !/^[a-zA-Z0-9_-]{1,128}$/.test(reply.ref) ||
          !Number.isSafeInteger(reply.size) || reply.size < 0) {
        output.textContent = 'File unavailable. Choose an approved local file.';
      } else if (!isBackup && reply.size > 64 * 1024 * 1024) {
        output.textContent = 'Choose a file no larger than 64 MB.';
      } else {
        const file = { name: reply.name, size: reply.size, ref: reply.ref };
        if (isBackup) external = file;
        else incoming = file;
        output.textContent = join([isBackup && 'External backup path', file.name, bytes(file.size),
          isBackup && 'Comparison only. Restore uses a stored backup.']);
      }
    }

    async function runBoard(ticket, output) {
      const { action, event: { request }, item } = ticket;
      const [url, channel, status] = jobs[action];
      const { port } = request;
      const prefix = join([item.label, item.dangerClass.join(' + '), port, request.name]);
      output.textContent = prefix + ' · Requested';
      const job = await current.boardJob(url, action === 'backup' ? request : { ...request, confirm: true }, channel);
      if (ticket !== busy) return;
      if (!job?.work || job.port !== port || job.status !== status) throw Error('Unmatched job');
      const caption = join([prefix, job.work]);
      output.textContent = caption + ' · Accepted';
      for await (const event of job.events) {
        if (ticket !== busy) return;
        if (event.work !== job.work || event.port !== port) continue;
        const outcome = result(action, event);
        output.textContent = join([caption, outcome.message]);
        if (event.done !== true) continue;
        if (outcome.uncertain) uncertain.set(job.work, output.textContent);
        if (action === 'backup' && event.success === true) await load('backups', ticket);
        return;
      }
      throw Error('Lost progress');
    }

    async function perform(ticket, output) {
      const { action, event: { request } } = ticket;
      if (jobs[action]) return runBoard(ticket, output);
      if (stores[action]) return load(action, ticket);
      if (action === 'choose' || action === 'external') return chooseFile(action, ticket);
      if (action === 'check') {
        const data = await current.post('/api/backups/check', request);
        if (busy === ticket) output.textContent = Object.hasOwn(checks, data.status) ? checks[data.status] : 'Check unconfirmed.';
      } else if (action === 'compare') {
        const data = await current.compareBackup(request);
        if (busy === ticket) output.textContent = comparison(data);
      } else if (action === 'inspect' || action === 'keep') {
        const inspect = action === 'inspect';
        const url = '/api/firmware-files?' + (inspect ? 'inspect=1' : 'name=' + encodeURIComponent(incoming.name));
        const data = await current.firmwareFile(url, request.ref);
        if (busy !== ticket) return;
        if (inspect) {
          output.textContent = join([details('files', data),
            'Nothing saved. Headers and checksums cannot prove authenticity or board compatibility.']);
        } else {
          if (!safeName(data.name)) throw Error('Unknown stored file');
          incoming = null;
          inspected.textContent = '';
          chosen.textContent = 'Kept as ' + data.name;
          await load('files', ticket);
        }
      } else if (action === 'coverage') {
        definitions.hidden = true;
        entries.replaceChildren();
        const { coverage } = await current.get('/api/firmware-files?coverage=1');
        if (busy !== ticket) return;
        for (const row of coverage) add(entries, 'li', join([row.name, row.id, row.status || unknown, row.reason]));
        definitions.hidden = !coverage.length;
        definitions.open = true;
        output.textContent = coverage.filter(row => row.status === 'Verified offline').length +
          ' of ' + coverage.length + ' definitions verified offline.';
      } else if (action === 'updates') {
        releases.replaceChildren();
        const data = await current.post('/api/firmware-updates', {});
        if (busy !== ticket) return;
        for (const row of data.firmwares) add(releases, 'li', join([row.firmware, row.kept.join(', '), row.said]));
        for (const name of data.unknown) add(releases, 'li', name + ' · Firmware unknown');
        output.textContent = releases.children.length ? data.firmwares.filter(row => row.current === true).length +
          ' of ' + data.firmwares.length + ' known releases current.' : 'No firmware kept.';
      } else if (['delete', 'remove', 'forget'].includes(action)) {
        const store = targets[action];
        const data = await current.remove(stores[store][0] + '/' + encodeURIComponent(request.name));
        if (busy !== ticket) return;
        if (data.deleted !== request.name) throw Error('Unconfirmed removal');
        await load(store, ticket);
        if (busy === ticket) output.textContent = 'Removed ' + request.name + '. ' + output.textContent;
      }
    }

    function failed(action, error, output) {
      if ([401, 403].includes(error?.status)) {
        reset();
        body.hidden = true;
        uncertain.clear();
        warning.textContent = '';
        notice.textContent = 'Access denied. Sign in again.';
        return;
      }
      if (stores[action]) {
        populate(action, []);
        if (action === 'downloads') storage.textContent = '';
      }
      if (action === 'check' && error?.status === 404) output.textContent = checks.missing;
      else if (error?.status === 429) output.textContent = 'Request limit reached. Try again later.';
      else if (error?.status === 409) output.textContent = 'Busy or refused. Refresh before retrying.';
      else if (jobs[action] && action !== 'backup') {
        output.textContent = join([device.port, 'Uncertain write. Check the board before retrying.']);
        uncertain.set(action + current.revision, output.textContent);
      } else output.textContent = 'Request failed. Refresh before retrying.';
    }

    async function execute(ticket) {
      const { action } = ticket;
      const { output, button } = buttons.get(action);
      const restoreFocus = doc.activeElement === button;
      busy = ticket;
      render();
      output.textContent = ticket.item.label + '…';
      try {
        await perform(ticket, output);
      } catch (error) {
        if (busy === ticket) failed(action, error, output);
      } finally {
        if (busy === ticket) {
          busy = null;
          render();
          if (restoreFocus && doc.activeElement === doc.body) button.focus();
        }
      }
    }

    function reset() {
      dismiss();
      busy = incoming = external = null;
      label.value = address.value = '';
      for (const store of Object.keys(stores)) populate(store, []);
      for (const el of body.querySelectorAll('[role=status], [role=alert]')) el.textContent = '';
      entries.replaceChildren();
      releases.replaceChildren();
      definitions.hidden = true;
      identity.textContent = '';
    }

    async function update(next) {
      if (destroyed || next.documentId !== documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= current?.revision) return;
      if (jobs[busy?.action] && busy.action !== 'backup') {
        uncertain.set(busy.action + current.revision, join([device.port, 'Uncertain write. Verify before retrying.']));
      }
      reset();
      const previous = current;
      current = { ...previous, ...next, context: 'document', capabilities: next.capabilities || {} };
      here = next.localOnly === true && next.madeHere === true;
      if (previous && (previous.role !== current.role || !here)) uncertain.clear();
      warning.textContent = '';
      body.hidden = true;
      if (current.denied || !['viewer', 'operator'].includes(current.role) || !current.registry) {
        notice.textContent = 'Access denied. Check workspace permissions.';
        uncertain.clear();
        return;
      }
      if (current.connected !== true) {
        notice.textContent = 'Offline. Reconnect to refresh.';
        return;
      }
      const matches = next.currentDevice && Array.isArray(next.devices) ?
        next.devices.filter(d => typeof d?.port === 'string' && d.port.trim() && (d.id || d.port) === next.currentDevice) : [];
      device = matches.length === 1 && !next.hidden && next.actionable !== false &&
        next.devices.filter(d => d?.port === matches[0].port).length === 1 &&
        matches[0].connected !== false ? { ...matches[0] } : null;
      identity.textContent = device ? join([device.label || device.id, device.port, device.owner && 'Busy · ' + device.owner]) :
        'No board selected. Choose a device in the toolbar.';
      notice.textContent = join([current.fixture && 'Synthetic fixture · No live results', !here && localReason,
        current.role === 'viewer' && 'Read only']);
      body.hidden = false;
      board.box.hidden = backups.box.hidden = current.role !== 'operator';
      choose.hidden = write.hidden = current.role !== 'operator';
      updates.box.hidden = current.role !== 'operator';
      render();
      for (const store of Object.keys(stores)) {
        if (next.revision !== current.revision || body.hidden || destroyed) return;
        const reason = draft(store);
        if (typeof reason === 'string') lists[store].output.textContent = reason;
        else await invoke(store);
      }
    }

    return {
      ready: update(initial), update, invoke, cancelReview: () => dismiss(),
      destroy() {
        destroyed = true;
        listeners.abort();
        reset();
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount, ranges, comparison, result, placement });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCFirmwareFiles = api;
})(globalThis);
