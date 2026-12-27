"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const notifications = require("../../src/ui/web/workspace/pages/settings/notifications.js");
const manifest = require("../../src/ui/web/workspace/pages/settings/notifications.json");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const { createRouter } = require("../../src/ui/web/workspace/kit/routes.js");

const kinds = ["New device", "Connection lost", "Low battery", "Drive started", "Drive ended",
  "Storage warning", "Signal change", "Nearby sensor", "New recording", "Session update"]
  .map((label, i) => ({ key: "sample" + i, label, default: i < 4 }));
const prefs = { enabled: true, placement: "bottom", tones: true, volume: "medium",
  recon_display_min: "low", recon_alert_min: "medium", categories: [], mute: ["sample1"],
  sounds: { sample0: "my:Bell", sample3: "chirp" } };
const sample = { prefs, kinds, manifest, routes };

test("Settings and the Preferences subtab resolve to the same registered page", () => {
  const router = createRouter(routes);
  assert.equal(router.resolve("/reform#alerts-prefs").href, "/work/settings/notifications");
  const registry = notifications.createRegistry(manifest);
  for (const command of registry.commands) {
    const { id, dangerClass, confirmation } = command;
    assert.equal(command.handler, id);
    for (const host of ["browser", "webview", "qtwebengine"]) {
      const here = { host, context: "document", role: "operator" };
      assert.equal(registry.reason(id, here), null);
      assert.ok(registry.reason(id, { ...here, role: "viewer" }));
      assert.ok(registry.reason(id, { ...here, host: "unknown" }));
    }
    assert.equal(confirmation, dangerClass.includes("READ") ? "none" : "required");
    if (/remove|replace/.test(id)) assert.ok(dangerClass.includes("ERASES"));
  }
  assert.throws(() => notifications.createRegistry({ ...manifest, slug: "other" }));
});

test("alerts reject incomplete snapshots, unknown categories and invalid sound state", () => {
  assert.ok(notifications.validPreferences(sample));
  for (const patch of [{ tones: 1 }, { mute: ["missing"] }, { categories: null }, { sounds: [] },
    { volume: "loud" }, { placement: "center" }, { recon_display_min: null }]) {
    assert.equal(notifications.validPreferences({ kinds, prefs: { ...prefs, ...patch } }), false);
  }
  assert.equal(notifications.validLists({ watch: [], skip: ["A", "A"] }), false);
  assert.equal(notifications.validLists({ watch: [] }), false);
});

test("only the oldest silenced entry is proposed for replacement at capacity", () => {
  const entries = Array.from({ length: 32 }, (_, i) => "entry " + i);
  const result = notifications.addEntry("skip", entries, "  newest  ");
  assert.deepEqual(result.values, ["newest", ...entries.slice(0, 31)]);
  assert.equal(result.oldest, "entry 31");
  assert.equal(entries.length, 32);
  assert.throws(() => notifications.addEntry("watch", entries.slice(0, 8), "extra"), /eight/);
  assert.throws(() => notifications.addEntry("skip", entries, "Entry 2"), /listed/);
  for (const input of [" ", "a".repeat(33), "a\nb"]) {
    assert.throws(() => notifications.addEntry("watch", [], input), /printable/);
  }
});

function shell() {
  const read = file => fs.readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const page = "pages/settings/notifications";
  const styles = ["kit/frame", "kit/tokens", page];
  const scripts = ["kit/routes", "kit/frame", "kit/registry", page];
  const html = read("shell.html")
    .replace(/{% if standalone %}.*?{% endif %}/, "")
    .replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace("</body>", () => styles.map(name => "<style>" + read(name + ".css") + "</style>").join("") +
      scripts.map(name => "<script>" + read(name + ".js") + "</script>").join("") +
      "<script>window.sample = " + JSON.stringify(sample) + "</script></body>");
  return { html, fixtures: {}, async mount() {
    const initial = { documentId: "notices", revision: 1, page: "Notifications",
      breadcrumb: "Settings / Notifications", session: "Sample session", connected: false };
    const frame = WorkspaceFrame.mount(document, { initial });
    document.querySelector(".stage").textContent = "Settings";
    const db = window.db = { prefs: sample.prefs, lists: { watch: ["Field-*"], skip: ["Lobby"] },
      clips: ["Bell"], state: { available: true, quiet: false, quiet_seconds: 0 } };
    window.calls = [];
    window.previews = [];
    window.options = { ...initial, registry: CCNotifications.createRegistry(sample.manifest),
      host: "webview", role: "operator", csrf: "example", stopAll: frame.requestStop,
      banner: { preview: (...args) => previews.push(args) },
      async fetch(url, init) {
        if (!url.startsWith("/api/alerts/")) throw Error("Unexpected request");
        const route = url.slice("/api/alerts/".length);
        const upload = init.body instanceof File;
        const data = upload ? init.body.size : init.body && JSON.parse(init.body);
        calls.push({ route, method: init.method, headers: init.headers, data });
        if (window.reply) return reply(route, init);
        if (init.method !== "GET" && init.headers["X-CSRF-Token"] !== "example") return new Response(null, { status: 403 });
        if (route === "prefs") {
          if (!data) return Response.json({ prefs: db.prefs, kinds: sample.kinds });
          db.prefs = data;
          return Response.json({ ok: true });
        }
        if (route === "lists") return Response.json(Object.assign(db.lists, data));
        if (route === "state") return Response.json(db.state);
        if (route === "quiet") {
          Object.assign(db.state, data, { quiet_seconds: data.quiet ? 600 : 0 });
          return Response.json(db.state);
        }
        if (route === "sounds") return Response.json({ rows: db.clips.map(name => ({ name,
          used_by: Object.keys(db.prefs.sounds).filter(k => db.prefs.sounds[k] === "my:" + name) })) });
        if (upload && route.startsWith("sounds?name=")) {
          const name = decodeURIComponent(route.split("=")[1]);
          db.clips.push(name);
          return Response.json({ name }, { status: 201 });
        }
        if (route.startsWith("sounds/") && init.method === "DELETE") {
          const name = decodeURIComponent(route.slice(7));
          db.clips = db.clips.filter(clip => clip !== name);
          db.prefs.sounds = Object.fromEntries(Object.entries(db.prefs.sounds).filter(([, v]) => v !== "my:" + name));
          return Response.json({ ok: true });
        }
        throw Error("Unknown request");
      }
    };
    window.view = await WorkspaceRoutes.createRouter(sample.routes).mountPage("notifications",
      CCNotifications, document.getElementById("document"), options);
    await view.ready;
  } };
}

async function bounds(page) {
  const overflow = await page.evaluate(() => [...document.querySelectorAll(
    "html, main, #document, .notifications, .notifications :not(input,option)")]
    .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
    .map(el => el.className || el.tagName));
  assert.deepEqual(overflow, []);
  const stop = page.locator("dialog[open] .emergency, body:not(:has(dialog[open])) #stop-all");
  assert.ok(await stop.evaluate(node => {
    const box = node.getBoundingClientRect();
    return box.width && box.left >= 0 && box.right <= innerWidth && box.top >= 0 && box.bottom <= innerHeight;
  }));
}

test("offline shell retains notification choices, list reviews and sound assignments", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  await withOfflinePage(browser, { viewport: { width: 1440, height: 900 } }, shell(), async page => {
    const root = page.locator(".notifications");
    const action = name => root.locator('[data-command="notifications.' + name + '"]').first();
    const field = name => root.getByLabel(name, { exact: true });
    const dialog = root.getByRole("dialog");
    const status = root.getByRole("status");
    const press = key => page.keyboard.press(key);
    const focused = locator => locator.evaluate(el => document.activeElement === el && el.matches(":focus-visible"));
    const confirm = async () => {
      assert.equal(await dialog.getByText("Cancel").evaluate(el => document.activeElement === el), true);
      await press("Tab");
      await press("Enter");
      await dialog.waitFor({ state: "hidden" });
      await root.locator("fieldset:enabled").waitFor();
    };
    const update = async patch => page.evaluate(async patch => {
      if (!view.update(patch)) throw Error("Missed revision");
      await view.ready;
    }, { documentId: "notices", ...patch });

    assert.equal(await status.textContent(), "Preferences loaded.");
    const tone = field("Sound for New device");
    const watch = field("Name, pattern or address");
    const skip = field("Name or address");
    assert.equal(await tone.inputValue(), "my:Bell");
    assert.equal(await root.getByText("Used by New device").count(), 1);
    assert.equal(await field("Mute Connection lost").isChecked(), true);
    await action("load").focus();
    await press("Tab");
    assert.ok(await focused(field("Drive alerts")));
    assert.ok(await field("Drive alerts").evaluate(el => parseFloat(getComputedStyle(el).outlineOffset) > 0));
    await bounds(page);
    await page.screenshot({ path: process.env.NOTIFICATIONS_PROOF });
    await field("Placement").selectOption("top");
    await field("Volume").selectOption("kinda");
    await field("Display").selectOption("medium");
    await field("Alert").selectOption("high");
    await field("Low battery").uncheck();
    await field("Mute New device").check();
    await tone.selectOption("ping");
    await root.getByRole("button", { name: "Preview New device" }).click();
    await root.getByRole("button", { name: "Preview Bell" }).click();
    assert.deepEqual(await page.evaluate(() => previews), [["ping", "kinda"], ["my:Bell", "kinda"]]);

    await action("save").focus();
    await press("Enter");
    await dialog.waitFor();
    await bounds(page);
    await press("Escape");
    await dialog.waitFor({ state: "hidden" });
    assert.ok(await focused(action("save")));
    assert.equal(await page.evaluate(() => calls.some(c => c.method !== "GET")), false);
    await press("a");
    assert.ok(await focused(watch));
    await watch.fill("Sample?");
    await press("Enter");
    await confirm();
    assert.deepEqual(await page.evaluate(() => db.lists.watch), ["Sample?", "Field-*"]);
    assert.equal(await tone.inputValue(), "ping");
    await action("remove").focus();
    await press("d");
    assert.match(await dialog.textContent(), /Remove this entry from the list/);
    await confirm();
    assert.deepEqual(await page.evaluate(() => db.lists.watch), ["Field-*"]);

    await action("save").click();
    await confirm();
    assert.deepEqual(await page.evaluate(() => db.prefs), { ...prefs, placement: "top", volume: "kinda",
      recon_display_min: "medium", recon_alert_min: "high", categories: ["sample0", "sample1", "sample3"],
      mute: ["sample0", "sample1"], sounds: { sample0: "ping", sample3: "chirp" } });
    await action("quiet").click();
    await confirm();
    await action("load").click();
    assert.equal(await tone.inputValue(), "ping");
    assert.ok(await field("Mute New device").isChecked());
    await action("preview").click();
    assert.match(await status.textContent(), /Resume/);
    assert.equal(await page.evaluate(() => previews.length), 2);
    await action("resume").click();
    await confirm();
    assert.equal(await page.evaluate(() => db.state.quiet), false);

    const wav = field("WAV clip");
    await wav.setInputFiles({ name: "Note.txt", mimeType: "text/plain", buffer: Buffer.from("sample") });
    await action("upload").click();
    assert.match(await status.textContent(), /WAV/);
    await wav.setInputFiles({ name: "Soft bell.wav", mimeType: "audio/wav", buffer: Buffer.from("sample") });
    await action("upload").click();
    await confirm();
    const upload = await page.evaluate(() => calls.find(c => c.route === "sounds?name=Soft%20bell"));
    assert.equal(upload.headers["Content-Type"], "audio/wav");
    assert.equal(upload.data, 6);
    await tone.selectOption("my:Soft bell");
    await action("save").click();
    await confirm();
    await action("load").click();
    assert.equal(await tone.inputValue(), "my:Soft bell");
    await root.getByRole("button", { name: /Remove sound Soft bell/ }).click();
    assert.match(await dialog.textContent(), /restore its assignments to defaults/);
    await confirm();
    assert.equal(await tone.inputValue(), "");
    assert.equal(await page.evaluate(() => db.prefs.sounds.sample0), undefined);

    await page.evaluate(() => {
      db.lists.skip = Array.from({ length: 32 }, (_, i) => "Sample " + i);
      db.lists.watch = ["<b>Sample</b>"];
    });
    await action("load").click();
    assert.equal(await root.locator("b").count(), 0);
    await skip.fill("New entry");
    await press("Enter");
    assert.match(await dialog.textContent(), /Replace the oldest silenced entry\?[\s\S]*Sample 31/);
    await page.evaluate(() => { db.lists.skip[31] = "Changed"; });
    await confirm();
    assert.match(await status.textContent(), /changed/);
    await action("load").click();
    await skip.fill("New entry");
    await action("replace").click();
    await confirm();
    assert.equal(await page.evaluate(() => db.lists.skip[0]), "New entry");
    assert.equal(await page.evaluate(() => db.lists.skip.length), 32);

    await page.emulateMedia({ reducedMotion: "reduce" });
    await root.evaluate(node => { node.dataset.theme = "light"; node.dataset.density = "touch"; });
    await page.evaluate(() => { document.body.dataset.theme = "light"; });
    for (const width of [1024, 720, 480]) {
      await page.setViewportSize({ width, height: 768 });
      await bounds(page);
    }
    await page.setViewportSize({ width: 720, height: 900 });
    await page.emulateMedia({ forcedColors: "active" });
    await page.evaluate(() => { document.querySelector("main").style.zoom = "200%"; });
    await bounds(page);
    await action("save").click();
    await dialog.waitFor();
    await bounds(page);
    await press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await page.evaluate(() => { document.querySelector("main").style.zoom = ""; });
    await page.setViewportSize({ width: 1440, height: 900 });

    await field("Sounds").uncheck();
    await field("Drive alerts").uncheck();
    await action("save").click();
    await confirm();
    await action("load").click();
    assert.equal(await field("Sounds").isChecked(), false);
    assert.equal(await field("Drive alerts").isChecked(), false);
    await action("save").click();
    await dialog.waitFor();
    const requests = await page.evaluate(() => calls.length);
    await press("Control+Shift+F12");
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await page.evaluate(() => calls.length), requests);
    for (const confirmed of [false, true]) {
      if (confirmed) {
        await action("save").click();
        await dialog.waitFor();
      }
      await page.evaluate(() => {
        calls.length = 0;
        window.complete = null;
        window.reply = () => new Promise(resolve => { window.complete = resolve; });
      });
      if (confirmed) await dialog.getByRole("button", { name: /^Save/ }).click();
      else await action("save").click();
      await page.waitForFunction(() => window.complete);
      await press("Control+Shift+F12");
      await page.evaluate(() => {
        window.reply = null;
        complete(Response.json({ prefs: db.prefs, kinds: sample.kinds }));
      });
      await root.getByText("Cancelled. Nothing was saved. Save again to review.").waitFor();
      await root.locator("fieldset:enabled").waitFor();
      assert.equal(await dialog.count(), 0);
      assert.deepEqual(await page.evaluate(() => calls.map(call => call.method)), ["GET"]);
    }
    await action("save").click();
    await update({ revision: 2, role: "viewer" });
    assert.equal(await dialog.count(), 0);
    assert.equal(await watch.count(), 0);
    assert.match(await status.textContent(), /unavailable/);
    await page.evaluate(() => { window.reply = () => new Response(null, { status: 403 }); });
    await update({ revision: 3, role: "operator" });
    assert.match(await status.textContent(), /denied/);
    await page.evaluate(() => {
      window.reply = () => new Promise(resolve => { window.complete = resolve; });
      view.update({ documentId: "notices", revision: 4 });
    });
    await update({ revision: 5, role: "viewer" });
    await page.evaluate(() => complete(Response.json({ available: true })));
    assert.equal(await watch.count(), 0);
    assert.equal(await page.evaluate(() => view.update({ documentId: "notices", revision: 4 })), false);
    await page.evaluate(() => view.destroy());
    assert.equal(await root.count(), 0);
  });
});
