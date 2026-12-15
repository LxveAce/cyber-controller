(function () {
  "use strict";

  function number(value, digits = 1) {
    return value == null ? "—" : value.toLocaleString(undefined, { maximumFractionDigits: digits });
  }

  function percent(value) {
    return value == null ? "—" : number(100 * value) + "%";
  }

  function bandName(band) {
    return band === "unknown" ? "Unknown" : band + " GHz";
  }

  function mount(root, { fetch, visible }) {
    function el(tag, text, className) {
      const node = root.ownerDocument.createElement(tag);
      if (className) node.className = className;
      if (text != null) node.textContent = text;
      return node;
    }

    function button(label, action) {
      const node = el("button", label);
      node.type = "button";
      node.addEventListener("click", action);
      return node;
    }

    const controls = el("div", null, "field-row");
    function selector(label) {
      const wrapper = el("label", label + " ");
      const select = el("select");
      wrapper.append(select);
      controls.append(wrapper);
      return select;
    }

    const session = selector("Session A");
    const part = selector("WiGLE part");
    const other = selector("Compare with B");
    const run = button("Read report", read);
    const cancel = button("Cancel", () => {
      stop();
      status.textContent = "Cancelled.";
    });
    const status = el("p", "", "field-note");
    status.setAttribute("role", "status");
    const output = el("div");
    controls.append(run, button("Refresh sessions", refresh), cancel);
    root.replaceChildren(controls, status, output);

    function card(title, note) {
      const section = el("section", null, "field-card");
      section.append(el("h3", title));
      if (note) section.append(el("p", note, "field-note"));
      output.append(section);
      return section;
    }

    function table(section, headers, rows) {
      const table = el("table", null, "field-table");
      const header = el("tr");
      for (const label of headers) header.append(el("th", label));
      table.append(header);
      for (const row of rows) {
        const tr = el("tr");
        for (const cell of row) {
          const td = el("td");
          if (cell && cell.tagName) td.append(cell);
          else td.textContent = cell;
          tr.append(td);
        }
        table.append(tr);
      }
      section.append(table);
    }

    function report(data) {
      const { overview, journey, signal, wigle } = data;
      const title = data.part == null ? "Whole session" : "WiGLE part " + data.part;
      const summary = card("Overview", title + " · " + (data.name || data.id));
      summary.append(el("p", number(overview.devices) + " devices · " + number(overview.wifi) +
        " Wi-Fi · " + number(overview.bluetooth) + " Bluetooth (" + number(overview.ble) +
        " BLE, " + number(overview.bt) + " classic)"));
      summary.append(el("p", number(data.rows) + " usable rows · " + number(data.damaged_rows) +
        " damaged rows · " + number(wigle.networks) + " WiGLE networks · " +
        number(wigle.with_gps) + " with GPS"));
      if (data.truncated) summary.append(el("p", "Device limit reached. Counts are partial.", "field-warn"));

      const grade = data.grade ? data.grade + " (" + data.score + "/100)" : "No Wi-Fi grade";
      const security = card("Security · " + grade,
        "The grade describes advertised Wi-Fi capabilities. It cannot verify network security.");
      if (overview.wifi) {
        table(security, ["Mode", "Networks", "Share"], data.security.map(row =>
          [row.mode, number(row.count), percent(row.share)]));
        const strength = card("Signal", "Strongest reading per Wi-Fi device");
        table(strength, ["Signal (dBm)", "Devices", "Share of Wi-Fi"], signal.bins.map(bin => {
          const bar = el("meter", null, "field-meter");
          bar.max = overview.wifi;
          bar.value = bin.count;
          bar.setAttribute("aria-label", bin.label + " dBm");
          return [bin.label, number(bin.count), bar];
        }));
        table(strength, ["Band", "Devices", "Top channels (devices)"], signal.bands.map(row =>
          [bandName(row.band), number(row.count),
            row.channels.map(c => c.channel + " (" + number(c.count) + ")").join(", ") || "—"]));
      }

      const drive = card("Journey", "Estimates use saved observations. Compaction can omit intermediate points.");
      table(drive, ["Duration (s)", "Distance (km)", "Moving (s)", "Average (km/h)", "Top (km/h)"],
        [[number(journey.duration_s), number(journey.distance_km, 3), number(journey.moving_s),
          number(journey.average_kmh), number(journey.top_kmh)]]);
      drive.append(el("p", "Devices per km " + number(journey.per_km) +
        " · Devices per minute " + number(journey.per_minute)));
      const peak = journey.busiest_minute;
      if (peak) drive.append(el("p", "Busiest minute " + new Date(peak.time_utc * 1000).toLocaleString() +
        " · " + number(peak.count) + " discoveries"));
      const findings = card("Findings");
      for (const text of data.findings) findings.append(el("p", text));
      if (!data.findings.length) findings.append(el("p", "Nothing stands out in the saved observations."));
    }

    function comparison(data) {
      const view = card("Wi-Fi comparison", "Whole sessions · A " + data.a + " · B " + data.b);
      table(view, ["Band", "A", "B", "Combined", "Shared", "Share of A in B", "A/min", "B/min"],
        data.bands.map(row => [bandName(row.band), number(row.a), number(row.b), number(row.union),
          number(row.shared), percent(row.shared_fraction), number(row.a_per_minute), number(row.b_per_minute)]));
      view.append(el("p", "Rates use first sightings in each band, with a minimum of one minute. " +
        "Only Wi-Fi observations with a valid frequency count.", "field-note"));
      const losses = data.bands.filter(row => row.regression).map(row => bandName(row.band));
      if (losses.length) view.append(el("p", "Fewer networks in B on " + losses.join(", "), "field-warn"));
    }

    let shown = false;
    let pending;
    let sessions = [];

    function stop() {
      pending?.abort();
      pending = null;
      cancel.hidden = true;
      run.disabled = !session.value;
    }

    function selection() {
      stop();
      part.disabled = Boolean(other.value) || part.children.length <= 1;
      run.textContent = other.value ? "Compare sessions" : "Read report";
      output.replaceChildren();
      status.textContent = sessions.length ? "" : "No saved sessions.";
    }

    function option(value, label) {
      const node = el("option", label);
      node.value = value;
      return node;
    }

    function chooseSession() {
      const selected = sessions.find(s => s.id === session.value);
      part.replaceChildren(option("", "Whole session"));
      for (const item of selected?.parts || []) {
        if (item.kind === "wigle") part.append(option(String(item.index), item.filename));
      }
      part.value = "";
      other.replaceChildren(option("", "No comparison"));
      for (const item of sessions) {
        if (item !== selected) other.append(option(item.id, item.name + " · " + item.id));
      }
      other.value = "";
      other.disabled = sessions.length < 2;
      selection();
    }
    session.addEventListener("change", chooseSession);
    part.addEventListener("change", selection);
    other.addEventListener("change", selection);

    async function request(label, load, display) {
      stop();
      pending = new AbortController();
      const { signal } = pending;
      cancel.hidden = false;
      run.disabled = true;
      output.replaceChildren();
      status.textContent = label;
      try {
        const data = await load(async url => {
          const response = await fetch(url, { signal });
          const body = await response.json();
          signal.throwIfAborted();
          if (!response.ok && !body.state) throw new Error();
          return body;
        });
        if (signal.aborted) return;
        pending = null;
        display(data);
      } catch {
        if (!signal.aborted) {
          output.replaceChildren();
          status.textContent = "Unable to read the saved data. Refresh sessions and try again.";
        }
      } finally {
        if (!signal.aborted) stop();
      }
    }

    function refresh() {
      const previous = session.value;
      return request("Loading sessions…", async get => {
        const list = [];
        let cursor = 0;
        while (true) {
          const page = await get("/api/drive/sessions?cursor=" + cursor + "&limit=500");
          const rows = page.rows || page.sessions || page;
          list.push(...rows);
          if (!rows.length || !(page.next_cursor > cursor)) return list;
          cursor = page.next_cursor;
        }
      }, list => {
        sessions = list;
        session.replaceChildren(...list.map(item => option(item.id, item.name + " · " + item.id)));
        session.value = list.find(s => s.id === previous)?.id ||
          list.find(s => s.state === "stopped")?.id || list[0]?.id || "";
        chooseSession();
      });
    }

    function read() {
      const id = encodeURIComponent(session.value);
      const compare = Boolean(other.value);
      const url = compare ? "/api/drive/compare?a=" + id + "&b=" + encodeURIComponent(other.value)
        : "/api/drive/sessions/" + id + "/report" + (part.value ? "?part=" + encodeURIComponent(part.value) : "");
      return request(compare ? "Comparing sessions…" : "Reading saved observations…", get => get(url), data => {
        status.textContent = data.message || (data.state === "ok" ? "" : data.state);
        if (compare && data.bands) comparison(data);
        if (!compare && data.overview) report(data);
      });
    }

    function syncVisibility() {
      const active = visible();
      if (shown === active) return;
      shown = active;
      if (shown) return refresh();
      stop();
    }
    return { syncVisibility };
  }

  if (typeof module === "object" && module.exports) module.exports = { mount };
  else {
    const root = document.getElementById("drive-report-root");
    if (root) {
      window.CCDriveReport = mount(root, {
        fetch: window.fetch.bind(window),
        visible: () => Boolean(document.querySelector("#view-drive.on #subpanel-drive-report.on"))
      });
      window.CCDriveReport.syncVisibility();
    }
  }
})();
