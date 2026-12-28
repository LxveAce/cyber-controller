"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const path = require("node:path");
const {open} = require("./panel-page.cjs");
const config = {server: "tests.workspace.scanner_shell", path: "/work/devices/scanner-nodes", hasTouch: true};
const press = (page, key) => page.locator('button[data-command="scanners.' + key + '"][data-offer]').first();
const table = (page, key) => page.locator('[data-path="scanners.list.' + key + '"]');
const confirm = page => page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true});

async function review(page, key, words) {
  await press(page, key).tap();
  await confirm(page).waitFor();
  assert.match(await page.locator("dialog[open]").textContent(), words);
  await confirm(page).tap();
}

async function ready(t) {
  const view = await open(t, config);
  const {page} = view;
  page.setDefaultTimeout(9000);
  const link = page.getByRole("link", {name: "Open Firmware jobs"});
  assert.equal(await link.getAttribute("href"), "/work/devices/firmware?pane=jobs");
  await view.tell("attach");
  await press(page, "open").waitFor();
  assert.equal(await link.count(), 0);
  await page.reload();
  await press(page, "open").waitFor();
  return view;
}

async function shots(page) {
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 800});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((node, value) => node.dataset.textSize = value, size);
      await page.screenshot({path: path.join(process.env.SCANNER_SHOTS, width + "-" + size + ".png")});
    }
  }
  await page.setViewportSize({width: 1280, height: 800});
  await page.locator("#workspace").evaluate(node => node.dataset.textSize = "normal");
}

test("a touch review, changed document, live details and a lost board", async t => {
  const view = await ready(t);
  const {page} = view;
  await review(page, "open", /Opens COM7/);
  const ports = table(page, "ports");
  await ports.getByText("Ready", {exact: true}).waitFor();
  await press(page, "list").tap();
  await press(page, "identify").waitFor();
  assert.ok(await press(page, "identify").isEnabled());
  if (process.env.SCANNER_SHOTS) await shots(page);
  const filter = ports.locator("input");
  await filter.fill("COM7");
  const sort = ports.locator("th button").first();
  await sort.tap();
  await press(page, "close").tap();
  await page.getByText(/The page changed\. Check the updated selection/).first().waitFor();
  assert.equal(await filter.inputValue(), "COM7");
  assert.equal(await sort.locator("..").getAttribute("aria-sort"), "ascending");
  assert.ok(await press(page, "identify").isVisible());
  await review(page, "close", /Closes COM7/);
  await page.getByText(/That board is no longer listed/).first().waitFor();
  await page.reload();
  await review(page, "open", /Opens COM7/);
  await press(page, "close").waitFor();
  await page.goto(view.origin + "/work/devices/health");
  await page.goto(view.origin + config.path);
  await press(page, "close").waitFor();
  await view.tell("unplug");
  await page.getByText("COM7 was closed or unplugged.", {exact: true}).waitFor();
  await press(page, "open").waitFor();
  assert.deepEqual(view.errors, []);
});

for (const width of [390, 1280]) {
  test("touch stops a board immediately and reviews its other controls at " + width, async t => {
    const view = await ready(t);
    const {page} = view;
    await page.setViewportSize({width, height: 800});
    await review(page, "open", /Opens COM7/);
    await press(page, "list").tap();
    await press(page, "stop").tap();
    await page.getByText(/stopped its sweep/).first().waitFor();
    const stops = view.invokes.filter(i => i.id === "scanners.stop");
    assert.deepEqual(stops.map(i => [i.status, i.decision]), [[200, null]]);
    await page.reload();
    await press(page, "list").tap();
    await press(page, "stop").evaluate(el => el.scrollIntoView({block: "center"}));
    if (process.env.SCANNER_SHOTS) {
      await page.screenshot({path: path.join(process.env.SCANNER_SHOTS, width + ".png")});
    }
    await review(page, "identify", /COM7/);
    await page.getByText(/blinks its light/).first().waitFor();
    await press(page, "restart").tap();
    await confirm(page).waitFor();
    await page.keyboard.press("Escape");
    assert.deepEqual(view.invokes.filter(i => i.id === "scanners.restart").map(i => i.status), [428]);
    await review(page, "make", /COM7/);
    await press(page, "pair").waitFor();
    await press(page, "pair").evaluate(el => el.scrollIntoView({block: "center"}));
    if (process.env.SCANNER_SHOTS) {
      await page.screenshot({path: path.join(process.env.SCANNER_SHOTS, width + "-hub.png")});
    }
    await review(page, "pair", /60 seconds/);
    await page.getByText(/Pairing opened/).first().waitFor();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(view.errors, []);
  });
}

for (const width of [390, 1280]) {
  test("touch handles a repeated request, relay refusal and folder check at " + width, async t => {
    const view = await ready(t);
    const {page} = view;
    await page.setViewportSize({width, height: 800});
    await review(page, "open", /Opens COM7/);
    await press(page, "close").waitFor();
    await page.reload();
    await review(page, "make", /COM7/);
    await review(page, "pair", /60 seconds/);
    await page.getByText(/Pairing opened/).first().waitFor();
    await view.tell("request");
    const picture = async (key, label) => {
      await press(page, key).evaluate(el => el.scrollIntoView({block: "center"}));
      if (process.env.SCANNER_SHOTS) {
        await page.screenshot({path: path.join(process.env.SCANNER_SHOTS, width + "-" + label + ".png")});
      }
    };
    await picture("admit", "request");
    await press(page, "admit").tap();
    await confirm(page).waitFor();
    assert.match(await page.locator("dialog[open]").textContent(), /0a0b0c0d0e0f.*a1b2c3d4e5f6/);
    await view.tell("request");
    await confirm(page).tap();
    await page.getByText(/The hub accepted the request/).first().waitFor();
    await view.tell("member");
    await picture("check", "member");
    await review(page, "check", /0a0b0c0d0e0f/);
    await page.getByText(/The hub did not pass it on. The hub is busy/).first().waitFor();
    await review(page, "check", /0a0b0c0d0e0f/);
    await page.getByText(/The board answered/).first().waitFor();
    await review(page, "forget", /does not clear pairing/);
    await page.getByText(/The hub forgot the board/).first().waitFor();
    await review(page, "unpair", /must rejoin/);
    await press(page, "make").waitFor();
    assert.ok(await press(page, "unpair").isEnabled());
    await review(page, "make", /COM7/);
    await press(page, "pair").waitFor();
    const folder = page.locator('input[data-field="folder"]');
    const sample = path.resolve(path.parse(process.cwd()).root, "offline", "sample-builds");
    await folder.fill(sample);
    await page.locator('button[data-command="scanners.folder"]').tap();
    await page.getByText("The sample files match.", {exact: true}).waitFor();
    assert.equal(await folder.inputValue(), "");
    assert.doesNotMatch(await page.locator("body").textContent(), /sample-builds/);
    const statuses = key => view.invokes.filter(i => i.id === "scanners." + key).map(i => i.status);
    assert.deepEqual(statuses("admit"), [428, 200]);
    assert.deepEqual(statuses("check"), [428, 409, 428, 200]);
    assert.deepEqual(statuses("forget"), [428, 200]);
    assert.deepEqual(statuses("folder"), [200]);
    assert.deepEqual(view.errors, []);
  });
}

test("menus and palette explain missing scanner choices without sending", async t => {
  const view = await open(t, config);
  const {page} = view;
  await page.getByRole("link", {name: "Open Firmware jobs"}).waitFor();
  for (const [key, label, hint] of [
    ["identify", /^Identify/, "Boards and ports: Choose one from a result."],
    ["admit", /^Admit/, "Radio hub: Choose one from a result."],
    ["folder", /^Check folder/, "Use the Check scanner firmware panel to send this."]
  ]) {
    await page.locator(".palette-trigger").click();
    const search = page.locator(".ws-palette input");
    await search.fill("scanners." + key);
    const option = page.locator(".palette-option[aria-selected=true]");
    assert.ok((await option.innerText()).includes(hint));
    assert.ok(await option.isDisabled());
    await search.press("Enter");
    await page.keyboard.press("Escape");
    await page.keyboard.press("F10");
    for (const name of ["Tools", "Devices", "Scanner nodes"]) {
      await page.getByRole("menuitem", {name, exact: true}).focus();
      await page.keyboard.press("Enter");
    }
    const item = page.getByRole("menuitem", {name: label});
    assert.equal(await item.getAttribute("aria-description"), hint);
    assert.ok(await item.isDisabled());
    await item.focus();
    await page.keyboard.press("Enter");
    await page.keyboard.press("F10");
    assert.equal(await confirm(page).count(), 0);
    assert.ok(!view.invokes.some(i => i.id === "scanners." + key));
  }
  assert.deepEqual(view.errors, []);
});

async function tabTo(page, target) {
  await target.waitFor();
  for (let n = 0; n < 120; n++) {
    if (await target.evaluate(el => el === document.activeElement)) {
      assert.ok(await target.evaluate(el => {
        const r = el.getBoundingClientRect();
        return r.top < innerHeight && r.bottom > 0 && r.left < innerWidth && r.right > 0;
      }));
      return;
    }
    await page.keyboard.press("Tab");
  }
  assert.fail("Cannot tab to " + target);
}

test("keyboard on a narrow screen", async t => {
  const view = await ready(t);
  const {page} = view;
  await page.setViewportSize({width: 360, height: 800});
  const ports = table(page, "ports");
  await tabTo(page, ports.locator("tbody tr[data-path]").first());
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Enter");
  await tabTo(page, confirm(page));
  await page.keyboard.press("Enter");
  await press(page, "close").waitFor();
  assert.ok(await ports.evaluate(el => el.contains(document.activeElement)), "focus returns to Ports");
  const boards = table(page, "boards");
  await tabTo(page, boards.locator("tbody tr[data-path]").first());
  await page.keyboard.press("Enter");
  await press(page, "identify").waitFor();
  await tabTo(page, press(page, "stop"));
  await page.keyboard.press("Enter");
  await page.getByText(/stopped its sweep/).first().waitFor();
  for (const table of [ports, boards]) {
    const scroll = table.locator(".ct-scroll");
    await scroll.evaluate(el => { el.scrollLeft = el.scrollWidth; });
    assert.ok(await scroll.evaluate(el => {
      const r = el.getBoundingClientRect();
      return ["td", "td button"].every(selector => {
        const cell = el.querySelector("tr[data-path] " + selector).getBoundingClientRect();
        return cell.left >= r.left && cell.right <= r.right;
      });
    }));
  }
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const close = async () => {
    await tabTo(page, ports.locator("tbody tr[data-path]").first());
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("Enter");
  };
  await close();
  await page.getByText(/The page changed/).first().waitFor();
  await close();
  await tabTo(page, confirm(page));
  await page.keyboard.press("Enter");
  await press(page, "open").waitFor();
  assert.deepEqual(view.errors, []);
});


const choice = page => page.locator('select[data-offer="scanners.list.boards.pick"]');
const nameField = page => page.locator('[data-field="name"]').first();
const save = page => page.locator('button[data-command="scanners.save"]:not([data-offer])').first();

test("names, light replies and undo follow the selected board", async t => {
  const view = await ready(t);
  const {page} = view;
  await review(page, "open", /Opens COM7/);
  await press(page, "close").waitFor();
  await view.tell("duplicate");
  await page.reload();
  const board = choice(page);
  const name = nameField(page);
  await board.selectOption("a1b2c3d4e5f6");
  await name.fill("West");
  await save(page).tap();
  await confirm(page).waitFor();
  assert.match(await page.locator("dialog[open]").textContent(), /Another board has this name: 0a0b0c0d0e0f/);
  await confirm(page).tap();
  const row = table(page, "boards").locator('tr[data-path$=".a1b2c3d4e5f6"]');
  await row.getByText("West", {exact: true}).waitFor();
  assert.equal(await name.inputValue(), "West");
  await name.fill("half");
  await board.selectOption("0a0b0c0d0e0f");
  await row.locator('button[data-command="scanners.list"]').tap();
  const light = page.locator('button[data-command="scanners.light"]').filter({hasText:"GPIO 28"});
  await light.tap();
  await confirm(page).waitFor();
  assert.match(await page.locator("dialog[open]").textContent(), /by cable on COM7/);
  await confirm(page).tap();
  await light.locator("xpath=ancestor::tr").getByText("Saved", {exact: true}).waitFor();
  await view.tell("refuse");
  await review(page, "light", /by cable/);
  await page.getByText(/The board cannot use that pin/).first().waitFor();
  assert.ok(await light.locator("xpath=ancestor::tr").getByText("Saved", {exact: true}).isVisible());
  await review(page, "remove", /Removes the name/);
  await review(page, "restore", /with the settings it had/);
  await row.getByText("West", {exact: true}).waitFor();
  assert.equal(await name.inputValue(), "half");
  assert.deepEqual(view.errors, []);
});


test("keys alone choose a board, save its name, set a light and undo removal", async t => {
  const view = await ready(t);
  const {page} = view;
  await page.setViewportSize({width: 360, height: 800});
  const key = value => page.keyboard.press(value);
  const accept = async () => {
    await key("Enter");
    await tabTo(page, confirm(page));
    await key("Enter");
  };
  await tabTo(page, table(page, "ports").locator("tbody tr[data-path]").first());
  await key("ArrowRight");
  await accept();
  await press(page, "close").waitFor();
  await press(page, "list").waitFor();
  await tabTo(page, choice(page));
  await key("ArrowDown");
  await tabTo(page, nameField(page));
  await page.keyboard.type("North");
  await tabTo(page, save(page));
  await key("Enter");
  await page.getByText(/The page changed/).first().waitFor();
  await tabTo(page, save(page));
  await accept();
  const board = table(page, "boards").locator("tbody tr[data-path]").first();
  await board.getByText("North", {exact: true}).waitFor();
  await tabTo(page, board);
  await key("Enter");
  const lights = table(page, "detail.lights");
  await tabTo(page, lights.locator("tbody tr[data-path]").first());
  await key("ArrowDown");
  await key("ArrowRight");
  await accept();
  await lights.getByText("Saved", {exact: true}).waitFor();
  await tabTo(page, press(page, "remove"));
  await accept();
  await tabTo(page, press(page, "restore"));
  await accept();
  await board.getByText("North", {exact: true}).waitFor();
  assert.deepEqual(view.errors, []);
});
