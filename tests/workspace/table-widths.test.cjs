"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");

function setup() {
  const of = record(field("name", "string"), field("open", "offer"), field("note", "string", {width: 10}),
    field("more", "string", {width: 160}), field("edit", "offer"));
  const key = {name: "key", type: "key", hidden: true};
  mount([command("read", [{type: "sift", name: "sift"}], {type: "paged", of}),
    command("open", [key]), command("edit", [key])], null, ["missing"]);
  window.draw = (actions = true, total = 120) => show({rows: Array.from({length: 120}, (_, i) => ({
    id: String(i), name: "Row " + i, note: "x".repeat(70), more: "End",
    open: offer(actions ? "open" : "missing", {key: i}, "Open a saved item"),
    edit: offer(actions ? "edit" : "missing", {key: i}, "Compare with another item")
  })), total});
  draw();
  window.port = host.querySelector(".ct-scroll");
  window.measurements = () => {
    const tr = port.querySelector("tbody tr[data-path]");
    const head = port.querySelector("thead tr");
    const bounds = node => node.getBoundingClientRect();
    const action = tr.querySelector(".ct-press");
    return {
      first: bounds(tr.cells[0]).width,
      note: bounds(head.querySelectorAll("button")[1].parentNode).width,
      ch: bounds(host.querySelector(".ct-fit > span:last-child")).width / 8,
      room: port.clientWidth, height: tr.offsetHeight,
      row: Math.floor(port.scrollTop / tr.offsetHeight),
      pinned: bounds(tr.cells[0]).left === bounds(port).left,
      sticky: !action || port.querySelector("table").classList.contains("ct-loose") ||
        bounds(action).left >= bounds(tr.cells[0]).right - 1,
      fits: Array.from(tr.querySelectorAll("button")).every(el => el.scrollWidth <= el.clientWidth + 1 &&
        el.scrollHeight <= el.clientHeight + 1 && bounds(el).bottom <= bounds(tr).bottom),
      measured: parseInt(port.querySelector("tbody").style.getPropertyValue("--ct-height")),
      overflow: host.scrollWidth - host.clientWidth
    };
  };
}

const read = page => page.evaluate(() => measurements());
const reset = page => page.getByRole("button", {name: "Reset widths"});
const grip = (page, i) => page.locator("th .ct-grip").nth(i);
const close = (a, b) => assert.ok(Math.abs(a - b) <= 1, a + " differs from " + b);

function checkLayout(m) {
  assert.equal(m.height, m.measured);
  assert.ok(m.pinned && m.sticky && m.fits && m.overflow <= 0, JSON.stringify(m));
  assert.ok(m.first + m.ch * 8 <= m.room + 1);
}

async function drag(page, index, delta, cancel = false) {
  const handle = grip(page, index);
  const rect = await handle.boundingBox();
  const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + delta, y);
  if (cancel) await handle.evaluate(el => el.dispatchEvent(new PointerEvent("pointercancel", {pointerId: 1})));
  await page.mouse.up();
}

test("manual column widths", async t => {
  const check = await fixture(t, setup);
  for (const width of [360, 1280]) {
    await check("mouse, keys and reset at " + width, async page => {
      assert.equal(await page.locator("th .ct-grip").count(), 3);
      const head = page.locator("th button").first();
      const note = page.locator("th button").nth(1);
      assert.match(await head.getAttribute("aria-description"), /Shift.*Left.*Right/);
      assert.equal(await reset(page).count(), 0);
      await page.evaluate(() => {
        port.scrollTop = 45 * measurements().height;
        port.dispatchEvent(new Event("scroll"));
        port.querySelector("tbody tr[data-path='read.45']").focus({preventScroll: true});
      });
      const before = await read(page);
      checkLayout(before);
      await drag(page, 0, 32, true);
      close((await read(page)).first, before.first);
      assert.equal(await reset(page).count(), 0);
      await drag(page, 0, 24);
      const after = await read(page);
      close(after.first, before.first + 24);
      assert.equal(after.row, 45);
      assert.equal(await page.locator("tbody tr:focus").getAttribute("data-path"), "read.45");
      await page.evaluate(() => draw(false));
      assert.equal(await page.locator("td button").count(), 0);
      assert.equal((await read(page)).row, 45);
      close((await read(page)).first, after.first);
      await page.evaluate(() => draw());
      checkLayout(await read(page));
      assert.equal((await read(page)).row, 45);
      await head.focus();
      await page.keyboard.press("Shift+ArrowRight");
      close((await read(page)).first, after.first + after.ch);
      await page.keyboard.press("Shift+ArrowLeft");
      close((await read(page)).first, after.first);
      assert.equal(await head.evaluate(el => el === document.activeElement), true);
      await note.focus();
      for (let i = 0; i < 50; i++) await page.keyboard.press("Shift+ArrowRight");
      const wide = await read(page);
      close(wide.note, before.note + 50 * wide.ch);
      assert.equal(await page.locator("th[aria-sort]").count(), 0);
      assert.deepEqual(await page.evaluate(() => sent), []);
      const more = page.locator("th button").last();
      await more.evaluate(el => {
        port.scrollLeft = 0;
        el.focus({preventScroll: true});
      });
      await page.keyboard.press("ArrowRight");
      assert.ok(await more.evaluate(el => el === document.activeElement));
      assert.ok(await page.evaluate(() => port.scrollLeft > 0));
      await note.focus();
      await page.keyboard.press("Space");
      assert.equal(await note.evaluate(el => el.parentNode.getAttribute("aria-sort")), "ascending");
      await page.keyboard.press("Enter");
      assert.equal(await note.evaluate(el => el.parentNode.getAttribute("aria-sort")), "descending");
      await page.getByRole("searchbox").fill("Row 4");
      close((await read(page)).note, wide.note);
      await page.evaluate(() => draw(false));
      close((await read(page)).note, wide.note);
      await page.evaluate(() => { host.dataset.density = "touch"; draw(); });
      await page.clock.runFor(50);
      checkLayout(await read(page));
      close((await read(page)).note, wide.note);
      await reset(page).click();
      assert.equal(await reset(page).count(), 0);
      assert.ok(await note.evaluate(el => el === document.activeElement));
      const automatic = await read(page);
      close(automatic.note, before.note);
      close(automatic.first, before.first);
      assert.deepEqual(await page.evaluate(() => sent), []);
    }, {width});
  }

  await check("a narrow pane borrows space without forgetting the requested width", async page => {
    assert.equal(await page.locator("th .ct-grip").count(), 3);
    const before = await read(page);
    await drag(page, 0, 500);
    close((await read(page)).first, before.first + 500);
    await page.setViewportSize({width: 360, height: 800});
    await page.evaluate(() => draw());
    const narrow = await read(page);
    checkLayout(narrow);
    assert.ok(narrow.first < before.first + 500);
    await page.setViewportSize({width: 1280, height: 800});
    await page.evaluate(() => draw());
    close((await read(page)).first, before.first + 500);
    await drag(page, 0, -700);
    const minimum = await read(page);
    assert.ok(minimum.first >= minimum.ch * 4 + 4);
    assert.deepEqual(await page.evaluate(() => sent), []);
  }, {width: 1280});

  await check("resizing a partial result never reads, and closing releases a captured pointer", async page => {
    await page.evaluate(() => draw(true, 300));
    const handle = grip(page, 0);
    await handle.evaluate(el => {
      window.handle = el;
      el.addEventListener("pointerdown", event => { window.pointer = event.pointerId; });
    });
    await handle.hover();
    await page.mouse.down();
    await page.mouse.move(150, 200);
    assert.ok(await page.evaluate(() => handle.hasPointerCapture(pointer)));
    await page.evaluate(() => panel.unmount());
    assert.ok(!await page.evaluate(() => handle.hasPointerCapture(pointer)));
    await page.mouse.up();
    await page.clock.runFor(10001);
    assert.deepEqual(await page.evaluate(() => sent), []);
    assert.equal(await page.locator(".cc-table").count(), 0);
  });

  await check("touch drags stay on the grip and leave the sort alone", async page => {
    assert.equal(await page.locator("th .ct-grip").count(), 3);
    const session = await page.context().newCDPSession(page);
    const rect = await grip(page, 0).boundingBox();
    const x = rect.x + rect.width / 2;
    let y = rect.y + rect.height / 2;
    const touch = (type, x) => session.send("Input.dispatchTouchEvent", {type, touchPoints: x ? [{x, y}] : []});
    const before = await read(page);
    await touch("touchStart", x);
    await touch("touchMove", x + 40);
    await touch("touchEnd");
    close((await read(page)).first, before.first + 40);
    const moved = await grip(page, 0).boundingBox();
    y = moved.y + moved.height / 2;
    await touch("touchStart", x + 40);
    await touch("touchMove", x + 70);
    close((await read(page)).first, before.first + 70);
    await touch("touchCancel");
    close((await read(page)).first, before.first + 40);
    assert.equal(await page.locator("th[aria-sort]").count(), 0);
    assert.deepEqual(await page.evaluate(() => sent), []);
  }, {realClock: true});
});
