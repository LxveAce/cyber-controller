(function (root) {
  'use strict';

  const catalog = {
    pages: ['offline'], contexts: ['offline'], roles: ['operator', 'viewer'],
    capabilities: ['fixture'],
    handlers: ['offline.view', 'offline.analyze', 'offline.replay', 'offline.clear']
  };
  const decoders = {
    sigmf: {
      label: 'SigMF metadata', accept: '.sigmf-meta,.sigmf-data,.json',
      hint: 'Use a SigMF 1.2.6 descriptor. Add a matching .sigmf-data file to preview up to 16 single-channel samples.',
      prompt: 'Paste SigMF metadata, then Analyze.', inspect: sigmf
    },
    pcap: {
      label: 'Packet capture (PCAP)', accept: '.pcap,.cap',
      hint: 'Choose one uncompressed classic PCAP 2.4 file up to 16 MiB. Only packet headers and lengths are read for the summary.',
      prompt: 'Choose a PCAP file, then Analyze.'
    },
    'remote-id': {
      label: 'Drone Remote ID', accept: '.txt,.json',
      hint: 'Use a detector JSON object or one mesh line starting with Drone: or Pilot:. Identifiers and locations stay out of the summary.',
      inspect: remoteId
    },
    subghz: {
      label: 'Sub-GHz (EV1527)', accept: '.txt,.json',
      hint: 'Paste a JSON array of positive pulse durations in microseconds, including the sync gap.',
      inspect(text) {
        const values = JSON.parse(text);
        if (!Array.isArray(values) || !values.length || !values.every(n => Number.isFinite(n) && n > 0)) {
          return invalid('Use positive numbers for each pulse.');
        }
        return summary('Pulse durations supplied   ' + values.length + '\nFrame decoding unavailable.');
      }
    },
    ble: {
      label: 'BLE advertisement', accept: '.txt,.hex',
      hint: 'Paste iBeacon manufacturer bytes with the company ID, or Eddystone service bytes without FEAA. Use hexadecimal pairs.',
      inspect: ble
    },
    replay: {
      label: 'Transcript replay (simulated)', accept: '.json,.txt',
      hint: 'Use a synthetic version 1 transport transcript without secrets. Replay only previews event counts here.',
      prompt: 'Choose a transcript or paste JSON, then select Replay.', inspect: replay
    },
    tag: { label: 'Tag records', example: 'NFC reader report\nIdentifier withheld\nNDEF records   1\nReader claims unverified' },
    tunnel: { label: 'Tunnel file', example: 'Recorder session   Incomplete\nReceived   3\nDropped   Unknown\nWrite faults   Unknown' },
    pulse: { label: 'Pulse trace', example: 'Mark   400 µs\nSpace   800 µs\nTiming uncertainty   10 µs\nProtocol unknown' },
    memory: { label: 'Memory check', example: 'Simulated readback   Incomplete\nVerified in memory   16 bytes\nUncertain   4 bytes\nHardware unverified' }
  };

  const invalid = message => ({ status: 'invalid', message });
  const unsupported = message => ({ status: 'unsupported', message });
  const summary = detail => ({ status: 'summarized', message: 'Local preview ready.', detail });
  const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  const maxText = 262144;
  const maxCapture = 16 * 1024 * 1024;

  async function bytes(file) {
    const result = await file.arrayBuffer();
    if (result.byteLength !== file.size) throw new Error('Short read');
    return result;
  }

  function validFileName(name, accept) {
    return !/[\\/:<>"|?*\p{C}\u2028\u2029]/u.test(name) &&
      !/^(?:con|conin\$|conout\$|aux|nul|prn|com[0-9¹²³]|lpt[0-9¹²³]) *\./i.test(name) &&
      accept.split(',').some(ext => name.length > ext.length && name.toLowerCase().endsWith(ext));
  }

  async function analyze(kind, text, files = []) {
    if (!Object.hasOwn(decoders, kind)) return unsupported('Choose a supported decoder.');
    const decoder = decoders[kind];
    if (decoder.example) return summary('Synthetic fixture\n' + decoder.example);
    const capture = kind === 'pcap';
    if (files.length > (kind === 'sigmf' ? 2 : 1)) return invalid('Choose one recording at a time.');
    for (const { name } of files) {
      if (!validFileName(name, decoder.accept)) {
        return unsupported('Unsupported file type or name. Choose ' + decoder.accept.split(',').join(' or ') + '.');
      }
    }
    let [file, samples] = files;
    if (kind === 'sigmf' && file) {
      if (/\.sigmf-data$/i.test(file.name)) [file, samples] = [samples, file];
      if (!file || (samples && (!/\.sigmf-meta$/i.test(file.name) || !/\.sigmf-data$/i.test(samples.name) ||
          file.name.replace(/\.sigmf-meta$/i, '') !== samples.name.replace(/\.sigmf-data$/i, '')))) {
        return invalid('Choose matching .sigmf-meta and .sigmf-data files together.');
      }
    }
    if (file && (!file.size || samples?.size === 0)) return invalid('The selected file is empty.');
    if (capture && !file) return { status: 'empty', message: decoder.prompt };
    if (capture && file.size > maxCapture) return unsupported('Choose a PCAP file up to 16 MiB.');
    if (!capture && (file ? file.size > maxText :
        text.length > maxText || new TextEncoder().encode(text).length > maxText)) {
      return unsupported('Use at most 256 KiB of text. Input was not shortened.');
    }
    try {
      if (capture) return pcap(new DataView(await bytes(file)));
      if (file) {
        const buffer = await bytes(file);
        try {
          text = new TextDecoder('utf-8', { fatal: true }).decode(buffer);
        } catch {
          return invalid('Use a UTF-8 text file.');
        }
      }
      if (!text.trim()) return { status: 'empty', message: decoder.prompt || 'Choose a file or paste text.' };
      return await decoder.inspect(text.trim(), samples);
    } catch (error) {
      if (error instanceof SyntaxError) return invalid('Invalid or truncated JSON. Check the complete input.');
      return { status: 'request-failure', message: 'Could not read the complete file. Select it again.' };
    }
  }

  const readers = {
    i8: 'getInt8', u8: 'getUint8', i16: 'getInt16', u16: 'getUint16',
    i32: 'getInt32', u32: 'getUint32', f32: 'getFloat32', f64: 'getFloat64'
  };

  async function sigmf(text, samples) {
    const data = JSON.parse(text);
    const g = data?.global;
    if (!object(g) || !Array.isArray(data.captures) || !Array.isArray(data.annotations)) {
      return invalid('Include a global object and arrays for captures and annotations.');
    }
    const version = g['core:version'];
    const type = g['core:datatype'];
    if (typeof version !== 'string' || typeof type !== 'string') return invalid('Include core:version and core:datatype.');
    if (version !== '1.2.6') return unsupported('Only SigMF 1.2.6 is supported.');
    const match = /^([cr])([iu]8|(?:[iu](?:16|32)|f(?:32|64))_(?:le|be))$/.exec(type);
    if (!match) return unsupported('Unsupported sample type. Check core:datatype.');
    const rate = g['core:sample_rate'];
    const channels = g['core:num_channels'];
    if (rate !== undefined && (!Number.isFinite(rate) || rate <= 0)) return invalid('Check core:sample_rate.');
    if (channels !== undefined && (!Number.isSafeInteger(channels) || channels < 1)) return invalid('Check core:num_channels.');
    const validStart = row => object(row) && Number.isSafeInteger(row['core:sample_start']) && row['core:sample_start'] >= 0;
    if (!data.captures.every(validStart) || !data.annotations.every(validStart)) {
      return invalid('Each capture and annotation needs a nonnegative core:sample_start.');
    }
    const lines = [
      'SigMF   ' + version, 'Data type   ' + type,
      'Sample rate   ' + (rate === undefined ? 'Unknown' : rate + ' Hz'),
      'Channels   ' + (channels ?? 'Unknown'),
      'Captures   ' + data.captures.length, 'Annotations   ' + data.annotations.length
    ];
    if (samples) {
      if ((channels ?? 1) !== 1 || g['core:metadata_only'] || g['core:trailing_bytes'] ||
          data.captures.some(row => row['core:header_bytes'])) {
        return unsupported('Use one channel without headers or trailing bytes, or open just the metadata.');
      }
      const [element, order] = match[2].split('_');
      const parts = match[1] === 'c' ? 2 : 1;
      const stride = Number(element.slice(1)) / 8;
      const count = samples.size / (stride * parts);
      if (!Number.isSafeInteger(count)) return invalid('Truncated sample. Choose a file with whole samples.');
      const shown = Math.min(count, 16);
      const view = new DataView(await bytes(samples.slice(0, shown * stride * parts)));
      lines.push('', 'Samples   ' + shown + ' of ' + count + (channels ? '' : ' (assuming one channel)'));
      for (let i = 0; i < shown; i++) {
        lines.push(Array.from({ length: parts }, (_, j) =>
          view[readers[element]]((i * parts + j) * stride, order === 'le')).join(', '));
      }
    }
    return summary(lines.join('\n'));
  }

  function pcap(view) {
    if (view.byteLength < 4) return invalid('Truncated PCAP file header.');
    const formats = { 0xa1b2c3d4: 6, 0xa1b23c4d: 9 };
    const little = Object.hasOwn(formats, view.getUint32(0, true));
    const precision = formats[view.getUint32(0, little)];
    if (!precision) return unsupported('Use uncompressed classic PCAP. PCAPNG is unsupported.');
    if (view.byteLength < 24) return invalid('Truncated PCAP file header.');
    if (view.getUint16(4, little) !== 2 || view.getUint16(6, little) !== 4) {
      return unsupported('Choose PCAP version 2.4.');
    }
    const word = offset => view.getUint32(offset, little);
    const snap = word(16);
    if (!snap) return invalid('Snapshot length must be positive.');
    let packets = 0, shortened = 0, captured = 0, original = 0, last;
    const rows = [];
    for (let offset = 24; offset < view.byteLength;) {
      if (offset + 16 > view.byteLength) return invalid('Truncated packet header.');
      const fraction = word(offset + 4), size = word(offset + 8), length = word(offset + 12);
      if (size > length || size > snap || fraction >= 10 ** precision) {
        return invalid('Invalid length or timestamp in packet ' + (packets + 1) + '.');
      }
      if (offset + 16 + size > view.byteLength) return invalid('Truncated packet data.');
      packets++;
      if (size < length) shortened++;
      captured += size;
      original += length;
      if (packets <= 16 || offset + 16 + size === view.byteLength) {
        last = word(offset) + '.' + String(fraction).padStart(precision, '0');
        if (packets <= 16) rows.push(packets + '   ' + last + '   ' + size + ' / ' + length);
      }
      offset += 16 + size;
    }
    const lines = [
      'PCAP 2.4   ' + view.byteLength + ' bytes', 'Link type   ' + (word(20) & 65535),
      'Snapshot length   ' + snap + ' bytes', 'Packets   ' + packets, 'Shortened packets   ' + shortened,
      'Captured / original bytes   ' + captured + ' / ' + original
    ];
    if (packets) lines.push('', 'Packet   Unix seconds   Bytes', ...rows);
    if (packets > rows.length) lines.push('Preview limited to 16 rows. Last timestamp   ' + last);
    return summary(lines.join('\n'));
  }

  function remoteId(text) {
    if (/^Pilot:\s+\S+$/.test(text)) return summary('Pilot line\nLocation withheld');
    const mac = text.startsWith('{') ? JSON.parse(text).mac : /^Drone:\s*(\S+)\s+RSSI:-?\d+(?:\s+\S+)?$/.exec(text)?.[1];
    return typeof mac === 'string' && /^(?:[\da-f]{2}:){5}[\da-f]{2}$/i.test(mac)
      ? summary('Drone record\nIdentifier and location withheld')
      : invalid('Check the detector object or mesh line.');
  }

  function ble(text) {
    if (!/^(?:[\da-f]{2}\s*)+$/i.test(text)) return invalid('Use pairs of hexadecimal digits.');
    const hex = text.replace(/\s/g, '').toLowerCase();
    const length = hex.length / 2;
    if (length > 255) return invalid('Use at most 255 bytes.');
    const [name, minimum] = hex.startsWith('4c000215') ? ['iBeacon', 25] :
      ({ '00': ['Eddystone UID', 18], '10': ['Eddystone URL', 3], '20': ['Eddystone TLM', 14] })[hex.slice(0, 2)] || [];
    if (!name) return unsupported('No supported beacon header found.');
    if (length < minimum) return invalid('Truncated beacon data.');
    return summary(name + ' header\nBytes   ' + length);
  }

  function replay(text) {
    const record = JSON.parse(text);
    if (record?.schema !== 'CyberControllerTransportTranscript@1') return unsupported('Use transcript version 1.');
    if (record.device?.simulated !== true || typeof record.device.port !== 'string' ||
        !record.device.port.startsWith('sim://') || !Array.isArray(record.events) ||
        !record.events.every(event => ['connect', 'rx_line', 'expect_text_write', 'disconnect'].includes(event?.kind))) {
      return invalid('Choose a simulated transcript with an event list.');
    }
    return summary('Simulated transcript\nEvents supplied   ' + record.events.length +
      '\nPreview only. No events replayed or hardware verified.');
  }

  function add(parent, tag, text = '', className = '') {
    const node = parent.ownerDocument.createElement(tag);
    node.textContent = text;
    if (className) node.className = className;
    parent.appendChild(node);
    return node;
  }

  function render(page, context, signal) {
    const { registry, documentId, revision } = context;
    function resolve(id) {
      if (signal.aborted || !registry || registry.reason(id, context)) return null;
      return registry.resolve({ id, registryRevision: registry.revision, documentId, revision, request: {} }, context);
    }
    if (!resolve('offline.view')) {
      page.dataset.state = 'denied';
      page.textContent = registry?.reason('offline.view', context) || 'Offline data unavailable.';
      return;
    }

    const banner = add(page, 'div', '', 'offline-row');
    add(banner, 'h2', 'Offline data');
    add(banner, 'strong', 'Synthetic fixture', 'ws-warning');
    add(banner, 'span', 'No device needed', 'ws-secondary');
    add(page, 'p', 'Use synthetic data only. This preview checks the format in your browser. It does not upload or save files.', 'ws-secondary');
    const columns = add(page, 'div', '', 'offline-columns');
    const form = add(columns, 'div', '', 'offline-input');
    const field = add(form, 'label', 'Decoder', 'offline-row');
    const decoder = add(field, 'select');
    decoder.setAttribute('aria-label', 'Decoder');
    const examples = form.ownerDocument.createElement('optgroup');
    examples.label = 'Synthetic examples';
    for (const [id, spec] of Object.entries(decoders)) {
      add(spec.example ? examples : decoder, 'option', spec.label).value = id;
    }
    decoder.appendChild(examples);
    const hint = add(form, 'p', '', 'ws-secondary');
    hint.id = 'offline-format';
    const fileLabel = add(form, 'label');
    const fileTitle = add(fileLabel, 'span');
    const file = add(fileLabel, 'input');
    file.type = 'file';
    const pasteLabel = add(form, 'label');
    const pasteTitle = add(pasteLabel, 'span');
    const input = add(pasteLabel, 'textarea', '', 'ws-data');
    input.spellcheck = false;
    input.autocomplete = 'off';
    for (const el of [decoder, file, input]) el.setAttribute('aria-describedby', hint.id);

    const actions = add(form, 'div', '', 'offline-row');
    const buttons = {};
    for (const id of ['offline.analyze', 'offline.replay', 'offline.clear']) {
      const item = registry.commands.find(command => command.id === id);
      if (!item) continue;
      const button = add(actions, 'button', item.label);
      buttons[id] = button;
      button.type = 'button';
      button.dataset.command = id;
      const reason = registry.reason(id, context);
      if (reason) {
        button.disabled = true;
        button.title = reason;
        add(form, 'p', item.label + ' unavailable. ' + reason, 'ws-warning');
      }
      button.addEventListener('click', () => {
        if (!resolve(id)) return;
        if (id === 'offline.clear') {
          reset();
          (pasteLabel.hidden ? decoder : input).focus();
        } else if (id === action()) {
          submit();
        }
      }, { signal });
    }
    const output = add(columns, 'div', '', 'offline-output');
    add(output, 'h3', 'Decoder summary');
    const status = add(output, 'p', '', 'ws-status');
    status.setAttribute('role', 'status');
    const detail = add(output, 'pre');
    detail.tabIndex = 0;
    detail.setAttribute('role', 'region');
    detail.setAttribute('aria-label', 'Decoder summary');

    const tools = add(page, 'details');
    add(tools, 'summary', 'Reference tools for saved captures');
    add(tools, 'p', 'This list does not check for installed tools, launch them or share files.', 'ws-secondary');
    const list = add(tools, 'dl');
    for (const [tool, task] of [
      ['capinfos', 'Check file format, packet count and duration.'],
      ['Wireshark', 'Inspect packets and protocol fields in PCAP or PCAPNG.'],
      ['TShark', 'Select packet fields for a text report.'],
      ['editcap', 'Convert a copy to classic PCAP. Keep the original to preserve PCAPNG metadata.']
    ]) {
      add(list, 'dt', tool);
      add(list, 'dd', task);
    }

    let generation = 0;
    const action = () => decoder.value === 'replay' ? 'offline.replay' : 'offline.analyze';
    function show(result) {
      page.dataset.state = result.status;
      status.textContent = result.message;
      detail.textContent = result.detail || '';
      detail.setAttribute('aria-busy', String(result.status === 'busy'));
      input.setAttribute('aria-invalid', String(!file.files.length && result.status === 'invalid'));
    }
    function reset() {
      generation++;
      input.value = '';
      file.value = '';
      const spec = decoders[decoder.value];
      const example = Boolean(spec.example);
      const capture = decoder.value === 'pcap';
      const replayMode = decoder.value === 'replay';
      hint.textContent = example ? 'Analyze shows a fixed synthetic example. The engine is unavailable.' :
        spec.hint + (capture ? '' : ' Text limit 256 KiB.');
      fileLabel.hidden = example;
      file.multiple = decoder.value === 'sigmf';
      file.accept = spec.accept || '';
      fileTitle.textContent = capture ? 'Open a packet capture' : file.multiple ? 'Open SigMF files' : 'Open a saved text file';
      pasteLabel.hidden = example || capture;
      pasteTitle.textContent = replayMode ? 'Or paste transcript JSON' : file.multiple ? 'Paste metadata' : 'Or paste text';
      for (const [id, button] of Object.entries(buttons)) {
        button.hidden = id !== 'offline.clear' && id !== action();
      }
      show({ status: 'empty', message: spec.prompt || (example ? 'Select Analyze to view the example.' :
        'Choose a file or paste text, then Analyze.') });
    }
    function changed(event) {
      generation++;
      if (event.target === input) file.value = '';
      else if (file.files.length) input.value = '';
      const button = buttons[action()];
      const message = button && !button.disabled ? 'Select ' + button.textContent + ' to preview.' :
        'Preview unavailable.';
      show({ status: 'empty', message });
    }
    async function submit() {
      const current = ++generation;
      show({ status: 'busy', message: 'Checking input locally…' });
      const result = await analyze(decoder.value, input.value, Array.from(file.files));
      if (!signal.aborted && current === generation) show(result);
    }
    decoder.addEventListener('change', reset, { signal });
    file.addEventListener('change', changed, { signal });
    input.addEventListener('input', changed, { signal });
    reset();
  }

  function mount(host, initial) {
    const page = add(host, 'div', '', 'offline');
    if (!host.closest('[data-workspace]')) page.dataset.workspace = '';
    let context = { revision: -1, capabilities: {} };
    let controller;
    function update(next) {
      if (!page.parentNode || next.documentId !== initial.documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= context.revision) return;
      controller?.abort();
      controller = new AbortController();
      context = { ...context, ...next, context: 'offline' };
      page.replaceChildren();
      render(page, context, controller.signal);
    }
    update(initial);
    return { update, destroy() { controller?.abort(); page.remove(); } };
  }

  const api = { version: 1, catalog, mount, analyze, validFileName };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCOffline = api;
})(globalThis);
