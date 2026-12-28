"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const home = "/work/devices/receivers";
const aircraft = "/work/scan/aircraft";
const jobs = "/work/capture/decoders";
const command = "receivers.readiness";
const reviews = new Map([[aircraft, "aircraft.receiverReview"], [jobs, "decoders.receiverReview"]]);

async function desktop(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_receiver_readiness"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  const errors = [], calls = [], changes = [];
  t.after(async () => {
    await browser.close();
    child.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(7000);
  await page.clock.setFixedTime(new Date(1800000000000));
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin: site, pathname: path} = new URL(req.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        [home, aircraft, jobs, "/api/work/commands", "/api/work/invoke"].includes(path))) {
      return route.abort();
    }
    const body = req.postData();
    const event = path === "/api/work/invoke" && JSON.parse(body);
    if (event && event.id !== command && event.id !== reviews.get(new URL(page.url()).pathname)) {
      errors.push(event.id);
      return route.abort();
    }
    const change = event && changes.shift();
    child.stdin.write(JSON.stringify({path, body, headers: req.headers(),
      change: typeof change === "string" ? change : null}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "Desktop closed early");
    const reply = JSON.parse(line.value);
    if (event) {
      calls.push({id: event.id, ...event.request, status: reply.status, result: JSON.parse(reply.body).result});
      if (change?.hold) await change.hold;
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + home);
  const panel = page.getByRole("region", {name: "Aircraft readiness", exact: true});
  const receiver = panel.getByRole("combobox", {name: "Receiver"});
  const source = panel.getByRole("combobox", {name: "Aircraft decoder"});
  const button = name => panel.getByRole("button", {name, exact: true});
  const check = button("Check aircraft readiness");
  const visible = pattern => panel.getByText(pattern).first().waitFor();
  await check.press("Enter");
  await visible(/Fresh inventory/);
  assert.equal(calls[0].mode, "refresh");
  assert.match(await panel.innerText(), /rtl_433 1.*readsb 1.*dump1090-fa 1/);
  assert.equal(await button("Review aircraft").isDisabled(), true);
  return {page, panel, calls, changes, receiver, source, button, check, visible};
}

async function destination(page, calls, path, ref, value) {
  await page.waitForURL(origin + path);
  await page.locator('body[data-component="mounted"]').waitFor();
  const air = path === aircraft;
  const selected = name => page.getByRole("combobox", {name, exact: true});
  const check = page.getByRole("button", {name: air ? "Check aircraft selection" : "Check decoder selection"});
  const details = page.getByText(air ? /Aircraft reception is off.*0 aircraft.*0 frames/ :
    new RegExp("rtl_433.*running.*" + (30 + Number(value.at(-1))) + " records"));
  await details.waitFor();
  assert.equal(await selected("Receiver").inputValue(), ref);
  assert.equal(await selected(air ? "Aircraft decoder" : "Decoder job").inputValue(), value);
  assert.equal(calls.at(-1).id, reviews.get(path));
  assert.equal(calls.at(-1).result.receiver, ref);
  assert.equal(calls.at(-1).status, 200);
  assert.equal(await page.evaluate(() => sessionStorage.getItem("workspace.receiverReview")), null);
  const before = calls.length;
  await check.press("Enter");
  await details.waitFor();
  assert.equal(calls.length, before + 1);
  assert.equal(calls.at(-1).id, reviews.get(path));
  assert.equal(calls.at(-1).status, 200);
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", {name: "Find a page or command"}).fill(reviews.get(path));
  const verified = page.waitForResponse(res => res.url().endsWith("/api/work/invoke") &&
    res.request().postDataJSON().id === reviews.get(path));
  await page.keyboard.press("Enter");
  assert.equal((await verified).status(), 200);
  await details.waitFor();
  assert.equal(await selected("Receiver").inputValue(), ref);
  assert.equal(await selected(air ? "Aircraft decoder" : "Decoder job").count(), 1);
}

test("Receiver tools and a conflicting job follow the selected receiver through navigation", async t => {
  const {page, panel, calls, changes, receiver, source, button, check, visible} = await desktop(t);
  for (const index of [1, 0]) {
    if (!index) {
      changes.push("switch");
      await check.press("Space");
      await visible(/Ready for aircraft review/);
      await source.selectOption("dump1090");
      await visible(/Cached inventory.*Ready/);
    }
    await receiver.selectOption({label: "RTL-SDR #" + index});
    await visible(/Cached inventory.*occupied/);
    const ref = await receiver.inputValue();
    assert.equal(calls.at(-1).receiver, ref);
    assert.equal(calls.at(-1).result.lease.owner, "decoder-" + index);
    await button("Review job decoder-" + index).press("Enter");
    await visible(new RegExp("running.*" + (30 + index) + " records.*" + index + " dropped"));
    assert.equal(calls.at(-1).mode, "review");
    await page.keyboard.press("Escape");
    assert.equal(await button("Open Decoders").count(), 0);
    await button("Review job decoder-" + index).press("Space");
    await button("Open Decoders").press("Enter");
    await destination(page, calls, jobs, ref, "decoder-" + index);
    await page.goBack();
    await visible(/Cached inventory.*occupied/);
    assert.equal(await receiver.inputValue(), ref);
    assert.equal(await source.inputValue(), index ? "readsb" : "dump1090");
    assert.match(await panel.innerText(), new RegExp("decoder-" + index));
  }
  await button("Review job decoder-0").press("Enter");
  changes.push("release");
  await button("Open Decoders").press("Enter");
  await visible(/Check refused/);
  assert.equal(calls.at(-1).status, 409);
  assert.equal(page.url(), origin + home);
  assert.equal(await button("Open Decoders").count(), 0);
});

test("Aircraft review retains two selections and explains missing equipment", async t => {
  const {page, panel, calls, changes, receiver, source, button, check, visible} = await desktop(t);
  for (const [index, name] of [[1, "readsb"], [0, "dump1090"]]) {
    if (index) changes.push("release");
    else {
      await source.selectOption(name);
      await visible(/Cached inventory.*Ready/);
    }
    await receiver.selectOption({label: "RTL-SDR #" + index});
    await visible(/Cached inventory.*Ready/);
    const ref = await receiver.inputValue();
    await button("Review aircraft").press("Enter");
    await visible(/0 aircraft.*0 frames/);
    assert.ok((await panel.innerText()).includes(ref + " · " + name));
    await button("Open Aircraft").press("Enter");
    await destination(page, calls, aircraft, ref, name);
    await page.goBack();
    await visible(/Cached inventory.*Ready/);
    assert.equal(await receiver.inputValue(), ref);
    assert.equal(await source.inputValue(), name);
    assert.equal(calls.at(-1).mode, "cached");
  }
  await source.selectOption("rtl_adsb");
  await visible(/Missing decoder.*rtl_adsb/);
  assert.equal(await button("Review aircraft").isDisabled(), true);
  changes.push("unplug");
  const ref = await receiver.inputValue();
  await check.press("Enter");
  await visible(/Selected receiver missing/);
  await page.reload();
  await visible(/Cached inventory.*Selected receiver missing/);
  assert.equal(await receiver.inputValue(), ref);
  assert.equal(await button("Review aircraft").isDisabled(), true);
});

for (const [path, label, index] of [[aircraft, "Aircraft", 0], [jobs, "Decoders", 1]]) {
  test(label + " refuses a substituted selection and clears an expired review", async t => {
    const {page, calls, changes, receiver, button, visible} = await desktop(t);
    const other = calls[0].result.receivers[1 - index].ref;
    await receiver.selectOption({label: "RTL-SDR #" + index});
    await visible(/Cached inventory/);
    const ref = await receiver.inputValue();
    const open = async () => {
      await button(index ? "Review job decoder-1" : "Review aircraft").press("Enter");
      await button("Open " + label).press("Enter");
      await page.waitForURL(origin + path);
    };
    await page.addInitScript(({path, other}) => {
      if (location.pathname !== path || sessionStorage.getItem("changed")) return;
      const key = "workspace.receiverReview";
      const selection = JSON.parse(sessionStorage.getItem(key));
      selection.receiver = other;
      sessionStorage.setItem(key, JSON.stringify(selection));
      sessionStorage.setItem("changed", "yes");
    }, {path, other});
    await open();
    const refused = page.getByText(/Selection refused/);
    await refused.waitFor();
    assert.equal(calls.at(-1).status, 409);
    assert.equal(calls.at(-1).receiver, other);
    assert.equal(await page.getByRole("combobox", {name: "Receiver", exact: true}).count(), 0);
    await page.goBack();
    await visible(/Cached inventory/);
    await open();
    await destination(page, calls, path, ref, index ? "decoder-1" : "readsb");
    changes.push("expire");
    await page.getByRole("button", {name: /Check (aircraft|decoder) selection/}).press("Enter");
    await refused.waitFor();
    assert.equal(calls.at(-1).status, 409);
    assert.equal(await page.getByRole("combobox", {name: "Receiver", exact: true}).count(), 0);
  });
}

test("A restart warning opens the selected aircraft review and rechecks the lease", async t => {
  const {page, calls, changes, receiver, source, button, panel, visible} = await desktop(t);
  changes.push("restart");
  await receiver.press("End");
  await visible(/Cached inventory.*Ready/);
  await visible(/1 in this feed/);
  await source.press("ArrowDown");
  await visible(/Restart required/);
  assert.equal(calls.at(-1).source, "dump1090");
  assert.equal(calls.at(-1).result.air.restarts, 1);
  await button("Review aircraft").press("Enter");
  await visible(/0 aircraft.*0 frames/);
  const ref = await receiver.inputValue();
  assert.ok((await panel.innerText()).includes(ref + " · dump1090"));
  await page.keyboard.press("Escape");
  await button("Review aircraft").press("Enter");
  await button("Open Aircraft").press("Enter");
  await page.waitForURL(origin + aircraft);
  await page.getByRole("status").filter({hasText: /Restart required.*Listening for aircraft/}).waitFor();
  assert.equal(await page.getByRole("combobox", {name: "Receiver", exact: true}).inputValue(), ref);
  assert.equal(await page.getByRole("combobox", {name: "Aircraft decoder"}).inputValue(), "dump1090");
  assert.equal(calls.at(-1).job, "aircraft");
  await page.goBack();
  await visible(/Restart required/);
  changes.push("switch");
  await button("Review aircraft").press("Enter");
  await visible(/Check refused/);
  assert.equal(calls.at(-1).status, 409);
  assert.equal(await button("Open Aircraft").count(), 0);
});

test("Escape drops a late read and an expired review cannot navigate", async t => {
  const {page, calls, changes, receiver, button, check, visible} = await desktop(t);
  await receiver.selectOption({label: "RTL-SDR #0"});
  await visible(/Cached inventory.*Ready/);
  let release;
  changes.push({hold: new Promise(resolve => { release = resolve; })});
  const response = page.waitForResponse(res => res.url().endsWith("/api/work/invoke"));
  await check.press("Enter");
  await visible(/Press Escape/);
  await page.keyboard.press("Escape");
  release();
  await response;
  await visible(/Check cancelled/);
  assert.equal(await button("Review aircraft").isDisabled(), true);
  await check.press("Enter");
  await visible(/Fresh inventory.*Ready/);
  await button("Review aircraft").press("Enter");
  await visible(/0 aircraft.*0 frames/);
  changes.push("expire");
  await button("Open Aircraft").press("Enter");
  await visible(/Check refused/);
  assert.equal(calls.at(-1).status, 409);
  assert.equal(page.url(), origin + home);
  assert.equal(await button("Open Aircraft").count(), 0);
});
