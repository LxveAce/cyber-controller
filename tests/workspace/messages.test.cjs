"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync, writeFileSync } = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const { createRouter } = require("../../src/ui/web/workspace/kit/routes.js");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const manifest = require("../../src/ui/web/workspace/pages/operate/messages.json");
const { timeline, delivery, preferenceDraft, parseLine } =
  require("../../src/ui/web/workspace/pages/operate/messages.js");

const catalog = {
  pages: ["messages"], contexts: ["messages"], roles: ["operator", "viewer"],
  handlers: ["messages.chat", "messages.save", "messages.send", "messages.stop"], capabilities: ["fixture"],
};
const snapshot = { version: 1, revision: "preview", commands: manifest.commands, disabled: {} };
const access = { role: "operator", context: "messages", host: "browser", capabilities: { fixture: true } };
const device = { id: "demo", port: "Sim A", connected: true, label: "Simulated receiver" };
const identity = { alias_mt: "Station North", short_mt: "NTH", alias_mc: "North", sending: true };
const permission = { ok: true, danger: "lab-only", frequency_hz: 868100000, used_s: 1.25, allowed_s: 36 };
const incoming = { network: "meshtastic", id: "a", sender: "Hill station", sender_node: "hill",
  text: "The north trail is open.", channel: 0, time_utc: 1710000000, mine: false, state: "heard" };
const meshRow = { port: device.port, id: "1", direction: "in", from_id: "Lake station", from_num: 2,
  to_id: "broadcast", direct: false, packet_id: 88, session_id: "s1", at: 1709999850, channel: 1,
  text: "We’re at the west entrance." };
const fixture = {
  identity, chat: {
    permissions: { meshtastic: permission, meshcore: { ...permission, ok: false, reason: "band" } },
    rows: [incoming, { ...incoming }, { ...incoming, id: "b", sender: "Pine station", sender_node: "pine",
      network: "meshcore", text: "Back at the lodge.", time_utc: 1709999970 },
      { ...incoming, id: "c", text: "Meet at the trailhead at four.", time_utc: 1709999790 }],
    outgoing: [{ ...incoming, mine: true, sender: "Station North", sender_node: "north", id: "d",
      time_utc: 1710000060, text: "Thanks. We’ll take the north trail.", state: "sent" },
      { ...incoming, mine: true, sender: "Station North", sender_node: "north", id: "e",
        time_utc: 1709999880, text: "Is the trail clear?", state: "heard", repeats: 1 }],
    dropped: 0,
  },
  mesh: { port: device.port, messages: [meshRow], kept: 1, dropped: 2 },
  sendResult: { ok: true, state: "queued", time_utc: 1710000120 }, stopResult: { ok: true },
};

test("Chat resolves to Operate and the registry confines every command to previews", () => {
  const router = createRouter(routes);
  assert.equal(router.resolve("/reform#lora-chat").slug, manifest.slug);
  assert.equal(router.resolve("/work/operate/messages").slug, manifest.slug);
  const registry = createRegistry(snapshot, catalog);
  for (const command of registry.commands) {
    assert.equal(registry.reason(command.id, access), null);
    assert.ok(registry.reason(command.id, { ...access, capabilities: {} }));
    assert.equal(!!registry.reason(command.id, { ...access, role: "viewer" }), command.id !== "messages.chat");
  }
  const send = registry.commands.find(item => item.id === "messages.send");
  assert.deepEqual([send.dangerClass, send.qualifiers, send.confirmation], [["TX"], ["lab-only"], "required"]);
  assert.equal(registry.commands.find(item => item.id === "messages.stop").confirmation, "none");
});

test("neither a relay copy nor a host write confirms delivery", () => {
  for (const state of ["queued", "sending", "sent", "heard", "unknown", "uncertain", undefined]) {
    assert.match(delivery(state, true), /Delivery unknown/);
  }
  assert.equal(delivery("failed", true), "Failed");
  assert.doesNotMatch(delivery("heard", false), /Delivery/);
});

test("duplicate counts use network and sender identity, never the body", () => {
  const chat = { rows: [incoming, incoming, { ...incoming, sender_node: "east" },
    { ...incoming, network: "meshcore" }, { ...incoming, id: "" }, { ...incoming, id: "" }], outgoing: [] };
  const list = timeline(chat);
  assert.equal(list.length, 5);
  assert.equal(list[0].duplicates, 1);
  assert.equal(incoming.duplicates, undefined);
});

test("public mesh history stays on its port and keeps unidentified copies and new sessions", () => {
  const messages = [meshRow, { ...meshRow, id: "2" }, { ...meshRow, session_id: "s2" },
    { ...meshRow, packet_id: 0 }, { ...meshRow, packet_id: 0 }, { ...meshRow, port: "other" },
    { ...meshRow, direct: true }, { ...meshRow, direct: undefined }];
  const mesh = { ...fixture.mesh, messages, kept: messages.length };
  const empty = { rows: [], outgoing: [] };
  assert.deepEqual(timeline(empty, mesh, "other"), []);
  const list = timeline(empty, mesh, device.port);
  assert.equal(list.length, 4);
  assert.equal(list[0].duplicates, 1);
  assert.equal(timeline(fixture.chat, mesh, device.port)[0].time_utc, 1710000060);
});

test("blank aliases keep saved names and name limits count UTF-8 bytes", () => {
  assert.deepEqual(preferenceDraft({ ...identity, short_mt: "" }, identity), identity);
  assert.throws(() => preferenceDraft({ ...identity, short_mt: "ééé" }, identity), /4 bytes/);
  assert.throws(() => preferenceDraft({ ...identity, alias_mc: "a:b" }, identity), /colon/);
  assert.throws(() => preferenceDraft({ ...identity, alias_mt: " " }, identity), /printable/);
});

test("a literal request cannot supply consent or a different operation", () => {
  const body = { network: "meshcore", text: "<img>" };
  assert.deepEqual(parseLine(JSON.stringify(body)), body);
  for (const invalid of [{ ...body, confirm: true }, { ...body, network: "other" }, { text: 5 }, null]) {
    assert.equal(parseLine(JSON.stringify(invalid)), null);
  }
  assert.equal(parseLine("{"), null);
});

function specimen() {
  const read = name => readFileSync(path.join(__dirname, "../../src/ui/web/workspace", name), "utf8");
  const styles = ["kit/frame", "kit/tokens", "pages/operate/messages"];
  const scripts = ["kit/routes", "kit/tokens", "kit/frame", "kit/registry", "pages/operate/messages"];
  const html = read("shell.html")
    .replace(/<link rel="stylesheet".*?>/, () => styles.map(file => "<style>" + read(file + ".css") + "</style>").join(""))
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => scripts.map(file => "<script>" + read(file + ".js") + "</script>").join("") + "</body>");
  return { html, fixtures: { routes: {} }, mount() {} };
}

async function bounds(page) {
  const overflow = await page.evaluate(() =>
    [...document.querySelectorAll("html, body, main, .op-messages, .op-messages *")]
      .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth && !el.matches("input, select, textarea"))
      .map(el => el.tagName + "." + el.className));
  assert.deepEqual(overflow, []);
}

async function exercise(page, harness, theme) {
  await page.evaluate(async ({ harness, fixture, device, catalog, snapshot, access, routes, theme }) => {
    document.body.dataset.theme = theme;
    const router = WorkspaceRoutes.createRouter(routes);
    const { slug } = router.resolve("/work/operate/messages");
    window.source = { ...access, fixture, documentId: "example", revision: 1,
      registry: CCCommandRegistry.createRegistry(snapshot, catalog),
      currentDevice: device.id, devices: [device], session: "Offline rehearsal",
      page: "Messages", breadcrumb: "Operate / Messages", connected: true, safety: null,
      copy(value) { window.copied = value; } };
    const shell = WorkspaceFrame.mount(document, { initial: source, fetch: harness.fetch });
    source.requestStop = shell.requestStop;
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("operate"), "Operate",
      document.getElementById("device-count"));
    window.panel = await router.mountPage(slug, CCMessages, document.getElementById("document"), source);
  }, { harness, fixture, device, catalog, snapshot, access, routes, theme });
  const root = page.locator(".op-messages");
  const button = name => root.getByRole("button", { name, exact: true });
  const draft = root.getByRole("textbox", { name: "Public message (160 characters)", exact: true });
  const network = root.getByRole("combobox", { name: "Network", exact: true });
  const send = button("Send · TX · lab-only");
  const dialog = root.getByRole("dialog");
  const key = chord => page.keyboard.press(chord);
  const focused = locator => locator.evaluate(node => document.activeElement === node);
  assert.equal(await page.evaluate(() => navigator.onLine), false);
  assert.match(await root.innerText(), /Duplicate × 1/);
  assert.match(await root.innerText(), /Sent · Delivery unknown/);
  assert.equal(await send.isDisabled(), true);
  await network.focus();
  await key("Tab");
  assert.ok(await focused(draft));
  await draft.fill("See you at the trailhead.");
  await key("Tab");
  assert.ok(await focused(send));
  assert.equal(await send.evaluate(el => el.matches(":focus-visible") && getComputedStyle(el).outlineStyle !== "none"), true);
  await bounds(page);
  const png = theme === "dark" ? await page.screenshot() : null;
  await key("Enter");
  assert.ok(await focused(button("Cancel")));
  assert.match(await dialog.innerText(), /Confirm public message/);
  assert.match(await dialog.innerText(), /See you at the trailhead/);
  await bounds(page);
  await key("Shift+Tab");
  assert.ok(await focused(dialog.getByRole("button", { name: "STOP ALL" })));
  await key("Escape");
  await dialog.waitFor({ state: "hidden" });
  assert.ok(await focused(send));
  assert.equal(await draft.inputValue(), "See you at the trailhead.");
  await network.selectOption("meshcore");
  assert.ok(await send.isDisabled());
  assert.match(await root.innerText(), /receive only/);
  await network.selectOption("meshtastic");
  await draft.fill("<img src=x>");
  await key("Control+Enter");
  assert.equal(await dialog.locator("img").count(), 0);
  await key("Tab");
  assert.ok(await focused(button("Send publicly · TX")));
  await key("Enter");
  assert.equal(await draft.inputValue(), "");
  assert.equal(await root.locator("img").count(), 0);
  assert.match(await root.locator("li").first().innerText(), /Queued · Delivery unknown/);
  await root.getByLabel("History").selectOption({ index: 1 });
  assert.equal(await draft.inputValue(), "<img src=x>");
  await button("Copy").click();
  assert.equal(JSON.parse(await page.evaluate(() => window.copied)).text, "<img src=x>");
  await button("Run · TX").click();
  await key("Shift+F5");
  assert.equal(await dialog.count(), 0);
  assert.match(await root.innerText(), /Stop requested.*may finish/);
  await root.getByLabel("Short name").fill("");
  await root.getByLabel(/Enable public sending/).uncheck();
  await button("Save preferences · WRITES").click();
  assert.ok(await focused(button("Cancel")));
  await dialog.getByRole("button", { name: "Save preferences · WRITES" }).click();
  assert.equal(await root.getByLabel("Short name").inputValue(), identity.short_mt);
  assert.ok(await send.isDisabled());
  await page.evaluate(() => panel.update({ ...source, revision: 2 }));
  await send.click();
  await page.evaluate(() => panel.update({ ...source, revision: 3, connected: false, fixture: null }));
  assert.equal(await dialog.count(), 0);
  assert.ok(await send.isDisabled());
  assert.match(await root.innerText(), /Offline/);
  assert.match(await root.innerText(), /Duplicate/);
  assert.equal(await page.evaluate(() => panel.update(source)), false);
  assert.ok(await send.isDisabled());
  await page.evaluate(() => panel.update({ ...source, revision: 4, role: "viewer" }));
  assert.ok(await send.isDisabled());
  assert.ok(await button("Stop sending · STOP").isDisabled());
  await page.evaluate(() => panel.update({ ...source, revision: 5, capabilities: {} }));
  assert.doesNotMatch(await root.innerText(), /Hill station/);
  assert.equal(await root.getByLabel("Short name").inputValue(), "");
  await page.evaluate(() => panel.destroy());
  assert.equal(await root.count(), 0);
  return png;
}

if (process.env.MESSAGES_PROOF || process.env.MESSAGES_HEADLESS) {
  test("offline shell supports keyboard review, stop, revocation and narrow layouts", async t => {
    const { chromium } = require("playwright-core");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    let png;
    for (const [theme, width, height] of [["dark", 1440, 900], ["light", 1024, 768], ["forced", 512, 384]]) {
      const options = { viewport: { width, height }, reducedMotion: "reduce",
        forcedColors: theme === "forced" ? "active" : "none", deviceScaleFactor: theme === "forced" ? 2 : 1 };
      const image = await withOfflinePage(browser, options, specimen(), (page, harness) => exercise(page, harness, theme));
      if (image) png = image;
      t.diagnostic(theme + " keyboard and overflow passed at " + width + " × " + height);
    }
    if (process.env.MESSAGES_PROOF) writeFileSync(process.env.MESSAGES_PROOF, png, { flag: "wx" });
  });
}
