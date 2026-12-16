(function (root) {
  'use strict';

  const count = (n, noun) => n + ' ' + noun + (n === 1 ? '' : 's');

  function mount(host, context) {
    const doc = host.ownerDocument;
    function add(parent, tag, text, cls) {
      const node = doc.createElement(tag);
      if (text) node.textContent = text;
      if (cls) node.className = cls;
      parent.append(node);
      return node;
    }
    const region = add(host, 'section', '', 'capture-library');
    region.setAttribute('aria-label', 'Aircraft recovery');
    if (!host.closest('[data-workspace]')) region.dataset.workspace = '';
    const panel = add(region, 'div', '', 'lib-panel');
    let current, dialog, opener;

    function cancelConfirmation() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
      opener.focus();
    }

    function update(next) {
      if (!region.parentNode || next.documentId !== context.documentId ||
          !Number.isSafeInteger(next.revision) || current && next.revision <= current.revision) return;
      cancelConfirmation();
      panel.replaceChildren();
      const state = { ...next, context: 'document', capabilities: { ...next.capabilities } };
      current = state;
      const registry = state.registry || context.registry;
      const stopAll = state.stopAll || context.stopAll;
      const synthetic = context.synthetic || state.synthetic;
      const send = synthetic ? state.archiveFixture || context.archiveFixture :
        state.fetch || context.fetch || root.fetch?.bind(root);
      const csrf = state.csrf || context.csrf || root.CSRF_TOKEN;
      const preview = registry?.commands.find(item => item.id === 'library.archivePreview');
      const recover = registry?.commands.find(item => item.id === 'library.archiveRecover');
      const unavailable = preview && registry.reason(preview.id, state);
      if (!preview || !recover || unavailable || !send || !csrf) {
        add(panel, 'p', unavailable || 'Recovery unavailable. Reopen Library on this computer.', 'ws-warning');
        return;
      }

      function authorize(item, request) {
        if (state !== current || !panel.isConnected || registry.reason(item.id, state)) return false;
        const resolved = registry.resolve({ id: item.id, registryRevision: registry.revision,
          documentId: state.documentId, revision: state.revision, request }, state);
        return resolved === item && item.page === 'library' && item.handler === item.id &&
          item.dangerClass.join() === (item === preview ? 'READ' : 'WRITES');
      }

      add(panel, 'p', 'Select .aircraft.json.part journals and matching CSV or gzip files. ' +
        'Recovery uses a copy and keeps the originals and existing exports unchanged.', 'ws-secondary');
      const bar = add(panel, 'div', '', 'lib-line');
      const picker = add(add(bar, 'label', 'Aircraft files'), 'input');
      picker.type = 'file';
      picker.multiple = true;
      const check = add(bar, 'button', preview.label);
      check.dataset.command = preview.id;
      const status = add(panel, 'p', '', 'lib-result');
      status.setAttribute('role', 'status');
      const results = add(panel, 'div', '', 'lib-body');
      const actions = add(panel, 'div', '', 'lib-line');
      const save = add(actions, 'button', recover.label);
      save.dataset.command = recover.id;
      add(save, 'span', 'WRITES', 'ws-danger ws-status');
      const reason = add(actions, 'span', '', 'ws-secondary');
      let staged, review, busy = false;

      function hold(message) {
        reason.textContent = message;
        save.disabled = !!message;
        if (message) save.setAttribute('aria-description', message);
        else save.removeAttribute('aria-description');
      }

      function reset() {
        cancelConfirmation();
        staged = review = null;
        results.replaceChildren();
        status.textContent = '';
        check.disabled = !picker.files.length;
        check.title = check.disabled ? 'Select aircraft files first.' : '';
        hold('Preview the files first.');
      }
      picker.onchange = reset;
      reset();

      function show(result) {
        review = result;
        status.textContent = count(result.accepted, 'accepted record') + ' · ' +
          count(result.missing.length, 'missing file') + ' · ' + result.present.length + ' already present';
        const inputs = add(results, 'details');
        add(inputs, 'summary', 'Staged files · ' + picker.files.length);
        Array.from(picker.files, (file, i) => add(inputs, 'p', 'File ' + (i + 1) + ' · ' + file.name));
        for (const [title, items, cls] of [
          ['Missing companions', result.missing, 'lib-result'],
          ['Already present · Kept', result.present, 'ws-secondary'],
          ['Rejected fragments', result.rejected, 'ws-warning'],
          ['Conflicts', result.conflicts, 'ws-danger']
        ]) {
          if (!items.length) continue;
          const group = add(results, 'div', '', 'lib-file');
          add(group, 'strong', title);
          for (const item of items) add(group, 'p', item, cls);
        }
        hold(registry.reason(recover.id, state) || (!stopAll && 'Review unavailable.') ||
          (result.conflicts.length && 'Resolve the conflicting names and preview again.') ||
          (!result.missing.length && 'No missing files to recover.') || '');
      }

      async function submit(files) {
        const write = !files;
        busy = true;
        picker.disabled = true;
        check.setAttribute('aria-disabled', 'true');
        hold(write ? 'Saving the reviewed files.' : 'Reading the staged copy.');
        const headers = { 'X-CSRF-Token': csrf };
        if (write) {
          headers['X-Review'] = review.revision;
          headers['X-Confirm'] = 'true';
        }
        try {
          if (files) {
            staged = new FormData();
            for (const file of files) {
              const copy = await file.arrayBuffer();
              if (state !== current) return;
              staged.append('files', new Blob([copy]), file.name);
            }
          }
          const response = await send('/api/qm/import/archive/' + (write ? 'commit' : 'preview'),
            { method: 'POST', headers, body: staged });
          const result = await response.json();
          if (state !== current) return;
          if (!response.ok) {
            reset();
            status.textContent = result.message || result.error || 'Check the selection and preview it again.';
          } else if (write) {
            reset();
            status.textContent = (synthetic ? 'Simulated recovery · ' : 'Saved in session ') +
              result.id + ' · ' + count(result.files.length, 'file');
            check.focus();
          } else show(result);
        } catch {
          if (state !== current) return;
          reset();
          status.textContent = write ? 'Save status unknown. Check Files before trying again.' :
            'Preview unavailable. Check the files and try again.';
        } finally {
          busy = false;
          picker.disabled = false;
          check.removeAttribute('aria-disabled');
        }
      }

      check.onclick = () => {
        if (busy || dialog || !picker.files.length) return;
        const files = Array.from(picker.files);
        const selection = JSON.stringify(files.map(f => [f.name, f.size, f.lastModified]));
        if (!authorize(preview, { selection })) return;
        reset();
        if (files.length > 32 || files.reduce((total, file) => total + file.size, 0) >= 64 * 1024 * 1024) {
          status.textContent = 'Select up to 32 files in a group smaller than 64 MiB.';
          return;
        }
        submit(files);
      };

      save.onclick = () => {
        if (busy || dialog || save.disabled || !review) return;
        const request = { revision: review.revision };
        if (!authorize(recover, request)) return;
        opener = save;
        const modal = dialog = add(panel, 'dialog', '', 'lib-review');
        modal.setAttribute('aria-label', recover.label);
        const stop = add(modal, 'button', 'STOP ALL', 'emergency');
        stop.onclick = () => { cancelConfirmation(); stopAll(); };
        add(modal, 'h2', 'Create a new local session?');
        add(modal, 'p', 'WRITES · Revision ' + state.revision, 'ws-danger');
        add(modal, 'p', 'Create only these files from the reviewed records. Keep existing files unchanged.');
        for (const name of review.missing) add(modal, 'p', name);
        add(modal, 'p', 'Review ' + review.revision, 'ws-secondary');
        if (synthetic) add(modal, 'p', 'Simulation only. No files will change.', 'ws-warning');
        const buttons = add(modal, 'div', '', 'lib-line');
        const cancel = add(buttons, 'button', 'Cancel');
        cancel.autofocus = true;
        cancel.onclick = cancelConfirmation;
        const confirm = add(buttons, 'button', 'Create session', 'ws-danger');
        confirm.onclick = () => {
          if (dialog !== modal || review.revision !== request.revision) return;
          cancelConfirmation();
          if (authorize(recover, request)) submit();
        };
        modal.oncancel = event => { event.preventDefault(); cancelConfirmation(); };
        modal.onkeydown = event => {
          if (event.key === 'Tab' && doc.activeElement === (event.shiftKey ? stop : confirm)) {
            event.preventDefault();
            (event.shiftKey ? confirm : stop).focus();
          }
        };
        modal.showModal();
        cancel.focus();
      };
    }

    update(context);
    doc.addEventListener('cancelConfirmation', cancelConfirmation);
    return { update, unmount() {
      cancelConfirmation();
      current = null;
      doc.removeEventListener('cancelConfirmation', cancelConfirmation);
      region.remove();
    } };
  }

  WorkspaceRoutes.registerExtension('library', 'archive', mount);
})(globalThis);
