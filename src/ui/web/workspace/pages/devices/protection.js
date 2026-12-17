(function (root) {
  'use strict';

  const chips = ['esp32', 'esp32s2', 'esp32s3', 'esp32c3', 'esp32c6', 'esp32h2'];
  const sizes = { fork: ['4MB', '8MB', '16MB'], guardian: ['8MB', '16MB'] };
  const unavailable = 'Provisioning unavailable. Use --prepare-flash at this computer to review local setup.';
  const refused = 'Preflight refused. Check owner access and the local setup runtime before trying again.';
  const unknown = 'Bundle result unknown. Check the output directory before trying again.';

  function availability(context) {
    if (context.denied || context.role !== 'operator') return 'Access denied. Operator access required.';
    if (context.connected !== true) return 'Reconnect the workspace to review setup.';
    if (context.localOnly !== true || context.madeHere !== true) return 'Setup requires access at this computer.';
    const service = context.setupBundle;
    if (typeof service?.preflight !== 'function' || typeof service.provision !== 'function') return unavailable;
    return '';
  }

  function receipt(reply, draft) {
    if (reply?.status === 'failed') return 'Provisioning failed. Check the local build and output directories.';
    if (reply?.status === 'refused') return refused;
    if (reply?.status === 'unavailable') return unavailable;
    if (reply?.status !== 'ok' || reply.created !== true) return unknown;
    const preview = !draft.build_dir || reply.preview === true || reply.missing > 0;
    const detail = preview
      ? 'Configuration preview only. This bundle is not flashable. Provision again with all firmware images to record their hashes.'
      : reply.preview === false && reply.missing === 0 ? 'All firmware images reported present.'
        : 'Firmware image status unknown.';
    return 'Done. Host bundle created. ' + detail + ' No board was flashed.' +
      (draft.armed ? ' ARM selected. The configured trigger will wipe the board once installed.' : '') +
      (draft.brick ? ' T2 selected. A wipe makes the board permanently unflashable.' : '');
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const { documentId } = initial;
    let current;
    let phase;
    let generation = 0;
    let review;
    let editor;
    let destroyed = false;

    function add(parent, tag, words, style) {
      const node = doc.createElement(tag);
      if (words) node.textContent = words;
      if (style) node.className = style;
      parent.append(node);
      return node;
    }

    function button(parent, words, click) {
      const node = add(parent, 'button', words);
      node.type = 'button';
      node.onclick = click;
      return node;
    }

    const actions = new Map();
    function command(parent, action) {
      const node = button(parent, '', () => invoke(action));
      actions.set(action, node);
      return node;
    }

    const page = add(host, 'section', '', 'protection');
    page.setAttribute('aria-label', 'Devices / Protection');
    const access = add(page, 'p', '', 'ws-warning');
    access.setAttribute('role', 'alert');
    const content = add(page, 'div');
    const auth = add(content, 'p', '', 'ws-warning');
    add(auth, 'strong', "Dead Man's Switch · Authentication Required. ");
    add(auth, 'span', 'A wrong password may erase the board. Review the selected device in ');
    add(auth, 'a', 'Inventory / Identity').href = '/work/devices/inventory?pane=identity';
    const head = add(content, 'div', '', 'protection-bar');
    add(head, 'h2', 'Prepare this flash');
    const target = add(head, 'span', '', 'ws-data');
    target.setAttribute('aria-label', 'Setup target');
    add(content, 'p', "Dead Man's Switch setup creates a bundle on this computer. The board stays unchanged until a separately reviewed flash.");
    const choice = add(content, 'div', '', 'protection-actions');
    command(choice, 'ordinary');
    const steps = command(choice, 'steps');
    const cancel = button(choice, 'Cancel', cancelSetup);
    const preparation = add(content, 'div');
    const setupBar = add(preparation, 'div', '', 'protection-bar');
    add(setupBar, 'h2', 'Host setup bundle');
    command(setupBar, 'setup');
    add(preparation, 'p', 'Owner-only defensive setup for hardware you own. Check the target and wipe settings, then review Provision Bundle separately. The host hashes the boot password. The board never receives the password.');
    const workspace = add(preparation, 'div');
    const status = add(content, 'p');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');

    const dialog = add(page, 'dialog');
    const bar = add(dialog, 'div', '', 'protection-bar');
    const stop = button(bar, 'STOP ALL', () => {
      dismiss();
      if (current.requestStop) current.requestStop();
      else doc.getElementById('stop-all')?.click();
    });
    stop.className = 'emergency';
    const title = add(bar, 'h2');
    const summary = add(dialog, 'p');
    const consequence = add(dialog, 'p', '', 'ws-warning');
    const choices = add(dialog, 'div', '', 'protection-actions');
    const back = button(choices, 'Cancel', dismiss);
    back.autofocus = true;
    const accept = button(choices, '', submit);
    accept.className = 'ws-danger';
    dialog.oncancel = event => { event.preventDefault(); dismiss(); };
    dialog.onkeydown = event => {
      if (event.key !== 'Tab') return;
      if (event.shiftKey && doc.activeElement === stop || !event.shiftKey && doc.activeElement === accept) {
        event.preventDefault();
        (event.shiftKey ? accept : stop).focus();
      }
    };

    function dismiss() {
      if (!review) return;
      const opener = actions.get(review.action);
      review = null;
      dialog.close();
      summary.textContent = consequence.textContent = '';
      opener.focus();
    }

    function reason(action) {
      const blocked = current.registry.reason('protection.' + action, current);
      if (blocked) return blocked;
      if (current.denied || content.hidden) return 'Access denied.';
      if (phase === 'writing' || phase === 'checking') return 'Wait for the current request.';
      if (action === 'ordinary') {
        if (phase !== 'choice') return 'Return to Firmware to review a new flash.';
        if (!current.firmware) return 'Select firmware in Devices / Firmware first.';
        if (current.connected !== true) return 'Reconnect before returning to Firmware.';
      }
      if (action === 'steps') return phase === 'choice' || phase === 'finished' ? '' : 'Preparation already selected.';
      if (action === 'setup' || action === 'provision') {
        if (phase !== (action === 'setup' ? 'steps' : 'editing')) return 'Review the preceding step first.';
        return availability(current) || current.registry.reason('protection.provision', current);
      }
      return '';
    }

    function render(message, style = '') {
      preparation.hidden = phase === 'choice' || phase === 'finished';
      cancel.disabled = phase === 'writing' || phase === 'finished';
      steps.setAttribute('aria-expanded', String(!preparation.hidden));
      for (const [key, node] of actions) {
        const id = 'protection.' + key;
        const item = current.registry.commands.find(c => c.id === id);
        node.hidden = !item;
        if (!item) continue;
        const consequential = item.confirmation === 'required';
        node.textContent = item.label + (consequential ? ' · ' + item.dangerClass.join(' + ') : '');
        node.classList.toggle('ws-danger', item.dangerClass.includes('ERASES'));
        node.title = reason(key) || '';
        node.disabled = !!node.title;
        node.setAttribute('aria-description', node.title);
      }
      status.textContent = message;
      status.className = style;
    }

    function reset(next) {
      generation++;
      dismiss();
      editor?.clear();
      editor = null;
      actions.delete('provision');
      workspace.inert = false;
      workspace.replaceChildren();
      phase = next;
    }

    function cancelSetup() {
      if (destroyed || content.hidden || phase === 'writing' || phase === 'finished') return;
      reset('finished');
      render('Cancelled. No further action requested. Return to Firmware to start a new review.');
      current.emit({ type: 'flashChoice', documentId, revision: current.revision, choice: 'cancel' });
    }

    function edit() {
      const fields = {};
      add(workspace, 'h3', "Dead Man's Switch · Password & Duress Setup");
      const groups = add(workspace, 'div', '', 'protection-groups');
      function group(name) {
        const box = add(groups, 'section');
        add(box, 'h3', name);
        return box;
      }
      function field(box, key, label, type, options) {
        const line = add(box, 'label');
        const check = type === 'checkbox';
        if (!check) add(line, 'span', label);
        const input = add(line, type === 'select' ? 'select' : 'input');
        input.setAttribute('aria-label', label);
        if (type === 'select') {
          for (const [value, name] of options) add(input, 'option', name).value = value;
        } else {
          input.type = type;
          input.autocomplete = 'off';
          if (check) add(line, 'span', label);
          if (type === 'number') [input.min, input.max, input.value] = options;
        }
        fields[key] = input;
        return input;
      }
      const hardware = group('Target hardware');
      const chip = field(hardware, 'chip', 'Chip', 'select', chips.map(value => [value, value]));
      const flash = field(hardware, 'flash_size', 'Flash size', 'select', []);
      const variant = field(hardware, 'variant', 'Variant', 'select', Object.keys(sizes).map(v => [v, v]));
      variant.onchange = () => {
        const last = flash.value;
        flash.replaceChildren();
        const choices = sizes[variant.value];
        for (const size of choices) add(flash, 'option', size);
        flash.value = choices.includes(last) ? last : choices[0];
      };
      variant.onchange();
      add(hardware, 'p', 'Guardian requires at least 8 MB for both application slots.', 'ws-secondary');
      const duress = group('Duress / arming');
      duress.className = 'protection-duress';
      field(duress, 'arm_pin', 'Arming GPIO', 'number', [0, 48, 27]);
      field(duress, 'arm_level', 'Armed level', 'select', [[1, 'HIGH = armed (1)'], [0, 'LOW = armed (0)']]);
      field(duress, 'max_att', 'Attempts before wipe', 'number', [1, 10, 2]);
      field(duress, 'armed', 'ARM this board now. It WILL self-destruct on the configured trigger.', 'checkbox');
      field(duress, 'brick', 'Brick boot chain on wipe (T2, NOT reflashable)', 'checkbox');
      const boot = group('Boot password');
      const password = field(boot, 'password', 'Password', 'password');
      const confirm = field(boot, 'confirm', 'Confirm', 'password');
      const show = field(boot, 'show', 'Show password', 'checkbox');
      show.onchange = () => { password.type = confirm.type = show.checked ? 'text' : 'password'; };
      const output = group('Output');
      const pickers = [];
      for (const [key, label, name] of [['out_dir', 'Bundle out', 'Bundle output directory'],
        ['build_dir', 'Firmware build dir', 'Firmware build directory']]) {
        const row = add(output, 'div', '', 'protection-directory');
        const input = field(row, key, label, 'text');
        const picker = root.CCHostAdapters?.createAdapter(doc.defaultView, {
          ...current, picker: { mode: 'folder', kind: key },
        });
        if (picker) pickers.push(picker);
        const browse = button(row, '…', async () => {
          const ticket = generation;
          const result = await picker.choose(input.value);
          if (ticket !== generation || phase !== 'editing' || review) return;
          if (result.state === 'selected') {
            input.value = result.path;
            input.dispatchEvent(new Event('input', { bubbles: true }));
          } else if (result.state !== 'cancelled') render('Folder selection unavailable. Enter the directory here.', 'ws-warning');
          input.focus();
        });
        browse.setAttribute('aria-label', name);
        const blocked = picker ? picker.field().reason : 'Folder picker unavailable. Enter the directory here.';
        browse.title = blocked || name;
        browse.disabled = !!blocked;
        if (blocked) browse.setAttribute('aria-description', blocked);
      }
      fields.out_dir.value = 'suicide_bundle';
      add(output, 'p', 'Leave the build directory blank for a configuration preview. A preview cannot be flashed.', 'ws-secondary');
      const controls = add(workspace, 'div', '', 'protection-actions');
      button(controls, 'Cancel', cancelSetup);
      command(controls, 'provision');
      groups.oninput = () => {
        if (phase === 'checking') return interrupt();
        dismiss();
        render('Review the settings before provisioning. No board will be flashed.');
      };
      chip.focus();

      function draft() {
        for (const input of [fields.arm_pin, fields.max_att]) {
          if (input.value === '' || !input.checkValidity()) {
            input.focus();
            return 'Enter a whole number from ' + input.min + ' to ' + input.max + '.';
          }
        }
        if (!fields.out_dir.value.trim()) return 'Choose a bundle output directory.';
        if (!password.value || password.value !== confirm.value) {
          password.focus();
          return 'Passwords are empty or do not match.';
        }
        return Object.freeze({
          chip: chip.value, flash_size: flash.value, variant: variant.value,
          arm_pin: fields.arm_pin.valueAsNumber, arm_level: Number(fields.arm_level.value),
          max_att: fields.max_att.valueAsNumber, armed: fields.armed.checked, brick: fields.brick.checked,
          out_dir: fields.out_dir.value.trim(), build_dir: fields.build_dir.value.trim(),
        });
      }

      return {
        draft, password,
        clear() {
          password.value = confirm.value = fields.out_dir.value = fields.build_dir.value = '';
          pickers.forEach(picker => picker.destroy());
        },
      };
    }

    function invoke(action) {
      if (destroyed || review || !actions.has(action) || reason(action)) return;
      const draft = action === 'provision' ? editor.draft() : {};
      if (typeof draft === 'string') return render(draft, 'ws-warning');
      const request = action === 'provision'
        ? { ...draft, password: '[private]', out_dir: '[private]', build_dir: draft.build_dir ? '[private]' : '' } : {};
      const event = Object.freeze({ id: 'protection.' + action, registryRevision: current.registry.revision,
        documentId, revision: current.revision, request: Object.freeze(request) });
      const item = current.registry.resolve(event, current);
      if (item.handler !== event.id) return;
      if (action === 'ordinary') {
        reset('finished');
        render('Ordinary flash selected. Review the flash in Firmware. No write started.');
        current.emit({ type: 'flashChoice', documentId, revision: current.revision, choice: 'ordinary' });
        return;
      }
      if (action === 'steps') {
        phase = 'steps';
        const blocked = reason('setup');
        render(blocked || 'No flash started. Open setup to check the local runtime before password entry.',
          blocked ? 'ws-warning' : '');
        if (!blocked) actions.get('setup').focus();
        else cancel.focus();
        return;
      }
      if (item.confirmation !== 'required') return;
      review = { event, action, draft };
      title.textContent = (draft.armed ? 'Confirm ARM · ' : '') + actions.get(action).textContent;
      dialog.setAttribute('aria-label', title.textContent);
      summary.textContent = 'Revision ' + event.revision + ' · ' + target.textContent;
      if (action === 'setup') {
        consequence.textContent = 'Check local owner access and runtime availability. Provisioning needs a separate approval.';
      } else {
        summary.textContent += '\n' + draft.chip + ' · ' + draft.flash_size + ' · ' + draft.variant +
          '\nGPIO ' + draft.arm_pin + ' · Armed level ' + (draft.arm_level ? 'HIGH' : 'LOW') +
          ' · Attempts before wipe ' + draft.max_att + '\nBundle out · ' + draft.out_dir +
          '\nFirmware build dir · ' + (draft.build_dir || 'Preview only');
        consequence.textContent = 'Write a host bundle only. ' +
          (draft.armed ? 'ARM selected. Once installed, the configured trigger WILL wipe and overwrite selected data. '
            : 'Disarmed. ') + (draft.brick ? 'T2 will permanently prevent reflashing after a wipe.' : 'T1 selected.');
      }
      accept.textContent = (draft.armed ? 'Confirm ARM and ' : '') + item.label;
      dialog.showModal();
      back.focus();
    }

    async function submit() {
      if (!review) return;
      const { event, action, draft } = review;
      if (reason(action) || current.registry.resolve(event, current).handler !== event.id ||
          (editor && JSON.stringify(editor.draft()) !== JSON.stringify(draft))) {
        dismiss();
        return render('Settings or access changed. Review setup again.', 'ws-warning');
      }
      dismiss();
      const ticket = ++generation;
      const scope = Object.freeze({ documentId, revision: current.revision });
      phase = 'checking';
      workspace.inert = true;
      render('Checking local setup…');
      let check;
      try {
        check = await current.setupBundle.preflight(scope);
      } catch {
        check = { status: 'unavailable' };
      }
      if (ticket !== generation) return;
      workspace.inert = false;
      if (check?.status !== 'ready' || check.owner !== true || availability(current)) {
        reset('steps');
        return render(check?.status === 'unavailable' ? unavailable : refused, 'ws-warning');
      }
      if (action === 'setup') {
        phase = 'editing';
        editor = edit();
        return render('Local setup ready. Review the settings before provisioning.');
      }
      if (JSON.stringify(editor.draft()) !== JSON.stringify(draft)) {
        reset('steps');
        return render('Settings changed. Review setup again.', 'ws-warning');
      }
      phase = 'writing';
      render(actions.get(action).textContent + ' · Requested…', 'ws-warning');
      let result;
      try {
        result = current.setupBundle.provision(scope, draft, editor.password.value);
      } catch {
        result = null;
      }
      if (ticket !== generation) return;
      reset('writing');
      const submission = generation;
      const reply = await Promise.resolve(result).catch(() => null);
      if (submission !== generation) return;
      phase = 'steps';
      render(receipt(reply, draft), 'ws-warning');
    }

    function interrupt() {
      if (phase === 'checking' || phase === 'editing') {
        reset('steps');
        render('Setup cancelled. Check the current selection before opening setup again.', 'ws-warning');
      } else dismiss();
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          current && next.revision <= current.revision) return;
      const pending = phase === 'writing';
      current = { ...current, ...next, context: 'document' };
      reset('choice');
      const denied = current.denied || current.registry.reason('protection.steps', current);
      content.hidden = !!denied;
      access.hidden = !denied;
      access.textContent = !denied ? '' : current.denied || current.role !== 'operator'
        ? 'Access denied. Check operator access to Protection.' : denied;
      auth.hidden = !!denied || current.authenticationRequired !== true;
      target.textContent = denied ? '' : 'Selected firmware · ' + (current.firmware || 'Unknown');
      render(denied ? '' : pending ? unknown : 'Choose ordinary flash, setup preparation, or cancel.',
        pending ? 'ws-warning' : '');
    }

    doc.addEventListener('cancelConfirmation', interrupt);
    doc.addEventListener('deviceChanged', interrupt);
    update(initial);
    return {
      invoke, update,
      destroy() {
        destroyed = true;
        reset('closed');
        doc.removeEventListener('cancelConfirmation', interrupt);
        doc.removeEventListener('deviceChanged', interrupt);
        page.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount, availability, receipt });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCProtection = api;
})(globalThis);
