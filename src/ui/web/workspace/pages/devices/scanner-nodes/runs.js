WorkspaceRoutes.registerExtension('scanner-nodes', 'runs', function mount(root, context) {
  'use strict';

  const doc = root.ownerDocument;
  const command = 'scanners.runStatus';
  const view = add(root, 'div');
  Object.assign(view.style, {
    color: 'var(--ws-text)', background: 'var(--ws-canvas)',
    fontSize: 'var(--ws-control-size)', overflowWrap: 'anywhere',
  });
  const standalone = !root.closest?.('[data-workspace]');
  if (standalone) view.setAttribute('data-workspace', '');
  const head = add(view, 'div', '', 'sn-head');
  const tabs = add(head, 'div');
  tabs.setAttribute('role', 'tablist');
  tabs.setAttribute('aria-label', 'Scanner activity');
  const source = add(head, 'span', '', 'ws-secondary');
  const panes = ['Plan preview', 'Runs'].map((label, index) => {
    const tab = add(tabs, 'button', label);
    tab.type = 'button';
    tab.id = context.documentId + '-scanner-activity-' + index;
    tab.setAttribute('role', 'tab');
    const panel = add(view, 'div');
    panel.id = tab.id + '-panel';
    panel.tabIndex = 0;
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', tab.id);
    tab.setAttribute('aria-controls', panel.id);
    tab.addEventListener('click', () => select(index));
    tab.addEventListener('keydown', event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const keys = { Home: 0, End: 1, ArrowLeft: 1 - index, ArrowRight: 1 - index };
      if (!Object.hasOwn(keys, event.key)) return;
      event.preventDefault();
      select(keys[event.key]);
    });
    return { tab, panel };
  });
  const [preview, runs] = panes.map(item => item.panel);
  const bar = add(runs, 'div', '', 'sn-line');
  const status = add(bar, 'strong');
  status.setAttribute('role', 'status');
  const owner = add(bar, 'span');
  const refresh = add(bar, 'button', 'Refresh status');
  refresh.type = 'button';
  refresh.addEventListener('click', readStatus);
  const warning = add(runs, 'div', '', 'sn-line ws-warning');
  add(warning, 'strong', 'TX', 'ws-danger');
  add(warning, 'span', 'An active scan sends probe requests.');
  const results = add(runs, 'div');
  let current = {};

  function add(parent, tag, text = '', style = '') {
    const el = doc.createElement(tag);
    el.className = style;
    el.textContent = text;
    parent.append(el);
    return el;
  }

  function select(index, focus = true) {
    panes.forEach(({ tab, panel }, i) => {
      tab.tabIndex = index === i ? 0 : -1;
      tab.setAttribute('aria-selected', index === i);
      panel.hidden = index !== i;
    });
    if (focus) panes[index].tab.focus();
  }

  function link(parent, label, href) {
    const anchor = add(parent, 'a', label);
    anchor.href = href;
    anchor.style.color = 'var(--ws-focus)';
    return anchor;
  }

  function showPreview(previews) {
    const line = add(preview, 'div', '', 'sn-line');
    add(line, 'strong', 'Preview only. Nothing is sent.');
    link(line, 'Edit in Survey', '/work/operate/survey');
    if (!previews?.length) {
      add(preview, 'div', 'No saved preview. Open Survey to review a plan.', 'sn-line ws-secondary');
      return;
    }
    for (const { plans, country } of previews) {
      for (const [id, plan] of Object.entries(plans || {})) {
        const row = add(preview, 'div', '', 'sn-line');
        add(row, 'span', id, 'ws-data');
        add(row, 'span', 'Plan ' + (plan.version ?? 'Unknown'));
        add(row, 'span', plan.country || country || 'Unknown');
        add(row, 'span', 'Channels · ' + (plan.channels?.join(', ') || 'Unknown'));
      }
    }
  }

  function showRun(state) {
    const run = state?.run;
    if (!run || state.available === false) {
      status.textContent = 'Run status unavailable. Check the scanner connection.';
      return;
    }
    status.textContent = run.running === true ? 'Running' : run.running === false ? 'Idle' : 'Run state unknown';
    const id = run.session_id;
    if (typeof id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(id)) {
      link(owner, 'Open recording ' + id + ' in Drive', '/work/capture/drive?run=' + id);
    } else {
      owner.textContent = id === null ? 'No recording linked' : 'Recording unknown';
    }

    const boards = Object.entries(run.nodes || {});
    if (!boards.length) {
      add(results, 'div', 'No board responses in this report.', 'sn-line ws-secondary');
      return;
    }
    const names = new Map(state.nodes?.map(node => [node.id, node.name]));
    const table = add(results, 'table');
    table.setAttribute('aria-label', 'Board responses');
    Object.assign(table.style, { minWidth: '0', width: '100%', borderCollapse: 'collapse', textAlign: 'left' });
    const header = add(add(table, 'thead'), 'tr');
    for (const label of ['Board', 'Plan', 'Response', 'Run state']) {
      add(header, 'th', label).scope = 'col';
    }
    const body = add(table, 'tbody');
    for (const [key, board] of boards) {
      const row = add(body, 'tr');
      const name = add(row, 'td');
      if (names.get(key)) add(name, 'strong', names.get(key) + ' ');
      add(name, 'span', key, 'ws-data ws-secondary');
      add(row, 'td', board?.version ?? 'Unknown', 'ws-data');
      const plan = board?.plan_state;
      const rejected = typeof plan === 'string' && plan.startsWith('rejected:');
      const response = rejected ? plan.replace(/^rejected:/, 'Rejected · ') :
        plan === 'accepted' ? 'Accepted' : plan === 'sent' ? 'Sent' : 'Unknown';
      add(row, 'td', response, rejected ? 'ws-warning' : '').style.whiteSpace = 'normal';
      const activity = add(row, 'td', board?.run_state || 'Unknown');
      activity.style.whiteSpace = 'normal';
      activity.style.width = 'auto';
    }
  }

  function clear() {
    owner.replaceChildren();
    results.replaceChildren();
  }

  async function readStatus() {
    if (refresh.hidden || refresh.disabled || !view.parentNode) return;
    const snapshot = current;
    clear();
    status.textContent = 'Loading run status…';
    refresh.disabled = true;
    try {
      const state = await snapshot.invoke(command, {});
      if (current === snapshot) showRun(state);
    } catch {
      if (current === snapshot) {
        clear();
        status.textContent = 'Run status unavailable. Try refreshing again.';
      }
    } finally {
      if (current === snapshot) refresh.disabled = false;
    }
  }

  function update(snapshot) {
    current = { ...current, ...snapshot };
    if (standalone) {
      view.setAttribute('data-theme', root.closest?.('[data-theme]')?.dataset.theme || 'dark');
    }
    const { role, status: phase, fixture } = current;
    preview.replaceChildren();
    clear();
    source.textContent = '';
    refresh.hidden = true;
    refresh.disabled = false;
    if (!['operator', 'viewer'].includes(role) || phase === 'denied') {
      current.fixture = null;
      preview.textContent = status.textContent = 'Access denied.';
      return;
    }
    if (phase === 'loading' || phase === 'failed' || phase === 'stale') {
      preview.textContent = status.textContent = phase === 'loading' ? 'Loading scanner report…' :
        phase === 'stale' ? 'Stale report. Reload the page.' : 'Scanner report failed. Reload the page.';
      return;
    }
    const sample = fixture?.synthetic === true;
    showPreview(sample ? fixture.previews : null);
    if (sample) {
      source.textContent = 'Offline preview';
      showRun(fixture.state);
    } else {
      refresh.hidden = !!fixture || !!current.synthetic || current.connected !== true;
      const reason = current.registry?.reason(command, current);
      refresh.disabled = Boolean(reason);
      status.textContent = refresh.hidden ? 'Scanner report unavailable.' :
        reason || 'Refresh to read the latest run status.';
    }
  }

  select(1, false);
  update(context);
  return {
    update,
    unmount() {
      current = null;
      root.replaceChildren();
    },
  };
});
