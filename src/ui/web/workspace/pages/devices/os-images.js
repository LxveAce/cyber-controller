(function (root) {
  'use strict';

  const node = typeof module === 'object' && module.exports;
  const commands = node ? require('../../kit/registry.js') : root.CCCommandRegistry;
  const runs = node ? require('../../kit/run-bar.js') : root.CCRunBar;
  const actions = ['latest', 'browse', 'rescan', 'prepare', 'status', 'discard', 'write',
    'sd-images', 'sd-drives', 'sd-write', 'sd-stop'];
  const id = key => 'os-images.' + key;
  const checks = {
    signature: 'OpenPGP signature verified with the expected key.',
    sha256: 'SHA-256 matched. Integrity only. Signature unverified.',
    unverified: 'Unverified. No signature or checksum confirmed the image.'
  };
  const sources = {
    resolved: 'Download latest available release',
    pinned: 'Download pinned release',
    local: 'Local image (offline)'
  };

  function createRegistry({ slug, version, commands: items }) {
    if (slug !== 'os-images') throw Error('Invalid image page');
    for (const key of actions) {
      const item = items.find(command => command.id === id(key));
      if (item?.handler !== id(key)) throw Error('Missing image handler');
      if (['write', 'sd-write'].includes(key) &&
          (!item.dangerClass.includes('ERASES') || !item.dangerClass.includes('WRITES'))) {
        throw Error('Missing drive erasure warning');
      }
    }
    return commands.createRegistry({ version, commands: items, revision: 'os-images-v1', disabled: {} }, {
      pages: [slug], roles: ['operator', 'viewer'], contexts: ['document'],
      capabilities: ['fixture', 'local'], handlers: actions.map(id)
    });
  }

  const text = value => typeof value === 'string' && value.trim() !== '';

  function diskReason(disk, drives, sd) {
    if (!disk) return 'No drive selected. Choose a drive or rescan.';
    if (disk.unavailable_reason) return disk.unavailable_reason;
    if (![disk.identity, disk.name, disk.device].every(text) || !['USB', 'SD', 'MMC'].includes(disk.bus)
        || disk.system !== false || disk.boot !== false || disk.labels_known !== true
        || !Array.isArray(disk.labels) || !disk.labels.every(v => typeof v === 'string')
        || !Number.isSafeInteger(disk.size) || disk.size <= 0 || disk.size >= 256 * 2 ** 30) {
      return 'Drive identity or eligibility unknown. Rescan.';
    }
    if (sd && (disk.removable !== true || disk.fixed !== false)) return 'Choose a removable drive.';
    if (!sd && !text(disk.selection)) return 'Drive selection unavailable. Rescan.';
    const matches = drives.filter(other => other.device === disk.device || other.identity === disk.identity);
    if (matches.length !== 1) return 'Drive absent or ambiguous. Rescan.';
    const fields = ['device', 'identity', 'medium_id', 'disk_id', 'name', 'bus', 'size', 'labels',
      'labels_known', 'fixed', 'system', 'boot', 'removable', 'previous_write_unfinished'];
    if (matches[0].unavailable_reason ||
        fields.some(key => JSON.stringify(matches[0][key]) !== JSON.stringify(disk[key]))) {
      return 'Drive changed. Rescan and review the target again.';
    }
    return '';
  }

  function describe(disk) {
    const type = disk.fixed === false && disk.removable ? 'removable'
      : disk.fixed === true ? 'fixed external disk' : 'removability unknown';
    return [disk.device, disk.name, disk.bus, type, disk.size.toLocaleString('en-US') + ' bytes',
      'ID ' + disk.identity, 'Volumes · ' + (disk.labels.join(', ') || 'none named')].join(' · ');
  }

  function resultFor(event) {
    if (event.verified === true && !event.may_be_incomplete &&
        (event.done === true || event.terminal === true) &&
        [undefined, 'success', 'completed', 'readback', 'read-back'].includes(event.phase)) {
      return { state: 'completed', message: 'Readback verified. The image matches. Boot remains untested.' };
    }
    const state = ['interrupted', 'cancelled'].includes(event.phase) ? 'interrupted'
      : ['failure', 'failed'].includes(event.phase) ? 'failed' : 'state unknown';
    return { state, message: 'Uncertain write · ' + state + '. The drive may be incomplete. Verify before use.' };
  }

  function add(parent, tag, value, style) {
    const el = parent.ownerDocument.createElement(tag);
    if (style) el.className = style;
    if (value != null) el.textContent = value;
    parent.append(el);
    return el;
  }

  function button(parent, label, click, style) {
    const el = add(parent, 'button', label, style);
    el.type = 'button';
    el.onclick = click;
    return el;
  }

  function disable(el, reason) {
    el.disabled = Boolean(reason);
    el.title = reason || '';
    el.setAttribute('aria-description', el.title);
  }

  function options(select, rows) {
    select.replaceChildren();
    for (const [value, label, reason] of rows) {
      const item = add(select, 'option', reason ? label + ' · ' + reason : label);
      item.value = value;
      item.disabled = Boolean(reason);
    }
  }

  function field(parent, label, rows) {
    const box = add(parent, 'label', label, 'oi-field');
    const input = add(box, rows ? 'select' : 'input');
    if (rows) options(input, rows);
    else input.autocomplete = 'off';
    return input;
  }

  function check(parent, label) {
    const box = add(parent, 'label', '', 'oi-check');
    const input = add(box, 'input');
    input.type = 'checkbox';
    add(box, 'span', label);
    return input;
  }

  function mount(host, context) {
    const { documentId, registry, requestStop } = context;
    const doc = host.ownerDocument;
    const page = add(host, 'section', '', 'os-images');
    page.setAttribute('aria-label', 'Devices / OS images');
    const head = add(page, 'div', '', 'oi-row oi-head');
    const tabs = add(head, 'div', '', 'oi-row');
    tabs.setAttribute('role', 'tablist');
    tabs.setAttribute('aria-label', 'Image type');
    add(head, 'strong', 'Offline fixture · No disk access', 'ws-warning');
    const warning = add(page, 'div', '', 'ws-warning oi-alert');
    warning.setAttribute('role', 'status');
    const panel = add(page, 'div', '', 'oi-panel');
    panel.id = documentId + '-os-panel';
    panel.setAttribute('role', 'tabpanel');
    let current, fixture, active, sheet;
    let sequence = 0;
    const history = [];
    const uncertain = new Map();
    const choices = ['Software OS', 'SD card images'].map((name, i) => {
      const tab = button(tabs, name, () => open(i));
      tab.id = panel.id + '-' + i;
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-controls', panel.id);
      tab.onkeydown = event => {
        if (event.altKey || event.ctrlKey || event.metaKey) return;
        const index = { ArrowLeft: 1 - i, ArrowRight: 1 - i, Home: 0, End: 1 }[event.key];
        if (index === undefined) return;
        event.preventDefault();
        if (!choices[index].disabled) choices[index].click();
      };
      return tab;
    });

    function open(index, reset = false) {
      if (!reset && index === active) return;
      sheet?.dismiss();
      panel.replaceChildren();
      active = index;
      choices.forEach((tab, i) => {
        tab.setAttribute('aria-selected', String(i === active));
        tab.tabIndex = i === active ? 0 : -1;
        disable(tab, '');
      });
      panel.setAttribute('aria-labelledby', choices[index].id);
      if (!reset) choices[index].focus();
      warning.textContent = [...uncertain.values()].join(' ');
      sheet = build(index === 1);
    }

    function build(sd) {
      const access = current;
      const reason = key => registry.reason(id(key), access);
      const descriptor = key => registry.commands.find(item => item.id === id(key));
      function resolve(key, request) {
        if (access !== current || !panel.contains(body)) return false;
        registry.resolve({ id: id(key), registryRevision: registry.revision, documentId,
          revision: access.revision, request }, access);
        return true;
      }

      const body = add(panel, 'div', '', 'oi-columns');
      const left = add(body, 'section');
      const right = add(body, 'section');
      const catalog = fixture.images || [];
      const count = catalog.length === 1 ? '1 image' : catalog.length + ' images';
      add(left, 'h2', sd ? 'SD card images' : 'Operating system · ' + count);
      const image = field(left, sd ? 'Image profile' : 'Operating system', sd
        ? [['', 'Choose profile'], ['pwnagotchi', 'Pwnagotchi · lab-only'], ['raspyjack', 'RaspyJack']]
        : catalog.length ? catalog.map(entry => [entry.id, entry.name + ' · ' + entry.category])
          : [['', 'Catalog unavailable. Rescan to retry.']]);
      const description = add(left, 'p', '', 'ws-secondary');
      const source = field(left, sd ? 'Image release' : 'Image source',
        sd ? [['', 'Find images first']] : Object.entries(sources));
      const pinned = check(left, 'Use bundled version (offline)');
      pinned.parentElement.hidden = sd;
      pinned.onchange = () => {
        source.value = pinned.checked ? 'pinned' : 'resolved';
        changed();
      };
      const local = field(left, 'Full image path on this computer');
      local.type = 'password';
      local.placeholder = 'Fixture path only';
      const tools = add(left, 'div', '', 'oi-row');
      const lookup = sd ? 'sd-images' : 'latest';
      const find = button(tools, descriptor(lookup).label, lookupImages);
      const browse = button(tools, 'Use local image…', pick);
      const version = add(left, 'p', '', 'ws-secondary');
      const cli = add(left, 'details');
      add(cli, 'summary', 'Get flash command for source installs');
      add(cli, 'p', 'Choose a drive and confirm erasure separately in the CLI. Replace placeholders first.');
      const example = add(cli, 'code');
      cli.hidden = sd;
      const targetTitle = add(right, 'h2', 'Target drive');
      const drive = field(right, 'Target drive', []);
      const scan = sd ? 'sd-drives' : 'rescan';
      const refresh = button(right, descriptor(scan).label, rescan);
      const detail = add(right, 'p', '', 'ws-data');
      const prior = add(right, 'p', '', 'ws-warning');
      add(right, 'p', 'Writing erases every volume on the selected drive.', 'ws-danger');
      add(right, 'p', sd ? 'Cancellation waits for a safe stop. Once writing starts, it continues through readback.'
        : 'USB devices can include external SSDs. Preparation leaves the drive untouched. Keep it connected through readback. You cannot cancel an OS write here.');
      const row = add(panel, 'div', '', 'oi-row oi-actions');
      const prepare = button(row, descriptor('prepare').label, prepareImage);
      const status = button(row, descriptor('status').label, checkStatus);
      const discard = button(row, descriptor('discard').label, discardPreview);
      const stop = button(row, descriptor('sd-stop').label + ' · STOP', safeStop);
      const notice = add(row, 'span');
      notice.setAttribute('role', 'status');
      const preview = add(panel, 'section', '', 'oi-preview');
      add(preview, 'h2', 'Prepared image and target');
      const facts = add(preview, 'dl');
      const ack = check(preview, 'I reviewed the image and target drive above. I understand that writing erases the target.');
      const unverified = add(preview, 'div');
      add(unverified, 'p', 'The image source and contents are unconfirmed.', 'ws-warning');
      const extra = check(unverified, 'I understand that this image has no verified check.');
      const run = add(panel, 'div', '', 'oi-row oi-command');
      const writeKey = sd ? 'sd-write' : 'write';
      const command = descriptor(writeKey);
      const badge = command.dangerClass.join(' · ');
      add(run, 'strong', badge, 'ws-danger');
      const line = add(run, 'textarea', '', 'ws-data');
      line.rows = 2;
      line.setAttribute('aria-label', 'Literal request');
      line.autocomplete = 'off';
      line.spellcheck = false;
      const copy = button(run, 'Copy', async () => {
        try {
          await context.copy(line.value);
          notice.textContent = 'Request copied.';
        } catch {
          notice.textContent = 'Copy failed. Select the request to copy it.';
        }
      });
      const past = add(run, 'select');
      past.setAttribute('aria-label', 'History');
      const write = button(run, command.label + ' · Run', review, 'ws-danger');
      const log = add(panel, 'section', '', 'oi-log');
      const logHead = add(log, 'div', '', 'oi-row');
      add(logHead, 'h2', 'Log');
      const progress = add(logHead, 'progress');
      progress.max = 100;
      progress.setAttribute('aria-label', 'Image progress');
      const outcome = add(logHead, 'strong');
      outcome.setAttribute('role', 'status');
      const output = add(log, 'div', '', 'ws-raw');
      output.setAttribute('role', 'log');
      output.tabIndex = 0;

      let drives = [], releases = [], draft, bar, opener, cursor, events, resolved;
      const disk = () => drives[drive.value];
      const os = () => catalog.find(item => item.id === image.value);
      const release = () => sd ? releases[source.value] : os()?.[source.value];
      const dialog = add(panel, 'dialog');
      const dialogName = panel.id + '-dialog';
      dialog.setAttribute('aria-labelledby', dialogName);
      dialog.oncancel = e => { e.preventDefault(); dismiss(); };
      dialog.onkeydown = e => {
        if (e.key !== 'Tab') return;
        const controls = [...dialog.querySelectorAll('button:enabled,select:enabled')];
        if (doc.activeElement === controls.at(-1) && !e.shiftKey) {
          e.preventDefault();
          controls[0].focus();
        } else if (doc.activeElement === controls[0] && e.shiftKey) {
          e.preventDefault();
          controls.at(-1).focus();
        }
      };

      function beginDialog(title) {
        opener = doc.activeElement;
        dialog.replaceChildren();
        const all = button(dialog, 'STOP ALL', () => { dismiss(); requestStop(); }, 'ws-danger');
        disable(all, !requestStop && 'Emergency handler unavailable.');
        add(dialog, 'h2', title).id = dialogName;
      }

      function showDialog(label, accept) {
        const actions = add(dialog, 'div', '', 'oi-row');
        const cancel = button(actions, 'Cancel', dismiss);
        button(actions, label, accept, sd || bar?.review ? 'ws-danger' : '');
        dialog.showModal();
        cancel.focus();
      }

      function dismiss() {
        bar?.dismiss();
        if (dialog.open) {
          dialog.close();
          opener?.focus();
        }
      }

      function pick() {
        if (!resolve('browse', { image_id: image.value })) return;
        beginDialog('Select an OS image');
        add(dialog, 'p', 'Offline fixture · Only the sample image is available.');
        add(dialog, 'code', os().local.image);
        showDialog('Use local image…', () => {
          dismiss();
          source.value = 'local';
          local.value = os().local.path;
          changed();
        });
      }

      function lookupImages() {
        if (!resolve(lookup, sd ? { profile: image.value } : { image_id: image.value })) return;
        if (sd) {
          releases = fixture.releases?.[image.value] || [];
          options(source, [['', 'Choose an image'], ...releases.map((r, i) => [i, r.image])]);
          changed();
          notice.textContent = releases.length ? 'Choose the image release to review.' : 'No supported image release found.';
        } else {
          resolved = release();
          showVersion();
        }
      }

      function listDrives(rows) {
        drives = rows;
        options(drive, [['', 'Choose a drive'], ...drives.map((d, i) =>
          [i, d.device + ' · ' + d.name, diskReason(d, drives, sd)])]);
      }

      function rescan() {
        if (!resolve(scan, {})) return;
        listDrives(fixture.drives || []);
        changed();
        notice.textContent = detail.textContent;
      }

      function showVersion() {
        version.textContent = resolved?.version ? 'Release ' + resolved.version + ' · ' + sources[source.value]
          : 'Release unavailable. Choose another source.';
      }

      function changed() {
        dismiss();
        draft = bar = null;
        ack.checked = extra.checked = false;
        line.value = '';
        if (!sd && resolved !== release()) {
          resolved = null;
          version.textContent = 'No version resolved yet.';
        }
        notice.textContent = 'Choose an image and drive to review the write.';
        const entry = os();
        const file = release();
        if (!sd) {
          pinned.checked = source.value === 'pinned';
          description.textContent = entry?.description || 'No images available.';
          if (entry) {
            const name = /^[a-z0-9-]+$/.test(entry.id) ? entry.id : 'OS_ID';
            example.textContent = 'cyber-controller --flash-os ' + name +
              (source.value === 'resolved' ? '' : ' --offline') +
              (source.value === 'local' ? ' --os-image "IMAGE_PATH"' : '');
            description.textContent += ' Pinned release ' + (entry.pinned?.version || 'Unknown') + '. ' +
              ({ resolved: 'Falls back to the pin if lookup fails.', pinned: 'Uses the bundled version. The image still requires a download.',
                local: 'Offline preparation skips signature checks. Use the matching local image.' })[source.value];
          }
        }
        const d = disk();
        targetTitle.textContent = d?.bus === 'USB' && d.removable === true && d.fixed === false
          ? 'Target USB (removable)' : 'Target drive';
        const eligible = drives.some(item => !diskReason(item, drives, sd));
        detail.textContent = fixture.permission || (d ? describe(d) :
          eligible ? 'Choose a drive to inspect its identity and volumes.'
            : drives[0]?.unavailable_reason || 'No eligible drives found. Connect a removable drive and rescan.');
        prior.textContent = d?.previous_write_unfinished ? 'A previous write to this drive may be incomplete.' : '';
        if (sd && d && file && !problem()) {
          makeDraft();
          notice.textContent = 'Write ' + file.image + ' to ' + describe(d) + '? All data will be overwritten.';
        }
        controls();
      }

      function problem() {
        const file = release();
        if (!file || !text(file.image)) return 'Choose an available image release.';
        if (!sd && source.value === 'local' && (!text(file.path) || local.value !== file.path)) {
          return 'Select a matching local fixture image.';
        }
        const issue = fixture.permission || diskReason(disk(), drives, sd);
        if (issue) return issue;
        if (!Number.isSafeInteger(file.size) || file.size <= 0 || file.size > disk().size) {
          return 'Check image size and drive capacity.';
        }
        if (!sd && (!text(file.digest) || !/^[a-f0-9]{64}$/i.test(file.digest) || !Object.hasOwn(checks, file.verification)
            || (source.value === 'local' && file.verification === 'signature'))) {
          return 'Image checks unavailable. Select another image.';
        }
        return '';
      }

      function controls() {
        const activeRun = bar?.active && !draft.ended;
        const locked = activeRun && 'Wait for the image job result.';
        disable(choices[1 - active], locked);
        const localImage = !sd && source.value === 'local';
        local.parentElement.hidden = !localImage;
        browse.hidden = sd || access.host === 'browser';
        browse.textContent = localImage ? 'Browse…' : 'Use local image…';
        disable(browse, locked || reason('browse') || (!os()?.local?.path && 'No sample file available.'));
        disable(image, locked || (!sd && !catalog.length && 'No images available.'));
        disable(source, locked || (sd && !releases.length && 'Find images first.'));
        disable(local, locked);
        disable(find, locked || reason(lookup) || (!image.value && 'Choose an image first.'));
        disable(pinned, locked);
        disable(refresh, locked || reason(scan));
        if (!sd && !refresh.disabled) refresh.title = 'Refresh drives';
        disable(drive, locked || fixture.permission || (!drives.some(d => !diskReason(d, drives, sd)) && detail.textContent));
        prepare.hidden = sd;
        disable(prepare, locked || reason('prepare') || problem() || (draft && 'Review or discard this preview.'));
        discard.hidden = sd || !draft || Boolean(bar?.job);
        disable(discard, reason('discard'));
        status.hidden = !draft || Boolean(bar?.job && !activeRun);
        disable(status, reason('status'));
        stop.hidden = !sd || !activeRun;
        disable(stop, reason('sd-stop') || (bar?.job?.state === 'stopping' && 'Wait for the safe stop report.'));
        preview.hidden = sd || !draft;
        for (const box of [ack, extra]) disable(box, bar?.job && 'Request submitted.');
        unverified.hidden = draft?.file.verification !== 'unverified';
        line.readOnly = Boolean(bar?.job);
        disable(line, !draft && 'Choose an image and drive first.');
        disable(copy, !context.copy ? 'Clipboard unavailable.' : !draft || line.value !== draft.literal
          ? 'Use a valid draft.' : '');
        const entries = history.filter(h => h.sd === sd);
        options(past, [['', 'History'], ...entries.map((h, i) => [i, h.work + ' · ' + h.image])]);
        disable(past, locked || (!entries.length && 'No previous requests.'));
        past.onchange = () => {
          const entry = entries[past.value];
          if (!entry) return;
          image.value = entry.choice;
          image.onchange();
          if (!sd) source.value = entry.source;
          local.value = drive.value = '';
          changed();
          notice.textContent = 'Fresh draft. Select the release and target again.';
        };
        disable(write, reason(writeKey) || (!draft && 'Review an image and target first.') ||
          (bar.job && 'Request submitted. Rescan for a new draft.') ||
          (!sd && (!ack.checked || (!unverified.hidden && !extra.checked)) && 'Complete the acknowledgements.') ||
          bar.error);
        progress.hidden = !activeRun;
      }

      function makeDraft() {
        const d = disk(), file = release();
        const work = 'sample-' + ++sequence;
        const target = { image: file.image, device: d.device, identity: d.identity };
        const inputs = sd ? { ...target, profile: image.value }
          : { ...target, source: source.value, digest: file.digest, work };
        draft = { work, file, disk: d, expires: Date.now() + 900000,
          evidenceKey: JSON.stringify([d.identity, file.image, file.digest]) };
        bar = runs.create({ documentId, revision: sequence,
          descriptor: { ...command, fields: Object.keys(inputs).map(key => ({ id: key, label: key, required: true })),
            consequence: 'Writing erases the entire drive, including every volume.' },
          inputs, context: { scope: 'Offline fixture', objects: [file.image, describe(d)] },
          adapter: {
            validate: request => !reason(writeKey) && !problem() &&
              Object.keys(inputs).every(key => request.inputs[key] === inputs[key]) &&
              (sd || (Date.now() < draft.expires && ack.checked &&
                (file.verification !== 'unverified' || extra.checked))),
            submit: startReplay, cancel() { notice.textContent = 'Safe stop requested. Wait for the result.'; }
          }
        });
        line.value = bar.draft.literal;
        draft.literal = line.value;
      }

      function prepareImage() {
        if (problem() || !resolve('prepare', { image_id: image.value, source: source.value,
          selection: disk().selection })) return;
        makeDraft();
        const { file } = draft;
        resolved = file;
        showVersion();
        facts.replaceChildren();
        for (const [label, value, style] of [
          ['Release', os().name + ' · ' + file.version + ' · ' + sources[source.value]],
          ['Image', file.image + ' · ' + file.size.toLocaleString('en-US') + ' bytes'],
          ['SHA-256', file.digest, 'ws-data'],
          ['Verification', checks[file.verification], file.verification === 'signature' ? 'ws-valid' : 'ws-warning'],
          ['Target', describe(disk()), 'ws-data']
        ]) {
          add(facts, 'dt', label);
          add(facts, 'dd', value, style);
        }
        notice.textContent = 'Ready for review. No write started. Preview expires in 15 minutes.';
        add(output, 'div', draft.work + ' · Prepared ' + file.image + ' for ' + disk().identity + '. No write started.');
        controls();
        ack.focus();
      }

      function discardPreview() {
        if (!resolve('discard', { work: draft.work })) return;
        drive.value = '';
        changed();
        notice.textContent = 'Preview discarded. Choose a drive to start again.';
        drive.focus();
      }

      function review() {
        if (dialog.open || write.disabled || !bar.start()) return;
        const pending = bar.review;
        if (!pending) return;
        const { file, disk: target } = draft;
        beginDialog(sd ? 'Write ' + file.image + ' to ' + target.device + '?' : 'Erase and flash?');
        add(dialog, 'strong', badge + ' · ' + pending.consequence, 'ws-danger');
        add(dialog, 'p', 'Offline fixture · Revision ' + pending.revision + ' · ' + draft.work);
        add(dialog, 'p', describe(target));
        add(dialog, 'code', pending.literal);
        if (!sd) add(dialog, 'p', checks[file.verification], 'ws-warning');
        if (target.previous_write_unfinished) add(dialog, 'p', prior.textContent, 'ws-warning');
        add(dialog, 'p', sd ? 'Cancellation waits for a safe stop.' : 'You cannot cancel after writing begins.');
        showDialog((sd ? 'Write image' : 'Flash OS') + ' · ' + badge, () => {
          if (bar?.review !== pending || !dialog.open) return;
          const issue = diskReason(target, fixture.recheck || drives, sd);
          if (issue || (!sd && Date.now() >= draft.expires)) {
            dismiss();
            listDrives([]);
            changed();
            notice.textContent = issue || 'Preview expired. Rescan and prepare again.';
            refresh.focus();
            return;
          }
          if (!resolve(writeKey, pending.inputs)) return;
          dialog.close();
          if (!bar.confirm(pending)) notice.textContent = 'Request changed. Review again.';
          controls();
          (status.hidden ? refresh : status).focus();
        });
      }

      function record(state, message) {
        const { work } = draft;
        bar.update({ documentId, revision: bar.job.revision, runId: work, state });
        outcome.textContent = work + ' · ' + state;
        notice.textContent = message;
        add(output, 'div', work + ' · ' + message);
        output.scrollTop = output.scrollHeight;
      }

      function startReplay(request) {
        history.unshift({ sd, work: draft.work, choice: image.value, source: source.value, image: draft.file.image });
        const script = (sd ? fixture.sdProgress : fixture.osProgress) || [];
        events = script.map(event => ({ work: draft.work, ...event }));
        cursor = 0;
        progress.removeAttribute('value');
        record('running', request.consent.badge + ' · Fixture replay started. Check status for the next report.');
        add(output, 'div', request.literal);
      }

      function checkStatus() {
        if (!resolve('status', { work: draft.work })) return;
        if (!bar.job) {
          if (Date.now() < draft.expires) notice.textContent = 'Preview ready. No write started.';
          else {
            discardPreview();
            notice.textContent = 'Preview expired. Prepare the image again.';
          }
          return;
        }
        const d = draft.disk;
        const event = events[cursor++];
        if (event && (event.device !== d.device || event.identity !== d.identity ||
            event.image !== draft.file.image || event.work !== draft.work)) {
          notice.textContent = 'Ignored a report for another request. Check status again.';
          return;
        }
        if (event && Number.isFinite(event.percent) && event.percent >= 0 && event.percent <= 100) {
          progress.value = event.percent;
        } else progress.removeAttribute('value');
        if (!event || event.terminal || event.done || event.may_be_incomplete) {
          const result = resultFor(event || {});
          if (result.state === 'completed') uncertain.delete(draft.evidenceKey);
          else uncertain.set(draft.evidenceKey, d.device + ' · ' + d.identity + ' · ' + draft.file.image + ' · ' + result.message);
          warning.textContent = [...uncertain.values()].join(' ');
          draft.ended = event?.terminal === true || event?.done === true;
          record(result.state, result.message);
          if (draft.ended || !bar.active) {
            listDrives([]);
            detail.textContent = 'Rescan before another write.';
            refresh.focus();
          }
        } else {
          const phase = { preparing: 'Preparing image', checking: 'Checking image and drive',
            writing: 'Writing image', readback: 'Reading back the image', 'read-back': 'Reading back the image' };
          record(bar.job.state === 'stopping' ? 'stopping' : 'running',
            (phase[event.phase] || 'Waiting for status') + ' · ' + (event.message || 'Keep the drive connected.'));
        }
        controls();
      }

      function safeStop() {
        if (!resolve('sd-stop', { work: draft.work, device: draft.disk.device })) return;
        if (bar.stop()) {
          record('stopping', 'Safe stop requested. Wait for the result.');
          controls();
          status.focus();
        }
      }

      image.onchange = () => {
        local.value = '';
        if (sd) {
          releases = [];
          options(source, [['', 'Find images first']]);
        }
        changed();
      };
      source.onchange = local.oninput = drive.onchange = changed;
      ack.onchange = extra.onchange = controls;
      line.oninput = () => {
        ack.checked = extra.checked = false;
        bar.editLiteral(line.value);
        notice.textContent = bar.error ? 'Custom request. Match the reviewed selection and acknowledge again.'
          : 'Review the request again.';
        controls();
      };
      panel.onkeydown = e => {
        if (e.defaultPrevented || dialog.open || e.altKey || e.metaKey || e.isComposing) return;
        const start = (e.key === 'F5' && !e.ctrlKey) || (e.key === 'Enter' && e.ctrlKey && !e.shiftKey);
        if (!start) return;
        const action = e.shiftKey ? stop : write;
        if (!action.disabled && !action.hidden) {
          e.preventDefault();
          if (!e.repeat) action.click();
        }
      };
      listDrives(sd ? [] : fixture.drives || []);
      changed();
      if (sd) detail.textContent = 'Find drives first.';
      return { dismiss, interrupt() {
        dismiss();
        if (bar?.active && !draft.ended) {
          const d = draft.disk;
          uncertain.set(draft.evidenceKey, 'Uncertain write · ' + d.device + ' · ' + d.identity + ' · ' + draft.file.image + '. Verify before use.');
        }
      } };
    }

    function update(next) {
      if (next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          (current && next.revision <= current.revision)) return;
      sheet?.interrupt();
      sheet = null;
      panel.replaceChildren();
      panel.onkeydown = null;
      warning.textContent = '';
      const allowed = ['operator', 'viewer'].includes(next.role) && next.status !== 'denied';
      current = { documentId, revision: next.revision, role: next.role, host: next.host,
        context: 'document', capabilities: { local: next.capabilities?.local === true,
          fixture: next.fixture?.synthetic === true } };
      const problem = !allowed ? 'Access denied. Sign in with an authorized role.'
        : ({ loading: 'Loading catalog…', failed: 'Image lookup failed. Reload the fixture.',
          stale: 'Stale drive list. Reload the fixture.', unavailable: 'Image service unavailable. Reload the fixture.' })[next.status]
        || registry.reason(id('rescan'), current);
      fixture = problem ? null : structuredClone(next.fixture);
      if (problem) {
        choices.forEach(tab => disable(tab, problem));
        warning.textContent = problem;
        history.length = 0;
        return;
      }
      open(next.pane === 'sd' ? 1 : next.pane === 'os' ? 0 : active || 0, true);
    }

    const cancel = () => sheet?.dismiss();
    const changedDevice = () => {
      if (!sheet) return;
      sheet.interrupt();
      open(active, true);
    };
    update(context);
    doc.addEventListener('cancelConfirmation', cancel);
    doc.addEventListener('deviceChanged', changedDevice);
    return { update, destroy() {
      doc.removeEventListener('cancelConfirmation', cancel);
      doc.removeEventListener('deviceChanged', changedDevice);
      cancel();
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, createRegistry, diskReason, resultFor, mount });
  if (node) module.exports = api;
  else root.CCOsImages = api;
})(globalThis);
