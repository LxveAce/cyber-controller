(function (root) {
  "use strict";

  const commandId = "calculator.calculate";
  const scales = { MHz: 1e6, GHz: 1e9, kHz: 1e3, Hz: 1 };
  const elements = ["full", "five_eighths", "half", "quarter", "eighth"];
  const decimal = /^\+?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i;

  function parseInputs(frequency, selected, factor) {
    const text = frequency.trim();
    if (!text) return { field: "freq", error: "Enter a frequency first." };
    const suffix = text.match(/(?:[gmk]?hz)$/i);
    const unit = suffix ? suffix[0].toLowerCase() : selected;
    const label = Object.keys(scales).find(name => name.toLowerCase() === unit);
    const value = suffix ? text.slice(0, suffix.index).trim() : text;
    const freq = Number(value);
    const hz = freq * scales[label];
    if (!decimal.test(value) || !(hz > 0) || !Number.isFinite(hz) || freq > Number.MAX_SAFE_INTEGER) {
      return { field: "freq", error: "Enter a positive frequency, such as 433 or 2.4 GHz." };
    }
    const vfText = factor.trim() || "1.0";
    const vf = Number(vfText);
    if (!decimal.test(vfText) || !(vf > 0 && vf <= 1)) {
      return { field: "vf", error: "Enter a velocity factor greater than 0 and at most 1." };
    }
    return { hz, request: { freq, unit, vf } };
  }

  function validReport(data, inputs) {
    const length = value => Number.isFinite(value) && value >= 0;
    return data?.freq_hz === inputs.hz && data.velocity_factor === inputs.request.vf &&
      typeof data.freq_label === "string" && typeof data.band === "string" &&
      length(data.wavelength?.cm) && length(data.wavelength.in) &&
      elements.every(key => {
        const row = data.elements?.[key];
        return typeof row?.label === "string" && length(row.cm) && length(row.in) && length(row.mm);
      }) && Array.isArray(data.notes) && data.notes.every(note => typeof note === "string");
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.textContent = text;
      node.className = style;
      parent.append(node);
      return node;
    }

    const page = add(host, "section", "", "op-calculator");
    page.setAttribute("aria-label", "Antenna");
    add(page, "h2", "Antenna Length Calculator");
    add(page, "p", "Calculate wavelength and element lengths without a radio.", "ws-secondary");
    const form = add(page, "form");
    const freq = add(add(form, "label", "Frequency"), "input", "", "ws-data");
    freq.placeholder = "433 or 2.4 GHz";
    const unit = add(add(form, "label", "Frequency unit"), "select");
    for (const name of Object.keys(scales)) add(unit, "option", name).value = name.toLowerCase();
    const vf = add(add(form, "label", "Velocity factor"), "input", "", "ws-data");
    vf.value = "1.0";
    vf.inputMode = "decimal";
    const button = add(form, "button");
    button.type = "submit";
    button.dataset.command = commandId;
    add(page, "p", "A typed frequency suffix overrides the selection. Use 1.0 for free space, " +
      "about 0.95 for bare wire or 0.66 for RG-58 coax.", "ws-secondary");
    const status = add(page, "p");
    status.setAttribute("role", "status");
    status.id = "calculator-status";
    for (const node of [freq, vf, button]) node.setAttribute("aria-describedby", status.id);
    const results = add(page, "div");
    let state = context;
    let generation = 0;

    function message(text, error = false) {
      status.className = error ? "ws-danger" : "";
      status.textContent = text;
    }

    function reset() {
      ++generation;
      results.replaceChildren();
      freq.removeAttribute("aria-invalid");
      vf.removeAttribute("aria-invalid");
      const { registry } = state;
      const command = registry.commands.find(item => item.id === commandId);
      button.textContent = command?.label || "Calculate";
      const reason = registry.reason(commandId, state) || (!state.fetch && "Calculator unavailable.");
      button.disabled = Boolean(reason);
      message(reason || "Enter a frequency and press Calculate.", Boolean(reason));
    }

    function show(data) {
      const wave = data.wavelength;
      message([data.freq_label, "Wavelength " + wave.cm + " cm / " + wave.in + " in",
        "Velocity factor " + data.velocity_factor, data.band].filter(Boolean).join(" · "));
      const table = add(results, "table");
      add(table, "caption", "Element lengths");
      const head = add(add(table, "thead"), "tr");
      for (const column of ["Element", "Centimetres", "Inches", "Millimetres"]) {
        add(head, "th", column).scope = "col";
      }
      const body = add(table, "tbody");
      for (const key of elements) {
        const item = data.elements[key];
        const row = add(body, "tr");
        add(row, "th", item.label).scope = "row";
        for (const measure of ["cm", "in", "mm"]) {
          add(row, "td", item[measure] + " " + measure, "ws-number ws-data");
        }
      }
      if (data.notes.length) {
        const notes = add(results, "ul", "", "ws-secondary");
        for (const note of data.notes) add(notes, "li", note);
      }
    }

    form.oninput = reset;
    form.onsubmit = async event => {
      event.preventDefault();
      reset();
      if (button.disabled) return;
      const inputs = parseInputs(freq.value, unit.value, vf.value);
      if (inputs.error) {
        const field = inputs.field === "freq" ? freq : vf;
        field.setAttribute("aria-invalid", "true");
        message(inputs.error, true);
        field.focus();
        return;
      }
      const current = generation;
      const { registry, revision, documentId } = state;
      message("Calculating…");
      try {
        registry.resolve({ id: commandId, documentId, revision, registryRevision: registry.revision,
          request: inputs.request }, state);
        const response = await state.fetch("/api/antenna?" + new URLSearchParams(inputs.request));
        if (current !== generation) return;
        if (response.status === 401 || response.status === 403) {
          message("Access denied. Check your sign-in and role.", true);
          return;
        }
        const data = await response.json();
        if (current !== generation) return;
        if (response.ok && validReport(data, inputs)) show(data);
        else if (response.status === 400 && typeof data?.error === "string") message(data.error, true);
        else message("Calculation failed. Check the values and try again.", true);
      } catch {
        if (current === generation) message("Calculation failed. Try again.", true);
      }
    };
    reset();
    return {
      update(next) {
        if (next.documentId !== state.documentId || !Number.isSafeInteger(next.revision) ||
            next.revision <= state.revision) return;
        state = { ...state, ...next };
        reset();
      },
      destroy() {
        ++generation;
        form.oninput = form.onsubmit = null;
        page.remove();
      },
    };
  }

  const component = { version: 1, mount, parseInputs };
  if (typeof module === "object" && module.exports) module.exports = component;
  else root.CCCalculator = component;
})(globalThis);
