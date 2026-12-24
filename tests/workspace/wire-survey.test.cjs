"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const command = "wifi.channelSummary";
const title = "Summarize saved channels";

test("the Wi-Fi picker and palette use one saved survey per summary", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_survey"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    child.stdin.end();
    await browser.close();
    assert.equal((await exit)[0], 0);
  });
  const page = await browser.newPage({offline: true, serviceWorkers: "block",
    viewport: {width: 1360, height: 1440}});
  page.setDefaultTimeout(10000);
  page.setDefaultNavigationTimeout(60000);
  const origin = "http://localhost";
  const calls = [], errors = [];
  let stale = false;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/scan/wifi", "/api/work/commands", "/api/work/invoke"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const body = request.postData();
    const event = body && JSON.parse(body);
    if (event) assert.equal(request.method(), "POST");
    child.stdin.write(JSON.stringify({path, headers: request.headers(), body,
      stale: stale && event?.id === command}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "The signed-in test client exited");
    const response = JSON.parse(line.value);
    if (event?.id === command) {
      calls.push({event, status: response.status, reply: JSON.parse(response.body)});
    }
    await route.fulfill(response);
  });

  await page.goto(origin + "/work/scan/wifi");
  const wifi = page.getByRole("region", {name: "Wi-Fi", exact: true});
  const survey = wifi.getByRole("combobox", {name: "Survey", exact: true});
  const panel = page.getByRole("region", {name: "Saved channel distribution"});
  const button = panel.getByRole("button", {name: title, exact: true});
  const table = panel.getByRole("table", {name: "Share of saved access points"});
  const raw = page.locator("#work-raw");

  async function verify(index, channels, dropped) {
    await table.waitFor();
    assert.equal(calls.length, index + 1);
    const {event, status, reply} = calls[index];
    assert.equal(status, 200);
    assert.deepEqual(event.request, {runId: await survey.inputValue()});
    assert.equal(event.revision, reply.revision);
    assert.equal(reply.result.runId, event.request.runId);
    assert.deepEqual(reply.result.channels, channels);
    assert.equal(reply.result.unknown, 1);
    assert.equal(reply.result.dropped, dropped);
    assert.deepEqual(reply.result.withheld, ["network names", "hardware addresses"]);
    assert.deepEqual(JSON.parse(await raw.textContent()), reply.result);
    assert.doesNotMatch(await raw.textContent(), /Sample|02:00:/);
    assert.ok((await panel.innerText()).includes(reply.result.runId));
    const rows = await table.locator("tbody tr").evaluateAll(nodes =>
      nodes.map(row => [...row.cells].slice(0, 3).map(cell => cell.textContent)));
    assert.deepEqual(rows, Object.entries({...channels, Unknown: 1}).map(([key, n]) =>
      [key, String(n), (100 * n / reply.result.accessPoints).toFixed(1) + "%"]));
  }

  await wifi.getByText("Sample 2", {exact: true}).first().waitFor();
  await button.waitFor();
  assert.equal(await button.count(), 1);
  assert.ok(await button.isEnabled());
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", {name: "Find a page or command"}).fill(title);
  await page.keyboard.press("Enter");
  await verify(0, {"6": 2}, 2);
  assert.ok(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector('[aria-label="Saved channel distribution"]')) & Node.DOCUMENT_POSITION_FOLLOWING)));
  const toggle = page.locator(".work-results").getByRole("button", {name: "Raw", exact: true});
  await toggle.click();
  await raw.waitFor();
  assert.deepEqual(JSON.parse(await raw.innerText()), calls[0].reply.result);
  await toggle.click();

  await survey.press("ArrowDown");
  await table.waitFor({state: "hidden"});
  await wifi.getByText("Sample 0", {exact: true}).first().waitFor();
  await button.press("Enter");
  await verify(1, {"1": 1, "11": 2, "36": 1}, 0);
  assert.notEqual(calls[0].event.request.runId, calls[1].event.request.runId);
  assert.match(await panel.innerText(), /Survey interrupted. Board state unknown/);
  await panel.scrollIntoViewIfNeeded();
  if (process.env.SURVEY_PROOF) await page.screenshot({path: process.env.SURVEY_PROOF});
  await page.setViewportSize({width: 420, height: 800});
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
  assert.ok(await table.evaluate(node => node.clientWidth <= node.parentElement.clientWidth &&
    [...node.rows].every(row => row.offsetHeight <= 44)));

  stale = true;
  await button.press("Enter");
  await panel.getByText(/Summary unavailable/).waitFor();
  assert.deepEqual(calls.map(call => call.status), [200, 200, 409]);
  assert.match(calls[2].reply.error, /document changed/);
  assert.equal(await table.count(), 0);
  assert.deepEqual(JSON.parse(await raw.textContent()), calls[1].reply.result);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  assert.deepEqual(errors, []);
});
