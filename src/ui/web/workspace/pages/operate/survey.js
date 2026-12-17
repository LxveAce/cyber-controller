(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(require('../../kit/registry.js'), require('../../kit/run-bar.js'));
  } else root.CCSurvey = factory(root.CCCommandRegistry, root.CCRunBar);
})(globalThis, function (registry, runBar) {
  'use strict';

  const defaults = { country: 'US', wifi24: true, wifi5: true, ble: false };
  const warning = 'An active scan sends probe requests.';

  function createRegistry({ version, commands }) {
    return registry.createRegistry({ version, revision: 'survey-fixture', commands, disabled: {} }, {
      pages: ['survey'], contexts: ['survey'], roles: ['operator', 'viewer'],
      capabilities: ['fixture'], handlers: ['survey.preview', 'survey.start', 'survey.stop'],
    });
  }

  function options({ country, wifi24, wifi5, ble }) {
    const bands = [];
    if (wifi24) bands.push('2.4');
    if (wifi5) bands.push('5');
    return { country: country.trim().toUpperCase() || 'US', bands, ble };
  }

  function format(fields) {
    return JSON.stringify({ action: 'start', ...options(fields) });
  }

  function parse(line) {
    const input = JSON.parse(line);
    const { country, bands, ble } = input;
    if (/[\r\n]/.test(line) || input.action !== 'start' || Object.keys(input).length !== 4 ||
        typeof country !== 'string' || country.length > 2 || typeof ble !== 'boolean' ||
        !Array.isArray(bands) || !bands.every(band => ['2.4', '5'].includes(band)) ||
        new Set(bands).size !== bands.length) throw Error('Invalid survey request');
    return { country, wifi24: bands.includes('2.4'), wifi5: bands.includes('5'), ble };
  }

  function matches(record, request) {
    return record.country === request.country && record.ble === request.ble &&
      record.bands.length === request.bands.length && request.bands.every(b => record.bands.includes(b));
  }

  function preview(fixture, request) {
    if (fixture?.synthetic === true) return fixture.previews?.find(p => matches(p, request))?.plans;
  }

  function response(node, run) {
    const result = run?.nodes?.[node.id];
    const state = result?.plan_state ?? node.health?.plan_state;
    const version = result?.plan_state ? result.version : node.health?.plan_version;
    const plan = version == null || !state || state === 'none' ? 'Unknown'
      : 'Plan ' + version + ' ' + state.replace(/^rejected:/, 'rejected · ');
    return { plan, run: (result || node.health)?.run_state || 'Unknown' };
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const { documentId } = context;
    let current = { ...context, revision: -1 };
    let pending, fixture, run;
    let fields = { ...defaults };

    function add(parent, tag, text, style) {
      const el = doc.createElement(tag);
      if (text != null) el.textContent = text;
      if (style) el.className = style;
      parent.append(el);
      return el;
    }

    function button(parent, label, click) {
      const item = add(parent, 'button', label);
      item.type = 'button';
      item.onclick = click;
      return item;
    }

    function disable(control, reason) {
      control.disabled = !!reason;
      control.title = reason || '';
      if (reason) control.setAttribute('aria-description', reason);
      else control.removeAttribute('aria-description');
    }

    const page = add(host, 'section', null, 'survey');
    page.setAttribute('aria-label', 'Operate / Survey');
    const tabs = add(page, 'div', null, 'survey-row survey-tabs');
    tabs.setAttribute('role', 'tablist');
    tabs.setAttribute('aria-label', 'Survey');
    const tab = button(tabs, 'Plan', () => country.focus());
    tab.setAttribute('role', 'tab');
    tab.setAttribute('aria-selected', 'true');
    tab.id = documentId + '-plan-tab';
    const panel = add(page, 'div');
    panel.id = documentId + '-scanners-plan';
    tab.setAttribute('aria-controls', panel.id);
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', tab.id);

    const heading = add(panel, 'div', null, 'survey-row survey-head');
    add(heading, 'h2', 'Survey plan');
    const source = add(heading, 'span', '', 'ws-warning');
    const controls = add(panel, 'div', null, 'survey-row survey-controls');
    const country = add(add(controls, 'label', 'Country'), 'input');
    country.maxLength = country.size = 2;
    country.autocomplete = 'off';
    const boxes = {};
    for (const [name, label] of [['wifi24', '2.4 GHz'], ['wifi5', '5 GHz'], ['ble', 'Bluetooth LE']]) {
      const wrap = add(controls, 'label');
      boxes[name] = add(wrap, 'input');
      boxes[name].type = 'checkbox';
      add(wrap, 'span', label);
    }
    const actions = add(controls, 'div', null, 'survey-row survey-actions');
    actions.setAttribute('role', 'toolbar');
    actions.setAttribute('aria-label', 'Survey actions');
    const show = button(actions, '', showPreview);
    const start = button(actions, '', review);
    const stop = button(actions, '', stopRun);
    const command = add(panel, 'div', null, 'survey-row survey-command');
    const badge = add(command, 'strong', '', 'ws-danger');
    const literal = add(command, 'textarea');
    literal.rows = 1;
    literal.setAttribute('aria-label', 'Literal request');
    literal.spellcheck = false;
    const copy = button(command, 'Copy', async () => {
      try {
        await current.copy(literal.value);
        status.textContent = 'Request copied.';
      } catch {
        status.textContent = 'Copy failed. Select the request to copy it.';
      }
    });
    const history = add(command, 'select');
    history.setAttribute('aria-label', 'History');
    add(history, 'option', 'History').value = '';
    const submit = button(command, '', review);
    const note = add(panel, 'div', null, 'survey-row survey-note');
    add(note, 'span', warning, 'ws-warning');
    const progress = add(note, 'strong');
    const status = add(panel, 'p', '', 'survey-message');
    status.setAttribute('role', 'status');
    const columns = add(panel, 'div', null, 'survey-columns');

    function section(parent, title) {
      const box = add(parent, 'section');
      box.setAttribute('aria-label', title);
      add(box, 'h2', title, 'survey-head');
      return add(box, 'div');
    }

    const plans = section(columns, 'Preview');
    plans.setAttribute('aria-live', 'polite');
    const replies = section(columns, 'Board responses');
    const recorded = section(panel, 'Recorded results');
    const dialog = add(page, 'dialog');
    dialog.setAttribute('aria-label', 'Review survey');
    const emergency = button(dialog, 'STOP ALL', () => {
      dismiss();
      current.requestStop();
    });
    emergency.className = 'emergency';
    const title = add(dialog, 'h2', '', 'ws-danger');
    const details = add(dialog, 'div');
    const decisions = add(dialog, 'div', null, 'survey-row');
    const cancel = button(decisions, 'Cancel', dismiss);
    const accept = button(decisions, '');
    dialog.oncancel = e => { e.preventDefault(); dismiss(); };

    function dismiss() {
      if (!pending) return;
      pending.dismiss();
      pending = null;
      dialog.close();
    }

    function access() {
      return { ...current, context: 'survey', capabilities: { fixture: !!fixture && current.status !== 'stale' } };
    }

    function resolve(id) {
      return current.registry.resolve({ id, documentId, revision: current.revision,
        registryRevision: current.registry.revision,
        request: id === 'survey.stop' ? {} : { ...fields, country: options(fields).country } }, access());
    }

    function assignments() {
      return fields && preview(fixture, options(fields));
    }

    function refresh() {
      const blocked = id => current.registry.reason('survey.' + id, access());
      const invalid = !fields && 'Custom request. Correct the line or edit the form.';
      const drive = run?.session_id != null;
      const unavailable = !fixture?.state.available || typeof run?.running !== 'boolean';
      const reason = drive ? 'Stop this survey from Drive.' : unavailable ? 'Scanner runs unavailable.' : '';
      progress.textContent = drive ? 'Running in Drive' : unavailable ? 'Scanner runs unavailable.'
        : run.running ? 'Running' : 'Idle';
      const ids = Object.keys(assignments() || {});
      const ready = ids.length && ids.every(id => fixture.state.nodes.some(n =>
        n.id === id && n.saved && n.link_state === 'ready'));
      disable(show, blocked('preview') || invalid || (!fixture?.state.loaded && 'Board list unavailable.'));
      disable(start, blocked('start') || invalid || reason || (run.running && 'A run is in progress.') ||
        (!fixture.state.loaded || !ready) && 'Load a matching plan with ready boards.');
      disable(submit, start.title);
      disable(stop, blocked('stop') || reason || (!run.running && 'No run to stop.'));
      disable(copy, invalid || (!current.copy && 'Clipboard unavailable.'));
      disable(history, history.length === 1 && 'No requests yet.');
      literal.setAttribute('aria-invalid', String(!fields));
    }

    function row(parent, name, id) {
      const item = add(parent, 'div', null, 'survey-item');
      const label = add(item, 'div', null, 'survey-row');
      add(label, 'strong', name || 'Unknown');
      add(label, 'code', id, 'ws-secondary');
      return item;
    }

    function showPreview() {
      if (show.disabled) return;
      resolve('survey.preview');
      const data = assignments();
      plans.replaceChildren();
      if (!data) {
        plans.textContent = 'No recorded preview for these settings. Choose a matching fixture.';
      } else if (!Object.keys(data).length) {
        plans.textContent = 'No saved boards are ready.';
      } else {
        for (const [id, plan] of Object.entries(data)) {
          const board = fixture.state.nodes.find(n => n.id === id);
          const item = row(plans, board?.name, id);
          add(item, 'span', ['Plan ' + (plan.version ?? 'Unknown'), plan.country || 'Unknown',
            plan.ble ? 'Bluetooth LE' : 'Bluetooth LE off'].join(' · '));
          add(item, 'div', 'Channels ' + (plan.channels ? plan.channels.join(', ') || 'none' : 'Unknown'), 'ws-data');
        }
      }
    }

    function responses() {
      replies.replaceChildren();
      if (!fixture?.state.loaded) {
        replies.textContent = 'Board list unavailable.';
        return;
      }
      if (!fixture.state.nodes.length) replies.textContent = 'No boards connected.';
      for (const node of fixture.state.nodes) {
        const item = row(replies, node.name, node.id);
        const result = response(node, run);
        add(item, 'div', result.plan, /rejected|Unknown/.test(result.plan) ? 'ws-warning' : '');
        add(item, 'div', 'Run state · ' + result.run, 'ws-secondary');
      }
    }

    function recording() {
      recorded.replaceChildren();
      const record = fixture?.recording;
      if (!record) {
        recorded.textContent = fixture ? 'No recorded results.' : 'Recorded results unavailable.';
        return;
      }
      add(recorded, 'strong', record.id, 'survey-record');
      if (!record.channel_counts.length) add(recorded, 'p', 'No channel observations recorded.');
      for (const count of record.channel_counts) {
        const item = add(recorded, 'dl', null, 'survey-counts');
        for (const [label, key, suffix] of [['Receiver', 'receiver'], ['Channel', 'channel'],
          ['Observations', 'observations'], ['Duplicates', 'duplicates'], ['Dwell', 'dwell_s', ' s'],
          ['Missing', 'missing_s', ' s']]) {
          const cell = add(item, 'div');
          add(cell, 'dt', label, 'ws-secondary');
          const value = count[key];
          add(cell, 'dd', value == null ? 'Unknown' : value + (suffix || ''),
            key === 'missing_s' && value > 0 ? 'ws-warning' : '');
        }
      }
    }

    function edit(next, fromLine = false) {
      dismiss();
      fields = next;
      if (fields) {
        country.value = fields.country;
        for (const key of Object.keys(boxes)) boxes[key].checked = fields[key];
        if (!fromLine) literal.value = format(fields);
      }
      plans.textContent = 'Preview the changed settings.';
      refresh();
      status.textContent = fields ? '' : show.title;
    }

    controls.oninput = () => edit({ country: country.value, wifi24: boxes.wifi24.checked,
      wifi5: boxes.wifi5.checked, ble: boxes.ble.checked });
    literal.oninput = () => {
      let next;
      try { next = parse(literal.value); } catch { next = null; }
      edit(next, true);
    };
    history.onchange = () => {
      if (history.value) edit(parse(history.value));
      history.value = '';
    };

    function replay(request, label) {
      const reply = fixture.results?.find(r => r.request.action === request.action &&
        (request.action === 'stop' || matches(r.request, request)))?.reply;
      if (typeof reply?.running === 'boolean') run = reply;
      const result = reply?.reason || reply?.message || reply?.outcome || reply?.detail || reply?.error ||
        (reply?.ok === false ? 'Request failed.' : reply ? 'Recorded response.' : 'Result unknown.');
      status.textContent = [label, JSON.stringify(request), result, 'No request sent.'].join(' · ');
      responses();
      refresh();
    }

    function review() {
      if (pending || start.disabled) return;
      const descriptor = resolve('survey.start');
      const line = literal.value;
      const bar = runBar.create({
        documentId, revision: current.revision,
        descriptor: { ...descriptor, fields: [{ id: 'line', label: 'Request' }], consequence: warning },
        inputs: { line }, context: { objects: Object.keys(assignments()), scope: 'Synthetic fixture only' },
        adapter: {
          format: input => input.line,
          validate: draft => draft.revision === current.revision && line === literal.value &&
            !start.disabled && resolve('survey.start') === descriptor,
          submit: job => {
            add(history, 'option', 'TX · ' + job.literal).value = job.literal;
            replay(JSON.parse(job.literal), start.textContent);
          },
          cancel: dismiss,
        },
      });
      if (!bar.start()) {
        status.textContent = bar.error;
        return;
      }
      const check = bar.review;
      pending = bar;
      title.textContent = check.label + ' · ' + check.badge;
      details.replaceChildren();
      add(details, 'p', check.scope + ' · Revision ' + check.revision + ' · No request will be sent.');
      add(details, 'p', 'Boards · ' + check.objects.join(', '));
      add(details, 'code', check.literal);
      add(details, 'p', check.consequence, 'ws-warning');
      accept.textContent = title.textContent;
      accept.onclick = () => {
        if (pending !== bar) return;
        pending = null;
        dialog.close();
        if (!bar.confirm(check)) status.textContent = 'Review expired. Check the plan again.';
      };
      dialog.showModal();
      cancel.focus();
    }

    function stopRun() {
      if (stop.disabled) return;
      const descriptor = resolve('survey.stop');
      replay({ action: 'stop' }, descriptor.label);
    }

    function emergencyKey(e) {
      if (pending && e.ctrlKey && e.shiftKey && e.key === 'F12') dismiss();
    }
    doc.defaultView.addEventListener('keydown', emergencyKey, true);
    page.onkeydown = e => {
      if (e.defaultPrevented || e.isComposing || e.altKey || e.metaKey) return;
      if (pending) {
        if (e.key !== 'Tab') return;
        const first = emergency.disabled ? cancel : emergency;
        if (e.shiftKey && e.target === first) accept.focus();
        else if (!e.shiftKey && e.target === accept) first.focus();
        else return;
      } else {
        const action = !e.ctrlKey && e.key === 'F5' ? (e.shiftKey ? stop : start)
          : e.ctrlKey && !e.shiftKey && e.key === 'Enter' ? submit : null;
        if (!action || action.disabled) return;
        if (!e.repeat) action.click();
      }
      e.preventDefault();
    };

    function update(next) {
      if (!page.parentNode || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision) return;
      dismiss();
      current = { ...current, ...next };
      const { registry, role, status: state } = current;
      const commands = registry.commands.filter(c => c.page === 'survey');
      const find = id => commands.find(c => c.id === 'survey.' + id);
      const denied = state === 'denied' || registry.reason('survey.preview', {
        ...current, context: 'survey', capabilities: { fixture: true },
      });
      const message = state !== 'denied' && !current.denied && !find('preview')
        ? 'Survey is not connected in this build.'
        : denied ? 'Access denied.' : state === 'loading' ? 'Loading survey…'
        : state === 'failed' ? 'Survey unavailable. Reload the fixture.'
        : state === 'unavailable' || current.fixture?.synthetic !== true || !current.fixture.state
          ? 'Load a marked survey fixture.' : '';
      source.textContent = message || (state === 'stale' ? 'Stale fixture. Reload the survey.'
        : 'Synthetic fixture · No live commands');
      fixture = message ? null : structuredClone(current.fixture);
      current.fixture = fixture;
      run = fixture?.state.run;
      if (message || role !== 'operator') history.length = 1;
      if (message) fields = { ...defaults };
      show.textContent = find('preview')?.label || 'Preview';
      badge.textContent = find('start')?.dangerClass.join(' · ') || 'TX';
      start.textContent = [find('start')?.label || 'Start run', badge.textContent].filter(Boolean).join(' · ');
      submit.textContent = 'Run · ' + badge.textContent;
      stop.textContent = find('stop')?.label || 'Stop run';
      disable(emergency, !current.requestStop && 'Emergency handler unavailable.');
      edit(fields);
      if (show.disabled) plans.textContent = message || show.title;
      else showPreview();
      responses();
      recording();
    }

    update(context);
    return { update, destroy() {
      dismiss();
      doc.defaultView.removeEventListener('keydown', emergencyKey, true);
      page.remove();
    } };
  }

  return Object.freeze({ version: 1, createRegistry, format, parse, preview, response, mount });
});
