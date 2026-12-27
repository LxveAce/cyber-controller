(function (root) {
  'use strict';

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const { documentId } = initial;
    let current;
    let destroyed = false;

    function add(parent, tag, text, style) {
      const el = doc.createElement(tag);
      if (text) el.textContent = text;
      if (style) el.className = style;
      parent.append(el);
      return el;
    }

    const page = add(host, 'section', '', 'remote');
    page.setAttribute('aria-label', 'Remote');
    const bar = add(page, 'div', '', 'remote-line');
    const message = add(page, 'p', '', 'remote-result');
    message.setAttribute('role', 'status');
    const body = add(page, 'div', '', 'remote-body');
    function denied() {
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
        resolve(id, {});
        destination = current.router.resolve(path);
      } catch {
        return;
      }
      if (device !== undefined && (!device || destination.refs?.device !== device)) return;
      const anchor = add(parent, 'a', label);
      anchor.setAttribute('href', destination.href);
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
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision)
          || current && next.revision <= current.revision) return;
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
      message.textContent = '';
      add(bar, 'h1', selected ? 'Device View' : 'Remote');
      if (selected) link(bar, 'All devices', '/work/devices/remote', 'remote.view');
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
        else add(body, 'p', 'Device unavailable. Return to All devices.');
      } else {
        const connected = boards.filter(board => board.connected === true);
        if (!connected.length) {
          const empty = add(body, 'div', '', 'remote-line');
          add(empty, 'p', 'No connected device.');
        }
        connected.forEach(board => renderBoard(board, false));
      }
      if (!selected) {
        const install = add(body, 'details');
        add(install, 'summary', 'Install app');
        add(install, 'p', 'Open Remote over HTTPS. Choose Install app or Add to Home Screen in the browser menu if available. Only static files are cached. Keep the server running for sign-in, device lists, live updates and commands.');
      }
    }

    update(initial);
    return {
      update,
      destroy() {
        destroyed = true;
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCRemote = api;
})(globalThis);
