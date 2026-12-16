(function (root) {
  'use strict';

  const key = path => JSON.stringify(path);
  const count = value => Number.isSafeInteger(value) && value >= 0;

  function frameView(result) {
    const { frame, captured, original, bytesWithheld, bytesHex, paths, byteSpans } = result;
    if (!count(frame) || !frame || !count(captured) || !count(original) || original < captured ||
        !count(bytesWithheld) || typeof bytesHex !== 'string' ||
        bytesHex.length !== (captured - bytesWithheld) * 2 || /[^a-fA-F0-9]/.test(bytesHex) ||
        !Array.isArray(paths) || !Array.isArray(byteSpans)) {
      throw new TypeError('Invalid frame evidence');
    }
    const bytes = Uint8Array.from(bytesHex.match(/../g) || [], pair => parseInt(pair, 16));
    const fields = new Map();
    for (const field of paths) {
      const id = key(field.path);
      if (fields.has(id)) throw new TypeError('Invalid duplicate field');
      const label = field.label || 'Unknown field';
      const type = field.type || 'unknown';
      const truncated = field.truncated === true ||
        (label.endsWith('.diagnostic') && field.value === 'truncated');
      fields.set(id, { ...field, label, type, truncated,
        value: field.value ?? (type === 'protocol' ? null : 'Unknown') });
    }
    const spans = [];
    for (const span of byteSpans) {
      const field = fields.get(key(span.path));
      if (!field || field.derived || !count(span.start) || !count(span.end) ||
          span.start >= span.end) continue;
      if (span.end > captured) field.truncated = true;
      if (span.end <= bytes.length) spans.push(span);
    }
    return { recordId: 'frame-' + frame, paths: [...fields.values()], fields, byteSpans: spans, bytes };
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const { documentId, emit } = initial;
    let current = initial;
    let split;
    let view;
    let closed = false;

    function add(parent, tag, className, text = '') {
      const node = doc.createElement(tag);
      node.className = className;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    const panel = add(host, 'section', 'protocols');
    panel.setAttribute('aria-label', 'Protocols');
    if (!host.closest('[data-workspace]')) {
      panel.dataset.workspace = '';
      panel.dataset.theme = host.closest('[data-theme]')?.dataset.theme || 'dark';
    }
    const heading = add(panel, 'div', 'protocols-heading');
    add(heading, 'h2', '', 'Protocols');
    const summary = add(heading, 'span', 'ws-secondary');
    const source = add(heading, 'span', 'protocols-source ws-secondary');
    const notice = add(panel, 'div', 'protocols-notice ws-warning');
    notice.setAttribute('role', 'status');
    const body = add(panel, 'div', 'protocols-body');
    const detail = add(panel, 'div', 'protocols-selection');
    detail.setAttribute('role', 'status');
    const trail = add(detail, 'span', 'ws-data');
    const kind = add(detail, 'span', 'ws-secondary');
    const value = add(detail, 'span', 'ws-data');

    function receive(event) {
      if (closed || event.revision !== current.revision || event.recordId !== view?.recordId) return;
      if (event.type !== 'select') return emit?.(event);
      const field = event.path && view.fields.get(key(event.path));
      const names = event.path?.map((_, i) => view.fields.get(key(event.path.slice(0, i + 1))).label);
      trail.textContent = names ? names.join(' / ') : 'Unknown field';
      kind.textContent = [field?.type, event.derived && 'Derived', event.truncated && 'Truncated',
        !event.span && 'No byte range'].filter(Boolean).join(' · ');
      value.textContent = field?.value === '' ? '""' : field?.value ?? '';
      emit?.({ ...event, label: field?.label ?? 'Unknown field' });
    }

    function clear(message) {
      split?.destroy();
      split = view = null;
      summary.textContent = trail.textContent = kind.textContent = value.textContent = '';
      notice.textContent = message;
      body.hidden = detail.hidden = true;
    }

    function display() {
      const { registry, revision, document, hasTable, fixture } = current;
      source.textContent = fixture?.synthetic ? 'Synthetic replay · Read-only' : 'Read-only';
      if (!hasTable) return clear('Open a capture in Packets to inspect its protocols.');
      const reason = registry.reason('packets.fields', current);
      if (reason) return clear(reason);
      const result = document.result;
      if (result?.error || result?.interrupted) {
        return clear('Fields unavailable. Select the frame again.');
      }
      const query = result?.query ?? result;
      if (query?.valid === false) return clear('Check the display filter and apply it again.');
      if (query?.valid && query.total === 0) return clear('No frames. Open another capture.');
      if (query?.valid && query.matched === 0) {
        return clear('No matching frames. Clear the display filter.');
      }
      if (result?.kind !== 'fields' || result.query) {
        return clear('Select a frame in Decoded fields.');
      }
      if (result.readOnly !== true) return clear('Open a read-only capture in Packets.');
      try {
        view = frameView(result);
        body.hidden = detail.hidden = false;
        split ??= root.CCTreeSplit.mount(body, { documentId, revision, emit: receive });
        split.update({ ...view, documentId, revision });
      } catch (error) {
        if (!(error instanceof TypeError)) throw error;
        return clear('Invalid field data. Reopen the capture.');
      }
      summary.textContent = 'Frame ' + result.frame + ' · ' + result.captured + ' of ' +
        result.original + ' bytes captured';
      const warnings = [];
      const missing = result.original - result.captured;
      if (missing) warnings.push(missing + (missing === 1 ? ' byte' : ' bytes') + ' not captured');
      const withheld = result.bytesWithheld;
      if (withheld) warnings.push(withheld + (withheld === 1 ? ' byte' : ' bytes') + ' not shown');
      if (view.paths.some(item => item.truncated)) warnings.push('Truncated fields');
      if (view.paths.some(item => item.label === 'Undecoded data' || item.type === 'unknown')) {
        warnings.push('Undecoded data');
      }
      notice.textContent = warnings.join(' · ');
      trail.textContent = view.paths.length ? 'Select a field or a byte to see its path.' :
        'No decoded fields. Select another frame.';
      kind.textContent = value.textContent = '';
    }

    function onResult({ detail: result }) {
      if (result !== current.document.result) return;
      if (view && (result?.query ?? result)?.valid === false) return;
      display();
    }
    const results = host.closest('#document') || host;
    results.addEventListener('result', onResult);
    display();
    return {
      update(next) {
        if (closed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
            next.revision <= current.revision) return false;
        current = next;
        display();
        return true;
      },
      destroy() {
        closed = true;
        results.removeEventListener('result', onResult);
        split?.destroy();
        panel.remove();
      }
    };
  }

  const api = Object.freeze({ version: 1, mount, frameView });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCProtocols = api;
})(globalThis);
