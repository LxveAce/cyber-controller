(function (root) {
  'use strict';

  const catalog = {
    pages: ['recovery'], contexts: ['recovery'], roles: ['operator', 'viewer'],
    capabilities: ['fixture', 'madeHere', 'picker'],
    handlers: [
      'view', 'browse', 'tools', 'check', 'install', 'copy', 'exclusion', 'enable',
      'catalog', 'more', 'own', 'listFile', 'refresh', 'add', 'removeList', 'download',
      'recover', 'stop', 'export', 'removeCapture', 'jobs', 'cancel', 'forget'
    ].map(name => 'recovery.' + name)
  };
  const formats = { capture: ['pcapng', 'pcap', 'cap', 'hc22000'], wordlist: ['txt', 'lst', 'dic'] };
  const samples = [
    ['01', 'Handshake', 'Recovered (key withheld)'],
    ['02', 'PMKID', 'No match'],
    ['03', 'Handshake', 'State unknown']
  ];

  const accept = kind => formats[kind].map(ext => '.' + ext).join(',');
  const offline = typeof module === 'object' && module.exports ? require('./offline.js') : null;

  function preview({ name, size }, kind) {
    const dot = name.lastIndexOf('.');
    const format = name.slice(dot + 1).toLowerCase();
    if (!(offline || root.CCOffline).validFileName(name, accept(kind))) {
      return { error: 'Unsupported ' + kind + '. Choose ' + formats[kind].join(', ') + '.' };
    }
    if (!Number.isSafeInteger(size) || size <= 0) return { error: 'Choose a nonempty file.' };
    return { format, bytes: size };
  }

  function add(parent, tag, text, className) {
    const node = parent.ownerDocument.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    parent.append(node);
    return node;
  }

  function panel(parent, title) {
    const section = add(parent, 'section');
    add(section, 'h2', title);
    return add(section, 'div', '', 'rc-body');
  }

  function row(parent) {
    return add(parent, 'div', '', 'rc-row');
  }

  function select(parent, label, choices) {
    const field = add(parent, 'label', label, 'rc-field');
    const control = add(field, 'select');
    control.setAttribute('aria-label', label);
    choices.forEach(text => add(control, 'option', text));
    return control;
  }

  function render(page, state, signal) {
    const { registry, documentId, revision } = state;
    const reason = key => registry.reason('recovery.' + key, state);
    const resolve = id => {
      if (signal.aborted || registry.reason(id, state)) return false;
      return registry.resolve({ id, documentId, revision,
        registryRevision: registry.revision, request: {} }, state);
    };
    if (!registry || !resolve('recovery.view')) {
      page.textContent = state.capabilities.fixture === true ? 'Access denied.' :
        'Recovery unavailable. Open a synthetic fixture.';
      return;
    }
    const banner = add(page, 'div', '', 'rc-banner');
    add(banner, 'strong', 'Synthetic fixture', 'ws-warning');
    add(banner, 'span', 'Only file type and size appear here. No contents are read or uploaded.');
    if (state.role === 'viewer') {
      add(page, 'p', 'Read-only preview. Local files and recovery controls require an operator.');
      const records = panel(page, 'Captured Handshakes');
      for (const sample of samples) add(records, 'p', 'Sample ' + sample.join(' · '));
      return;
    }

    function button(parent, key, activate, unavailable) {
      const id = 'recovery.' + key;
      const command = registry.commands.find(item => item.id === id);
      const button = add(parent, 'button', command?.label || 'Unavailable');
      button.type = 'button';
      button.dataset.command = id;
      if (command?.confirmation === 'required') {
        add(button, 'span', [...command.dangerClass, ...command.qualifiers].join(' · '), 'ws-danger');
      }
      const blocked = reason(key) || unavailable;
      if (blocked) {
        button.disabled = true;
        button.title = blocked;
        button.setAttribute('aria-description', blocked);
      } else {
        button.onclick = () => {
          if (button.getAttribute('aria-disabled') === 'true') return;
          const descriptor = resolve(id);
          if (descriptor) activate(descriptor, button);
        };
      }
      return button;
    }

    const columns = add(page, 'div', '', 'rc-columns');
    const left = add(columns, 'div');
    const right = add(columns, 'div');
    const files = panel(left, 'Capture & Wordlist');
    const captureLine = row(files);
    const captureText = add(captureLine, 'span', 'Choose a local capture', 'ws-data');
    let localCapture;
    picker(captureLine, 'capture', 'browse', captureText, result => {
      saved.selectedIndex = 0;
      captureStatus.textContent = 'No saved capture selected.';
      localCapture = result;
      resetConsent();
    });
    add(files, 'p', reason('browse') || 'Capture (.pcapng / .pcap / .cap / .hc22000)', 'ws-secondary');
    const list = select(files, 'Wordlist', ['Sample list 01', 'Sample list 02']);
    const bssid = select(files, 'BSSID (aircrack, optional)', ['Unspecified', 'Sample network 01']);
    const listActions = row(files);
    const ownButton = button(listActions, 'own', () => toggle(own, [ownButton], listFile));
    const catalogButton = button(listActions, 'catalog', toggleCatalog);
    button(listActions, 'refresh', () => {
      listStatus.textContent = 'Sample list refreshed. Your selection is unchanged.';
    });
    button(listActions, 'removeList', (command, opener) => {
      const effect = list.selectedIndex === 2 ? 'This local file is outside the installed list.' :
        'Removing an installed list deletes its copy from this computer.';
      review(command, opener, 'Remove installed wordlist', list.value + ' · ' + effect,
        'Preview removal', () => { listStatus.textContent = 'Preview finished. No wordlist was removed.'; });
    });
    const listStatus = status(files, 'Wordlists · Two synthetic lists available.');
    const own = add(files, 'div', '', 'rc-extra');
    own.hidden = true;
    add(own, 'h3', 'Bring your own wordlist (BYO)');
    const listLine = row(own);
    const listPath = add(listLine, 'span', 'Wordlist path hidden', 'ws-data');
    let pendingList;
    const listFile = picker(listLine, 'wordlist', 'listFile', listPath, result => {
      pendingList = result;
      resetConsent();
    });
    const addList = button(listLine, 'add', () => {
      if (!pendingList) {
        listStatus.textContent = 'Choose a valid wordlist first.';
        return;
      }
      const local = list.options[2] || add(list, 'option');
      local.textContent = 'Private preview · ' + describe(pendingList);
      list.selectedIndex = 2;
      pendingList = null;
      listPath.textContent = 'Wordlist path hidden';
      listStatus.textContent = 'Preview selected. No wordlist was installed.';
      resetConsent();
    });
    listPath.tabIndex = 0;
    listPath.onkeydown = event => {
      if (event.key === 'Enter') addList.click();
    };
    const moreButton = button(own, 'more', toggleCatalog);
    const catalogPane = add(files, 'div', '', 'rc-extra');
    catalogPane.hidden = true;
    add(catalogPane, 'h3', 'Wordlist catalog');
    add(catalogPane, 'p', 'Sample list 03 · Downloads unavailable in this fixture.');
    button(catalogPane, 'download', null, 'Downloads unavailable in this fixture.');

    function toggleCatalog() {
      toggle(catalogPane, [catalogButton, moreButton]);
    }

    function toggle(pane, buttons, focus) {
      pane.hidden = !pane.hidden;
      for (const button of buttons) button.setAttribute('aria-expanded', !pane.hidden);
      if (!pane.hidden) focus?.focus();
    }

    const engines = panel(right, 'Engine');
    const engine = select(engines, 'Crack engine', ['Built-in native cracker', 'External tool']);
    const toolLine = row(engines);
    const toolsButton = button(toolLine, 'tools', () => toggle(tools, [toolsButton]));
    for (const button of [toolsButton, ownButton, moreButton, catalogButton]) {
      button.setAttribute('aria-expanded', 'false');
    }
    button(toolLine, 'check', () => {
      engineStatus.textContent = 'Re-checked fixture · Tool unavailable. No system check ran.';
    });
    const engineStatus = status(toolLine, 'Tool unavailable', 'ws-warning');
    const tools = add(engines, 'div', '', 'rc-extra');
    tools.hidden = true;
    add(tools, 'h3', 'Local tools');
    const missing = 'System changes are unavailable in this fixture.';
    add(tools, 'p', missing);
    const toolActions = row(tools);
    button(toolActions, 'install', null, missing);
    button(toolActions, 'enable', null, missing);
    const exclusion = row(tools);
    add(exclusion, 'span', 'Exclusion · Path withheld');
    button(exclusion, 'copy', null, 'No path to copy.');
    button(exclusion, 'exclusion', null, missing);
    add(tools, 'h3', 'Tool jobs');
    const job = status(tools, 'No active job · Progress unknown');
    const jobActions = row(tools);
    button(jobActions, 'jobs', () => { job.textContent = 'Refreshed · No active job · Progress unknown'; });
    button(jobActions, 'cancel', null, 'No active job.');
    button(jobActions, 'forget', null, 'No tracked job.');
    add(tools, 'p', 'Job log · No events', 'ws-data');

    const run = panel(right, 'Run');
    add(run, 'p', 'Lab only · Dictionary recovery requires consent for each run.', 'ws-warning');
    const policy = add(run, 'label', '', 'rc-consent');
    const consent = add(policy, 'input');
    consent.type = 'checkbox';
    consent.autocomplete = 'off';
    consent.checked = false;
    policy.append('I own this network or am explicitly authorized to test it');
    const runActions = row(run);
    const recover = button(runActions, 'recover', (command, opener) => {
      const source = localCapture ? describe(localCapture) : saved.value;
      review(command, opener, 'Review recovery', [source, list.value, bssid.value, engine.value,
        'Consent applies once. This fixture checks availability only.'].join(' · '),
        'Check availability', () => { log.textContent = 'Tool unavailable. No run started.'; });
    });
    button(runActions, 'stop', null, 'No run started.');
    const runStatus = status(run);

    const records = panel(left, 'Captured Handshakes');
    const saved = select(records, 'Captured Handshakes', [
      'Choose a saved sample', ...samples.map(([id, type]) => 'Sample ' + id + ' · ' + type)
    ]);
    const captureStatus = status(records, 'No saved capture selected.');
    const recordActions = row(records);
    button(recordActions, 'export', (command, opener) => {
      review(command, opener, 'Export CSV', 'The sample export omits private identifiers and keys.',
        'Preview CSV', () => {
          log.textContent = 'Fixture CSV preview\nSample,Type,Result\n' + samples.map(s => s.join(',')).join('\n');
        });
    });
    const remove = button(recordActions, 'removeCapture', (command, opener) => {
      review(command, opener, 'Remove this capture from the local list?',
        saved.value + ' would leave the list. Its source file would remain in place.',
        'Preview removal', () => { captureStatus.textContent = 'Preview finished. No capture was removed.'; });
    });
    const output = panel(right, 'Log');
    const log = add(output, 'pre', 'No run started.', 'ws-raw');
    log.setAttribute('role', 'log');
    log.setAttribute('aria-label', 'Crack output');
    log.tabIndex = 0;

    const dialog = add(page, 'dialog');
    const stop = page.ownerDocument.getElementById('stop-all');
    dialog.oncancel = event => { event.preventDefault(); resetConsent(); };
    page.ownerDocument.addEventListener('cancelConfirmation', resetConsent, { signal });
    signal.addEventListener('abort', () => dialog.close(), { once: true });

    function review(command, opener, title, text, verb, finish) {
      dialog.replaceChildren();
      dialog.setAttribute('aria-label', title);
      const heading = row(dialog);
      add(heading, 'h2', title);
      const emergency = add(heading, 'button', 'STOP ALL', 'emergency');
      emergency.onclick = () => stop.click();
      add(dialog, 'p', [...command.dangerClass, ...command.qualifiers].join(' · '), 'ws-danger');
      add(dialog, 'p', 'Synthetic fixture · Revision ' + revision + ' · ' + text);
      const actions = row(dialog);
      const cancel = add(actions, 'button', 'Cancel');
      cancel.autofocus = true;
      cancel.onclick = resetConsent;
      const confirm = add(actions, 'button', verb);
      confirm.onclick = () => {
        if (dialog.open && resolve(command.id)) finish();
        resetConsent();
      };
      dialog.onkeydown = event => {
        if (event.key !== 'Tab') return;
        if (event.target === (event.shiftKey ? emergency : confirm)) {
          event.preventDefault();
          (event.shiftKey ? confirm : emergency).focus();
        }
      };
      opener.focus();
      dialog.showModal();
      cancel.focus();
    }

    function status(parent, text, tone = 'ws-secondary') {
      const node = add(parent, 'p', text, tone);
      node.setAttribute('role', 'status');
      return node;
    }

    function describe(file) {
      return file.format.toUpperCase() + ' · ' + file.bytes + ' bytes';
    }

    function picker(parent, kind, key, label, change) {
      const input = add(parent, 'input');
      input.type = 'file';
      input.accept = accept(kind);
      input.hidden = true;
      input.setAttribute('aria-label', kind === 'capture' ? 'Capture' : 'Wordlist path');
      label.setAttribute('role', 'status');
      const browse = button(parent, key, () => {
        resetConsent();
        input.click();
      });
      let selection = 0;
      async function choose(file) {
        const ticket = ++selection;
        if (!resolve(browse.dataset.command)) return;
        if (file && !offline && !root.CCOffline) {
          try {
            await import('./offline.js');
          } catch {
            if (ticket !== selection) return;
            label.textContent = 'Cannot check the file name. Reopen the page and try again.';
            change(null);
            return;
          }
          if (ticket !== selection) return;
        }
        const result = file && preview(file, kind);
        label.textContent = !result ? 'Selection cancelled.' : result.error || describe(result);
        label.classList.toggle('ws-warning', !!result?.error);
        change(result?.error ? null : result);
      }
      input.onchange = () => {
        const file = input.files[0];
        input.value = '';
        choose(file);
      };
      input.oncancel = () => choose(null);
      return browse;
    }

    function updateRun() {
      const selected = localCapture || saved.selectedIndex;
      const blocked = reason('recover') || (!selected && 'Choose a capture.') ||
        (!consent.checked && 'Confirm authorization for this preview.');
      recover.setAttribute('aria-disabled', String(!!blocked));
      recover.title = blocked || 'Review only. No tool will run.';
      runStatus.textContent = blocked || 'Consent applies to this preview only.';
      consent.disabled = !!reason('recover') || !selected;
      remove.disabled = !!reason('removeCapture') || !saved.selectedIndex;
      remove.title = reason('removeCapture') || (remove.disabled ? 'Select a saved capture.' : '');
      remove.setAttribute('aria-description', remove.title);
      recover.setAttribute('aria-description', recover.title);
    }

    function resetConsent() {
      consent.checked = false;
      if (dialog.open) dialog.close();
      updateRun();
    }

    saved.onchange = () => {
      captureText.textContent = 'Choose a local capture';
      captureText.classList.remove('ws-warning');
      localCapture = null;
      captureStatus.textContent = samples[saved.selectedIndex - 1]?.[2] || 'No saved capture selected.';
      resetConsent();
    };
    consent.onchange = updateRun;
    for (const field of [engine, list, bssid]) field.onchange = resetConsent;
    updateRun();
  }

  function mount(host, initial) {
    const page = add(host, 'div', '', 'recovery');
    if (!host.closest('[data-workspace]')) page.dataset.workspace = '';
    let current = { revision: -1, capabilities: {} };
    let controller;
    function update(next) {
      if (!page.parentNode || next.documentId !== initial.documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= current.revision) return;
      controller?.abort();
      controller = new AbortController();
      current = { ...current, ...next, context: 'recovery' };
      page.replaceChildren();
      render(page, current, controller.signal);
    }
    update(initial);
    return { update, destroy() { controller.abort(); page.remove(); } };
  }

  const api = { version: 1, mount, preview, catalog };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCRecovery = api;
})(globalThis);
