/* Treat scan output as untrusted text, even when the scanner runs
 * locally through Nmap or the built-in scanner. Host names,
 * banners and script output can come from the network.
 * Nearby devices choose the names a Marauder board hears.
 *
 * Validate replies before updating the inventory. A radio survey
 * can return sightings without any host records, so the view needs
 * to distinguish it from a host scan that got no replies.
 */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) { module.exports = factory(); return; }
  root.CCReconPanel = factory();
  const doc = root.document;
  if (!doc) return;
  function init() {
    const mountPoint = doc.getElementById("recon-root");
    if (!mountPoint) return;
    root.CCRecon = root.CCReconPanel.mount(doc, mountPoint, {
      fetch: (path, options) => root.fetch(path, options),
      csrf: root.CSRF_TOKEN || "",
      setTimeout: (run, ms) => root.setTimeout(run, ms),
      clearTimeout: id => root.clearTimeout(id),
      visible: () => !doc.hidden && !!doc.querySelector('.view.on[data-view="recon"]'),
    });
    doc.addEventListener("visibilitychange", () => root.CCRecon.syncVisibility());
    root.CCRecon.syncVisibility();
  }
  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", init);
  else init();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // Only recognized scan states can drive the view.
  const SCAN_ID = /^\d{8}-\d{6}-[0-9a-f]{4}$/;
  const STATES = ["running", "done", "cancelled", "failed", "interrupted"];
  const ENGINES = ["nmap", "builtin", "import", "radio"];
  const LEVELS = ["routine", "intrusive", "disruptive"];
  const SIGHTING_KINDS = ["ap", "station", "probe", "ble_device", "ble_report"];
  // A listening survey returns sightings without a host list.
  const SURVEY_COMMANDS = ["scanall", "sniffbt"];
  const UNREADABLE = "The app sent an answer this page could not read.";

  const isRecord = value => value !== null && typeof value === "object" && !Array.isArray(value);
  function need(ok) { if (!ok) throw new Error(UNREADABLE); }
  function text(value) { need(typeof value === "string"); return value; }
  function texts(value) { need(Array.isArray(value)); return value.map(text); }
  function number(value) { need(typeof value === "number" && Number.isFinite(value)); return value; }
  function maybe(value, parse) { return value === null || value === undefined ? null : parse(value); }
  function list(value, parse) { need(Array.isArray(value)); return value.map(parse); }

  function parseEngines(value) {
    need(isRecord(value) && isRecord(value.nmap) && isRecord(value.builtin));
    need(typeof value.nmap.available === "boolean");
    // An empty list means no boards are available to listen.
    const boards = value.radio === undefined ? [] : (need(isRecord(value.radio)),
      list(value.radio.boards, board => {
        need(isRecord(board) && text(board.port) !== "");
        return { port: board.port, version: text(board.version) };
      }));
    // The firmware names each service and the server supplies its port.
    // The reply is an object whose key order can vary, so use port
    // order to keep the choices stable. An empty reply must leave the
    // list empty.
    const services = value.radio === undefined || value.radio.services === undefined ? []
      : (need(isRecord(value.radio.services)), Object.keys(value.radio.services).map(name =>
        ({ name, port: number(value.radio.services[name]) })).sort((a, b) => a.port - b.port));
    return { nmap: { available: value.nmap.available, path: text(value.nmap.path),
      version: text(value.nmap.version) }, boards, services };
  }

  function parseProfiles(value) {
    need(isRecord(value));
    return list(value.profiles, profile => {
      need(isRecord(profile));
      return { id: text(profile.id), label: text(profile.label), args: texts(profile.args),
        description: text(profile.description) };
    });
  }

  function parseCheck(value) {
    need(isRecord(value) && LEVELS.includes(value.level));
    return { level: value.level, reasons: texts(value.reasons), notes: texts(value.notes),
      argv: maybe(value.argv, texts), estimate: maybe(value.estimate, number) };
  }

  function parseSummary(value) {
    need(isRecord(value) && typeof value.id === "string" && SCAN_ID.test(value.id));
    need(STATES.includes(value.state) && ENGINES.includes(value.engine));
    return {
      id: value.id, state: value.state, engine: value.engine, label: text(value.label),
      command: text(value.command), targets: texts(value.targets), scanner: text(value.scanner),
      message: text(value.message), startedAt: maybe(value.started_at, text),
      finishedAt: maybe(value.finished_at, text), elapsed: maybe(value.elapsed_s, number),
      hostsUp: maybe(value.hosts_up, number), hostsDown: maybe(value.hosts_down, number),
      hostsTotal: maybe(value.hosts_total, number), warnings: texts(value.warnings),
    };
  }

  function parseScript(value) {
    need(isRecord(value));
    return { id: text(value.id), output: text(value.output) };
  }

  function parsePort(value) {
    need(isRecord(value));
    const service = maybe(value.service, raw => {
      need(isRecord(raw));
      return { name: text(raw.name), product: text(raw.product), version: text(raw.version),
        extra: text(raw.extrainfo) };
    });
    return { protocol: text(value.protocol), port: maybe(value.port, number),
      state: text(value.state), reason: text(value.reason), service,
      scripts: list(value.scripts, parseScript) };
  }

  function parseHost(value) {
    need(isRecord(value));
    const host = {
      status: text(value.status), reason: text(value.reason),
      addresses: list(value.addresses, raw => {
        need(isRecord(raw));
        return { addr: text(raw.addr), type: text(raw.type), vendor: text(raw.vendor) };
      }),
      hostnames: list(value.hostnames, raw => { need(isRecord(raw)); return text(raw.name); }),
      ports: list(value.ports, parsePort),
      os: list(value.os_matches, raw => {
        need(isRecord(raw));
        return { name: text(raw.name), accuracy: maybe(raw.accuracy, number) };
      }),
      uptime: maybe(value.uptime_s, number), distance: maybe(value.distance, number),
      scripts: list(value.scripts, parseScript),
      hops: maybe(value.trace, raw => {
        need(isRecord(raw));
        return list(raw.hops, hop => {
          need(isRecord(hop));
          return { ttl: maybe(hop.ttl, number), addr: text(hop.addr), host: text(hop.host),
            rtt: maybe(hop.rtt_ms, number) };
        });
      }),
    };
    host.key = hostKey(host);
    return host;
  }

  function parseProgress(value) {
    return maybe(value, raw => {
      need(isRecord(raw));
      return { task: text(raw.task), percent: maybe(raw.percent, number),
        remaining: maybe(raw.remaining_s, number) };
    });
  }

  /* What a board heard. The name is whatever was in the air. */
  function parseSighting(value) {
    need(isRecord(value) && SIGHTING_KINDS.includes(value.kind));
    return { kind: value.kind, address: text(value.address), name: text(value.name),
      channel: maybe(value.channel, number), rssi: maybe(value.rssi, number),
      best: maybe(value.rssi_best, number), ap: text(value.ap), rows: number(value.rows),
      firstSeen: text(value.first_seen), lastSeen: text(value.last_seen) };
  }

  function parseScan(value) {
    need(isRecord(value) && isRecord(value.scan));
    const scan = parseSummary(value.scan);
    scan.hosts = list(value.scan.hosts, parseHost);
    // A scan that is no survey comes with none of these, or with an empty list.
    scan.sightings = value.sightings === undefined ? [] : list(value.sightings, parseSighting);
    scan.notKept = value.sightings_not_kept === undefined ? 0 : number(value.sightings_not_kept);
    scan.sightingsUnreadable = value.sightings_unreadable === true;
    return { scan, progress: parseProgress(value.progress) };
  }

  function parseInventory(value) {
    need(isRecord(value));
    return {
      hosts: list(value.hosts, raw => {
        need(isRecord(raw));
        return { key: text(raw.key), host: parseHost(raw.host), scans: texts(raw.scans),
          firstSeen: maybe(raw.first_seen, text), lastSeen: maybe(raw.last_seen, text),
          macs: texts(raw.macs) };
      }),
      sightings: list(value.sightings, raw => {
        need(isRecord(raw));
        return { ...parseSighting(raw.sighting), scans: texts(raw.scans) };
      }),
      links: list(value.links, raw => {
        need(isRecord(raw) && SIGHTING_KINDS.includes(raw.kind));
        return { host: text(raw.host), kind: raw.kind, address: text(raw.address), by: text(raw.by) };
      }),
      unreadable: texts(value.unreadable),
    };
  }

  function parseStarted(value) { need(isRecord(value)); return parseSummary(value.scan); }

  function parseList(value) { need(isRecord(value)); return list(value.scans, parseSummary); }

  function parseOutput(value) {
    need(isRecord(value) && typeof value.done === "boolean");
    need(Number.isSafeInteger(value.next) && value.next >= 0);
    return { text: text(value.text), next: value.next, done: value.done };
  }

  function parseCompare(value) {
    need(isRecord(value));
    return {
      added: list(value.hosts_added, parseHost), removed: list(value.hosts_removed, parseHost),
      unchanged: number(value.unchanged_hosts),
      changed: list(value.hosts_changed, raw => {
        need(isRecord(raw));
        return {
          key: text(raw.key), host: parseHost(raw.new),
          opened: list(raw.ports_added, parsePort), closed: list(raw.ports_removed, parsePort),
          changed: list(raw.ports_changed, pair => {
            need(isRecord(pair));
            return { old: parsePort(pair.old), now: parsePort(pair.new) };
          }),
          statusChanged: raw.status_changed === true, namesChanged: raw.hostnames_changed === true,
          osChanged: raw.os_changed === true,
        };
      }),
    };
  }

  /* A refusal the server explains: {error, message, ...}. Anything else reads as unreadable. */
  function parseRefusal(value) {
    if (!isRecord(value) || typeof value.error !== "string") return { error: "", message: UNREADABLE };
    const reasons = Array.isArray(value.reasons) ? value.reasons.filter(r => typeof r === "string") : [];
    const notes = Array.isArray(value.notes) ? value.notes.filter(r => typeof r === "string") : [];
    return { error: value.error, field: typeof value.field === "string" ? value.field : "",
      message: typeof value.message === "string" ? value.message : "",
      level: LEVELS.includes(value.level) ? value.level : "", reasons, notes };
  }

  // A host can have a hardware address but no IP address.
  function address(host) {
    const found = host.addresses.find(a => a.type === "ipv4" || a.type === "ipv6");
    return found ? found.addr : "";
  }
  function hardware(host) {
    const mac = host.addresses.find(a => a.type === "mac");
    return mac ? (mac.vendor ? mac.addr + " " + mac.vendor : mac.addr) : "";
  }
  function hostKey(host) {
    const mac = host.addresses.find(a => a.type === "mac");
    return address(host) || (mac ? mac.addr : "") || host.hostnames[0] || "";
  }
  function bestOs(host) {
    let best = null;
    for (const guess of host.os) if (!best || (guess.accuracy || 0) > (best.accuracy || 0)) best = guess;
    return best ? best.name : "";
  }
  function openPorts(host) { return host.ports.filter(port => port.state === "open").length; }

  /* A sortable form of an address: [family, numbers...]. IPv4 before IPv6, no address last. */
  function addressOrder(addr) {
    const v4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(addr);
    if (v4) return [4, ...v4.slice(1).map(Number)];
    if (addr.includes(":")) {
      const [head, tail] = addr.split("%")[0].split("::");
      const left = head ? head.split(":") : [];
      const right = tail === undefined ? [] : tail ? tail.split(":") : [];
      const groups = tail === undefined ? left
        : [...left, ...Array(Math.max(0, 8 - left.length - right.length)).fill("0"), ...right];
      const numbers = groups.map(group => parseInt(group, 16));
      if (numbers.length === 8 && numbers.every(n => n >= 0 && n <= 0xffff)) return [6, ...numbers];
    }
    return [9];
  }
  function compareOrder(a, b) {
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
      if (a[i] === undefined) return -1;
      if (b[i] === undefined) return 1;
      if (a[i] !== b[i]) return a[i] - b[i];
    }
    return 0;
  }

  const COLUMNS = {
    address: host => address(host),
    name: host => (host.hostnames[0] || "").toLowerCase(),
    hardware: host => hardware(host).toLowerCase(),
    os: host => bestOs(host).toLowerCase(),
    open: host => openPorts(host),
  };

  function sortHosts(hosts, column, descending) {
    const read = COLUMNS[column] || COLUMNS.address;
    const byAddress = (a, b) => compareOrder(addressOrder(address(a)), addressOrder(address(b)));
    const sorted = hosts.slice().sort((a, b) => {
      if (column === "address" || !COLUMNS[column]) return byAddress(a, b);
      const x = read(a), y = read(b);
      // Empty cells go last whichever way the column is sorted.
      if ((x === "") !== (y === "")) return (x === "" ? 1 : -1) * (descending ? -1 : 1);
      return (x < y ? -1 : x > y ? 1 : 0) || byAddress(a, b) * (descending ? -1 : 1);
    });
    return descending ? sorted.reverse() : sorted;
  }

  function filterHosts(hosts, query) {
    const wanted = query.trim().toLowerCase();
    if (!wanted) return hosts;
    const port = /^\d{1,5}$/.test(wanted) ? Number(wanted) : null;
    return hosts.filter(host =>
      host.addresses.some(a => a.addr.toLowerCase().startsWith(wanted) ||
        a.vendor.toLowerCase().includes(wanted)) ||
      host.hostnames.some(name => name.toLowerCase().includes(wanted)) ||
      host.ports.some(p => p.port === port ||
        (p.service && (p.service.name.toLowerCase().includes(wanted) ||
          p.service.product.toLowerCase().includes(wanted)))));
  }

  /* One row per protocol, port and service across the scan, with the hosts that have it open. */
  function services(hosts) {
    const rows = new Map();
    for (const host of hosts) {
      for (const port of host.ports) {
        if (port.state !== "open") continue;
        const s = port.service || { name: "", product: "", version: "" };
        const id = [port.protocol, port.port, s.name, s.product, s.version].join("\u0000");
        if (!rows.has(id)) {
          rows.set(id, { protocol: port.protocol, port: port.port, name: s.name, product: s.product,
            version: s.version, hosts: [] });
        }
        rows.get(id).hosts.push(host.key);
      }
    }
    return [...rows.values()].sort((a, b) => (a.port || 0) - (b.port || 0) ||
      a.protocol.localeCompare(b.protocol) || a.name.localeCompare(b.name));
  }

  // Use the same units for host uptime and estimated time remaining.
  function duration(seconds) {
    const s = Math.max(0, Math.round(seconds));
    if (s < 60) return s + " s";
    if (s < 3600) return Math.floor(s / 60) + " min " + (s % 60) + " s";
    return Math.floor(s / 3600) + " h " + Math.floor((s % 3600) / 60) + " min";
  }

  function hostCount(scan) {
    const up = scan.hostsUp !== null ? scan.hostsUp
      : scan.hosts ? scan.hosts.filter(h => h.status === "up").length : null;
    if (up === null) return "";
    // The board reports replies without a total. Count only addresses
    // that answered so the label doesn't imply a complete host count.
    if (scan.engine === "radio") return up + (up === 1 ? " host answered" : " hosts answered");
    return up + (up === 1 ? " host up" : " hosts up");
  }

  /* A survey listens through a board and finds sightings, not hosts. */
  function isSurvey(scan) {
    return scan.engine === "radio" && SURVEY_COMMANDS.includes(scan.command);
  }

  /* A board sweep on its joined network has no natural end.
   * Stopping it is the normal way to finish. */
  function isSweep(scan) {
    return scan.engine === "radio" && /^(pingscan|arpscan)$|^portscan -s /.test(scan.command);
  }

  /* Stopping a survey or sweep is different from cancelling a finite scan. */
  function stopWords(scan) {
    return isSurvey(scan) ? "Stop listening" : isSweep(scan) ? "Stop sweep" : "Cancel scan";
  }

  function sightingCount(scan) {
    if (!scan.sightings) return "";
    return scan.sightings.length + (scan.sightings.length === 1 ? " sighting" : " sightings");
  }

  function describeState(scan) {
    const survey = isSurvey(scan);
    const count = survey ? sightingCount(scan) : hostCount(scan);
    if (scan.state === "running") {
      return (survey ? "Listening" : "Running") + (count ? ". " + count + " so far." : ".");
    }
    if (scan.state === "done") {
      return "Done" + (count ? ". " + count + "." : ".") + (scan.message ? " " + scan.message : "");
    }
    if (scan.state === "cancelled") {
      return "Cancelled. What it found before that is kept" + (count ? ": " + count + "." : ".");
    }
    if (scan.state === "failed") return "Failed. " + (scan.message || "The scanner gave no reason.");
    return "Interrupted. " + (scan.message || "The app closed while this scan was running.");
  }

  // Each kind of sighting has its own columns. A name can identify
  // a network or a device, so keep the name label with the kind
  // and omit fields the board never reports for it.
  const KINDS = {
    ap: { one: "access point", many: "access points", name: "Network name",
      columns: ["address", "name", "channel", "signal"] },
    station: { one: "station", many: "stations", columns: ["address", "ap"] },
    probe: { one: "probe request", many: "probe requests", name: "Asked for",
      columns: ["address", "name", "channel", "signal"] },
    ble_device: { one: "Bluetooth device", many: "Bluetooth devices", name: "Name",
      columns: ["address", "name", "signal"] },
    ble_report: { one: "Bluetooth report", many: "Bluetooth reports", name: "Label",
      columns: ["name", "signal"] },
  };
  // WiFiScan.cpp prints the name or its fallback address under the same label.
  const REPORT_NOTE = "A Bluetooth report is what the board printed for an advertisement: its " +
    "name, or its address where it had no name. The row does not say which, so a report is " +
    "counted and is not taken for a device.";
  const capital = words => words.charAt(0).toUpperCase() + words.slice(1);
  const countOf = (count, kind) => count + " " + (count === 1 ? KINDS[kind].one : KINDS[kind].many);

  /* By kind, then the strongest first. One with no signal comes after those with one. */
  function sortSightings(sightings) {
    const strength = seen => seen.best === null ? -Infinity : seen.best;
    const name = seen => seen.address + " " + seen.name + " " + seen.ap;
    return sightings.slice().sort((a, b) =>
      SIGHTING_KINDS.indexOf(a.kind) - SIGHTING_KINDS.indexOf(b.kind) ||
      (strength(b) === strength(a) ? 0 : strength(b) - strength(a)) ||
      (name(a) < name(b) ? -1 : name(a) > name(b) ? 1 : 0));
  }

  /* Keep the kind order stable even when some groups are missing. */
  function groupSightings(sightings) {
    const sorted = sortSightings(sightings);
    return SIGHTING_KINDS
      .map(kind => ({ kind, sightings: sorted.filter(seen => seen.kind === kind) }))
      .filter(group => group.sightings.length);
  }

  function signal(seen) {
    if (seen.rssi === null) return "";
    const best = seen.best !== null && seen.best !== seen.rssi ? " (best " + seen.best + ")" : "";
    return seen.rssi + " dBm" + best;
  }

  /* A single observation needs no time range. */
  function heard(seen, now) {
    const first = localTime(seen.firstSeen, now), last = localTime(seen.lastSeen, now);
    return !first || !last || first === last ? last || first : first + " to " + last;
  }

  /* A listening survey has a source board but no target list. */
  function subject(scan) {
    const targets = scan.targets.join(" ");
    // A board has no targets until it has printed its own subnet, and a survey never has.
    return scan.engine === "radio" ? targets || scan.scanner : targets;
  }

  const XML_EXPORT_NOTE = "The XML export is Nmap's own file. It holds the command as it was " +
    "typed, passwords included.";

  /* The files a scan can be saved as. Only Nmap writes Nmap XML, and an import is one. */
  function exportsOf(scan) {
    return scan.engine === "nmap" || scan.engine === "import" ? ["xml", "json", "csv"]
      : ["json", "csv"];
  }

  /* A full survey keeps new sightings at the expense of older ones. */
  function notKeptLine(count) {
    return "This survey is full. " + count + (count === 1
      ? " older sighting was dropped for a newer one."
      : " older sightings were dropped for newer ones.");
  }

  /* Surveys lack host data. Other scans can also carry sightings. */
  function tabsFor(scan) {
    if (isSurvey(scan)) return ["sightings", "output"];
    const sightings = scan.sightings && scan.sightings.length ? ["sightings"] : [];
    return ["hosts", "services", "host", ...sightings, "output", "compare"];
  }

  /* Use Maps because keys come from the network. Link hosts by hardware
   * address and distinguish sightings by both kind and address. */
  function linksOf(inventory) {
    const byHost = new Map(), bySighting = new Map(), names = new Map();
    const add = (map, key, value) => { map.set(key, [...(map.get(key) || []), value]); };
    for (const seen of inventory.sightings) names.set(seen.kind + " " + seen.address, seen.name);
    for (const link of inventory.links) {
      const key = link.kind + " " + link.address;
      add(byHost, link.host, capital(KINDS[link.kind].one) + " " + link.address +
        (names.get(key) ? " (" + names.get(key) + ")" : ""));
      add(bySighting, key, link.host);
    }
    return { byHost, bySighting };
  }

  function describeProgress(progress) {
    if (!progress) return "";
    const parts = [];
    if (progress.percent !== null) parts.push(Math.round(progress.percent) + "%");
    if (progress.task) parts.push(progress.task);
    if (progress.remaining !== null) parts.push("about " + duration(progress.remaining) + " left");
    return parts.join(" · ");
  }

  /* When the scan started, in local time. An imported file can be years old, so anything
     that is not from today carries its date. */
  function startedTime(scan, now) { return localTime(scan.startedAt, now); }

  function localTime(iso, now) {
    const when = iso ? new Date(iso) : null;
    if (!when || Number.isNaN(when.getTime())) return "";
    const two = n => String(n).padStart(2, "0");
    const day = date => date.getFullYear() + "-" + two(date.getMonth() + 1) + "-" + two(date.getDate());
    const time = two(when.getHours()) + ":" + two(when.getMinutes());
    return day(when) === day(now || new Date()) ? time : day(when) + " " + time;
  }

  /* The reason for an empty table depends on how the scan ran. */
  function noHosts(scan, down, filtering) {
    if (filtering) return "No host matches the filter.";
    if (scan.engine === "radio") {
      return scan.state === "running" ? "Nothing has answered yet." : "Nothing answered.";
    }
    if (scan.state === "running") return "No hosts yet.";
    const rest = !down ? "" : " " + down + (down === 1 ? " host" : " hosts") +
      " did not answer: tick “Show hosts that are down” to list " + (down === 1 ? "it." : "them.");
    // The built-in scanner records -Pn when it was told to skip its check for live hosts.
    if (scan.engine === "builtin" && !(scan.command + " ").includes(" -Pn ")) {
      return "No host answered the check for live hosts." + rest + " A host behind a firewall, " +
        "or this computer itself, may not answer that check. Turn off “Find live hosts first” " +
        "and scan again to try its ports anyway.";
    }
    return "This scan found no host that is up." + rest;
  }

  function describeCheck(check) {
    const lines = [];
    if (check.level === "intrusive") lines.push("Intrusive: this scan asks before it runs.");
    if (check.level === "disruptive") {
      lines.push("Disruptive: this scan can take a service down. It asks before it runs.");
    }
    lines.push(...check.reasons, ...check.notes);
    if (check.estimate !== null) lines.push("Up to " + check.estimate.toLocaleString("en-US") + " port checks.");
    return lines;
  }

  // Selection and output offsets belong to the same scan.
  function initial() {
    return { scans: [], selected: null, scan: null, scanError: "", progress: null, output: "", offset: 0,
      outputDone: false, hostKey: null, diff: null, compareWith: null };
  }

  function cleared(state, selected) {
    return { ...state, selected, scan: null, scanError: "", progress: null, output: "", offset: 0,
      outputDone: false, hostKey: null, diff: null, compareWith: null };
  }

  function reduce(state, action) {
    switch (action.type) {
      case "list": {
        const kept = action.scans.some(scan => scan.id === state.selected);
        return kept ? { ...state, scans: action.scans } : { ...cleared(state, null), scans: action.scans };
      }
      case "started":
        return { ...cleared(state, action.scan.id),
          scans: [action.scan, ...state.scans.filter(scan => scan.id !== action.scan.id)] };
      case "select":
        return action.id === state.selected ? state : cleared(state, action.id);
      case "scanError":
        return { ...state, scanError: action.message };
      case "scan": {
        if (action.scan.id !== state.selected) return state;      // an answer for another scan
        const summary = { ...action.scan };
        delete summary.hosts;
        delete summary.sightings;
        const hostKey = action.scan.hosts.some(host => host.key === state.hostKey) ? state.hostKey : null;
        return { ...state, scan: action.scan, scanError: "", progress: action.progress, hostKey,
          scans: state.scans.map(scan => scan.id === summary.id ? summary : scan) };
      }
      case "output":
        // An answer is used once: only when it continues from where the text now ends.
        if (action.id !== state.selected || action.offset !== state.offset) return state;
        return { ...state, output: state.output + action.text, offset: action.next,
          outputDone: action.done };
      case "host":
        return { ...state, hostKey: action.key };
      case "deleted": {
        const scans = state.scans.filter(scan => scan.id !== action.id);
        return action.id === state.selected ? { ...cleared(state, null), scans } : { ...state, scans };
      }
      case "compare":
        return { ...state, compareWith: action.id, diff: action.diff };
      default:
        return state;
    }
  }

  // A missing reply and an unavailable engine need different messages.
  const NO_ANSWER = "The app did not answer. Check that Cyber Controller is still running.";
  const NMAP_MISSING = "Nmap is not installed. The built-in scanner does TCP connect scans and " +
    "service detection. Install Nmap from nmap.org for everything else.";
  const TABS = [["hosts", "Hosts"], ["services", "Services"], ["host", "Host"],
    ["sightings", "Sightings"], ["output", "Output"], ["compare", "Compare"]];
  const RADIO = "radio:";          // an engine choice that is a board: this, then its port
  const LINK_NOTE = "A host and a sighting are linked when they carry the same hardware " +
    "address. That is an inference: an address can be random, shared or copied.";
  const SECONDS_HELP = "Leave it empty to go on until you stop it.";
  const ADDRESS_HELP = "An address the board found in a ping sweep or an ARP sweep.";
  const STOP_FIRST = "A scan of the joined network first sends stopscan, which ends a survey the " +
    "board is running.";
  const BOARD_PENDING = "Board start unconfirmed. The app accepted the job. " +
    "This page has no progress or results yet.";
  const LISTENS = ["wifi", "bluetooth"];       // the jobs of a board that are surveys
  const BOARD_NOTE = "A board says what answered and nothing else. An address or a port that " +
    "is not listed was not found, which is not the same as down or closed.";
  const HOST_COLUMNS = [["address", "Address"], ["name", "Name"], ["hardware", "Hardware"],
    ["os", "OS"], ["open", "Open ports"]];
  const SCAN_POLL_MS = 2000, OUTPUT_POLL_MS = 1000, CHECK_PAUSE_MS = 500;

  /* deps: fetch, csrf, setTimeout, clearTimeout, visible() (is the Recon view showing). */
  function mount(doc, root, deps) {
    let state = initial();
    const ui = { engines: null, engine: "builtin", tab: "hosts", filter: "", sort: "address",
      descending: false, showDown: false, loaded: false, check: null, profiles: false,
      inventory: null, mode: "wifi", service: "" };
    const timers = { scan: null, output: null, check: null };
    const busy = { scan: false, output: false };
    let checkAsked = 0;
    let serial = 0;

    function el(tag, props, ...children) {
      const node = doc.createElement(tag);
      for (const key of Object.keys(props || {})) {
        const value = props[key];
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key.slice(0, 2) === "on") node.addEventListener(key.slice(2), value);
        else if (key === "hidden" || key === "disabled" || key === "checked" || key === "value" ||
          key === "type" || key === "id" || key === "href") node[key] = value;
        else node.setAttribute(key, value);
      }
      node.append(...children.filter(Boolean));
      return node;
    }
    const line = (cls, value) => el("div", { class: cls, text: value });
    const cell = (value, cls) => el("td", cls ? { class: cls, text: value } : { text: value });

    function call(method, path, body, raw) {
      const headers = { "X-CSRF-Token": deps.csrf || "" };
      const options = { method, headers, credentials: "same-origin" };
      if (raw) { headers["Content-Type"] = "application/xml"; options.body = raw; }
      else if (body !== undefined) {
        headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(body);
      }
      return deps.fetch(path, options).then(
        response => response.status === 204 ? { ok: true, status: 204, data: null }
          : response.json().then(data => data, () => null)
            .then(data => ({ ok: response.ok, status: response.status, data })),
        () => ({ ok: false, status: 0, data: null }));
    }
    function failure(reply) {
      if (reply.status === 0) return NO_ANSWER;
      return parseRefusal(reply.data).message || UNREADABLE;
    }
    /* A successful HTTP status alone doesn't establish a usable reply. */
    function read(reply, parse) {
      if (!reply.ok) return { error: failure(reply), refusal: parseRefusal(reply.data) };
      try { return { value: parse(reply.data) }; } catch (_) {
        return { error: UNREADABLE, refusal: parseRefusal(null) };
      }
    }

    // Keep the outer controls mounted across refreshes.
    const live = el("div", { class: "visually-hidden", role: "status", "aria-live": "polite" });
    const targets = el("input", { class: "field mono", id: "recon-targets", type: "text",
      autocomplete: "off", spellcheck: "false", placeholder: "192.168.1.0/24",
      "aria-describedby": "recon-error recon-authorized" });
    const engine = el("select", { class: "field", id: "recon-engine" });
    const profile = el("select", { class: "field", id: "recon-profile" });
    const command = el("input", { class: "field mono", id: "recon-command", type: "text",
      autocomplete: "off", spellcheck: "false", "aria-describedby": "recon-check recon-adds" });
    const ports = el("input", { class: "field mono", id: "recon-ports", type: "text",
      autocomplete: "off", spellcheck: "false", value: "common",
      "aria-describedby": "recon-check recon-ports-help" });
    const radioMode = el("select", { class: "field", id: "recon-radio-mode" },
      el("optgroup", { label: "Listen" },
        el("option", { value: "wifi", text: "Wi-Fi: access points and stations" }),
        el("option", { value: "bluetooth", text: "Bluetooth" })),
      el("optgroup", { label: "Scan the network the board has joined" },
        el("option", { value: "ping", text: "Ping sweep" }),
        el("option", { value: "arp", text: "ARP sweep" }),
        el("option", { value: "service", text: "One service on every address" }),
        el("option", { value: "ports", text: "Every port of one address" })));
    const radioService = el("select", { class: "field", id: "recon-radio-service" });
    const radioAddress = el("input", { class: "field mono", id: "recon-radio-address", type: "text",
      autocomplete: "off", spellcheck: "false", placeholder: "192.168.1.20",
      "aria-describedby": "recon-check recon-address-help" });
    const radioSeconds = el("input", { class: "field mono", id: "recon-radio-seconds", type: "text",
      inputmode: "numeric", autocomplete: "off", "aria-describedby": "recon-check recon-seconds-help" });
    const discovery = el("input", { id: "recon-discovery", type: "checkbox", checked: true });
    const identify = el("input", { id: "recon-identify", type: "checkbox", checked: true });
    const scanButton = el("button", { class: "btn acc", id: "recon-scan", type: "button",
      text: "Scan", onclick: () => start(false) });
    const startStatus = el("div", { class: "footnote", id: "recon-start-status", role: "status" });
    const error = el("div", { class: "recon-error", id: "recon-error", role: "alert" });
    const checkLines = el("div", { class: "footnote", id: "recon-check" });
    const nmapPath = el("input", { class: "field mono", id: "recon-nmap-path", type: "text",
      autocomplete: "off", spellcheck: "false", "aria-describedby": "recon-nmap-status" });
    const nmapStatus = el("div", { class: "footnote", id: "recon-nmap-status", role: "status" });
    const nmapMissing = el("div", { class: "notebar", hidden: true },
      line("", NMAP_MISSING),
      el("details", {},
        el("summary", { text: "Nmap is installed but was not found" }),
        el("div", { class: "recon-row" },
          el("label", { class: "dim", for: "recon-nmap-path", text: "Nmap location" }), nmapPath,
          el("button", { class: "btn sm", type: "button", text: "Check", onclick: setNmapPath }))));
    const nmapFields = el("div", { class: "recon-fields" },
      field("Profile", profile),
      field("Command", command, el("div", { class: "footnote", id: "recon-adds",
        text: "Cyber Controller adds -oX and --stats-every." })));
    const builtinFields = el("div", { class: "recon-fields" },
      field("Ports", ports, el("div", { class: "footnote", id: "recon-ports-help",
        text: "common, or a list such as 22,80,8000-8100" })),
      el("label", { class: "recon-check" }, discovery, el("span", { text: "Find live hosts first" })),
      el("label", { class: "recon-check" }, identify, el("span", { text: "Identify services" })));
    const radioServiceField = field("Service", radioService);
    const radioAddressField = field("Address", radioAddress, el("div", { class: "footnote",
      id: "recon-address-help", text: ADDRESS_HELP }));
    const radioSecondsField = field("Stop after (seconds)", radioSeconds, el("div", {
      class: "footnote", id: "recon-seconds-help", text: SECONDS_HELP }));
    const stopFirst = el("div", { class: "footnote", text: STOP_FIRST });
    const radioFields = el("div", { class: "recon-fields recon-top", hidden: true },
      field("Job", radioMode, stopFirst), radioServiceField, radioAddressField, radioSecondsField);
    const targetsField = field("Targets", targets);
    const scanList = el("div", { class: "recon-scan-list" });
    const inventoryButton = el("button", { class: "btn sm", type: "button", id: "recon-inventory",
      text: "Inventory", "aria-pressed": "false", onclick: showInventory });
    // Out of the tab order: the Import button beside it is the one control for this.
    const fileInput = el("input", { type: "file", id: "recon-import-file", class: "visually-hidden",
      accept: ".xml,text/xml,application/xml", "aria-label": "Nmap XML file to import",
      tabindex: "-1", onchange: importFile });
    const importStatus = el("div", { class: "footnote", role: "status" });
    const header = el("div", { class: "recon-result-head" });
    const tabList = el("div", { class: "recon-tabs", role: "tablist", "aria-label": "Scan results" });
    const filter = el("input", { class: "field", id: "recon-filter", type: "search",
      placeholder: "address, name, vendor, service or port", "aria-label": "Filter hosts",
      oninput: () => { ui.filter = filter.value; renderPanel(); } });
    const showDown = el("input", { id: "recon-show-down", type: "checkbox",
      onchange: () => { ui.showDown = showDown.checked; renderPanel(); } });
    const showDownField = el("label", { class: "recon-check", id: "recon-show-down-field" },
      showDown, el("span", { text: "Show hosts that are down" }));
    const counts = el("span", { class: "dim", id: "recon-host-counts" });
    const hostsBar = el("div", { class: "recon-row" }, filter, showDownField, counts);
    const body = el("div", { class: "recon-panel", role: "tabpanel", id: "recon-panel" });
    const output = el("pre", { class: "term recon-output", tabindex: "0", role: "region",
      "aria-label": "Scanner output" });
    const tabButtons = TABS.map(([id, label]) => el("button", {
      type: "button", role: "tab", id: "recon-tab-" + id, "aria-controls": "recon-panel", text: label,
      onclick: () => { ui.tab = id; renderResult(); },
      onkeydown: event => moveTab(event, id) }));
    tabList.append(...tabButtons);

    function field(label, control, ...more) {
      return el("div", { class: "recon-field" },
        el("label", { class: "dim", for: control.id, text: label }), control, ...more);
    }

    root.replaceChildren(
      live,
      el("div", { class: "card recon-form" },
        el("div", { class: "recon-fields" }, targetsField, field("Engine", engine)),
        nmapFields, builtinFields, radioFields, error, checkLines,
        // The Scan button comes after the options, so the keyboard reaches them first.
        el("div", { class: "recon-row recon-actions" }, scanButton,
          el("span", { class: "footnote", id: "recon-authorized",
            text: "Scan only networks you own or are authorized to test." })),
        startStatus, nmapMissing, nmapStatus),
      el("div", { class: "recon-layout" },
        el("div", { class: "card recon-scans" },
          el("h3", {}, el("span", { class: "t", text: "Scans" })),
          el("div", { class: "recon-row" },
            el("button", { class: "btn sm", type: "button", text: "Import Nmap XML…",
              onclick: () => fileInput.click() }),
            inventoryButton),
          fileInput, importStatus, scanList),
        el("div", { class: "card recon-result" }, header, tabList, hostsBar, body)));

    // A preview belongs to one engine and job. Clear it on a change
    // so it can't describe a different choice during the typing delay.
    const anotherJob = () => { checkLines.replaceChildren(); renderForm(); askCheck(); };
    engine.addEventListener("change", () => { ui.engine = engine.value; anotherJob(); });
    profile.addEventListener("change", () => { command.value = profile.value; askCheck(); });
    for (const input of [targets, command, ports, radioSeconds, radioAddress]) {
      input.addEventListener("input", askCheck);
    }
    for (const input of [discovery, identify]) input.addEventListener("change", askCheck);
    radioMode.addEventListener("change", () => { ui.mode = radioMode.value; anotherJob(); });
    radioService.addEventListener("change", () => { ui.service = radioService.value; askCheck(); });
    targets.addEventListener("keydown", event => { if (event.key === "Enter") start(false); });

    function dispatch(action) { state = reduce(state, action); }
    function announce(sentence) { live.textContent = sentence; }
    function fieldError(sentence, input) {
      error.textContent = sentence;
      for (const control of [targets, command, ports, engine, radioMode, radioSeconds,
        radioService, radioAddress]) {
        if (control === input) control.setAttribute("aria-invalid", "true");
        else control.removeAttribute("aria-invalid");
      }
    }

    // Validation errors need to reach the control for the active engine.
    const onBoard = () => ui.engine.startsWith(RADIO);
    const inputFor = refusal => ({ targets, command, options: ports, board: engine, mode: radioMode,
      seconds: radioSeconds, service: radioService, address: radioAddress })[refusal.field] ||
      (refusal.error === "board" ? engine : null);

    function renderForm() {
      const nmap = ui.engines && ui.engines.nmap.available;
      nmapFields.hidden = ui.engine !== "nmap";
      builtinFields.hidden = ui.engine !== "builtin";
      radioFields.hidden = !onBoard();
      radioMode.value = ui.mode;
      radioService.value = ui.service;
      stopFirst.hidden = LISTENS.includes(ui.mode);
      radioServiceField.hidden = ui.mode !== "service";
      radioAddressField.hidden = ui.mode !== "ports";
      radioSecondsField.hidden = ui.mode === "ports";    // the board's own progress ends that one
      targetsField.hidden = onBoard();          // a board works on what is around it, not on targets
      scanButton.textContent = onBoard() && LISTENS.includes(ui.mode) ? "Listen" : "Scan";
      nmapMissing.hidden = !ui.engines || nmap;
    }

    function request() {
      if (onBoard()) {
        const seconds = radioSeconds.value.trim();
        return { engine: "radio", board: ui.engine.slice(RADIO.length), mode: ui.mode,
          ...(ui.mode === "service" ? { service: ui.service } : {}),
          ...(ui.mode === "ports" ? { address: radioAddress.value.trim() } : {}),
          ...(seconds && ui.mode !== "ports" ? { seconds: Number(seconds) } : {}) };
      }
      const base = { engine: ui.engine, targets: targets.value.trim() };
      if (ui.engine === "nmap") return { ...base, command: command.value.trim() };
      return { ...base, options: { ports: ports.value.trim() || "common",
        discovery: discovery.checked, services: identify.checked } };
    }

    /* What is wrong with the form before anything is sent, as [sentence, field], or null. */
    function unsendable() {
      if (!onBoard()) return targets.value.trim() ? null : ["Enter the targets.", targets];
      if (ui.mode === "ports") {
        return /^[0-9]{1,3}(\.[0-9]{1,3}){3}$/.test(radioAddress.value.trim()) ? null
          : ["Enter the address whose ports the board is to try. " + ADDRESS_HELP, radioAddress];
      }
      const seconds = radioSeconds.value.trim();
      return !seconds || /^[0-9]{1,5}$/.test(seconds) ? null
        : ["Type a whole number of seconds. " + SECONDS_HELP, radioSeconds];
    }

    /* Wait for a pause in typing so the preview needn't run on every keystroke. */
    function askCheck() {
      deps.clearTimeout(timers.check);
      fieldError("", null);
      if (unsendable()) { checkLines.replaceChildren(); return; }
      timers.check = deps.setTimeout(() => {
        const asked = ++checkAsked;
        call("POST", "/api/recon/check", request()).then(reply => {
          if (asked !== checkAsked) return;           // an older question answered late
          const got = read(reply, parseCheck);
          if (got.error) {
            fieldError(got.error, inputFor(got.refusal));
            checkLines.replaceChildren();
            return;
          }
          checkLines.replaceChildren(...describeCheck(got.value).map(text => line("", text)));
        });
      }, CHECK_PAUSE_MS);
    }

    function start(confirmed) {
      if (scanButton.disabled) return;
      const wrong = unsendable();
      if (wrong) { fieldError(wrong[0], wrong[1]); wrong[1].focus(); return; }
      scanButton.disabled = true;
      startStatus.textContent = "Start pending. Waiting for the app to reply.";
      const body = confirmed ? { ...request(), confirm: true } : request();
      call("POST", "/api/recon/scans", body).then(reply => {
        scanButton.disabled = false;
        startStatus.textContent = "";
        const got = read(reply, parseStarted);
        if (got.error) {
          const refusal = got.refusal;
          if (refusal.error === "confirm_required") { askToRun(refusal, body); return; }
          if (!refusal.error || !refusal.message) {
            startStatus.textContent = "Start unconfirmed. The job may already be running. " +
              "Reopen Recon and check Scans before trying again.";
          }
          fieldError(got.error, inputFor(refusal));
          if (refusal.error === "board") loadEngines();      // it may be gone from the list
          return;
        }
        fieldError("", null);
        dispatch({ type: "started", scan: got.value });
        // A scan's hosts take a while, so its output is shown first. A survey hears at once.
        ui.tab = isSurvey(got.value) ? "sightings" : "output";
        ui.inventory = null;
        announceStart(got.value);
        render();
        poll();
      });
    }

    function boardStartUnconfirmed(scan) {
      if (!scan || scan.engine !== "radio" || scan.state !== "running") return false;
      if (scan.id !== state.selected || !state.scan) return true;
      return !describeProgress(state.progress) && !state.scan.hosts.length && !state.scan.sightings.length;
    }

    function announceStart(scan) {
      if (scan.state !== "running") announce(describeState(scan));
      else if (boardStartUnconfirmed(scan)) announce(BOARD_PENDING);
      else announce(isSurvey(scan) ? "Listening started." : "Scan started.");
    }

    // Both labelled scans and deletion require confirmation.
    function dialog(title, lines, action, onYes) {
      const before = doc.activeElement;
      const close = () => { box.remove(); if (before && before.focus) before.focus(); };
      const yes = el("button", { class: "btn acc", type: "button", text: action,
        onclick: () => { close(); onYes(); } });
      const no = el("button", { class: "btn", type: "button", text: "Cancel", onclick: close });
      const box = el("div", { class: "recon-dialog-back" },
        el("div", { class: "card recon-dialog", role: "alertdialog", "aria-modal": "true",
          "aria-labelledby": "recon-dialog-title", "aria-describedby": "recon-dialog-text",
          onkeydown: event => {
            if (event.key === "Escape") { event.preventDefault(); close(); }
            if (event.key === "Tab") {                 // two stops, kept inside the dialog
              event.preventDefault();
              (doc.activeElement === no ? yes : no).focus();
            }
          } },
          el("h3", { id: "recon-dialog-title", text: title }),
          el("div", { id: "recon-dialog-text" }, ...lines.map(text => line("", text))),
          el("div", { class: "recon-row recon-dialog-buttons" }, no, yes)));
      root.append(box);
      no.focus();
    }

    function askToRun(refusal, reviewed) {
      const title = refusal.level === "disruptive" ? "This scan can take a service down"
        : "This scan is intrusive";
      dialog(title, [...refusal.reasons, ...refusal.notes,
        "Run it only against systems you are authorized to test."], "Run scan", () => {
        if (JSON.stringify(request()) !== JSON.stringify(reviewed)) {
          fieldError("The scan changed. Review it and choose Scan again.", null);
          return;
        }
        start(true);
      });
    }

    // Finding Nmap doesn't prove its path was saved beyond this run.
    function setNmapPath() {
      const path = nmapPath.value.trim();
      nmapStatus.textContent = "Checking…";
      call("POST", "/api/recon/engines/nmap", { path }).then(reply => {
        const got = read(reply, parseEngines);
        if (got.error) { nmapStatus.textContent = got.error; return; }
        const result = got.value.nmap.available
          ? "Found Nmap " + got.value.nmap.version + "." : "Nmap was not found.";
        const runOnly = reply.data.run_only;
        if (runOnly === true) {
          nmapStatus.textContent = result + (path ? " Nmap location changed" : " Nmap location cleared") +
            " for this run only. This change will be lost when the app closes.";
        } else if (runOnly === undefined || runOnly === false) {
          nmapStatus.textContent = result + (path ? " Nmap location saved." : " Saved Nmap location cleared.");
        } else {
          nmapStatus.textContent = result + " Could not confirm whether the location change was saved.";
        }
        applyEngines(got.value);
      });
    }

    function applyEngines(engines) {
      const first = ui.engines === null;
      ui.engines = engines;
      const options = [];
      if (engines.nmap.available) {
        options.push(el("option", { value: "nmap", text: "Nmap " + engines.nmap.version }));
      }
      options.push(el("option", { value: "builtin", text: "Built-in scanner" }));
      for (const board of engines.boards) {
        // Only boards that run Marauder are offered, so the option can say so.
        options.push(el("option", { value: RADIO + board.port,
          text: "Marauder board on " + board.port + (board.version ? " (" + board.version + ")" : "") }));
      }
      engine.replaceChildren(...options);
      radioService.replaceChildren(...engines.services.map(known => el("option", {
        value: known.name, text: known.name + " (port " + known.port + ")" })));
      if (!engines.services.some(known => known.name === ui.service)) {
        ui.service = engines.services.length ? engines.services[0].name : "";
      }
      const gone = !options.some(option => option.value === ui.engine);    // Nmap, or a board
      if (first || gone) ui.engine = engines.nmap.available ? "nmap" : "builtin";
      if (gone) engine.removeAttribute("aria-invalid");       // the choice it was said of is gone
      engine.value = ui.engine;
      renderForm();
    }

    /* Asked each time the view is shown: a board may have been connected since. */
    function loadEngines() {
      call("GET", "/api/recon/engines").then(reply => {
        const got = read(reply, parseEngines);
        if (got.error) { if (!ui.engines) fieldError(got.error, null); return; }
        applyEngines(got.value);
      });
    }

    // Job acceptance alone cannot confirm that a board started.
    function listedState(scan) {
      if (!boardStartUnconfirmed(scan)) return describeState(scan);
      return scan.id === state.selected ? "Board start unconfirmed." : "Job accepted.";
    }

    function renderScans() {
      if (!ui.loaded) { scanList.replaceChildren(line("dim", "Loading…")); return; }
      if (!state.scans.length) {
        scanList.replaceChildren(line("dim", "No scans yet. Enter targets above and press Scan."));
        return;
      }
      scanList.replaceChildren(...state.scans.map(scan => el("button", {
        class: "recon-scan" + (scan.id === state.selected ? " on" : ""), type: "button",
        "aria-pressed": scan.id === state.selected ? "true" : "false",
        onclick: () => select(scan.id) },
      el("span", { class: "recon-scan-title", text: [startedTime(scan), scan.label].filter(Boolean).join(" ") }),
      el("span", { class: "dim mono", text: subject(scan) }),
      el("span", { class: "dim recon-scan-state", text: listedState(scan) }))));
    }

    function select(id) {
      dispatch({ type: "select", id });
      ui.tab = "hosts";
      ui.inventory = null;
      render();
      poll();
    }

    // Inventory spans saved scans, so stop polling the individual scan.
    function showInventory() {
      stopPolling();
      dispatch({ type: "select", id: null });
      ui.inventory = { loading: true };
      render();
      call("GET", "/api/recon/inventory").then(reply => {
        if (!ui.inventory) return;                      // a scan was selected in the meantime
        const got = read(reply, parseInventory);
        ui.inventory = got.error ? { error: got.error } : { data: got.value };
        renderResult();
      });
    }

    // Sightings need separate tables because their columns differ by kind.
    const NO_NAME = { ap: "(hidden)", probe: "(any network)" };
    const SIGHTING_CELLS = {
      address: { head: () => "Address", cell: seen => cell(seen.address, "mono") },
      // A nearby device controls the name length. Keep it inside its own cell.
      name: { head: kind => KINDS[kind].name, cell: seen => seen.name
        ? el("td", {}, el("span", { class: "recon-air", text: seen.name }))
        : cell(NO_NAME[seen.kind] || "", "dim") },
      channel: { head: () => "Channel", numeric: true,
        cell: seen => cell(seen.channel === null ? "" : String(seen.channel), "r") },
      signal: { head: () => "Signal", numeric: true, cell: seen => cell(signal(seen), "r") },
      ap: { head: () => "Seen with", cell: seen => cell(seen.ap, "mono") },
    };

    /* *more* gives the columns a view adds to those of a kind: { head, numeric, cell }. */
    function sightingTables(sightings, labelEnd, more) {
      const parts = [];
      for (const group of groupSightings(sightings)) {
        const columns = [...KINDS[group.kind].columns.map(id => ({ ...SIGHTING_CELLS[id],
          head: SIGHTING_CELLS[id].head(group.kind) })), ...more(group)];
        parts.push(line("recon-state", countOf(group.sightings.length, group.kind)),
          table(capital(KINDS[group.kind].many) + labelEnd,
            columns.map(column => (column.numeric ? numHead : head)(column.head)),
            group.sightings.map(seen => el("tr", {}, ...columns.map(column => column.cell(seen))))));
        if (group.kind === "ble_report") parts.push(line("footnote", REPORT_NOTE));
      }
      return parts;
    }

    function inventoryPanel(found) {
      const links = linksOf(found);
      const parts = found.unreadable.length
        ? [line("recon-error", found.unreadable.length + (found.unreadable.length === 1
          ? " scan could not be read and is left out: " : " scans could not be read and are left out: ") +
          found.unreadable.join(", "))] : [];
      if (!found.hosts.length && !found.sightings.length) {
        return [...parts, line("dim", "Nothing is kept yet. Scans and surveys that have " +
          "ended are gathered here.")];
      }
      if (found.hosts.length) {
        const rows = [];
        for (const known of found.hosts) {
          rows.push(el("tr", {},
            cell(address(known.host) || known.key, "mono"), cell(known.host.hostnames[0] || ""),
            cell(hardware(known.host)),
            cell(known.host.status === "up" ? String(openPorts(known.host)) : known.host.status, "r"),
            cell(String(known.scans.length), "r"), cell(localTime(known.lastSeen))));
          // Put links below the row so a long list cannot widen the whole table.
          const linked = links.byHost.get(known.key);
          if (linked) {
            rows.push(el("tr", {}, el("td", { colspan: "6" },
              el("span", { class: "dim", text: "Seen over the air (inferred): " }),
              el("span", { text: linked.join(", ") }))));
          }
        }
        parts.push(line("recon-state", found.hosts.length + (found.hosts.length === 1 ? " host" : " hosts")),
          table("Hosts in the inventory", [head("Address"), head("Name"), head("Hardware"),
            numHead("Open ports"), numHead("Scans"), head("Last scanned")], rows));
      }
      const hostsOf = seen => links.bySighting.get(seen.kind + " " + seen.address) || [];
      parts.push(...sightingTables(found.sightings, " in the inventory", group => [
        { head: "Surveys", numeric: true, cell: seen => cell(String(seen.scans.length), "r") },
        { head: "Last heard", cell: seen => cell(localTime(seen.lastSeen)) },
        // Only in a table where something is linked: an empty column says nothing.
        ...(group.sightings.some(seen => hostsOf(seen).length)
          ? [{ head: "Host (inferred)", cell: seen => cell(hostsOf(seen).join(", "), "mono") }] : [])]));
      if (found.links.length) parts.push(line("footnote", LINK_NOTE));
      return parts;
    }

    function refreshList() {
      return call("GET", "/api/recon/scans").then(reply => {
        const got = read(reply, parseList);
        ui.loaded = true;
        if (got.error) { scanList.replaceChildren(line("recon-error", got.error)); return; }
        dispatch({ type: "list", scans: got.value });
        render();
      });
    }

    function importFile() {
      const file = fileInput.files && fileInput.files[0];
      if (!file) return;
      importStatus.textContent = "Importing " + file.name + "…";
      call("POST", "/api/recon/import?name=" + encodeURIComponent(file.name), undefined, file)
        .then(reply => {
          fileInput.value = "";
          const got = read(reply, parseStarted);
          if (got.error) { importStatus.textContent = got.error; return; }
          importStatus.textContent = "";
          dispatch({ type: "started", scan: got.value });
          ui.tab = "hosts";
          ui.inventory = null;
          announce("Imported " + got.value.label + ".");
          render();
          poll();
        });
    }

    // A selection can outlive its entry in the refreshed list.
    function current() { return state.scans.find(scan => scan.id === state.selected) || null; }

    function renderResult() {
      const scan = state.scan || current();
      inventoryButton.setAttribute("aria-pressed", ui.inventory ? "true" : "false");
      if (ui.inventory) {
        tabList.hidden = hostsBar.hidden = true;
        body.hidden = false;
        body.removeAttribute("aria-labelledby");
        header.replaceChildren(el("div", { class: "recon-row" },
          el("h3", {}, el("span", { class: "t", text: "Inventory" })),
          el("span", { class: "dim", text: "The hosts of every scan and what every survey heard." })));
        redraw(ui.inventory.loading ? [line("dim", "Loading…")]
          : ui.inventory.error ? [line("recon-error", ui.inventory.error)]
            : inventoryPanel(ui.inventory.data));
        return;
      }
      tabList.hidden = hostsBar.hidden = body.hidden = !scan;
      if (!scan) {
        header.replaceChildren(line("dim", state.scans.length
          ? "Select a scan on the left to see what it found." : "Nothing scanned yet."));
        return;
      }
      const running = scan.state === "running";
      const base = "/api/recon/scans/" + scan.id;
      const percent = state.progress && state.progress.percent !== null
        ? Math.max(0, Math.min(100, state.progress.percent)) : null;
      const bar = el("div", { class: "recon-progress", role: "progressbar", "aria-label": "Scan progress",
        "aria-valuemin": "0", "aria-valuemax": "100", hidden: !running },
      el("div", { class: "recon-progress-fill" }));
      if (percent !== null) {
        bar.setAttribute("aria-valuenow", String(Math.round(percent)));
        bar.children[0].setAttribute("style", "width:" + percent + "%");
      }
      const parts = [
        el("div", { class: "recon-row" },
          el("h3", {}, el("span", { class: "t", text: scan.label || "Scan" })),
          el("span", { class: "dim mono",
            text: scan.engine === "radio"
              ? [scan.scanner, scan.command].filter(Boolean).join(" · ") : scan.command })),
        line("recon-state", boardStartUnconfirmed(scan) ? BOARD_PENDING : describeState(scan))];
      if (scan.engine === "radio") parts.push(line("dim mono", "Job ID: " + scan.id));
      if (state.scanError) parts.push(line("recon-error", state.scanError));
      if (running) {
        parts.push(el("div", { class: "recon-row" }, bar,
          el("span", { class: "dim", text: describeProgress(state.progress) }),
          el("button", { class: "btn danger sm", type: "button",
            text: stopWords(scan), onclick: cancelScan })));
      }
      if (scan.sightingsUnreadable) {
        parts.push(line("recon-error", "This survey's saved sightings could not be read."));
      }
      // While it runs. Once it has ended the scan carries a warning that says the same.
      if (scan.notKept && running) parts.push(line("footnote", notKeptLine(scan.notKept)));
      if (scan.engine === "radio" && !isSurvey(scan)) parts.push(line("footnote", BOARD_NOTE));
      parts.push(...scan.warnings.map(text => line("footnote", text)),
        el("div", { class: "recon-row" },
          el("span", { class: "dim", text: "Export" }),
          ...exportsOf(scan).map(kind => el("a", { class: "btn sm", download: "",
            href: base + "/export?format=" + kind, text: kind.toUpperCase() })),
          el("button", { class: "btn danger sm", type: "button",
            text: isSurvey(scan) ? "Delete survey" : "Delete scan",
            disabled: running, onclick: () => askToDelete(scan) })));
      if (exportsOf(scan).includes("xml")) parts.push(line("footnote", XML_EXPORT_NOTE));
      header.replaceChildren(...parts);
      const shown = tabsFor(scan);
      if (!shown.includes(ui.tab)) ui.tab = shown[0];
      tabButtons.forEach((button, index) => {
        const on = TABS[index][0] === ui.tab;
        button.hidden = !shown.includes(TABS[index][0]);
        button.className = on ? "on" : "";
        button.setAttribute("aria-selected", on ? "true" : "false");
        button.setAttribute("tabindex", on ? "0" : "-1");
      });
      body.setAttribute("aria-labelledby", "recon-tab-" + ui.tab);
      hostsBar.hidden = ui.tab !== "hosts";
      renderPanel();
    }

    function moveTab(event, id) {
      const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
      if (!step) return;
      event.preventDefault();
      const shown = tabsFor(state.scan || current());
      ui.tab = shown[(shown.indexOf(id) + step + shown.length) % shown.length];
      renderResult();
      tabButtons[TABS.findIndex(tab => tab[0] === ui.tab)].focus();
    }

    function table(label, heads, rows) {
      return el("div", { class: "recon-table-scroll", tabindex: "0", role: "region", "aria-label": label },
        el("table", {}, el("thead", {}, el("tr", {}, ...heads)), el("tbody", {}, ...rows)));
    }
    const head = text => el("th", { scope: "col", text });
    const numHead = text => el("th", { scope: "col", class: "num", text });

    function renderPanel() {
      if (!state.scan) { body.replaceChildren(line("dim", "Loading…")); return; }
      const panels = { hosts: hostsPanel, services: servicesPanel, host: hostPanel,
        sightings: sightingsPanel, output: outputPanel, compare: comparePanel };
      redraw(panels[ui.tab]());
    }

    /* Polling rebuilds the panel. Preserve the scroll position so a
     * reader of a wide table doesn't jump back to the first column. */
    function redraw(nodes) {
      const isTable = node => node.classList.contains("recon-table-scroll");
      const place = {};
      for (const old of Array.from(body.children).filter(isTable)) {
        place[old.getAttribute("aria-label")] = [old.scrollLeft, old.scrollTop];
      }
      body.replaceChildren(...nodes);
      for (const node of nodes.filter(isTable)) {
        const was = place[node.getAttribute("aria-label")];
        if (was) { node.scrollLeft = was[0]; node.scrollTop = was[1]; }
      }
    }

    function sightingsPanel() {
      const all = state.scan.sightings;
      if (!all.length) {
        return [line("dim", state.scan.state === "running"
          ? "Nothing heard yet." : "This survey heard nothing.")];
      }
      return sightingTables(all, "", () => [{ head: "Heard", cell: seen => cell(heard(seen)) }]);
    }

    // A host that answered nothing may only be filtered, so it is shown as seeming down, in
    // the words the scanners use. The scanner's own reason is shown where it sent one.
    const SILENT_REASON = "no response, seems down";
    function silentHost(host) {
      if (host.reason === SILENT_REASON) return SILENT_REASON;
      return "seems down (" + (host.reason || "no response") + ")";
    }

    function hostsPanel() {
      const all = state.scan.hosts;
      const up = all.filter(host => host.status === "up");
      // A board lists what answered and reports no host as down. So none is counted as down,
      // and the checkbox would have nothing to show.
      const ofBoard = state.scan.engine === "radio";
      showDownField.hidden = ofBoard;
      counts.textContent = ofBoard ? up.length + " answered"
        : up.length + " up, " + (all.length - up.length) + " seem down (no response)";
      const shown = sortHosts(filterHosts(ui.showDown ? all : up, ui.filter), ui.sort, ui.descending);
      if (!shown.length) {
        const filtering = !!ui.filter.trim() && (ui.showDown ? all : up).length > 0;
        return [line("dim", noHosts(state.scan, all.length - up.length, filtering))];
      }
      const heads = HOST_COLUMNS.map(([id, label]) => {
        const on = ui.sort === id;
        const direction = on ? (ui.descending ? "descending" : "ascending") : "none";
        return el("th", { scope: "col", "aria-sort": direction },
          el("button", { class: "recon-sort", type: "button",
            "aria-label": label + (on ? ", sorted " + direction : ", not sorted"),
            text: label + (on ? (ui.descending ? " ▾" : " ▴") : ""),
            onclick: () => {
              ui.descending = on ? !ui.descending : false;
              ui.sort = id;
              renderPanel();
            } }));
      });
      // One row is in the tab order: the selected one, else the first. The arrow keys move
      // between rows, so a long table is one stop for the Tab key and not hundreds.
      const stop = shown.some(host => host.key === state.hostKey) ? state.hostKey : shown[0].key;
      const rows = shown.map((host, index) => {
        const open = () => { dispatch({ type: "host", key: host.key }); ui.tab = "host"; renderResult(); };
        return el("tr", { tabindex: host.key === stop ? "0" : "-1",
          "aria-selected": host.key === state.hostKey ? "true" : "false",
          class: host.key === state.hostKey ? "on" : "",
          onclick: open,
          onkeydown: event => {
            const step = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
            if (step && rows[index + step]) { event.preventDefault(); rows[index + step].focus(); }
            if (event.key === "Enter" || event.key === " ") { event.preventDefault(); open(); }
          } },
        cell(address(host) || host.key, "mono"), cell(host.hostnames[0] || ""),
        cell(hardware(host)), cell(bestOs(host)),
        cell(host.status === "up" ? String(openPorts(host)) : silentHost(host), "r"));
      });
      return [table("Hosts", heads, rows)];
    }

    function servicesPanel() {
      const rows = services(state.scan.hosts);
      if (!rows.length) return [line("dim", "No open ports were found.")];
      return [table("Services", ["Port", "Service", "Product", "Version", "Hosts"].map(head),
        rows.map(row => el("tr", {},
          cell((row.port === null ? "" : row.port) + "/" + row.protocol, "mono"), cell(row.name),
          cell(row.product), cell(row.version),
          el("td", {}, el("details", {},
            el("summary", { text: row.hosts.length + (row.hosts.length === 1 ? " host" : " hosts") }),
            ...row.hosts.map(key => line("mono", key)))))))];
    }

    function scriptBlocks(scripts) {
      return scripts.map(script => el("div", { class: "recon-script" },
        line("dim mono", script.id), el("pre", { class: "term recon-pre", text: script.output })));
    }

    function hostPanel() {
      const host = state.scan.hosts.find(item => item.key === state.hostKey);
      if (!host) return [line("dim", "Select a host in the Hosts tab to see it in full.")];
      const facts = [];
      const fact = (label, value) => { if (value) facts.push(el("div", { class: "recon-kv" },
        el("span", { class: "dim", text: label }), el("span", { text: value }))); };
      fact("State", host.status + (host.reason ? " (" + host.reason + ")" : ""));
      for (const a of host.addresses) fact(a.type === "mac" ? "Hardware" : "Address",
        a.addr + (a.vendor ? " " + a.vendor : ""));
      fact("Names", host.hostnames.join(", "));
      for (const guess of host.os) fact("OS guess",
        guess.name + (guess.accuracy !== null ? " (" + guess.accuracy + "%)" : ""));
      if (host.uptime !== null) fact("Up for", duration(host.uptime));
      if (host.distance !== null) fact("Distance", host.distance + (host.distance === 1 ? " hop" : " hops"));
      const parts = [el("div", { class: "recon-facts" }, ...facts)];
      if (host.ports.length) {
        const rows = [];
        for (const port of host.ports) {
          const s = port.service;
          rows.push(el("tr", {}, cell((port.port === null ? "" : port.port) + "/" + port.protocol, "mono"),
            cell(port.state), cell(s ? s.name : ""), cell(s ? s.product : ""),
            cell(s ? s.version : ""), cell(s ? s.extra : "")));
          if (port.scripts.length) {
            rows.push(el("tr", {}, el("td", { colspan: "6" }, ...scriptBlocks(port.scripts))));
          }
        }
        parts.push(table("Ports of " + host.key,
          ["Port", "State", "Service", "Product", "Version", "Extra"].map(head), rows));
      }
      parts.push(...scriptBlocks(host.scripts));
      if (host.hops && host.hops.length) {
        parts.push(table("Route to " + host.key, ["Hop", "Address", "Name", "Time"].map(head),
          host.hops.map(hop => el("tr", {}, cell(hop.ttl === null ? "" : String(hop.ttl), "r"),
            cell(hop.addr, "mono"), cell(hop.host),
            cell(hop.rtt === null ? "" : hop.rtt + " ms", "r")))));
      }
      return parts;
    }

    function outputPanel() {
      // Follow the end while the scan runs, unless the reader has scrolled up.
      const atEnd = output.scrollTop + output.clientHeight >= output.scrollHeight - 4;
      if (output.textContent !== state.output) output.textContent = state.output;
      if (atEnd) output.scrollTop = output.scrollHeight;
      return [state.output || state.outputDone ? output : line("dim", "No output yet.")];
    }

    function comparePanel() {
      // A survey has no hosts to compare.
      const others = state.scans.filter(scan => scan.id !== state.selected &&
        scan.state !== "running" && !isSurvey(scan));
      if (!others.length) return [line("dim", "There is no other finished scan to compare with.")];
      const pick = el("select", { class: "field", id: "recon-compare-with" },
        ...others.map(scan => el("option", { value: scan.id,
          text: [startedTime(scan), scan.label, scan.targets.join(" ")].filter(Boolean).join(" ") })));
      if (state.compareWith) pick.value = state.compareWith;
      const go = el("button", { class: "btn sm", type: "button", text: "Compare",
        onclick: () => compare(pick.value) });
      const parts = [el("div", { class: "recon-row" },
        el("label", { class: "dim", for: "recon-compare-with", text: "Older scan" }), pick, go)];
      const diff = state.diff;
      if (!diff) return parts;
      const portText = port => (port.port === null ? "" : port.port) + "/" + port.protocol +
        (port.service && port.service.name ? " " + port.service.name : "");
      const group = (title, lines) => { if (lines.length) parts.push(el("div", { class: "recon-diff" },
        line("recon-state", title), ...lines.map(text => line("mono", text)))); };
      group("Hosts added", diff.added.map(host => host.key));
      group("Hosts gone", diff.removed.map(host => host.key));
      for (const change of diff.changed) {
        group(change.key, [
          ...change.opened.map(port => "opened " + portText(port)),
          ...change.closed.map(port => "closed " + portText(port)),
          ...change.changed.map(pair => "changed " + portText(pair.old) + " to " + portText(pair.now) +
            " (" + pair.now.state + ")"),
          ...(change.statusChanged ? ["the host's state changed"] : []),
          ...(change.namesChanged ? ["its names changed"] : []),
          ...(change.osChanged ? ["its OS guess changed"] : [])]);
      }
      parts.push(line("dim", diff.unchanged + (diff.unchanged === 1 ? " host is" : " hosts are") +
        " the same in both."));
      return parts;
    }

    function compare(older) {
      call("GET", "/api/recon/compare?a=" + older + "&b=" + state.selected).then(reply => {
        const got = read(reply, parseCompare);
        if (got.error) { body.replaceChildren(line("recon-error", got.error)); return; }
        dispatch({ type: "compare", id: older, diff: got.value });
        renderPanel();
      });
    }

    function cancelScan() {
      call("POST", "/api/recon/scans/" + state.selected + "/cancel", {}).then(reply => {
        if (!reply.ok) announce(failure(reply));
      });
    }

    function askToDelete(scan) {
      const survey = isSurvey(scan);
      dialog(survey ? "Delete this survey?" : "Delete this scan?", [scan.label + " " + subject(scan),
        "Its " + (survey ? "sightings" : "hosts") + ", output and files are removed from this " +
        "computer."], survey ? "Delete survey" : "Delete scan", () => {
        call("DELETE", "/api/recon/scans/" + scan.id).then(reply => {
          if (!reply.ok) { announce(failure(reply)); return; }
          dispatch({ type: "deleted", id: scan.id });
          announce(survey ? "Survey deleted." : "Scan deleted.");
          render();
        });
      });
    }

    function render() { renderForm(); renderScans(); renderResult(); }

    // Allow one request per poller and pause both while the view is hidden.
    function stopPolling() {
      deps.clearTimeout(timers.scan);
      deps.clearTimeout(timers.output);
      timers.scan = timers.output = null;
      serial++;                                   // answers still on their way are dropped
    }

    function poll() {
      stopPolling();
      pollScan(serial);
      pollOutput(serial);
    }

    function pollScan(mine) {
      const id = state.selected;
      if (!id || !deps.visible() || busy.scan) return;
      busy.scan = true;
      call("GET", "/api/recon/scans/" + id).then(reply => {
        busy.scan = false;
        if (mine !== serial) return;
        const got = read(reply, parseScan);
        const before = state.scan || current();
        if (got.error || got.value.scan.id !== id) {
          const message = (before && before.state === "running" ? "Current status unknown. " : "") +
            (got.error || UNREADABLE);
          dispatch({ type: "scanError", message });
          announce(message);
          renderResult();
          return;
        }
        const pending = boardStartUnconfirmed(before);
        dispatch({ type: "scan", scan: got.value.scan, progress: got.value.progress });
        const now = got.value.scan.state;
        if (before && before.state === "running" && now !== "running") {
          const ended = got.value.scan;
          announce(now !== "done" ? describeState(ended)
            : isSurvey(ended) ? "Listening stopped: " + sightingCount(ended) + "."
              : "Scan finished: " + (hostCount(ended) || "no hosts") + ".");
        } else if (pending && !boardStartUnconfirmed(got.value.scan)) {
          announceStart(got.value.scan);
        }
        render();
        if (now === "running") timers.scan = deps.setTimeout(() => pollScan(mine), SCAN_POLL_MS);
      });
    }

    function pollOutput(mine) {
      const id = state.selected;
      if (!id || !deps.visible() || busy.output || state.outputDone) return;
      busy.output = true;
      const offset = state.offset;
      call("GET", "/api/recon/scans/" + id + "/output?offset=" + offset).then(reply => {
        busy.output = false;
        if (mine !== serial) return;
        const got = read(reply, parseOutput);
        if (got.error) return;                    // the scan poller shows what is wrong
        dispatch({ type: "output", id, offset, text: got.value.text, next: got.value.next,
          done: got.value.done });
        if (ui.tab === "output") renderPanel();
        if (!got.value.done) timers.output = deps.setTimeout(() => pollOutput(mine), OUTPUT_POLL_MS);
      });
    }

    /* Visibility changes determine whether polling can resume. */
    function syncVisibility() {
      if (!deps.visible()) {
        stopPolling();
        deps.clearTimeout(timers.check);          // discard results for the hidden view
        return;
      }
      loadEngines();
      if (!ui.profiles) {
        ui.profiles = true;
        call("GET", "/api/recon/profiles").then(reply => {
          const got = read(reply, parseProfiles);
          if (got.error) { ui.profiles = false; return; }
          profile.replaceChildren(...got.value.map(item => el("option", {
            value: item.args.join(" "), text: item.label, title: item.description })));
          if (!command.value && got.value.length) command.value = got.value[0].args.join(" ");
        });
      }
      // Scans may have ended while the view was hidden, so the inventory is read again.
      if (ui.inventory) { refreshList(); showInventory(); return; }
      refreshList().then(poll);
    }

    render();
    return { syncVisibility, stop: stopPolling, state: () => state };
  }

  return {
    parseEngines, parseProfiles, parseCheck, parseSummary, parseScan, parseStarted, parseList,
    parseOutput, parseCompare, parseRefusal, parseSighting, parseInventory, address, hardware,
    bestOs, openPorts, addressOrder, sortHosts, filterHosts, services, duration, describeState,
    describeProgress, describeCheck, startedTime, localTime, noHosts, hostCount, isSurvey,
    isSweep, stopWords, sightingCount, sortSightings, groupSightings, signal, heard, tabsFor,
    linksOf, subject, BOARD_NOTE,
    exportsOf, notKeptLine, countOf, initial, reduce, mount, LINK_NOTE, REPORT_NOTE, UNREADABLE,
    NO_ANSWER, NMAP_MISSING, XML_EXPORT_NOTE,
  };
});
