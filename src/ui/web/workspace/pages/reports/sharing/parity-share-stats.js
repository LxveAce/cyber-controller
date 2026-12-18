"use strict";

WorkspaceRoutes.registerExtension("sharing", "parity-share-stats", (root, context) => {
  const doc = root.ownerDocument;
  const life = new AbortController();
  const {signal} = life;
  const names = {all: "All services", wigle: "WiGLE", wdgwars: "WDG Wars", wardrift: "Wardrift"};
  const labels = {
    wifi: "Wi-Fi", wifi_all: "All Wi-Fi", bluetooth: "Bluetooth", cell: "Cell towers",
    locations: "Locations", month: "This month", last_month: "Last month",
    rank: "Current rank", prev_rank: "Previous rank", month_rank: "Monthly rank",
    prev_month_rank: "Previous monthly rank", ble: "Bluetooth LE", aircraft: "Aircraft",
    mesh: "Mesh", level: "Level", badges: "Badges", new_used: "New discoveries used",
    new_cap: "Discovery limit", routes: "Routes", threats: "Threats",
    exp: "Experience", to_next: "To next level", coin: "Coins", streak: "Streak"
  };
  const states = {
    no_key: "No saved key", signed_out: "Signed out", expired: "Dashboard session expired",
    sign_in_needed: "Sign in again", refused_key: "Key refused", empty: "No data yet",
    busy: "Service busy", rate_limited: "Rate limited", no_answer: "No readable response",
    live: "Latest reading", saved: "Saved reading"
  };
  const messages = {
    cached: "Saved statistics. No service contacted.",
    refresh: "Refresh finished. Check each last attempt below.",
    signed_in: "Signed in to the Wardrift dashboard. Refresh to request new statistics.",
    signed_out: "Signed out of the Wardrift dashboard.",
    refused_key: "Wardrift refused sign-in. Check your details.",
    no_answer: "Wardrift did not answer. Try signing in again."
  };
  const actions = {
    "sharing.cached": "Reading saved statistics…",
    "sharing.fetch": "Requesting statistics…",
    "sharing.dashboardIn": "Signing in to Wardrift…",
    "sharing.dashboardOut": "Signing out of Wardrift…"
  };
  let active;
  let generation = 0;

  function add(parent, tag, text = "", className = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = className;
    parent.append(node);
    return node;
  }

  root.className = "account-statistics";
  add(root, "style", `
    .account-statistics { padding: var(--ws-pane-inset); overflow-wrap: anywhere; }
    .account-statistics .dock-line { padding-block: var(--ws-gap-xs); }
    .account-statistics label { min-inline-size: 0; }
    .account-statistics h3 { background: var(--ws-header); padding: var(--ws-gap-xs) var(--ws-control-inset); }
    .account-statistics article { margin-block-start: var(--ws-gap-sm); }
    .account-statistics p { margin-block: var(--ws-gap-xs); }
    .account-statistics .metrics { display: flex; flex-wrap: wrap; gap: var(--ws-gap-xs) var(--ws-gap-md); }
  `);
  const bar = add(root, "div", "", "dock-line");
  const service = add(add(bar, "label", "Statistics service "), "select");
  for (const [id, name] of Object.entries(names)) add(service, "option", name).value = id;
  const session = add(root, "div", "", "dock-line");
  const user = add(add(session, "label", "Wardrift name "), "input");
  const password = add(add(session, "label", "Dashboard password "), "input");
  user.maxLength = 80;
  password.type = "password";
  password.maxLength = 128;
  user.autocomplete = password.autocomplete = "off";
  add(root, "p", "Dashboard sign-in is separate from file uploads. Refresh contacts the selected services.",
    "ws-secondary");
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const restriction = add(root, "p", "", "ws-warning");
  const results = add(root, "div");
  const buttons = new Map();
  for (const id of Object.keys(actions)) {
    const command = context.registry.commands.find(item => item.id === id);
    if (!command) continue;
    const label = command.confirmation === "required"
      ? [command.label, ...command.dangerClass].join(" · ") : command.label;
    const button = add(id.startsWith("sharing.dashboard") ? session : bar, "button", label);
    button.type = "button";
    buttons.set(id, button);
    button.addEventListener("click", () => submit(id), {signal});
  }

  function date(value) {
    return value == null ? "None" : new Date(value * 1000).toLocaleString();
  }

  function standings(card, row) {
    const {group, achievements} = row;
    const fields = {rank: "Rank", members: "Members", level: "Level", points: "Points",
      progress: "Progress", target: "Target"};
    function describe(item) {
      if (!item) return "not reported";
      const parts = [];
      if (item.reference) parts.push("#" + item.reference);
      if (item.earned != null) parts.push(item.earned ? "Earned" : "Not earned");
      for (const [key, label] of Object.entries(fields)) {
        if (item[key] != null) parts.push(label + " " + item[key]);
      }
      return parts.join(" · ");
    }

    add(card, "p", "Group · " + describe(group));
    if (!achievements?.length) {
      add(card, "p", "Individual achievements · " + (achievements ? "None" : "not reported"));
    } else {
      const list = add(card, "ul");
      list.setAttribute("aria-label", "Individual achievements");
      for (const badge of achievements) add(list, "li", "Badge · " + describe(badge));
      if (row.numbers.badges > achievements.length) {
        add(card, "p", "Showing the first " + achievements.length + " of " + row.numbers.badges + " badges.");
      }
    }
    if (group?.reference || achievements?.some(item => item?.reference)) {
      add(card, "p", "Local references keep group and badge names private.", "ws-secondary");
    }
  }

  function draw(report) {
    results.replaceChildren();
    status.textContent = messages[report.action];
    for (const [id, row] of Object.entries(report.services)) {
      const card = add(results, "article");
      card.setAttribute("aria-label", names[id]);
      const title = add(card, "h3");
      add(title, "span", row.initials + " · ", "ws-data").setAttribute("aria-hidden", "true");
      add(title, "span", names[id] + " · " + (states[row.state] || "Unknown"));
      if (row.owner) add(title, "bdi", " · Owner " + row.owner);
      const timing = add(card, "p", "", "ws-secondary");
      const outcome = row.outcome === "live" ? "Success" : states[row.outcome];
      timing.textContent = [
        row.attempted === false && "Skipped this refresh",
        "Last success " + date(row.lastSuccess),
        row.age != null && "Age at check " + row.age + " s",
        "Last attempt " + date(row.lastAttempt), outcome,
        row.retryAt > report.asOf && "Retry after " + date(row.retryAt)
      ].filter(Boolean).join(" · ");
      if (!Object.values(row.numbers).some(value => value != null)) {
        add(card, "p", "No saved data for this account.");
        continue;
      }
      const line = add(card, "div", "", "metrics");
      const total = id === "wigle" ? "Wi-Fi discoveries" : id === "wardrift" ? "Networks" : "Discoveries";
      add(line, "strong", total + " " + (row.numbers.total ?? "Unavailable"));
      for (const [key, label] of Object.entries(labels)) {
        if (Object.hasOwn(row.numbers, key)) {
          add(line, "span", label + " " + (row.numbers[key] ?? "Unavailable"));
        }
      }
      standings(card, row);
      const growth = row.growth;
      add(card, "p", growth ? "Change " + (growth.change > 0 ? "+" : "") + growth.change +
        " over " + growth.days + " days" : "No recent comparison available.");
      if (row.history.length) add(card, "p", "Saved totals · " + row.history.map(point =>
        date(point.time) + " → " + point.total).join(" · "), "ws-data");
    }
  }

  function clear() {
    results.replaceChildren();
    if (context.document.result?.kind === "accountStatistics") {
      doc.getElementById("work-raw").textContent = "";
      context.document.result = null;
    }
  }

  function controls() {
    for (const [id, button] of buttons) {
      const reason = context.registry.reason(id, context);
      button.disabled = !!active || !!reason;
      button.title = reason || "";
    }
    service.disabled = !!active;
    user.disabled = password.disabled = !!active || !!context.registry.reason("sharing.dashboardIn", context);
    restriction.textContent = context.registry.reason("sharing.fetch", context) || "";
    results.setAttribute("aria-busy", String(!!active));
  }

  function edit() {
    generation++;
    active = null;
    context.emit("cancelConfirmation");
    clear();
    context.requests["sharing.cached"] = {service: service.value};
    context.requests["sharing.fetch"] = {service: service.value};
    status.textContent = context.registry.reason("sharing.cached", context) ||
      "Show saved statistics to check the cache offline.";
    controls();
  }

  async function submit(id) {
    if (active) return;
    const ticket = ++generation;
    clear();
    active = id;
    controls();
    status.textContent = id === "sharing.cached" ? actions[id] : "After confirmation · " + actions[id];
    const pending = context.attempt(id);
    if (id === "sharing.dashboardIn") user.value = password.value = "";
    const reply = await pending;
    if (signal.aborted || ticket !== generation) return;
    active = null;
    controls();
    if (reply.state === "done") {
      draw(reply.result);
    } else {
      status.textContent = reply.state === "unknown" ? "Outcome unknown. Check saved statistics." :
        "Cancelled or refused. Check the command message.";
    }
    buttons.get(id).focus();
  }

  function update(next) {
    context = next;
    user.value = password.value = "";
    edit();
  }

  // Resolve private inputs only at invocation, including menu and palette actions.
  Object.defineProperty(context.requests, "sharing.dashboardIn", {
    configurable: true,
    get: () => ({username: user.value.trim(), password: password.value})
  });
  service.addEventListener("change", edit, {signal});
  session.addEventListener("input", edit, {signal});
  session.addEventListener("keydown", event => {
    if (event.target === password && event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      buttons.get("sharing.dashboardIn")?.click();
    }
  }, {signal});
  doc.getElementById("document").addEventListener("result", ({detail}) => {
    if (detail?.kind !== "accountStatistics") return;
    if (["signed_in", "signed_out", "refused_key", "no_answer"].includes(detail.action)) {
      user.value = password.value = "";
    }
    if (!active) draw(detail);
  }, {signal});
  update(context);
  return {update, unmount() {
    life.abort();
    password.value = user.value = "";
    for (const id of Object.keys(actions)) delete context.requests[id];
    root.replaceChildren();
  }};
});
