WorkspaceRoutes.registerExtension('scanner-nodes', 'node-stats', function mount(root, context) {
  'use strict';

  const measured = value => Number.isSafeInteger(value) && value >= 0;
  const count = value => measured(value) ? String(value) : 'Unknown';
  const age = value => measured(value) ? value + ' ms' : 'Unknown';

  function board(node) {
    const health = node.health || {};
    const survey = measured(health.last_sweep_ms) ? health : {};
    const stats = node.stats || {};
    const air = node.wireless || node.role === 'air';
    const offline = ['lost', 'unplugged', 'updating'].includes(node.link_state);

    function add(parent, tag, text, style) {
      const element = root.ownerDocument.createElement(tag);
      if (style) element.className = style;
      if (text != null) element.textContent = text;
      parent.append(element);
      return element;
    }

    const section = add(root, 'section', null, 'sn-board');
    section.setAttribute('aria-label', 'Survey and delivery for ' + node.id);
    const header = add(section, 'div', null, 'sn-line');
    add(header, 'h3', node.name || node.id);
    if (node.name) add(header, 'span', node.id, 'ws-data');
    const route = air ? ['Via ' + (stats.via || 'Unknown'), 'Hops ' + count(stats.hops),
      'Route age ' + age(stats.route_age_ms)] : ['USB'];
    route.push('Last heard ' + age(stats.age_ms));
    if (offline) route.unshift('Last interval');
    add(header, 'span', route.join(' · '), 'ws-secondary');

    const missing = new Map();
    function metrics(label, entries) {
      const list = add(section, 'dl', null, 'sn-counts');
      list.setAttribute('aria-label', label);
      for (const [name, value, reason] of entries) {
        const pair = add(list, 'div');
        add(pair, 'dt', name);
        const field = add(pair, 'dd', count(value), measured(value) ? 'ws-data' : 'ws-warning');
        if (!measured(value)) {
          field.title = reason;
          field.setAttribute('aria-description', reason);
          if (!missing.has(reason)) missing.set(reason, []);
          missing.get(reason).push(name);
        }
      }
    }

    const missingSurvey = measured(health.last_sweep_ms)
      ? 'The survey status omits this count.' : 'No survey status in this interval.';
    const suppression = 'This firmware does not report suppression separately from drops.';
    metrics('Board survey', [
      ['Sweeps', survey.sweeps, missingSurvey], ['Networks', survey.networks, missingSurvey],
      ['Devices', survey.devices, missingSurvey], ['Board drops', survey.board_dropped, missingSurvey],
      ['Suppressed', stats.board_suppressed, suppression],
    ]);

    const missingHost = node.stats ? 'This snapshot omits this host count.'
      : 'No delivery interval. Wait for a board report.';
    const delivery = [
      ['Sightings', stats.sightings, missingHost], ['Host filtered', stats.host_filtered, missingHost],
      ['Replay / old', stats.replays, missingHost], ['Lost', stats.seq_lost, missingHost],
      ['Damaged', stats.bad_lines, missingHost],
    ];
    const missingMember = 'The hub has not reported this member count.';
    if (air) {
      delivery.push(['Frames', stats.frames, missingMember], ['Retries', stats.retries, missingMember]);
    } else if (node.is_hub || measured(stats.hub_relayed) || measured(stats.hub_dropped)) {
      const missingHub = 'The hub has not reported this total.';
      delivery.push(['Relayed', stats.hub_relayed, missingHub], ['Hub drops', stats.hub_dropped, missingHub]);
    }
    metrics('Delivery', delivery);

    const details = add(section, 'details');
    const summary = add(details, 'summary', 'How counts are measured');
    summary.style.marginInline = 'var(--ws-pane-inset)';
    summary.style.minHeight = 'var(--ws-control-height)';
    summary.style.lineHeight = 'var(--ws-control-height)';
    summary.style.cursor = 'pointer';
    const explain = text => add(details, 'div', text, 'sn-line ws-secondary');
    for (const [reason, names] of missing) explain(names.join(', ') + ' · ' + reason);
    if (air) explain('Frames and retries are the latest hub totals for this board. ' +
      'Route age uses the last time the hub reported hearing it. Missing route fields are unknown.');
    explain('Host filters · Late ' + count(stats.late) + ' · Missing Bluetooth signal ' +
      count(stats.invalid_signal) + ' · Invalid time ' + count(stats.invalid_time));
    explain('Sightings include reports filtered by the host. Repeated or older sightings are held back. ' +
      'Lost counts gaps in sequence numbers. Damaged lines can also leave gaps.');
    explain('Host counts restart on reconnect. Board and hub totals come from their latest reports.');
    return { details, summary };
  }

  let current = {};
  let disclosures = new Map();
  function update(snapshot) {
    current = { ...current, ...snapshot };
    const { role, status, fixture } = current;
    const previous = disclosures;
    const focused = root.ownerDocument.activeElement;
    disclosures = new Map();
    root.replaceChildren();
    if (!['operator', 'viewer'].includes(role) || status === 'denied') {
      current.fixture = null;
      return;
    }
    if (status === 'loading' || status === 'failed') return;
    const nodes = fixture?.state?.nodes;
    if (fixture?.synthetic !== true || !Array.isArray(nodes)) {
      root.textContent = 'Load a scanner fixture to see board counts.';
      return;
    }
    if (!nodes.length) {
      root.textContent = 'No boards in this report.';
      return;
    }
    if (status === 'stale') root.textContent = 'Stale report. Reload the fixture.';
    for (const node of nodes) {
      const row = board(node);
      const prior = previous.get(node.id);
      disclosures.set(node.id, row);
      if (prior?.details.open) row.details.open = true;
      if (prior?.summary === focused) row.summary.focus();
    }
  }

  update(context);
  return {
    update,
    unmount() {
      disclosures.clear();
      root.replaceChildren();
    },
  };
});
