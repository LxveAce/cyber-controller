window.CCViews["device-sw"] = function (ctx) {
  "use strict";
  const { getJSON, postJSON, whenFirstShown, nativePick, revealNativeControls } = ctx;
  const el = id => document.getElementById(id);
  const catalog = el("os-select"), source = el("os-source"), path = el("os-path");
  const target = el("os-target"), rescan = el("os-rescan"), prepare = el("os-prepare");
  const retry = el("os-retry"), cancel = el("os-cancel"), browse = el("os-browse");
  const write = el("os-write"), acknowledge = el("os-ack-target");
  const acknowledgeUnverified = el("os-ack-unverified");
  const status = el("os-status");
  const { display, driveUnknown } = CCFirmwareDisplay;
  let submitted = false;
  let images = [], details = [], drives = [];
  let phase = "idle", workId = "", timer;
  let confirmation = "", eraseQuestion = "", verification = "";

  function option(select, value, label, disabled = false) {
    const item = document.createElement("option");
    item.value = value;
    item.textContent = label;
    item.disabled = disabled;
    select.appendChild(item);
  }

  function diskName(disk) {
    const kind = disk.fixed === true ? "fixed external disk" :
      disk.fixed === false ? "removable" : "removability unknown";
    return [disk.device, disk.name, disk.bus, kind, disk.size && disk.size + " bytes"]
      .filter(Boolean).join(" · ");
  }

  function diskDetails(disk) {
    return diskName(disk) + " · Volumes: " + (disk.labels.join(", ") || "no named volumes");
  }

  function describeImage() {
    const image = images[catalog.value];
    el("os-local").hidden = source.value !== "local";
    if (!image) return;
    el("os-desc").textContent = image.description;
    const pin = details.find(entry => entry.id === image.id);
    const commandId = /^[a-z0-9-]+$/.test(image.id) ? image.id : "OS_ID";
    el("os-cli").textContent = "cyber-controller --flash-os " + commandId +
      (source.value === "resolved" ? "" : " --offline") +
      (source.value === "local" ? ' --os-image "IMAGE_PATH"' : "");
    if (!pin) {
      el("os-checks").textContent = "Scan drives on this computer to see release details.";
      return;
    }
    const pinned = "Pinned release " + pin.version + " (." + image.image_type + "). ";
    if (source.value === "local") {
      el("os-checks").textContent = pinned + "Choose the matching file. " +
        (pin.has_hash ? "Checks the pinned SHA-256. " : "No pinned checksum is available. ") +
        "Offline preparation does not check signatures.";
      return;
    }
    const lookup = source.value === "resolved" ? "Uses the pin if release lookup fails. " :
      "The image still needs a download. ";
    const check = pin.signature === "none" ? "No signature check with a pinned key is available." :
      "OpenPGP can check the " + (pin.signature === "checksums" ? "checksum list" : "image") +
      " if the signature, GPG and expected key are available.";
    el("os-checks").textContent = pinned + lookup + check + " Review the result after download.";
  }

  function controls() {
    const disk = drives[target.value];
    const locked = phase !== "idle";
    catalog.disabled = locked || !images.length;
    target.disabled = locked || !drives.length;
    source.disabled = path.disabled = browse.disabled = rescan.disabled = locked;
    prepare.disabled = locked || !images[catalog.value] || !disk?.selection ||
      (source.value === "local" && !path.value.trim());
    retry.hidden = phase !== "paused";
    cancel.hidden = phase !== "ready";
    el("os-preview").hidden = phase !== "ready";
    el("os-confirmation").hidden = phase !== "ready";
    write.disabled = phase !== "ready" || !acknowledge.checked ||
      (verification === "unverified" && !acknowledgeUnverified.checked);
    el("os-disk").textContent = disk?.selection ? diskDetails(disk) : "";
    el("os-unfinished").hidden = !disk?.previous_write_unfinished;
  }

  function show(next, message) {
    phase = next;
    status.textContent = message;
    controls();
  }

  async function loadCatalog() {
    try {
      images = await getJSON("/api/os/images");
      catalog.textContent = "";
      images.forEach((image, i) => option(catalog, String(i), image.name + " · " + image.category));
      el("os-count").textContent = images.length + " images";
    } catch {
      images = [];
    }
    if (!images.length) {
      catalog.textContent = "";
      option(catalog, "", "Catalog unavailable. Rescan to retry.");
    }
    describeImage();
    controls();
  }

  async function scan() {
    if (phase !== "idle") return;
    drives = [];
    details = [];
    target.textContent = "";
    option(target, "", "Choose a drive");
    display(status);
    show("scanning", "Scanning drives…");
    try {
      const choices = await getJSON("/api/os/choices?details=1");
      details = choices.images;
      drives = choices.drives;
      drives.forEach((disk, i) => {
        const reason = disk.selection ? "" : " · " + (disk.unavailable_reason || "unavailable");
        option(target, String(i), diskName(disk) + reason, !disk.selection);
      });
      show("idle", drives.some(disk => disk.selection) ? "" :
        "No eligible drives found. Connect a drive and rescan.");
    } catch {
      show("idle", "Scan unavailable. Open the workspace on this computer and rescan.");
    }
    describeImage();
  }

  function preview(image) {
    const origin = image.source === "local" ? "local file" :
      image.source === "pinned" ? "pinned download" : "resolved download";
    el("os-release").textContent = [image.os, image.version, origin].join(" · ");
    el("os-file").textContent = image.image + " · " + image.size + " bytes";
    el("os-digest").textContent = image.digest;
    el("os-destination").textContent = diskDetails(image.disk);
    const result = el("os-result");
    verification = image.verification;
    confirmation = image.confirmation;
    eraseQuestion = image.erase_question;
    el("os-erase-question").textContent = eraseQuestion;
    el("os-unverified-warning").hidden = verification !== "unverified";
    el("os-unverified-label").hidden = verification !== "unverified";
    result.classList.toggle("field-warn", image.verification !== "signature");
    result.textContent = image.verification === "signature" ?
      "OpenPGP signature verified with the expected key." :
      image.verification === "sha256" ?
        "SHA-256 matched. This checks integrity only. The signature was not verified." :
        "Unverified. Neither a signature nor a checksum was confirmed.";
    show("ready", "Ready for review. No write has started. The preview expires 15 minutes after preparation.");
  }

  function finish(message) {
    clearTimeout(timer);
    workId = "";
    submitted = false;
    confirmation = eraseQuestion = "";
    verification = "";
    acknowledge.checked = false;
    acknowledgeUnverified.checked = false;
    drives = [];
    target.textContent = "";
    option(target, "", "Rescan to choose a drive");
    show("idle", message);
  }

  async function checkStatus() {
    clearTimeout(timer);
    if (phase !== "checking") show("checking", "Checking preparation status…");
    const requested = workId;
    let job;
    try {
      job = await getJSON("/api/os/work/status?work_id=" + encodeURIComponent(workId));
    } catch (code) {
      if (requested !== workId) return;
      if (submitted) show("paused", driveUnknown);
      else if (code === 404) finish("Preparation no longer available. Rescan to start again.");
      else show("paused", "Status unavailable. Check again before starting another preparation.");
      return;
    }
    if (requested !== workId) return;
    if (job?.work_id !== requested) {
      show("paused", submitted ? driveUnknown : "Status unavailable. Check again before starting another preparation.");
      return;
    }
    if (job.terminal === true) {
      const ending = CCFirmwareEnd("os-image", job);
      finish(ending.text);
      display(status, ending, [job.may_be_incomplete && "The drive may be incomplete and must be written again.",
        "Rescan before another write."]);
    } else if (job.phase === "ready") {
      preview(job.preview);
      timer = setTimeout(checkStatus, 15 * 60 * 1000);
    } else {
      const stages = {
        resolve: source.value === "resolved" ? "Looking up release…" : "Reading pinned release…",
        fetch: source.value === "local" ? "Copying local image…" : "Downloading image…",
        check: "Checking image…",
        checking: "Checking image and target again before writing…",
        writing: "Writing image to the reviewed drive. This cannot be cancelled here…",
        "read-back": "Reading back the written image. Keep the drive connected…",
      };
      const message = stages[job.phase] || "Preparing image…";
      if (status.textContent !== message) status.textContent = message;
      timer = setTimeout(checkStatus, 1000);
    }
  }

  prepare.addEventListener("click", async () => {
    if (prepare.disabled) return;
    const body = { image_id: images[catalog.value].id, source: source.value,
      selection: drives[target.value].selection };
    if (source.value === "local") body.local_image = path.value;
    display(status);
    show("starting", "Preparing image…");
    try {
      const job = await postJSON("/api/os/work", body);
      if (typeof job?.work_id !== "string" || !job.work_id.trim()) {
        finish("Preparation did not return a work ID. Rescan the drive.");
        return;
      }
      workId = job.work_id;
    } catch {
      finish("Could not start preparation. Check the image and rescan the drive.");
      return;
    }
    checkStatus();
  });

  cancel.addEventListener("click", async () => {
    if (phase !== "ready") return;
    clearTimeout(timer);
    show("cancelling", "Discarding preview…");
    try {
      await postJSON("/api/os/work/cancel", { work_id: workId });
      finish("Preview discarded. Rescan to choose a drive.");
    } catch {
      show("paused", "Discard could not be confirmed. Check status again.");
    }
  });
  acknowledge.addEventListener("change", controls);
  acknowledgeUnverified.addEventListener("change", controls);
  write.addEventListener("click", async () => {
    if (write.disabled) return;
    clearTimeout(timer);
    submitted = true;
    show("confirming", "Checking image and target again before writing…");
    try {
      const body = {
        work_id: workId, confirmation, erase_question: eraseQuestion,
      };
      if (verification === "unverified" && acknowledgeUnverified.checked) {
        body.ack_unverified = true;
      }
      await postJSON("/api/os/work/confirm", body);
    } catch {
      show("paused", "Write was not confirmed. Check status before trying again.");
      return;
    }
    checkStatus();
  });
  retry.addEventListener("click", () => {
    if (phase === "paused") checkStatus();
  });
  rescan.addEventListener("click", () => {
    if (!images.length) loadCatalog();
    scan();
  });
  browse.addEventListener("click", () => nativePick("os_image", value => {
    if (phase !== "idle" || source.value !== "local") return;
    path.value = value;
    controls();
  }));
  for (const select of [catalog, source]) {
    select.addEventListener("change", () => { describeImage(); controls(); });
  }
  path.addEventListener("input", controls);
  target.addEventListener("change", controls);
  revealNativeControls();
  loadCatalog();
  whenFirstShown(el("subpanel-device-sw"), scan);
};
