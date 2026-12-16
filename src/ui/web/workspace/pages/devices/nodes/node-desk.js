(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory(require('../nodes.js'));
  else root.WorkspaceRoutes.registerExtension('nodes', 'node-desk', factory(root.CCNodes).mount);
})(globalThis, function (nodes) {
  'use strict';

  const relayPath = '/api/device/relayed-firmware';
  const risk = { pair: 'ADMIN,WRITES', pairAgain: 'ADMIN,WRITES', status: 'TX', parser: 'WRITES' };

  function evidence(node) {
    const attached = node.attached === true;
    const stale = node.stale === true || (attached && node.connected === false);
    const authenticated = node.simulated === true ? 'No (simulated)' : stale ? 'Unknown (stale)'
      : node.attached === false ? 'No' : !attached || node.connected !== true ? 'Unknown'
      : node.verified === true ? 'Yes' : node.verified === false ? 'No' : 'Unknown';
    return 'Node ' + node.node_id + ' · Stored: Yes · Attached: ' +
      (attached ? 'Yes' : node.attached === false ? 'No' : 'Unknown') + ' · Authenticated: ' + authenticated;
  }

  function choices(data) {
    if (!Array.isArray(data?.relays) || !Array.isArray(data.parsers) ||
        data.parsers.some(name => typeof name !== 'string' || !name || ['generic', 'lxvenode'].includes(name))) {
      throw Error('Invalid parser list');
    }
    const relays = new Map();
    for (const row of data.relays) {
      if (!row || typeof row.port !== 'string' || !row.port || relays.has(row.port) ||
          !Number.isSafeInteger(row.generation) || typeof row.simulated !== 'boolean' ||
          typeof row.relayed_firmware !== 'string') throw Error('Invalid relay');
      relays.set(row.port, { ...row, relayed_firmware: row.simulated ? '' : row.relayed_firmware });
    }
    return { relays, parsers: data.parsers };
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const { documentId } = initial;
    let context, snapshot, pending;
    let epoch = 0;
    let writing = false;
    let destroyed = false;

    function add(parent, tag, words, style) {
      const el = doc.createElement(tag);
      el.textContent = words || '';
      if (style) el.className = style;
      parent.append(el);
      return el;
    }

    const toolbar = add(host, 'div', '', 'nodes-bar');
    const refresh = add(toolbar, 'button', 'Refresh links');
    refresh.type = 'button';
    const notice = add(toolbar, 'span', '', 'ws-warning');
    notice.setAttribute('role', 'status');
    const pane = add(host, 'section', '', 'nodes');
    pane.hidden = true;
    pane.setAttribute('aria-label', 'Pairing and gateway status');
    const bar = parent => add(parent, 'div', '', 'nodes-bar');
    const buttons = new Map();
    function action(parent, id) {
      const button = add(parent, 'button');
      button.type = 'button';
      button.onclick = () => invoke(id);
      buttons.set(id, button);
    }
    function field(parent, label, tag) {
      const control = add(add(parent, 'label', label), tag);
      control.setAttribute('aria-label', label);
      return control;
    }

    const pairing = bar(pane);
    add(pairing, 'h3', 'Pair with a local adapter');
    const id = field(pairing, 'New node ID', 'input');
    id.inputMode = 'numeric';
    id.placeholder = '0–65535';
    const label = field(pairing, 'New label (optional)', 'input');
    label.maxLength = 64;
    action(pairing, 'pair');
    const links = bar(pane);
    const stored = field(links, 'Stored node', 'select');
    const facts = add(links, 'h3');
    facts.setAttribute('role', 'status');
    action(links, 'pairAgain');
    action(links, 'status');
    const gateways = add(pane, 'div', '', 'nodes-line ws-secondary');
    const far = bar(pane);
    add(far, 'h3', 'Far board');
    const port = field(far, 'Relay', 'select');
    const parser = field(far, 'Parser', 'select');
    action(far, 'parser');
    const detail = add(pane, 'div', '', 'nodes-line');
    const dialog = add(pane, 'dialog');
    dialog.setAttribute('aria-label', 'Review link change');
    const header = bar(dialog);
    const stop = add(header, 'button', 'STOP ALL', 'emergency');
    const title = add(header, 'h2');
    const consequence = add(dialog, 'div', '', 'nodes-line');
    const literal = add(dialog, 'code', '', 'nodes-line');
    const footer = bar(dialog);
    const cancel = add(footer, 'button', 'Cancel');
    cancel.autofocus = true;
    const accept = add(footer, 'button');

    function dismiss() {
      if (!pending) return;
      const opener = buttons.get(pending.action);
      pending = null;
      dialog.close();
      title.textContent = consequence.textContent = literal.textContent = accept.textContent = '';
      opener.focus();
    }

    function reset() {
      epoch++;
      dismiss();
      snapshot = undefined;
      writing = false;
      stored.replaceChildren();
      pane.hidden = true;
      port.replaceChildren();
      parser.replaceChildren();
      facts.textContent = gateways.textContent = detail.textContent = notice.textContent = '';
    }

    async function load() {
      reset();
      const ticket = epoch;
      refresh.disabled = true;
      if (context.denied || context.registry.reason('nodes.refresh', context)) {
        notice.textContent = 'Access denied.';
        return;
      }
      if (context.connected === false) {
        notice.textContent = 'Reconnect to refresh links.';
        return;
      }
      notice.textContent = 'Loading links…';
      try {
        const data = await context.get('/api/nodes-status');
        if (ticket !== epoch) return;
        const status = nodes.readStatus(data);
        if (!status.unlocked) {
          notice.textContent = 'Vault locked. Unlock and refresh links.';
          return;
        }
        let catalog;
        try {
          catalog = choices(await context.get(relayPath));
        } catch (error) {
          if ([401, 403].includes(error.status)) throw error;
        }
        if (ticket !== epoch) return;
        const rows = new Map();
        add(stored, 'option', status.nodes.size ? 'Choose node' : 'No stored nodes').value = '';
        for (const node of data.rows) {
          const simulated = node.simulated === true || catalog?.relays.get(node.port)?.simulated;
          rows.set(node.node_id, { ...node, simulated });
          const name = node.node_id + ' · ' + (node.label || 'Unlabelled') + (simulated ? ' · Simulated' : '');
          add(stored, 'option', name).value = String(node.node_id);
        }
        const available = data.gateways.filter(g => !g.simulated && !catalog?.relays.get(g.port)?.simulated)
          .map(g => status.gateways.get(g.port)).filter(Boolean);
        gateways.textContent = 'Connected gateways · ' + (available.join(', ') || 'None');
        add(port, 'option', 'Choose relay').value = '';
        add(parser, 'option', 'Plain text (clear)').value = '';
        if (catalog) {
          for (const relay of catalog.relays.values()) {
            const option = add(port, 'option', relay.port + (relay.simulated ? ' · Simulated' : '') +
              (relay.connected === true ? ' · Connected' : ' · Offline'));
            option.value = relay.port;
            option.disabled = relay.connected !== true;
          }
          for (const name of catalog.parsers) add(parser, 'option', name).value = name;
        }
        snapshot = { ...status, catalog, rows };
        notice.textContent = '';
        render();
      } catch (error) {
        if (ticket !== epoch) return;
        notice.textContent = [401, 403].includes(error.status) ? 'Access denied.' : 'Link status unavailable. Refresh links.';
      } finally {
        if (ticket === epoch) refresh.disabled = false;
      }
    }

    function selection() {
      return stored.value === '' ? undefined : snapshot.rows.get(Number(stored.value));
    }

    function draft(action) {
      const key = 'nodes.' + action;
      const reason = context.registry.reason(key, context);
      if (reason) return reason;
      const item = context.registry.commands.find(c => c.id === key);
      if (item.page !== 'nodes' || item.handler !== key || item.confirmation !== 'required' ||
          item.dangerClass.join() !== risk[action]) return 'Command changed. Reload the workspace.';
      if (!snapshot) return 'Refresh node status.';
      if (context.localOnly === false || context.madeHere === false) return 'Use this computer.';
      if (writing) return 'Wait for the current request.';
      if (action === 'parser') {
        const relay = snapshot.catalog?.relays.get(port.value);
        if (!relay || relay.connected !== true) return 'Choose a connected relay.';
        if (parser.value && !snapshot.catalog.parsers.includes(parser.value)) return 'Choose a parser.';
        if (relay.relayed_firmware === parser.value) return 'Choose a different parser or clear the choice.';
        return { port: relay.port, firmware: parser.value, generation: relay.generation,
          previous: relay.relayed_firmware };
      }
      if (action === 'pair') {
        const input = nodes.draft('provision', snapshot, null, '', {
          id: id.value.trim(), role: 'host', label: label.value,
        });
        if (typeof input === 'string') return input;
        return { node_id: input.node_id, label: input.label, rotate: false };
      }
      const node = selection();
      if (!node) return 'Choose a stored node.';
      if (node.simulated === true) return 'Simulated link. No board access.';
      if (action === 'pairAgain') return node.role === 'host' ?
        { node_id: node.node_id, label: '', rotate: true } : 'Select a stored host.';
      if (node.attached !== true || node.connected !== true || node.stale === true) return 'Attach a live link.';
      return { node_id: node.node_id };
    }

    function render() {
      pane.hidden = !snapshot;
      if (!snapshot) return;
      const { catalog } = snapshot;
      const relay = catalog?.relays.get(port.value);
      const node = selection();
      facts.textContent = node ? evidence(node) : 'Select a node to check contact.';
      const preview = relay?.simulated;
      detail.className = 'nodes-line ' + (preview || !catalog ? 'ws-warning' : 'ws-secondary');
      detail.textContent = !catalog ? 'Relay status unavailable. Refresh to try again.'
        : !catalog.relays.size ? 'No relays registered. Connect a relay in Inventory and refresh.'
        : !relay ? 'Choose a relay. A reported name never selects a parser.'
        : (preview ? 'Simulated link · No board authority · ' : '') +
          'Reported firmware: ' + (relay.reported || 'Unknown') +
          ' · Selected parser: ' + (relay.relayed_firmware || 'Plain text');
      refresh.disabled = writing;
      stored.disabled = writing || !snapshot.rows.size;
      id.disabled = label.disabled = writing || !!context.registry.reason('nodes.pair', context);
      port.disabled = writing || !catalog?.relays.size;
      parser.disabled = writing || !relay || !!context.registry.reason('nodes.parser', context);
      for (const [key, button] of buttons) {
        const item = context.registry.commands.find(c => c.id === 'nodes.' + key);
        button.hidden = !item;
        if (!item) continue;
        const words = key === 'parser' && preview ? 'Preview parser' : item.label;
        button.textContent = words + ' · ' + item.dangerClass.join(' + ');
        const request = draft(key);
        button.disabled = typeof request === 'string';
        button.title = button.disabled ? request : '';
        button.setAttribute('aria-description', button.title);
      }
    }

    const effects = {
      pair: 'Pair a new host through the local adapter. Wireless contact still needs verification.',
      pairAgain: 'Replace this host’s pairing. Success retires the old link. Attach again to verify contact.',
      status: 'Send one status request through the attached gateway. Refresh to check for an authenticated reply.',
      parser: 'Change how this device reads the far board. The parser also affects command warnings.',
    };

    function invoke(action) {
      if (destroyed || pending || writing) return;
      const request = draft(action);
      if (typeof request === 'string') {
        notice.textContent = request;
        return;
      }
      const event = Object.freeze({ documentId, revision: context.revision, id: 'nodes.' + action,
        registryRevision: context.registry.revision, request: Object.freeze(request) });
      const item = context.registry.resolve(event, context);
      const preview = action === 'parser' && snapshot.catalog.relays.get(request.port).simulated;
      pending = { action, event, preview };
      title.textContent = buttons.get(action).textContent;
      consequence.textContent = preview ? 'Simulated link. Preview only. No board authority.' : effects[action];
      literal.textContent = 'Revision ' + context.revision + ' · ' + JSON.stringify(request);
      accept.textContent = preview ? 'Preview parser' : item.label;
      dialog.showModal();
      cancel.focus();
    }

    async function submit() {
      if (!pending) return;
      const { action, event, preview } = pending;
      const { request } = event;
      dismiss();
      if (JSON.stringify(draft(action)) !== JSON.stringify(request)) return;
      const item = context.registry.resolve(event, context);
      if (preview) {
        snapshot.catalog.relays.get(request.port).relayed_firmware = request.firmware;
        notice.textContent = 'Preview only. Refresh clears simulated choices.';
        return render();
      }
      const ticket = epoch;
      const subject = item.label + ' · ' + item.dangerClass.join(' + ');
      writing = true;
      notice.textContent = subject + ' · Requested…';
      render();
      let result = 'Result unknown. Refresh before trying again.';
      try {
        const path = action === 'parser' ? relayPath : action === 'status' ? '/api/nodes/status' : '/api/nodes/pair';
        const reply = await context.post(path, request);
        if (ticket !== epoch) return;
        if (action === 'parser') {
          if (reply?.port === request.port && reply.relayed_firmware === request.firmware) {
            result = request.firmware ? 'Parser selected.' : 'Parser cleared.';
          }
        } else if (reply?.status === 'ok') {
          result = action === 'status' ? 'Requested. Refresh to check contact.' : 'Paired. Verify wireless contact separately.';
          if (action === 'pair') id.value = label.value = '';
        }
      } catch (error) {
        if (ticket !== epoch) return;
        if ([401, 403].includes(error.status)) result = 'Access denied. Verify access at the gate.';
        else if ([400, 409, 429].includes(error.status)) result = action.startsWith('pair')
          ? 'Pairing failed. Check the local adapter and node ID.' : 'Request refused. Check the link.';
      }
      await load();
      if (epoch === ticket + 1 && snapshot) notice.textContent = subject + ' · ' + result;
    }

    stop.onclick = () => {
      dismiss();
      if (initial.requestStop) initial.requestStop();
      else doc.getElementById('stop-all').click();
    };
    cancel.onclick = dismiss;
    accept.onclick = submit;
    dialog.oncancel = event => { event.preventDefault(); dismiss(); };
    dialog.onkeydown = event => {
      if (event.key !== 'Tab') return;
      if (event.shiftKey && doc.activeElement === stop || !event.shiftKey && doc.activeElement === accept) {
        event.preventDefault();
        (event.shiftKey ? accept : stop).focus();
      }
    };
    for (const control of [id, label, stored, port, parser]) {
      control.oninput = () => {
        dismiss();
        notice.textContent = '';
        if (control === port) parser.value = snapshot?.catalog?.relays.get(port.value)?.relayed_firmware || '';
        render();
      };
    }
    doc.addEventListener('cancelConfirmation', dismiss);
    doc.addEventListener('deviceChanged', dismiss);
    refresh.onclick = load;
    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          context && next.revision <= context.revision) return;
      id.value = label.value = '';
      context = { ...context, ...next, context: 'document' };
      return load();
    }
    update(initial);
    return {
      update,
      unmount() {
        destroyed = true;
        reset();
        doc.removeEventListener('cancelConfirmation', dismiss);
        doc.removeEventListener('deviceChanged', dismiss);
        toolbar.remove();
        pane.remove();
      },
    };
  }

  return Object.freeze({ mount, evidence, choices });
});
