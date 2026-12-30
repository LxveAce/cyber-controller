"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const {openWorkspace} = require("./open-workspace.cjs");

const removed = new Set(`
terminal.send window.send window.setup window.backup window.record
host.pick host.pickFolder host.pickSave host.show
health.files health.drive health.decoders health.spectrum
health.receiver health.updates health.os health.hardware
health.home health.dismiss health.recovery inventory.board
startup.accept appearance.preferences equipment.touch drive-inputs.drive
drive-inputs.map mesh.manage notifications.focus notifications.preview
notifications.upload notifications.removeSound broadcast.intent receivers.samples
receivers.check receivers.measure receivers.stop firmware-files.external
firmware-jobs.flash firmware-jobs.copy firmware-jobs.history firmware-jobs.browse
remote.open remote.devices remote.terminal remote.read
remote.stop remote.write remote.erase remote.transmit
remote.lab remote.illegal access.remote library.logs
library.trails library.imports library.files library.previous
library.next updates.suppress updates.quiet context.add
context.copy context.bytes protection.ordinary protection.setup
firmware-files.backup firmware-files.erase firmware-files.restore receivers.reset receivers.apply notifications.quiet notifications.resume
firmware-jobs.find firmware-jobs.pause firmware-jobs.save
firmware-jobs.add firmware-jobs.queue firmware-jobs.clear firmware-jobs.up firmware-jobs.down
access.confirmDanger access.suppress access.container
access.load access.setup access.password access.alone access.drives access.key access.policy
access.make access.copy access.confirm access.drop access.removeCode access.remove access.wipe
access-setup.status access-setup.policy access-setup.password access-setup.drives access-setup.key
access-setup.make access-setup.confirm access-setup.remove access-setup.duress access-setup.clear
access-setup.close
`.trim().split(/\s+/));

const pages = [
  "devices/inventory", "devices/inventory?pane=health", "devices/inventory?pane=terminal",
  "devices/firmware?pane=jobs", "devices/firmware?pane=files", "devices/mesh",
  "devices/protection", "devices/receivers", "devices/remote", "capture/drive?pane=inputs",
  "capture/library", "operate/broadcast", "operate/console", "settings/access",
  "settings/appearance", "settings/notifications", "settings/preferences",
  "settings/preferences?pane=equipment", "settings/updates"
];

test("retired commands have no script references or descriptors", () => {
  const root = path.resolve(__dirname, "../../src/ui/web/workspace");
  assert.equal(removed.size, 108);
  const found = [];
  for (const file of fs.readdirSync(root, {recursive: true})) {
    if (!/\.(?:js|json|py)$/.test(file)) continue;
    const source = fs.readFileSync(path.join(root, file), "utf8");
    // Several live commands share the old broadcast handler name.
    const text = file.endsWith(".json") ? JSON.stringify(JSON.parse(source),
      (key, value) => key === "handler" && value === "broadcast.intent" ? undefined : value) : source;
    for (const [, id] of text.matchAll(/["'`]([\w.-]+)["'`]/g)) {
      if (removed.has(id)) found.push([file, id]);
    }
  }
  assert.deepEqual(found, []);
  const items = require("./declared_items.json").commands;
  assert.equal(items.length, 485);
  assert.deepEqual(items.filter(item => removed.has(item.id)), []);
});

for (const host of ["browser", "webview", "qtwebengine"]) for (const role of ["operator", "viewer"]) {
  test(`workspace pages open for ${role} in ${host}`, async t => {
    const {page, errors, snapshot} = await openWorkspace(t, host, role);
    const failures = [];
    let grey;
    for (const name of host === "qtwebengine" ? ["devices/inventory", "operate/broadcast"] : pages) {
      const response = await page.goto("/work/" + name);
      if (response.status() !== 200 || !await page.locator("#workspace-config").count()) {
        failures.push([name, response.status(), page.url(), errors.splice(0)]);
        continue;
      }
      await page.waitForFunction(() => typeof window.workspace?.invoke === "function" || !document.querySelector("#workspace-config") ||
        document.querySelector("#command-announcement")?.textContent.includes("Workspace unavailable."));
      if (!await page.evaluate(() => typeof window.workspace?.invoke === "function")) {
        failures.push([name, page.url(), errors.splice(0)]);
        continue;
      }
      const boot = await page.locator("#workspace-config").evaluate(node => JSON.parse(node.textContent)[0]);
      // A native window checks for a close request every 500 ms.
      if (host === "browser") await page.waitForLoadState("networkidle");
      else assert.equal(await page.locator(".ws-window").count(), 1);
      assert.deepEqual([boot.host, boot.role], [host, role]);
      assert.equal(boot.route.slug, name.split("/")[1].split("?")[0]);
      if (name === "operate/broadcast") {
        await page.getByRole("menuitem", {name: "Run", exact: true}).click();
        const stop = page.getByRole("menuitem", {name: /^Stop checked devices/});
        assert.equal(await stop.count(), role === "operator" ? 1 : 0);
        if (role === "operator") assert.ok(!Object.hasOwn(snapshot().disabled, "broadcast.stop"));
        await page.keyboard.press("Escape");
      }
      if (role === "operator" && name === "devices/firmware?pane=files") {
        const link = page.getByRole("link", {name: "Back up, restore or erase a board in Jobs"});
        assert.equal(await link.getAttribute("href"), "/work/devices/firmware?pane=jobs");
      }
      if (name === "settings/preferences?pane=equipment") {
        assert.equal(await page.getByRole("link", {name: "Choose theme and row density in Appearance"}).count(), 1);
      }
      if (name === "devices/inventory") {
        grey = Object.values(snapshot().disabled).filter(reason => reason.includes("No installed handler")).length;
        t.diagnostic(`${host} ${role} has ${grey} unbound entries`);
      }
      if (name === "capture/drive?pane=inputs") {
        // The shell may replace the sources view with live panels after mounting it.
        const message = await page.evaluate(({boot, snapshot}) => {
          const root = document.createElement("div");
          snapshot.commands = snapshot.commands.filter(item => item.id !== "drive-inputs.drive");
          const view = CCDriveInputs.mount(root, {...boot, registry: snapshot});
          const message = root.textContent;
          view.destroy();
          return message;
        }, {boot, snapshot: snapshot()});
        assert.match(message, /Open Drive to check recording sources/);
        assert.doesNotMatch(message, /access denied|synthetic fixture/i);
      }
      const text = await page.locator("#document > :not(.work-results)").allInnerTexts();
      const content = text.join(" ").trim();
      if (errors.length || !content || /Access denied|could not open its view|extension failed|synthetic fixture/i.test(content)) {
        failures.push([name, errors.splice(0), content.slice(0, 200)]);
      }
    }
    assert.deepEqual(failures, []);
    assert.equal(grey, role === "operator" ? 21 : 1);
  });
}
