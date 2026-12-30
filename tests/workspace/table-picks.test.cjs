"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");

function setup() {
  const key = {name: "key", type: "key", hidden: true};
  const of = record(field("name", "string"), field("value", "integer", {unit: "ms"}),
    field("open", "offer"), field("job", "run"));
  window.start = () => mount([command("read", [{name: "page", type: "integer", nullable: true}],
    {type: "list", of}), command("open", [key]), command("stop", [key])]);
  start();
  window.item = i => ({id: String(i), name: "Item " + i, value: -i,
    open: {...offer("open", {key: String(i)}, "Open"), select: true, current: i === 0}});
  window.draw = (rows, page = 1) => answer("read", {state: "done", result: rows}, {page});
  draw([item(0), item(1), item(2)]);
  window.copy = () => {
    const clipboardData = new DataTransfer();
    const event = new ClipboardEvent("copy", {bubbles: true, cancelable: true, clipboardData});
    document.activeElement.dispatchEvent(event);
    return [event.defaultPrevented, clipboardData.getData("text/plain")];
  };
  window.respond = () => ({state: "lost"});
}

const toggle = page => page.getByRole("button", {name: "Pick rows", exact: true});
const copyButton = page => page.getByRole("button", {name: /^Copy picked/});
const row = (page, id) => page.locator("tr[data-path='read." + id + "']");
const mark = (page, id) => row(page, id).getByRole("checkbox");
const copy = page => page.evaluate(() => copy());

test("picking table rows", async t => {
  const check = await fixture(t, setup);

  await check("5,000 rows, two picks, one current choice and a local sort", async page => {
    assert.equal(await toggle(page).count(), 1);
    await page.evaluate(() => draw(Array.from({length: 5000}, (_, i) => item(i))));
    await toggle(page).click();
    assert.equal(await toggle(page).getAttribute("aria-pressed"), "true");
    await mark(page, 0).click();
    assert.ok(await row(page, 0).evaluate(tr => tr === document.activeElement));
    assert.equal(await mark(page, 0).getAttribute("tabindex"), "-1");
    assert.equal(await row(page, 0).getAttribute("aria-selected"), "true");
    await page.keyboard.press("End");
    await page.keyboard.press("Space");
    assert.ok(await mark(page, 4999).isChecked());
    assert.equal(await row(page, 4999).getAttribute("aria-selected"), "false");
    await row(page, 0).waitFor({state: "detached"});
    assert.equal(await copyButton(page).innerText(), "Copy picked (2)");
    assert.deepEqual(await copy(page), [true, "Item 0\t0 ms\nItem 4999\t-4999 ms"]);
    await page.locator("th button").nth(1).click();
    await page.getByRole("searchbox").focus();
    await page.keyboard.press("Tab");
    assert.equal(await page.locator("th button:focus").count(), 1);
    await page.keyboard.press("Tab");
    assert.equal(await page.locator("tbody [tabindex='0']").count(), 1);
    assert.deepEqual(await copy(page), [true, "Item 4999\t-4999 ms\nItem 0\t0 ms"]);
    await page.keyboard.press("End");
    assert.ok(await mark(page, 0).isChecked());
    assert.equal(await row(page, 0).getAttribute("data-current"), "true");
    assert.ok(await page.locator("tbody tr").count() <= 60);
    await page.getByRole("searchbox").fill("Item 4999");
    assert.equal(await copyButton(page).innerText(), "Copy picked (1)");
    await page.getByRole("searchbox").fill("");
    await row(page, 0).focus();
    assert.ok(!await mark(page, 0).isChecked());
    assert.deepEqual(await copy(page), [true, "Item 4999\t-4999 ms"]);
    await toggle(page).click();
    assert.equal(await toggle(page).getAttribute("aria-pressed"), "false");
    assert.equal(await page.locator("tbody input").count(), 0);
    assert.equal(await copyButton(page).count(), 0);
    assert.deepEqual(await page.evaluate(() => sent), []);
  }, {width: 1280});

  await check("held order uses fresh values and drops gone rows immediately", async page => {
    assert.equal(await toggle(page).count(), 1);
    await toggle(page).click();
    for (const i of [0, 1, 2]) await mark(page, i).click();
    await page.evaluate(() => draw([item(2), {...item(0), name: "New"}]));
    assert.equal(await page.locator(".ct-gone").count(), 1);
    assert.equal(await mark(page, 1).count(), 0);
    assert.deepEqual(await copy(page), [true, "New\t0 ms\nItem 2\t-2 ms"]);
    await page.clock.runFor(10001);
    assert.deepEqual(await copy(page), [true, "Item 2\t-2 ms\nNew\t0 ms"]);
    await page.evaluate(() => draw([item(2), item(0)], 2));
    assert.equal(await copyButton(page).count(), 0);
    assert.equal(await page.locator("tbody :checked").count(), 0);
    await mark(page, 0).click();
    await page.evaluate(() => { panel.unmount(); start(); draw([item(0)]); });
    assert.equal(await toggle(page).getAttribute("aria-pressed"), "false");
    assert.equal(await copyButton(page).count(), 0);
  });

  await check("both sides of an ambiguous ID and positional rows expire at the next reply", async page => {
    assert.equal(await toggle(page).count(), 1);
    await toggle(page).click();
    await mark(page, 1).click();
    await page.evaluate(() => draw([item(1), {...item(1), name: "Second"}, {name: "No ID"}, item(0)]));
    assert.equal(await copyButton(page).count(), 0);
    await page.clock.runFor(10001);
    const marks = page.locator("tbody input");
    assert.equal(await marks.count(), 4);
    for (let i = 0; i < 4; i++) {
      await marks.nth(i).click();
      assert.equal(await page.locator("tbody :checked").count(), i + 1);
    }
    assert.equal(await copyButton(page).innerText(), "Copy picked (4)");
    assert.deepEqual(await copy(page), [true, "Item 1\t-1 ms\nSecond\t-1 ms\nNo ID\t\nItem 0\t0 ms"]);
    assert.match(await page.locator(".cc-table [data-message]").textContent(), /row changed/);
    await page.evaluate(() => draw([item(1), item(2), {name: "New position"}, item(0)]));
    assert.equal(await copyButton(page).innerText(), "Copy picked (1)");
    await row(page, 0).focus();
    assert.deepEqual(await copy(page), [true, "Item 0\t0 ms"]);
    assert.ok(await mark(page, 0).isChecked());
    assert.deepEqual(await page.evaluate(() => sent), []);
  });

  await check("mouse, touch and keyboard leave row navigation, offers and STOP intact", async page => {
    assert.equal(await toggle(page).count(), 1);
    await page.evaluate(() => draw([{...item(0), job: {$run: "one", state: "Running", stop: offer("stop", {key: "one"})}}, item(1)]));
    await toggle(page).click();
    await mark(page, 0).dblclick();
    assert.ok(!await mark(page, 0).isChecked());
    await mark(page, 1).tap();
    assert.ok(await mark(page, 1).isChecked());
    await mark(page, 1).tap();
    assert.ok(!await mark(page, 1).isChecked());
    await page.keyboard.press("ArrowUp");
    assert.ok(await row(page, 0).evaluate(tr => document.activeElement === tr));
    assert.deepEqual(await page.evaluate(() => sent), []);
    await page.keyboard.press("Enter");
    await row(page, 1).locator("td").first().dblclick({position: {x: 40, y: 10}});
    await row(page, 0).locator("button").click();
    await page.locator(".ct-runs button").click();
    assert.deepEqual(await page.evaluate(() => sent.map(({id, request}) => [id, request.key])),
      [["open", "0"], ["open", "1"], ["open", "0"], ["stop", "one"]]);
  }, {realClock: true, width: 900});

  for (const [width, density] of [[320, "compact"], [640, "touch"]]) {
    for (const input of ["mouse", "touch"]) {
      await check(input + " double press keeps the same checkbox at " + width, async page => {
        await page.evaluate(density => {
          host.dataset.density = density;
          const rows = [item(0), item(1), item(2)];
          rows[1].open.label = "Open this item ".repeat(24);
          draw(rows);
          window.hits = [];
          host.querySelector("tbody").addEventListener("click", event => {
            hits.push([event.target.tagName, event.target.closest("tr").dataset.path]);
          });
        }, density);
        await toggle(page).click();
        assert.equal(await copyButton(page).count(), 0);
        const rect = await mark(page, 1).boundingBox();
        const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
        if (input === "mouse") await page.mouse.dblclick(x, y);
        else {
          await page.touchscreen.tap(x, y);
          await page.touchscreen.tap(x, y);
        }
        assert.deepEqual(await page.evaluate(() => ({sent, hits})), {
          sent: [], hits: [["INPUT", "read.1"], ["INPUT", "read.1"]]
        });
        assert.equal(await page.locator("tbody :checked").count(), 0);
      }, {realClock: true, width, height: 1200});
    }
  }

  await check("a double press that starts on a checkbox and ends on text cannot open a row", async page => {
    await toggle(page).click();
    const box = mark(page, 1);
    await box.evaluate(el => {
      el.addEventListener("click", () => { el.style.pointerEvents = "none"; }, {once: true});
      host.addEventListener("dblclick", event => { window.lastTarget = event.target.tagName; }, true);
    });
    await box.dblclick();
    assert.equal(await page.evaluate(() => lastTarget), "TD");
    assert.deepEqual(await page.evaluate(() => sent), []);
    await row(page, 1).locator("td").first().dblclick({position: {x: 40, y: 10}});
    assert.deepEqual(await page.evaluate(() => sent), [{id: "open", request: {key: "1"}}]);
  }, {width: 900});

  await check("short rows stay put on the first and tenth pick", async page => {
    await page.evaluate(() => draw(Array.from({length: 10}, (_, i) => item(i))));
    await toggle(page).click();
    const rect = await mark(page, 1).boundingBox();
    const point = [rect.x + rect.width / 2, rect.y + rect.height / 2];
    await page.touchscreen.tap(...point);
    assert.deepEqual(await mark(page, 1).boundingBox(), rect);
    await page.touchscreen.tap(...point);
    assert.equal(await page.locator("tbody :checked").count(), 0);
    for (let i = 0; i < 9; i++) await mark(page, i).click();
    const before = await copyButton(page).boundingBox();
    await mark(page, 9).click();
    assert.equal(await copyButton(page).innerText(), "Copy picked (10)");
    assert.deepEqual(await copyButton(page).boundingBox(), before);
    assert.deepEqual(await page.evaluate(() => sent), []);
  }, {realClock: true, width: 320});

  await check("clipboard promises, text selection and the original single row copy", async page => {
    assert.equal(await toggle(page).count(), 1);
    await toggle(page).click();
    await row(page, 0).focus();
    assert.match((await copy(page))[1], /^Item 0\t0 ms\tOpen/);
    await page.keyboard.press("Space");
    await row(page, 0).locator("td").first().evaluate(td => getSelection().selectAllChildren(td));
    assert.deepEqual(await copy(page), [false, ""]);
    await page.evaluate(() => {
      getSelection().removeAllRanges();
      Object.defineProperty(navigator, "clipboard", {value: {writeText(text) {
        window.written = text;
        return new Promise((resolve, reject) => { window.finish = resolve; window.fail = reject; });
      }}});
    });
    const notice = page.locator(".ct-status");
    await copyButton(page).click();
    assert.equal(await page.evaluate(() => written), "Item 0\t0 ms");
    assert.doesNotMatch(await notice.innerText(), /Copied/);
    await page.evaluate(() => fail(Error("Unavailable")));
    assert.match(await notice.innerText(), /Ctrl\+C/);
    await page.evaluate(() => draw([item(0)]));
    assert.match(await notice.innerText(), /Ctrl\+C/);
    await copyButton(page).click();
    assert.doesNotMatch(await notice.innerText(), /Ctrl\+C/);
    await page.evaluate(() => finish());
    assert.match(await notice.innerText(), /Copied 1 row\./);
    await page.evaluate(() => draw([item(0)]));
    assert.match(await notice.innerText(), /Copied 1 row\./);
    await copyButton(page).click();
    assert.equal(await notice.evaluate(el => {
      const before = el.textContent;
      panel.unmount();
      finish();
      return Promise.resolve().then(() => el.textContent === before);
    }), true);
    assert.deepEqual(await page.evaluate(() => sent), []);
  });

  await check("two tables pick separately and CSV includes unmarked matches", async page => {
    assert.equal(await toggle(page).count(), 1);
    await page.evaluate(() => {
      panel.unmount();
      const of = {type: "list", of: record(field("name", "string"))};
      mount([command("read", [], record({name: "left", of}, {name: "right", of}))]);
      show({left: [item(0), item(1)], right: [item(0)]});
      HTMLAnchorElement.prototype.click = function () { window.result = fetch(this.href).then(reply => reply.text()); };
    });
    await toggle(page).first().click();
    await page.locator("tbody input").first().click();
    assert.equal(await toggle(page).last().getAttribute("aria-pressed"), "false");
    assert.equal(await page.locator(".cc-table").last().locator("tbody input").count(), 0);
    await page.getByRole("button", {name: /^CSV/}).first().click();
    assert.equal(await page.evaluate(() => result), "name\r\nItem 0\r\nItem 1");
    assert.deepEqual(await page.evaluate(() => sent), []);
  });
});
