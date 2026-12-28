"use strict";

WorkspaceRoutes.registerExtension("firmware", "wire-images", (root, context) => {
  const inspect = "firmware-files.inspect";
  const list = "firmware-files.backups";
  const compare = "firmware-files.compare";
  const chunkSize = 45 * 1024;
  const life = new AbortController();
  const {signal} = life;
  const doc = root.ownerDocument;
  root.parentElement.style.padding = "8px 12px";

  function add(parent, tag, text) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  if (context.scope !== "firmware-files") {
    const link = add(root, "a", "Open image and backup tools");
    link.href = "/work/devices/firmware?pane=files";
    link.style.color = "var(--focus)";
    return {update() {}, unmount() { root.replaceChildren(); }};
  }

  const host = root.closest("#document");
  const raw = host.querySelector(".work-results pre");
  const initialStyle = raw.style.cssText;
  Object.assign(raw.style, {maxHeight: "144px", overflow: "auto", margin: "0"});
  Object.assign(root.style, {display: "grid", gridTemplateColumns: "minmax(0, 1fr)",
    padding: "8px 0", gap: "12px"});
  let image;
  let fileVersion = 0;
  let pairVersion = 0;

  function line(parent) {
    const row = add(parent, "div");
    row.className = "actions";
    row.style.justifyContent = "start";
    return row;
  }

  async function send(id, request) {
    context.requests[id] = request;
    const result = await context.invoke(id, request);
    if (!result && !signal.aborted && request === context.requests[id]) {
      if (id === inspect && image) context.requests[inspect] = fragment(0);
      notice.textContent = "No new result. Check the workspace message and try again.";
    }
  }

  function action(row, id, label) {
    const command = context.registry.commands.find(item => item.id === id);
    const button = add(row, "button", label || command?.label);
    button.type = "button";
    button.addEventListener("click", () => send(id, context.requests[id]), {signal});
    return button;
  }

  const files = line(root);
  const file = add(add(files, "label", "Intel HEX or UF2 image "), "input");
  file.type = "file";
  file.accept = ".hex,.ihex,.uf2";
  file.style.maxWidth = "100%";
  const open = action(files, inspect);
  const fileStatus = add(root, "p");
  const heading = line(root);
  add(heading, "h3", "Saved backups");
  const refresh = action(heading, list, "Refresh backups");
  const help = add(root, "p", "Compare local backups up to 32 MiB each. " +
    "Enter each board ID from your records. Saved backups identify the chip and port only.");
  help.style.color = "var(--secondary)";

  function choice(side) {
    const row = line(root);
    const select = add(add(row, "label", side + " backup "), "select");
    select.style.maxWidth = "100%";
    const board = add(add(row, "label", side + " board ID "), "input");
    board.maxLength = 80;
    board.autocomplete = "off";
    Object.assign(board.style, {background: "var(--canvas)", color: "var(--text)",
      border: "1px solid var(--secondary)", minHeight: "var(--control)", padding: "0 8px"});
    select.addEventListener("change", () => {
      board.value = "";
      preparePair();
    }, {signal});
    board.addEventListener("input", preparePair, {signal});
    return {select, board};
  }

  const left = choice("Left");
  const right = choice("Right");
  const submit = line(root);
  const difference = action(submit, compare);
  const pairStatus = add(submit, "span");
  const notice = add(root, "p");
  notice.setAttribute("role", "status");
  const evidence = add(root, "section");
  evidence.setAttribute("aria-label", "Image and backup evidence");
  evidence.style.overflow = "auto";

  function clear(kind) {
    if (context.document.result?.kind === kind) {
      context.document.result = null;
      raw.textContent = "";
      evidence.replaceChildren();
      notice.textContent = "";
    }
  }

  function preparePair() {
    clear("backup-comparison");
    pairVersion++;
    const a = left.select.value;
    const b = right.select.value;
    const valid = [left, right].every(side => /^[A-Za-z0-9_.:-]{1,80}$/.test(side.board.value));
    const reason = context.registry.reason(compare, context) ||
      (!a || !b || a === b ? "Choose two different backups." :
        !valid ? "Enter both board IDs using letters, digits, dots, colons, dashes or underscores." : "");
    pairStatus.textContent = reason;
    difference.disabled = Boolean(reason);
    const value = side => [pairVersion, side.select.value, side.board.value].join(":");
    context.requests[compare] = reason ? {} : {name: value(left), ref: value(right)};
  }

  function populate(rows) {
    for (const {select, board} of [left, right]) {
      select.replaceChildren();
      add(select, "option", "Choose a backup").value = "";
      for (const [index, row] of rows.entries()) {
        const time = row.taken?.replace(/(....)(..)(..)_(..)(..)(..)/, "$1-$2-$3 $4:$5:$6");
        const text = [row.label, time || "Time unknown", row.size + " bytes",
          row.detected === true ? "Detected size" : "Size unverified"].filter(Boolean).join(" · ");
        add(select, "option", "#" + (index + 1) + "  " + text).value = row.key;
      }
      select.disabled = !rows.length;
      board.disabled = !rows.length;
      board.value = "";
    }
    preparePair();
  }

  function fragment(offset) {
    const bytes = image.subarray(offset, offset + chunkSize);
    return {ref: [fileVersion, offset, image.length, btoa(String.fromCharCode(...bytes))].join(":")};
  }

  function resetImage() {
    fileVersion++;
    clear("image-map");
    image = null;
    open.disabled = true;
    context.requests[inspect] = {};
    fileStatus.textContent = context.registry.reason(inspect, context) ||
      "Choose a nonempty image up to 2 MiB. Inspection runs locally without saving the file.";
  }

  file.addEventListener("change", async () => {
    resetImage();
    const current = fileVersion;
    const source = file.files[0];
    if (!source?.size || source.size > 2 * 1024 * 1024) return;
    try {
      const data = await source.arrayBuffer();
      if (current !== fileVersion || signal.aborted) return;
      image = new Uint8Array(data);
      context.requests[inspect] = fragment(0);
      open.disabled = false;
      fileStatus.textContent = image.length + " bytes ready for inspection.";
    } catch {
      if (current === fileVersion) fileStatus.textContent = "Cannot read the image. Choose another file.";
    }
  }, {signal});

  function ranges(title, spans) {
    const table = add(evidence, "table");
    add(table, "caption", title + " · " + spans.length);
    const head = add(add(table, "thead"), "tr");
    for (const label of ["Start", "End (exclusive)", "Bytes"]) {
      add(head, "th", label).style.textAlign = "right";
    }
    const body = add(table, "tbody");
    const hex = n => "0x" + n.toString(16).padStart(8, "0");
    for (const {start, end} of spans.slice(0, 100)) {
      const row = add(body, "tr");
      for (const value of [hex(start), hex(end), end - start]) {
        add(row, "td", value).style.textAlign = "right";
      }
    }
    if (spans.length > 100) add(evidence, "p", "First 100 shown. The raw result lists every range.");
  }

  host.addEventListener("result", ({detail: result}) => {
    evidence.replaceChildren();
    notice.textContent = "";
    if (result?.kind === "backup-list") {
      populate(result.backups);
      notice.textContent = result.backups.length + " saved backups.";
    } else if (result?.kind === "image-map") {
      if (result.selection !== String(fileVersion)) return clear(result.kind);
      if (result.received) {
        fileStatus.textContent = result.received + " of " + image.length + " bytes received.";
        void send(inspect, fragment(result.received));
        return;
      }
      context.requests[inspect] = fragment(0);
      fileStatus.textContent = image.length + " bytes selected.";
      if (result.error) {
        add(evidence, "p", result.error).style.color = "var(--danger)";
        return;
      }
      notice.textContent = result.format.toUpperCase() + " · " + result.withheldBytes +
        " mapped bytes withheld. Address ranges alone cannot establish board compatibility.";
      ranges("Mapped addresses", result.ranges);
    } else if (result?.kind === "backup-comparison") {
      if (result.selection !== String(pairVersion)) return clear(result.kind);
      const comparison = result.comparison;
      notice.textContent = "Restore compatibility " + comparison.restore_compatibility + " · " +
        result.withheldBytes + " backup bytes withheld. Board IDs supplied by the operator.";
      if (comparison.verified) {
        ranges("Changed offsets", comparison.changed);
      } else {
        add(evidence, "h3", "Differences unverified");
        for (const issue of comparison.issues) add(evidence, "p", issue);
      }
    }
  }, {signal});

  function update(next) {
    context = next;
    file.value = "";
    resetImage();
    file.disabled = !!context.registry.reason(inspect, context);
    refresh.disabled = !!context.registry.reason(list, context);
    clear("backup-list");
    context.requests[list] = {};
    populate([]);
    notice.textContent = context.registry.reason(list, context) || "";
  }

  update(context);
  return {update, unmount() {
    life.abort();
    raw.style.cssText = initialStyle;
    for (const id of [inspect, list, compare]) delete context.requests[id];
    root.replaceChildren();
  }};
});
