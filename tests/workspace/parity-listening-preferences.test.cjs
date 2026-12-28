"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright-core");

const home = "/work/capture/listen";
const origin = "https://workspace.invalid";

async function workspace(t, ...args) {
  const server = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_listening_preferences", ...args],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(server, "close");
  let browser;
  t.after(async () => {
    await browser?.close();
    server.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  browser = await chromium.launch({channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"]});
  const context = await browser.newContext({serviceWorkers: "block"});
  const errors = [], calls = [], streams = [];
  context.setDefaultTimeout(8000);
  context.on("weberror", error => errors.push(error.error().message));
  await context.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname === "/api/work/describe" ? url.pathname + url.search : url.pathname;
    if (path.includes("/pcm") || path === "/api/sdr/listen") streams.push(path);
    if (url.origin !== origin || !(path.startsWith("/work/assets/") ||
        [home, "/api/work/commands", "/api/work/invoke", "/api/work/describe?page=listen"].includes(path))) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const data = {method: request.method(), path, headers};
    if (path === "/api/work/invoke") {
      data.json = request.postDataJSON();
      if (data.json.id !== "listen.watch") calls.push(data.json);
      if (!data.json.id.startsWith("listen.")) return route.abort();
    }
    server.stdin.write(JSON.stringify(data) + "\n");
    const reply = await lines.next();
    assert.ok(!reply.done, "The app closed before responding");
    await route.fulfill(JSON.parse(reply.value));
  });
  async function open(ready = "Defaults ·") {
    const page = await context.newPage();
    await page.goto(origin + home);
    const panel = page.getByRole("region", {name: "Listening preferences"});
    const live = page.getByRole("region", {name: "Live listening"});
    const field = name => panel.getByRole("combobox", {name, exact: true});
    const button = name => panel.getByRole("button", {name});
    const visible = text => panel.getByRole("status").filter({hasText: text}).waitFor();
    const receiver = live.getByRole("combobox", {name: "Receiver", exact: true});
    const mode = live.getByRole("combobox", {name: "Mode", exact: true});
    const frequency = live.getByRole("spinbutton", {name: "Frequency (Hz)"});
    const review = async () => {
      await button("Save settings").press("Enter");
      const dialog = page.getByRole("dialog");
      await dialog.waitFor();
      assert.equal(await dialog.getByText("Cancel", {exact: true}).evaluate(
        el => document.activeElement === el), true);
      return dialog;
    };
    const save = async () => {
      const dialog = await review();
      await dialog.getByText("Confirm", {exact: true}).press("Enter");
      await visible("Saved ·");
    };
    await visible(ready);
    return {page, panel, live, field, button, visible, receiver, frequency, mode, review, save};
  }
  function silent() {
    assert.deepEqual(errors, []);
    assert.deepEqual(streams, []);
    assert.ok(calls.every(call => ["listen.discover", "listen.bandPlan", "listen.restoreChoices",
      "listen.saveChoices"].includes(call.id)));
  }
  return {open, silent, calls};
}

test("Discovery leaves offline lookups to the user and preserves a decoder draft", async t => {
  const {open, silent, calls} = await workspace(t, "--plug-in");
  const {live, button, visible, mode, frequency} = await open("Refresh and choose a free receiver.");
  await live.getByText("No RTL-SDR found.", {exact: false}).waitFor();
  assert.deepEqual(calls.map(call => call.id), ["listen.discover"]);
  await button("Check band uses").press("Enter");
  await visible("99.5 MHz · Likely uses · FM broadcast");
  assert.equal(await button("Save settings").isDisabled(), true);
  await mode.selectOption("rtl_433");
  await frequency.fill("433950000");
  await frequency.press("Tab");
  await visible("433.95 MHz");
  const refresh = live.getByRole("button", {name: "Refresh receivers"});
  await refresh.click();
  await live.getByText("Receiver available.", {exact: true}).waitFor();
  await button("Restore settings").and(live.page().locator(":enabled")).waitFor();
  assert.equal(await mode.inputValue(), "rtl_433");
  assert.equal(await frequency.inputValue(), "433950000");
  assert.ok(!calls.some(call => call.id === "listen.restoreChoices"));
  await button("Restore settings").press("Enter");
  await visible("Defaults ·");
  await mode.selectOption("am");
  await frequency.fill("121500000");
  await frequency.press("Tab");
  await visible("121.5 MHz");
  await refresh.click();
  await refresh.and(live.page().locator(":enabled")).waitFor();
  assert.equal(await mode.inputValue(), "am");
  assert.equal(await frequency.inputValue(), "121500000");
  assert.equal(calls.filter(call => call.id === "listen.restoreChoices").length, 1);
  silent();
});

test("Regional presets update live tuning and report overlapping uses in order", async t => {
  const {open, silent, calls} = await workspace(t);
  const {field, button, visible, frequency, mode, panel} = await open();
  const country = field("Country"), preset = field("Preset");
  await country.selectOption("JP");
  await visible("Band plan for JP");
  assert.equal(await preset.locator('option[value="wx"]').count(), 0);
  await preset.selectOption("fm");
  await visible("82.5 MHz · Likely uses · FM broadcast");
  assert.equal(await frequency.inputValue(), "82500000");
  assert.equal(await mode.inputValue(), "wfm");
  await country.selectOption("US");
  await visible("82.5 MHz · Likely uses · TV");
  await preset.selectOption("guard");
  await visible("121.5 MHz · Likely uses · Air emergency · Air voice");
  assert.equal(await mode.inputValue(), "am");
  assert.equal(await field("Step").isDisabled(), true);
  await frequency.fill("433920000");
  await frequency.press("Tab");
  await visible("433.92 MHz · Likely uses · Sensors or remotes · Amateur 70 cm");
  assert.equal(await preset.inputValue(), "");
  await button("Check band uses").press("Enter");
  await visible("Band plan for US");
  assert.deepEqual(calls.at(-1).request, {country: "US", preset: "", freq_hz: 433920000});
  await frequency.fill("1");
  await frequency.press("Tab");
  await visible("Enter a frequency between");
  assert.equal(await button("Save settings").isDisabled(), true);
  assert.doesNotMatch(await panel.innerText(), /Sensors or remotes/);
  silent();
});

test("Two receivers restore silently after reload, with keyboard cancellation and stale refusal", async t => {
  const {open, silent, calls} = await workspace(t);
  const a = await open(), stale = await open();
  const {page, live, field, visible, frequency, receiver, mode, button} = a;
  await field("Preset").selectOption("marine");
  await visible("156.8 MHz · Likely uses · Marine VHF · Marine distress channel 16");
  await field("Step").selectOption("5000");
  await field("Gain").selectOption("14.4");
  await field("Volume").selectOption("0.25");
  await field("Squelch").selectOption("4");
  await a.review();
  await page.keyboard.press("Escape");
  await visible("Save cancelled.");
  assert.equal(calls.filter(c => c.id === "listen.saveChoices").length, 1);
  await button("Restore settings").press("Enter");
  await visible("Defaults ·");
  assert.equal(await field("Gain").inputValue(), "auto");

  await field("Country").selectOption("DE");
  await visible("Band plan for DE");
  await field("Preset").selectOption("air");
  await visible("118 MHz");
  await frequency.fill("121500000");
  await frequency.press("Tab");
  await visible("121.5 MHz · Likely uses · Air voice · Air emergency");
  await field("Step").selectOption("25000");
  await field("Gain").selectOption("33.8");
  await field("Volume").selectOption("1");
  await field("Squelch").selectOption("8");
  await a.save();
  await visible("AM · 25 kHz · Gain 33.8 · Volume 100% · Squelch 8");

  await stale.field("Squelch").selectOption("5");
  await stale.button("Save settings").press("Enter");
  await stale.visible("Settings changed.");
  assert.equal(await stale.page.getByRole("dialog").count(), 0);

  await receiver.selectOption({label: "RTL-SDR #7"});
  await visible("Defaults · RTL-SDR #7");
  await field("Preset").selectOption("wx");
  await visible("162.55 MHz");
  await field("Gain").selectOption("7.7");
  await field("Volume").selectOption("0.25");
  await field("Squelch").selectOption("3");
  await a.save();
  await visible("NFM · Fixed · Gain 7.7 · Volume 25% · Squelch 3");
  await page.reload();
  await visible("Restored · RTL-SDR #2");
  const values = () => Promise.all([frequency, mode, ...["Country", "Preset", "Step", "Gain",
    "Volume", "Squelch"].map(field)].map(control => control.inputValue()));
  assert.deepEqual(await values(), ["121500000", "am", "DE", "air", "25000", "33.8", "1", "8"]);
  await receiver.selectOption({label: "RTL-SDR #7"});
  await visible("Restored · RTL-SDR #7");
  assert.deepEqual(await values(), ["162550000", "nfm", "US", "wx", "0", "7.7", "0.25", "3"]);
  assert.equal(await live.getByRole("checkbox", {name: /^I understand/}).isChecked(), false);
  assert.equal(await live.getByRole("button", {name: "Start receiver"}).isDisabled(), true);
  silent();
});
