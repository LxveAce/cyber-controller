"use strict";

WorkspaceRoutes.registerExtension("receivers", "parity-receiver-readiness", (root, initial) => {
  const id = "receivers.readiness";
  const storageKey = "workspace.aircraftReceiver";
  const doc = root.ownerDocument;
  const win = doc.defaultView;
  const life = new AbortController();
  const destinations = {
    aircraft: ["Aircraft", "/work/scan/aircraft"],
    decoders: ["Decoders", "/work/capture/decoders"],
    spectrum: ["Spectrum", "/work/scan/spectrum"],
    listen: ["Listen", "/work/capture/listen"]
  };
  let context, sample, expiry, pending;
  let selected = "";

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  function picker(parent, label) {
    return add(add(parent, "label", label), "select");
  }

  function fact(parent, name, value) {
    const row = add(parent, "div", "", "rx-fact");
    add(row, "span", name, "ws-secondary");
    add(row, "span", value);
  }

  const section = add(root, "section", "", "receivers");
  section.setAttribute("aria-label", "Aircraft readiness");
  const controls = add(section, "div", "", "rx-actions");
  const receiver = picker(controls, "Receiver");
  const source = picker(controls, "Aircraft decoder");
  for (const name of ["readsb", "dump1090", "rtl_adsb"]) add(source, "option", name).value = name;
  const check = add(controls, "button", "Check aircraft readiness");
  check.type = "button";
  const status = add(section, "p", "", "rx-result");
  status.setAttribute("role", "status");
  status.tabIndex = -1;
  const report = add(section, "div");
  const actions = add(section, "div", "", "rx-actions");
  const review = add(actions, "button");
  review.type = "button";
  const details = add(section, "section");
  details.tabIndex = -1;
  details.setAttribute("aria-label", "Selected receiver review");

  function remember() {
    try {
      win.sessionStorage.setItem(storageKey, JSON.stringify({
        session: context.receiptKey, receiver: selected, source: source.value
      }));
    } catch {
      add(report, "p", "This tab cannot save the receiver selection.", "rx-result ws-warning");
    }
  }

  function request(mode) {
    return {mode, source: source.value, receiver: selected, stamp: mode === "review" ? sample.stamp : ""};
  }

  function choices() {
    receiver.replaceChildren();
    add(receiver, "option", "Choose receiver").value = "";
    for (const row of sample?.receivers || []) {
      add(receiver, "option", "RTL-SDR #" + row.index).value = row.ref;
    }
    receiver.value = selected;
    if (selected && !receiver.value) {
      add(receiver, "option", "Missing · " + selected).value = selected;
      receiver.value = selected;
    }
  }

  function stale() {
    const age = Date.now() / 1000 - sample.observedAt;
    return sample.stale || age < 0 || age >= sample.maxAge;
  }

  function invalidate(message) {
    clearTimeout(expiry);
    details.replaceChildren();
    review.disabled = true;
    review.title = message;
    status.textContent = message;
    status.className = "rx-result ws-warning";
  }

  function show(result) {
    sample = result;
    choices();
    report.replaceChildren();
    remember();
    details.replaceChildren();
    const {air, lease, reason, mode, tools} = result;
    const conflict = result.review === "job";
    const stamp = new Date(result.observedAt * 1000).toLocaleTimeString();
    const label = mode === "refresh" ? "Fresh" : "Cached";
    status.textContent = label + " inventory · " + stamp + " · " +
      (reason || "Ready for aircraft review.");
    status.className = reason ? "rx-result ws-warning" : "rx-result";
    const answers = tools.map(name => {
      const version = result.versions?.[name];
      return name + (version === "help" ? " (help only)" : version ? " " + version : "");
    });
    fact(report, "Programs that answered", answers.join(", ") || "None answered");
    fact(report, "Receiver owner", !lease ? "Unknown" : lease.owner ?
      lease.owner + " · " + lease.readers + (lease.readers === 1 ? " reader" : " readers") : "Unclaimed");
    fact(report, "Aircraft feed", air ? air.detail + (air.source ? " · " + air.source : "") : "Unknown");
    fact(report, "Decoder restarts", air ? String(air.restarts) + " in this feed" : "Unknown");
    review.textContent = conflict ? "Review job " + lease.owner : "Review aircraft";
    review.disabled = !result.review;
    review.title = review.disabled ? reason : "";
    clearTimeout(expiry);
    const expire = () => invalidate("Stale inventory · " + stamp + ". Check aircraft readiness again.");
    if (stale()) return expire();
    expiry = setTimeout(expire, (result.observedAt + result.maxAge) * 1000 - Date.now());
    if (mode !== "review") return;
    add(details, "h2", conflict ? "Job " + lease.owner : "Aircraft review");
    fact(details, "Selected input", selected + " · " + result.source);
    if (conflict) {
      fact(details, "Activity", lease.activity || "Receiver lease");
      if (lease.state) fact(details, "Decoder job", lease.state + " · " +
        lease.records + " records · " + lease.dropped + " dropped");
    } else if (air) {
      fact(details, "Viewer", air.viewer ? "Open" : "Off");
      fact(details, "Drive", air.drive ? "Attached" : "Off");
      fact(details, "Reception", air.aircraft + " aircraft · " + air.frames + " frames");
    }
    const page = conflict ? lease.page : "aircraft";
    const target = destinations[page];
    if (target) {
      const go = add(add(details, "div", "", "rx-actions"), "button", "Open " + target[0]);
      go.type = "button";
      go.onclick = () => load("review", page);
    }
    details.focus();
  }

  async function load(mode, page) {
    if (check.disabled) return;
    if (mode === "review" && stale()) return invalidate("Stale inventory. Check again.");
    const data = request(mode);
    pending = data;
    const opener = doc.activeElement;
    if (section.contains(opener)) status.focus();
    invalidate("Checking readiness… Press Escape to cancel.");
    if (mode !== "review") report.replaceChildren();
    check.disabled = receiver.disabled = source.disabled = true;
    const result = await context.invoke(id, data);
    if (pending !== data) return;
    pending = null;
    check.disabled = receiver.disabled = source.disabled = false;
    if (doc.activeElement === status && opener.isConnected) opener.focus();
    if (!result || result.receiver !== selected || result.source !== source.value) {
      return invalidate("Check refused or interrupted. Check aircraft readiness again.");
    }
    show(result);
    if (!page || review.disabled) return;
    if (page === "aircraft" || page === "decoders") {
      if (!result.selection) return invalidate("Selection unavailable. Check readiness again.");
      try {
        win.sessionStorage.setItem("workspace.receiverReview", JSON.stringify(result.selection));
      } catch {
        return invalidate("This tab cannot carry your selection. Allow session storage and try again.");
      }
    }
    win.location.assign(context.router.resolve(destinations[page][1]).href);
  }

  function change() {
    selected = receiver.value;
    context.requests[id] = request("refresh");
    if (sample) load("cached");
  }

  function update(next) {
    context = next;
    pending = sample = null;
    report.replaceChildren();
    const reason = next.denied || next.stale || next.connected === false ?
      "Reconnect to check readiness." : next.registry.reason(id, next);
    check.disabled = receiver.disabled = source.disabled = Boolean(reason);
    review.textContent = "Review aircraft";
    invalidate(reason || "Check local tools and receivers. This does not start reception.");
    choices();
    next.requests[id] = request("refresh");
  }

  check.onclick = () => load("refresh");
  review.onclick = () => load("review");
  receiver.onchange = source.onchange = change;
  section.onkeydown = event => {
    if (event.key !== "Escape") return;
    if (pending) {
      pending = null;
      context.emit("cancelConfirmation");
      check.disabled = receiver.disabled = source.disabled = false;
      invalidate("Check cancelled. Check again to review.");
      check.focus();
    } else if (details.childElementCount) {
      details.replaceChildren();
      review.focus();
    } else return;
    event.preventDefault();
    event.stopPropagation();
  };
  doc.getElementById("document").addEventListener("result", ({detail}) => {
    if (detail?.kind === "receiverReadiness" && !pending && !check.disabled &&
        detail.receiver === selected && detail.source === source.value) show(detail);
  }, {signal: life.signal});

  update(initial);
  let saved;
  try { saved = JSON.parse(win.sessionStorage.getItem(storageKey)); } catch {}
  if (!check.disabled && initial.receiptKey && saved?.session === initial.receiptKey &&
      /^RTL-SDR [0-9a-f]{16}$/.test(saved.receiver) &&
      Array.from(source.options).some(option => option.value === saved.source)) {
    selected = saved.receiver;
    source.value = saved.source;
    choices();
    initial.requests[id] = request("refresh");
    load("cached");
  }
  return {update, unmount() {
    life.abort();
    clearTimeout(expiry);
    pending = null;
    delete context.requests[id];
    root.replaceChildren();
  }};
});
