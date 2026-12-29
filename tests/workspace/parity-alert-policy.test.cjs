"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Drive alerts in the signed-in Notifications shell", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_alert_policy"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({offline: true, serviceWorkers: "block"});
  page.setDefaultTimeout(8000);
  const calls = [], errors = [];
  page.on("pageerror", error => errors.push(error.message));
  t.after(async () => {
    await page.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  let queue = Promise.resolve();
  function send(item) {
    queue = queue.then(async () => {
      app.stdin.write(JSON.stringify(item) + "\n");
      const line = await replies.next();
      assert.ok(!line.done);
      return JSON.parse(line.value);
    });
    return queue;
  }

  let changeOnConfirm = false, interrupt = false;
  const origin = "http://localhost";
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([name]) =>
      name.startsWith("x-workspace-") || name === "x-csrf-token" || name === "content-type"));
    const confirmed = headers["x-workspace-confirm"] === "true";
    if (confirmed && changeOnConfirm) {
      changeOnConfirm = false;
      await send({input: "changed"});
    }
    const reply = await send({path: url.pathname + url.search, headers,
      data: request.postData(), method: request.method()});
    if (request.method() === "POST") {
      assert.equal(url.pathname, "/api/work/invoke");
      const {id, request: data} = request.postDataJSON();
      if (id.startsWith("driveAlerts.")) calls.push({id, data, status: reply.status});
    }
    if (confirmed && interrupt) {
      interrupt = false;
      return route.abort();
    }
    await route.fulfill(reply);
  });
  const panel = page.getByRole("region", {name: "Drive alert policy", exact: true});
  const field = name => panel.getByLabel(name, {exact: true});
  const button = name => panel.getByRole("button", {name});
  const status = panel.getByRole("status");
  const dialog = page.locator("body > dialog[open]");
  const accept = dialog.getByRole("button", {name: "Confirm", exact: true});
  const replay = button("Replay Bluetooth history");
  const save = button(/Save drive thresholds/);
  const reset = button(/Restore alert defaults/);
  const silence = button(/Silence notice/);
  const undo = button(/Undo silence/);
  const defaults = field("Preview category, tone and mute defaults");
  const shown = text => panel.getByText(text, {exact: true}).waitFor();
  async function review(control, confirm) {
    await control.press("Enter");
    await dialog.waitFor();
    assert.equal(await dialog.getByRole("button", {name: "Cancel"}).evaluate(el =>
      el.ownerDocument.activeElement === el), true);
    if (confirm) await accept.press("Enter");
    else await page.keyboard.press("Escape");
    await dialog.waitFor({state: "detached"});
  }
  await page.goto(origin + "/work/settings/notifications");
  await shown("Drive preferences loaded.");
  assert.equal(await panel.isVisible(), true);
  await panel.getByText(/^Active drive · medium or higher · -100 dBm/).waitFor();
  await field("Minimum confidence").selectOption("high");
  await field("Signal floor (dBm)").fill("-70");
  await field("Repeat after (s)").fill("720");
  assert.match(await status.innerText(), /Pending/);
  await replay.press("Enter");
  await shown("360 s unobserved · Bluetooth paused");
  await shown("900 s · No repeat after 540 s of listening");
  await shown("Silenced · 2 admitted · 2 evidence records · 0 notices");
  await shown("Excluded · 0 admitted · 0 evidence records · 0 notices");
  await field("Between sightings (s)").fill("1200");
  await field("Unobserved time (s)").fill("480");
  await replay.press("Space");
  await shown("1200 s · Returned after 720 s of listening");
  await shown("Selected notice on the next drive · high · -65 dBm · 1200 s · Returned after 720 s of listening");
  await field("Unobserved time (s)").fill("");
  await replay.click();
  await shown("Listening interrupted · Unobserved time unknown");
  await field("Unobserved time (s)").fill("1201");
  assert.ok(await replay.isDisabled());
  await field("Unobserved time (s)").fill("0");
  await field("Signal floor (dBm)").fill("-60");
  await replay.click();
  await shown("Pending policy · 2 admitted · 0 evidence records · 0 notices");
  await field("Signal floor (dBm)").fill("-70");
  await review(save, false);
  await shown("Cancelled or refused. Reload drive alerts if the selection changed.");
  assert.equal(calls.at(-1).status, 428);
  await review(save, true);
  await shown("Thresholds saved for future drives.");
  await panel.getByText(/^Saved locally · Next drive · high or higher · -70 dBm · repeat after 720 s/).waitFor();
  await panel.getByText(/^Active drive · medium or higher · -100 dBm/).waitFor();

  await field("Notice").selectOption({index: 1});
  await review(silence, true);
  await shown("Silenced until this drive ends.");
  await review(undo, true);
  await shown("No individual silence.");
  await field("Notice").selectOption({index: 0});
  await field("Silence for").selectOption("saved");
  await review(silence, false);
  await shown("Cancelled or refused. Reload drive alerts if the selection changed.");
  await review(silence, true);
  await shown("Silenced for this and future drives.");
  await shown("1 drive exclusions · 2 local silence entries");
  await review(undo, true);
  await shown("1 drive exclusions · 1 local silence entries");
  assert.equal(new Set(calls.filter(c => c.id === "driveAlerts.silence").map(c => c.data.notice)).size, 2);

  await defaults.press("Space");
  await replay.click();
  await panel.getByText(/^Default tones · Flock camera · caw, Axon body camera · siren/).waitFor();
  await defaults.uncheck();
  assert.ok(await reset.isHidden());
  await defaults.check();
  await replay.click();
  await reset.waitFor();
  await review(reset, false);
  await shown("Cancelled or refused. Reload drive alerts if the selection changed.");
  await panel.getByText(/^Saved locally .*1 custom assignments · 1 muted/).waitFor();
  await review(reset, true);
  await shown("Defaults restored. Past evidence kept.");
  await panel.getByText(/^Saved locally .*0 custom assignments · 0 muted/).waitFor();
  const parent = page.locator('section.notifications[aria-label="Notifications"]');
  await parent.getByText("Preferences loaded.").waitFor();
  assert.equal(await parent.getByLabel("Sound for Axon body camera").inputValue(), "");
  assert.ok(await parent.getByLabel("Flock camera", {exact: true}).isChecked());
  assert.equal(await parent.getByLabel("Mute Axon body camera").isChecked(), false);
  await page.reload();
  await shown("Drive preferences loaded.");
  assert.equal(await field("Repeat after (s)").inputValue(), "720");

  changeOnConfirm = true;
  await field("Signal floor (dBm)").fill("-61");
  await review(save, true);
  await shown("Cancelled or refused. Reload drive alerts if the selection changed.");
  assert.equal(calls.at(-1).status, 409);
  await send({input: "loss"});
  await button("Reload drive alerts").press("Enter");
  await shown("Incomplete input. 1 dropped, 0 errors. Returns are uncertain.");
  assert.equal(await field("Signal floor (dBm)").inputValue(), "-82");
  interrupt = true;
  await field("Repeat after (s)").fill("1800");
  await review(save, true);
  await shown("Change unconfirmed. Reload drive alerts before trying again.");
  assert.ok(await save.isDisabled());
  await button("Reload drive alerts").click();
  await shown("Drive preferences loaded.");
  assert.equal(await field("Repeat after (s)").inputValue(), "1800");
  const ids = await send({input: "trackers"});
  await page.reload();
  await shown("Drive preferences loaded.");
  const picker = field("Notice");
  assert.deepEqual(await picker.locator("option").evaluateAll(items =>
    items.map(item => [item.value, item.textContent.split(" · ")[0]])),
    [[ids[0], "Find My accessory"], [ids[1], "AirTag"]]);
  await picker.selectOption(ids[1]);
  assert.equal(await picker.inputValue(), ids[1]);
  for (const id of ["load", "save", "preview", "silence", "reset"]) {
    assert.ok(calls.some(c => c.id === "driveAlerts." + id && c.status === 200));
  }
});
