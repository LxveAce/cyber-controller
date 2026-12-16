"use strict";

WorkspaceRoutes.registerExtension("packets", "wire-recording", (root, context) => {
  const id = "packets.liveOpen";
  const key = "workspace.localRecording";
  let active = true;
  let selection;
  try {
    selection = JSON.parse(sessionStorage.getItem(key));
    sessionStorage.removeItem(key);
  } catch {
    selection = null;
  }
  async function open() {
    root.textContent = "Opening the saved recording…";
    context.requests[id] = selection;
    const result = await context.invoke(id, selection);
    if (!active) return;
    if (result?.fileRef && result.frames) {
      location.replace("/work/analyze/packets?file=" + encodeURIComponent(result.fileRef));
    } else {
      root.textContent = result?.error || "Return to Capture and choose a saved recording.";
    }
  }
  if (selection && !context.route?.refs?.file && context.context === "packets") {
    void open();
  } else {
    root.parentElement.hidden = true;
  }
  function release() {
    active = false;
    delete context.requests[id];
  }
  return {update: release, unmount: release};
});
