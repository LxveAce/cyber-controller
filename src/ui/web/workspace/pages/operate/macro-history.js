(function (root) {
  'use strict';

  const playback = new Map([['', 'play'], ['lab-only', 'lab'], ['illegal-tx', 'restricted']]);
  const states = new Map([
    ['requested', 'Requested'], ['accepted', 'Accepted'], ['started', 'Playback started'],
    ['running', 'Running'], ['stopping', 'Stopping · cancellation requested'],
    ['cancelled', 'Playback cancelled'], ['stopped', 'Playback stopped'],
    ['completed', 'Playback complete'], ['failed', 'Playback failed'],
    ['interrupted', 'Interrupted'], ['uncertain', 'Uncertain write'],
    ['sent', 'Sent'], ['confirmed', 'Confirmed'], ['unsent', 'Not sent'],
    ['unverified', 'Reply unverified'], ['mismatch', 'Reply did not match'],
  ]);
  const fields = [
    ['step', 'Step', 'integer', 44 * 2], ['command', 'Command', 'string', 240],
    ['delay', 'Delay', 'integer'], ['response', 'Expected Response', 'string', 195],
    ['result', 'Result', 'string', 195],
  ].map(([id, label, type, width]) => ({
    id, label, type, cardinality: 'one', nullable: true, unit: id === 'delay' ? 'ms' : null,
    ...(width && { width }),
  }));
  const number = n => Number.isSafeInteger(n) && n >= 0 ? n : null;
  const count = n => number(n) ?? 'Unknown';
  const join = (...parts) => parts.filter(Boolean).join(' · ');

  function outcome(run) {
    if (run.status === 'uncertain' || run.steps?.some(s => s.status === 'uncertain')) {
      return 'Uncertain write · verify the device before retrying';
    }
    if (run.done?.success === true) return 'Playback complete';
    if (run.done?.success === false && !['cancelled', 'stopped', 'interrupted'].includes(run.status)) {
      return 'Playback failed';
    }
    return states.get(run.status) || 'State unknown';
  }

  function progress(run) {
    const step = number(run.progress?.step);
    const total = number(run.progress?.total ?? run.steps?.length);
    return step !== null && total !== null && step < total ?
      'Step ' + (step + 1) + ' of ' + total : 'Step unknown';
  }

  function rows(steps) {
    return steps.map((step, index) => ({
      step: index + 1,
      command: step.masked_command || 'Masked',
      delay: number(step.delay_ms),
      response: step.masked_response || (step.expected_response === '' ? 'None' : 'Masked'),
      result: states.get(step.status) || 'Unknown',
    }));
  }

  function add(parent, tag, text, style) {
    const node = parent.ownerDocument.createElement(tag);
    if (style) node.className = style;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function choice(parent, label, items, value) {
    const select = add(add(parent, 'label', label), 'select');
    for (const [key, name] of items) add(select, 'option', name).value = key;
    if (value != null) select.value = value;
    return select;
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const page = add(host, 'section', '', 'macro-history');
    page.setAttribute('aria-label', 'Macro history');
    const notice = add(page, 'p', '', 'mh-notice');
    notice.setAttribute('role', 'status');
    const layout = add(page, 'div', '', 'mh-layout');
    const actions = new Map();
    let current = { ...context, revision: -1 }, fixture, grid, dialog, pending, destroyed = false;
    let draft, port, speed, inputs, history, detail;

    function clearGrid() {
      grid?.destroy();
      grid = null;
    }

    function showSteps() {
      clearGrid();
      detail.replaceChildren();
      const run = fixture.history.find(r => r.id === history.value);
      const source = run || draft;
      if (!source) {
        add(detail, 'p', 'No macro loaded. Choose a saved macro or load a file.');
        return;
      }
      const steps = source.steps;
      if (run) {
        const title = add(detail, 'div', '', 'mh-line mh-outcome');
        const result = outcome(run);
        add(title, 'h3', result, result === 'Playback complete' ? '' : 'ws-warning');
        add(title, 'span', progress(run), 'ws-data');
        const facts = add(detail, 'dl', '', 'mh-facts');
        for (const [field, value] of [
          ['Port', run.port], ['Speed', run.speed ? run.speed + 'x' : null],
          ['Class', run.danger ? join('TX', run.danger) : run.danger === '' ? 'WRITES' : null],
          ['Started', run.started], ['Ended', run.ended], ['Sent', count(run.sent)],
          ['Confirmed', count(run.confirmed)], ['Dropped', count(run.dropped)],
        ]) {
          const pair = add(facts, 'div');
          add(pair, 'dt', field, 'ws-secondary');
          add(pair, 'dd', value ?? 'Unknown', 'ws-data');
        }
      } else {
        add(detail, 'h3', draft.name || 'Unsaved recording');
      }
      add(detail, 'h3', 'Steps', 'mh-heading');
      if (!Array.isArray(steps) || !current.queryFixture) {
        add(detail, 'p', 'Step details unavailable. Refresh List to try again.');
        return;
      }
      const line = add(detail, 'form', '', 'mh-line');
      const filter = add(line, 'input');
      filter.setAttribute('aria-label', 'Step filter');
      filter.placeholder = 'Filter steps';
      add(line, 'button', 'Apply');
      const clear = add(line, 'button', 'Clear');
      clear.type = 'button';
      clear.onclick = () => { filter.value = ''; grid.load({ expression: '' }); };
      line.onsubmit = e => { e.preventDefault(); grid.load({ expression: filter.value }); };
      filter.onkeydown = e => { if (e.key === 'Escape') filter.value = grid.state().expression; };
      const safe = rows(steps);
      grid = root.CCGrid.mount(add(detail, 'div', '', 'mh-grid'), {
        documentId: current.documentId, revision: current.revision, density: current.density,
        label: 'Macro steps', table: 'macro-history', schemaVersion: 1, rowKey: 'step', fields,
        sort: [{ id: 'step', direction: 'asc' }],
        post: (url, query) => current.queryFixture(url, query, safe),
        emit(event) {
          if (event.type === 'filterByValue' || event.type === 'addToFilter') {
            filter.value = event.type === 'addToFilter' && filter.value ?
              '(' + filter.value + ') and ' + event.expression : event.expression;
            grid.load({ expression: filter.value });
          } else current.emit?.({ ...event, dropped: run?.dropped });
        },
      });
      add(detail, 'p', 'Private inputs are masked. A sent step alone cannot confirm a device change.', 'ws-secondary');
    }

    function close(message) {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
      notice.textContent = message;
    }

    function cancelConfirmation() {
      close('Review cancelled.');
    }

    function sync() {
      for (const [id, action] of actions) {
        const reason = current.registry.reason(id, current) || action.reason() ||
          (!current.requestStop && 'Emergency stop unavailable.') ||
          (!current.simulate && 'Simulator unavailable.') || (pending && 'Waiting for a result.');
        action.button.disabled = !!reason;
        action.button.title = reason || '';
        action.button.setAttribute('aria-description', reason || '');
      }
    }

    function command(parent, key, request, reason = () => '') {
      const id = 'macro-history.' + key;
      const item = current.registry.commands.find(c => c.id === id);
      if (!item?.roles.includes(current.role) || !item.hosts.includes(current.host)) return;
      const review = item.confirmation === 'required';
      const label = join(item.label, review && item.dangerClass.join(' + '), ...item.qualifiers);
      const button = add(parent, 'button', label, review ? 'ws-danger' : '');
      button.type = 'button';
      button.onclick = () => invoke(id);
      actions.set(id, { key, item, button, request, reason });
    }

    function resolve(action, event) {
      sync();
      if (destroyed || actions.get(event.id) !== action || action.button.disabled) return false;
      try {
        return current.registry.resolve(event, current).handler === event.id;
      } catch {
        notice.textContent = 'Review expired. Refresh List to try again.';
        return false;
      }
    }

    async function send(action, event) {
      if (!resolve(action, event)) return;
      pending = event;
      sync();
      notice.textContent = 'Waiting for a simulated result.';
      let reply;
      try {
        reply = await current.simulate(event);
      } catch {
        reply = null;
      }
      if (pending !== event) return;
      pending = null;
      sync();
      const errors = { load: 'Load Error', delete: 'Delete Error', save: 'Save Error' };
      if (!reply || reply.error || (reply.status === 'failed' && errors[action.key])) {
        if (action.key === 'load') render(null, '');
        notice.textContent = join(errors[action.key] || 'Result unknown', 'Refresh List to check the record.');
        return;
      }
      if (reply.fixture) {
        if (!Number.isSafeInteger(reply.revision) || reply.revision <= current.revision) {
          notice.textContent = 'Stale result. Refresh List to check the record.';
          return;
        }
        update({ documentId: event.documentId, revision: reply.revision, fixture: reply.fixture });
        if (notice.textContent) return;
      }
      const results = new Map([
        ['saved', 'Saved'], ['deleted', 'Macro deleted'], ['loaded', 'Macro loaded'],
        ['refreshed', 'Refreshed'], ['recording', 'Recording...'], ['recorded', 'Recording stopped'],
      ]);
      notice.textContent = results.get(reply.status) || outcome(reply);
    }

    function invoke(id) {
      const action = actions.get(id);
      if (!action || destroyed || dialog || pending) return;
      const { item, key, button } = action;
      const event = Object.freeze({ id, documentId: current.documentId, revision: current.revision,
        registryRevision: current.registry.revision, request: Object.freeze(action.request()) });
      if (!resolve(action, event)) return;
      if (item.confirmation === 'none' && key !== 'load') return send(action, event);

      const playing = playback.get(draft?.danger) === key;
      const title = playing ? 'Arm this macro?' : {
        load: 'Load Macro', delete: 'Delete Macro', save: 'Save Macro', record: 'Record Macro',
      }[key];
      dialog = add(page, 'dialog');
      dialog.setAttribute('aria-label', title);
      dialog.oncancel = e => { e.preventDefault(); cancelConfirmation(); };
      const header = add(dialog, 'div', '', 'mh-line');
      add(header, 'button', 'STOP ALL', 'emergency').onclick = () => {
        cancelConfirmation();
        current.requestStop();
      };
      add(header, 'h2', title);
      const file = key === 'load' && choice(dialog, 'Reviewed file',
        fixture.files.map(f => [f.id, f.name]));
      const scope = key === 'record' ? port.value : join(draft?.name, draft?.id);
      if (!file) add(dialog, 'p', join(button.textContent, scope, 'Revision ' + current.revision));
      if (playing) {
        add(dialog, 'p', join(port.value, speed.value + 'x', draft.steps.length + ' steps',
          event.request.inputs && 'Masked inputs · ' + event.request.inputs));
        add(dialog, 'p', item.dangerClass.includes('TX') ?
          'Transmission can disrupt devices or networks. Use only equipment you own or have permission to test.' :
          'Playback can change the selected device.');
      }
      if (key === 'delete') add(dialog, 'p', 'This removes the selected saved macro.');
      if (key === 'save') add(dialog, 'p', 'This writes the selected macro to the saved list.');
      if (key === 'record') add(dialog, 'p', 'This records commands on the selected port.');
      add(dialog, 'p', 'Simulation only. No device or file will change.', 'ws-secondary');
      const buttons = add(dialog, 'div', '', 'mh-line');
      const cancel = add(buttons, 'button', 'Cancel');
      cancel.onclick = cancelConfirmation;
      const accept = add(buttons, 'button', file ? 'Load' : button.textContent, button.className);
      const opened = dialog;
      accept.onclick = () => {
        if (dialog !== opened) return;
        close('');
        send(action, file ? Object.freeze({ ...event, request: Object.freeze({ file: file.value }) }) : event);
      };
      dialog.showModal();
      cancel.focus();
    }

    function resetPane() {
      clearGrid();
      layout.replaceChildren();
      actions.clear();
      draft = port = speed = inputs = history = detail = null;
    }

    function render(selected, runId) {
      resetPane();
      draft = Array.isArray(selected?.steps) && !selected.error ? selected : null;
      const editor = add(layout, 'section', '', 'mh-editor');
      add(editor, 'h2', 'Saved Macros', 'mh-heading');
      const list = choice(editor, 'Macro', [['', 'No macro loaded'], ...fixture.macros.map(m =>
        [m.id, join(m.name, count(m.steps?.length) + ' steps', m.secured && 'Encrypted')])],
        fixture.macros.includes(draft) ? draft.id : '');
      list.onchange = () => {
        cancelConfirmation();
        const next = fixture.macros.find(m => m.id === list.value);
        render(next, '');
        notice.textContent = next && !draft ? 'Load Error · Choose another macro.' : '';
        layout.querySelector('select').focus();
      };
      const tools = add(editor, 'div', '', 'mh-line');
      command(tools, 'load', () => ({ file: fixture.files?.[0]?.id || '' }),
        () => !fixture.files?.length && 'No reviewed files available.');
      command(tools, 'list', () => ({}));
      if (!fixture.macros.length) add(editor, 'p', 'No saved macros yet.');
      add(editor, 'h3', draft?.name || (draft ? 'Unsaved recording' : 'No macro loaded'));
      if (draft) {
        const duration = draft.steps.every(step => number(step.delay_ms) !== null) ?
          draft.steps.reduce((sum, s) => sum + s.delay_ms, 0) + ' ms' : 'Duration unknown';
        add(editor, 'p', join(draft.steps.length + ' steps', duration, draft.device_protocol || 'Protocol unknown'),
          'ws-secondary');
      }
      const files = add(editor, 'div', '', 'mh-line');
      command(files, 'save', () => ({ macro: draft?.id }), () => !draft && 'Load or record a macro first.');
      command(files, 'delete', () => ({ macro: draft?.id }),
        () => !fixture.macros.includes(draft) && 'Select a saved macro first.');

      if (current.role === 'operator') {
        add(editor, 'h3', 'Variable Substitution', 'mh-heading');
        inputs = new Map();
        for (const key of ['TARGET_MAC', 'TARGET_SSID', 'CHANNEL']) {
          const input = add(add(editor, 'label', key + ':'), 'input');
          input.type = 'password';
          input.autocomplete = 'off';
          input.oninput = () => { cancelConfirmation(); sync(); };
          inputs.set(key, input);
        }
        add(editor, 'h3', 'Playback', 'mh-heading');
        port = choice(editor, 'Port:', [['', 'Select port'], ...fixture.ports.map(p =>
          [p.port, join(p.port, p.connected !== true && 'Not Connected')])], fixture.port || '');
        speed = choice(editor, 'Speed:', [0.25, 0.5, 1, 2, 4, 10].map(n => [n, n + 'x']), 1);
        const buttons = add(editor, 'div', '', 'mh-line');
        const active = fixture.recording || fixture.history.find(r => r.id === fixture.active);
        const status = add(editor, 'p', '', 'ws-warning');
        const problem = () => {
          if (active) return 'Stop the active session first.';
          if (!port.value) return 'No Port · Select a device port first.';
          if (!fixture.ports.some(p => p.port === port.value && p.connected === true)) {
            return 'Not Connected · Choose a connected port.';
          }
          return '';
        };
        function refresh() {
          cancelConfirmation();
          status.textContent = fixture.recording ? join('Recording...', active.port, count(active.steps) + ' steps',
            count(active.dropped) + ' dropped') : active ? join('Active run', active.id, active.port, outcome(active)) :
            problem() || (draft ? 'Ready' : 'No macro loaded');
          sync();
        }
        port.onchange = speed.onchange = refresh;
        command(buttons, 'refresh', () => ({}));
        command(buttons, 'record', () => ({ port: port.value }), problem);
        command(buttons, 'stop', () => ({ target: fixture.recording ? 'recording' : active?.id }),
          () => !active && 'No recording or playback in progress.');
        const key = playback.get(draft?.danger);
        command(buttons, key || 'play', () => ({
          macro: draft?.id, port: port.value, speed: Number(speed.value),
          inputs: [...inputs].filter(([, input]) => input.value).map(([name]) => name).join(', '),
        }), () => problem() || (!draft?.steps.length && 'Load a macro with steps first.') ||
          (!key && 'Playback classification unavailable.') ||
          (draft.required?.some(name => !inputs.get(name)?.value) && 'Fill in the required inputs.'));
        refresh();
      }
      const record = add(layout, 'section', '', 'mh-record');
      add(record, 'h2', 'Playback record', 'mh-heading');
      history = choice(record, 'Show', [['', 'Current macro'], ...fixture.history.map(run =>
        [run.id, join(run.id, run.macro, outcome(run))])], runId);
      detail = add(record, 'div', '', 'mh-detail');
      history.onchange = () => { cancelConfirmation(); showSteps(); };
      showSteps();
      sync();
    }

    function update(next) {
      if (destroyed || next.documentId !== context.documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= current.revision) return;
      cancelConfirmation();
      pending = null;
      current = { ...current, ...next, context: 'document' };
      fixture = next.fixture;
      notice.textContent = '';
      if (!current.registry || current.capabilities?.fixture === false ||
          !['viewer', 'operator'].includes(current.role) ||
          !['browser', 'webview', 'qtwebengine'].includes(current.host) || fixture?.status === 'denied') {
        resetPane();
        notice.textContent = 'Access denied. Check your workspace role.';
        return;
      }
      if (fixture?.synthetic !== true || !Array.isArray(fixture.macros) || !Array.isArray(fixture.history) ||
          !Array.isArray(fixture.ports) || fixture.status && fixture.status !== 'ready') {
        resetPane();
        const reason = new Map([['loading', 'Loading macro history…'], ['failed', 'Macro history failed to load'],
          ['stale', 'Stale record']]);
        notice.textContent = join(reason.get(fixture?.status) || 'Macro history unavailable',
          fixture?.status !== 'loading' && 'Open a current synthetic session.');
        return;
      }
      current.capabilities = { fixture: true, ...current.capabilities };
      const selected = fixture.draft || fixture.macros.find(m => m.id === fixture.selected);
      render(selected, fixture.run ?? fixture.history[0]?.id ?? '');
      if (selected && !draft) notice.textContent = 'Load Error · Choose another macro.';
    }

    function invalidate() {
      cancelConfirmation();
      if (pending) {
        pending = null;
        notice.textContent = 'State unknown. Refresh List to check the record.';
      }
      if (port?.isConnected) {
        port.value = '';
        port.onchange();
      }
    }

    doc.addEventListener('cancelConfirmation', cancelConfirmation);
    doc.addEventListener('deviceChanged', invalidate);
    update(context);
    return { invoke, update, cancelConfirmation, destroy() {
      destroyed = true;
      invalidate();
      resetPane();
      doc.removeEventListener('cancelConfirmation', cancelConfirmation);
      doc.removeEventListener('deviceChanged', invalidate);
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, rows, outcome, progress });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCMacroHistory = api;
})(globalThis);
