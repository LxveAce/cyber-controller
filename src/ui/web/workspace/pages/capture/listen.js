(function (root) {
  'use strict';

  const api = '/api/sdr/listen';
  const modes = ['am', 'nfm', 'wfm'];
  const gains = ['auto', 0, 7.7, 14.4, 19.7, 25.4, 29.7, 33.8, 37.2, 40.2, 44.5, 49.6];
  const steps = [0, 5000, 8333, 12500, 25000, 100000, 200000, 1000000];
  const fields = [
    ['name', 'Recording', 'string', null], ['seconds', 'Duration', 'number', 's'],
    ['bytes', 'Size', 'integer', 'bytes'], ['state', 'Availability', 'string', null],
  ].map(([key, label, type, unit]) => ({ id: 'recording.' + key, label, type, unit,
    cardinality: 'one', nullable: key !== 'name', pinned: key === 'name' }));

  function validHz(hz) {
    return Number.isInteger(hz) && hz >= 24e6 && hz <= 1766e6;
  }

  function frequency(text) {
    const value = text.trim().replace(',', '.');
    const hz = Math.round(Number(value) * 1e6);
    return value.length <= 10 && /^\d+(\.\d*)?$/.test(value) && validHz(hz) ? hz : null;
  }

  function parseLine(line, receiver) {
    let data;
    try { data = JSON.parse(line); } catch { return null; }
    if (!data || Object.keys(data).length !== 6 || data.receiver_id !== receiver ||
        !/^rtlsdr:[\w.-]{1,57}$/.test(receiver) || data.acknowledged !== true ||
        !validHz(data.freq_hz) || !modes.includes(data.mode) || !gains.includes(data.gain) ||
        !Number.isInteger(data.squelch) || data.squelch < 0 || data.squelch > 9) return null;
    return data;
  }

  function gap(cursor, next, bytes) {
    if (![cursor, next, bytes].every(n => Number.isSafeInteger(n) && n >= 0 && n % 2 === 0) ||
        next - cursor < bytes) return null;
    return (next - cursor - bytes) / 2;
  }

  function radioReason(radios, id) {
    if (!radios.length) return 'No receiver found. Refresh to try again.';
    const radio = radios.find(r => r.id === id);
    if (!radio) return 'Choose a receiver.';
    if (radio.owner === null) return '';
    return radio.owner ? 'Receiver in use by ' + radio.owner + '.' : 'Receiver owner unknown. Refresh to check.';
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const { documentId } = context;
    let revision = -1, current, destroyed = false;

    function add(parent, tag, text, cls) {
      const el = doc.createElement(tag);
      if (text != null) el.textContent = text;
      if (cls) el.className = cls;
      parent.append(el);
      return el;
    }

    function disable(el, reason) {
      el.disabled = !!reason;
      el.title = reason || '';
      if (reason) el.setAttribute('aria-description', reason);
      else el.removeAttribute('aria-description');
    }

    const page = add(host, 'section', null, 'listen');
    page.setAttribute('aria-label', 'Capture / Listen');
    const problem = add(page, 'div', '', 'listen-line ws-warning');
    problem.setAttribute('role', 'alert');
    const body = add(page, 'div');
    const row = (parent, cls = '') => add(parent, 'div', null, 'listen-line ' + cls);

    function open(ctx) {
      const { registry, listen, revision: version } = ctx;
      const active = () => !destroyed && !closed && version === revision;
      const commands = new Map(registry.commands.filter(c => c.page === 'listen').map(c => [c.id, c]));
      const buttons = new Map();
      let radios = [], plan, grid, dialog, opener, busy = false, acknowledged = false, closed = false;
      let run = null, tuned, band = '', spacing, invalid = false;
      const history = new Set();

      function action(parent, key) {
        const id = 'listen.' + key;
        const item = commands.get(id);
        const button = add(parent, 'button', item?.label || 'Unavailable');
        button.type = 'button';
        button.dataset.command = id;
        if (item?.confirmation === 'required') {
          add(button, 'span', item.dangerClass.join(' · '), 'ws-danger ws-status');
        }
        button.onclick = () => invoke(key);
        buttons.set(key, button);
        return button;
      }

      function field(parent, label, tag = 'select') {
        const el = add(add(parent, 'label', label), tag);
        el.setAttribute('aria-label', label);
        el.autocomplete = 'off';
        return el;
      }

      function option(select, value, name = value) {
        add(select, 'option', name).value = value;
      }

      const header = row(body, 'listen-header');
      add(header, 'h2', 'Receive only');
      add(header, 'span', 'Synthetic preview · No device or file changes', 'ws-warning');
      action(header, 'refresh');
      const notice = row(body, 'listen-note');
      add(notice, 'span', 'Check local restrictions before listening, recording or sharing radio audio. ' +
        'Recordings stay on this computer.');
      const accept = action(notice, 'acknowledge');
      const device = row(body);
      const receiver = field(device, 'Receiver');
      const owner = add(device, 'span', 'Loading receivers…', 'ws-secondary');
      const status = add(device, 'strong', '', 'listen-end');
      status.setAttribute('role', 'status');
      status.setAttribute('aria-label', 'Audio status');
      const controls = add(body, 'div', null, 'listen-controls');
      controls.hidden = true;
      const monitor = row(controls, 'listen-monitor');
      const heading = add(monitor, 'h2', '');
      const play = action(monitor, 'play');
      const stop = action(monitor, 'stop');
      const record = action(monitor, 'record');
      const finish = action(monitor, 'stopRecording');
      const signal = add(monitor, 'meter');
      signal.max = 100;
      signal.setAttribute('aria-label', 'Audio level');
      const level = add(monitor, 'span', '', 'ws-data');
      const evidence = row(controls);
      const uses = add(evidence, 'span', '', 'ws-secondary');
      const losses = add(evidence, 'span', '', 'ws-warning');
      losses.setAttribute('role', 'status');
      const tuning = row(controls);
      const country = field(tuning, 'Country', 'input');
      country.maxLength = country.size = 2;
      const preset = field(tuning, 'Preset');
      const step = field(tuning, 'Step');
      for (const n of steps) option(step, n, n ? n / 1000 + ' kHz' : 'Fixed');
      step.options[0].disabled = true;
      action(tuning, 'down');
      action(tuning, 'up');
      const mhz = field(tuning, 'MHz', 'input');
      mhz.inputMode = 'decimal';
      mhz.maxLength = mhz.size = 10;
      action(tuning, 'tune');
      const settings = row(controls);
      const mode = field(settings, 'Mode');
      for (const name of modes) option(mode, name, name.toUpperCase());
      const gain = field(settings, 'Gain');
      for (const n of gains) option(gain, n, n === 'auto' ? 'Automatic' : n + ' dB');
      const squelch = field(settings, 'Squelch');
      for (let n = 0; n <= 9; n++) option(squelch, n);
      const volume = field(settings, 'Volume');
      for (const [value, label] of [[0.25, 'Low'], [0.6, 'Medium'], [1, 'High']]) option(volume, value, label);
      const shortcuts = add(settings, 'details', null, 'listen-end');
      add(shortcuts, 'summary', 'Keyboard shortcuts');
      add(shortcuts, 'p', 'Enter plays or stops. Esc stops. Z / C step down or up. F / X raise or lower squelch. ' +
        'M cycles modes. R starts or ends recording. L opens recordings. D reviews deletion on a focused row. ' +
        'O, digits, comma or period focus MHz. Enter tunes and Esc clears it. P, S, G and V focus preset, step, ' +
        'gain and volume. F5 starts, Shift+F5 stops and Ctrl+Enter runs the request.');
      const bar = row(controls, 'listen-bar');
      const line = add(bar, 'input', null, 'ws-data');
      line.setAttribute('aria-label', 'Literal request');
      line.spellcheck = false;
      action(bar, 'copy');
      const historyButton = action(bar, 'history');
      const previous = add(bar, 'select');
      previous.setAttribute('aria-label', 'Request history');
      previous.hidden = true;
      option(previous, '', 'Select request');
      const submit = add(bar, 'button', 'Run');
      submit.onclick = () => invoke('play');
      const submitted = add(controls, 'div', '', 'listen-line ws-data');
      const library = row(controls, 'listen-header');
      add(library, 'h2', 'Local recordings');
      const selection = add(library, 'span', '', 'ws-secondary');
      action(library, 'wav');
      action(library, 'delete');
      action(library, 'previous');
      action(library, 'next');
      const table = add(controls, 'div', null, 'listen-table');

      function selected() {
        const state = grid?.state();
        if (!state?.actionable || state.keys.length !== 1) return null;
        return state.page.find(item => item['recording.name'] === state.keys[0]);
      }

      function render() {
        if (!active()) return;
        const file = run?.file;
        const radio = run && !file;
        const locked = file ? 'Stop WAV playback first.' : run?.recording ? 'Stop recording before tuning.' :
          run?.finishing ? 'Finishing recording…' : '';
        const row = selected();
        const unavailable = !row ? 'Select one recording.' : row['recording.state'] !== 'Ready' ?
          'Recording unavailable. Refresh to check again.' : '';
        const radioLock = radioReason(radios, receiver.value);
        const startLock = run ? 'Stop playback first.' : radioLock ||
          (!plan?.available && 'Listening unavailable. Refresh to try again.') ||
          (invalid && 'Invalid request. Check the receiver and tuning values.');
        const state = grid?.state();
        const reasons = {
          acknowledge: !plan && 'Load the tuning plan first.',
          play: startLock, stop: !run && 'No playback to stop.',
          record: !radio || !run.received ? 'Wait for receiver audio.' : locked,
          stopRecording: !run?.recording && 'No recording to stop.',
          up: locked || (band === 'guard' && 'Fixed frequency.'),
          down: locked || (band === 'guard' && 'Fixed frequency.'),
          tune: locked, copy: !ctx.copy && 'Copy unavailable.',
          history: !history.size && 'No previous requests.',
          wav: unavailable || (run && 'Stop playback first.'),
          delete: unavailable || (file && row['recording.name'] === file && 'Stop this recording first.'),
          previous: !state?.start && 'First page.',
          next: (!state || state.start + state.page.length >= state.matched) && 'Last page.',
        };
        accept.hidden = acknowledged;
        controls.hidden = !acknowledged;
        play.hidden = !!run;
        stop.hidden = !run;
        record.hidden = !!run?.recording;
        finish.hidden = !run?.recording;
        for (const [key, button] of buttons) {
          const id = button.dataset.command;
          const item = commands.get(id);
          const reason = registry.reason(id, ctx) ||
            (item?.confirmation === 'required' && !ctx.stopAll && 'Review unavailable.') ||
            (busy && 'Waiting for a reply.') || reasons[key];
          disable(button, reason);
        }
        disable(submit, play.title);
        disable(receiver, !plan ? 'Load the tuning plan first.' : busy ? 'Waiting for a reply.' : radio ? 'Stop the receiver first.' : '');
        const lock = busy ? 'Waiting for a reply.' : locked;
        for (const el of [country, preset, mode, gain, mhz]) disable(el, lock);
        disable(step, lock || (!spacing && 'Fixed channel spacing.'));
        disable(squelch, lock || (tuned?.mode === 'wfm' && 'Squelch is off in WFM.'));
        disable(line, run ? 'Stop playback to edit this request.' : lock);
        disable(historyButton, historyButton.title || line.title);
        disable(previous, line.title);
        owner.textContent = radio ? 'In use by Listen · ' + run.id : busy && !plan ? 'Loading receivers…' :
          radioLock || (!plan?.available ? 'Listening unavailable. Refresh to check.' : 'Available');
        status.textContent = file ? 'Playing · ' + file : radio ? [run.progress,
          run.recording && 'Recording', run.finishing && 'Finishing recording…'].filter(Boolean).join(' · ') :
          'Stopped';
        selection.textContent = unavailable || row['recording.name'];
        if (!tuned) return;
        const hz = tuned.freq_hz;
        const labels = [...plan.presets, ...(plan.label_ranges || [])].filter(p =>
          p.channels_hz ? p.channels_hz.includes(hz) : hz >= p.low_hz && hz <= p.high_hz);
        const channel = labels.find(p => p.key === band)?.channels_hz?.indexOf(hz);
        heading.textContent = hz / 1e6 + ' MHz · ' + tuned.mode.toUpperCase() +
          (channel >= 0 ? ' · Channel ' + (channel + 1) : '');
        uses.textContent = labels.length ? 'Band uses · ' + [...new Set(labels.map(p => p.title))].join(' · ') :
          'No matching band use';
        signal.hidden = !Number.isFinite(run?.level);
        if (!signal.hidden) signal.value = Math.round(100 * run.level);
        level.textContent = (signal.hidden ? 'Level unknown' : signal.value + '%') + ' · Gate ' +
          (typeof run?.gate === 'boolean' ? run.gate ? 'open' : 'closed' : 'unknown') +
          (tuned.mode === 'wfm' ? '' : ' · Threshold ' + tuned.squelch * 10 + '%');
        losses.textContent = [run?.lost && 'Audio gap · ' + run.lost + ' samples missing',
          radio && 'Recording drops · ' + (run.dropped ?? 'Unknown'), run?.warning].filter(Boolean).join(' · ');
        submitted.textContent = radio ? 'Submitted · ' + run.line : '';
      }

      function sync() {
        mode.value = tuned.mode;
        gain.value = tuned.gain;
        squelch.value = tuned.squelch;
        step.value = spacing;
        preset.value = band;
        country.value = plan.country;
        line.value = JSON.stringify(tuned);
        invalid = false;
        line.setAttribute('aria-invalid', 'false');
        render();
      }

      function match(hz) {
        const p = plan.presets.find(p => p.channels_hz ? p.channels_hz.includes(hz) :
          hz >= p.low_hz && hz <= p.high_hz && p.step_hz);
        band = p?.key || '';
        spacing = Math.round(p?.step_hz ?? 12500);
        return p?.mode.toLowerCase() || ((hz >= 108e6 && hz < 137e6) || (hz >= 225e6 && hz < 400e6) ? 'am' : 'nfm');
      }

      async function loadPlan(code) {
        const data = await listen.get(api + '/state' + (code ? '?country=' + encodeURIComponent(code) : ''));
        if (!active()) return;
        plan = data;
        preset.replaceChildren();
        option(preset, '', 'Free tuning');
        for (const p of plan.presets) option(preset, p.key, p.title);
        const { defaults } = plan;
        if (!tuned) {
          const hz = validHz(defaults.freq_hz) ? defaults.freq_hz : plan.presets[0].start_hz;
          const fallback = match(hz);
          tuned = { receiver_id: receiver.value, acknowledged: true, freq_hz: hz,
            mode: modes.includes(defaults.mode) ? defaults.mode : fallback, gain: 'auto',
            squelch: Number.isInteger(defaults.squelch) && defaults.squelch >= 0 && defaults.squelch <= 9 ?
              defaults.squelch : 0 };
          volume.value = [0.25, 0.6, 1].includes(defaults.volume) ? defaults.volume : 0.6;
        } else match(tuned.freq_hz);
        sync();
      }

      async function receivers() {
        const result = await listen.get('/api/sdr/receivers?cursor=0&limit=500');
        if (!active()) return;
        const id = tuned ? receiver.value : ctx.currentDevice;
        radios = result.rows.filter(r => /^rtlsdr:[\w.-]{1,57}$/.test(r.id));
        receiver.replaceChildren();
        option(receiver, '', 'Choose receiver');
        for (const r of radios) option(receiver, r.id, r.label || r.id);
        receiver.value = radios.some(r => r.id === id) ? id : '';
        if (tuned) {
          tuned.receiver_id = receiver.value;
          sync();
        }
      }

      function libraryGrid() {
        grid = root.CCGrid.mount(table, { documentId, revision: version, table: 'listen.recordings',
          schemaVersion: 1, fields, label: 'Local recordings', rowKey: 'recording.name', density: ctx.density,
          sort: [{ id: 'recording.name', direction: 'asc' }],
          post: (url, q) => listen.post(url, { tableRef: q.table, schemaVersion: q.schemaVersion,
            expression: q.expression, cursor: q.cursor || null, limit: q.limit, revision: q.revision,
            sort: q.sort.map(s => ({ field: s.id, direction: s.direction })) }),
          emit(event) {
            if (!active()) return;
            if (event.type === 'select') cancel();
            render();
            ctx.emit?.(event);
          } });
        return grid.ready;
      }

      function receive(data) {
        if (!active() || !run || run.file || data.id !== run.id ||
            data.documentId !== documentId || data.revision !== version) return;
        if ('nextCursor' in data || 'byteLength' in data) {
          const missing = gap(run.cursor, data.nextCursor, data.byteLength);
          if (missing == null) {
            problem.textContent = 'Invalid audio cursor. Check the receiver stream.';
            return;
          }
          run.lost += missing;
          run.cursor = data.nextCursor;
          run.received ||= data.byteLength > 0;
          run.level = data.level;
          run.gate = data.gate;
          if (run.received) run.progress = data.gate === false ? 'Quiet' : data.gate === true ? 'Playing' : 'Unknown';
        }
        const writing = run.recording || run.finishing;
        for (const field of ['progress', 'warning', 'recording', 'finishing', 'dropped']) {
          if (Object.hasOwn(data, field)) run[field] = data[field];
        }
        if (writing && !run.recording && !run.finishing) grid.load();
        if (dialog && (run.recording || run.finishing)) cancel();
        render();
      }

      function cancel() {
        if (!dialog) return;
        const closed = dialog;
        dialog = null;
        closed.close();
        closed.remove();
        opener.focus();
      }

      function review(button, item, event, execute) {
        const removing = item.id === 'listen.delete';
        const { name, id, receiver_id, freq_hz, mode } = event.request;
        opener = doc.activeElement;
        const panel = dialog = add(page, 'dialog');
        const title = removing ? 'Delete ' + name + ' from this computer?' : 'Record receiver audio?';
        panel.setAttribute('aria-label', title);
        const emergency = add(panel, 'button', 'STOP ALL', 'emergency');
        emergency.onclick = () => { cancel(); ctx.stopAll(); };
        add(panel, 'h2', title);
        add(panel, 'strong', item.dangerClass.join(' · ') + ' · Revision ' + version, 'ws-danger');
        add(panel, 'p', removing ? 'Deletion permanently removes the selected WAV file.' :
          receiver_id + ' · ' + freq_hz / 1e6 + ' MHz · ' + mode.toUpperCase() + ' · Run ' + id +
          '. Audio will be saved on this computer.');
        add(panel, 'p', 'Synthetic preview. No files will change.');
        const actions = row(panel);
        const back = add(actions, 'button', 'Cancel');
        back.autofocus = true;
        back.onclick = cancel;
        const confirm = add(actions, 'button', item.label, 'ws-danger');
        confirm.onclick = () => {
          if (dialog !== panel || !active()) return;
          cancel();
          if (button.disabled || registry.resolve(event, ctx) !== item ||
              (removing ? selected()?.['recording.name'] !== name : run?.id !== id)) return;
          execute();
        };
        panel.oncancel = e => { e.preventDefault(); cancel(); };
        panel.onkeydown = e => {
          if (e.key === 'Tab' && (e.shiftKey ? e.target === emergency : e.target === confirm)) {
            e.preventDefault();
            (e.shiftKey ? confirm : emergency).focus();
          }
        };
        panel.showModal();
        back.focus();
      }

      async function perform(work) {
        if (busy || !active() || dialog) return;
        const focus = doc.activeElement;
        busy = true;
        problem.textContent = '';
        render();
        try {
          await work();
        } catch (error) {
          if (!active()) return;
          if ([401, 403].includes(error.status)) {
            close();
            problem.textContent = 'Access denied. Reopen the document.';
            return;
          }
          problem.textContent = error.status === 404 ? 'Recording unavailable. Refresh the list.' :
            error.message || 'Request outcome unknown. Refresh to check.';
        } finally {
          busy = false;
          if (active()) {
            render();
            if (doc.activeElement === doc.body && page.contains(focus)) {
              focus.focus();
              if (doc.activeElement === doc.body && acknowledged) (run ? stop : play).focus();
            }
          }
        }
      }

      async function start(literal) {
        const data = parseLine(literal, receiver.value);
        if (!data || !plan.available || radioReason(radios, receiver.value)) return;
        const item = registry.resolve({ id: 'listen.play', documentId, revision: version,
          registryRevision: registry.revision, request: { line: literal } }, ctx);
        if (item.handler !== 'listen.play' || item.confirmation !== 'none') return;
        const result = await listen.post(api, data);
        if (!active()) return;
        if (!result.id) throw Error(result.message || 'Receiver did not return a run ID.');
        run = { id: result.id, line: literal, cursor: 0, lost: 0, received: false, progress: 'Opening receiver…' };
        if (!history.has(literal)) {
          history.add(literal);
          option(previous, literal, 'Request ' + history.size + ' · ' + data.freq_hz / 1e6 + ' MHz');
        }
      }

      async function send(key, body) {
        const result = await listen.post(api + '/' + encodeURIComponent(run.id) + '/' + key, body);
        if (result.ok !== true) throw Error(result.message || 'Request outcome unknown. Check the receiver.');
      }

      async function change(patch) {
        const confirmation = WorkspaceRoutes.confirmationSignal(doc);
        const next = { ...tuned, ...patch };
        const restart = run && (next.mode !== tuned.mode || next.gain !== tuned.gain);
        if (restart) {
          const reason = registry.reason('listen.stop', ctx) || registry.reason('listen.play', ctx);
          if (reason) throw Error(reason);
          await send('stop', {});
          if (!active()) return;
          run = null;
        } else if (run && next.freq_hz !== tuned.freq_hz) {
          await send('tune', { freq_hz: next.freq_hz, acknowledged: true });
          if (!active()) return;
          Object.assign(run, { received: false, progress: 'Tuning…', gate: null, level: null });
        } else if (run && next.squelch !== tuned.squelch) {
          await send('tune', { squelch: next.squelch });
        }
        if (!active()) return;
        tuned = next;
        sync();
        if (restart) {
          if (confirmation.aborted) problem.textContent = 'Restart cancelled. Receiver stopped.';
          else await start(line.value);
        }
      }

      function payload(key) {
        switch (key) {
          case 'acknowledge': case 'play': return { line: line.value };
          case 'record': return { id: run.id, receiver_id: tuned.receiver_id,
            freq_hz: tuned.freq_hz, mode: tuned.mode };
          case 'stopRecording': return { id: run.id };
          case 'delete': case 'wav': return { name: selected()['recording.name'] };
          case 'previous': return { cursor: Math.max(0, grid.state().start - 128) };
          case 'next': return { cursor: grid.state().start + grid.state().page.length };
          case 'tune': return { freq_hz: frequency(mhz.value) };
          default: return {};
        }
      }

      async function execute(key, data) {
        const confirmation = WorkspaceRoutes.confirmationSignal(doc);
        switch (key) {
          case 'acknowledge':
            acknowledged = true;
            render();
            await libraryGrid();
            if (!active()) return;
            if (confirmation.aborted) problem.textContent = 'Playback cancelled.';
            else await start(data.line);
            break;
          case 'play': return start(data.line);
          case 'stop':
            if (!run.file) await send('stop', {});
            if (!active()) return;
            run = null;
            return grid.load();
          case 'record': case 'stopRecording':
            await send('record', key === 'record' ? { on: true, acknowledged: true } : { on: false });
            if (active()) Object.assign(run, { recording: key === 'record', finishing: key !== 'record' });
            break;
          case 'refresh':
            await receivers();
            if (!active()) return;
            await loadPlan(plan?.country);
            if (active() && grid) await grid.load();
            break;
          case 'next': case 'previous': return grid.load({ start: data.cursor });
          case 'wav': {
            const result = await listen.get('/api/sdr/recordings/' + encodeURIComponent(data.name));
            if (result.available !== true) throw Error('Recording unavailable. Refresh the list.');
            run = { file: data.name };
            break;
          }
          case 'delete': {
            const result = await listen.remove('/api/sdr/recordings/' + encodeURIComponent(data.name), { confirm: true });
            if (!result.ok) throw Error(result.message || 'Deletion outcome unknown. Refresh the list.');
            if (active()) await grid.load();
            break;
          }
          case 'tune':
            await change({ freq_hz: data.freq_hz, mode: match(data.freq_hz) });
            mhz.value = '';
            break;
          case 'up': case 'down': {
            const query = new URLSearchParams({ country: plan.country, band, step_hz: spacing,
              freq_hz: tuned.freq_hz, direction: key === 'up' ? 1 : -1 });
            const reply = await listen.get(api + '/state?' + query);
            if (!validHz(reply.freq_hz)) throw Error('Tuning step unavailable.');
            if (!active()) return;
            if (confirmation.aborted) problem.textContent = 'Tuning cancelled.';
            else await change({ freq_hz: reply.freq_hz });
            break;
          }
          case 'copy': return ctx.copy(line.value);
          case 'history':
            previous.hidden = !previous.hidden;
            if (!previous.hidden) { previous.value = ''; previous.focus(); }
            break;
        }
      }

      function invoke(key) {
        const button = buttons.get(key);
        if (!active() || !button || busy || dialog || button.disabled || button.hidden ||
            (!acknowledged && !['refresh', 'acknowledge'].includes(key))) return;
        const id = button.dataset.command;
        const request = payload(key);
        if (key === 'tune' && request.freq_hz === null) {
          problem.textContent = 'Enter 24 to 1766 MHz.';
          mhz.focus();
          return;
        }
        const event = { id, documentId, revision: version, registryRevision: registry.revision, request };
        const item = registry.resolve(event, ctx);
        if (item.handler !== id || item !== commands.get(id)) return;
        const submit = () => perform(() => execute(key, request));
        if (item.confirmation === 'required') return review(button, item, event, submit);
        return submit();
      }

      receiver.onchange = () => {
        tuned.receiver_id = receiver.value;
        sync();
      };
      country.onchange = () => perform(() => loadPlan(country.value.toUpperCase()));
      preset.onchange = () => perform(async () => {
        const choice = plan.presets.find(p => p.key === preset.value);
        band = preset.value;
        spacing = choice ? Math.round(choice.step_hz) : spacing || 12500;
        if (choice) await change({ freq_hz: choice.start_hz, mode: choice.mode.toLowerCase() });
        else sync();
      });
      step.onchange = () => { spacing = Number(step.value); };
      mode.onchange = () => perform(() => change({ mode: mode.value }));
      gain.onchange = () => perform(() => change({ gain: gain.value === 'auto' ? 'auto' : Number(gain.value) }));
      squelch.onchange = () => perform(() => change({ squelch: Number(squelch.value) }));
      volume.onchange = () => ctx.emit?.({ type: 'volume', revision: version, documentId, value: Number(volume.value) });
      line.oninput = () => {
        const data = parseLine(line.value, receiver.value);
        invalid = !data;
        line.setAttribute('aria-invalid', String(invalid));
        problem.textContent = invalid ? 'Invalid request. Check the receiver and tuning values.' : '';
        if (data) {
          tuned = data;
          match(data.freq_hz);
          const literal = line.value;
          sync();
          line.value = literal;
        } else render();
      };
      previous.onchange = () => {
        if (!previous.value) return;
        line.value = previous.value;
        line.oninput();
        previous.hidden = true;
        line.focus();
      };

      body.onkeydown = e => {
        if (busy || dialog || !acknowledged || e.defaultPrevented || e.isComposing || e.altKey || e.metaKey) return;
        const key = e.key.toLowerCase();
        const target = e.target;
        if (e.ctrlKey) {
          if (key !== 'enter') return;
          invoke('play');
        } else if (target === mhz) {
          if (key === 'enter') invoke('tune');
          else if (key === 'escape') { mhz.value = ''; (run ? stop : play).focus(); }
          else return;
        } else if (target === country && key === 'enter') country.onchange();
        else if (target.closest('input, select, textarea, [contenteditable]')) return;
        else if (key === 'd' && target.closest('[role=gridcell]')) {
          const index = Number(target.closest('[role=row]').getAttribute('aria-rowindex')) - 2;
          grid.select(index);
          invoke('delete');
        } else if (key === 'enter' && !target.closest('button, summary')) invoke(run ? 'stop' : 'play');
        else if (key === 'escape' && run) invoke('stop');
        else if (key === 'f5') invoke(e.shiftKey ? 'stop' : 'play');
        else if (key === 'r' && !e.repeat) invoke(run?.recording ? 'stopRecording' : 'record');
        else if (key === 'l') {
          invoke('refresh')?.then(() => {
            if (!active()) return;
            const cell = table.querySelector('[role="gridcell"][tabindex="0"]');
            (cell || table.querySelector('button'))?.focus();
          });
        }
        else if (key === 'z' || key === 'c') invoke(key === 'z' ? 'down' : 'up');
        else if (key === 'm' && !mode.disabled) {
          mode.selectedIndex = (mode.selectedIndex + 1) % modes.length;
          mode.onchange();
        } else if ((key === 'f' || key === 'x') && !squelch.disabled) {
          squelch.value = Math.max(0, Math.min(9, tuned.squelch + (key === 'f' ? 1 : -1)));
          squelch.onchange();
        } else if (/^[o0-9.,]$/.test(key) && !mhz.disabled) {
          mhz.focus();
          mhz.value = key === 'o' ? '' : key;
        } else if (['p', 's', 'g', 'v'].includes(key)) {
          ({ p: preset, s: step, g: gain, v: volume })[key].focus();
        } else return;
        e.preventDefault();
      };

      function close() {
        closed = true;
        cancel();
        grid?.destroy();
        body.replaceChildren();
        body.onkeydown = null;
        doc.removeEventListener('cancelConfirmation', cancel);
      }

      doc.addEventListener('cancelConfirmation', cancel);
      render();
      const ready = invoke('refresh');
      return { close, ready, receive, invoke, cancel };
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= revision) return;
      revision = next.revision;
      current?.close();
      current = null;
      const ctx = { ...next, context: 'document', capabilities: next.capabilities || {} };
      const reason = next.registry?.reason('listen.acknowledge', ctx);
      problem.textContent = next.denied || next.role !== 'operator' ? 'Access denied. Use an operator session.' :
        next.stale || next.connected === false ? 'State unknown. Reconnect to refresh.' :
        next.synthetic !== true || !next.listen || !next.registry ? 'Listen unavailable. Open a synthetic preview.' :
        reason || '';
      if (problem.textContent) return;
      current = open(ctx);
      return current.ready;
    }

    const ready = update(context);
    return { ready, update, receive: data => current?.receive(data), invoke: key => current?.invoke(key),
      cancelConfirmation: () => current?.cancel(), destroy() {
        destroyed = true;
        current?.close();
        page.remove();
      } };
  }

  const component = Object.freeze({ version: 1, mount, parseLine, gap, frequency, radioReason, fields });
  if (typeof module === 'object' && module.exports) module.exports = component;
  else root.CCListen = component;
})(globalThis);
