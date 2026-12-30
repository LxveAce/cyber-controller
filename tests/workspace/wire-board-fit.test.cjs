"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {createHash} = require("node:crypto");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");
const {bindings} = require("../../src/ui/web/workspace/handlers/wire_board_fit.json");
const extension = require("../../src/ui/web/workspace/pages/devices/firmware/wire-board-fit.json");

const command = "firmware.boardFit";
const path = "/work/devices/firmware";
const invoke = "/api/work/invoke";
const origin = "https://workspace.invalid";
const digest = text => createHash("sha256").update(text).digest("hex");

test("one production read replaces only the preview catalogue", () => {
  assert.deepEqual(extension.replaces, {[command]: "firmware.catalog"});
  const [item] = extension.commands;
  assert.deepEqual(item.dangerClass, ["READ"]);
  assert.equal(item.confirmation, "none");
  assert.deepEqual(bindings, [{scope: "firmware", id: command, handler: item.handler,
    classes: item.dangerClass, freeText: Object.keys(item.requestSchema)}]);
});

function client(t) {
  const windows = process.platform === "win32";
  const child = spawn(windows ? "py" : "python3",
    [...(windows ? ["-3.12"] : []), "-m", "tests.workspace.test_wire_board_fit"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(child, "close");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    child.stdin.end();
    assert.deepEqual(await closed, [0, null]);
  });
  return async data => {
    child.stdin.write(JSON.stringify(data) + "\n");
    const reply = await lines.next();
    assert.equal(reply.done, false, "Flask client exited");
    return JSON.parse(reply.value);
  };
}

async function menu(page) {
  await page.keyboard.press("F10");
  for (const name of ["Tools", "Devices", "Firmware", "Inspect firmware"]) {
    await page.getByRole("menuitem", {name, exact: true}).focus();
    await page.keyboard.press("Enter");
  }
}

test("signed-in keyboard and form reads share one handler and render real evidence first",
  {timeout: 60000}, async t => {
    const browser = await chromium.launch({channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
    t.after(() => browser.close());
    const request = client(t);
    const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 900}});
    page.setDefaultTimeout(12000);
    const posts = [];
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await require("./workspace-route.cjs")(page, origin, async route => {
      const req = route.request();
      const url = new URL(req.url());
      const pagePath = url.pathname + url.search;
      const describe = pagePath === "/api/work/describe?page=firmware" && req.method() === "GET";
      if (url.origin !== origin || !(describe || (!url.search && url.pathname.startsWith("/work/assets/")) ||
          [path, "/api/work/commands", invoke].includes(pagePath))) {
        errors.push(url.pathname);
        return route.abort();
      }
      const body = req.postData();
      const {calls, engine, ...response} = await request({path: pagePath, headers: req.headers(), body});
      if (describe) assert.equal(response.status, 200);
      if (body) posts.push({event: JSON.parse(body), calls, engine, status: response.status,
        result: JSON.parse(response.body).result});
      await route.fulfill(response);
    });

    await page.goto(origin + path);
    // Replies are tables first; the raw reply is behind the Raw toggle.
    await page.locator(".ws-raw-toggle").click();
    const raw = page.locator('.work-results pre[aria-label="Result"]');
    const button = page.getByRole("button", {name: "Inspect firmware", exact: true});
    const source = page.getByRole("combobox", {name: "Inspect", exact: true});
    const table = page.getByRole("table", {name: "Board manifests"});
    const profile = page.getByRole("combobox", {name: "Profile", exact: true});
    await profile.waitFor();
    assert.equal(posts.length, 1);
    assert.equal(posts[0].calls, 0);
    assert.deepEqual(JSON.parse(await raw.textContent()), posts[0].result);
    assert.match(await raw.textContent(), /\[withheld\]/);
    // The only list of the workspace that has a firmware for an SD card is this one.
    for (const name of ["M5Gotchi", "MinigotchiV3", "Pwnagotchi"]) {
      assert.equal(await profile.locator("option", {hasText: name}).textContent(),
        name + " · lab-only");
      await profile.selectOption(name);
      assert.equal(await page.locator(".fw-body .ws-danger").textContent(), "lab-only", name);
    }
    const row = posts[0].result.catalogue.rows.find(item => item.danger);
    await profile.selectOption(row.name);
    assert.equal(await page.locator(".fw-body .ws-danger").textContent(), row.danger);
    await source.selectOption("manifests");
    async function fillPair(board) {
      const [main] = board.images;
      const fields = {"Board ID": board.board_id, Revision: board.revision, Display: board.display,
        "main chip": main.chip, "main release ID": main.release_id, "main version": main.version,
        "main SHA-256": main.sha256};
      for (const side of ["Reference", "Candidate"]) {
        for (const [name, value] of Object.entries(fields)) {
          await table.getByLabel(side + " " + name, {exact: true}).fill(value);
        }
      }
    }
    await fillPair({board_id: "board-a", revision: "A", display: "panel-1", images: [
      {chip: "chip-a", release_id: "display", version: "1.0", sha256: digest("sample screen")}
    ]});

    async function verify(count, verdict) {
      await raw.filter({hasText: '"verdict": "' + verdict + '"'}).waitFor();
      assert.equal(posts.length, count + 1);
      const last = posts.at(-1);
      assert.equal(last.event.id, command);
      assert.equal(last.calls, count);
      assert.equal(last.status, 200);
      const {release, ...actual} = JSON.parse(await raw.textContent());
      assert.deepEqual(actual, last.engine);
      assert.deepEqual(release, last.result.release);
      assert.equal(await raw.evaluate(node => node.getBoundingClientRect().bottom <=
        document.querySelector(".fw-page").getBoundingClientRect().top), true);
    }

    await menu(page);
    await verify(1, "manifest_match");
    await table.getByLabel("Candidate Revision").fill("B");
    await table.getByLabel("Candidate main chip").fill("chip-b");
    await table.getByLabel("Candidate main SHA-256").fill(digest("different image"));
    assert.equal(await table.getByText("match", {exact: true}).count(), 0);
    await button.click();
    await verify(2, "conflict");
    assert.equal(await table.getByText("conflict", {exact: true}).count(), 3);
    assert.notDeepEqual(posts[1].event.request, posts[2].event.request);
    assert.equal(await page.getByRole("button", {name: "Flash", exact: true}).count(), 0);
    if (process.env.WIRE_BOARD_FIT_PROOF) await page.screenshot({path: process.env.WIRE_BOARD_FIT_PROOF});

    await source.selectOption("dragon");
    await table.getByLabel("Candidate Display").fill("");
    await button.click();
    await raw.filter({hasText: "Dragon Detector"}).waitFor();
    await verify(3, "conflict");
    assert.equal(await table.getByText("missing", {exact: true}).count(), 1);
    const published = await request({published: true});
    await source.selectOption("skid");
    await fillPair(published.board);
    await page.getByLabel("Published image URL").fill(published.url);
    await button.click();
    await verify(4, "manifest_match");
    assert.deepEqual(posts.at(-1).result.release.profile, published.profile);
    await table.getByLabel("Candidate main SHA-256").fill(digest("different image"));
    await button.click();
    await verify(5, "conflict");
    assert.match(posts.at(-1).result.release.unavailable, /SHA-256/);
    await request({changeSelection: true});
    await menu(page);
    await page.locator("#command-announcement").filter({hasText: /Refused.*selection changed/})
      .waitFor({state: "attached"});
    assert.equal(posts.length, 7);
    assert.equal(posts.at(-1).status, 409);
    assert.equal(posts.at(-1).calls, 5);
    await button.evaluate(node => {
      window.workspace.destroy();
      node.click();
    });
    assert.equal(await table.count(), 0);
    assert.equal(posts.length, 7);
    assert.deepEqual(errors, []);
  });
