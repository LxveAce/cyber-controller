"use strict";

WorkspaceRoutes.registerExtension("os-images", "wire-disks", (root, context) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const raw = host.querySelector(".work-results pre");
  const previousStyle = raw.style.cssText;
  const life = new AbortController();
  const {signal} = life;
  let generation = 0;
  let choices;
  const list = "os-images.choices";
  const inspect = "os-images.inspect";
  const status = "os-images.work-status";
  const buttons = new Map();
  const number = value => value.toLocaleString("en-US");

  function add(parent, tag, text, className) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    parent.append(node);
    return node;
  }

  function line(parent) {
    const row = add(parent, "div", null, "actions");
    row.style.justifyContent = "start";
    return row;
  }

  function field(row, label, tag = "select") {
    const box = add(row, "label", label + " ");
    box.style.maxWidth = "100%";
    const input = add(box, tag);
    input.setAttribute("aria-label", label);
    input.style.maxWidth = "100%";
    return input;
  }

  function action(row, id) {
    const command = context.registry.commands.find(item => item.id === id);
    if (!command) return;
    const button = add(row, "button", command.label);
    buttons.set(id, button);
    button.addEventListener("click", async () => {
      const request = context.requests[id];
      CCFirmwareDisplay.display(notice);
      notice.textContent = "Reading…";
      const result = await context.invoke(id, request);
      if (!result && !signal.aborted && request.generation === generation) {
        notice.textContent = "No new result. Check access and refresh the list.";
      }
    }, {signal});
  }

  function options(select, prompt, rows) {
    const previous = select.value;
    select.replaceChildren();
    add(select, "option", prompt).value = "";
    for (const [value, text] of rows) add(select, "option", text).value = value;
    if (rows.some(([value]) => value === previous)) select.value = previous;
  }

  const rawHeading = doc.createElement("h2");
  rawHeading.textContent = "Raw output";
  rawHeading.hidden = true;
  raw.before(rawHeading);
  Object.assign(raw.style, {maxHeight: "144px", overflow: "auto", margin: "0",
    font: "13px/20px Consolas, monospace"});
  Object.assign(root.parentElement.style, {padding: "12px", borderTop: "1px solid var(--divider)"});
  Object.assign(root.style, {display: "grid", gap: "12px", padding: "8px 0",
    gridTemplateColumns: "minmax(0, 1fr)", fontSize: "13px"});
  const top = line(root);
  action(top, list);
  add(top, "span", "Read-only · .img and .iso files in ~/.cyber-controller/os-images");
  const catalog = add(root, "details");
  const source = line(root);
  const image = field(source, "Image file");
  const sector = field(source, "Bytes per sector");
  for (const size of [512, 4096]) add(sector, "option", size).value = size;
  const comparison = line(root);
  const target = field(comparison, "Compare with");
  const capacity = field(comparison, "Capacity (bytes)", "input");
  capacity.type = "number";
  capacity.min = "1";
  capacity.placeholder = "Optional";
  Object.assign(capacity.style, {minHeight: "var(--control)", background: "var(--canvas)",
    color: "var(--text)", border: "1px solid var(--secondary)", padding: "0 8px"});
  action(comparison, inspect);
  const note = add(root, "p");
  note.style.color = "var(--secondary)";
  const workRow = line(root);
  const work = field(workRow, "OS work");
  action(workRow, status);
  const notice = add(root, "p");
  notice.setAttribute("role", "status");
  const details = add(root, "div");
  details.style.overflow = "auto";
  const review = add(root, "p", "WRITES · ERASES · Writing replaces all data on the drive. ");
  const link = add(review, "a", "Open Devices and choose Software OS to review a write");
  link.href = "/reform?workspace=legacy#device";
  link.style.color = "var(--focus)";

  function missingSelection(id) {
    if (!choices) return "Use List local images to load images and OS work.";
    if (id === status) return work.disabled ? "No OS work in this session." : "Choose an OS work item.";
    if (image.disabled) return "No local images found. Add an .img or .iso file and refresh the list.";
    return image.value ? "Enter a positive whole number of bytes." : "Choose an image to inspect.";
  }

  function sync() {
    const selected = choices?.targets.find(item => item.ref === target.value);
    capacity.disabled = Boolean(selected);
    if (selected) capacity.value = selected.size;
    const common = {atRevision: context.revision, generation};
    const requests = context.requests;
    requests[list] = common;
    requests[inspect] = image.value && capacity.validity.valid &&
      Number.isSafeInteger(Number(capacity.value)) ? {...common, image: image.value,
        target: target.value, capacity: Number(capacity.value), sectorSize: Number(sector.value)} : {};
    requests[status] = work.value ? {...common, work: work.value} : {};
    for (const [id, button] of buttons) {
      const reason = context.registry.reason(id, context) ||
        (requests[id].generation == null ? missingSelection(id) : "");
      button.disabled = Boolean(reason);
      button.title = reason;
      button.setAttribute("aria-description", reason);
    }
  }

  function clear() {
    generation++;
    details.replaceChildren();
    CCFirmwareDisplay.display(notice);
    notice.className = "";
    rawHeading.hidden = true;
    if (context.document.result?.generation != null) {
      raw.textContent = "";
      context.document.result = null;
    }
  }

  function populate(result) {
    choices = result;
    const {images = [], targets = [], work: jobs = []} = result || {};
    options(image, "Choose a local image", images.map(item =>
      [item.ref, item.name + " · " + number(item.size) + " bytes"]));
    const previousTarget = target.value;
    options(target, "Entered capacity", targets.map(item => [item.ref,
      item.name + " · " + item.bus + " · " + number(item.size) + " bytes" +
      (item.fixed === true ? " · Fixed" : item.fixed === null ? " · Removability unknown" : "")]));
    if (previousTarget && !target.value) capacity.value = "";
    options(work, "Choose existing work", jobs.map(id => [id, id]));
    image.disabled = !images.length;
    work.disabled = !jobs.length;
    target.disabled = !targets.length;
    catalog.hidden = !result;
    catalog.replaceChildren();
    note.textContent = targets.length ?
      "Drive snapshots come from this session. Capacity alone cannot verify the medium or a write." :
      "No drive snapshot available. Enter a capacity to compare sizes without opening a drive.";
    if (result) {
      add(catalog, "summary", "Bundled OS versions and SD profiles");
      for (const entry of result.catalog) {
        add(catalog, "p", [entry.name, entry.version || "Version unknown", entry.type,
          entry.has_hash ? "Hash available" : "No pinned hash", "Signature " + entry.signature].join(" · "));
      }
      const profiles = result.profiles.map(item => item.danger ? item.name + " · " + item.danger : item.name);
      add(catalog, "p", "SD profiles · " + profiles.join(", "));
      notice.textContent = images.length ? "Choose an image to inspect its partitions." :
        "No local images found. Add a regular image file to the folder and refresh the list.";
      if (previousTarget && !target.value) notice.textContent = "Drive snapshot changed. Choose again.";
      if (!jobs.length) notice.textContent += " No OS work in this session.";
    } else {
      notice.textContent = context.registry.reason(list, context) || "List local images to begin.";
    }
    sync();
  }

  function displayLayout(result) {
    const layout = result.layout;
    const delta = layout.capacity_bytes - layout.image_bytes;
    const fit = result.fits == null ? "Capacity unknown" :
      result.fits ? number(delta) + " bytes to spare" : number(-delta) + " bytes over capacity";
    notice.textContent = [layout.scheme, number(layout.image_bytes) + " bytes", fit].join(" · ");
    if (layout.issues.length || result.fits === false) notice.className = "warning";
    for (const issue of layout.issues) add(details, "p", issue, "warning");
    if (!layout.partitions.length) {
      add(details, "p", "No partitions to display.");
      return;
    }
    const table = add(details, "table");
    table.setAttribute("aria-label", "Partitions");
    function row(parent, tag, values) {
      const tr = add(parent, "tr");
      values.forEach((value, index) => {
        const cell = add(tr, tag, value);
        if (index !== 1 && index !== 2) cell.style.textAlign = "right";
        cell.style.width = "auto";
      });
    }
    const head = add(table, "thead");
    row(head, "th", ["Slot", "Type", "Name", "First sector", "Last sector", "Sectors"]);
    const body = add(table, "tbody");
    for (const p of layout.partitions) {
      row(body, "td", [p.number, p.kind, p.name, number(p.first_lba), number(p.last_lba),
        number(p.last_lba - p.first_lba + 1)]);
    }
  }

  host.addEventListener("result", ({detail: result}) => {
    if (result?.generation == null) return;
    if (result.generation !== generation || (result.status && result.status.work_id !== work.value)) {
      raw.textContent = "";
      context.document.result = null;
      return;
    }
    CCFirmwareDisplay.display(notice);
    rawHeading.hidden = false;
    raw.scrollTop = 0;
    details.replaceChildren();
    notice.className = "";
    if (result.images) populate(result);
    if (result.layout) displayLayout(result);
    if (result.status) {
      const job = result.status;
      if (job.terminal === true) {
        const ending = CCFirmwareEnd("os-image", job);
        if (job.may_be_incomplete) notice.className = "warning";
        CCFirmwareDisplay.display(notice, ending, [
          "OS work · " + job.phase + ".",
          job.preview && "Image verification · " + job.preview.verification + ".",
          job.may_be_incomplete && "The drive may be incomplete."
        ]);
        return;
      }
      notice.textContent = "OS work · " + job.phase + ".";
      if (job.preview) notice.textContent += " Image verification · " + job.preview.verification + ".";
      if (job.reason) notice.textContent += " " + job.reason;
      if (job.may_be_incomplete) {
        notice.className = "warning";
        notice.textContent += " Uncertain write. The drive may be incomplete.";
      }
    }
  }, {signal});

  root.addEventListener("input", event => {
    clear();
    if (event.target === target) capacity.value = "";
    sync();
    if (!capacity.validity.valid || !Number.isSafeInteger(Number(capacity.value))) {
      notice.textContent = "Enter a positive whole number of bytes.";
    }
  }, {signal});

  function reset() {
    clear();
    capacity.value = "";
    sector.value = "512";
    populate(null);
  }

  reset();
  return {
    update(next) {
      context = next;
      reset();
    },
    unmount() {
      life.abort();
      clear();
      rawHeading.remove();
      raw.style.cssText = previousStyle;
      for (const id of [list, inspect, status]) delete context.requests[id];
      root.replaceChildren();
    }
  };
});
