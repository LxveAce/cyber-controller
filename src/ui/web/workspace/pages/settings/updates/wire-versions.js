WorkspaceRoutes.registerExtension("updates", "wire-versions", (root, initial) => {
  "use strict";

  const id = "updates.status";
  const request = Object.freeze({});
  const life = new AbortController();
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const raw = host.querySelector("#work-raw");
  let context = initial;
  let pending = 0;

  function add(parent, tag, text, style = "") {
    const node = doc.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(root, "div", "", "updates");
  const bar = add(panel, "div", "", "update-bar");
  const button = add(bar, "button", context.registry.commands.find(item => item.id === id).label);
  button.type = "button";
  add(bar, "span", "Saved records as of the last refresh. This read asks nobody.", "ws-secondary");
  const report = add(panel, "div", "", "update-fields");
  report.setAttribute("role", "region");
  report.setAttribute("aria-label", "Local version evidence");
  report.setAttribute("aria-live", "polite");

  function age(timestamp) {
    const seconds = Math.floor((Date.now() - Date.parse(timestamp)) / 1000);
    if (!(seconds >= 0)) return "age unknown";
    for (const [size, name] of [[86400, "day"], [3600, "hour"], [60, "minute"], [1, "second"]]) {
      if (seconds >= size) {
        const count = Math.floor(seconds / size);
        return count + " " + name + (count === 1 ? "" : "s") + " ago";
      }
    }
    return "just now";
  }

  function check(title, result, version) {
    if (!result) {
      add(report, "p", title + " · None saved this session.", "ws-secondary");
      return;
    }
    const status = CCUpdates.checkResult(result, version);
    let message = status.message;
    if (result.status === "ERROR") {
      message = result.reason === "too_large" ? "The release list was too large to read." :
        "Could not read the release list.";
    } else if (status.kind === "newer" && result.refused_by) {
      const missing = result.refused_by === "draft" ? "publication" : "stable release status";
      message = status.tag + " listed. The check could not confirm " + missing + ".";
    }
    add(report, "p", title + " · " + age(result.checked_at) + " · " + message,
      result.ok && !result.refused_by ? "" : "ws-warning");
  }

  function show(data) {
    const {version, installation, install, update, last_reliable: last} = data;
    report.replaceChildren();
    const builds = {source: "Source build", onefile: "Single file", onedir: "Installer build"};
    add(report, "strong", "Running " + version + " · " + (builds[install.build] || "Build type unknown"),
      "ws-data");
    const recorded = installation.recorded;
    const receipt = {
      same: "The installation record matches this build.",
      fresh: "New installation.",
      legacy: "This installation predates version tracking.",
      upgrade: "Upgraded from " + recorded + ".",
      record_failed: installation.warning,
      downgrade: installation.warning,
      unknown: "Unverified installation record. Its contents are withheld."
    };
    add(report, "p", receipt[installation.outcome] || "Installation record unavailable.",
      installation.warning ? "ws-warning" : "ws-secondary");
    check("Last check", update, version);
    if (update && !update.ok) check("Last reliable result", last, version);
    const phase = {
      idle: "No download in progress.",
      downloading: "Downloading and checking " + install.tag + ".",
      staged: install.said,
      failed: "Update failed. Error details withheld.",
      handed_over: "Restart requested. Verify the running build after restart.",
      going_back: "Rollback requested. Verify the running build after restart."
    };
    add(report, "p", phase[install.phase] || "Installation status unknown.",
      install.phase === "failed" ? "ws-warning" : "ws-secondary");
    if (install.not_applied) add(report, "p", install.not_applied, "ws-warning");
    if (install.has_kept_copy) {
      add(report, "p", "Kept copy · " + (install.kept_version || "Version unverified"));
    }
  }

  function clear() {
    if (context.document.result?.installation) raw.textContent = "";
    report.replaceChildren();
  }

  async function read() {
    const ticket = ++pending;
    clear();
    const reason = context.registry.reason(id, context);
    button.disabled = Boolean(reason);
    if (reason) {
      report.textContent = reason;
      return;
    }
    report.textContent = "Reading local records…";
    const data = await context.invoke(id, request);
    if (ticket === pending && !data) report.textContent = "Update status unavailable.";
  }

  host.addEventListener("result", ({detail}) => {
    if (detail?.installation && detail.install) show(detail);
  }, {signal: life.signal});
  button.addEventListener("click", read, {signal: life.signal});

  function update(next) {
    context = next;
    context.requests[id] = request;
    return read();
  }

  update(initial);
  return {
    update,
    unmount() {
      ++pending;
      life.abort();
      if (context.requests[id] === request) delete context.requests[id];
      panel.remove();
    }
  };
});
