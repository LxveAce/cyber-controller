(function (root, factory) {
  'use strict';
  if (typeof module === 'object' && module.exports) module.exports = factory(require('../../kit/run-bar.js'));
  else root.CCFirmwareJobs = factory(root.CCRunBar);
})(globalThis, function (runBar) {
  'use strict';

  const operations = {
    flash: ['/api/flash', 'flash_progress', 'Flash'],
    backup: ['/api/backup', 'backup_progress', 'Backup'],
    erase: ['/api/erase', 'erase_progress', 'Erase Flash'],
    detect: ['/api/board/cyd', 'cyd_progress', 'Detect board (CYD)'],
  };
  const modes = { '': 'Profile mode', app: 'App only', full: 'Full boot chain' };
  const active = job => ['requested', 'running', 'stopping'].includes(job.state);
  const text = value => typeof value === 'string' && value.trim() ? value : '';
  const target = plan => plan.request.port || plan.backend + ' (no port)';
  const uncertain = 'Uncertain write. Check the board before retrying.';

  function result(kind, data) {
    const completed = status => ({ state: 'completed', status });
    const failed = status => ({ state: 'failed', status });
    if (data.busy === true) return failed('Busy. This job did not start.');
    const stopped = data.stopped === 'cancelled';
    const interrupted = { state: 'interrupted', status: 'Cancelled' };
    if (kind === 'backup') {
      if (stopped) return interrupted;
      return data.success === true ? completed('Backup saved · ' + (text(data.name) || 'Name unknown'))
        : failed('Backup failed. Check the output.');
    }
    if (kind === 'detect') {
      if (data.firmware_changed !== true) return failed('Detection inconclusive. ' + uncertain);
      const found = data.status === 'cyd' ? text(data.label) || text(data.variant) :
        data.status === 'not_cyd' ? 'No CYD display reported' : '';
      return completed((found || 'Panel unknown') + '. Probe replaced firmware. Flash working firmware again.');
    }
    if (kind === 'erase' && data.success === true && !stopped) {
      return completed('Erase tool finished. Board contents unverified.');
    }
    if (data.success === true && data.wrote === true && !stopped) {
      if (data.verified === true) return completed('Flashed and verified');
      if (data.chip === '') return completed('Tool finished. Board contents unverified.');
      return completed('Write finished. Board unverified.');
    }
    if (data.success === false && data.verified !== true &&
        (kind === 'erase' ? data.started === false : data.wrote === false)) {
      if (stopped) return { ...interrupted, status: 'Cancelled. Nothing was written.' };
      if (kind === 'flash' && text(data.message)) return failed(data.message);
      return failed(data.choose_from?.length ? 'Choose a matching build. Nothing was written.' :
        'Nothing was written.');
    }
    return stopped ? { ...interrupted, status: 'Cancelled. ' + uncertain } : failed(uncertain);
  }

  function retry(job) {
    const d = job?.final;
    const request = job?.request;
    if (job?.kind !== 'flash' || d?.success !== false || d.wrote !== false || d.verified === true || d.stopped ||
        !request.variant || !['app', 'full'].includes(d.try_mode) || d.try_mode === request.mode) return null;
    return { ...request, mode: d.try_mode };
  }

  function createJobs(post, changed = () => {}) {
    const rows = [];
    const encoder = new TextEncoder();

    function finish(job, outcome) {
      Object.assign(job, outcome, { early: null });
      changed(job);
    }

    function lost(job) {
      finish(job, { state: 'state unknown', status: 'Progress lost. ' +
        (job.kind === 'backup' ? 'Backup outcome unknown.' : uncertain) });
    }

    function apply(job, data) {
      if (!active(job) || job.id !== (job.kind === 'flash' ? data.flash : data.work)) return;
      if (text(data.message)) {
        job.stream.append({ channel: 'stdout', bytes: encoder.encode(data.message + '\n') });
        if (/wrong boot mode|failed to connect|no serial data received/i.test(data.message)) job.boot = true;
      }
      // Failure events carry a synthetic zero, not a measurement of bytes on the board.
      if ((!data.done || data.success === true) && Number.isFinite(data.percent) &&
          data.percent >= 0 && data.percent <= 100) job.percent = data.percent;
      if (data.done === true || data.busy === true) {
        job.final = data;
        const outcome = result(job.kind, data);
        if (job.backend === 'uf2' && data.success === true && data.wrote === true && data.verified !== true) {
          outcome.status = 'File copied. Board acceptance unknown.';
        }
        finish(job, outcome);
      } else changed(job);
    }

    function receive(name, event) {
      for (const job of rows) {
        if (!active(job) || event?.port !== target(job)) continue;
        const flash = job.kind === 'flash';
        if (name !== operations[job.kind][1] && !(flash && name === 'flash_busy')) continue;
        if (flash && event.profile !== job.request.profile_id) continue;
        if (!text(flash ? event.flash : event.work)) continue;
        const data = name === 'flash_busy' ? { ...event, busy: true } : event;
        if (job.early) job.early.push(data);
        else apply(job, data);
      }
    }

    async function start(plan) {
      const { kind, request } = plan;
      const job = { ...plan, id: '', early: [], stream: runBar.rawStream(), percent: null,
        state: 'requested', status: 'Starting' };
      rows.push(job);
      changed(job);
      let reply;
      try {
        reply = await post(operations[kind][0], request);
      } catch (error) {
        if (!active(job)) return;
        if (error?.status >= 400 && error.status < 500 && error.status !== 408) {
          finish(job, { state: 'failed', status: 'Request refused. Check the port and build.' });
        } else lost(job);
        return;
      }
      if (!active(job)) return;
      const id = kind === 'flash' ? reply?.flash : reply?.work;
      if (!text(id) || reply.port !== request.port ||
          (kind === 'flash' && reply.profile !== request.profile_id)) return lost(job);
      const early = job.early;
      Object.assign(job, { id, early: null, state: 'running', status: 'Running' });
      changed(job);
      for (const data of early) apply(job, data);
    }

    async function cancel(job) {
      if (!rows.includes(job) || job.state !== 'running' || !job.id || job.kind === 'detect') return;
      const { port } = job.request;
      job.state = 'stopping';
      job.status = 'Requesting a safe stop';
      changed(job);
      let reply;
      try {
        reply = await post('/api/cancel', { port, work: job.id });
      } catch (error) {
        reply = { error: error?.error || error };
      }
      if (job.state !== 'stopping') return;
      if (reply?.port === port && reply.work === job.id && reply.cancel_requested === true) {
        job.status = 'Stop requested. Waiting for the final result.';
      } else {
        job.state = 'running';
        job.status = reply?.error === 'confirm_required' ? 'Write continues. Interrupting it could prevent startup.' :
          reply?.error === 'cannot_stop' ? 'Cannot stop safely. Keep the board connected.' :
          reply?.error === 'not_running' ? 'No matching job. Wait for the final result.' :
          'Stop unconfirmed. Check progress or try again.';
      }
      changed(job);
    }

    return { rows, start, receive, cancel, interrupt() { rows.filter(active).forEach(lost); } };
  }

  function mount(host, context) {
    const { documentId, socket, get, post, emit } = context;
    const doc = host.ownerDocument;
    const listeners = new AbortController();
    const controls = new Map();
    const queue = [];
    let current, jobs, selected, review, batch;
    let devices = [], profiles = [], loading = false, custom = false;
    let following = true, generation = 0, chipRequest = 0;
    const id = action => 'firmware-jobs.' + action;
    const descriptor = action => current.registry.commands.find(c => c.id === id(action));
    const profile = () => profiles.find(row => row.name === firmware.value);
    const device = name => devices.find(d => d.port === name);
    // The name the app gives the board on a port, which changes with the board there. A start
    // sends it, so another board put on the port after the review gets nothing.
    const boardOf = d => text(d?.board) || text(d?.id);
    const identity = d => d && JSON.stringify([d.id, boardOf(d), d.port, d.serial_number]);
    const stamp = () => ({ documentId, revision: current.revision, registryRevision: current.registry.revision });
    const online = () => current.connected !== false && socket?.connected === true;
    const available = () => !current.denied && !current.registry.reason(id('refresh'), current);

    function add(parent, tag, words = '', style = '') {
      const node = doc.createElement(tag);
      node.textContent = words;
      if (style) node.className = style;
      parent.append(node);
      return node;
    }

    function line(parent) {
      return add(parent, 'div', '', 'fj-line');
    }

    function control(parent, key, alias) {
      const button = add(parent, 'button');
      button.type = 'button';
      button.onclick = () => invoke(key, button);
      controls.set(button, { key, alias });
      return button;
    }

    function field(parent, label) {
      const select = add(add(parent, 'label', label, 'fj-field'), 'select');
      select.setAttribute('aria-label', label);
      return select;
    }

    function options(select, entries, value = '') {
      select.replaceChildren();
      for (const [key, label] of entries) add(select, 'option', label).value = key;
      select.value = entries.some(([key]) => key === value) ? value : '';
    }

    const pane = add(host, 'section', '', 'firmware-jobs');
    pane.setAttribute('aria-label', 'Firmware jobs');
    const notice = add(pane, 'div', '', 'fj-notice ws-warning');
    notice.setAttribute('role', 'status');
    const body = add(pane, 'div');
    const title = add(body, 'h2', 'Firmware');
    const setup = add(body, 'div', '', 'fj-inset');
    const form = line(setup);
    const port = field(form, 'Port');
    const firmware = field(form, 'Firmware Profile');
    const variant = field(form, 'Board / variant');
    const mode = field(form, 'Write mode');
    options(mode, Object.entries(modes));
    const tools = line(setup);
    for (const key of ['refresh', 'browse', 'chip', 'detect', 'backup', 'erase']) control(tools, key);
    const detected = add(tools, 'span', 'Detected: Unknown', 'ws-secondary');
    const warning = add(setup, 'div', '', 'ws-warning');
    const bar = line(setup);
    const literal = add(bar, 'input', '', 'ws-data');
    literal.setAttribute('aria-label', 'Flash request');
    control(bar, 'copy');
    control(bar, 'history');
    control(bar, 'flash', 'Run');
    const actions = line(setup);
    control(actions, 'flash');
    control(actions, 'add');
    const protection = add(setup, 'details');
    add(protection, 'summary', "Dead Man's Switch");
    control(line(protection), 'provision');
    add(protection, 'p', 'Open Protection to review setup and provision a host-side guardcfg bundle separately. Flash does not install the gate.');
    const split = add(body, 'div', '', 'fj-split');
    const left = add(split, 'section');
    add(left, 'h2', 'Firmware queue');
    const batchArea = add(left, 'div', '', 'fj-inset');
    const pick = field(batchArea, 'Firmware to queue');
    const addRow = line(batchArea);
    control(addRow, 'add', 'Add to Queue');
    const steps = add(batchArea, 'ol');
    steps.setAttribute('aria-label', 'Queued firmware jobs');
    const queueStatus = add(batchArea, 'div', '', 'ws-secondary');
    queueStatus.setAttribute('role', 'status');
    const buttons = line(batchArea);
    for (const key of ['queue', 'clear', 'stop']) control(buttons, key);
    const right = add(split, 'section');
    add(right, 'h2', 'Board jobs');
    const cards = add(right, 'div', '', 'fj-inset');
    const output = add(body, 'section');
    add(output, 'h2', 'Flash output');
    const details = add(output, 'div', '', 'fj-inset');
    const summary = add(details, 'div', '', 'ws-data');
    const advice = add(details, 'div', '', 'ws-warning');
    const logBar = line(details);
    add(logBar, 'h3', 'Flash Log');
    const search = add(logBar, 'input');
    search.setAttribute('aria-label', 'Find in flash log');
    for (const key of ['find', 'pause', 'save', 'retry', 'cancel']) control(logBar, key);
    const log = add(details, 'textarea', '', 'ws-raw');
    log.readOnly = true;
    log.setAttribute('aria-label', 'Flash terminal');

    const dialog = add(pane, 'dialog');
    const header = line(dialog);
    const emergency = add(header, 'button', 'STOP ALL', 'emergency');
    const heading = add(header, 'h2');
    const scope = add(dialog, 'p', '', 'ws-data');
    const consequence = add(dialog, 'p', '', 'ws-warning');
    const decisions = line(dialog);
    const dismiss = add(decisions, 'button', 'Cancel');
    const accept = add(decisions, 'button');
    function close() {
      if (!review) return;
      const { opener } = review;
      review = null;
      dialog.close();
      scope.textContent = heading.textContent = consequence.textContent = '';
      opener?.focus();
    }
    dismiss.onclick = close;
    dialog.oncancel = e => { e.preventDefault(); close(); };
    function pauseQueue() {
      close();
      if (batch) {
        batch = null;
        queueStatus.textContent = 'Queue paused. Review the remaining jobs before continuing.';
      }
    }
    emergency.onclick = () => {
      pauseQueue();
      if (context.requestStop) context.requestStop();
      else doc.getElementById('stop-all')?.click();
    };
    doc.addEventListener('cancelConfirmation', pauseQueue, { signal: listeners.signal });

    function draft() {
      const row = profile();
      const request = { port: row?.port === 'none' ? '' : port.value, profile_id: firmware.value,
        variant: variant.value, mode: mode.value };
      if (row?.why === 'not shown') request.unproven = true;
      const board = request.port && boardOf(device(request.port));
      if (board) request.board = board;
      return { kind: 'flash', request, identity: identity(device(request.port)), backend: row?.backend,
        caution: [row?.danger, row?.reason].filter(Boolean).join(' · ') };
    }

    function chooseProfile(name, build = '') {
      firmware.value = pick.value = name;
      const builds = profile()?.boards || [];
      options(variant, [['', 'Auto'], ...builds.filter(b => text(b.name)).map(b =>
        [b.name, [b.name, b.chip].filter(Boolean).join(' · ')])], build);
    }

    function edit() {
      close();
      custom = false;
      literal.value = JSON.stringify(draft().request);
      sync();
    }
    port.onchange = () => {
      chipRequest++;
      detected.textContent = 'Detected: Unknown';
      edit();
    };
    mode.onchange = variant.onchange = edit;
    firmware.onchange = pick.onchange = e => { chooseProfile(e.target.value); edit(); };
    literal.oninput = () => {
      close();
      custom = true;
      let request;
      try { request = JSON.parse(literal.value); } catch { sync(); return; }
      const row = profiles.find(p => p.name === request?.profile_id);
      if (row && (row.port === 'none' ? request.port === '' : device(request.port)) &&
          (request.variant === '' || row.boards?.some(b => b.name === request.variant)) &&
          typeof request.mode === 'string' && Object.hasOwn(modes, request.mode)) {
        const allowed = ['port', 'profile_id', 'variant', 'mode'];
        if (row.why === 'not shown') allowed.push('unproven');
        const board = request.port && boardOf(device(request.port));
        if (board) allowed.push('board');
        if (Object.keys(request).length === allowed.length && allowed.every(k => Object.hasOwn(request, k)) &&
            (row.why !== 'not shown' || request.unproven === true) && (!board || request.board === board)) {
          if (port.value !== request.port) {
            chipRequest++;
            detected.textContent = 'Detected: Unknown';
          }
          port.value = request.port;
          chooseProfile(row.name, request.variant);
          mode.value = request.mode;
          custom = false;
        }
      }
      sync();
    };

    function blocked(plan) {
      const { request } = plan;
      const d = device(request.port);
      if (request.port && (!d || identity(d) !== plan.identity)) return 'Port changed. Select the board again.';
      if (d?.busy || d?.owner) return 'Busy · ' + (d.owner || 'Owner unknown');
      if (jobs.rows.some(j => active(j) && target(j) === target(plan))) return 'A job owns this board.';
      if (plan.kind !== 'flash') return '';
      const row = profiles.find(p => p.name === request.profile_id);
      if (!row) return 'Choose a firmware profile.';
      if (!request.port && row.port !== 'none') return 'Choose a port.';
      if (row.backend !== plan.backend || (row.port === 'none') !== !request.port ||
          [row.danger, row.reason].filter(Boolean).join(' · ') !== plan.caution ||
          (request.variant && !row.boards?.some(b => b.name === request.variant))) {
        return 'Build changed. Select it again.';
      }
      return row.why === 'not shown' ? '' : row.reason || '';
    }

    function reason(key, index) {
      const why = current.registry.reason(id(key), current);
      if (why) return why;
      if (descriptor(key).handler !== id(key)) return 'Command handler unavailable.';
      if (['find', 'pause', 'save'].includes(key)) {
        if (key === 'save' && !context.save) return 'Log saving unavailable in this host.';
        return selected?.id ? '' : 'Select a submitted job.';
      }
      if (key === 'history') return selected?.kind === 'flash' ? '' : 'Select a flash job.';
      if (key === 'copy') return custom ? 'Correct the request first.' : '';
      if (['clear', 'up', 'down', 'add', 'queue'].includes(key) && batch) return 'Queue running.';
      if (key === 'clear') return queue.length ? '' : 'Queue empty.';
      if (key === 'up') return index > 0 ? '' : 'First job.';
      if (key === 'down') return index < queue.length - 1 ? '' : 'Last job.';
      if (loading || current.connected === false) return loading ? 'Loading…' : 'Reconnect first.';
      if (key === 'refresh') return get ? '' : 'Refresh unavailable.';
      if (key === 'browse') return context.chooseProfile ? '' : 'Local profile chooser unavailable.';
      if (key === 'provision') return emit || (context.router && context.navigate) ? '' : 'Protection unavailable.';
      if (key !== 'add' && (!post || (key !== 'chip' && !online()))) return 'Reconnect for progress.';
      if (key === 'cancel' || key === 'stop') {
        const job = key === 'stop' ? batch?.job : selected;
        return job?.state === 'running' && job.kind !== 'detect' ? '' : 'No running job can be stopped.';
      }
      if (current.hidden || current.actionable === false) return 'Select a visible device.';
      if (key === 'queue') return current.registry.reason(id('flash'), current) ||
        (queue.length ? queue.map(blocked).find(Boolean) || '' : 'Add a job first.');
      if (key === 'retry') {
        if (!retry(selected)) return 'No alternate mode offered for this build.';
        if (selected.request.port !== draft().request.port) return 'Select the original port.';
        return blocked(selected);
      }
      if (key === 'flash' || key === 'add') return custom ? 'Custom request. Check the fields.' : blocked(draft());
      if (!port.value) return 'Choose a port.';
      return blocked({ kind: key, request: { port: port.value }, identity: identity(device(port.value)) });
    }

    function sync() {
      const row = profile();
      title.textContent = 'Firmware' + (row?.danger ? ' · ' + row.danger : '');
      warning.textContent = [reason('flash'), row?.reason, row?.port === 'none' &&
        'The tool finds its own device. The selected port is left alone.'].filter(Boolean)
        .filter((s, i, all) => all.indexOf(s) === i).join(' ');
      for (const [button, { key, alias, index }] of controls) {
        const item = descriptor(key);
        const why = reason(key, index);
        const badge = item?.confirmation === 'required' ? ' · ' + item.dangerClass.join(' · ') : '';
        const label = key === 'pause' && !following ? 'Resume scroll' : alias || item?.label;
        button.textContent = (label || 'Unavailable') + badge;
        button.classList.toggle('ws-danger', !!badge);
        button.disabled = !!why;
        button.title = why || item.label;
        button.setAttribute('aria-description', button.title);
      }
    }

    function describe(plan) {
      const r = plan.request;
      return [target(plan), r.profile_id || operations[plan.kind][2], r.variant || (r.profile_id && 'Auto'),
        modes[r.mode], plan.caution].filter(Boolean).join(' · ');
    }

    function showQueue() {
      for (const button of steps.querySelectorAll('button')) controls.delete(button);
      steps.replaceChildren();
      queue.forEach((plan, index) => {
        const item = add(steps, 'li');
        const row = line(item);
        add(row, 'span', describe(plan));
        for (const key of ['up', 'down']) controls.get(control(row, key)).index = index;
      });
      if (!batch) queueStatus.textContent = queue.length ? queue.length + ' ready. Review the order.' : 'Queue empty.';
      sync();
    }

    function showOutput() {
      const job = selected;
      if (!job) {
        summary.textContent = 'Select a board job to inspect its output.';
        advice.textContent = log.value = '';
        return;
      }
      const d = job.final;
      summary.textContent = [job.id || 'ID unknown', job.badge, job.state, JSON.stringify(job.request),
        d?.mode && 'Mode · ' + d.mode, d?.chip, d?.release, d?.backup_name].filter(Boolean).join(' · ');
      advice.textContent = [job.status, d?.not_read && 'Read result · ' + d.not_read,
        (d?.not_read === 'no answer' || (job.boot && !d?.success)) &&
          'Check the USB cable and port. For manual download mode, hold BOOT, tap EN/RST and release BOOT when connected.',
        d?.try_mode && 'Suggested mode · ' + (modes[d.try_mode] || 'Unknown'),
        d?.try_mode && !job.request.variant && 'Choose an exact build before retrying.',
        Array.isArray(d?.choose_from) && d.choose_from.length &&
          'Available builds · ' + d.choose_from.map(b => b.name || b).join(', '),
        d?.not_asked, d?.wait_until && 'Retry after ' + d.wait_until].filter(Boolean).join(' ');
      const top = log.scrollTop;
      log.value = Array.from({ length: job.stream.length }, (_, i) => job.stream.at(i).text).join('');
      log.scrollTop = following ? log.scrollHeight : top;
    }

    function select(job) {
      selected = job;
      for (const row of jobs.rows) row.button.setAttribute('aria-pressed', String(row === job));
      showOutput();
      sync();
    }

    function changed(job) {
      if (listeners.signal.aborted || !jobs.rows.includes(job)) return;
      if (!job.button) {
        if (jobs.rows.length === 1) cards.replaceChildren();
        const entry = add(cards, 'article');
        const row = line(entry);
        job.button = add(row, 'button', describe(job));
        job.button.onclick = () => select(job);
        job.meter = add(row, 'progress');
        job.meter.max = 100;
        job.meter.setAttribute('aria-label', describe(job));
        job.percentText = add(row, 'span', '', 'ws-data ws-number');
        job.note = add(entry, 'div');
        job.note.setAttribute('role', 'status');
        if (batch && job.queued) batch.job = job;
        select(job);
      }
      if (job.percent !== null) job.meter.value = job.percent;
      job.percentText.textContent = job.percent === null ? 'Unknown' : job.percent + '%';
      job.note.textContent = [job.id, job.status].filter(Boolean).join(' · ');
      job.note.className = job.status === 'Flashed and verified' ? 'ws-valid' : active(job) ? '' : 'ws-warning';
      if (review?.job === job && !active(job)) close();
      if (selected === job) showOutput();
      if (batch?.job === job && !active(job)) {
        if (job.state === 'completed' && job.final?.verified === true) next();
        else pauseQueue();
      }
      sync();
    }

    function next() {
      if (!queue.length) {
        batch = null;
        queueStatus.textContent = 'Queue finished. Review each result.';
        return;
      }
      if (!online() || current.registry.reason(id('queue'), current) ||
          current.registry.reason(id('flash'), current) || blocked(queue[0])) return pauseQueue();
      const plan = queue.shift();
      queueStatus.textContent = 'Running in order · ' + queue.length + ' waiting';
      showQueue();
      jobs.start({ ...plan, queued: true, badge: batch.badge, revision: current.revision });
    }

    function actionData(key, index) {
      const job = key === 'stop' ? batch?.job : selected;
      const plan = draft();
      const portName = port.value;
      switch (key) {
        case 'queue': return { request: { literal: JSON.stringify(queue.map(p => p.request)) }, plans: queue.slice() };
        case 'retry': {
          const request = retry(job);
          return { job, request: { literal: JSON.stringify(request) },
            plans: [{ ...plan, kind: 'flash', request, backend: job.backend,
              identity: job.identity, caution: job.caution }] };
        }
        case 'copy': case 'add': case 'flash':
          return { request: { literal: JSON.stringify(plan.request) }, plans: [plan] };
        case 'stop': case 'cancel': return { job, request: { port: job.request.port, work: job.id } };
        case 'backup': case 'detect': case 'erase': {
          const board = boardOf(device(portName));
          const request = { port: portName, ...(board ? { board } : {}) };
          if (key !== 'backup') request.confirm = true;
          return { request: { port: portName }, board, plans: [{ kind: key, request }] };
        }
        case 'chip': case 'provision': return { request: { port: portName } };
        case 'up': case 'down': return { request: { index } };
        case 'save': return { job, request: { work: job.id } };
        default: return { request: {} };
      }
    }

    function warnings(key, plans, job) {
      if (key === 'cancel' || key === 'stop') return 'A write in progress continues. Keep the board connected until the final result.';
      if (key === 'detect') return 'Detection overwrites the current firmware with a display probe. Flash working firmware afterward.';
      if (key === 'erase') return 'Erase everything on this board, including settings and user data. This cannot be undone.';
      if (key === 'backup') return 'Save backup on this computer. The complete board image can contain private data.';
      if (key === 'provision') return 'Open Protection. Setup and provisioning require separate approval.';
      if (key === 'save') return 'Save the output for job ' + job.id + '. Review the log for private data before sharing.';
      const notes = new Set(['Firmware will be overwritten. Settings and user data may be erased. Keep boards connected until the final result.']);
      for (const { request: r } of plans) {
        notes.add(r.mode === 'full' ? 'Full mode can replace boot files.' : r.mode === 'app' ?
          'App only leaves boot files in place. It cannot guarantee data retention.' :
          'The profile may erase the entire flash.');
        if (!r.variant && /marauder/i.test(r.profile_id)) {
          notes.add('Auto on a classic ESP32 may select generic ILI9341 and leave the display blank. Detect the board or choose its exact variant first.');
        }
        if (r.unproven) notes.add('This build has not been proven on hardware.');
      }
      return [...notes].join(' ');
    }

    function invoke(key, opener = [...controls].find(([, c]) => c.key === key)?.[0]) {
      const index = controls.get(opener)?.index;
      if (listeners.signal.aborted || !opener || review || !available() || reason(key, index)) return;
      const data = actionData(key, index);
      const event = { ...stamp(), id: id(key), request: data.request };
      const item = current.registry.resolve(event, current);
      const badge = item.dangerClass.join(' · ');
      const action = { ...data, event, key, opener, badge };
      if (item.confirmation === 'none' && badge !== 'STOP') return execute(action);
      review = action;
      const { plans, job } = action;
      const question = key === 'queue' ? 'Flash these jobs in order?' :
        key === 'stop' ? 'Request a safe stop for job ' + job.id + '?' :
        key === 'cancel' ? 'Cancel ' + job.id + '?' :
        key === 'flash' || key === 'retry' ? 'Flash ' + plans[0].request.profile_id + ' to ' + target(plans[0]) + '?' :
        item.label;
      heading.textContent = question + ' · ' + badge;
      dialog.setAttribute('aria-label', question);
      scope.textContent = ['Revision ' + current.revision, ...(plans || (job ? [job] : [])).map(describe),
        data.request.literal || JSON.stringify(data.request)].join('\n');
      consequence.textContent = warnings(key, plans, job);
      accept.textContent = (key === 'cancel' ? 'Request cancellation' : key === 'backup' ? 'Save backup' :
        key === 'provision' ? 'Open Protection' : item.label) + ' · ' + badge;
      accept.className = badge === 'STOP' ? '' : 'ws-danger';
      dialog.showModal();
      dismiss.focus();
    }

    accept.onclick = () => {
      const action = review;
      close();
      if (!action || reason(action.key)) return;
      const fresh = actionData(action.key);
      if (fresh.job !== action.job || fresh.board !== action.board ||
          JSON.stringify(fresh.request) !== JSON.stringify(action.request)) return;
      current.registry.resolve(action.event, current);
      execute(action);
    };

    async function execute({ key, plans, job, request, badge, event }) {
      const ticket = generation;
      try {
        switch (key) {
          case 'refresh': return refresh();
          case 'browse': {
            const name = await context.chooseProfile('Select firmware profile', profiles.map(p => p.name));
            if (ticket !== generation || !name) return;
            if (!profiles.some(p => p.name === name)) throw Error();
            chooseProfile(name);
            return edit();
          }
          case 'chip': {
            const read = ++chipRequest;
            detected.textContent = 'Detecting…';
            const data = await post('/api/board', request);
            if (ticket !== generation || read !== chipRequest || request.port !== port.value) return;
            detected.textContent = 'Detected: ' + (data?.port === request.port &&
              (text(data.chip) || text(data.not_read)) || 'Unknown');
            return;
          }
          case 'provision':
            if (context.router && context.navigate) {
              const route = context.router.resolve('/work/devices/protection');
              return await context.navigate(route.href, route);
            }
            return emit({ ...stamp(), type: 'navigate', page: 'protection', port: request.port });
          case 'add':
            queue.push(plans[0]);
            return showQueue();
          case 'clear':
            queue.length = 0;
            return showQueue();
          case 'up': case 'down': {
            const to = request.index + (key === 'up' ? -1 : 1);
            queue.splice(to, 0, ...queue.splice(request.index, 1));
            showQueue();
            steps.children[to].querySelector('button:enabled')?.focus();
            return;
          }
          case 'queue':
            batch = { badge };
            return next();
          case 'stop': case 'cancel':
            if (batch?.job === job) pauseQueue();
            return jobs.cancel(job);
          case 'copy':
            await (context.copy || (s => globalThis.navigator.clipboard.writeText(s)))(request.literal);
            return;
          case 'history':
            if (blocked(selected)) { notice.textContent = blocked(selected); return; }
            literal.value = JSON.stringify(selected.request);
            return literal.oninput();
          case 'find': {
            if (!search.value) return search.focus();
            const offset = log.value.indexOf(search.value, log.selectionEnd);
            const at = offset < 0 ? log.value.indexOf(search.value) : offset;
            if (at < 0) { notice.textContent = 'No matches. Change the search text.'; return; }
            log.focus();
            log.setSelectionRange(at, at + search.value.length);
            return;
          }
          case 'pause':
            following = !following;
            if (following) log.scrollTop = log.scrollHeight;
            return sync();
          case 'save':
            await context.save(job.stream.export(job.id));
            return;
          case 'flash': case 'retry': case 'backup': case 'erase': case 'detect':
            return jobs.start({ ...plans[0], badge, revision: event.revision });
        }
      } catch {
        if (ticket === generation) {
          if (key === 'chip') detected.textContent = 'Detected: Unknown';
          notice.textContent = 'Action unavailable. Check access and refresh.';
        }
      }
    }

    function populate() {
      const chosen = devices.find(d => (d.id ?? d.port) === current.currentDevice);
      options(port, [['', 'Choose port'], ...devices.map(d => [d.port, d.port])], chosen?.port);
      detected.textContent = 'Detected: Unknown';
      const choices = [['', 'Choose firmware'], ...profiles.map(p => [p.name, p.name])];
      const previous = firmware.value;
      const build = variant.value;
      options(firmware, choices, previous);
      options(pick, choices, previous);
      chooseProfile(firmware.value, build);
      edit();
    }

    async function refresh() {
      const ticket = ++generation;
      loading = true;
      pauseQueue();
      notice.textContent = 'Loading ports and firmware…';
      sync();
      try {
        const [ports, list] = await Promise.all([get('/api/devices'), get('/api/firmware-list')]);
        if (ticket !== generation) return;
        devices = ports.filter(d => text(d.port));
        profiles = list.rows.filter(p => text(p.name));
        notice.textContent = !devices.length ? 'No device. Connect a board and refresh.' :
          !profiles.length ? 'No firmware profiles. Check installation and refresh.' : '';
      } catch {
        if (ticket !== generation) return;
        devices = profiles = [];
        notice.textContent = 'Ports or firmware unavailable. Check access and refresh.';
      }
      loading = false;
      populate();
    }

    function disconnect() {
      pauseQueue();
      jobs.interrupt();
      if (available()) notice.textContent = 'Progress disconnected. Check each board. No job will restart automatically.';
      sync();
    }

    const events = Object.values(operations).map(([_, name]) => name).concat('flash_busy')
      .map(name => [name, event => jobs.receive(name, event)]);
    events.push(['disconnect', disconnect], ['connect', () => {
      if (available()) notice.textContent = 'Progress connected. Review interrupted jobs before continuing.';
      sync();
    }]);
    for (const [name, fn] of events) socket?.on(name, fn);

    dialog.onkeydown = e => {
      if (e.key !== 'Tab') return;
      if (e.shiftKey && doc.activeElement === emergency) {
        e.preventDefault();
        accept.focus();
      } else if (!e.shiftKey && doc.activeElement === accept) {
        e.preventDefault();
        emergency.focus();
      }
    };
    doc.addEventListener('deviceChanged', e => {
      if (e.detail?.documentId !== documentId) return;
      pauseQueue();
      port.value = devices.find(d => (d.id ?? d.port) === e.detail.deviceId)?.port || '';
      port.onchange();
    }, { signal: listeners.signal });
    pane.onkeydown = e => {
      if (review || e.repeat || e.altKey || e.metaKey) return;
      const key = e.key === 'F5' && !e.ctrlKey ? (e.shiftKey ? 'cancel' : 'flash') :
        e.ctrlKey && e.key === 'Enter' ? 'flash' :
        e.ctrlKey && e.key.toLowerCase() === 'f' ? 'find' : '';
      if (!key || reason(key)) return;
      e.preventDefault();
      if (key === 'find') search.focus();
      else invoke(key);
    };

    function update(next) {
      if (listeners.signal.aborted || next.documentId !== documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= current?.revision) return;
      generation++;
      loading = false;
      pauseQueue();
      current = { ...current, ...next, context: 'document' };
      body.hidden = !available();
      if (!jobs || body.hidden) {
        jobs = createJobs(post, changed);
        queue.length = 0;
        selected = null;
        devices = profiles = [];
        cards.textContent = 'No jobs submitted.';
        search.value = '';
        showOutput();
        populate();
        showQueue();
      }
      if (body.hidden) {
        notice.textContent = 'Access denied. Sign in as an operator.';
        return;
      }
      if (current.connected === false) return disconnect();
      if (Array.isArray(next.devices)) devices = next.devices.filter(d => text(d.port));
      if (Array.isArray(next.profiles)) profiles = next.profiles.filter(p => text(p.name));
      if (!profiles.length && get) return refresh();
      notice.textContent = devices.length ? '' : 'No device. Connect a board and refresh.';
      populate();
    }

    return {
      ready: update(context), update, invoke,
      destroy() {
        generation++;
        pauseQueue();
        listeners.abort();
        for (const [name, fn] of events) socket?.off(name, fn);
        pane.remove();
      },
    };
  }

  return Object.freeze({ version: 1, mount, createJobs, result, retry });
});
