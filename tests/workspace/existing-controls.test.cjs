"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync, writeFileSync } = require("node:fs");
const path = require("node:path");
const { fakeDocument, tagged, button } = require("../fake_dom.cjs");
const { withOfflinePage } = require("./headless.cjs");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const { createRouter } = require("../../src/ui/web/workspace/kit/routes.js");
const manifest = require("../../src/ui/web/workspace/pages/operate/existing-controls.json");
const controls = require("../../src/ui/web/workspace/pages/operate/existing-controls.js");

const address = "/work/operate/console?pane=retained-controls";
const device = { id: "a", port: "Demo A", label: "Simulator A", protocol: "bluejammer", connected: true };
const snapshot = {
  documentId: "preview", revision: 1, role: "operator", capabilities: { fixture: true },
  connected: true, devices: [device], currentDevice: device.id, safety: null, jobs: [],
  session: "Offline preview", page: "Console", breadcrumb: "Operate / Console / Retained controls",
};
const stop = "■  STOP  (set Idle)";
const arm = ["Arm Bluetooth", "Arm BLE", "Arm WiFi", "Arm RC/Drone"];
const load = "Load control map…";
const web = "Open control web UI (set Idle to STOP)";
const confirmation = "Confirm arm — illegal outside an authorized RF-shielded lab";
const mapTitle = "Load BlueJammer control map (JSON)";

test("the existing Console pane resolves without a new command or extension", () => {
  const router = createRouter(routes, {
    authorize: (slug, refs) => slug === "console" && refs.pane === "retained-controls",
    available: ["console", manifest.slug],
  });
  const route = router.resolve(address);
  assert.equal(route.fallback, undefined);
  assert.equal(route.href, address);
  assert.deepEqual(manifest, { version: 1, slug: "existing-controls", page: route.slug, commands: [] });
});

test("only the selected simulated device with operator access shows the controls", () => {
  assert.equal(controls.availability(snapshot).device, device);
  for (const change of [
    { currentDevice: "b" }, { devices: [{ ...device, protocol: "other" }] },
    { capabilities: {} }, { role: "viewer" }, { readOnly: true }, { document: { readOnly: true } },
    { connected: false }, { devices: [{ ...device, gate: true }] },
  ]) {
    const state = controls.availability({ ...snapshot, ...change });
    assert.ok(state.reason);
    assert.equal(state.device, undefined);
  }
});

test("both Qt presentations share one set of labels, warnings and preview dialogs", () => {
  const root = fakeDocument().createElement("main");
  const fail = () => assert.fail("Unexpected operation");
  const panel = controls.mount(root, { ...snapshot, invoke: fail, replay: fail, requestStop: fail });
  assert.equal(tagged(root, "h2")[0].textContent, "⚠ BlueJammer-V2 — remote control");
  assert.match(root.textContent, /illegal outside an authorized RF-shielded enclosure/);
  assert.match(root.textContent, /No validated control map loaded — STOP\/arm will guide you; the web UI \/ button \/ power work meanwhile\./);
  assert.equal(tagged(root, "label")[0].textContent,
    "I confirm an authorized, RF-shielded enclosure on hardware I own (enables arming)");
  assert.deepEqual(tagged(root, "button").map(node => node.textContent),
    [stop, ...arm, load, web, "STOP ALL", "Cancel"]);
  const [checkbox] = tagged(root, "input");
  const [dialog] = tagged(root, "dialog");
  assert.equal(checkbox.type, "checkbox");
  assert.equal(checkbox.checked, false);
  for (const name of arm) {
    assert.ok(button(root, name).disabled);
    assert.match(button(root, name).getAttribute("aria-description"), /confirmation/);
  }
  button(root, stop).click();
  assert.match(root.textContent, /No stop was sent/);
  button(root, web).click();
  assert.match(root.textContent, /No link was opened/);
  assert.equal(tagged(root, "a").length, 0);
  checkbox.checked = true;
  checkbox.fire("change");
  for (const name of [...arm, load]) {
    button(root, name).click();
    assert.ok(dialog.open);
    assert.equal(dialog.getAttribute("aria-label"), name === load ? mapTitle : confirmation);
    if (name !== load) assert.ok(dialog.textContent.includes(name + " · TX · illegal-tx"));
    button(dialog, "Cancel").click();
    assert.equal(dialog.open, false);
  }
  panel.destroy();
  assert.equal(root.children.length, 0);
});

test("busy keeps STOP available, stale updates are ignored and selection never carries consent", () => {
  const root = fakeDocument().createElement("main");
  const panel = controls.mount(root, snapshot);
  const [checkbox] = tagged(root, "input");
  const [dialog] = tagged(root, "dialog");
  checkbox.checked = true;
  checkbox.fire("change");
  button(root, arm[0]).click();
  assert.equal(panel.update({ ...snapshot, documentId: "other", revision: 2 }), false);
  assert.ok(dialog.open);
  assert.ok(panel.update({ ...snapshot, revision: 2, devices: [{ ...device, busy: true }] }));
  assert.equal(dialog.open, false);
  assert.equal(panel.update(snapshot), false);
  for (const name of arm) {
    assert.ok(button(root, name).disabled);
    assert.match(button(root, name).getAttribute("aria-description"), /pending/);
  }
  for (const name of [stop, load, web]) assert.equal(button(root, name).disabled, false);
  panel.update({ ...snapshot, revision: 3 });
  for (const name of arm) assert.equal(button(root, name).disabled, false);
  panel.update({ ...snapshot, revision: 4, currentDevice: "b", devices: [{ ...device, id: "b" }] });
  assert.equal(checkbox.checked, false);
  panel.update({ ...snapshot, revision: 5, devices: [] });
  assert.equal(button(root, stop), undefined);
  panel.destroy();
  assert.equal(panel.update({ ...snapshot, revision: 6 }), false);
});

function specimen() {
  const read = file => readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const pane = "pages/operate/existing-controls";
  const styles = ["kit/frame", "kit/tokens", pane];
  const scripts = ["kit/routes", "kit/frame", "kit/tokens", pane];
  const html = read("shell.html")
    .replace(/<link rel="stylesheet".*?>/, () => styles.map(file =>
      "<style>" + read(file + ".css") + "</style>").join(""))
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => scripts.map(file =>
      "<script>" + read(file + ".js") + "</script>").join("") + "</body>");
  return { html, mount() {} };
}

async function bounds(page) {
  const overflow = await page.evaluate(() =>
    Array.from(document.querySelectorAll("html,body,main,.existing-controls,.existing-controls *"))
      .filter(node => node.clientWidth && node.scrollWidth > node.clientWidth)
      .map(node => node.tagName + "." + node.className));
  assert.deepEqual(overflow, []);
}

async function exercise(page, harness, mode) {
  await page.evaluate(async ({ routes, snapshot, mode }) => {
    if (mode === "light") document.body.dataset.theme = "light";
    if (mode === "touch") document.body.dataset.density = "touch";
    WorkspaceFrame.mount(document, { initial: snapshot });
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("operate"), "Operate",
      document.getElementById("device-count"));
    window.stops = 0;
    const router = WorkspaceRoutes.createRouter(routes);
    window.view = await router.mountPage("existing-controls", CCExistingControls,
      document.getElementById("document"), { ...snapshot, requestStop: () => ++window.stops });
  }, { routes, snapshot, mode });
  const pane = page.getByRole("region", { name: "Retained controls" });
  const checkbox = pane.getByRole("checkbox");
  const dialog = pane.getByRole("dialog");
  const press = key => page.keyboard.press(key);
  const focused = async node => assert.ok(await node.evaluate(el =>
    el === document.activeElement && el.matches(":focus-visible") && getComputedStyle(el).outlineStyle !== "none"));
  const buttons = pane.getByRole("button");
  await buttons.first().focus();
  await press("Enter");
  assert.match(await pane.getByRole("status").textContent(), /No stop was sent/);
  await press("Tab");
  await focused(checkbox);
  await bounds(page);
  const png = mode === "dark" ? await page.screenshot() : null;
  await press("Tab");
  await focused(buttons.nth(5));
  await press("Shift+Tab");
  await press("Space");
  for (const [index, name] of [...arm, load].entries()) {
    await press("Tab");
    await focused(buttons.nth(index + 1));
    await press("Enter");
    assert.equal(await dialog.getAttribute("aria-label"), name === load ? mapTitle : confirmation);
    await focused(dialog.getByText("Cancel"));
    await bounds(page);
    await press("Shift+Tab");
    await focused(dialog.getByText("STOP ALL"));
    await press("Tab");
    await press("Escape");
    await focused(buttons.nth(index + 1));
  }
  await press("Tab");
  await press("Enter");
  assert.match(await pane.getByRole("status").textContent(), /No link was opened/);
  assert.equal(await page.evaluate(() => window.stops), 0);
  await press("Shift+Tab");
  await press("Enter");
  await press("Tab");
  await press("Enter");
  assert.equal(await page.evaluate(() => window.stops), 1);
  assert.deepEqual(await harness.evaluate(h => h.calls), []);
  await page.evaluate(() => view.destroy());
  assert.equal(await pane.count(), 0);
  return png;
}

if (process.env.EXISTING_CONTROLS_PROOF || process.env.EXISTING_CONTROLS_HEADLESS) {
  test("offline keyboard order, focus return and overflow in the workspace shell", async t => {
    const { chromium } = require("playwright-core");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    let proof;
    for (const [mode, width, height] of [
      ["dark", 1024, 768], ["light", 1440, 900], ["forced", 640, 768],
      ["zoom", 512, 384], ["touch", 480, 768],
    ]) {
      const options = { viewport: { width, height }, reducedMotion: "reduce",
        forcedColors: mode === "forced" ? "active" : "none", deviceScaleFactor: mode === "zoom" ? 2 : 1 };
      const image = await withOfflinePage(browser, options, specimen(),
        (page, harness) => exercise(page, harness, mode));
      if (image) proof = image;
      t.diagnostic(mode + " passed keyboard and overflow checks");
    }
    if (process.env.EXISTING_CONTROLS_PROOF) {
      writeFileSync(process.env.EXISTING_CONTROLS_PROOF, proof, { flag: "wx" });
    }
  });
}
