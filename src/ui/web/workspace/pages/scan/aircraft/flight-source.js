"use strict";

WorkspaceRoutes.registerExtension("aircraft", "flight-source", (root, context) => {
  const life = new AbortController();
  const buttons = new Map();
  const sources = {
    auto: "Automatic", external: "Local feed only", file: "Local file only",
    http: "Local HTTP only", readsb: "readsb", dump1090: "dump1090", rtl_adsb: "rtl_adsb"
  };
  let snapshot, pending = false;

  function add(parent, tag, text, style) {
    const node = root.ownerDocument.createElement(tag);
    if (text) node.textContent = text;
    if (style) node.className = style;
    parent.append(node);
    return node;
  }

  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Aircraft reception");
  root.classList.add("aircraft");
  const tools = add(root, "div", "", "air-bar");
  const source = add(add(tools, "label", "Viewer source "), "select");
  source.setAttribute("aria-label", "Viewer source");
  for (const [value, label] of Object.entries(sources)) {
    add(source, "option", label).value = value;
  }
  for (const key of ["reception", "listen", "share", "detachViewer", "endDrive"]) {
    const id = "aircraft." + key;
    const command = context.registry.commands.find(item => item.id === id);
    if (!command) continue;
    const button = add(tools, "button", command.label);
    button.type = "button";
    button.onclick = () => send(key);
    buttons.set(key, button);
  }
  const note = add(root, "p");
  const status = add(root, "p");
  status.setAttribute("role", "status");
  status.setAttribute("aria-label", "Reception status");
  const summary = add(root, "div");
  const selection = add(summary, "div", "", "air-bar");
  const aircraft = add(add(selection, "label", "Aircraft address "), "select");
  aircraft.setAttribute("aria-label", "Aircraft address");
  const count = add(selection, "span");
  const facts = add(summary, "dl");

  function enable(key, data, reason) {
    const button = buttons.get(key);
    if (!button) return;
    const id = "aircraft." + key;
    const why = context.registry.reason(id, context) || (pending && "Request pending.") ||
      (!data && reason);
    button.disabled = Boolean(why);
    button.title = why || "";
    button.setAttribute("aria-description", why || "");
    if (data) context.requests[id] = data;
    else delete context.requests[id];
  }

  function controls() {
    const {viewer, drive, recording, state, otherDrive} = snapshot || {};
    const busy = viewer || drive || otherDrive || state === "unconfirmed";
    enable("reception", {selected: aircraft.value});
    enable("listen", !busy && {source: source.value},
      otherDrive ? "End the current Drive first." : "Reception is already reserved.");
    enable("share", drive && !viewer && {drive},
      viewer ? "Viewer open." : "Refresh while Drive receives aircraft.");
    enable("detachViewer", viewer && !recording && {viewer},
      recording ? "Finish the aircraft capture first." : "No open viewer.");
    enable("endDrive", drive && {drive}, "No Drive using aircraft reception.");
    source.disabled = pending || Boolean(busy || context.registry.reason("aircraft.listen", context));
    aircraft.disabled = pending || !aircraft.value;
    note.textContent = drive ?
      "Closing the viewer leaves Drive running. Stop Drive locally ends all its inputs and keeps the recording here." :
      "Automatic uses a fresh local feed first. If stale or missing, it tries a free RTL-SDR.";
  }

  const utc = time => new Date(time * 1000).toISOString().replace("T", " ");
  const signal = value => value == null ? "Unknown" : value.toFixed(1) + " dBFS";
  const point = p => p ? p.km.toFixed(2) + " km · " + p.lat.toFixed(5) + ", " +
    p.lon.toFixed(5) + " · " + utc(p.time) : "Unknown";

  function show({detail: data}) {
    if (data?.kind !== "flightSource") return;
    snapshot = data;
    const {viewer, drive, source: actual, summary: row} = data;
    const owner = drive ? (viewer ? "Viewer and Drive" : "Drive only") :
      (viewer ? "Viewer only" : "No listener");
    const input = actual === "external" ? "Local feed" : actual && "RTL-SDR · " + actual;
    status.textContent = [
      data.saved && "Drive saved locally.",
      data.saved === false && "Drive stopped. Check Drive for the recording status.",
      owner + ".", input && input + ".",
      data.otherDrive && "Drive is using other inputs. End it in Drive before starting a viewer.",
      data.fallback && "Receiver fallback. Local feed stale or unavailable.",
      data.state === "busy" && "Receiver conflict.", data.detail,
      data.retry && "Automatic retry after " + data.retry + " s.",
      data.waiting && "Drive is waiting for a location fix.",
      data.recording && "Finish the aircraft capture before closing the viewer.",
      (viewer || drive) && "Refresh reception for the latest state."
    ].filter(Boolean).join(" ");
    aircraft.replaceChildren();
    for (const address of data.contacts) add(aircraft, "option", address).value = address;
    summary.hidden = !(viewer || drive || data.total);
    count.textContent = (drive ? "Drive" : viewer ? "Viewer" : "Last reception") +
      " · " + data.contacts.length + " of " + data.total + " aircraft · Dropped " + data.dropped +
      " · Distances use the receiver location at each observation.";
    facts.replaceChildren();
    if (row) {
      aircraft.value = row.icao;
      for (const [label, value] of [
        ["Aircraft", row.icao + (row.flight ? " · " + row.flight : "")],
        ["Messages", String(row.messages)], ["Accepted positions", String(row.placements)],
        ["First heard", utc(row.first)], ["Last heard", utc(row.last)],
        ["Strongest signal", signal(row.strongest)], ["Weakest signal", signal(row.weakest)],
        ["Nearest accepted point", point(row.nearest)], ["Farthest accepted point", point(row.farthest)]
      ]) {
        const pair = add(facts, "div");
        add(pair, "dt", label);
        add(pair, "dd", value, "ws-data");
      }
    } else {
      count.textContent += data.total ? " · Selection expired. Choose another aircraft." :
        " · No reports yet.";
    }
    controls();
  }

  async function send(key) {
    if (pending || buttons.get(key)?.disabled) return;
    const opener = root.ownerDocument.activeElement;
    pending = true;
    controls();
    status.textContent = "Checking reception…";
    const reply = await context.attempt("aircraft." + key);
    if (life.signal.aborted) return;
    pending = false;
    if (reply.state !== "done") {
      reset(context);
      status.textContent = reply.state === "unknown" ? "State unknown. Refresh reception." :
        "Request refused or interrupted. Refresh reception to check ownership.";
    }
    controls();
    if (root.contains(opener) && root.ownerDocument.activeElement === root.ownerDocument.body) {
      (opener.disabled ? buttons.get("reception") : opener)?.focus();
    }
  }

  function reset(next) {
    context = next;
    snapshot = null;
    summary.hidden = true;
    aircraft.replaceChildren();
    facts.replaceChildren();
    status.textContent = context.registry.reason("aircraft.reception", context) ||
      "Refresh reception to see the current listener or start a viewer.";
    controls();
  }

  source.onchange = controls;
  aircraft.onchange = () => send("reception");
  root.closest("#document").addEventListener("result", show, {signal: life.signal});
  reset(context);
  return {
    update: reset,
    unmount() {
      life.abort();
      for (const key of buttons.keys()) delete context.requests["aircraft." + key];
      root.replaceChildren();
    }
  };
});
