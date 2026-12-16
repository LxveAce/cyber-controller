(function (root) {
  'use strict';

  const paths = {
    identify: '/api/device/identify',
    unlock: '/api/device/gate-unlock',
    options: '/api/device/firmware/options',
    choose: '/api/device/firmware',
    clear: '/api/device/firmware',
    aside: '/api/arm/remove-warning',
    dismiss: '/api/device/gate-unlock/dismiss',
  };
  const wipe = 'Wrong attempts can make the firmware wipe the board.';
  const risks = {
    identify: "Identify sends commands. At a Dead Man's Switch prompt they can count as failed " +
      'password attempts. Unlock the board first. ' + wipe,
    unlock: 'Send one password to the selected board. ' + wipe,
    choose: 'The app will interpret replies and send commands using your choice. A wrong command ' +
      "can do something else or count as a failed password at a Dead Man's Switch prompt. " +
      'Changing the serial control line can restart the board.',
    clear: 'Restore the earlier firmware choice and request DTR low. The board may restart. ' +
      'STOP ALL may skip this board. It may still be transmitting.',
    aside: 'This only removes the note. It sends nothing to the board and stops nothing.',
    dismiss: 'This only removes the note. It sends nothing, leaves the gate in place and ' +
      'cannot tell you whether the attempt counted.',
  };
  const unknown = 'Result unknown. Check the board before trying again.';
  const uncertain = 'Unlock outcome unknown. The attempt may have counted. Check the board.';
  const erase = 'The password could erase the board. No further unlock will be sent.';

  function result(action, request, reply) {
    if (reply?.port != null && reply.port !== request.port) return unknown;
    if (action === 'unlock') {
      if (reply?.gate?.erase_asked || reply?.status === 'erase-asked') return erase;
      switch (reply?.status) {
        case 'refused': return 'The board refused that password.';
        case 'no-answer': return 'The board did not answer. The attempt may have counted.';
        case 'not-sure': return 'A nearby device could have written the node reply. ' +
          'The guard remains in place. Check the board itself.';
        case 'unlocked':
          if (reply.unlocked === true && !reply.gate) return 'Unlocked. Use Identify to check the firmware.';
      }
      return uncertain;
    }
    if (action === 'identify') {
      if (reply?.gated) return 'A gate blocked identification. The probe may count as a failed attempt.';
      if (reply?.overtaken || Number.isSafeInteger(reply?.sent)) {
        const reason = reply.overtaken ? 'Another action overtook Identify.' :
          'The connection or firmware changed. The app discarded the reply.';
        return reason + (reply.sent > 0 ? ' A command was sent.' :
          reply.sent === 0 ? ' No command was sent.' : ' Delivery unknown.');
      }
      if (reply?.port !== request.port || typeof reply.identified !== 'boolean') return unknown;
      let words = 'Firmware unknown.';
      if (reply.not_sure === 'two') words = 'Firmware replies disagree. Firmware unknown.';
      else if (reply.proof_ended) words = 'The previous identification is no longer valid.';
      else if (reply.identified && reply.state === 'identified' && reply.firmware) {
        words = 'Identified as ' + reply.firmware + '.';
      } else if (reply.alive === false) words = 'No reply. Firmware unknown.';
      else if (reply.alive === true) words = 'The board responded. Firmware unknown.';
      return [words, reply.note].filter(Boolean).join(' ');
    }
    if (reply?.port !== request.port) return unknown;
    if (action === 'dismiss') return reply.dismissed === true
      ? 'Unlock note dismissed. Nothing was sent to the board.' : 'The unlock note remains.';
    if (action === 'aside') return reply.status === 'put_aside'
      ? 'Note put aside. Nothing was sent to the board.' : 'The work note remains.';
    if (reply.firmware_forced !== (action === 'choose') || typeof reply.firmware !== 'string' ||
        (action === 'choose' && reply.firmware !== request.firmware)) return unknown;
    const high = reply.firmware_forced && reply.firmware === 'flipper';
    return (reply.message || 'Firmware choice updated.') + ' DTR requested ' + (high ? 'high' : 'low') +
      '. Host adapter result unverified. Board pin state unverified.';
  }

  function mount(host, context) {
    const { documentId, get, post, emit, requestStop } = context;
    const doc = host.ownerDocument;
    const listeners = new AbortController();
    let current, device, gate, pending, review, stale, lastUnlock;
    let notes = [];
    const unanswered = new Set();
    const controls = [];

    function add(parent, tag, text, className) {
      const node = doc.createElement(tag);
      if (className) node.className = className;
      if (text) node.textContent = text;
      parent.append(node);
      return node;
    }

    const page = add(host, 'section', '', 'identity');
    page.setAttribute('aria-label', 'Device identity');
    const heading = add(page, 'h2');
    const content = add(page, 'div', '', 'identity-body');
    const evidence = add(content, 'div', '', 'identity-group');
    const actions = add(content, 'div', '', 'identity-group');
    const status = add(page, 'div', '', 'identity-result ws-warning');
    status.setAttribute('role', 'status');
    const warnings = add(page, 'div', '', 'identity-notes');
    const dialog = add(page, 'dialog');
    dialog.setAttribute('aria-label', 'Review device request');
    const top = add(dialog, 'div', '', 'identity-row');
    const stop = add(top, 'button', 'STOP ALL', 'emergency');
    const title = add(top, 'h2');
    const scope = add(dialog, 'p', '', 'ws-data');
    const consequence = add(dialog, 'p', '', 'ws-warning');
    const buttons = add(dialog, 'div', '', 'identity-row');
    const cancel = add(buttons, 'button', 'Cancel');
    const accept = add(buttons, 'button', '', 'ws-danger');

    function closeReview() {
      if (!review) return;
      const opener = review.button;
      review = null;
      dialog.close();
      scope.textContent = title.textContent = accept.textContent = consequence.textContent = '';
      opener.focus();
    }
    cancel.onclick = closeReview;
    dialog.oncancel = e => { e.preventDefault(); closeReview(); };
    stop.onclick = () => {
      closeReview();
      if (requestStop) requestStop();
      else doc.getElementById('stop-all').click();
    };
    dialog.onkeydown = e => {
      if (e.key !== 'Tab') return;
      if (e.shiftKey && doc.activeElement === stop) {
        e.preventDefault();
        accept.focus();
      } else if (!e.shiftKey && doc.activeElement === accept) {
        e.preventDefault();
        stop.focus();
      }
    };
    doc.addEventListener('cancelConfirmation', closeReview, { signal: listeners.signal });
    doc.addEventListener('deviceChanged', e => {
      if (e.detail?.documentId && e.detail.documentId !== documentId) return;
      closeReview();
      pending = null;
      status.textContent = '';
      device = gate = null;
      stale = 'Selection changed. Refresh Inventory.';
      render();
    }, { signal: listeners.signal });

    function reason(control) {
      const { action, item, requirement } = control;
      const blocked = current.registry.reason(item.id, current);
      if (blocked) return blocked;
      if (control.button.hidden) return 'Choices already loaded.';
      if (pending) return 'Wait for the current request.';
      if (stale) return stale;
      if (action !== 'dismiss' && action !== 'aside' && (device.busy || device.owner)) {
        return 'Busy · ' + (device.owner || 'Owner unknown');
      }
      return requirement?.();
    }

    function sync() {
      for (const control of controls) {
        const why = reason(control);
        control.button.disabled = !!why;
        control.button.title = why || '';
        control.button.setAttribute('aria-description', why || risks[control.action] || control.item.label);
      }
      const password = actions.querySelector('input[type=password]');
      if (password) password.disabled = !controls.some(c => c.action === 'unlock' && !c.button.disabled);
    }

    function command(parent, action, port, requirement, firmware) {
      const id = action === 'aside' ? 'inventory.aside' : 'identity.' + action;
      const item = current.registry.commands.find(entry => entry.id === id);
      if (!item) return;
      const prefix = action === 'dismiss' ? 'I checked ' + port + ' at the board. ' : '';
      const badge = item.confirmation === 'required' ? ' · ' + item.dangerClass.join(' · ') : '';
      const button = add(parent, 'button', prefix + item.label + badge, badge ? 'ws-danger' : '');
      button.type = 'button';
      const control = { action, item, button, port, requirement, firmware };
      controls.push(control);
      button.onclick = () => begin(control);
      return button;
    }

    function eventFor(control) {
      const { action, item, port, firmware } = control;
      const request = action === 'options' ? {} : { port };
      if (action === 'choose') request.firmware = firmware.value;
      if (action === 'clear') request.firmware = '';
      if (action === 'unlock') request.password = '[private]';
      return Object.freeze({ id: item.id, registryRevision: current.registry.revision,
        documentId, revision: current.revision, request: Object.freeze(request) });
    }

    function begin(control) {
      if (review || !controls.includes(control) || reason(control)) return;
      const { action, button, port, item } = control;
      const event = eventFor(control);
      if (current.registry.resolve(event, current).handler !== item.id) return;
      if (action === 'options') return execute(control, event);
      const input = actions.querySelector('input[type=password]');
      if (action === 'unlock' && !input?.value) {
        status.textContent = "Enter the board's password first.";
        input?.focus();
        return;
      }
      const password = action === 'unlock' ? input.value : undefined;
      if (input) input.value = '';
      review = { control, event, button, password };
      title.textContent = button.textContent;
      scope.textContent = [port, action === 'dismiss' ? null : device.name,
        event.request.firmware || (action === 'clear' ? device.firmware : null),
        'Revision ' + event.revision].filter(Boolean).join(' · ');
      consequence.textContent = risks[action] + (action === 'unlock' && gate.why ? ' ' + gate.why : '');
      accept.textContent = button.textContent;
      dialog.showModal();
      cancel.focus();
    }

    accept.onclick = () => {
      if (!review) return;
      const { control, event, password } = review;
      closeReview();
      if (reason(control) || event.request.firmware !== eventFor(control).request.firmware) return;
      if (current.registry.resolve(event, current).handler === event.id) execute(control, event, password);
    };

    function choices(names) {
      if (!Array.isArray(names) || !names.length ||
          !names.every(name => typeof name === 'string' && name.trim())) {
        status.textContent = 'Firmware choices unavailable. Try again.';
        return;
      }
      controls.find(c => c.action === 'options').button.hidden = true;
      const group = add(actions, 'div', '', 'identity-group');
      const label = add(group, 'label', 'Firmware', 'identity-row');
      const select = add(label, 'select');
      add(select, 'option', 'Choose a firmware').value = '';
      for (const name of names) add(select, 'option', name).value = name;
      add(group, 'p', risks.choose, 'ws-warning');
      const consent = add(group, 'label', '', 'identity-row');
      const check = add(consent, 'input');
      check.type = 'checkbox';
      consent.append('I understand these consequences.');
      command(group, 'choose', device.port, () => !select.value ? 'Choose a firmware.' :
        !check.checked ? 'Acknowledge the consequences first.' : null, select);
      select.onchange = () => { check.checked = false; closeReview(); sync(); };
      check.onchange = () => { closeReview(); sync(); };
      select.focus();
    }

    async function execute(control, event, password) {
      const { action, item, port } = control;
      pending = event;
      lastUnlock = null;
      sync();
      status.textContent = item.label + ' · ' + port + '…';
      try {
        if (action === 'options') {
          const reply = await get(paths.options);
          if (pending !== event) return;
          status.textContent = '';
          choices(reply?.firmwares);
          return;
        }
        const body = action === 'unlock' ? { port, password } : event.request;
        if (action === 'unlock') unanswered.add(port);
        const reply = await post(paths[action], body);
        if (pending !== event) return;
        finish(control, event, reply);
      } catch (error) {
        if (pending !== event) return;
        if ([401, 403].includes(error?.status)) {
          deny();
          return;
        }
        if (action === 'options') {
          status.textContent = 'Firmware choices unavailable. Try again.';
          return;
        }
        let message;
        if (error?.status === 429) message = 'Too many requests. Try again later.';
        else if (action === 'unlock') {
          if ([400, 409].includes(error?.status)) message = 'Unlock request rejected. Check the board.';
        } else if (error?.error && [400, 409].includes(error.status)) message = error.error;
        finish(control, event, error, message);
      } finally {
        if (pending === event) {
          pending = null;
          sync();
        }
      }
    }

    function finish(control, event, reply, message) {
      const { action, port, item } = control;
      const words = message || result(action, event.request, reply);
      status.textContent = port + ' · ' + item.label + ' · ' + item.dangerClass.join(' · ') + ' · ' + words;
      stale = 'Refresh the device and safety state before another request.';
      if (reply?.gate?.port === port && port === device?.port) gate = structuredClone(reply.gate);
      if (action === 'unlock') {
        lastUnlock = port;
        if (message || ['refused', 'erase-asked'].includes(reply?.status) ||
            (reply?.status === 'unlocked' && reply.unlocked === true && !reply.gate)) {
          unanswered.delete(port);
        }
        if (reply?.status === 'refused' && reply.gate?.port === port) stale = '';
        if (reply?.status === 'unlocked' && reply.unlocked === true && !reply.gate) gate = null;
        if (reply?.status === 'erase-asked') gate = { ...gate, erase_asked: true };
      }
      render();
      const request = { documentId, revision: event.revision, port };
      emit({ ...request, type: 'refreshSafety' });
      if (action !== 'dismiss' && action !== 'aside') emit({ ...request, type: 'refreshDevices' });
    }

    function showGate() {
      const { port } = device;
      add(evidence, 'strong', gate.relay ? "Node reported a Dead Man's Switch line." :
        gate.erase_asked ? 'The board is asking for confirmation to erase.' :
        gate.sure === true ? "Waiting at the Dead Man's Switch prompt." :
          "Possible Dead Man's Switch gate. The prompt is uncertain.", 'ws-warning');
      if (gate.why) add(evidence, 'p', gate.why);
      add(evidence, 'span', gate.relay ? 'Port output' : 'Board prompt', 'ws-secondary');
      add(evidence, 'samp', [gate.prompt, gate.notice].filter(Boolean).join('\n') || 'Unknown');
      const work = Array.isArray(current.safety?.app_work) &&
        current.safety.app_work.find(entry => entry?.port === port);
      if (work?.words) {
        add(evidence, 'p', work.words, 'ws-warning');
        command(evidence, 'aside', port);
      }
      if (gate.erase_asked === true) {
        add(actions, 'strong', erase, 'ws-danger');
        add(actions, 'p', gate.relay ? 'Check the board itself before reconnecting the node.' :
          'Restart the board with its reset button or unplug it and reconnect it to restore the unlock prompt.');
        return;
      }
      add(actions, 'p', wipe, 'ws-danger');
      const count = gate.attempts_left;
      const attempts = Number.isSafeInteger(count) && count >= 0
        ? count + (count === 1 ? ' attempt left' : ' attempts left') : 'Attempts left · Unknown';
      add(actions, 'p', (gate.relay ? 'Port report · ' : '') + attempts, 'ws-warning');
      if (gate.erase_asked !== false || typeof gate.sure !== 'boolean') {
        add(actions, 'p', 'Gate details unavailable. Refresh safety state.');
        return;
      }
      const label = add(actions, 'label', "Dead Man's Switch password", 'identity-group');
      const input = add(label, 'input');
      input.type = 'password';
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.setAttribute('aria-description', wipe);
      const unlock = command(actions, 'unlock', port);
      input.oninput = closeReview;
      input.onkeydown = e => {
        if (e.key === 'Enter' && !e.repeat && !e.isComposing) {
          e.preventDefault();
          unlock.click();
        }
      };
    }

    function showIdentity() {
      const { port, port_state: state, firmware, firmware_forced: chosen } = device;
      const proven = state === 'identified';
      add(evidence, 'strong', proven ? 'Connected. Identified.' : 'Connected. Not identified yet.',
        proven ? '' : 'ws-warning');
      add(evidence, 'p', 'Firmware · ' + (firmware || 'Unknown'));
      if (chosen) add(evidence, 'p', proven ? 'Chosen by you · Proven by Identify' :
        'Chosen by you, not proven. Use Identify to check.', proven ? '' : 'ws-warning');
      if (!proven) add(evidence, 'p', 'Routing rules and automatic commands wait for identification.');
      if (proven && !chosen) return;
      add(actions, 'p', risks.identify, 'ws-warning');
      const row = add(actions, 'div', '', 'identity-row');
      command(row, 'identify', port);
      command(row, chosen ? 'clear' : 'options', port);
    }

    function render() {
      controls.length = 0;
      evidence.replaceChildren();
      actions.replaceChildren();
      warnings.replaceChildren();
      heading.textContent = device ? 'Device identity · ' + device.port : 'Device identity';
      if (stale) add(evidence, 'p', stale, 'ws-warning');
      if (!device) {
        if (!stale) add(evidence, 'p', 'Select one visible device in Inventory.');
      } else if (!device.connected) add(evidence, 'p', 'Disconnected. Connect this device first.');
      else if (gate) showGate();
      else if (device.port_state === 'gated') {
        add(evidence, 'p', 'Gate details unknown. Refresh safety state before unlocking.', 'ws-warning');
      } else if (['identified', 'unknown'].includes(device.port_state)) showIdentity();
      else add(evidence, 'p', 'Connection state unknown. Scan Ports to refresh.');
      if (device?.owner || device?.busy) add(evidence, 'p', 'Busy · ' + (device.owner || 'Owner unknown'));
      for (const port of unanswered) {
        if (lastUnlock !== port || !status.textContent) {
          add(warnings, 'p', port + ' · ' + uncertain, 'ws-warning');
        }
      }
      for (const note of notes) {
        const row = add(warnings, 'div', '', 'identity-row');
        add(row, 'span', note.port + ' · ' + note.words, 'ws-warning');
        if (note.can_dismiss === true) command(row, 'dismiss', note.port);
      }
      sync();
    }

    function deny() {
      pending = device = gate = null;
      notes = [];
      unanswered.clear();
      stale = 'Access denied. Sign in again.';
      status.textContent = '';
      render();
    }

    function update(next) {
      if (listeners.signal.aborted || next.documentId !== documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= current?.revision) return;
      closeReview();
      const previous = device;
      const { role, host, capabilities, registry } = current || context;
      current = { role, host, capabilities, registry, ...next, context: 'document' };
      if (pending || role !== current.role) status.textContent = '';
      pending = null;
      if (next.denied || !['operator', 'viewer'].includes(current.role)) return deny();
      const matches = current.currentDevice && Array.isArray(current.devices)
        ? current.devices.filter(d => d?.port && (d.id ?? d.port) === current.currentDevice) : [];
      device = matches.length === 1 && !next.hidden && next.actionable !== false
        ? structuredClone(matches[0]) : null;
      const same = device && previous && device.port === previous.port &&
        device.id === previous.id && device.serial_number === previous.serial_number;
      if (!same || device.connected !== previous.connected) {
        status.textContent = '';
        gate = null;
      }
      const safety = next.safety;
      const validGates = Array.isArray(safety?.gates) &&
        safety.gates.every(g => typeof g?.port === 'string' && g.port) &&
        new Set(safety.gates.map(g => g.port)).size === safety.gates.length;
      const validNotes = Array.isArray(safety?.unlocks_not_known) &&
        safety.unlocks_not_known.every(n => typeof n?.port === 'string' && n.port &&
          typeof n.words === 'string' && n.words);
      stale = current.connected === false ? 'Offline. Reconnect to refresh.' :
        !validGates ? 'Safety state unavailable. Refresh before sending.' : '';
      if (validGates) gate = structuredClone(safety.gates.find(g => g.port === device?.port));
      if (validNotes) {
        notes = structuredClone(safety.unlocks_not_known);
        for (const note of notes) unanswered.delete(note.port);
      } else if (notes.length) stale = 'Unlock notes are stale. Refresh safety state.';
      render();
    }

    update(context);
    return {
      update,
      invoke(action, port = device?.port) {
        const control = controls.find(c => c.action === action && c.port === port);
        if (control) return begin(control);
      },
      destroy() {
        listeners.abort();
        pending = null;
        closeReview();
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount, result });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCIdentity = api;
})(globalThis);
