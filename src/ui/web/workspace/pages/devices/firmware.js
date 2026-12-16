(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory(require('../../kit/run-bar.js'));
  else root.CCFirmware = factory(root.CCRunBar);
})(globalThis, function (runBar) {
  'use strict';

  const modes = new Map([
    ['', ['Firmware setting', 'The firmware may erase all settings and user data.']],
    ['app', ['App only', 'Keeps boot files and requests no full erase. Settings may change. Builds requiring an erase are refused.']],
    ['full', ['Full boot chain', 'May replace boot files and erase settings and user data. Requires a complete boot chain.']],
  ]);
  const uf2Note = 'A completed copy does not verify that the board accepted or started the firmware.';
  const localNote = 'Requires local access with remote access off.';
  const VERSION = /^v[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}$/;
  // Marauder keeps its settings in /settings.json on SPIFFS (esp32_marauder/settings.cpp).
  const marauderApp = 'Writes the build into the app partition that the board\'s own partition ' +
    'table gives, and empties the data that says which slot to start, so the board starts the new ' +
    'version. Not written: the bootloader, the partition table, NVS, the SPIFFS partition where ' +
    'Marauder keeps its settings, and the SD card. If the table has no place for the build, ' +
    'nothing is written.';

  // What a board's running version is offered against the listed release. An older or unknown
  // version is offered the app alone first, with a full flash beside it.
  function offer(version, release, why = '') {
    if (!VERSION.test(version || '')) {
      return { text: 'Running version unknown. ' + (why || 'No matching reply.') +
        ' An update writes the app alone to a board that runs Marauder. A full flash sets up any board.',
        update: true, full: true };
    }
    if (!VERSION.test(release || '')) {
      return { text: 'Running ' + version + '. The listed release is unknown. Retry the build lookup to compare.' };
    }
    const current = version.slice(1).split('.').map(Number);
    const target = release.slice(1).split('.').map(Number);
    const i = current.findIndex((part, index) => part !== target[index]);
    if (i < 0) return { text: 'Running ' + version + '. Up to date with the listed release.' };
    if (current[i] > target[i]) return { text: 'Running ' + version + ', newer than the listed release ' + release + '.' };
    return { text: 'Running ' + version + ', older than the listed release ' + release + '.', update: true, full: true };
  }

  function target(row, build) {
    const backend = build?.backend || row.backend;
    const serial = backend !== 'uf2' && (build?.port || row.port) !== 'none';
    return { serial, uf2: backend === 'uf2', esp: serial && backend === 'esptool' };
  }

  function plan({ row, device, build, drive, mode = '', backup, unproven, local }) {
    if (row.reason && row.why !== 'not shown') return { reason: row.reason };
    if (!build?.name) return { reason: 'Choose a build for your board.' };
    const { serial, uf2, esp } = target(row, build);
    if (build.reason) return { reason: build.reason };
    if (serial && !device?.port) return { reason: 'Choose a target port.' };
    if (serial && device.owner) return { reason: 'Port in use by ' + device.owner + '.' };
    if (serial && device.chip && build.chip && device.chip !== build.chip) {
      return { reason: 'No matching build for ' + device.chip + '. Choose a different build.' };
    }
    if ((uf2 || (esp && backup)) && local !== true) return { reason: localNote };
    if (uf2 && !drive) return { reason: 'Find and choose a UF2 bootloader drive.' };
    if (esp && !modes.has(mode)) return { reason: 'Choose a flash mode.' };
    if (row.why === 'not shown' && !unproven) return { reason: 'Review the unproven build warning.' };
    return { request: {
      profile_id: row.name, port: serial ? device.port : '', variant: build.name,
      mode: esp ? mode : '', pre_backup: esp && Boolean(backup),
      unproven: row.why === 'not shown', uf2_drive: uf2 ? drive : '',
    } };
  }

  function outcome(result) {
    if (result?.error) return 'Request refused. ' + result.error;
    if (result?.busy) return 'Busy. The job did not start.';
    if (result?.stopped === 'cancelled') return 'Cancelled. Verify the board before retrying.';
    if (result?.wrote === false && result.message) return result.message;
    if (result?.choose_from?.length) return 'Choose a build for ' + (result.chip || 'this board') + '.';
    if (result?.status === 'flashing') return 'Request accepted. Write unverified.';
    if (result?.wrote === true && result.verified === true) return 'Simulated write verified. Boot unknown.';
    if (result?.wrote === true) return 'Write reported. Contents unverified.';
    if (result?.wrote === false) return 'No write reported. Check the build and prerequisites.';
    return 'Uncertain write. Device state unknown. Verify before retrying.';
  }

  function proof(requirements) {
    if (requirements?.hardware_proven === false) return 'Not proven on real hardware yet.';
    if (requirements?.hardware_proven === true) return 'Hardware proof reported in fixture only.';
    return 'Hardware proof unknown.';
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const { documentId } = initial;
    let current;
    let page;
    let closeDialog;
    let destroyed = false;

    function add(parent, tag, text = '', style = '') {
      const el = doc.createElement(tag);
      el.className = style;
      el.textContent = text;
      parent.append(el);
      return el;
    }

    function field(parent, type, name) {
      const input = add(parent, type === 'select' ? 'select' : 'input');
      if (type !== 'select') input.type = type;
      input.setAttribute('aria-label', name);
      if (type === 'search') input.placeholder = name;
      return input;
    }

    function option(select, value, text) {
      add(select, 'option', text).value = value;
    }

    function disable(control, reason) {
      control.disabled = Boolean(reason);
      control.title = reason || '';
      if (reason) control.setAttribute('aria-description', reason);
      else control.removeAttribute('aria-description');
    }

    function button(parent, name, click) {
      const el = add(parent, 'button', name);
      el.type = 'button';
      el.onclick = click;
      return el;
    }

    function status(parent, text = '') {
      const el = add(parent, 'div', text, 'ws-secondary');
      el.setAttribute('role', 'status');
      return el;
    }

    function render(container, context) {
      const { registry, fixture, revision, capabilities } = context;
      const active = () => page === container && !destroyed;
      const command = name => registry.commands.find(item => item.id === 'firmware.' + name);
      const reason = name => registry.reason('firmware.' + name, context);
      function event(name, request) {
        const id = 'firmware.' + name;
        const value = { id, registryRevision: registry.revision, documentId, revision, request };
        const item = registry.resolve(value, context);
        if (item.handler !== id || item.page !== 'firmware') throw Error('Invalid firmware handler');
        return value;
      }
      function action(parent, name, click, request = {}) {
        const item = command(name);
        const control = button(parent, item?.label || 'Unavailable', () => {
          if (active() && !reason(name)) click(event(name, request));
        });
        disable(control, reason(name));
        return control;
      }
      const line = parent => add(parent, 'div', '', 'fw-line');
      const group = (parent, title, open = false) => {
        const details = add(parent, 'details');
        add(details, 'summary', title);
        details.open = open;
        return details;
      };
      const checkbox = (parent, title) => {
        const label = add(parent, 'label', '', 'fw-line');
        const input = field(label, 'checkbox', title);
        add(label, 'span', title);
        return input;
      };

      const banner = line(container);
      add(banner, 'h2', 'Flash Firmware');
      add(banner, 'strong', 'Synthetic fixture · Simulation only', 'ws-warning');
      add(banner, 'span', 'No device access. No firmware is written.', 'ws-secondary');
      const setup = add(container, 'div', '', 'fw-setup');
      const ports = add(setup, 'section');
      const portLine = line(ports);
      add(portLine, 'h3', 'Target Port');
      const port = field(portLine, 'select', 'Port');
      option(port, '', 'Choose a port');
      const devices = fixture.devices || [];
      for (const device of devices) option(port, device.port, device.port + (device.owner ? ' · ' + device.owner : ''));
      const portNote = status(ports);
      const help = group(ports, 'Download mode help');
      add(help, 'p', 'Check the USB data cable and close the serial monitor. On boards with BOOT and EN/RST, hold BOOT, tap EN/RST and release BOOT when the board connects.');
      const volumes = add(setup, 'section');
      const volumeLine = line(volumes);
      add(volumeLine, 'h3', 'UF2 bootloader drive');
      const find = action(volumeLine, 'drives', findDrives);
      const drive = field(volumeLine, 'select', 'UF2 bootloader drive');
      const driveNote = status(volumes, reason('drives') || 'A board in UF2 bootloader mode appears as a drive.');
      function resetDrive() {
        drive.replaceChildren();
        option(drive, '', 'Find drives first');
        disable(drive, reason('drives') || 'Find drives first');
      }
      resetDrive();
      async function findDrives() {
        resetDrive();
        refresh();
        disable(find, 'Looking for drives.');
        driveNote.textContent = 'Looking for UF2 drives…';
        try {
          const data = await fixture.get('/api/uf2/drives');
          if (!active()) return;
          if (!Array.isArray(data.drives)) throw Error();
          drive.replaceChildren();
          option(drive, '', 'Choose a UF2 drive');
          for (const entry of data.drives) {
            if (entry.drive && entry.label) option(drive, entry.drive, entry.label);
          }
          const empty = drive.options.length === 1;
          driveNote.textContent = empty ? 'No identified UF2 drive found. Check bootloader mode.' :
            'Choose the drive belonging to your board. ' + uf2Note;
          disable(drive, empty && driveNote.textContent);
        } catch {
          driveNote.textContent = 'Drive list unavailable. Try Find UF2 drives again.';
        }
        disable(find, reason('drives'));
      }

      const panels = add(container, 'div', '', 'fw-panels');
      const catalog = add(panels, 'section');
      catalog.setAttribute('aria-label', 'Firmware device selection');
      add(catalog, 'h3', 'Firmware', 'fw-title');
      const filters = line(catalog);
      const search = field(filters, 'search', 'Search firmware');
      const category = field(filters, 'select', 'Filter firmware by category');
      option(category, '', 'All categories');
      const rows = fixture.rows || [];
      for (const cat of new Set(rows.map(row => row.cat))) option(category, cat, cat);
      const actions = line(catalog);
      const collapse = action(actions, 'collapse', () => toggle(false));
      const expand = action(actions, 'expand', () => toggle(true));
      const recon = action(actions, 'recon', () => inspect('recon', recon));
      const groups = add(catalog, 'div');
      const outside = group(catalog, 'Outside the firmware catalog');
      add(outside, 'p', 'ESP32-DIV serial fork · Parser and command catalog only. Firmware has not shipped.');
      add(outside, 'p', 'Pineapple Pager · Unsupported. No live driver.');
      add(outside, 'p', 'AntiHunter · Saved incident import only.');
      const detail = add(panels, 'section');
      const records = add(container, 'section');
      records.setAttribute('aria-label', 'Simulated requests');
      const history = [];
      const dialog = add(container, 'dialog');
      let opener;
      let bar;
      let row;
      let selection;
      let builds = [];
      let lookup = 0;
      let form;
      let pending = false;
      // The last version read on the chosen port: { port, version, why }.
      let reading = null;
      const device = () => devices.find(item => item.port === port.value);
      const selected = () => builds.find(item => item.name === form?.variant.value);

      function close() {
        bar?.dismiss();
        if (dialog.open) dialog.close();
        dialog.replaceChildren();
        opener?.focus();
        opener = null;
      }
      closeDialog = close;

      function open(title, from, review = false) {
        opener = from;
        dialog.setAttribute('aria-label', title);
        const head = line(dialog);
        const stop = button(head, 'STOP ALL', () => {
          close();
          doc.getElementById('stop-all')?.click();
        });
        stop.className = 'emergency';
        add(head, 'h3', title);
        add(dialog, 'strong', 'Synthetic fixture · Simulation only', 'ws-warning');
        const content = add(dialog, 'div', '', 'fw-body');
        const controls = line(dialog);
        const cancel = button(controls, review ? 'Cancel' : 'Close', close);
        dialog.showModal();
        cancel.focus();
        return { content, controls };
      }
      dialog.oncancel = e => { e.preventDefault(); close(); };
      dialog.onkeydown = e => {
        if (e.key !== 'Tab') return;
        const buttons = dialog.querySelectorAll('button:enabled');
        const first = buttons[0], last = buttons[buttons.length - 1];
        if (e.shiftKey && doc.activeElement === first || !e.shiftKey && doc.activeElement === last) {
          e.preventDefault();
          (e.shiftKey ? last : first).focus();
        }
      };

      function inspect(kind, from) {
        const recon = kind === 'recon';
        const build = selected()?.name || '';
        const { content, controls } = open(recon ? 'Recon tools' : row.name + ' ' + kind, from);
        if (!recon) {
          add(content, 'p', build ? 'Build · ' + build : 'No build chosen');
          if (row.danger) add(content, 'strong', row.danger, 'ws-danger');
          if (row.reason) add(content, 'p', row.reason, 'ws-warning');
        }
        if (kind === 'capabilities') {
          add(content, 'p', 'Family coverage · ' + (row.coverage ? 'Partial' : 'Firmware only'));
          add(content, 'p', 'Interface · ' + (row.coverage?.channel || 'No dedicated driver listed.'));
          add(content, 'p', 'Device view · ' + (row.coverage?.view || 'No dedicated device view.'));
          add(content, 'p', proof(row.requirements));
          return;
        }
        if (recon) add(content, 'p', 'A local check may run a tool to read its version. This preview only reads a fixture.');
        const results = status(content);
        const name = recon ? 'check-recon' : 'check';
        const check = action(controls, name, () => load(true));
        async function load(probe) {
          disable(check, 'Checking tools.');
          results.textContent = probe ? 'Checking versions…' : 'Looking up requirements…';
          try {
            const url = recon ? '/api/recon/requirements' : '/api/firmware-requirements?' +
              new URLSearchParams({ profile_id: row.id, build, check_versions: probe ? '1' : '0' });
            const data = await fixture.get(url);
            if (!active() || !dialog.contains(content)) return;
            if (data.error) throw Error();
            const tools = recon ? [data.nmap, data.builtin] : data.requirements || [];
            results.textContent = data.no_external_tool || data.unknown_tool || '';
            for (const tool of tools.filter(Boolean)) {
              const info = [tool.id, tool.purpose || tool.no_external_tool, tool.state || 'Unknown',
                tool.version, tool.version_reason, tool.compatibility, tool.compatibility_reason, tool.next_step];
              add(results, 'p', info.filter(Boolean).join(' · '));
            }
            if (!recon) add(results, 'p', proof(data));
          } catch {
            results.textContent = 'Tool requirements unavailable. Close and try again.';
          }
          disable(check, reason(name));
        }
        if (!recon) load(false);
      }

      function toggle(show) {
        for (const details of groups.children) details.open = show;
        if (!show) choose(null);
        collapse.hidden = !show;
        expand.hidden = show;
        (show ? collapse : expand).focus();
      }

      function filter() {
        groups.replaceChildren();
        collapse.hidden = false;
        expand.hidden = true;
        const categories = new Map();
        for (const item of rows) {
          if (category.value && category.value !== item.cat) continue;
          if (![item.name, item.label, item.cat].join(' ').toLowerCase().includes(search.value.trim().toLowerCase())) continue;
          const title = item.reason && item.why !== 'not shown' ? 'Not available from this workspace' : item.cat;
          if (!categories.has(title)) {
            const section = group(groups, title, true);
            section.ontoggle = () => {
              if (!section.open && selection && section.contains(selection)) choose(null);
            };
            categories.set(title, section);
          }
          const entry = add(categories.get(title), 'div', '', 'fw-entry');
          const pick = button(entry, item.name, () => choose(item, pick));
          pick.setAttribute('aria-pressed', String(row === item));
          add(entry, 'span', item.label || item.backend, 'ws-secondary');
          if (item.danger) add(entry, 'strong', item.danger, 'ws-danger');
          if (item.reason) add(entry, 'p', item.reason, 'ws-warning');
        }
        if (!categories.size) status(groups, rows.length ? 'No matching firmware. Clear the filters.' : 'No firmware available.');
        choose(null);
      }

      function choose(item, pick) {
        lookup++;
        selection?.setAttribute('aria-pressed', 'false');
        selection = pick;
        selection?.setAttribute('aria-pressed', 'true');
        row = item;
        builds = [];
        bar = form = null;
        detail.replaceChildren();
        if (!row) {
          add(detail, 'h3', 'Board / Variant', 'fw-title');
          status(detail, 'Pick firmware to list its board builds.');
          return;
        }
        const title = line(detail);
        add(title, 'h3', row.name);
        if (row.danger) add(title, 'strong', row.danger, 'ws-danger');
        const caps = action(title, 'capabilities', () => inspect('capabilities', caps));
        const tools = action(title, 'tools', () => inspect('tools', tools));
        const tool = row.tool_found === true ? 'installed' : row.tool_found === false ? 'not installed' :
          row.tool_found === 'fetch' ? 'download required' : 'availability unknown';
        add(detail, 'p', (row.tool || 'Tool') + ' · ' + tool + ' · ' + proof(row.requirements), 'ws-secondary');
        if (row.reason) add(detail, 'p', row.reason, 'ws-warning');
        if (row.reason && row.why !== 'not shown') return;
        let versionView = null;
        if (row.id === 'marauder') {
          const versionLine = line(detail);
          const read = button(versionLine, command('version')?.label || 'Unavailable', () => readRunning());
          disable(read, reason('version'));
          const update = button(versionLine, 'Update the app alone', () => flashAs('app', update));
          update.className = 'ws-danger';
          const full = button(versionLine, 'Flash in full', () => flashAs('full', full));
          versionView = { read, update, full, text: status(detail), note: '' };
        }
        const picker = line(detail);
        add(picker, 'strong', 'Board / Variant');
        const variant = field(picker, 'select', 'Build of ' + row.name + ' for your board');
        const retry = action(picker, 'variants', lookupBuilds, { profile: row.name });
        const note = status(detail);
        const compare = group(detail, 'Find and compare builds', true);
        const filterLine = line(compare);
        const query = field(filterLine, 'search', 'Filter builds for ' + row.name);
        query.placeholder = 'Board, build, chip, language or mode';
        const count = status(filterLine);
        const options = add(compare, 'div');
        const settings = add(detail, 'div', '', 'fw-settings');
        const modeLine = line(settings);
        add(modeLine, 'strong', 'Flash mode');
        const mode = field(modeLine, 'select', 'Flash mode for ' + row.name);
        for (const [value, [text]] of modes) option(mode, value, text);
        const backup = checkbox(modeLine, 'Back up this board before flashing');
        disable(backup, capabilities.local !== true && localNote);
        add(settings, 'p', 'Backup requires local access with remote access off. A failed backup or unknown flash size stops the write.', 'ws-secondary');
        const warning = status(detail);
        warning.className = 'ws-warning';
        const ack = checkbox(detail, 'I acknowledge this unproven build');
        ack.parentElement.hidden = row.why !== 'not shown';
        const commands = line(detail);
        const itemFlash = command('flash');
        const badge = itemFlash?.dangerClass.join(' · ') || 'Unavailable';
        const flash = button(commands, (itemFlash?.label || 'Flash') + ' · ' + badge, () => start(flash));
        flash.className = 'ws-danger';
        const state = status(commands);
        const literal = field(detail, 'text', 'Literal request');
        literal.className = 'ws-data';
        const runLine = line(detail);
        add(runLine, 'strong', [badge, row.danger].filter(Boolean).join(' · '), 'ws-danger');
        const copy = button(runLine, 'Copy', async () => {
          try {
            await (context.copy || (value => doc.defaultView.navigator.clipboard.writeText(value)))(literal.value);
            state.textContent = 'Request copied.';
          } catch {
            literal.select();
            state.textContent = 'Copy unavailable. Copy the selected text.';
          }
        });
        const past = field(runLine, 'select', 'History');
        const run = button(runLine, 'Run', () => start(run));
        form = { variant, query, note, retry, count, options, mode, backup, ack, settings,
          warning, flash, state, literal, copy, past, run, problem: '', versionView, release: '' };
        query.oninput = compareBuilds;
        variant.onchange = () => {
          mode.value = '';
          backup.checked = false;
          drive.value = '';
          compareBuilds();
          refresh();
        };
        mode.onchange = backup.onchange = () => refresh();
        ack.onchange = () => refresh(true);
        literal.oninput = () => {
          bar?.editLiteral(literal.value);
          validate();
        };
        past.onchange = () => {
          if (!past.value) return;
          const saved = history[Number(past.value)];
          past.value = '';
          variant.value = saved.variant;
          port.value = saved.port;
          drive.value = '';
          mode.value = saved.mode;
          backup.checked = saved.pre_backup;
          query.value = '';
          compareBuilds();
          refresh();
        };
        showHistory();
        if (reason('variants')) {
          form.problem = reason('variants');
          refresh();
        } else lookupBuilds(event('variants', { profile: row.name }));
      }

      function showHistory() {
        if (!form) return;
        form.past.replaceChildren();
        option(form.past, '', 'History');
        history.forEach((request, i) => {
          if (request.profile_id === row.name && builds.some(build => build.name === request.variant)) {
            option(form.past, String(i), [request.variant, request.port || request.uf2_drive,
              request.mode, request.pre_backup && 'Backup'].filter(Boolean).join(' · '));
          }
        });
        disable(form.past, form.past.options.length === 1 && 'No previous requests for these builds.');
      }

      async function lookupBuilds({ request }) {
        const ticket = ++lookup;
        const { variant, retry, note } = form;
        const previous = variant.value;
        form.problem = note.textContent = 'Looking up builds…';
        disable(variant, form.problem);
        disable(retry, form.problem);
        refresh();
        let data;
        try {
          data = await fixture.get('/api/variants?profile=' + encodeURIComponent(request.profile));
        } catch {
          data = null;
        }
        if (!active() || ticket !== lookup) return;
        const failed = !Array.isArray(data?.variants) || data.fetched === false;
        if (Array.isArray(data?.variants) && (!failed || !builds.length)) {
          builds = data.variants.filter(item => item.name);
        }
        variant.replaceChildren();
        option(variant, '', 'No build chosen');
        for (const build of builds) option(variant, build.name, build.label || build.name);
        const lost = previous && !builds.some(build => build.name === previous);
        if (!lost) variant.value = previous;
        if (!failed) form.release = typeof data.release === 'string' ? data.release : '';
        form.problem = failed ? 'Build list unavailable. Retry lookup.' :
          !builds.length ? 'No matching build. Try another firmware or retry lookup.' : '';
        note.textContent = [form.problem, failed && builds.length && 'Showing previous builds.',
          data?.release && 'Listed release ' + data.release + '.',
          lost && 'Previous build no longer listed.', data?.asked && 'List from ' + data.asked + '.',
          data?.note, data?.not_asked, data?.error, data?.problem, data?.wait_until && 'Retry after ' + data.wait_until + '.']
          .filter(Boolean).join(' ');
        disable(retry, reason('variants'));
        disable(variant, form.problem);
        showHistory();
        compareBuilds();
        refresh();
      }

      function compareBuilds() {
        const { query, variant, options, count } = form;
        options.replaceChildren();
        const terms = query.value.toLowerCase().trim().split(/\s+/);
        let matches = 0;
        let pinned = false;
        for (const build of builds) {
          const facts = [build.label || build.name, build.chip || 'Unknown', build.language || 'Unknown',
            build.mode || 'Unknown', build.kept || 'Unknown'];
          const text = [build.name, ...facts].join(' ').toLowerCase();
          const match = terms.every(term => text.includes(term));
          const chosen = build.name === variant.value;
          if (match) matches++;
          else if (chosen) pinned = true;
          else continue;
          const line = add(options, 'div', '', 'fw-build');
          const pick = action(line, 'choose', () => {
            variant.value = build.name;
            variant.onchange();
            variant.focus();
          }, { variant: build.name });
          if (chosen) pick.textContent = 'Selected';
          disable(pick, reason('choose') || form.problem || (chosen && 'Already selected.'));
          add(line, 'strong', facts[0]);
          add(line, 'span', 'Chip · ' + facts[1] + ' / Language · ' + facts[2]);
          add(line, 'span', 'Mode · ' + facts[3] + ' / Local release · ' + facts[4]);
        }
        count.textContent = (matches ? matches + ' of ' + builds.length + ' builds' : 'No matching builds.') +
          (pinned ? ' Selected build also shown.' : '');
      }

      function refresh(keepAck = false) {
        if (dialog.open) close();
        portNote.textContent = device()?.owner ? 'Port in use by ' + device().owner + '.' :
          !devices.length ? 'No devices in this fixture.' : 'Serial firmware needs a port free of other tools.';
        if (!form) return;
        const build = selected();
        const { esp, uf2, serial } = target(row, build);
        form.settings.hidden = !esp;
        if (!keepAck) form.ack.checked = false;
        const marauder = row.id === 'marauder' && form.mode.value === 'app';
        form.warning.textContent = uf2 ? uf2Note : esp ? (marauder ? marauderApp : modes.get(form.mode.value)[1]) :
          serial ? 'Writing firmware replaces the current contents.' : 'This tool finds its device without a serial port.';
        const { request, reason: problem } = plan({ row, build, device: device(), drive: drive.value,
          mode: form.mode.value, backup: form.backup.checked, unproven: form.ack.checked, local: capabilities.local });
        const descriptor = command('flash');
        const classified = descriptor?.confirmation === 'required' &&
          ['WRITES', 'ERASES'].every(risk => descriptor.dangerClass.includes(risk));
        form.blocked = reason('flash') || (!classified && 'Flash classification unavailable.') || form.problem || problem ||
          (typeof fixture.replay !== 'function' && 'No simulation available.');
        bar = null;
        form.literal.value = '';
        if (!form.blocked) {
          const literal = JSON.stringify(request);
          const consequence = [row.danger, row.reason, form.warning.textContent,
            'Flashing overwrites firmware and cannot be undone mid-write.',
            request.pre_backup && 'Back up first. Stop if backup fails.'].filter(Boolean).join(' ');
          bar = runBar.create({
            documentId, revision, descriptor: { ...descriptor, consequence,
              qualifiers: row.danger ? [row.danger] : [], fields: [{ id: 'request', label: 'Request' }] },
            inputs: { request: literal },
            context: { objects: [row.name, request.variant], scope: request.port || request.uf2_drive || row.label },
            adapter: {
              format: values => values.request,
              parse: value => value === literal ? { request: value } : null,
              validate: job => active() && job.literal === literal && Boolean(event('flash', request)),
              submit: job => replay(event('flash', request), job),
              cancel: () => cancelButton?.click(),
            },
          });
          form.literal.value = bar.draft.literal;
        }
        validate();
        showOffer();
      }

      function showOffer() {
        const view = form?.versionView;
        if (!view) return;
        const shown = reading ? offer(reading.version, form.release, reading.why) : { text: view.note };
        view.text.textContent = shown.text;
        view.update.hidden = !shown.update;
        view.full.hidden = !shown.full;
        view.update.textContent = VERSION.test(form.release) ? 'Update to ' + form.release : 'Update the app alone';
      }

      async function readRunning() {
        const view = form?.versionView;
        if (!view || !active() || reason('version')) return;
        if (!port.value) {
          view.text.textContent = 'Choose a target port.';
          return;
        }
        const value = event('version', { port: port.value, command: 'protocolinfo', read_version: true });
        reading = null;
        view.note = 'Reading version…';
        disable(view.read, view.note);
        showOffer();
        let answer;
        try {
          answer = await fixture.replay(value);
        } catch {
          answer = null;
        }
        if (!active() || form?.versionView !== view) return;
        view.note = '';
        disable(view.read, reason('version'));
        if (value.request.port !== port.value) return showOffer();
        reading = { port: value.request.port, version: answer?.running || null,
          why: answer?.error ? String(answer.error).replace(/\.?$/, '.') : answer ? '' : 'Check the connection.' };
        showOffer();
      }

      // The update and the full flash are this firmware's own flash, in the mode each names.
      function flashAs(mode, from) {
        if (!form || !active()) return;
        form.mode.value = mode;
        refresh();
        if (!selected()) form.variant.focus();
        else start(from);
      }

      function validate() {
        const problem = form.blocked || (pending && 'Waiting for the simulated request.') || bar?.error;
        disable(form.flash, problem);
        disable(form.run, problem);
        disable(form.copy, !form.literal.value && 'Choose a complete request.');
        disable(form.literal, form.blocked);
        form.state.textContent = problem || 'Ready for review.';
      }

      function start(from) {
        if (dialog.open || pending || !bar?.start()) return;
        const review = bar.review;
        const { content, controls } = open('Flash · ' + review.badge, from, true);
        add(content, 'strong', review.badge, 'ws-danger');
        add(content, 'p', [review.scope, ...review.objects, 'Revision ' + review.revision].join(' · '));
        add(content, 'p', review.consequence, 'ws-warning');
        add(content, 'code', review.literal);
        button(controls, 'Simulate flash', () => {
          if (active() && bar?.confirm(review)) close();
        });
      }

      let cancelButton;
      async function replay(value, job) {
        const submitted = bar;
        pending = true;
        history.unshift(value.request);
        showHistory();
        validate();
        const record = add(records, 'div', '', 'fw-record');
        add(record, 'strong', 'Simulated flash · ' + job.consent.badge, 'ws-danger');
        add(record, 'code', job.literal);
        const result = status(record, 'Requested. Write state unknown.');
        let answer;
        try {
          answer = await fixture.replay(value);
        } catch {
          answer = null;
        }
        if (!active()) return;
        const { port, profile_id } = value.request;
        const accepted = answer?.status === 'flashing';
        if (accepted && (answer.port !== port || answer.profile !== profile_id || !answer.flash)) answer = null;
        result.textContent = outcome(answer);
        if (reading?.port === port && answer?.wrote !== false) {
          reading = null;
          if (form?.versionView) form.versionView.note = 'The board was written. Connect and read the running version again.';
        }
        if (submitted === bar && Array.isArray(answer?.choose_from) && answer.choose_from.length) {
          const choices = answer.choose_from.map(choice => typeof choice === 'string' ? { name: choice } : choice);
          builds = choices.map(choice => ({ ...builds.find(item => item.name === choice.name),
            chip: answer.chip, ...choice }));
          form.variant.replaceChildren();
          option(form.variant, '', 'Choose a build');
          for (const build of builds) option(form.variant, build.name, build.label || build.name);
          form.note.textContent = result.textContent;
          form.query.value = '';
          compareBuilds();
          showHistory();
        }
        if (answer?.status === 'flashing') {
          const work = answer.flash;
          const stop = action(record, 'cancel', request => {
            const { content, controls } = open('Cancel ' + work + ' · WRITES', stop, true);
            add(content, 'p', job.literal);
            add(content, 'p', 'A write in progress will continue. Keep the board connected until the final result.');
            button(controls, 'Request safe stop', async () => {
              if (!active() || reason('cancel')) return;
              close();
              disable(stop, 'Waiting for a response.');
              result.textContent = 'Requesting a safe stop…';
              let reply;
              try {
                reply = await fixture.replay(request);
              } catch {
                reply = null;
              }
              if (!active()) return;
              if (reply?.cancel_requested === true && reply.work === work && reply.port === port) {
                result.textContent = 'Stop requested. Waiting for the final result. Write unverified.';
              } else {
                result.textContent = reply?.error === 'cannot_stop' || reply?.error === 'confirm_required' ?
                  'The write may continue. Keep the board connected until the final result.' :
                  'Stop unconfirmed. Check progress or try again.';
                disable(stop, reason('cancel'));
              }
            });
          }, { port, work });
          if (command('cancel')) stop.textContent += ' ' + work;
          cancelButton = stop;
        } else {
          action(record, 'dismiss', () => record.remove());
        }
        pending = false;
        if (submitted === bar) {
          drive.value = '';
          refresh();
        } else if (form) validate();
      }

      container.onkeydown = e => {
        if (e.defaultPrevented || e.isComposing || e.altKey || e.metaKey || dialog.open) return;
        if (e.key === '/' && !e.ctrlKey && !e.target.matches('input, select')) {
          e.preventDefault();
          search.focus();
        } else if (e.key === 'F5' && !e.ctrlKey && e.shiftKey && cancelButton) {
          e.preventDefault();
          if (!e.repeat) cancelButton.click();
        } else if (form && !e.shiftKey && (e.ctrlKey ? e.key === 'Enter' : e.key === 'F5')) {
          e.preventDefault();
          if (!e.repeat) start(doc.activeElement);
        }
      };
      port.onchange = () => {
        reading = null;
        if (form?.versionView) form.versionView.note = '';
        refresh();
      };
      drive.onchange = () => refresh();
      search.oninput = category.onchange = filter;
      event('catalog', {});
      filter();
      refresh();
    }

    function dismiss() {
      closeDialog?.();
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= (current?.revision ?? -1)) return;
      dismiss();
      closeDialog = null;
      current = { ...current, ...next, context: 'document' };
      page?.remove();
      page = add(host, 'section', '', 'fw-page');
      page.setAttribute('aria-label', 'Firmware');
      if (current.denied || !current.registry) return status(page, 'Firmware access denied.');
      if (current.connected === false) return status(page, 'Offline. Reconnect to refresh the snapshot.');
      if (current.fixture?.synthetic !== true) return status(page, 'Load a synthetic firmware fixture.');
      current.capabilities = { fixture: true, ...current.capabilities };
      const blocked = current.registry.reason('firmware.catalog', current);
      if (blocked) return status(page, blocked);
      render(page, current);
    }

    doc.addEventListener('cancelConfirmation', dismiss);
    update(initial);
    return {
      update, dismiss,
      destroy() {
        destroyed = true;
        doc.removeEventListener('cancelConfirmation', dismiss);
        dismiss();
        page.remove();
      },
    };
  }

  return Object.freeze({ version: 1, mount, plan, outcome, offer });
});
