function initSDImages() {
  const root = document.getElementById("sd-images");
  if (!root) return;
  const profile = document.getElementById("sd-profile");
  const image = document.getElementById("sd-image");
  const drive = document.getElementById("sd-drive");
  const review = document.getElementById("sd-review");
  const status = document.getElementById("sd-status");
  const write = document.getElementById("sd-write");
  const cancel = document.getElementById("sd-cancel");
  const findImages = document.getElementById("sd-find-images");
  const findDrives = document.getElementById("sd-find-drives");
  let images = [];
  let drives = [];
  let work = "";
  let socket;
  const { display, driveUnknown, refused } = CCFirmwareDisplay;
  let early = null;
  let permission = "";
  let activeDevice = "";

  function choice(select, title, entries) {
    select.replaceChildren(new Option(title, ""));
    entries.forEach(function (entry) { select.add(new Option(entry.label, entry.value)); });
    select.disabled = !entries.length;
  }
  function selectedImage() { return images.find(item => item.name === image.value); }
  function selectedDrive() { return drives.find(item => item.device === drive.value); }
  function refreshReview() {
    const pickedImage = selectedImage();
    const pickedDrive = selectedDrive();
    write.disabled = !pickedImage || !pickedDrive || !!work || !!early || !!permission;
    review.textContent = pickedImage && pickedDrive ?
      "Image: " + pickedImage.name + ". Drive: " + pickedDrive.device + " (" + pickedDrive.name +
      ", " + pickedDrive.bus + ", " + Math.round(pickedDrive.size / 1000000000) +
      " GB). All data on this drive will be overwritten." :
      "Choose an image and drive to review the write.";
  }
  profile.addEventListener("change", function () {
    images = [];
    choice(image, "Find images first", []);
    refreshReview();
  });
  image.addEventListener("change", refreshReview);
  drive.addEventListener("change", refreshReview);
  findImages.addEventListener("click", async function () {
    if (!profile.value) { status.textContent = "Choose a profile first."; return; }
    findImages.disabled = true;
    images = [];
    choice(image, "Looking up images", []);
    refreshReview();
    try {
      const response = await fetch("/api/sd/images?profile=" + encodeURIComponent(profile.value),
        { credentials: "same-origin" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      images = Array.isArray(result.images) ? result.images : [];
      choice(image, "Choose an image", images.map(item => ({ label: item.name, value: item.name })));
      status.textContent = images.length ? "Choose the image release to review." : "No supported image release found.";
    } catch (error) { status.textContent = String(error.message || error); }
    finally { findImages.disabled = false; }
  });
  findDrives.addEventListener("click", async function () {
    findDrives.disabled = true;
    drives = [];
    permission = "";
    choice(drive, "Looking for drives", []);
    refreshReview();
    try {
      const response = await fetch("/api/sd/drives", { credentials: "same-origin" });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      drives = Array.isArray(result.drives) ? result.drives : [];
      permission = result.permission || "";
      choice(drive, "Choose a drive", drives.map(item => ({
        label: item.device + " — " + item.name + " (" + Math.round(item.size / 1000000000) + " GB)",
        value: item.device
      })));
      status.textContent = permission || (drives.length ? "Choose the drive to review." :
        "No supported removable drive found.");
      refreshReview();
    } catch (error) { status.textContent = String(error.message || error); }
    finally { findDrives.disabled = false; }
  });
  write.addEventListener("click", async function () {
    const pickedImage = selectedImage();
    const pickedDrive = selectedDrive();
    if (!pickedImage || !pickedDrive || work || early) return;
    const danger = profile.selectedOptions[0]?.dataset.danger;
    const warning = danger ? "This profile is labelled " + danger + ". " : "";
    if (!window.confirm("Write " + pickedImage.name + " to " + pickedDrive.device + " (" +
      pickedDrive.name + ")?\n\n" + warning +
      "All data on this drive will be overwritten. Cancellation waits for a safe stop.")) return;
    write.disabled = true;
    display(status);
    let sent = false;
    early = [];
    status.textContent = "Starting image job…";
    if (!socket && window.io) {
      socket = window.io({ auth: { csrf: window.CSRF_TOKEN || "" },
        transports: ["polling"], upgrade: false });
      socket.on("sd_progress", receive);
      socket.on("disconnect", () => {
        if (work || activeDevice) status.textContent = driveUnknown;
      });
    }
    try {
      if (!socket) throw new Error("Live job status is unavailable.");
      if (!socket.connected) await new Promise(function (resolve, reject) {
        const timeout = setTimeout(function () { reject(new Error("Could not connect to job status.")); }, 5000);
        socket.once("connect", function () { clearTimeout(timeout); resolve(); });
        socket.once("connect_error", function () { clearTimeout(timeout); reject(new Error("Could not connect to job status.")); });
      });
      sent = true;
      activeDevice = pickedDrive.device;
      const response = await fetch("/api/sd/write", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
        body: JSON.stringify({ profile: profile.value, image: pickedImage.name, url: pickedImage.url,
          device: pickedDrive.device, confirm: true })
      });
      const result = await response.json();
      if (typeof result?.error === "string" || !response.ok) {
        sent = !refused(result?.error, response.status);
        throw new Error(result?.message || result?.error || "Image request refused.");
      }
      if (result?.device !== activeDevice || typeof result.work !== "string" || !result.work.trim()) {
        throw new Error(driveUnknown);
      }
      work = result.work;
      profile.disabled = image.disabled = drive.disabled = findImages.disabled = findDrives.disabled = true;
      cancel.hidden = false;
      status.textContent = socket.connected ? "Image job started. Waiting for progress…" : driveUnknown;
      const buffered = early;
      early = null;
      buffered.forEach(receive);
    } catch (error) {
      early = null;
      activeDevice = "";
      status.textContent = sent ? driveUnknown : String(error.message || error);
      refreshReview();
    }
  });
  cancel.addEventListener("click", async function () {
    if (!work) return;
    const requested = work;
    cancel.disabled = true;
    try {
      const response = await fetch("/api/cancel", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
        body: JSON.stringify({ port: activeDevice, work: work })
      });
      const result = await response.json();
      if (work !== requested) return;
      status.textContent = result.message || (response.ok ? "Safe stop requested. Wait for the result." : result.error);
    } catch (error) {
      if (work === requested) status.textContent = String(error.message || error);
    } finally {
      if (work === requested) cancel.disabled = false;
    }
  });
  function receive(event) {
    if (!activeDevice || event.device !== activeDevice) return;
    if (early) { early.push(event); return; }
    if (!work || event.work !== work) return;
    if (event.done !== true) {
      status.textContent = event.message || event.phase || "Working…";
      return;
    }
    display(status, CCFirmwareEnd("sd-image", event));
    cancel.disabled = false;
    work = "";
    activeDevice = "";
    cancel.hidden = true;
    profile.disabled = findImages.disabled = findDrives.disabled = false;
    image.disabled = !images.length;
    drive.disabled = !drives.length;
    refreshReview();
  }
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initSDImages, { once: true });
else initSDImages();
