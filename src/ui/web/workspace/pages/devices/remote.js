(function (root) {
  'use strict';

  function binding(registry, entry) {
    const risk = entry.dangerClass ?? (entry.danger ? 'TX' : null);
    const classes = Array.isArray(risk) ? risk : [risk];
    if (typeof entry.command !== 'string' || !entry.command.trim() || /[\r\n\0]/.test(entry.command)
        || entry.needs_arg || typeof entry.danger !== 'string') return;
    return registry.commands.find(item => item.page === 'remote' && item.handler === 'remote.send'
      && item.dangerClass.length === classes.length && item.dangerClass.every(c => classes.includes(c))
      && item.qualifiers.length === (entry.danger ? 1 : 0)
      && (!entry.danger || item.qualifiers[0] === entry.danger));
  }

  function receipt(reply, request) {
    const unknown = 'Delivery unknown. Check the device before trying again.';
    if (!reply || reply.status === 'unknown' || reply.disposition === 'delivery_uncertain'
        || reply.port !== undefined && reply.port !== request.port
        || reply.command !== undefined && reply.command !== request.command) return unknown;
    if (reply.status === 'sent' && reply.disposition === 'host_write_complete'
        && reply.port === request.port && reply.command === request.command) {
      return 'Sent. Device response unverified.' + (reply.note ? ' ' + reply.note : '');
    }
    if (reply.disposition === 'definitely_not_written' || [400, 409, 429].includes(reply.status)) {
      return 'Failed. ' + (reply.error || 'No command sent.');
    }
    return unknown;
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const { documentId } = initial;
    let current;
    let pending;
    let destroyed = false;

    function add(parent, tag, text, style) {
      const el = doc.createElement(tag);
      if (text) el.textContent = text;
      if (style) el.className = style;
      parent.append(el);
      return el;
    }

    function button(parent, label, click) {
      const el = add(parent, 'button', label);
      el.type = 'button';
      el.onclick = click;
      return el;
    }

    const page = add(host, 'section', '', 'remote');
    page.setAttribute('aria-label', 'Remote');
    const bar = add(page, 'div', '', 'remote-line');
    const message = add(page, 'p', '', 'remote-result');
    message.setAttribute('role', 'status');
    const body = add(page, 'div', '', 'remote-body');
    const dialog = add(page, 'dialog');
    dialog.setAttribute('aria-label', 'Review device command');
    const stop = button(dialog, 'STOP ALL', () => {
      cancel();
      if (current.requestStop) current.requestStop();
      else doc.getElementById('stop-all').click();
    });
    stop.className = 'ws-danger';
    const summary = add(dialog, 'h2');
    const literal = add(dialog, 'code');
    const warning = add(dialog, 'p');
    const actions = add(dialog, 'div', '', 'remote-line');
    const back = button(actions, 'Cancel', cancel);
    const accept = button(actions, 'Send command');
    dialog.oncancel = event => { event.preventDefault(); cancel(); };
    dialog.onkeydown = event => {
      if (event.key !== 'Tab') return;
      if (event.shiftKey && doc.activeElement === stop || !event.shiftKey && doc.activeElement === accept) {
        event.preventDefault();
        (event.shiftKey ? accept : stop).focus();
      }
    };

    function dismiss() {
      if (dialog.open) dialog.close();
      accept.onclick = null;
      accept.textContent = 'Send command';
      summary.textContent = literal.textContent = warning.textContent = '';
    }

    function cancel() {
      if (!pending) return;
      const { opener, sending } = pending;
      pending = null;
      dismiss();
      message.textContent = sending ? 'Delivery unknown. Check the device before trying again.' : 'Cancelled.';
      opener.focus();
    }

    function denied() {
      cancel();
      current.denied = true;
      current.remotes = null;
      bar.replaceChildren();
      body.replaceChildren();
      message.textContent = 'Access denied. Check your permissions and reopen Remote.';
    }

    function resolve(id, request) {
      const { registry, revision } = current;
      return registry.resolve({ id, documentId, revision, registryRevision: registry.revision, request }, current);
    }

    function authorizeView() {
      const selected = current.refs?.device;
      const path = '/work/devices/remote' + (selected === undefined ? '' : '?device=' + encodeURIComponent(selected));
      const route = current.router.resolve(path);
      if (route.slug !== 'remote' || route.refs.device !== selected) throw Error('Device unavailable.');
      resolve('remote.view', {});
    }

    function link(parent, label, path, id, device) {
      if (current.connected !== true || current.registry.reason(id, current)) return;
      let destination;
      try {
        resolve(id, id === 'remote.terminal' ? { device } : {});
        destination = current.router.resolve(path);
      } catch {
        return;
      }
      if (device !== undefined && (!device || destination.refs?.device !== device)) return;
      if (path === '/remote' && (!destination.external || destination.href !== path)) return;
      const anchor = add(parent, 'a', label);
      anchor.setAttribute('href', destination.href);
    }

    function review(job, challenge) {
      job.sending = false;
      summary.textContent = job.description + ' · Revision ' + current.revision;
      literal.textContent = job.request.command;
      warning.textContent = challenge
        ? [challenge.danger, challenge.label].filter(Boolean).join(' · ')
        : 'This sends the command to the selected device. It can change device state or disrupt nearby networks.';
      accept.textContent = 'Send command · ' + job.risk;
      accept.onclick = () => {
        if (pending !== job || !dialog.open) return;
        dismiss();
        send(job, Boolean(challenge));
      };
      dialog.showModal();
      back.focus();
    }

    async function send(job, confirm) {
      try {
        authorizeView();
        resolve(job.id, job.request);
      } catch {
        return denied();
      }
      job.sending = true;
      message.textContent = job.description + ' · Sending…';
      let reply;
      try {
        reply = await current.post('/api/command', { ...job.request, confirm });
      } catch (error) {
        reply = error;
      }
      if (pending !== job) return;
      if (reply?.needs_confirm === true && !confirm && typeof reply.label === 'string'
          && reply.label.trim() && reply.disposition === 'definitely_not_written'
          && reply.danger && reply.danger === job.danger) {
        message.textContent = 'The server needs confirmation.';
        return review(job, reply);
      }
      if ([401, 403].includes(reply?.status) && !reply.needs_confirm) return denied();
      pending = null;
      if (reply?.needs_confirm && reply.disposition === 'definitely_not_written') {
        message.textContent = 'Failed. Confirmation changed. Refresh the device before trying again.';
        return;
      }
      message.textContent = job.description + ' · ' + receipt(reply, job.request);
    }

    function leaf(parent, board, entry) {
      const snapshot = current;
      const action = binding(current.registry, entry);
      const risk = action ? [...action.dangerClass, ...action.qualifiers].join(' · ') : entry.danger;
      const el = button(parent, '', () => {
        if (destroyed || pending || current !== snapshot || !page.contains(el) || reason) return;
        const request = Object.freeze({ port: board.port, command: entry.command });
        try {
          resolve(action.id, request);
        } catch {
          return denied();
        }
        pending = { id: action.id, opener: el, request, risk, danger: entry.danger,
          description: [board.name, board.port, entry.label, risk].join(' · ') };
        if (action.confirmation === 'required') review(pending);
        else send(pending, false);
      });
      add(el, 'span', entry.label);
      if (action) add(el, 'span', action.dangerClass.join(' + '),
        action.confirmation === 'required' ? 'ws-danger' : 'ws-secondary');
      if (entry.danger) add(el, 'span', entry.danger, 'remote-badge ws-danger');
      const reason = entry.needs_arg ? 'needs arg · Use the terminal.'
        : current.connected !== true ? 'Offline'
        : board.connected !== true ? 'Preview only'
        : !action || typeof current.post !== 'function' ? 'Command unavailable.'
        : current.registry.reason(action.id, current);
      if (reason) {
        el.disabled = true;
        add(el, 'span', reason, 'ws-secondary');
      } else {
        el.title = entry.command;
      }
    }

    function deviceView(parent, board) {
      const tree = board.tree;
      if (!tree?.root?.length) {
        add(parent, 'p', 'No reconstructed on-screen menu for this firmware. Use the terminal or Remote quick commands.');
        return;
      }
      const head = add(parent, 'div', '', 'remote-line');
      add(head, 'span', 'SKIN', 'ws-caption');
      add(head, 'h3', tree.title);
      add(head, 'span', 'Reconstructed firmware menu. Actions send real commands.', 'ws-secondary');
      const crumb = add(parent, 'p', '', 'remote-crumb');
      const list = add(parent, 'div', '', 'remote-menu');
      const path = [];
      function render() {
        crumb.textContent = ['Main Menu', ...path.map(node => node.label)].join(' › ');
        list.replaceChildren();
        if (path.length) button(list, 'Back', () => {
          const previous = path.pop();
          render();
          list.children[previous.index + (path.length ? 1 : 0)].focus();
        });
        const items = path.length ? path.at(-1).children : tree.root;
        items.forEach((item, index) => {
          if (!item.children?.length) return leaf(list, board, item);
          button(list, item.label + ' ›', () => {
            path.push({ ...item, index });
            render();
            list.firstChild.focus();
          });
        });
      }
      render();
    }

    function renderBoard(board, selected) {
      const section = add(body, 'article');
      const head = add(section, 'div', '', 'remote-line remote-head');
      add(head, 'h2', board.name || 'Unknown');
      add(head, 'code', (board.firmware || 'Unknown') + ' · ' + board.port);
      const online = board.connected === true && current.connected === true;
      add(head, 'span', online ? 'connected' : current.connected !== true ? 'Offline · preview only'
        : board.connected === false ? 'disconnected · preview only' : 'Unknown · preview only',
      online ? 'ws-valid' : 'ws-warning');
      if (!selected) link(head, 'Device View', '/device/' + board.port, 'remote.view', board.id);
      if (online && (selected || !board.groups?.length)) {
        link(head, 'terminal', '/terminal/' + board.port, 'remote.terminal', board.id);
      }
      if (selected) return deviceView(section, board);
      if (!board.groups?.length) add(section, 'p', 'No one-tap commands for this firmware.');
      for (const [category, commands] of board.groups || []) {
        const row = add(section, 'div', '', 'remote-group');
        add(row, 'h3', category);
        const buttons = add(row, 'div', '', 'remote-line');
        for (const entry of commands) leaf(buttons, board, entry);
      }
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision)
          || current && next.revision <= current.revision) return;
      const interrupted = pending?.sending;
      cancel();
      const previous = current;
      current = { ...current, ...next, context: 'document' };
      if (current.denied) return denied();
      try {
        authorizeView();
      } catch {
        return denied();
      }
      const selected = current.refs?.device;
      const offline = current.connected !== true;
      const freeze = offline && previous && previous.role === current.role && previous.host === current.host
        && !previous.denied && previous.registry === current.registry;
      current.remotes = structuredClone(next.remotes ?? (freeze ? previous.remotes : null));
      bar.replaceChildren();
      body.replaceChildren();
      message.textContent = interrupted ? 'Delivery unknown. Check the device before trying again.' : '';
      add(bar, 'h1', selected ? 'Device View' : 'Remote');
      link(bar, 'Remote', '/remote', 'remote.open');
      if (selected) link(bar, 'Quick commands', '/work/devices/remote', 'remote.view');
      if (offline) add(bar, 'span', 'Offline. Reconnect to refresh devices and use links.', 'ws-warning');
      if (current.role === 'viewer') add(bar, 'span', 'View only. Commands require an operator.', 'ws-warning');
      const notice = add(body, 'p', '', 'remote-warning');
      add(notice, 'strong', 'Authorized use only. ', 'ws-warning');
      notice.append('Radio transmissions can disrupt networks and devices. Use only equipment and networks you own or have explicit permission to test. Review lab-only and illegal-tx commands before sending.');
      const boards = current.remotes;
      if (!Array.isArray(boards) || boards.some(board => typeof board?.id !== 'string' || !board.id
          || typeof board.port !== 'string' || !board.port.trim())
          || new Set(boards.map(board => board.id)).size !== boards.length
          || new Set(boards.map(board => board.port)).size !== boards.length) {
        add(body, 'p', 'Device list unavailable. Reopen Remote to refresh.');
      } else if (selected) {
        const match = boards.find(board => board.id === selected);
        if (match) renderBoard(match, true);
        else add(body, 'p', 'Device unavailable. Return to quick commands.');
      } else {
        const connected = boards.filter(board => board.connected === true);
        if (!connected.length) {
          const empty = add(body, 'div', '', 'remote-line');
          add(empty, 'p', 'No connected device.');
          link(empty, 'Devices', '/devices', 'remote.devices');
        }
        connected.forEach(board => renderBoard(board, false));
      }
      if (!selected) {
        const install = add(body, 'details');
        add(install, 'summary', 'Install app');
        add(install, 'p', 'Open Remote over HTTPS. Choose Install app or Add to Home Screen in the browser menu if available. Only static files are cached. Keep the server running for sign-in, device lists, live updates and commands.');
      }
    }

    doc.addEventListener('cancelConfirmation', cancel);
    doc.addEventListener('deviceChanged', cancel);
    update(initial);
    return {
      update,
      destroy() {
        destroyed = true;
        cancel();
        doc.removeEventListener('cancelConfirmation', cancel);
        doc.removeEventListener('deviceChanged', cancel);
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount, binding, receipt });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCRemote = api;
})(globalThis);
