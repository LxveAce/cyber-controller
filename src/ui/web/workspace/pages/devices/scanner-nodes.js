(function (root) {
  'use strict';

  const registry = typeof module === 'object' && module.exports
    ? require('../../kit/registry.js') : root.CCCommandRegistry;
  const panes = ['Boards', 'Hub', 'Firmware'];
  const effects = {
    open: 'Open the selected USB link.',
    close: 'Close this link. The board may still be running.',
    save: 'Save this board and its preferences locally.',
    remove: 'Remove the saved preferences for this board.',
    identify: 'Ask this board to blink its light.',
    light: 'Write the light setting to the board.',
    restart: 'Restart the board. This ends any sweep in progress.',
    pair: 'Allow radio pairing requests for 60 seconds.',
    'close-pairing': 'End the pairing window.',
    make: 'Change this wired board to the radio hub role.',
    unpair: 'Clear pairing on this board.',
    admit: 'Add the requesting board to this hub.',
    check: 'Ask the member to reply by radio.',
    forget: 'Remove this member from the hub.',
  };

  function createRegistry({ slug, version, commands }) {
    if (slug !== 'scanner-nodes') throw Error('Invalid scanner page');
    return registry.createRegistry({ version, commands, revision: 'scanner-fixture-v1', disabled: {} }, {
      pages: [slug], roles: ['operator', 'viewer'], contexts: ['document'],
      capabilities: ['fixture', 'local'],
      handlers: [...Object.keys(effects), 'stop', 'flash', 'folder'].map(key => 'scanners.' + key),
    });
  }

  function hubRole(state, hub) {
    if (!hub) return { status: 'unavailable', text: 'Hub report unavailable.' };
    const issue = hub.discrepancies.find(d =>
      d.kind === 'hub_not_linked' || d.kind === 'hub_role_unconfirmed');
    const id = issue?.id || hub.last_hub;
    if (!id) return { status: 'absent', text: 'No hub reported. Open a wired board on Boards.' };
    const node = state.nodes.find(n => n.id === id);
    const linked = node?.link_state === 'ready' && !node.via && !node.wireless &&
      state.links.some(l => l.node_id === id && l.port === node.port && l.state === 'ready');
    if (!linked || issue?.kind === 'hub_not_linked') {
      return { id, status: 'absent', text: 'Previous hub is not linked. Check USB links.' };
    }
    if (issue || node.role !== 'hub' || node.is_hub !== true) {
      return { id, status: 'unconfirmed', text: 'Hub role not confirmed yet. Wait for a role report.' };
    }
    return { id, status: 'confirmed', text: 'Active hub.' };
  }

  const metrics = ['Sweeps', 'Networks', 'Devices', 'Dropped', 'Lost', 'Bad lines'];

  function counts(health = {}) {
    // The registry initializes counters to zero before the first status report.
    const reported = Number.isSafeInteger(health.last_sweep_ms) && health.last_sweep_ms >= 0;
    return [health.sweeps, health.networks, health.devices, health.board_dropped,
      health.seq_lost, health.bad_lines].map((value, index) =>
      Number.isSafeInteger(value) && value >= 0 && (reported || (index >= 4 && value > 0))
        ? value : null);
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const { documentId, emit, requestStop } = context;
    let current = { ...context, revision: context.revision - 1 };
    let fixture, role, access, active, dialog;
    const join = (...parts) => parts.filter(v => v !== undefined && v !== null && v !== '').join(' · ');

    function add(parent, tag, text, style) {
      const el = doc.createElement(tag);
      if (style) el.className = style;
      if (text != null) el.textContent = text;
      parent.append(el);
      return el;
    }

    function button(parent, text, click) {
      const el = add(parent, 'button', text);
      el.type = 'button';
      el.onclick = click;
      return el;
    }

    function section(parent, title) {
      const box = add(parent, 'section', null, 'sn-section');
      add(box, 'h2', title);
      return box;
    }

    function line(parent, text, style = '') {
      return add(parent, 'div', text, 'sn-line ' + style);
    }

    const page = add(host, 'section', null, 'scanner-nodes');
    page.setAttribute('aria-label', 'Devices / Scanner nodes');
    const head = add(page, 'div', null, 'sn-head');
    const tabs = add(head, 'div');
    tabs.setAttribute('role', 'tablist');
    tabs.setAttribute('aria-label', 'Scanner nodes');
    const source = add(head, 'span', '', 'ws-warning');
    const status = line(page, '', 'ws-status');
    status.setAttribute('role', 'status');
    const panels = panes.map((label, index) => {
      const tab = button(tabs, label, () => select(index, true));
      const panel = add(page, 'div', null, 'sn-panel');
      tab.id = documentId + '-scanner-' + index;
      panel.id = tab.id + '-panel';
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-controls', panel.id);
      panel.setAttribute('role', 'tabpanel');
      panel.setAttribute('aria-labelledby', tab.id);
      tab.onkeydown = e => {
        const next = { ArrowRight: (index + 1) % panes.length,
          ArrowLeft: (index + panes.length - 1) % panes.length, Home: 0, End: panes.length - 1 };
        if (!Object.hasOwn(next, e.key) || e.ctrlKey || e.altKey || e.metaKey) return;
        e.preventDefault();
        select(next[e.key], true);
      };
      return panel;
    });

    function select(index, notify) {
      active = index;
      panels.forEach((panel, i) => {
        panel.hidden = index !== i;
        tabs.children[i].tabIndex = index === i ? 0 : -1;
        tabs.children[i].setAttribute('aria-selected', index === i);
      });
      if (notify) {
        tabs.children[index].focus();
        emit({ type: 'paneChanged', documentId, revision: current.revision, pane: panes[index].toLowerCase() });
      }
    }

    function dismiss(message) {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
      status.textContent = message;
    }

    function review(item, request, reply, accept) {
      const box = dialog = add(page, 'dialog');
      box.setAttribute('aria-label', 'Review scanner request');
      button(box, 'STOP ALL', () => {
        dismiss('Cancelled.');
        requestStop();
      }).className = 'emergency';
      const risk = item.dangerClass.join(' + ');
      add(box, 'h2', item.label + ' · ' + risk, 'ws-danger');
      const key = item.id.slice('scanners.'.length);
      line(box, 'Fixture · Revision ' + current.revision + ' · No request will be sent.');
      line(box, JSON.stringify(request), 'ws-data');
      line(box, key === 'remove' ? 'Remove ' + request.id + ' from saved boards?' : effects[key]);
      for (const reason of [reply?.level, ...(reply?.reasons || []), ...(reply?.notes || [])]) {
        if (reason) line(box, reason, 'ws-warning');
      }
      line(box, 'Proceed?');
      const actions = line(box);
      const cancel = button(actions, 'Cancel', () => dismiss('Cancelled.'));
      button(actions, item.label + ' · ' + risk, () => {
        if (dialog !== box) return;
        dismiss('');
        accept();
      });
      box.oncancel = e => { e.preventDefault(); dismiss('Cancelled.'); };
      box.showModal();
      cancel.focus();
    }

    function action(parent, key, request, reason, label) {
      const id = 'scanners.' + key;
      const commands = current.registry;
      const item = commands.commands.find(c => c.id === id);
      if (!item) return;
      const risk = item.dangerClass.join(' + ');
      const b = button(parent, label || item.label, () => {
        if (!page.contains(b) || b.disabled || dialog) return;
        const data = typeof request === 'function' ? request() : request;
        if (!data) return;
        const event = { id, documentId, revision: current.revision, registryRevision: commands.revision,
          request: data };
        commands.resolve(event, access);
        const reply = fixture.results?.find(r => r.id === id &&
          Object.keys(data).every(k => r.request[k] === data[k]))?.reply;
        function finish() {
          commands.resolve(event, access);
          if (key === 'flash') {
            emit({ type: 'navigate', documentId, revision: current.revision, page: 'firmware' });
            return;
          }
          const outcome = key === 'folder' ? folderResult(data.folder)
            : reply?.outcome || reply?.detail || reply?.message || reply?.reason ||
              (reply?.error === 'confirm_required' ? 'Review complete. Result unknown.' : reply?.error) ||
              (reply?.ok === false ? 'Request failed.' : 'Preview only.');
          status.textContent = join('Fixture', item.label, risk, data.id || data.port || data.hub,
            outcome, 'No request sent.');
        }
        if (item.confirmation === 'required' || reply?.error === 'confirm_required') {
          review(item, data, reply, finish);
        } else finish();
      });
      if (!label && item.confirmation === 'required') add(b, 'span', risk, 'ws-danger');
      function enable(blocked) {
        const why = commands.reason(id, access) || blocked;
        b.disabled = !!why;
        b.title = why || '';
        b.setAttribute('aria-description', why || '');
      }
      enable(reason);
      return enable;
    }

    function field(parent, label, type, value) {
      const wrap = add(parent, 'label', label);
      const el = add(wrap, type === 'select' ? 'select' : 'input');
      if (type === 'select') {
        for (const name of ['default', 'none', 'gpio', 'ws2812']) add(el, 'option', name);
      } else el.type = type;
      if (type === 'checkbox') el.checked = value;
      else el.value = value;
      return el;
    }

    function board(parent, node) {
      const box = add(parent, 'div', null, 'sn-board');
      const h = node.health || {};
      const title = line(box);
      add(title, 'h3', node.name || node.id);
      add(title, 'span', join(node.id, node.board, node.port, node.via && 'via ' + node.via), 'ws-data');
      add(title, 'span', join(node.link_state || 'Unknown', h.run_state,
        node.role === 'air' ? 'Wireless' : ''), 'ws-secondary');
      if (node.id === role.id) {
        add(title, 'span', role.text, role.status === 'confirmed' ? 'ws-secondary' : 'ws-warning');
      }
      if (h.plan_version != null && h.plan_state && h.plan_state !== 'none') {
        const plan = h.plan_state.replace('rejected:', 'rejected · ');
        add(title, 'span', 'Plan ' + h.plan_version + ' ' + plan,
          plan.startsWith('rejected') ? 'ws-warning' : 'ws-secondary');
      }
      const report = add(box, 'dl', null, 'sn-counts');
      report.setAttribute('aria-label', 'Reported counts');
      counts(h).forEach((value, i) => {
        const pair = add(report, 'div');
        add(pair, 'dt', metrics[i]);
        add(pair, 'dd', value ?? 'Unknown', value == null ? 'ws-warning' : 'ws-data');
      });
      if (h.last_note) line(box, h.last_note, 'ws-secondary');
      const edit = line(box, '', 'sn-edit');
      const name = field(edit, 'Name', 'text', node.name);
      name.maxLength = 16;
      const ble = field(edit, 'Bluetooth LE', 'checkbox', node.ble_enabled);
      const light = field(edit, 'Light', 'select', node.led?.kind || 'default');
      const gpio = field(edit, 'GPIO', 'number', node.led?.gpio ?? '');
      gpio.min = 0;
      gpio.max = 48;
      const low = field(edit, 'Active low', 'checkbox', node.led?.active_low);
      const buttons = line(box);
      const id = node.id;
      const offline = node.link_state !== 'ready' && 'Wait for the board to be ready.';
      function setting() {
        if (!gpio.disabled && !gpio.reportValidity()) return null;
        return { id, kind: light.value, gpio: gpio.disabled ? '' : gpio.value,
          active_low: !low.disabled && low.checked };
      }
      action(buttons, 'save', () => {
        const led = setting();
        return led && { ...led, name: name.value, ble: ble.checked };
      });
      if (node.saved) action(buttons, 'remove', { id });
      action(buttons, 'identify', { id }, offline);
      const enable = action(buttons, 'light', setting);
      light.onchange = () => {
        const pin = ['gpio', 'ws2812'].includes(light.value);
        gpio.disabled = low.disabled = !pin;
        gpio.title = low.title = pin ? '' : 'Select gpio or ws2812 to use a pin.';
        gpio.required = pin;
        enable?.(offline || (light.value === 'default' && 'Choose a light setting.'));
      };
      light.onchange();
      action(buttons, 'stop', { id }, offline);
      action(buttons, 'restart', { id }, offline);
    }

    function boards(panel, state) {
      const side = add(panel, 'div');
      const usb = section(side, 'USB links');
      const unavailable = !state.available && 'USB links unavailable.';
      line(usb, 'An active scan sends probe requests.', 'ws-warning');
      for (const link of state.links) {
        const row = line(usb, join(link.port, link.state), 'sn-link');
        action(row, 'close', { port: link.port }, unavailable);
      }
      for (const port of state.candidates.filter(p => !p.linked)) {
        const row = line(usb, port.port, 'sn-link');
        action(row, 'open', { port: port.port }, port.in_use ? 'Port in use.' : unavailable,
          port.in_use ? 'In use' : null);
      }
      if (unavailable) line(usb, unavailable, 'ws-warning');
      else if (!usb.querySelector('.sn-link')) line(usb, 'Connect a scanner board by USB.');
      const log = section(side, 'Recent board activity');
      const events = fixture.events;
      if (events?.dropped) line(log, events.dropped + ' earlier events unavailable.', 'ws-warning');
      if (!events?.rows.length) line(log, 'Waiting for board activity.');
      for (const event of events?.rows || []) {
        line(log, join(event.id, event.kind, event.detail), 'ws-data');
      }
      const groups = add(panel, 'div');
      for (const saved of [true, false]) {
        const group = section(groups, saved ? 'Saved boards' : 'Found boards');
        const nodes = state.nodes.filter(n => n.saved === saved);
        if (!nodes.length) {
          const empty = saved ? 'No boards saved.' : 'No new boards.';
          line(group, state.loaded ? empty : 'Board list unavailable. Load a scanner fixture.');
        }
        for (const node of nodes) board(group, node);
      }
    }

    function hubPanel(panel, state) {
      const radio = section(panel, 'Radio hub');
      const hub = fixture.hub;
      const blocked = role.status !== 'confirmed' && role.text;
      line(radio, join(role.id, role.text), blocked ? 'ws-warning' : '');
      line(radio, 'Scanner boards in a hub communicate by radio.', 'ws-secondary');
      const pairing = line(radio);
      action(pairing, 'pair', { hub: role.id, seconds: 60 }, blocked);
      action(pairing, 'close-pairing', { hub: role.id, seconds: 0 }, blocked);
      for (const link of state.links.filter(l => l.state === 'ready')) {
        const id = link.node_id;
        const row = line(radio, join(link.port, id));
        const reason = !hub ? role.text : id === role.id && blocked;
        if (id !== role.id) action(row, 'make', { id, port: link.port }, reason);
        action(row, 'unpair', { id }, reason);
      }
      const list = section(panel, 'Members and requests');
      line(list, 'Live records from third-party hubs and 6 GHz bridge status are unsupported. ' +
        'A foreign label or imported log cannot confirm compatibility or a live link.', 'ws-secondary');
      if (!hub) return;
      const members = hub.members.filter(m => m.id !== role.id);
      if (!members.length) line(list, 'No members or requests.');
      for (const m of members) {
        const row = line(list, join(m.id, m.state, m.foreign ? 'foreign' : '',
          m.rssi != null ? m.rssi + ' dBm' : ''));
        const request = { hub: role.id, id: m.id };
        if (m.state === 'pending') action(row, 'admit', request, blocked);
        if (m.state === 'admitted') action(row, 'check', request, blocked);
        action(row, 'forget', request, blocked);
      }
      for (const d of hub.discrepancies) {
        if (d.id !== role.id) line(list, join(d.id, d.kind.replaceAll('_', ' '), d.reason), 'ws-warning');
      }
    }

    function folderResult(path) {
      const f = fixture.folder;
      if (!path || path !== f?.path) return 'Choose a folder listed in the fixture.';
      return join(f.name, f.version, ...f.first.map(build => build.chip + ' ' + build.file),
        f.verification, f.update.why);
    }

    function firmware(panel, state) {
      const info = section(panel, 'Scanner firmware');
      const f = state.firmware;
      if (f) {
        line(info, join(f.name, f.version, 'First install'));
        for (const board of f.boards) {
          const build = f.builds.find(item => item.chip === board.chip);
          if (build) line(info, join(board.name, board.chip, build.file, build.offset,
            'SHA-256 ' + build.sha256), 'ws-data');
        }
        if (f.provenance) line(info, 'Pinned upstream source · ' + f.provenance);
        for (const note of [f.installation, f.verification, f.return_to_service, f.update_note]) {
          if (note) line(info, note, 'ws-secondary');
        }
        if (f.first_install_note) line(info, f.first_install_note, 'ws-warning');
      } else line(info, 'Firmware information unavailable.', 'ws-warning');
      for (const n of state.nodes) line(info, join(n.name, n.firmware || 'Unknown', n.firmware_status));
      action(line(info), 'flash', {});
      const check = section(panel, 'Verify local firmware');
      line(check, fixture.folder ? 'Sample folder · ' + fixture.folder.path : 'No sample folder supplied.');
      const row = line(check);
      const folder = field(row, 'Folder', 'text', '');
      action(row, 'folder', () => ({ folder: folder.value }), !fixture.folder && 'No sample folder supplied.');
    }

    page.oninput = () => {
      dismiss('');
      status.textContent = '';
    };

    function update(next) {
      if (next.documentId !== documentId || !Number.isSafeInteger(next.revision)
          || next.revision <= current.revision) return;
      dismiss('');
      current = { ...current, ...next };
      fixture = current.fixture;
      const allowed = ['operator', 'viewer'].includes(current.role) && current.status !== 'denied';
      const ready = allowed && fixture?.synthetic === true && fixture.state;
      source.textContent = ready ? 'Fixture · Offline preview' : 'Offline';
      panels.forEach(panel => panel.replaceChildren());
      const index = panes.findIndex(label => label.toLowerCase() === next.pane);
      select(index < 0 ? active ?? 0 : index, false);
      if (!allowed) {
        fixture = current.fixture = null;
        status.textContent = 'Access denied. Sign in with an authorized role.';
        return;
      }
      if (!ready || current.status === 'loading' || current.status === 'failed') {
        status.textContent = current.status === 'loading' ? 'Loading scanner fixture…'
          : current.status === 'failed' ? 'Could not load scanner data. Reload the fixture.'
            : 'Scanner data unavailable. Load a marked fixture.';
        return;
      }
      fixture = structuredClone(fixture);
      current.fixture = fixture;
      access = { documentId, revision: current.revision, role: current.role, host: current.host,
        context: 'document', capabilities: { ...current.capabilities, fixture: true } };
      if (current.status === 'stale') access.capabilities.fixture = false;
      role = hubRole(fixture.state, fixture.hub);
      status.textContent = current.status === 'stale' ? 'Stale report. Reload the fixture.'
        : 'Reported counts by board · Unknown means no measurement was reported.';
      boards(panels[0], fixture.state);
      hubPanel(panels[1], fixture.state);
      firmware(panels[2], fixture.state);
    }

    const cancel = () => dismiss('Cancelled.');
    update(context);
    doc.addEventListener('cancelConfirmation', cancel);
    doc.addEventListener('deviceChanged', cancel);
    return {
      update,
      destroy() {
        doc.removeEventListener('cancelConfirmation', cancel);
        doc.removeEventListener('deviceChanged', cancel);
        dismiss('');
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, createRegistry, hubRole, counts, mount });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCScannerNodes = api;
})(globalThis);
