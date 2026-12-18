"use strict";

WorkspaceRoutes.registerExtension("decoders", "wire-signals", (root, initial) => {
  const id = "decoders.decodeBlocks";
  const host = root.closest("#document");
  const raw = host.querySelector("#work-raw");
  const previous = {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  const life = new AbortController();
  const options = {signal: life.signal};
  let context = initial;

  function add(parent, tag, text, css = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = css;
    parent.append(node);
    return node;
  }

  const panel = add(root, "div", "", "decoders");
  const bar = add(panel, "div", "", "dc-line");
  const label = add(bar, "label", "Recorded blocks · One JSON object per line");
  const decode = add(bar, "button", "Decode saved blocks");
  const input = add(panel, "textarea", "", "ws-data");
  input.id = label.htmlFor = "saved-signal-blocks";
  input.spellcheck = false;
  input.wrap = "off";
  input.style.inlineSize = "100%";
  input.style.blockSize = "var(--ws-dock-open)";
  input.style.boxSizing = "border-box";
  const help = add(panel, "div", "", "dc-note");
  help.id = "saved-signal-format";
  input.setAttribute("aria-describedby", help.id);
  add(help, "div", '{"decoder":"Nexus-TH","pulses":[…]} · Use positive marks and negative gaps in µs. Include matching repeats.');
  add(help, "div", '{"decoder":"RDS","rate_hz":…,"pcm8":"…"} · Use base64 signed 8-bit FM multiplex samples at 118,750 Hz or higher.');
  add(help, "div", 'Use {"lost":…} or {"withheld":…} for missing block counts. Each line decodes separately, offline.');
  const status = add(panel, "div", "", "dc-line");
  status.setAttribute("role", "status");
  const rows = add(panel, "div", "");
  rows.setAttribute("aria-label", "Decoded records");
  rows.setAttribute("role", "region");

  function describe(row) {
    if (row.lost || row.withheld) {
      const count = row.lost || row.withheld;
      return count + (count === 1 ? " block " : " blocks ") + (row.lost ? "lost" : "withheld");
    }
    if (row.reason) return row.reason;
    if (row.reading) {
      const r = row.reading;
      return "Sensor " + r.sensor_id + " · Channel " + r.channel + " · " +
        r.temperature_c + " °C · " + r.humidity_percent + "% RH · Matching repeats, no checksum";
    }
    return "Station " + row.station_id + " · " + (row.station_name ?? "Name incomplete") +
      " · " + (row.radio_text ?? "RadioText incomplete");
  }

  function show({detail}) {
    if (detail?.kind !== "savedSignals") return;
    input.scrollLeft = 0;
    input.scrollTop = 0;
    raw.style.maxBlockSize = "var(--ws-dock-open)";
    raw.style.overflow = "auto";
    raw.scrollTop = 0;
    if (raw.hidden) host.querySelector(".ws-raw-toggle").click();
    const {blocks, decoded, rejected} = detail.records;
    status.textContent = decoded + " decoded · " + rejected + " rejected";
    rows.replaceChildren();
    for (const row of blocks) {
      const line = add(rows, "div", "", "dc-note");
      const heading = add(line, "strong", ["Line " + row.line, row.decoder].filter(Boolean).join(" · "));
      heading.style.marginInlineEnd = "var(--ws-gap-md)";
      add(line, "span", describe(row), row.reason || row.lost || row.withheld ? "ws-warning" : "");
      if (row.groups) add(line, "span", " · Groups " + row.groups.length + " · Rejected groups " + row.rejected_groups);
    }
  }

  function clearResult() {
    if (context.document.result?.kind === "savedSignals") raw.textContent = "";
    rows.replaceChildren();
  }

  function publish() {
    clearResult();
    const blocks = input.value.trimEnd();
    const invalid = !blocks ? "Paste recorded blocks to decode." :
      blocks.split("\n").length > 128 || /[^\x00-\x7f]/.test(blocks) ||
      JSON.stringify(blocks).length > 61440 ? "Use up to 128 ASCII lines and 60 KiB of encoded text." : "";
    decode.title = context.registry.reason(id, context) ||
      (context.denied || context.connected === false ? "Reconnect to decode saved blocks." : invalid);
    decode.disabled = Boolean(decode.title);
    if (decode.disabled) delete context.requests[id];
    else context.requests[id] = {blocks};
    status.textContent = decode.title || "Ready to decode.";
  }

  input.addEventListener("input", () => {
    context.emit("cancelConfirmation");
    publish();
  }, options);
  host.addEventListener("result", show, options);
  decode.addEventListener("click", async () => {
    const request = context.requests[id];
    if (!request) return;
    clearResult();
    status.textContent = "Decoding…";
    const result = await context.invoke(id, request);
    if (!result && !life.signal.aborted && request === context.requests[id]) {
      status.textContent = root.ownerDocument.getElementById("command-announcement").textContent ||
        "No result. Check the recording and try again.";
    }
  }, options);

  publish();
  return {
    update(next) {
      delete context.requests[id];
      context = next;
      publish();
    },
    unmount() {
      life.abort();
      delete context.requests[id];
      Object.assign(raw.style, previous);
      root.replaceChildren();
    }
  };
});
