(function (root) {
  'use strict';

  const networks = new Map([['meshtastic', 'Meshtastic'], ['meshcore', 'MeshCore'], ['lorawan', 'LoRaWAN']]);
  const text = value => typeof value === 'string' && value.trim() ? value : null;
  const count = value => Number.isSafeInteger(value) && value >= 0;
  const epoch = value => Number.isFinite(value) && value >= 0 && value < 253402300800;
  const age = (now, time) => epoch(now) && epoch(time) && time <= now ? Math.floor(now - time) : null;
  const netId = value => text(value) && /^[a-f\d]{6}$/i.test(value) ? value.toUpperCase() : null;

  function packet(row, now) {
    if (!count(row?.seq) || !text(row.network) || !text(row.kind)) return null;
    const signal = [];
    if (Number.isFinite(row.rssi)) signal.push(row.rssi + ' dBm');
    if (Number.isFinite(row.snr)) signal.push(row.snr + ' dB SNR');
    return {
      'packet.seq': row.seq,
      'packet.network': networks.get(row.network) ?? null,
      'packet.kind': row.kind,
      'packet.source': text(row.name) || text(row.node_id) || netId(row.decoded?.net_id),
      'packet.mhz': count(row.freq_hz) && row.freq_hz > 0 ? row.freq_hz / 1e6 : null,
      'packet.signal': signal.join(' · ') || null,
      'packet.age': age(now, row.time_utc),
    };
  }

  function operator(row, now) {
    const id = netId(row?.net_id);
    if (!id) return null;
    return {
      'operator.net_id': id,
      'operator.name': text(row.operator),
      'operator.match': typeof row.exact === 'boolean' ? (row.exact ? 'Exact' : 'Estimate') : null,
      'operator.count': count(row.count) ? row.count : null,
      'operator.rssi': Number.isFinite(row.rssi_best) ? row.rssi_best : null,
      'operator.age': age(now, row.last_seen),
    };
  }

  function fields(prefix, columns) {
    return columns.map(([name, label, type = 'string', unit = null]) => ({
      id: prefix + '.' + name, label, type, unit, cardinality: 'one',
      ...(name === 'signal' ? { width: 225 } : {}),
      nullable: !['seq', 'kind', 'net_id'].includes(name), hidden: name === 'seq',
    }));
  }

  const tables = {
    packets: {
      label: 'Packets', title: 'Packet table', empty: 'No packets heard yet.',
      rowKey: 'packet.seq', read: packet, sort: [{ id: 'packet.seq', direction: 'desc' }],
      fields: fields('packet', [
        ['network', 'Network'], ['kind', 'Kind'], ['source', 'Source'], ['mhz', 'MHz', 'number'],
        ['signal', 'Signal'], ['age', 'Age', 'number', 's'], ['seq', 'Sequence', 'number'],
      ]),
    },
    operators: {
      label: 'Operators', title: 'Operator table', empty: 'No LoRaWAN operators heard yet.',
      rowKey: 'operator.net_id', read: operator, sort: [{ id: 'operator.age', direction: 'asc' }],
      fields: fields('operator', [
        ['net_id', 'LoRaWAN NetID'], ['name', 'Operator'], ['match', 'Match'],
        ['count', 'Count', 'number'], ['rssi', 'Best RSSI', 'number', 'dBm'], ['age', 'Age', 'number', 's'],
      ]),
    },
  };

  function readPage(name, page, now) {
    if (!Array.isArray(page?.rows) || page.rows.length > 500 || !count(page.next_cursor)) {
      throw Error('Invalid LoRa page');
    }
    const { rowKey, read } = tables[name];
    const rows = new Map();
    let malformed = 0, repeated = 0;
    for (const item of page.rows) {
      const row = read(item, now);
      if (!row) malformed++;
      else if (rows.has(row[rowKey])) repeated++;
      else rows.set(row[rowKey], row);
    }
    return { rows: [...rows.values()], malformed, repeated, dropped: count(page.dropped) ? page.dropped : null };
  }

  function listening(state) {
    if (state?.available !== true) return 'LoRa unavailable';
    const mode = state.running === true ? (state.session_id != null ? 'Drive listening' : 'Listening') :
      state.running === false ? 'Off' : 'Unknown';
    return [mode, text(state.radio_id), state.waiting_for_fix === true && 'Waiting for position',
      text(state.reason)].filter(Boolean).join(' · ');
  }

  function mount(host, context) {
    const { documentId } = context;
    const doc = host.ownerDocument;
    let current, active, grid, filter, generation = 0, destroyed = false;

    function add(parent, tag, role, cls) {
      const node = doc.createElement(tag);
      if (role) node.setAttribute('role', role);
      if (cls) node.className = cls;
      parent.append(node);
      return node;
    }

    const page = add(host, 'section', null, 'lora-packets');
    page.setAttribute('aria-label', 'Scan / LoRa packets');
    const heading = add(page, 'div', null, 'lp-heading');
    const tabs = add(heading, 'div', 'tablist');
    tabs.setAttribute('aria-label', 'LoRa reports');
    const status = add(heading, 'span', 'status');
    const badge = add(heading, 'strong', null, 'ws-warning');
    const notice = add(page, 'div', 'status', 'lp-notice ws-warning');
    const panels = Object.entries(tables).map(([name, table]) => {
      const id = 'lora.' + name;
      const tab = add(tabs, 'button', 'tab');
      const pane = add(page, 'section', 'tabpanel');
      const subtab = 'lora-' + name;
      pane.id = documentId + '-' + subtab;
      tab.id = pane.id + '-tab';
      tab.type = 'button';
      tab.setAttribute('aria-controls', pane.id);
      pane.setAttribute('aria-labelledby', tab.id);
      tab.onclick = () => invoke(id);
      return { id, name, table, tab, pane, subtab };
    });

    tabs.onkeydown = event => {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const other = panels.find(p => p !== active);
      const target = { ArrowLeft: other, ArrowRight: other, Home: panels[0], End: panels[1] }[event.key];
      if (!target || target.tab.disabled) return;
      event.preventDefault();
      target.tab.focus();
      invoke(target.id);
    };

    function clear() {
      generation++;
      grid?.destroy();
      filter?.destroy();
      grid = filter = null;
      active?.pane.replaceChildren();
      notice.textContent = status.textContent = '';
    }

    function deny() {
      clear();
      status.textContent = 'Access denied. Check your permissions.';
      for (const { tab } of panels) tab.disabled = true;
    }

    function showTable(panel, result, ticket) {
      const { pane, table, id } = panel;
      const { revision, density, fixture } = current;
      const { rows, dropped, repeated, malformed } = result;
      notice.textContent = [
        !rows.length && (malformed ? 'No usable records.' : table.empty),
        dropped === null ? 'Omitted updates unknown.' : dropped && dropped + (dropped === 1 ? ' update omitted.' : ' updates omitted.'),
        malformed && malformed + (malformed === 1 ? ' malformed record skipped.' : ' malformed records skipped.'),
        repeated && repeated + (repeated === 1 ? ' duplicate skipped.' : ' duplicates skipped.'),
      ].filter(Boolean).join(' ');

      const bar = add(pane, 'div');
      const list = add(pane, 'div', null, 'lp-table');
      const output = add(pane, 'div', 'status', 'lp-notice');
      const schema = { fields: table.fields, schemaVersion: 1 };
      const post = async (path, request) => {
        try {
          const reply = await fixture.post(path, request, rows);
          return ticket === generation ? reply : { status: 'stale' };
        } catch (error) {
          if ([401, 403].includes(error.status)) return { status: 'denied' };
          throw error;
        }
      };

      function onGrid(event) {
        if (ticket !== generation) return;
        if (event.status === 'denied') return deny();
        if (event.type === 'filterByValue' || event.type === 'addToFilter') {
          filter[event.type](event.id, event.value);
          return;
        }
        if (event.type === 'copy' || event.type === 'export') {
          output.textContent = 'Preview only. No clipboard or file changes.';
          return;
        }
        current.emit?.({ ...event, dropped, table: id });
      }

      let firstPage;
      filter = root.CCFilter.mount(bar, {
        documentId, revision, tableRef: id, schema, csrf: () => '',
        sort: table.sort.map(({ id, direction }) => ({ field: id, direction })),
        async fetch(path, options) {
          const input = JSON.parse(options.body);
          const sort = grid?.state().sort ?? table.sort;
          const reply = await post(path, { documentId, revision, table: id, schemaVersion: 1,
            expression: input.expression, requestRevision: input.revision, cursor: 0, sort, limit: input.limit });
          const code = { denied: 403, stale: 409, failed: 500 }[reply.status];
          if (code || reply.revision !== revision || reply.requestRevision !== input.revision) {
            return { ok: false, status: code || 409 };
          }
          return { ok: true, json: () => ({ diagnostic: null, ...reply, revision: input.revision, sort }) };
        },
        emit(event) {
          if (ticket !== generation) return;
          if (event.status === 'denied') return deny();
          if (event.status !== 'valid' || event.type === 'restore') return;
          firstPage = event.result;
          if (grid) return grid.load({ expression: event.applied });
          grid = root.CCGrid.mount(list, {
            ...schema, documentId, revision, density, table: id, rowKey: table.rowKey,
            sort: table.sort, label: table.title, emit: onGrid,
            post(path, request) {
              // The filter already fetched the first window for this expression.
              const reply = firstPage;
              firstPage = null;
              if (!reply || reply.sort !== request.sort) return post(path, request);
              return { ...reply, revision, requestRevision: request.requestRevision };
            },
          });
        },
      });
      return filter.ready.then(() => ticket === generation && grid?.ready);
    }

    function unavailable() {
      if (current.denied || !['operator', 'viewer'].includes(current.role)) return 'Access denied. Check your permissions.';
      if (current.stale || current.connected === false) return 'Stale data. Reconnect to refresh.';
      if (current.fixture?.synthetic !== true) return 'Unavailable. Load a synthetic LoRa recording.';
      if (!current.registry) return 'Registry unavailable.';
      return '';
    }

    async function open(panel) {
      clear();
      active = panel;
      const ticket = generation;
      const { fixture, registry } = current;
      for (const item of panels) {
        item.pane.hidden = item !== panel;
        item.tab.tabIndex = item === panel ? 0 : -1;
        item.tab.setAttribute('aria-selected', String(item === panel));
      }
      const reason = unavailable() || registry.reason(panel.id, current);
      if (reason) {
        status.textContent = reason;
        return;
      }
      try {
        const event = { id: panel.id, request: {}, documentId, revision: current.revision,
          registryRevision: registry.revision };
        const command = registry.resolve(event, current);
        if (command.handler !== panel.id || command.page !== 'lora-packets' ||
            command.dangerClass[0] !== 'READ') return deny();
      } catch {
        return deny();
      }
      status.textContent = 'Loading ' + panel.table.label + '…';
      try {
        const state = await fixture.get('/api/lora/state');
        if (ticket !== generation) return;
        status.textContent = listening(state);
        if (state?.available !== true) {
          notice.textContent = text(state?.message) || 'Check the recording and reopen this tab.';
          return;
        }
        const data = await fixture.get('/api/lora/' + panel.name + '?cursor=0&limit=500');
        if (ticket !== generation) return;
        await showTable(panel, readPage(panel.name, data, fixture.now), ticket);
      } catch (error) {
        if (ticket !== generation) return;
        if ([401, 403].includes(error.status)) return deny();
        clear();
        status.textContent = 'Could not read the recording. Select the tab to retry.';
      }
    }

    function invoke(id) {
      const panel = panels.find(item => item.id === id);
      if (destroyed || !panel || panel.tab.disabled) return;
      const result = open(panel);
      current.emit?.({ type: 'subtabChanged', documentId, revision: current.revision, subtab: panel.subtab });
      return result;
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current?.revision) return;
      current = { ...current, ...next, context: 'document' };
      badge.textContent = current.fixture?.synthetic === true ? 'Synthetic recording · Preview only' : '';
      const reason = unavailable();
      for (const { id, tab, table } of panels) {
        tab.textContent = current.registry?.commands.find(item => item.id === id)?.label ?? table.label;
        tab.title = reason || current.registry.reason(id, current) || '';
        tab.disabled = !!tab.title;
      }
      const panel = panels.find(item => item.subtab === next.subtab) || active || panels[0];
      return open(panel);
    }

    const ready = update(context);
    return { ready, update, invoke, destroy() {
      destroyed = true;
      clear();
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, tables, readPage, listening });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCLoraPackets = api;
})(globalThis);
