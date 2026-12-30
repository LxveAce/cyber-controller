"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");

const origin = "https://workspace.invalid";
const path = "/work/devices/os-images";

function flask(t) {
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_disks"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const closed = once(child, "close");
  t.after(async () => {
    child.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  let queue = Promise.resolve();
  return message => {
    queue = queue.then(async () => {
      child.stdin.write(JSON.stringify(message) + "\n");
      const line = await lines.next();
      assert.equal(line.done, false);
      return JSON.parse(line.value);
    });
    return queue;
  };
}

test("the signed-in disk page sends one read per selection and shows the actual result first",
  async t => {
    const {chromium} = require("playwright-core");
    const browser = await chromium.launch({channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
    t.after(() => browser.close());
    const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 800}});
    page.setDefaultTimeout(8000);
    const client = flask(t);
    const posts = [];
    const errors = [];
    let registry;
    page.on("pageerror", error => errors.push(error.message));
    await require("./workspace-route.cjs")(page, origin, async route => {
      const request = route.request();
      const url = new URL(request.url());
      const describe = url.pathname === "/api/work/describe" && url.search === "?page=os-images" &&
        request.method() === "GET";
      if (url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
          describe || [path, "/api/work/commands", "/api/work/invoke"].includes(url.pathname))) {
        errors.push(url.pathname);
        return route.abort();
      }
      const headers = request.headers();
      const reply = await client({path: describe ? url.pathname + url.search : url.pathname, method: request.method(),
        headers, data: request.postData()});
      if (url.pathname === "/api/work/commands") registry = JSON.parse(reply.body);
      if (request.method() === "POST") {
        posts.push({event: request.postDataJSON(), headers, status: reply.status,
          body: JSON.parse(reply.body)});
      }
      await route.fulfill(reply);
    });

    await page.goto(origin + path);
    await page.getByText("No kept images.", {exact: true}).waitFor();
    assert.deepEqual(posts.map(post => post.event.id), ["os-images.kept"]);
    assert.equal(posts[0].status, 200);
    posts.length = 0;
    const list = page.getByRole("button", {name: "List local images", exact: true});
    const inspect = page.getByRole("button", {name: "Inspect partitions", exact: true});
    const raw = page.locator(".work-results pre");
    const images = page.getByLabel("Image file", {exact: true});
    const targets = page.getByLabel("Compare with", {exact: true});
    const partitions = page.getByRole("table", {name: "Partitions"});
    await list.waitFor();
    const status = page.getByRole("button", {name: "Check OS work status"});
    for (const button of [inspect, status]) {
      assert.equal(await button.isDisabled(), true);
      assert.match(await button.getAttribute("title"), /List local images/);
    }
    const boot = await page.evaluate(() =>
      JSON.parse(document.querySelector("#workspace-config").textContent)[0]);

    async function keyboard(id) {
      await page.locator("main").focus();
      await page.keyboard.press("Control+k");
      const search = page.getByRole("combobox", {name: "Find a page or command"});
      await search.fill(id);
      await search.press("Enter");
    }

    async function check(count, id) {
      assert.equal(posts.length, count);
      const {event, headers, status, body} = posts.at(-1);
      assert.equal(status, 200);
      assert.equal(event.id, id);
      assert.equal(headers["x-csrf-token"], boot.csrf);
      assert.equal(event.documentId, boot.documentId);
      assert.equal(event.revision, boot.revision);
      assert.equal(event.registryRevision, registry.revision);
      assert.deepEqual(JSON.parse(await raw.textContent()), body.result);
      return body.result;
    }

    await keyboard("os-images.choices");
    await images.locator("option").filter({hasText: "beta.img"}).waitFor({state: "attached"});
    const choices = await check(1, "os-images.choices");
    assert.equal(choices.images.length, 2);
    assert.match(await inspect.getAttribute("title"), /Choose an image/);
    assert.match(await status.getAttribute("title"), /Choose an OS work/);
    await images.selectOption(choices.images[0].ref);
    assert.equal(await inspect.getAttribute("title"), "");
    const capacity = page.getByLabel("Capacity (bytes)", {exact: true});
    await capacity.fill("-1");
    assert.equal(await inspect.isDisabled(), true);
    assert.match(await inspect.getAttribute("aria-description"), /positive whole number/);
    await capacity.fill("");
    await targets.selectOption(choices.targets[0].ref);
    await keyboard("os-images.inspect");
    await partitions.getByRole("cell", {name: "3", exact: true}).first().waitFor();
    const first = await check(2, "os-images.inspect");
    assert.equal(first.layout.partitions[0].last_lba, 3);
    assert.equal(first.fits, true);
    assert.equal(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
      document.querySelector('[aria-label="Partitions"]')) & Node.DOCUMENT_POSITION_FOLLOWING)), true);

    await images.selectOption(choices.images[1].ref);
    assert.equal(await raw.textContent(), "");
    assert.equal(await partitions.count(), 0);
    await inspect.press("Enter");
    await partitions.getByRole("cell", {name: "7", exact: true}).first().waitFor();
    const second = await check(3, "os-images.inspect");
    assert.equal(second.layout.partitions[0].last_lba, 7);
    assert.equal(second.fits, false);
    await page.getByText(/1,024 bytes over capacity/).waitFor();
    assert.equal(await inspect.count(), 1);
    assert.equal(await page.locator("dialog[open]").count(), 0);
    const proof = process.env.WIRE_DISKS_PROOF;
    const screenshot = proof && await page.screenshot();

    await page.evaluate(() => { document.body.dataset.theme = "light"; });
    await page.getByLabel("OS work", {exact: true}).selectOption(choices.work[0]);
    assert.equal(await status.getAttribute("title"), "");
    await status.click();
    await page.getByText(/Image verification · unverified/).waitFor();
    const work = await check(4, "os-images.work-status");
    assert.equal(work.status.preview.confirmation, "[withheld]");
    assert.doesNotMatch(await page.locator("body").innerText(), /private-/);
    await page.setViewportSize({width: 640, height: 600});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);

    const end = page.locator("#document [data-end]");
    const facts = page.locator("#document [data-end-facts]");
    async function report(fields, generation = work.generation) {
      await page.locator("#document").evaluate((host, detail) => {
        host.dispatchEvent(new CustomEvent("result", {detail}));
      }, {generation, status: {terminal: true, work_id: choices.work[0], message: "[withheld]", ...fields}});
    }
    await report({phase: "success"});
    assert.equal(await end.count(), 1, "one public OS result");
    assert.equal(await end.textContent(), "Write reported. Contents unverified.");
    assert.match(await facts.textContent(), /success/);
    await report({phase: "failure", reason: "The image is unavailable."});
    assert.equal(await end.textContent(), "The image is unavailable.");
    await report({phase: "failure", may_be_incomplete: true});
    assert.equal(await end.textContent(), "Drive state unknown. Check the drive before use.");
    assert.match(await facts.textContent(), /drive may be incomplete/i);
    await report({phase: "success"}, work.generation - 1);
    assert.equal(await end.textContent(), "Drive state unknown. Check the drive before use.");
    assert.doesNotMatch(await end.innerText(), /withheld|private-/);
    assert.match(await page.locator("#document").innerText(), /WRITES · ERASES/);
    const changed = {documentId: boot.documentId, revision: boot.revision + 1};
    assert.equal(await page.evaluate(next => workspace.update(next), changed), true);
    assert.equal(await raw.textContent(), "");
    assert.equal(await inspect.isDisabled(), true);
    const stale = page.waitForResponse(response => response.url().endsWith("/api/work/invoke") &&
      response.request().postDataJSON().id === "os-images.choices");
    await list.click();
    assert.equal((await stale).status(), 409);
    await page.getByText(/Refused\. The document changed/).first().waitFor({state: "attached"});
    assert.deepEqual(posts.slice(4).map(post => [post.event.id, post.status]).sort(),
      [["os-images.choices", 409], ["os-images.kept", 200]]);
    assert.equal(await raw.textContent(), "");
    await page.evaluate(() => workspace.destroy());
    assert.equal(await list.count(), 0);
    await page.keyboard.press("Control+k");
    assert.equal(await page.getByRole("combobox", {name: "Find a page or command"}).count(), 0);
    assert.equal(posts.length, 6);
    assert.deepEqual(errors, []);
    if (proof) await writeFile(proof, screenshot);
  });
