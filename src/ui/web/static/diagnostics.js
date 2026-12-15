(() => {
  "use strict";

  const preview = document.getElementById("diagnostics-preview");
  if (!preview) return;
  const status = document.getElementById("diagnostics-status");
  const review = document.getElementById("diagnostics-review");
  const text = document.getElementById("diagnostics-text");
  const reviewed = document.getElementById("diagnostics-reviewed");
  const actions = document.getElementById("diagnostics-actions");
  const save = document.getElementById("diagnostics-save");
  const copy = document.getElementById("diagnostics-copy");
  const local = { mode: "same-origin", credentials: "same-origin", redirect: "error", cache: "no-store" };
  let report = null;

  function setBusy(busy) {
    preview.disabled = reviewed.disabled = save.disabled = copy.disabled = busy;
  }

  function clearPreview() {
    report = null;
    text.textContent = "";
    reviewed.checked = false;
    review.hidden = actions.hidden = true;
  }

  reviewed.addEventListener("change", () => {
    actions.hidden = !report || !reviewed.checked;
    status.textContent = "";
  });

  function diagnosticsError(code) {
    if (code === 403) return "Use the app on this computer in local-only mode and reload the page.";
    if (code === 401) return "Sign in again to use diagnostics.";
    if (code === 429) return "Too many requests. Wait a moment and try again.";
    return "Diagnostics are unavailable. Try again.";
  }

  preview.addEventListener("click", async () => {
    if (preview.disabled) return;
    clearPreview();
    setBusy(true);
    status.textContent = "Preparing report…";
    try {
      const response = await fetch("/api/diagnostics", {
        ...local, method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
        body: JSON.stringify({ logs: "none", note: "" }),
      });
      if (!response.ok) {
        status.textContent = diagnosticsError(response.status);
        return;
      }
      if (response.headers.get("Content-Type")?.split(";")[0] !== "application/json") {
        status.textContent = "Expected a diagnostics report. Reload the page and try again.";
        return;
      }
      const data = await response.json();
      if (data.logs !== "none" || typeof data.id !== "string" || !/^[a-f0-9]{32}$/.test(data.id) ||
          typeof data.text !== "string" || !data.text.trim()) {
        status.textContent = "The report could not be verified. Try again.";
        return;
      }
      report = { id: data.id, text: data.text };
      text.textContent = report.text;
      review.hidden = false;
      text.scrollTop = 0;
      status.textContent = "Read the full report before saving or copying it.";
    } catch {
      status.textContent = "Could not preview the report. Try again.";
    } finally {
      setBusy(false);
    }
  });

  copy.addEventListener("click", async () => {
    if (copy.disabled || !report || !reviewed.checked) return;
    setBusy(true);
    status.textContent = "Copying…";
    try {
      await navigator.clipboard.writeText(report.text);
      status.textContent = "Report copied.";
    } catch {
      status.textContent = "Clipboard unavailable. Select the report text and copy it manually.";
    } finally {
      setBusy(false);
    }
  });

  save.addEventListener("click", async () => {
    if (save.disabled || !report || !reviewed.checked) return;
    setBusy(true);
    status.textContent = "Checking download…";
    try {
      const response = await fetch("/api/diagnostics/" + report.id, local);
      if (response.status === 404) {
        clearPreview();
        status.textContent = "This report has expired. Preview and review a new report.";
        return;
      }
      if (!response.ok) {
        status.textContent = diagnosticsError(response.status);
        return;
      }
      const bytes = new Uint8Array(await response.arrayBuffer());
      const expected = new TextEncoder().encode(report.text);
      if (response.headers.get("Content-Type")?.split(";")[0] !== "text/plain" ||
          bytes.length !== expected.length || !bytes.every((byte, i) => byte === expected[i])) {
        status.textContent = "The download did not match the preview. Nothing was saved.";
        return;
      }
      const link = document.createElement("a");
      link.download = "cc-diagnostics.txt";
      link.href = URL.createObjectURL(new Blob([bytes], { type: "text/plain;charset=utf-8" }));
      try {
        link.click();
        status.textContent = "Download requested.";
      } finally {
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      }
    } catch {
      status.textContent = "Could not download the report. Try again or copy it.";
    } finally {
      setBusy(false);
    }
  });
})();
