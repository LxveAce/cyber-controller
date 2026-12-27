"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {workspace} = require("./served.cjs");

test("withdrawing a waiting stop needs confirmation and updates the receipt", async t => {
  const page = await workspace(t, "held");
  await page.route("**/api/broadcast/intent", route => {
    assert.equal(route.request().postDataJSON().verb, "stop_all");
    return route.continue();
  });
  const replies = [];
  page.on("response", response => {
    if (response.url().endsWith("/api/work/invoke") && response.request().postDataJSON().id === "withdraw") {
      replies.push(response.status());
    }
  });
  await page.goto("/work/devices/inventory");
  await page.locator("#stop-all").click();
  const owed = page.locator("#owed [data-owed]");
  await owed.waitFor();
  const id = await owed.getAttribute("data-owed");
  assert.ok(await owed.isEnabled());
  await owed.click();
  await page.locator("#withdraw").waitFor();
  assert.match(await page.locator("#evidence").innerText(), /COM7.*may keep transmitting/s);
  assert.equal(await page.evaluate(() => document.activeElement.id), "cancel");
  await page.locator("#cancel").click();
  assert.equal(await owed.getAttribute("data-owed"), id);
  await owed.click();
  await page.locator("#withdraw").click();
  await page.locator("#withdrawal").filter({hasText: "Withdrawn for COM7"}).waitFor();
  assert.equal(await owed.count(), 0);
  assert.match(await page.locator("#presses").innerText(), /COM7.*Withdrawn.*Unconfirmed/s);
  assert.deepEqual(replies, [428, 428, 200]);
});

test("STOP ALL during the command lookup cancels a withdrawal before it asks for confirmation", async t => {
  const page = await workspace(t, "held");
  await page.route("**/api/broadcast/intent", route => route.continue());
  await page.goto("/work/devices/inventory");
  const stop = page.locator("#stop-all");
  await stop.click();
  const owed = page.locator("#owed [data-owed]");
  await owed.waitFor();
  let release, asked;
  const hold = new Promise(resolve => { release = resolve; });
  const reading = new Promise(resolve => { asked = resolve; });
  await page.route("**/api/work/commands", async route => {
    if (route.request().headers()["x-workspace-owed"]) {
      const response = await route.fetch();
      asked();
      await hold;
      return route.fulfill({response});
    }
    return route.continue();
  });
  await owed.first().click();
  await reading;
  await stop.click();
  release();
  await page.waitForFunction(() => document.querySelector("#withdraw").closest("dialog").open ||
    !document.querySelector("#withdrawal").textContent.includes("pending"));
  assert.equal(await page.locator("#withdraw").isVisible(), false);
  assert.match(await page.locator("#withdrawal").textContent(), /Withdrawal cancelled/i);
});

test("toolbar Save on Appearance submits the theme and density", async t => {
  const page = await workspace(t);
  await page.goto("/work/settings/appearance");
  await page.getByText(/Workspace revision 0/).first().waitFor();
  await page.getByLabel("Theme", {exact: true}).selectOption("light");
  await page.getByLabel("Density", {exact: true}).selectOption("compact");
  await page.locator('#tools [data-verb="save"]').click();
  const dialog = page.getByRole("dialog");
  assert.match(await dialog.innerText(), /Save appearance/i);
  await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
  await page.getByText(/Workspace revision 1/).first().waitFor();
  const result = JSON.parse(await page.locator(".work-results pre").textContent());
  assert.equal(result.theme, "light");
  assert.equal(result.density, "compact");
  assert.deepEqual(result.layouts, {});
});

test("empty send entries point to the controls that supply their inputs", async t => {
  const page = await workspace(t);
  const posted = [];
  page.on("request", request => {
    if (request.url().endsWith("/api/work/invoke")) posted.push(request.postDataJSON().id);
  });
  for (const [path, entry, id, hint] of [
    ["operate/broadcast", ["Operate", "Broadcast"], "broadcast.transmit", /Plan.*Broadcast/],
    ["operate/console", ["Operate", "Console"], "console.send", /board.*Console/],
    ["devices/inventory?pane=terminal", ["Terminal"], "terminal.line", /board.*Terminal/]
  ]) {
    await page.goto("/work/" + path);
    await page.locator(".palette-trigger").click();
    await page.locator(".ws-palette input").fill(id);
    const choice = page.locator(".palette-option[aria-selected=true]");
    assert.match(await choice.innerText(), hint);
    assert.ok(await choice.isDisabled());
    await page.keyboard.press("Escape");
    await page.keyboard.press("F10");
    for (const label of ["Tools", ...entry]) {
      await page.getByRole("menuitem", {name: label, exact: true}).focus();
      await page.keyboard.press("Enter");
    }
    const send = page.getByRole("menuitem", {name: id === "broadcast.transmit"
      ? /^Send intent TX/ : /^Send line · READ/}).first();
    assert.match(await send.getAttribute("aria-description") || "", hint);
    assert.ok(await send.isDisabled());
    assert.ok(!posted.includes(id));
  }
});

test("Broadcast points to the individual receipts after a send result", async t => {
  const page = await workspace(t);
  await page.goto("/work/operate/broadcast");
  await page.locator("#document").getByText("Receipts", {exact: true}).first().waitFor();
  await page.locator("#document").evaluate(root => {
    root.dispatchEvent(new CustomEvent("result", {detail: {
      results: [{port: "COM7", status: "sent", written: 1, of: 1}],
      skipped_boards: [{port: "COM8", reason: "Unavailable"}]
    }}));
  });
  const summary = page.locator("#document [role=status]").filter({hasText: "Last send"});
  assert.match(await summary.innerText(), /2 board receipts.*Check each board/);
  await page.locator("#document tr").filter({hasText: "COM8"}).filter({hasText: "skipped"}).waitFor();
});

test("Hosts gives a next step while a run is active", async t => {
  const page = await workspace(t);
  await page.goto("/work/scan/hosts");
  await page.locator(".hosts-run-status").waitFor({state: "attached"});
  const states = await page.locator("#document").evaluate(root => {
    const receipt = (state, started) => {
      root.dispatchEvent(new CustomEvent("result", {detail: {kind: "netscan", runId: "example", state, started}}));
      return root.querySelector(".hosts-run-status").textContent;
    };
    return [receipt("running", true), receipt("stopping", false)];
  });
  assert.match(states[0], /running.*Stop.*partial results/);
  assert.doesNotMatch(states[1], /partial results/);
});

test("STOP ALL keeps the scan request visible when board delivery is unavailable", async t => {
  const page = await workspace(t);
  await page.route("**/api/broadcast/intent", route => {
    assert.equal(route.request().postDataJSON().verb, "stop_all");
    return route.fulfill({status: 503, json: {
      error: "The device layer is not running in this window.", scans_stopped: ["run-1"]
    }});
  });
  await page.goto("/work/devices/inventory");
  await page.locator("#stop-all").click();
  const status = page.locator("#stop-status");
  await status.filter({hasText: "503"}).waitFor();
  for (const receipt of [status, page.locator("#presses")]) {
    const text = await receipt.innerText();
    assert.match(text, /The device layer is not running in this window/);
    assert.match(text, /1 network scan asked to stop/);
    assert.doesNotMatch(text, /confirmed stops|sent in full/);
  }
});

test("recording tables say read only in the rail while Inventory has actions", async t => {
  const page = await workspace(t, "limited");
  await page.goto("/work/settings/help");
  const rail = page.locator("#navigation a");
  await rail.first().waitFor({state: "attached"});
  const paths = await rail.filter({hasText: /read only/}).evaluateAll(nodes => nodes.map(a => a.pathname));
  assert.deepEqual(paths.sort(), ["/work/capture/drive", "/work/capture/library"]);
});

test("Help lists the same disconnected destinations marked in the rail", async t => {
  const page = await workspace(t, "limited");
  await page.goto("/work/settings/help");
  await page.locator("#navigation a").first().waitFor({state: "attached"});
  const marked = page.locator("#navigation a").filter({hasText: /not connected/});
  const paths = await marked.evaluateAll(nodes => nodes.map(a => a.pathname));
  assert.ok(paths.includes("/work/analyze/map"));
  assert.ok(paths.includes("/work/capture/capture-packets"));
  for (const path of ["/work/capture/drive", "/work/analyze/packets", "/work/scan/wifi"]) {
    assert.ok(!paths.includes(path), path);
  }
  const list = page.locator("#document details").filter({hasText: "Pages not connected"});
  await list.locator("summary").click();
  assert.deepEqual(await list.locator("li").allInnerTexts(),
    await marked.evaluateAll(nodes => nodes.map(a =>
      a.closest(".ws-stage").querySelector(".ws-stage-name").textContent + " / " + a.firstChild.textContent)));
  await page.locator('[aria-controls="stage-analyze"]').click();
  await marked.filter({hasText: "Map"}).click();
  await page.waitForURL("**/work/analyze/map");
  await page.locator(".ws-unconnected-notice").waitFor();
});

test("finder opens named pages independently of commands and distinguishes duplicate names", async t => {
  const page = await workspace(t);
  await page.goto("/work/devices/inventory");
  const input = page.locator(".ws-palette input");
  const selected = page.locator(".palette-option[aria-selected=true]");
  for (const [name, path] of [["Missions", "/work/operate/missions"], ["Map", "/work/analyze/map"],
    ["Analyze Packets", "/work/analyze/packets"], ["Capture Packets", "/work/capture/capture-packets"]]) {
    await page.locator(".palette-trigger").click();
    await input.fill(name);
    assert.equal(await selected.count(), 1, name);
    assert.equal(await selected.locator(".palette-name").textContent(), name.split(" ").at(-1));
    assert.match(await selected.innerText(), /Page/);
    await input.press("Enter");
    await page.waitForURL("**" + path);
    await page.locator("#navigation [aria-current=page]").waitFor({state: "attached"});
  }
});

test("live rows and Raw share a resizable view and switch to tabs on small screens", async t => {
  const page = await workspace(t);
  await page.setViewportSize({width: 1440, height: 960});
  await page.goto("/work/devices/inventory");
  await page.locator(".ws-filter-bar input").fill("connected == true");
  await page.locator(".ws-filter-bar").getByText("Apply", {exact: true}).click();
  await page.locator(".ws-raw-toggle").click();
  const raw = page.locator("#layout-pane-1");
  await raw.waitFor();
  await page.waitForFunction(() => document.querySelector("#layout-pane-1").textContent.includes("connected"));
  const split = page.getByRole("separator", {name: "Raw output width"});
  await split.waitFor({timeout: 2000});
  const width = await split.getAttribute("aria-valuenow");
  await split.press("ArrowRight");
  assert.notEqual(await split.getAttribute("aria-valuenow"), width);
  await page.setViewportSize({width: 420, height: 800});
  await page.getByRole("tab", {name: "Raw output"}).click();
  assert.ok(await raw.isVisible());
  await page.getByRole("tab", {name: "Rows", exact: true}).click();
  assert.ok(await raw.isHidden());
  assert.ok(await page.locator("#layout-pane-0").isVisible());
  await page.locator(".ws-raw-toggle").click();
  await page.locator(".ws-raw-toggle").click();
  await raw.waitFor();
  assert.equal(await page.locator("#layout-tab-1").getAttribute("aria-selected"), "true");
});

test("an operator sees missing support instead of an access warning on disconnected pages", async t => {
  const page = await workspace(t, "limited");
  const messages = {};
  for (const path of ["devices/protection", "scan/aircraft"]) {
    await page.goto("/work/" + path);
    await page.locator("body[data-component=mounted]").waitFor();
    const text = await page.locator("#document").innerText();
    messages[path] = text.split("\n").find(line => /Access denied|not connected|No installed handler/i.test(line));
  }
  for (const [path, message] of Object.entries(messages)) {
    assert.match(message || "", /not connected|No installed handler/i, path + " " + JSON.stringify(messages));
  }
  // These two have nothing but previews here, so the app sends each to the older view its entry names
  // and the workspace never mounts: the loop above would wait for a page that does not come.
  await page.route("**/reform?workspace=legacy", route =>
    route.fulfill({contentType: "text/html", body: "<title>Existing pages</title>"}));
  for (const [path, anchor] of [["scan/targets", "subtab-hunt-targets"], ["operate/survey", "subtab-scanners-plan"]]) {
    await page.goto("/work/" + path);
    await page.waitForURL("**/reform?workspace=legacy#" + anchor);
  }
});

async function loadCapture(page, tail = "00") {
  const header = "d4c3b2a1020004000000000000000000ffff000001000000";
  const frame = "01000000000000000e0000000e00000002000000000102000000000208" + tail;
  await page.getByLabel("Local capture").setInputFiles({
    name: "sample.pcap", mimeType: "application/octet-stream", buffer: Buffer.from(header + frame, "hex")
  });
  await page.getByRole("button", {name: "Open capture", exact: true}).click();
}

async function openCapture(page) {
  await page.goto("/work/analyze/packets");
  await loadCapture(page);
  await page.getByText("Open decoded fields of this capture").click();
  await page.locator(".cc-grid [role=gridcell]").first().waitFor();
}

test("a selected inventory row copies as text and downloads as CSV", async t => {
  const page = await workspace(t);
  await page.goto("/work/devices/inventory");
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {value: {
    async writeText(text) { window.copied = text; }
  }}));
  const grid = page.locator(".work-results .cc-grid");
  await grid.getByText("USB-A", {exact: true}).click();
  const copy = grid.getByRole("button", {name: "Copy", exact: true});
  await copy.click();
  assert.match(await page.evaluate(() => window.copied || ""), /\tUSB-A\tdemo\ttrue$/);
  const [download] = await Promise.all([
    page.waitForEvent("download"), grid.getByRole("button", {name: "Export"}).click()
  ]);
  const csv = await require("node:fs/promises").readFile(await download.path(), "utf8");
  assert.match(csv, /^Device,Port,Firmware,Connected\r\n[^,]+,USB-A,demo,true$/);
  await page.evaluate(() => {
    navigator.clipboard.writeText = async () => { throw new Error("Denied"); };
  });
  await copy.click();
  await page.getByText(/Clipboard unavailable/).waitFor();
});

test("export includes the selected decoded frame", async t => {
  const page = await workspace(t);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await openCapture(page);
  await page.locator(".cc-grid [role=gridcell]").first().click();
  assert.deepEqual(errors, []);
  const [download] = await Promise.all([
    page.waitForEvent("download"), page.getByRole("button", {name: "Export", exact: true}).last().click()
  ]);
  const csv = await require("node:fs/promises").readFile(await download.path(), "utf8");
  assert.match(csv, /\r\n1,[^,]+,14,eth$/);
});

test("missing recordings recover only on a document navigation", async t => {
  const page = await workspace(t);
  await page.goto("/work/capture/drive");
  for (const [path, list] of [
    ["capture/drive?run=missing", "drive"], ["capture/library?run=missing", "library"],
    ["analyze/map?run=missing", "drive"], ["analyze/map?pane=files&run=missing", "drive"],
    ["analyze/map?pane=trails&run=missing", "drive"]
  ]) {
    const url = "/work/" + path;
    assert.equal((await page.request.get(url)).status(), 404);
    assert.equal(await page.evaluate(async u => (await fetch(u)).status, url), 404);
    const reply = await page.goto(url);
    assert.equal(reply.status(), 200);
    await page.getByText("That recording is not here. Choose one from the list.", {exact: true}).waitFor();
    assert.equal(new URL(page.url()).pathname, "/work/capture/" + list);
    assert.equal(new URL(page.url()).search + new URL(page.url()).hash, "");
    await page.locator("#document .cc-grid").waitFor();
  }
});

test("a full capture viewer explains how to reuse an existing view", async t => {
  const page = await workspace(t);
  const path = "/work/analyze/packets";
  for (let i = 0; i < 4; i++) {
    await page.goto(path);
    await loadCapture(page);
    await page.getByLabel("Frame bytes").waitFor();
  }
  const next = await page.context().newPage();
  await next.goto(path);
  await loadCapture(next, "ab");
  const message = next.locator("#document [role=status]").filter({hasText: "viewer is full"});
  assert.match(await message.innerText(), /tab already showing a capture/);
  assert.equal(await next.getByLabel("Frame bytes").count(), 0);
  await loadCapture(page, "ab");
  await page.getByLabel("Frame bytes").filter({hasText: /08 ab$/}).waitFor();
});

test("an expired capture in Files offers a new local selection", async t => {
  const page = await workspace(t);
  await openCapture(page);
  // Keep this tab's link visible while another tab evicts the capture.
  const other = await page.context().newPage();
  for (const name of ["help", "preferences", "notifications"]) {
    await other.goto("/work/settings/" + name);
    await other.locator("#session-tabs").waitFor();
  }
  await page.locator('[data-list="files"]').click();
  const link = page.locator("#file-list a");
  assert.equal(await link.innerText(), "sample.pcap");
  const expired = await link.getAttribute("href");
  assert.equal((await page.request.get(expired)).status(), 404);
  await link.click();
  await page.waitForLoadState();
  assert.equal(new URL(page.url()).search, "");
  await page.getByText(/Choose the local capture again/).waitFor();
  assert.equal(await page.getByLabel("Local capture").isEnabled(), true);
  assert.equal(await page.locator(".cc-grid [role=gridcell]").count(), 0);
});

test("toolbar Start explains the same missing selection as the page", async t => {
  const page = await workspace(t);
  for (const [path, label] of [["devices/inventory", "Start passive capture"],
    ["scan/wifi", "Start survey"], ["scan/ble", "Start survey"]]) {
    await page.goto("/work/" + path);
    const button = page.locator("#document button").filter({hasText: label}).first();
    await button.waitFor();
    const start = page.locator('[data-verb="start"]');
    assert.equal(await button.isDisabled(), true);
    assert.equal(await start.getAttribute("aria-disabled"), "true", path);
    if (path === "scan/ble") {
      await page.locator('#document [data-start-command][title*="disk storage"]').waitFor();
    }
    const [title, toolbarTitle] = await button.evaluate(node =>
      [node.title, document.querySelector('[data-verb="start"]').title]);
    assert.ok(title);
    assert.equal(toolbarTitle, title, path);
  }
});

test("BLE start receipt explains where reports arrive and how to stop", async t => {
  const page = await workspace(t);
  await page.goto("/work/scan/ble");
  await page.locator("#document [data-start-command]").waitFor();
  await page.locator("#document").evaluate(node => {
    node.dispatchEvent(new CustomEvent("result", {
      detail: {kind: "bleStart", port: "COM7", runId: "example"}
    }));
  });
  const receipt = page.locator("#document [role=status]").filter({hasText: "Survey requested"});
  assert.match(await receipt.innerText(), /COM7.*reports here.*Stop survey/);
});

test("Alerts explains unavailable readings without offering Quiet", async t => {
  const page = await workspace(t);
  await page.route("**/api/work/status", route => route.fulfill({json: {
    instance: "offline", revision: 1, at: Date.now() / 1000,
    alerts: {value: null, at: null, good_for: 30, unknown_because: "Alerts unavailable."}
  }}));
  await page.goto("/work/devices/inventory");
  await page.waitForFunction(() => typeof window.workspace?.attempt === "function");
  await page.locator("#warnings").click();
  const alerts = page.locator("#dock-tab-alerts-pane");
  await alerts.getByText("Alerts unavailable.").waitFor();
  assert.equal(await alerts.getByRole("button", {name: "Quiet 10 min"}).count(), 0);
});

test("Raw explains an empty result and identifies the pane it opens", async t => {
  const page = await workspace(t);
  // Map reads its saved recordings as it opens; hold that read so the pane has no reply yet.
  await page.route("**/api/work/invoke", () => {});
  await page.goto("/work/analyze/map");
  const toggle = page.locator(".ws-raw-toggle");
  await toggle.click();
  const raw = page.locator("#" + await toggle.getAttribute("aria-controls"));
  assert.match(await raw.textContent({timeout: 1500}), /No reply yet/);
  assert.ok(await raw.isVisible());
});

test("unavailable commands explain missing handlers before focus", async t => {
  const page = await workspace(t, "limited");
  await page.goto("/work/devices/inventory");
  await page.locator(".palette-trigger").click();
  await page.locator(".ws-palette input").fill("preferences.reset");
  assert.match(await page.locator(".palette-option").first().innerText(), /No installed handler/);
  await page.goto("/work/analyze/map");
  const notice = await page.locator(".ws-unconnected-notice").innerText();
  assert.match(notice, /not connected/);
  assert.doesNotMatch(notice, /in the menus/);
});

test("BLE disk storage requires fresh plaintext consent in Preferences", async t => {
  const page = await workspace(t, "storage");
  const saves = [];
  page.on("response", response => {
    if (response.url().endsWith("/api/work/invoke") &&
        response.request().postDataJSON().id === "preferences.bleSave") saves.push(response.status());
  });
  await page.goto("/work/settings/preferences");
  const mode = page.getByRole("combobox", {name: "History storage", exact: true});
  const ack = page.getByLabel("I understand persistent BLE reports are stored as plaintext.");
  const save = page.getByRole("button", {name: /Save storage choice/});
  await mode.selectOption("persistent");
  assert.equal(await ack.isChecked(), false);
  assert.ok(await save.isDisabled());
  await ack.check();
  await mode.selectOption("memory");
  await mode.selectOption("persistent");
  assert.ok(await save.isDisabled());
  await ack.check();
  await save.click();
  const dialog = page.getByRole("dialog");
  assert.match(await dialog.innerText(), /WRITES[\s\S]*plaintext/);
  await dialog.getByRole("button", {name: "Cancel"}).click();
  await page.waitForFunction(() => !document.querySelector("#ble-ack").checked);
  assert.deepEqual(saves, [428]);
  await ack.check();
  await save.click();
  await dialog.getByRole("button", {name: "Confirm"}).click();
  await page.getByText("Storage choice saved. Restart CC to apply it.", {exact: true}).first().waitFor();
  assert.deepEqual(saves, [428, 428, 200]);
  assert.equal(await ack.isChecked(), false);
  await page.reload();
  await page.waitForFunction(() => document.querySelector("#ble-storage-mode")?.value === "persistent");
  assert.equal(await ack.isChecked(), false);
  assert.ok(await save.isDisabled());
});

test("missing Drive and Preferences support does not suggest signing in again", async t => {
  const page = await workspace(t, "limited");
  for (const path of ["capture/drive", "settings/preferences"]) {
    await page.goto("/work/" + path);
    const panel = page.locator("#document");
    await page.locator("body[data-component=mounted]").waitFor();
    // A described panel can finish after the page component mounts.
    await panel.filter({hasText: /not connected|No installed handler/}).waitFor();
    assert.match(await panel.innerText(), /not connected|No installed handler/, path);
    assert.doesNotMatch(await panel.innerText(), /Access denied|Sign in/i, path);
  }
});
