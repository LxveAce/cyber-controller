(function () {
  "use strict";

  const review = "trails.reviewBeacon";
  const reset = "trails.resetBeacon";
  const metres = value => value.toFixed(1) + " m";

  function add(parent, tag, text, style) {
    const node = parent.ownerDocument.createElement(tag);
    if (style) node.className = style;
    if (text) node.textContent = text;
    parent.append(node);
    return node;
  }

  function plot(parent, segments, peak) {
    const svg = parent.ownerDocument.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 480 240");
    svg.setAttribute("aria-hidden", "true");
    svg.style.cursor = "default";
    parent.append(svg);
    function shape(tag, attributes) {
      const node = svg.ownerDocument.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
      svg.append(node);
    }

    const points = segments.flat();
    const [origin, latitude] = points[0];
    const east = ([lon]) => (((lon - origin + 540) % 360) - 180) * Math.cos(latitude * Math.PI / 180);
    const north = ([, lat]) => lat;
    const bounds = project => {
      const values = points.map(project);
      const min = Math.min(...values), max = Math.max(...values);
      return {center: (max + min) / 2, span: max - min};
    };
    const x = bounds(east), y = bounds(north);
    const scale = Math.min(440 / x.span, 200 / y.span, Number.MAX_SAFE_INTEGER);
    const px = point => 240 + (east(point) - x.center) * scale;
    const py = point => 120 - (north(point) - y.center) * scale;
    for (const segment of segments) {
      const path = segment.map(p => [px(p), py(p)].join(",")).join(" ");
      shape("polyline", {points: path, class: "trail-run"});
      for (const point of segment) {
        shape("circle", {cx: px(point), cy: py(point), r: 4, class: "trail-one"});
      }
    }
    const last = points.at(-1);
    shape("rect", {x: px(last) - 6, y: py(last) - 6, width: 12, height: 12, class: "trail-gps"});
    if (peak) {
      const point = [peak.lon, peak.lat];
      shape("circle", {cx: px(point), cy: py(point), r: 12, class: "trail-wifi",
        style: "fill:none"});
    }
  }

  function show(output, result) {
    const {peak, count, stale, unplaced, gaps, walked_m: walked, segments} = result;
    const map = add(output, "div");
    const details = add(output, "div", "", "trail-info");
    details.id = "beacon-trail-details";
    const line = text => add(details, "p", text, "trail-block");
    add(details, "h3", "Recorded walk");
    line((count - stale - unplaced) + " of " + count + " fixes placed");
    line("Distance walked · " + (walked == null ? "Unknown" : metres(walked)));
    if (peak) {
      add(details, "h3", "Strongest area");
      line(peak.rssi + " dBm at " + peak.lat.toFixed(6) + ", " + peak.lon.toFixed(6));
      line(peak.confidence + " confidence · " + peak.support + " distinct " +
        (peak.support === 1 ? "position" : "positions within " + metres(peak.radius_m)) +
        " in the top 3 dB.");
      add(details, "h3", "From the last fix to the peak");
      const bearing = peak.bearing_deg == null ? "No clear bearing" :
        (Math.round(peak.bearing_deg) % 360) + "° true";
      line(bearing + " · " + metres(peak.range_m));
      line("The peak marks a reading. The beacon position is unknown.");
    } else {
      add(details, "h3", "No peak estimate or direction");
      line(stale || unplaced || gaps
        ? stale + " stale · " + unplaced + " unplaced · " + gaps +
          " gaps over 30 s. Each fix must be within 5 s of its sample."
        : "Use distinct positions and a signal change of at least 6 dB.");
    }
    if (segments.length) {
      plot(map, segments, peak);
      add(map, "p", "North up · Square marks the last placed fix" +
        (peak ? " · Ring marks the peak" : ""), "trail-legend trail-block");
    } else {
      add(map, "p", "No usable positions. Check the coordinates and fix times.", "trail-empty");
    }
  }

  function mount(root, initial) {
    const win = root.ownerDocument.defaultView;
    const life = new AbortController();
    const panel = add(root, "div", "", "trails");
    const editor = add(panel, "div");
    add(editor, "p", "Paste one authorized test beacon recording. Offline review only.",
      "trail-block");
    const label = add(editor, "label", "Sample time (s), signal (dBm), latitude, longitude, fix time (s)",
      "trail-block");
    const input = add(label, "textarea", "", "ws-data");
    input.setAttribute("aria-label", "Test beacon recording");
    input.style.width = "100%";
    input.rows = 6;
    input.spellcheck = false;
    input.placeholder = "0,-72,0,0,0\n10,-45,0.0001,0,10\n20,-65,0,0,20";
    add(editor, "p", "Use increasing times on the same clock and signals from -105 to -5 dBm. " +
      "Leave missing positions or fix times blank. Up to 900 rows and 48 KiB.",
      "trail-block ws-secondary");
    const actions = add(panel, "div", "", "trail-head trail-bar");
    const open = add(actions, "button", "Review trail");
    const back = add(actions, "button", "Reset trail");
    open.type = back.type = "button";
    const status = add(actions, "span");
    status.setAttribute("role", "status");
    const output = add(panel, "div", "", "trail-work");
    output.tabIndex = -1;
    output.setAttribute("role", "region");
    output.setAttribute("aria-label", "Trail summary");
    output.setAttribute("aria-describedby", "beacon-trail-details");
    let context, ticket = 0, release;

    function draft() {
      const reason = context.registry.reason(review, context) ||
        context.registry.reason(reset, context) ||
        (!win.navigator.locks && "This host cannot reserve recordings. Open in a local browser.");
      input.disabled = Boolean(reason);
      open.disabled = input.disabled || !input.value.trim() || input.value.length > 49152;
      status.textContent = reason || (open.disabled ? "Enter a recording." : "Ready to review.");
      if (!reason && input.value.length > 49152) status.textContent = "Use up to 48 KiB.";
      context.requests[review] = open.disabled ? undefined : {recording: input.value};
    }

    function restore(message) {
      release?.();
      release = undefined;
      context.requests[reset] = undefined;
      output.replaceChildren();
      output.hidden = back.hidden = true;
      editor.hidden = open.hidden = input.readOnly = false;
      draft();
      if (message) {
        status.textContent = message;
        input.focus();
      }
    }

    async function start() {
      if (open.disabled) return;
      const current = ++ticket;
      const request = context.requests[review];
      open.disabled = input.readOnly = true;
      status.textContent = "Opening recording…";
      try {
        const normalized = request.recording.trim().replace(/[ \t]/g, "");
        const bytes = new TextEncoder().encode(normalized);
        const hash = await win.crypto.subtle.digest("SHA-256", bytes);
        if (current !== ticket) return;
        const key = "trail-" + Array.from(new Uint8Array(hash)).join(".");
        await win.navigator.locks.request(key, {ifAvailable: true}, async lock => {
          if (current !== ticket) return;
          if (!lock) return restore("Another view owns this recording. Reset it there first.");
          const finished = new Promise(resolve => { release = resolve; });
          const result = await context.invoke(review, request);
          if (current !== ticket) return;
          if (!result) return restore("Review unavailable. Check access and the recording.");
          show(output, result);
          context.requests[review] = undefined;
          context.requests[reset] = request;
          editor.hidden = open.hidden = true;
          output.hidden = back.hidden = back.disabled = false;
          status.textContent = "Offline review · Reset to return to the recording.";
          output.focus();
          await finished;
        });
      } catch {
        if (current === ticket) restore("Review unavailable. Check the recording and workspace.");
      }
    }

    async function returnToEditor() {
      if (back.disabled || back.hidden) return;
      const current = ++ticket;
      back.disabled = true;
      status.textContent = "Returning to recording…";
      let result;
      try {
        result = await context.invoke(reset, context.requests[reset]);
      } catch {
        result = null;
      }
      if (current === ticket) restore(result
        ? "Trail reset · " + result.count + " samples over " + result.duration_s + " s"
        : "Review closed. Recording summary unavailable. Check access.");
    }

    function update(next) {
      ticket++;
      if (context) context.requests[review] = context.requests[reset] = undefined;
      context = next;
      if (next.registry.reason(review, next)) input.value = "";
      restore();
    }

    input.addEventListener("input", draft, {signal: life.signal});
    open.addEventListener("click", start, {signal: life.signal});
    back.addEventListener("click", returnToEditor, {signal: life.signal});
    update(initial);
    return {update, unmount() {
      ticket++;
      life.abort();
      release?.();
      context.requests[review] = context.requests[reset] = undefined;
      root.replaceChildren();
    }};
  }

  if (typeof module === "object" && module.exports) module.exports = {mount};
  else WorkspaceRoutes.registerExtension("trails", "compass", mount);
})();
