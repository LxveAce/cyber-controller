"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright-core");

const home = "/work/capture/listen";
const origin = "https://workspace.invalid";

// The shell normally retires reads on edit. Hold the panel promises directly to
// exercise both a delivered reply and a retirement without a body.
async function heldDesk(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"]});
  t.after(() => browser.close());
  const page = await browser.newPage({serviceWorkers: "block", hasTouch: true});
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  t.after(() => assert.deepEqual(errors, []));
  await page.setContent('<main id="document"></main>');
  await page.evaluate(() => {
    const host = document.querySelector("#document");
    window.desk = {
      events: [], calls: [], panels: [], requests: {}, host,
      fire(name, detail) { host.dispatchEvent(new CustomEvent(name, {detail})); },
      inventory(keys, state = {}) {
        this.fire("result", {gains: ["auto", "33.8"], receivers: keys.map(key =>
          ({key, label: "Device " + key, ambiguous: false, busy: false, ...state}))});
      },
      profile(generation, hz = 118000000) {
        const choices = {country: "US", freq_hz: hz, mode: "am", preset: "air", step_hz: 25000,
          gain: "33.8", volume: 0.55, squelch: 8};
        const plan = {country: "US", preset: "air", freq_hz: hz, countries: ["US"],
          uses: ["Air voice"], presets: [{key: "air", title: "Air voice", start_hz: 118000000,
            mode: "AM", step_hz: 25000, low_hz: 118000000, high_hz: 136975000}]};
        return {generation, choices, plan, gains: ["auto", "33.8"], steps: [0, 12500, 25000, 100000]};
      },
      replies(id = "restoreChoices") { return this.calls.filter(c => c.id === "listen." + id); },
      answer(call, result) {
        this.fire("result", result);
        call.resolve({state: "done", result});
      }
    };
    desk.context = {
      documentId: "doc", revision: 1, connected: true, requests: desk.requests,
      registry: {revision: "one", reason: () => ""},
      emit(event) {
        if (event.type === "invoke") {
          desk.calls.push(event.command);
          desk.inventory(["A", "B"]);
        }
      },
      attempt(id, request) {
        return new Promise(resolve => desk.calls.push({id, request, resolve}));
      }
    };
    host.addEventListener("listen-controls", ({detail}) => {
      desk.events.push(detail);
      desk.controls = detail;
    });
    window.WorkspaceRoutes = {registerExtension(slug, name, mount) {
      const root = host.appendChild(document.createElement("div"));
      desk.panels.push(mount(root, desk.context));
    }};
  });
  for (const script of ["listen-tuning", "parity-listening-preferences", "wire-listen-live"]) {
    await page.addScriptTag({path: "src/ui/web/workspace/pages/capture/listen/" + script + ".js"});
  }
  await page.waitForFunction(() => desk.replies().length === 1);
  return page;
}

test("delivery, retirement, sent Start and a committed save each keep later typing", async t => {
  const page = await heldDesk(t);
  const hz = page.getByLabel("Frequency (Hz)");
  const restore = page.getByRole("button", {name: "Restore settings"});
  const save = page.getByRole("button", {name: /Save settings/});
  await hz.fill("123000000");
  await page.evaluate(() => desk.answer(desk.replies()[0], desk.profile(1)));
  await page.getByText("Edits kept. Restore settings to use the saved values.").waitFor();
  assert.equal(await hz.inputValue(), "123000000");
  await restore.tap();
  await hz.fill("123500000");
  await page.evaluate(() => desk.replies()[1].resolve({state: "refused"}));
  assert.equal(await page.evaluate(() => desk.controls.read().base.generation), 1);
  assert.equal(await hz.inputValue(), "123500000");
  for (const start of ["listen.start", "listen.receive"]) {
    await restore.tap();
    await page.evaluate(start => {
      desk.fire("workspaceCommandSent", start);
      desk.fire("workspaceCommandRefused", start);
      desk.answer(desk.replies().at(-1), desk.profile(2));
    }, start);
    assert.equal(await hz.inputValue(), "123500000");
    assert.equal(await page.evaluate(() => desk.controls.read().base.generation), 2);
  }
  await restore.tap();
  await page.evaluate(() => desk.answer(desk.replies().at(-1), desk.profile(2)));
  await hz.fill("120000000");
  await restore.tap();
  await save.tap();
  await page.evaluate(() => desk.fire("workspaceCommandSent", "listen.saveChoices"));
  await hz.fill("122000000");
  await page.evaluate(() => {
    const {generation, choices, plan} = desk.profile(3, 120000000);
    desk.answer(desk.replies("saveChoices")[0], {generation, choices, plan});
  });
  await page.evaluate(() => desk.answer(desk.replies().at(-1), desk.profile(2)));
  assert.equal(await hz.inputValue(), "122000000");
  const request = await page.evaluate(() => desk.requests["listen.saveChoices"]);
  assert.equal(request.generation, 3);
  assert.equal(request.freq_hz, 122000000);
  await page.getByText(/120000000 → 122000000/).waitFor();
  await save.tap();
  await page.evaluate(() => desk.replies("saveChoices")[1].resolve({state: "unknown"}));
  await page.getByText("Save outcome unknown. Restore to check.").waitFor();
  assert.ok(await save.isDisabled());
  assert.equal(await page.evaluate(() => desk.replies("saveChoices").length), 2);
});

test("a revision replaces the entry read without losing subsequent edits", async t => {
  const page = await heldDesk(t);
  await page.evaluate(() => {
    const old = desk.replies()[0];
    desk.panels.forEach(panel => panel.update({...desk.context, revision: 2}));
    desk.answer(old, desk.profile(8));
  });
  assert.equal(await page.evaluate(() => desk.replies().length), 2);
  const hz = page.getByLabel("Frequency (Hz)");
  assert.equal(await hz.inputValue(), "99500000");
  await page.evaluate(() => desk.answer(desk.replies()[1], desk.profile(1)));
  await page.getByText(/Restored · Device A/).waitFor();
  assert.equal(await hz.inputValue(), "118000000");
  await hz.fill("120000000");
  await page.evaluate(() => desk.panels.forEach(panel => panel.update({...desk.context, revision: 3})));
  assert.equal(await page.evaluate(() => desk.replies().length), 2);
  assert.equal(await hz.inputValue(), "120000000");
});

test("only a current free receiver can restore a complete profile", async t => {
  const page = await heldDesk(t);
  const receiver = page.getByRole("combobox", {name: "Receiver", exact: true});
  const save = page.getByRole("button", {name: /Save settings/});
  const restore = page.getByRole("button", {name: "Restore settings"});
  const hz = page.getByLabel("Frequency (Hz)");
  await receiver.selectOption("B");
  await receiver.selectOption("A");
  await page.evaluate(() => {
    desk.answer(desk.replies()[0], desk.profile(5));
    desk.answer(desk.replies()[1], desk.profile(5));
  });
  assert.equal(await hz.inputValue(), "99500000");
  assert.ok(await save.isDisabled());
  await page.evaluate(() => {
    desk.transitions = 0;
    const off = desk.controls.subscribe(() => desk.transitions++);
    desk.answer(desk.replies()[2], desk.profile(1));
    queueMicrotask(off);
  });
  assert.equal(await page.evaluate(() => desk.transitions), 2);
  assert.equal(await hz.inputValue(), "118000000");
  assert.ok(await page.evaluate(() => desk.events.every(c => c === desk.controls)));
  await hz.fill("119000000");
  await receiver.selectOption("B");
  assert.equal(await hz.inputValue(), "99500000");
  assert.equal(await page.getByLabel("Output volume").inputValue(), "60");
  await page.evaluate(() => {
    const profile = desk.profile(1);
    profile.plan.freq_hz++;
    desk.answer(desk.replies().at(-1), profile);
  });
  assert.ok(await save.isDisabled());
  assert.equal(await hz.inputValue(), "99500000");
  await restore.tap();
  await page.evaluate(() => desk.answer(desk.replies().at(-1), {...desk.profile(1), gains: []}));
  assert.ok(await save.isDisabled());
  await restore.tap();
  await page.evaluate(() => desk.replies().at(-1).resolve({state: "refused", reason: "Storage denied."}));
  await page.getByText(/Storage denied/).waitFor();
  assert.ok(await hz.isEnabled());
  await page.evaluate(() => desk.inventory(["A"]));
  assert.ok(await restore.isDisabled());
  assert.ok(await save.isDisabled());
  assert.equal(await page.evaluate(() => desk.controls.read().receiver), "");
  const reads = await page.evaluate(() => desk.replies().length);
  await page.evaluate(() => {
    desk.inventory(["B"], {busy: true});
    desk.inventory(["B"], {ambiguous: true});
    desk.inventory(["B", "B"]);
  });
  assert.equal(await page.evaluate(() => desk.replies().length), reads);
  await page.evaluate(() => {
    document.dispatchEvent(new CustomEvent("listen-state",
      {detail: {sequence: 1, complete: false, targets: []}}));
    desk.inventory(["B"]);
  });
  assert.equal(await page.evaluate(() => desk.replies().length), reads);
  await page.evaluate(() => document.dispatchEvent(new CustomEvent("listen-state",
    {detail: {sequence: 2, complete: true, targets: []}})));
  assert.equal(await page.evaluate(() => desk.replies().length), reads + 1);
  await page.evaluate(() => {
    const old = desk.replies().at(-1);
    desk.panels.forEach(p => p.update({...desk.context, revision: 2}));
    desk.answer(old, desk.profile(7));
  });
  assert.equal(await hz.inputValue(), "99500000");
  await restore.tap();
  await page.evaluate(() => {
    desk.panels.forEach(p => p.unmount());
    desk.answer(desk.replies().at(-1), desk.profile(8));
  });
  assert.equal(await page.evaluate(() => desk.controls.frequency.value), "99500000");
});

test("reorder preserves the caret and only the latest preview can change the draft", async t => {
  const page = await heldDesk(t);
  await page.evaluate(() => desk.answer(desk.replies()[0], desk.profile(1)));
  const mhz = page.getByLabel("Frequency (MHz)");
  const hz = page.getByLabel("Frequency (Hz)");
  const start = page.getByRole("button", {name: /Start receiver/});
  await page.getByLabel("I understand").check();
  await mhz.fill("120.25");
  await page.waitForFunction(() => desk.replies("previewTuning").length === 1);
  await mhz.fill("122.125");
  await mhz.evaluate(input => {
    input.setSelectionRange(2, 4);
    desk.inventory(["B", "A"]);
  });
  assert.deepEqual(await mhz.evaluate(el => [document.activeElement === el, el.selectionStart,
    el.selectionEnd, el.value, desk.replies().length]), [true, 2, 4, "122.125", 1]);
  assert.ok(await start.isDisabled());
  await page.waitForFunction(() => desk.replies("previewTuning").length === 2);
  await page.evaluate(() => {
    const second = desk.replies("previewTuning")[1];
    desk.preview = (edit, freq_hz) => ({kind: "tuningPreview", edit, freq_hz, title: "Air voice",
      preset: "air", mode: "am", country: "US", step_hz: 25000, channel: null, channels: 0});
    desk.fire("result", desk.preview(second.request.edit, 122125000));
  });
  assert.equal(await hz.inputValue(), "118000000");
  await page.evaluate(() => {
    const [first, second] = desk.replies("previewTuning");
    second.resolve({state: "done", result: desk.preview(second.request.edit, 122125000)});
    desk.answer(first, desk.preview(first.request.edit, 120250000));
  });
  assert.equal(await hz.inputValue(), "122125000");
  await page.evaluate(() => {
    const edit = desk.requests["listen.previewTuning"].edit;
    desk.fire("result", desk.preview(edit, 123000000));
    desk.fire("result", desk.preview(edit, 124000000));
  });
  assert.equal(await hz.inputValue(), "123000000");
  await mhz.fill("bad");
  await page.waitForFunction(() => desk.replies("previewTuning").length === 3);
  await page.evaluate(() => desk.replies("previewTuning")[2].resolve({state: "refused", reason: "Bad MHz."}));
  await page.getByLabel("Output volume").fill("45");
  assert.equal(await mhz.inputValue(), "bad");
  await page.getByLabel("I understand").check();
  assert.ok(await start.isDisabled());
  assert.equal(await page.evaluate(() => desk.requests["listen.saveChoices"]), undefined);
  await page.getByLabel("Frequency (Hz)").fill("121500000");
  assert.ok(await start.isDisabled());
  await page.getByLabel("I understand").check();
  assert.ok(await start.isEnabled());
  assert.equal(await page.evaluate(() => desk.replies("discover").length), 1);
});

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
    function field(name) {
      if (name === "Volume") return live.getByLabel("Output volume");
      if (name === "Gain" || name === "Squelch") return live.getByLabel("Receiver " + name.toLowerCase());
      return panel.getByRole("combobox", {name, exact: true});
    }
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

async function receiverDesk(t) {
  const view = await require("./panel-page.cjs").open(t, {
    path: home, server: "tests.workspace.listen_keep_shell", hasTouch: true
  });
  const {page} = view;
  const live = page.getByRole("region", {name: "Live listening"});
  const prefs = page.getByRole("region", {name: "Listening preferences"});
  const confirm = () => page.getByRole("dialog").getByRole("button", {name: "Confirm"}).tap();
  await prefs.getByText(/Defaults ·/).waitFor();
  await prefs.getByLabel("Preset").selectOption("air");
  await prefs.getByText(/118 MHz/).waitFor();
  async function start() {
    await live.getByLabel(/I understand/).check();
    await live.getByRole("button", {name: /^Start receiver/}).tap();
    await confirm();
    await live.getByText(/Receiving 118000000/).waitFor();
  }
  return {...view, live, prefs, confirm, start};
}

test("a preview during Apply squelch resolves and withholds both recording offers",
  {timeout: 65000}, async t => {
    const {page, live, hold, confirm, start, errors} = await receiverDesk(t);
    await start();
    const mhz = page.getByLabel("Frequency (MHz)");
    const tune = live.getByRole("button", {name: "Tune · WRITES", exact: true});
    const stop = live.getByRole("button", {name: "Stop receiver", exact: true});
    const record = page.getByRole("button", {name: /^Start recording/});
    const logged = page.getByRole("button", {name: /^Record with gap log/});
    async function withheld() {
      assert.ok(await live.getByLabel(/I understand/).isChecked());
      assert.ok(await record.isDisabled());
      assert.ok(await logged.isDisabled());
      assert.ok(await tune.isDisabled());
      assert.ok(await stop.isEnabled());
    }
    await live.getByLabel("Receiver squelch").selectOption("5");
    assert.ok(await record.isEnabled());
    assert.ok(await logged.isEnabled());
    await mhz.fill("invalid");
    await page.getByText(/Enter MHz with up to six decimal places/).first().waitFor();
    await withheld();
    const preview = hold(row => row.id === "listen.previewTuning");
    await mhz.fill("120");
    assert.equal((await preview.arrived).reply.result.freq_hz, 120000000);
    await withheld();
    const gate = hold(row => row.id === "listen.gate" && row.decision);
    await live.getByRole("button", {name: /^Apply squelch/}).tap();
    await confirm();
    assert.equal((await gate.arrived).status, 200);
    assert.ok(await mhz.isDisabled());
    await page.evaluate(() => {
      const host = document.querySelector("#document");
      function heard({detail}) {
        if (detail?.kind !== "tuningPreview") return;
        host.removeEventListener("result", heard);
        window.previewSeen = true;
      }
      host.addEventListener("result", heard);
    });
    preview.release();
    await page.waitForFunction(() => window.previewSeen);
    gate.release();
    await mhz.and(page.locator(":enabled")).waitFor();
    assert.equal(await live.getByLabel("Frequency (Hz)").inputValue(), "120000000");
    assert.ok(!await live.getByLabel(/I understand/).isChecked());
    await live.getByLabel(/I understand/).check();
    assert.ok(await tune.isEnabled());
    await stop.tap();
    await live.getByText(/Receiver released/).waitFor();
    assert.deepEqual(errors, []);
  });

test("returning to an active receiver keeps edits made before its release",
  {timeout: 65000}, async t => {
    const {page, live, prefs, start, confirm, invokes, errors} = await receiverDesk(t);
    const volume = live.getByLabel("Output volume");
    const hz = live.getByLabel("Frequency (Hz)");
    await volume.fill("55");
    await prefs.getByRole("button", {name: /Save settings/}).tap();
    await confirm();
    await prefs.getByText(/Saved ·/).waitFor();
    await start();
    await live.getByLabel("Keep running when I leave").check();
    await page.reload();
    const stop = live.getByRole("button", {name: /Stop audio on/});
    await stop.waitFor();
    await hz.fill("120000000");
    await volume.fill("35");
    const reads = () => invokes.filter(row => row.id === "listen.restoreChoices");
    assert.equal(reads().length, 1);
    await stop.tap();
    await prefs.getByText(/Restored ·|Edits kept\./).waitFor();
    assert.equal(reads().length, 2);
    assert.deepEqual([await hz.inputValue(), await volume.inputValue()], ["120000000", "35"]);
    await prefs.getByText(/118000000 → 120000000.*55% → 35%/).waitFor();
    await prefs.getByRole("button", {name: "Restore settings"}).tap();
    await prefs.getByText(/Restored ·/).waitFor();
    assert.deepEqual([await hz.inputValue(), await volume.inputValue()], ["118000000", "55"]);
    assert.deepEqual(errors, []);
  });

test("Discovery leaves offline lookups to the user and preserves a decoder draft", async t => {
  const {open, silent, calls} = await workspace(t, "--plug-in");
  const {live, button, visible, mode, frequency} = await open("Refresh and choose a free receiver.");
  await live.getByText("No RTL-SDR found. You can still check bands and open recordings.").waitFor();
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

test("typing Hz digit by digit keeps numbered and continuous presets until leaving them", async t => {
  const {open, silent, calls} = await workspace(t);
  const {field, frequency, visible, mode} = await open();
  async function typeHz(text) {
    await frequency.press("Control+a");
    await frequency.pressSequentially(text);
    await frequency.press("Tab");
    await visible(Number(text) / 1e6 + " MHz");
  }
  const preset = field("Preset");
  await preset.selectOption("wx");
  await visible("162.55 MHz");
  await typeHz("162425000");
  assert.equal(await preset.inputValue(), "wx");
  assert.equal(await field("Step").inputValue(), "0");
  assert.equal(await field("Step").isDisabled(), true);
  assert.equal(calls.at(-1).request.preset, "wx");
  await typeHz("162430000");
  assert.equal(await preset.inputValue(), "");
  assert.equal(await field("Step").inputValue(), "12500");
  assert.equal(await mode.inputValue(), "nfm");
  await preset.selectOption("air");
  await visible("118 MHz");
  await typeHz("121500000");
  assert.equal(await preset.inputValue(), "air");
  assert.equal(await field("Step").inputValue(), "25000");
  assert.equal(calls.at(-1).request.preset, "air");
  silent();
});

test("an offline save can be reviewed again without discarding the edits", async t => {
  const {open, calls, silent} = await workspace(t);
  const {page, field, visible, button, save} = await open();
  await field("Volume").fill("35");
  await page.evaluate(() => {
    Object.defineProperty(navigator, "onLine", {value: false, configurable: true});
  });
  await button("Save settings").click();
  await visible("Offline. Command was not sent.");
  await page.evaluate(() => { delete navigator.onLine; });
  assert.ok(await button("Save settings").isEnabled());
  assert.equal(calls.filter(c => c.id === "listen.saveChoices").length, 0);
  await save();
  assert.equal(calls.at(-1).request.volume, 0.35);
  assert.equal(calls.filter(c => c.id === "listen.restoreChoices").length, 1);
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
  await field("Volume").fill("25");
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
  await field("Volume").fill("55");
  await field("Squelch").selectOption("8");
  await a.save();
  await visible("AM · 25 kHz · Gain 33.8 · Volume 55% · Squelch 8");

  await stale.mode.selectOption("am");
  await stale.field("Squelch").selectOption("5");
  await stale.button("Save settings").press("Enter");
  await stale.visible("Settings changed.");
  assert.ok(await stale.button("Restore settings").isEnabled());
  assert.equal(await stale.field("Squelch").inputValue(), "5");
  assert.equal(await stale.page.getByRole("dialog").count(), 0);

  await receiver.selectOption({label: "RTL-SDR #7"});
  await visible("Defaults · RTL-SDR #7");
  await field("Preset").selectOption("wx");
  await visible("162.55 MHz");
  await field("Gain").selectOption("7.7");
  await field("Volume").fill("25");
  await field("Squelch").selectOption("3");
  await a.save();
  await visible("NFM · Fixed · Gain 7.7 · Volume 25% · Squelch 3");
  await page.reload();
  await visible("Restored · RTL-SDR #2");
  const values = () => Promise.all([frequency, mode, ...["Country", "Preset", "Step", "Gain",
    "Volume", "Squelch"].map(field)].map(control => control.inputValue()));
  assert.deepEqual(await values(), ["121500000", "am", "DE", "air", "25000", "33.8", "55", "8"]);
  await receiver.selectOption({label: "RTL-SDR #7"});
  await visible("Restored · RTL-SDR #7");
  assert.deepEqual(await values(), ["162550000", "nfm", "US", "wx", "0", "7.7", "25", "3"]);
  assert.equal(await page.getByLabel("Channel", {exact: true}).inputValue(), "7");
  assert.equal(await a.panel.getByRole("combobox").count(), 3);
  assert.equal(await live.getByRole("checkbox", {name: /^I understand/}).isChecked(), false);
  assert.equal(await live.getByRole("button", {name: "Start receiver"}).isDisabled(), true);
  silent();
});
