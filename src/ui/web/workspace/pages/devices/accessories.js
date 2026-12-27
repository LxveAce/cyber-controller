(function (root) {
  'use strict';

  const operations = ['update', 'backup', 'restore', 'erase', 'wipe'];
  const consequences = {
    'flipper.install': 'Download and verify about 65 MB, then install qFlipper on this computer.',
    'flipper.update': 'Official firmware replaces any custom firmware on the Flipper.',
    'flipper.backup': 'Save internal storage in the selected local folder.',
    'flipper.restore': 'Restoring this backup can overwrite files in internal storage.',
    'flipper.erase': 'Erase internal storage and keep the firmware. Back up first.',
    'flipper.wipe': 'Erase all MCU flash. The Flipper will need a firmware reinstall.',
    'orbic.install': 'Install rayhunter on the Orbic? This adds a background service and reboots the hotspot.',
  };
  const caution = 'Analyzer warnings can be false positives. They do not prove an IMSI catcher is present or identify an operator.';
  const count = n => Number.isSafeInteger(n) && n >= 0 ? n : 'Unknown';
  const nameOf = name => typeof name === 'string' && /^[a-zA-Z0-9_.-]{1,128}$/.test(name)
    && !name.includes('..') && name !== '.' ? name : '';

  function flipperStatus(tools) {
    if (tools?.cli) return 'qFlipper-cli found';
    if (tools?.gui) return 'qFlipper GUI only';
    return tools?.present === false ? 'qFlipper not installed' : 'qFlipper capability unknown';
  }

  function operationReason(data, op) {
    if (data.flipperConnected === false) return 'Disconnected. Connect the Flipper over USB.';
    if (!data.qflipper?.cli) return 'Check qFlipper-cli availability.';
    const ops = data.qflipper.control_ops;
    if (!Array.isArray(ops)) return 'Capability unknown. Check qFlipper again.';
    if (!operations.includes(op) || !ops.some(entry => entry?.op === op)) {
      return 'This qFlipper version does not list the operation.';
    }
    return '';
  }

  function reportDetails(summary) {
    const local = Array.isArray(summary?.timeline);
    const levels = local ? summary.warning_classes : summary?.counts?.by_level;
    const timeline = local ? summary.timeline : [];
    const reports = timeline.filter(entry => entry.kind === 'report');
    const coverage = local
      ? !reports.length ? 'Unknown' : timeline.every(entry => entry.coverage === 'complete' && entry.kind === 'report')
        ? 'Complete' : 'Incomplete'
      : summary?.complete === true ? 'Complete' : summary?.complete === false
        ? 'Incomplete · ' + (summary.coverage || 'Unknown') : 'Unknown';
    const values = ['High', 'Medium', 'Low'].map(key => [key, count(levels?.[key])]);
    const total = local && reports.length && values.every(([, n]) => Number.isInteger(n))
      ? values.reduce((sum, [, n]) => sum + n, 0) : count(summary?.counts?.warnings);
    const facts = [['Warnings', total], ...values];
    if (!local) facts.push(['Informational', count(summary?.counts?.informational)],
      ['Skipped', count(summary?.counts?.skipped)]);
    const intervals = timeline.map(entry => {
      const span = (entry.start || 'Unknown') + ' to ' + (entry.end || 'Unknown');
      if (entry.kind === 'gap') return 'Gap · ' + span;
      return [span, 'rayhunter ' + (entry.daemon_version || 'Unknown'),
        entry.coverage || 'Unknown', ...(entry.coverage_reasons || [])].join(' · ');
    });
    return { coverage, facts, intervals };
  }

  function localHtml(summary, synthetic = false) {
    const { coverage, facts, intervals } = reportDetails(summary);
    const text = [caution, 'Coverage · ' + coverage, ...facts.map(pair => pair.join(' · ')), ...intervals].join('\n');
    return '<!doctype html><meta charset="utf-8"><title>Local rayhunter report</title>' +
      (synthetic ? '<p>Synthetic data</p>' : '') + '<pre>' +
      text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;') + '</pre>';
  }

  function outcome(action, reply) {
    const deviceWrite = !['flipper.backup', 'flipper.install'].includes(action);
    const exit = Number.isInteger(reply?.rc) ? ' (exit ' + reply.rc + ')' : '';
    const result = reply?.ok === true ? 'Tool completed' : reply?.ok === false ? 'Failed' : 'Result unknown';
    return result + exit + '.' + (deviceWrite && reply?.wrote !== false
      ? ' Uncertain write. Verify the device before trying again.' : '');
  }

  function mount(host, context) {
    const { documentId, get, post, pickFolder, openDashboard, saveHtml } = context;
    const doc = host.ownerDocument;
    let current, registry, data, pending, bar, source, report, denied;
    let destroyed = false;
    let sequence = 0;
    const commands = new Map();

    function add(parent, tag, text, className) {
      const node = doc.createElement(tag);
      if (className) node.className = className;
      if (text != null) node.textContent = text;
      parent.append(node);
      return node;
    }

    const page = add(host, 'section', null, 'accessories');
    page.setAttribute('aria-label', 'Devices / Accessories');
    const notice = add(page, 'div', '', 'acc-notice ws-warning');
    notice.setAttribute('role', 'status');
    const panels = add(page, 'div', null, 'acc-panels');

    function panel(title) {
      const section = add(panels, 'section');
      section.setAttribute('aria-label', title);
      const heading = add(section, 'div', null, 'acc-heading');
      add(heading, 'h2', title);
      const status = add(heading, 'span');
      const body = add(section, 'div', null, 'acc-body');
      const log = add(section, 'div', '', 'acc-log');
      log.setAttribute('role', 'status');
      return { status, body, log };
    }

    function buttons(parent, actions) {
      const line = add(parent, 'div', null, 'acc-actions');
      for (const action of actions) {
        const button = add(line, 'button');
        button.type = 'button';
        button.dataset.command = 'accessories.' + action;
        button.onclick = () => invoke(action);
        commands.set(action, button);
      }
    }

    const flipper = panel('Flipper Zero');
    const tool = add(flipper.body, 'strong');
    buttons(flipper.body, ['flipper.status', 'flipper.install']);
    const hint = add(flipper.body, 'p', '', 'ws-secondary');
    buttons(flipper.body, operations.map(op => 'flipper.' + op));
    const orbic = panel('Orbic / rayhunter');
    add(orbic.body, 'strong', 'IMSI-catcher detector');
    buttons(orbic.body, ['orbic.status', 'orbic.refresh', 'orbic.dashboard', 'orbic.snapshot']);
    const live = add(orbic.body, 'div', '', 'ws-data');
    const conflict = add(orbic.body, 'p', '', 'ws-warning');
    const installer = add(orbic.body, 'p', '', 'ws-secondary');
    buttons(orbic.body, ['orbic.install']);

    const review = add(page, 'section');
    review.setAttribute('aria-label', 'Recording report');
    const row = add(review, 'div', null, 'acc-heading');
    add(row, 'h2', 'Recording report');
    const recordings = add(row, 'select');
    recordings.setAttribute('aria-label', 'Recording');
    recordings.onchange = () => {
      source = recordings.value;
      report = null;
      render();
    };
    buttons(row, ['orbic.report', 'orbic.export']);
    const details = add(review, 'div', null, 'acc-body');
    const results = add(details, 'div');
    add(details, 'p', caution, 'ws-secondary');
    const run = add(page, 'div');

    function selectedName() {
      return nameOf(source === 'local' ? data.localReport?.name : data.live?.recording_name);
    }

    function reportView() {
      recordings.replaceChildren();
      if (nameOf(data.localReport?.name)) add(recordings, 'option', 'Local report · ' + data.localReport.name).value = 'local';
      if (nameOf(data.live?.recording_name)) add(recordings, 'option', 'Orbic · ' + data.live.recording_name).value = 'device';
      if (!recordings.length) add(recordings, 'option', 'No recording').value = '';
      recordings.value = source;
      recordings.disabled = !!pending || recordings.length < 2;
      results.replaceChildren();
      if (!report) {
        results.textContent = selectedName() ? 'Choose Report to review this recording.'
          : 'Open a saved report or use Live view to select a recording.';
        return;
      }
      const { coverage, facts, intervals } = reportDetails(report);
      const list = add(results, 'dl');
      for (const [key, value] of [['Coverage', coverage], ...facts]) {
        const pair = add(list, 'div');
        add(pair, 'dt', key, 'ws-secondary');
        add(pair, 'dd', value, value === 'Unknown' || String(value).startsWith('Incomplete') ? 'ws-warning' : '');
      }
      for (const line of intervals) add(results, 'div', line, line.startsWith('Gap') ? 'ws-warning' : 'ws-data');
    }

    function reason(action) {
      const id = 'accessories.' + action;
      const blocked = registry.reason(id, current);
      if (blocked) return blocked;
      if (pending || bar?.active) return 'Wait for the current request.';
      if (action === 'orbic.report' || action === 'orbic.export') {
        if (!selectedName()) return 'Choose a recording first.';
        if (action === 'orbic.export' && !saveHtml) return 'HTML download unavailable.';
        if (source === 'local') return data.localReport?.summary ? '' : 'Local report unavailable.';
      }
      if (current.connected === false) return 'Reconnect to check the accessory.';
      if (Object.hasOwn(consequences, action)) {
        if (!post || !context.stopAll) return 'Device handler unavailable.';
        if (action === 'flipper.install') return data.qflipper?.can_provision === true
          ? '' : 'Automatic installation unavailable. Check qFlipper.';
        if (action === 'orbic.install') return data.rayhunter?.installer_present === true ||
          data.rayhunter?.can_provision === true ? '' : 'Installer availability unknown. Check status.';
        if (['flipper.backup', 'flipper.restore'].includes(action) && !pickFolder) return 'Folder picker unavailable.';
        return operationReason(data, action.split('.')[1]);
      }
      if (action === 'orbic.dashboard' || action === 'orbic.snapshot') {
        if (data.rayhunter?.status?.running !== true) return 'Check that rayhunter is running.';
        if (action === 'orbic.dashboard') return openDashboard ? '' : 'Dashboard unavailable.';
      }
      return get ? '' : 'Status reader unavailable.';
    }

    function render() {
      notice.textContent = [current.synthetic && 'Synthetic data · No hardware or network access.',
        denied && 'Access denied. Reopen Accessories with permission.',
        current.connected === false && 'Disconnected · Snapshot frozen. Local reports remain available.']
        .filter(Boolean).join(' ');
      panels.hidden = review.hidden = denied;
      if (denied) {
        for (const node of [tool, hint, live, conflict, installer, results, recordings, flipper.status, orbic.status]) {
          node.replaceChildren();
        }
        return;
      }
      const { qflipper, flipperConnected, rayhunter, live: reading } = data;
      flipper.status.textContent = flipperConnected === true ? 'USB connected' :
        flipperConnected === false ? 'Disconnected' : 'USB link unknown';
      flipper.status.className = flipperConnected === true ? '' : 'ws-warning';
      tool.textContent = flipperStatus(qflipper) + (qflipper?.source ? ' · ' + qflipper.source : '');
      hint.textContent = !qflipper?.cli && qflipper?.can_provision === false
        ? 'Install qFlipper-cli on this computer and make it available on PATH.'
        : !Array.isArray(qflipper?.control_ops)
          ? 'Capabilities unknown. Check qFlipper to refresh the available actions.'
          : 'qFlipper finds the device over USB. Watch its screen for prompts.';
      const status = rayhunter?.status;
      orbic.status.textContent = status?.running === true ? 'Running · ' + (status.version || 'Version unknown')
        : status?.reachable === true ? 'Reachable' : status?.reachable === false ? 'Disconnected' : 'Unknown';
      orbic.status.className = status?.running === true ? '' : 'ws-warning';
      live.textContent = reading ? ['Transport ' + (reading.transport || 'Unknown'),
        reading.recording === 'recording' ? 'Recording' : reading.recording === 'stopped' ? 'Not recording' : 'Recording unknown',
        'Battery ' + (reading.battery?.level ?? 'Unknown')].join(' · ') : '';
      conflict.textContent = rayhunter?.conflict?.conflict
        ? 'Another network shares the Orbic subnet. The address may reach a different device.' : '';
      const setup = rayhunter?.installer_present === true ? 'Installer ready.'
        : rayhunter?.can_provision === true ? 'Installer downloads on first use.' : 'Installer availability unknown.';
      installer.textContent = (status ? setup : 'Check status contacts the Orbic at 192.168.1.1.') +
        ' A reachable service does not prove capture. Capture needs a deactivated SIM and live traffic.';
      reportView();
      for (const [action, button] of commands) {
        const item = registry.commands.find(entry => entry.id === button.dataset.command);
        button.hidden = !item || !item.roles.includes(current.role) || !item.hosts.includes(current.host)
          || (action === 'orbic.status' && !!rayhunter) || (action === 'orbic.refresh' && !rayhunter)
          || (action === 'flipper.install' && !!qflipper?.cli);
        if (button.hidden) continue;
        const risk = item.confirmation === 'required' ? ' · ' + item.dangerClass.join(' · ') : '';
        button.textContent = item.label + risk;
        button.className = risk ? 'ws-danger' : '';
        const why = reason(action);
        button.disabled = Boolean(why);
        button.title = why || consequences[action] || '';
        button.setAttribute('aria-description', button.title);
      }
    }

    function resolve(action, request) {
      const id = 'accessories.' + action;
      return registry.resolve({ id, request, documentId, revision: current.revision,
        registryRevision: registry.revision }, current);
    }

    function clearRun() {
      bar?.destroy();
      bar = null;
      run.replaceChildren();
    }

    function prepare(action, path, log) {
      const op = action.split('.')[1];
      const install = op === 'install';
      const hotspot = action === 'orbic.install';
      const inputs = hotspot ? { admin_password: '' } : install ? {} : path ? { op, path } : { op };
      const item = resolve(action, inputs);
      const fields = [];
      if (!install) fields.push({ id: 'op', label: 'Operation', options: [op] });
      if (path) fields.push({ id: 'path', label: 'Selected folder', private: true, required: true });
      if (hotspot) fields.push({ id: 'admin_password', label: 'Orbic admin password', private: true, required: true });
      const target = hotspot ? 'Orbic RC400L' : install ? 'This computer' : 'Flipper Zero over USB';
      const scope = current.synthetic ? 'Simulation only' : item.label;
      const consequence = consequences[action] + (hotspot && conflict.textContent ? ' ' + conflict.textContent : '');
      const title = add(run, 'h2', item.label, 'acc-heading');
      const binding = current;
      let submittedPassword = false;
      const adapter = {
        validate({ inputs }) {
          return current === binding && !submittedPassword && !reason(action) && resolve(action, inputs) === item &&
            (!path || inputs.path === path);
        },
        async submit({ inputs, consent, revision }) {
          if (!consent || current !== binding || resolve(action, inputs) !== item) return;
          submittedPassword = hotspot;
          const key = { documentId, revision, runId: documentId + '-' + revision + '-' + (++sequence) };
          const url = hotspot ? '/api/rayhunter/install' : install ? '/api/qflipper/install' : '/api/qflipper/control';
          const request = !install && op !== 'backup' ? { ...inputs, confirm: true } : inputs;
          const active = bar;
          active.update({ ...key, state: 'running', startedAt: Date.now() });
          log.textContent = hotspot ? 'Installing rayhunter…' : install ? 'Downloading and verifying qFlipper…'
            : 'Running ' + op + '… Watch the Flipper screen for prompts.';
          render();
          try {
            const reply = await post(url, request);
            if (bar !== active) return;
            if (!install && reply?.op !== op) throw Error('Unmatched operation');
            if (Array.isArray(reply?.log)) {
              for (const line of reply.log) {
                const bytes = new TextEncoder().encode(line + '\n');
                active.append({ ...key, channel: 'stdout', bytes });
              }
            }
            log.textContent = item.label + ' · ' + outcome(action, reply);
            active.update({ ...key, state: reply?.ok === true ? 'completed' : 'failed', exit: reply?.rc ?? null });
          } catch (error) {
            if (bar !== active) return;
            if (error?.status === 401 || error?.status === 403) return deny();
            log.textContent = error?.status === 409 ? 'Device busy or unavailable. Check status.'
              : error?.status === 428 ? 'Confirmation required. Review the request again.'
              : outcome(action);
            active.update({ ...key, state: 'failed' });
          } finally {
            if (bar === active) {
              for (const field of run.querySelectorAll('input[type="password"]')) field.value = '';
              render();
            }
          }
        },
        cancel() {
          log.textContent = 'Waiting for the tool. An interrupted write can leave the device unusable.';
        },
      };
      bar = root.CCRunBar.mount(run, {
        documentId, revision: current.revision, descriptor: { ...item, fields, consequence }, inputs,
        context: { scope, objects: [target], device: target }, adapter,
        stopAll: context.stopAll, copy: context.copy, save: context.save,
        onEvent(event) {
          if (submittedPassword && event.type === 'requestChanged') {
            run.querySelector('.rb-form input').value = '';
          }
          context.emit?.(event);
        },
      });
      title.scrollIntoView({ block: 'nearest' });
      if (hotspot) {
        const password = run.querySelector('input[type="password"]');
        password.addEventListener('input', () => { submittedPassword = false; }, true);
        password.focus();
      } else bar.start();
    }

    function deny() {
      denied = true;
      data = {};
      report = pending = null;
      clearRun();
      flipper.log.textContent = orbic.log.textContent = '';
      render();
    }

    async function invoke(key) {
      const action = key.replace(/^accessories\./, '');
      if (destroyed || denied || !commands.has(action) || commands.get(action).hidden || reason(action)) return;
      const isTool = action.startsWith('flipper.');
      const log = isTool ? flipper.log : orbic.log;
      const ticket = {};
      const opener = commands.get(action);
      const returnFocus = doc.activeElement === opener;
      pending = ticket;
      clearRun();
      render();
      try {
        if (Object.hasOwn(consequences, action)) {
          let path;
          if (['flipper.backup', 'flipper.restore'].includes(action)) {
            const confirmation = WorkspaceRoutes.confirmationSignal(doc);
            path = await pickFolder(action.split('.')[1]);
            if (pending !== ticket) return;
            if (confirmation.aborted || !path) {
              log.textContent = 'Folder selection cancelled.';
              return;
            }
          }
          pending = null;
          render();
          if (returnFocus) opener.focus();
          try {
            prepare(action, path, log);
          } catch {
            clearRun();
            log.textContent = 'Request unavailable. Check the command and access settings.';
          }
          return;
        }
        const name = selectedName();
        const recording = action === 'orbic.report' || action === 'orbic.export';
        const item = resolve(action, recording ? { name } : {});
        log.textContent = item.label + '…';
        if (action === 'orbic.dashboard') {
          await openDashboard({ documentId, revision: current.revision });
        } else if (recording) {
          const confirmation = WorkspaceRoutes.confirmationSignal(doc);
          const exportHtml = action === 'orbic.export';
          const path = exportHtml ? 'export' : 'report';
          const summary = source === 'local' ? data.localReport.summary
            : await get('/api/rayhunter/' + path + '?name=' + encodeURIComponent(name));
          if (pending !== ticket) return;
          if (!exportHtml) {
            if (!summary?.counts && !Array.isArray(summary?.timeline)) throw Error('Missing report');
            report = summary;
          } else {
            if (confirmation.aborted) {
              log.textContent = 'Export cancelled.';
              return;
            }
            const html = source === 'local' ? localHtml(summary, current.synthetic) : summary?.html;
            if (typeof html !== 'string' || !html.trim()) throw Error('Missing HTML');
            await saveHtml('rayhunter-report.html', html);
          }
        } else if (isTool) {
          const tools = await get('/api/qflipper');
          if (pending !== ticket) return;
          data.qflipper = tools;
        } else {
          const snapshot = action === 'orbic.snapshot';
          const reply = await get(snapshot ? '/api/rayhunter/snapshot' : '/api/rayhunter');
          if (pending !== ticket) return;
          if (snapshot) data.live = reply;
          else {
            data.rayhunter = reply;
            data.live = null;
          }
          if (source !== 'local') report = null;
        }
        if (pending === ticket) log.textContent = item.label + (current.synthetic ? ' · Simulation complete.' : ' · Complete.');
      } catch (error) {
        if (pending !== ticket) return;
        if (error?.status === 401 || error?.status === 403) return deny();
        if (isTool) data.qflipper = null;
        if (['orbic.status', 'orbic.refresh'].includes(action)) data.rayhunter = null;
        if (['orbic.status', 'orbic.refresh', 'orbic.snapshot'].includes(action)) {
          data.live = null;
          if (source === 'device') report = null;
        }
        if (action === 'orbic.report') report = null;
        log.textContent = commands.get(action).textContent + ' unavailable. Try again.';
      } finally {
        if (pending === ticket) {
          pending = null;
          render();
          if (returnFocus && doc.activeElement === doc.body) {
            const replacement = data.rayhunter ? 'orbic.refresh' : 'orbic.status';
            (opener.hidden ? commands.get(replacement) : opener).focus();
          }
        }
      }
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          current && next.revision <= current.revision) return;
      pending = null;
      clearRun();
      current = { ...next, context: 'document', capabilities: { ...next.capabilities } };
      registry = next.registry || context.registry;
      denied = !registry?.commands.some(item => item.page === 'accessories' &&
        item.roles.includes(current.role) && item.hosts.includes(current.host));
      data = denied ? {} : structuredClone(next.accessories || {});
      source = nameOf(data.localReport?.name) ? 'local' : 'device';
      report = null;
      flipper.log.textContent = orbic.log.textContent = '';
      render();
    }

    const dismiss = () => bar?.dismiss();
    doc.addEventListener('cancelConfirmation', dismiss);
    update(context);
    return { update, invoke, cancelConfirmation: dismiss, destroy() {
      destroyed = true;
      pending = null;
      doc.removeEventListener('cancelConfirmation', dismiss);
      clearRun();
      page.remove();
    } };
  }

  const api = Object.freeze({ version: 1, mount, operationReason, flipperStatus, reportDetails, localHtml, outcome });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCAccessories = api;
})(globalThis);
