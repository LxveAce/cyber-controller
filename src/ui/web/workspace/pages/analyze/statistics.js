(function (root) {
  'use strict';

  const catalog = {
    pages: ['packets'], contexts: ['packets'], roles: ['operator', 'viewer'],
    capabilities: ['fixture'],
    handlers: ['statistics.view', 'statistics.compare', 'statistics.follow',
      'statistics.priority', 'statistics.export']
  };
  const groups = {
    protocol_hierarchy: 'Protocol hierarchy', length_distribution: 'Length (bytes)',
    endpoints: 'Endpoints', conversations: 'Conversations', time_buckets: 'Time (s)'
  };
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const number = n => count(n) ? n.toLocaleString('en-US') : 'Unknown';

  function exportSummary({ all, displayed, export: result }) {
    if (!result || ![all.packets, displayed.packets, result.selected, result.omitted_frames]
      .every(count)) return 'Count unavailable. Reload the fixture.';
    const { selected, omitted_frames, omitted_fields } = result;
    if (selected !== displayed.packets || selected + omitted_frames !== all.packets) {
      return 'Count mismatch. Refresh the selection before previewing again.';
    }
    return number(selected) + ' selected · ' + number(omitted_frames) + ' frames omitted · ' +
      number(omitted_fields) + ' fields omitted';
  }

  function priorityOrder(rules, first) {
    const order = [...rules].sort((a, b) => Number(b.name === first) - Number(a.name === first));
    const match = order.find(rule => !rule.diagnostic && rule.matches === true);
    return { order, match };
  }

  function add(parent, tag, text, className) {
    const node = parent.ownerDocument.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function choice(parent, label, options, change) {
    const control = add(add(parent, 'label', label), 'select');
    for (const [value, text] of options) add(control, 'option', text).value = value;
    control.onchange = change;
    return control;
  }

  function chart(parent, scope, stats, resolve) {
    const title = scope === 'all' ? 'All packets' : 'Displayed packets';
    const figure = add(parent, 'figure');
    figure.setAttribute('aria-label', title);
    const caption = add(figure, 'figcaption');
    add(caption, 'strong', title);
    add(caption, 'span', number(stats.packets) + ' packets · ' + number(stats.bytes) + ' bytes', 'ws-data');
    if (!stats.packets) {
      add(figure, 'p', stats.packets !== 0 ? 'Totals unavailable. Reload the fixture.' :
        scope === 'all' ? 'No packets. Open another capture.' : 'No matches. Change the display filter.');
      return;
    }
    const available = Object.entries(groups).filter(([name]) => stats[name]);
    const controls = add(figure, 'div', null, 'stat-controls');
    const group = choice(controls, 'Group by', available, draw);
    if (scope === 'displayed' && stats.length_distribution) group.value = 'length_distribution';
    const measure = choice(controls, 'Measure', [['packets', 'Packets'], ['bytes', 'Bytes']], draw);
    const plot = add(figure, 'div', null, 'stat-plot');
    function draw() {
      const key = group.value;
      const field = measure.value;
      resolve('compare', { scope, group: key, measure: field });
      plot.replaceChildren();
      const rows = Object.entries(stats[key] || {});
      if (key === 'time_buckets' && stats.unknown_time) rows.push(['Unknown time', stats.unknown_time]);
      if (stats.overflow?.[key]) rows.push(['Group limit reached', stats.overflow[key]]);
      if (!rows.length) add(plot, 'p', 'No groups available for this selection.');
      for (const [name, totals] of rows) {
        const amount = key === 'conversations' && totals.forward ?
          totals.forward[field] + totals.reverse[field] : totals[field];
        const row = add(plot, 'div', null, 'stat-bin ws-data');
        add(row, 'span', name);
        if (count(amount) && count(stats[field]) && stats[field] > 0) {
          const bar = add(row, 'meter');
          bar.setAttribute('aria-label', name + ' ' + field);
          bar.max = Math.max(stats[field], amount);
          bar.value = amount;
          bar.setAttribute('aria-valuenow', amount);
        } else add(row, 'span');
        add(row, 'span', number(amount), 'ws-number');
      }
    }
    draw();
  }

  function stream(parent, streams, resolve) {
    if (!streams?.length) {
      add(parent, 'p', 'No stream available. Select a conversation.');
      return;
    }
    const controls = add(parent, 'div', null, 'stat-controls');
    const direction = choice(controls, 'Direction', streams.map((s, i) => [i, s.label]), draw);
    const trace = add(parent, 'div', null, 'stat-trace');
    trace.setAttribute('aria-live', 'polite');
    function draw() {
      const index = direction.selectedIndex;
      resolve('follow', { direction: index });
      const view = streams[index];
      trace.replaceChildren();
      if (view.limited) add(trace, 'p', 'Buffer limit reached. Stream incomplete.', 'ws-warning');
      const ranges = [...(view.ranges || []), ...(view.duplicates || [])];
      if (ranges.length) add(trace, 'p', 'Byte offsets exclude the end position.', 'ws-secondary ws-status');
      const kinds = { data: 'Data', gap: 'Gap', conflict: 'Conflict', duplicate: 'Duplicate' };
      for (const part of ranges) {
        const { kind, start, end, frames } = part;
        const row = add(trace, 'div', null, 'stat-part ws-data');
        const tone = kind === 'gap' ? 'ws-warning' : kind === 'conflict' ? 'ws-danger' : '';
        add(row, 'strong', kinds[kind] ?? 'Unknown', tone);
        add(row, 'span', '[' + start + ', ' + end + ') · ' + number(end - start) + ' bytes');
        add(row, 'span', frames?.length ? 'Frames ' + frames.join(', ') : 'No frame', 'ws-secondary');
      }
      for (const [i, datagram] of (view.datagrams || []).entries()) {
        add(trace, 'p', 'Datagram ' + (i + 1) + ' · ' + number(datagram.bytes) +
          ' bytes · Frames ' + datagram.frames.join(', '), 'ws-data');
      }
      if (!ranges.length && !view.datagrams?.length) {
        add(trace, 'p', 'No recorded bytes in this direction.');
      }
    }
    draw();
  }

  function colours(parent, data, resolve) {
    const rules = data.rules || [];
    if (!rules.length) {
      add(parent, 'p', 'No colouring rules in this fixture.');
      return;
    }
    const controls = add(parent, 'div', null, 'stat-controls');
    const first = choice(controls, 'First rule', rules.map(rule => [rule.name, rule.name]), draw);
    const winner = add(parent, 'output');
    const list = add(parent, 'ol');
    function draw() {
      resolve('priority', { first: first.value });
      const { order, match } = priorityOrder(rules, first.value);
      winner.dataset.colour = match?.colour ?? '';
      winner.textContent = 'Frame ' + number(data.frame) + ' · ' + (match?.name ?? 'No match');
      list.replaceChildren();
      for (const rule of order) {
        const state = rule.diagnostic ? 'Disabled · ' + rule.diagnostic : rule === match ?
          'First match' : rule.matches ? 'Lower priority' : 'No match';
        const item = add(list, 'li', rule.name + ' · ' + state, rule.diagnostic ? 'ws-warning' : '');
        if (rule === match) item.dataset.colour = rule.colour;
      }
    }
    draw();
  }

  function mount(host, context) {
    const page = add(host, 'section', null, 'statistics');
    if (!host.closest('[data-workspace]')) page.dataset.workspace = '';
    page.setAttribute('aria-label', 'Packet statistics');
    const { documentId } = context;
    let current;
    let closed = false;

    function update(next) {
      if (closed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= (current?.revision ?? -1)) return;
      current = { ...current, ...next, fixture: next.fixture };
      const state = current;
      const { registry, revision, fixture } = state;
      if (state.theme) page.dataset.theme = state.theme;
      if (state.density) page.dataset.density = state.density;
      page.replaceChildren();
      const message = text => add(page, 'p', text, 'ws-warning').setAttribute('role', 'status');
      if (state.denied || fixture?.status === 'denied' || !catalog.roles.includes(state.role)) {
        return message('Access denied. Check permissions.');
      }
      if (fixture?.synthetic !== true || !state.capabilities?.fixture) {
        return message('Statistics unavailable. Load a synthetic capture.');
      }
      if (fixture.status === 'stale' || fixture.documentId !== documentId || fixture.revision !== revision) {
        return message('Stale statistics. Reload the capture.');
      }
      const reason = name => registry.reason('statistics.' + name, state);
      function resolve(name, request = {}) {
        return registry.resolve({ id: 'statistics.' + name, documentId, revision,
          registryRevision: registry.revision, request }, state);
      }
      if (reason('view')) return message(reason('view'));
      resolve('view');
      const banner = add(page, 'div', null, 'stat-banner');
      add(banner, 'strong', 'Synthetic fixture · Read only', 'ws-warning');
      if (fixture.status === 'loading') return message('Loading statistics…');
      if (fixture.status === 'failed') return message('Statistics failed. Reload the fixture.');
      if (fixture.status === 'unavailable' || !fixture.all || !fixture.displayed) {
        return message('Statistics unavailable. Reload the fixture.');
      }
      add(banner, 'span', fixture.file ?? 'Unknown file', 'ws-data');
      add(banner, 'span', number(fixture.dropped) + ' dropped', 'ws-secondary');
      add(banner, 'span', 'Display filter');
      add(banner, 'code', fixture.expression || 'All packets');

      function section(parent, name) {
        const panel = add(parent, 'section');
        const command = registry.commands.find(item => item.id === 'statistics.' + name);
        if (reason(name)) {
          add(panel, 'p', reason(name), 'ws-warning');
          return null;
        }
        add(panel, 'h2', command.label);
        return panel;
      }
      const compare = section(page, 'compare');
      if (compare) {
        const pair = add(compare, 'div', null, 'stat-pair');
        chart(pair, 'all', fixture.all, resolve);
        chart(pair, 'displayed', fixture.displayed, resolve);
      }
      const details = add(page, 'div', null, 'stat-pair');
      const follow = section(details, 'follow');
      if (follow) stream(follow, fixture.streams, resolve);
      const priority = section(details, 'priority');
      if (priority) colours(priority, fixture, resolve);
      const preview = add(page, 'div', null, 'stat-preview');
      const command = registry.commands.find(item => item.id === 'statistics.export');
      const button = add(preview, 'button', command?.label);
      const output = add(preview, 'output', reason('export') || 'Displayed packets only. No file is written.');
      button.disabled = !!reason('export');
      if (button.disabled) button.setAttribute('aria-description', output.textContent);
      button.onclick = () => {
        resolve('export');
        output.textContent = exportSummary(fixture) + ' · No file written.';
      };
    }

    update(context);
    return { update, destroy() {
      closed = true;
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, catalog, exportSummary, priorityOrder });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCStatistics = api;
})(globalThis);
