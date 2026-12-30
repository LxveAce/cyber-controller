CCPanel.view("incident-report", (host, api) => {
  "use strict";

  const {el} = api;
  const categories = ["EVILTWIN", "BEACON_FORGE", "DEAUTH_FORGE", "DEAUTH_FLOOD",
    "PROBE_FLOOD", "CSA_SPOOF", "SSID_CONFUSION"];
  const malformed = ["invalid-json", "invalid-field-set", "invalid-string-field",
    "invalid-clock-field", "not-an-object", "line-exceeds-16KiB"];
  const statuses = ["admitted", "unsupported", "malformed"];
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const clock = n => count(n) && n <= 0xffffffff;
  const exact = (value, keys) => value && Object.keys(value).length === keys.length &&
    keys.every(key => Object.hasOwn(value, key));
  const invalid = "Could not verify the incident report. Choose the file again.";
  const pageSize = 100;
  let revision = 0;

  async function read(body) {
    if (typeof body.text !== "string") throw new Error(invalid);
    const bytes = new TextEncoder().encode(body.text);
    if (bytes.length !== body.size) throw new Error(invalid);
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    if (Array.from(hash, n => n.toString(16).padStart(2, "0")).join("") !== body.sha256) {
      throw new Error(invalid);
    }
    const report = JSON.parse(body.text);
    const {report_identity: file, coverage: c, clock_uncertainty: clocks} = report;
    const counts = ["total_lines", "blank", ...statuses];
    if (!exact(report, ["format", "report_identity", "coverage", "clock_uncertainty",
      "events", "unsupported", "malformed"]) || report.format !== "cc-incident-report-v1" ||
      !exact(file, ["file_sha256", "file_bytes"]) || typeof file.file_sha256 !== "string" ||
      !/^[0-9a-f]{64}$/.test(file.file_sha256) || !count(file.file_bytes) || file.file_bytes > 2 * 1024 * 1024 ||
      !exact(clocks, ["global_chronology", "ts", "epoch", "peer"]) ||
      clocks.global_chronology !== "unsupported" || !Object.values(clocks).every(v => typeof v === "string") ||
      !exact(c, [...counts, "truncated", "truncation_reason", "final_line_without_newline"]) ||
      !counts.every(key => count(c[key])) || c.total_lines > 10000 || c.total_lines > file.file_bytes ||
      typeof c.truncated !== "boolean" || typeof c.final_line_without_newline !== "boolean" ||
      (c.truncated ? c.total_lines !== 10000 || !c.truncation_reason ||
        typeof c.truncation_reason !== "string" : c.truncation_reason !== null)) {
      throw new Error(invalid);
    }

    const lines = new Map();
    for (const status of statuses) {
      const admitted = status === "admitted";
      const entries = admitted ? report.events : report[status];
      if (!Array.isArray(entries) || entries.length !== c[status]) throw new Error(invalid);
      for (const row of entries) {
        const {line, category = null, ts = null, epoch = null, reason = null} = row;
        const valid = admitted
          ? exact(row, ["line", "category", "ts", "epoch"]) && categories.includes(category) &&
            clock(ts) && clock(epoch)
          : exact(row, ["line", "reason"]) && (status === "unsupported"
            ? reason === "unsupported-type" : malformed.includes(reason));
        if (!valid || !count(line) || line < 1 || line > c.total_lines || lines.has(line)) {
          throw new Error(invalid);
        }
        lines.set(line, {line, status, category, ts, epoch, reason});
      }
    }
    if (lines.size + c.blank !== c.total_lines) throw new Error(invalid);
    return {report, rows: [...lines.values()].sort((a, b) => a.line - b.line)};
  }

  const downloads = new Map();
  function revoke(url) {
    clearTimeout(downloads.get(url));
    downloads.delete(url);
    URL.revokeObjectURL(url);
  }

  function clear() {
    revision++;
    for (const url of downloads.keys()) revoke(url);
    host.replaceChildren();
  }

  const picker = host.closest("section").querySelector(".ws-file");
  function replacing(event) {
    if (event.target.files?.length || event.dataTransfer?.files.length) clear();
  }
  picker.addEventListener("change", replacing, true);
  picker.addEventListener("drop", replacing, true);

  function show(text, {report, rows}) {
    const {report_identity: file, coverage: c} = report;
    const coverage = el("div", {className: "inc-coverage"});
    coverage.append(el("strong", {textContent: c.total_lines + " lines · " + c.admitted + " admitted · " +
      c.blank + " blank · " + c.unsupported + " unsupported · " + c.malformed + " malformed"}),
      el("code", {textContent: file.file_bytes + " bytes · File SHA-256 " + file.file_sha256}),
      "Claimed clocks are unverified. Global ordering is unsupported. Source authenticity is unknown.");
    if (!c.admitted) coverage.append(el("strong", {textContent: "No admitted events. This is not an all-clear."}));
    if (c.final_line_without_newline) coverage.append(" Missing final newline.");
    if (c.truncated) coverage.append(el("strong", {textContent: "Truncated. " + c.truncation_reason}));

    const filters = el("div", {className: "inc-line"});
    function field(label, input) {
      const wrap = el("label", {textContent: label});
      wrap.append(input);
      filters.append(wrap);
      return input;
    }
    function choice(label, values) {
      const select = field(label, el("select"));
      for (const value of ["all", ...values]) select.append(el("option", {textContent: value}));
      return select;
    }
    const status = choice("Status", statuses);
    const category = choice("Category", categories);
    const first = field("From line", el("input", {type: "number", min: 1, step: 1}));
    const last = field("Through line", el("input", {type: "number", min: 1, step: 1}));
    const search = field("Search", el("input", {type: "search", autocomplete: "off",
      placeholder: "Status, category or reason"}));
    const summary = el("span", {role: "status"});
    const previous = el("button", {type: "button", textContent: "Previous"});
    const next = el("button", {type: "button", textContent: "Next"});
    const pager = el("div", {className: "inc-line"});
    pager.append(previous, next, summary);
    const region = el("div", {className: "inc-scroll", tabIndex: 0, role: "region",
      "aria-label": "Rows in physical line order"});
    const table = el("table", {"aria-label": "Incident rows"});
    const header = table.createTHead().insertRow();
    for (const title of ["Line", "Status", "Category", "Claimed uptime", "Claimed RTC", "Reason"]) {
      header.append(el("th", {textContent: title, scope: "col"}));
    }
    const body = table.createTBody();
    region.append(table);

    const actions = el("div", {className: "inc-line"});
    const preview = el("button", {type: "button", textContent: "Full preview", "aria-expanded": "false"});
    const full = el("pre", {role: "region", "aria-label": "Full report", tabIndex: 0, hidden: true});
    const download = el("button", {type: "button", textContent: "Download report"});
    const save = el("button", {type: "button", textContent: "Save matches"});
    const reset = el("button", {type: "button", textContent: "Clear report"});
    const message = el("span", {role: "status"});
    actions.append(preview, download, save, reset, message);
    host.append(coverage, filters, pager, region, actions, full);

    let matches, start;
    function page(offset, error = "") {
      start = offset;
      const end = Math.min(matches.length, start + pageSize);
      summary.textContent = error || (matches.length ? matches.length + " of " + rows.length +
        " rows · Showing " + (start + 1) + " to " + end : "No matches. 0 of " + rows.length + " rows.");
      previous.disabled = start === 0;
      next.disabled = end === matches.length;
      save.disabled = !matches.length;
      body.replaceChildren();
      region.hidden = !matches.length;
      region.scrollTop = 0;
      for (const row of matches.slice(start, end)) {
        const tr = body.insertRow();
        for (const value of [row.line, row.status, row.category, row.ts, row.epoch, row.reason]) {
          tr.insertCell().textContent = value ?? "";
        }
      }
    }

    function filter() {
      const low = first.value ? first.valueAsNumber : 1;
      const high = last.value ? last.valueAsNumber : Infinity;
      const inverted = first.valueAsNumber > last.valueAsNumber;
      const long = Array.from(search.value).length > 256;
      first.setAttribute("aria-invalid", String(!first.validity.valid || inverted));
      last.setAttribute("aria-invalid", String(!last.validity.valid || inverted));
      search.setAttribute("aria-invalid", String(long));
      const error = long ? "Search is limited to 256 characters." :
        inverted ? "The first line must come before or equal the last line." :
        !first.validity.valid || !last.validity.valid ? "Enter positive whole line numbers." : "";
      const query = search.value.trim().toLowerCase();
      matches = error ? [] : rows.filter(row => row.line >= low && row.line <= high &&
        (status.value === "all" || status.value === row.status) &&
        (category.value === "all" || category.value === row.category) &&
        [row.status, row.category, row.reason].some(value => value?.toLowerCase().includes(query)));
      message.textContent = "";
      page(0, error);
    }

    function request(name, data) {
      const link = el("a", {download: name});
      try {
        link.href = URL.createObjectURL(new Blob([data], {type: "application/json"}));
        link.click();
        message.textContent = "Download requested.";
      } catch {
        message.textContent = "Download failed. Try again.";
      } finally {
        if (link.href) downloads.set(link.href, setTimeout(revoke, 30000, link.href));
      }
    }

    filters.oninput = filter;
    previous.onclick = () => page(start - pageSize);
    next.onclick = () => page(start + pageSize);
    preview.onclick = () => {
      full.hidden = !full.hidden;
      full.textContent = full.hidden ? "" : text;
      preview.setAttribute("aria-expanded", String(!full.hidden));
    };
    download.onclick = () => request("cc-incident-report.json", text);
    save.onclick = () => {
      if (!matches.length) return;
      const selection = {format: "cc-incident-matches/1", report_identity: file, coverage: c,
        clock_uncertainty: report.clock_uncertainty, matched: matches.length, rows: matches};
      request("cc-incident-matches.json", JSON.stringify(selection, null, 2) + "\n");
    };
    reset.onclick = () => {
      clear();
      picker.querySelector("button").focus();
    };
    filter();
  }

  host.classList.add("incidents");
  return {
    update(body) {
      clear();
      const current = revision;
      read(body).then(data => {
        if (current === revision) show(body.text, data);
      }).catch(() => {
        if (current === revision) host.replaceChildren(el("p", {role: "alert", textContent: invalid}));
      });
    },
    destroy() {
      picker.removeEventListener("change", replacing, true);
      picker.removeEventListener("drop", replacing, true);
      clear();
    }
  };
});
