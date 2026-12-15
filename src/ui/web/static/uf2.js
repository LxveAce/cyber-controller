window.CCUF2 = {
  takeDrive: function () {
    const select = document.getElementById("uf2-drive");
    const drive = select?.value || "";
    if (select) select.value = "";
    return drive;
  }
};

function initUF2Drives() {
  const button = document.getElementById("uf2-refresh");
  const select = document.getElementById("uf2-drive");
  const message = document.getElementById("uf2-message");
  if (!button || !select || !message) return;

  button.addEventListener("click", async function () {
    button.disabled = true;
    select.disabled = true;
    select.replaceChildren(new Option("Find drives first", ""));
    message.textContent = "Looking for identified UF2 drives…";
    try {
      const response = await fetch("/api/uf2/drives", { credentials: "same-origin" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Could not list UF2 drives.");
      const drives = Array.isArray(data.drives) ? data.drives : [];
      select.replaceChildren(new Option("Choose a UF2 drive", ""));
      drives.forEach(function (drive) {
        if (typeof drive.drive === "string" && typeof drive.label === "string") {
          select.add(new Option(drive.label, drive.drive));
        }
      });
      select.disabled = select.options.length === 1;
      message.textContent = select.disabled ? "No identified UF2 drive found." :
        "Choose the drive that belongs to the board you intend to flash.";
    } catch (error) {
      message.textContent = String(error.message || error);
    } finally {
      button.disabled = false;
    }
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initUF2Drives, { once: true });
} else {
  initUF2Drives();
}
