"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");

function setup() {
  const radio = {type: "string", choices: ["wifi", "other"], words: {wifi: "Wi-Fi"}};
  const choice = {...radio, type: "choice", name: "link", label: "Radio"};
  const row = record(field("id", "string"), field("pick", "offer", {hidden: true}),
    field("name", "string"), field("note", "string", {width: 120}), field("port", "string", {width: 46}),
    field("unlock", "offer"), {name: "link", of: radio}, field("tail", "string", {width: 48}));
  mount([command("read", [], record({name: "list", of: {type: "list", of: row}},
    {name: "fact", of: radio}, {name: "facts", of: {type: "list", of: radio}})),
    command("act", [{name: "key", type: "key", hidden: true}]),
    command("edit", [choice, {...choice, name: "many", choices: ["wifi", "Wi-Fi", "a", "b", "c"]},
      {name: "links", type: "list", of: choice}])]);
  window.draw = (long, selected) => show({fact: "wifi", facts: ["wifi", "other"],
    list: ["COM7", "COM8"].map(id => ({id, name: long ? id.padEnd(48, "W") : id,
      pick: {...offer("act", {key: id}), select: true, current: selected},
      unlock: offer("act", {key: id}, "Unlock " + id),
      note: "n".repeat(116) + " end", port: "A".repeat(45), link: "wifi", tail: "X".repeat(48)}))});
  draw(false, false);
  window.port = document.querySelector(".ct-scroll");
  window.row = document.querySelector("tbody tr");
}

test("wide results", async t => {
  const check = await fixture(t, setup);
  await check("labels leave the request alone", async page => {
    assert.equal(await page.getByRole("grid").count(), 1);
    for (const selector of ["[data-field=link]", "[data-field=many]", "[data-field=links]",
                            "[data-path='read.fact']", "[data-path='read.facts']", "tbody td:nth-child(5)"]) {
      assert.match(await page.locator(selector).first().textContent(), /Wi-Fi/);
    }
    assert.equal(await page.locator("select option").nth(2).textContent(), "Wi-Fi");
    await page.evaluate(() => {
      document.querySelector("input[type=radio]").click();
      document.querySelector("input[type=checkbox]").click();
      const select = document.querySelector("select");
      select.value = "wifi";
      select.dispatchEvent(new Event("input"));
      document.querySelector("[data-command=edit]").click();
    });
    assert.deepEqual(await page.evaluate(() => sent[0].request), {link: "wifi", many: "wifi", links: ["wifi"]});
    assert.match(await page.evaluate(() => {
      row.focus();
      const clipboardData = new DataTransfer();
      row.dispatchEvent(new ClipboardEvent("copy", {clipboardData, bubbles: true}));
      return clipboardData.getData("text/plain");
    }), /Wi-Fi/);
  });
  for (const width of [360, 1280]) for (const long of [false, true]) {
    await check("keyboard at " + width + (long ? " touch selected" : ""), async page => {
      await page.setViewportSize({width, height: 800});
      await page.evaluate(long => {
        host.dataset.density = long ? "touch" : "compact";
        draw(long, long);
      }, long);
      await page.clock.runFor(50);
      const hit = () => page.evaluate(() => {
        const button = row.querySelector("button");
        const inside = el => {
          const r = el.getBoundingClientRect(), p = port.getBoundingClientRect();
          return r.left >= p.left - 1 && r.right <= p.right + 1 &&
            document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === el;
        };
        return [inside(row.cells[0]), inside(button), button.scrollWidth <= button.clientWidth + 1];
      });
      assert.deepEqual(await hit(), [true, true, true]);
      const clip = await page.evaluate(() => {
        const r = row.cells[0].getBoundingClientRect();
        return {x: Math.ceil(r.left) + 1, y: Math.floor(r.top) + 4, width: 1, height: 1};
      });
      const pixel = await page.screenshot({clip});
      await page.evaluate(() => { port.scrollLeft = port.scrollWidth; });
      assert.deepEqual(await page.screenshot({clip}), pixel);
      assert.deepEqual(await hit(), [true, true, true]);
      assert.equal(await page.evaluate(() => row.cells[0].title), long ? "COM7".padEnd(48, "W") : "COM7");
      await page.keyboard.press("Tab");
      await page.evaluate(() => row.focus({preventScroll: true}));
      const style = await page.evaluate(() => [0, 3].map(i => {
        const css = getComputedStyle(row.cells[i]);
        return [css.backgroundColor, css.outlineStyle, css.boxShadow];
      }));
      for (const [bg, outline, shadow] of style) {
        assert.equal(bg, long ? "rgb(28, 64, 93)" : "rgb(16, 21, 27)");
        assert.ok(outline !== "none" || shadow !== "none");
      }
      const x = await page.evaluate(() => port.scrollLeft);
      await page.keyboard.press("ArrowRight");
      await page.keyboard.press("ArrowLeft");
      assert.equal(await page.evaluate(() => port.scrollLeft), x);
      await page.keyboard.press("ArrowRight");
      await page.keyboard.press("Enter");
      assert.equal(await page.evaluate(() => sent[0]?.request.key), "COM7");
    });
  }
  await check("heads cross the whole note in both directions", async page => {
    await page.locator("th button").first().focus();
    await page.keyboard.press("ArrowRight");
    const end = () => page.evaluate(() => {
      const note = row.cells[1].getBoundingClientRect();
      return [document.activeElement.closest("th").cellIndex, note.right <= row.cells[3].getBoundingClientRect().left + 1,
        note.left >= row.cells[0].getBoundingClientRect().right - 1];
    });
    assert.deepEqual(await end(), [1, false, true]);
    for (let i = 0; i < 80 && !(await end())[1]; i++) await page.keyboard.press("ArrowRight");
    assert.deepEqual(await end(), [1, true, false]);
    await page.keyboard.press("ArrowRight");
    assert.equal((await end())[0], 2);
    await page.keyboard.press("ArrowLeft");
    assert.deepEqual(await end(), [1, true, false]);
    for (let i = 0; i < 80 && !(await end())[2]; i++) await page.keyboard.press("ArrowLeft");
    assert.deepEqual(await end(), [1, false, true]);
  });
});

test("two clicks and a changing offer", async t => {
  const check = await fixture(t, () => {
    const key = {name: "key", type: "key", hidden: true};
    const type = record(field("name", "string"), field("open", "offer"), field("work", "run"));
    mount([command("read", [], {type: "list", of: type}), command("open", [key]), command("stop", [key])]);
    window.rows = ["A", "B"].map(id => ({id, name: id, open: {...offer("open", {key: id}), select: true},
      work: {$run: id, state: "Running", stop: offer("stop", {key: id})}}));
    show(structuredClone(rows));
  });
  for (const change of ["end", "remove", "sort", "filter", "key", "block", "second down", "button"]) {
    await check(change, async page => {
      const target = page.locator(change === "button" ? "td button" : "td").first();
      const {x, y, width, height} = await target.boundingBox();
      const point = [x + width / 2, y + height / 2];
      if (change === "button") {
        await page.mouse.move(...point);
        await page.mouse.down();
      } else {
        await page.mouse.click(...point);
        await page.clock.runFor(2);
        if (change === "second down") await page.mouse.down({clickCount: 2});
      }
      await page.evaluate(change => {
        if (change === "end") rows[0].work.stop = null;
        if (change === "remove") rows.shift();
        if (change === "key") rows[0].open.fixed.key = "new";
        if (change === "sort") for (let i = 0; i < 2; i++) host.querySelector("th button").click();
        if (change === "filter") {
          const filter = host.querySelector("input[type=search]");
          filter.value = "B";
          filter.dispatchEvent(new Event("input"));
        }
        if (change === "block" || change === "button" || change === "second down") rows[0].open.blocked = "Busy";
        show(structuredClone(rows));
      }, change);
      if (change === "button") await page.mouse.up();
      else if (change === "second down") await page.mouse.up({clickCount: 2});
      else await page.mouse.click(...point, {clickCount: 2});
      await page.clock.runFor(20);
      assert.deepEqual(await page.evaluate(() => sent), []);
      assert.match(await page.locator(".cc-table [role=status]").textContent(), /row changed/);
    });
  }
});

test("both actions fit at each density and text size", async t => {
  const check = await fixture(t, () => {});
  await check("wide lists", async page => {
    const failures = [];
    const match = await page.addStyleTag({content: "#workspace .cc-table tbody {font-size: inherit}"});
    for (const inherit of [false, true]) {
      await match.evaluate((el, on) => { el.sheet.disabled = !on; }, inherit);
      for (const width of [360, 512, 1280]) {
        await page.setViewportSize({width, height: width === 512 ? 384 : 640});
        const cases = await page.evaluate(() => {
          const errors = [];
          for (const size of [12, 14, 18]) for (const n of [1, 40, 2000]) for (let cols = 3; cols <= 14; cols++) {
            window.panel?.unmount();
            host.style.fontSize = size + "px";
            host.dataset.density = size === 18 ? "touch" : size === 12 ? "compact" : "normal";
            const fields = Array.from({length: cols}, (_, i) => field("data" + i, "string", {width: 64}));
            fields[0] = field("name", "string");
            fields[Math.min(3, cols - 2)] = field("unlock", "offer");
            fields[cols - 1] = field("reset", "offer");
            const key = {name: "key", type: "key", hidden: true};
            mount([command("read", [], {type: "list", of: record(...fields)}), command("act", [key]), command("actReset", [key])]);
            const graded = cols % 2 === 0;
            context.registry.commands[1].dangerClass.push("TX");
            show(Array.from({length: n}, (_, i) => ({id: String(i), name: "N".repeat(48),
              unlock: {...offer("act", {key: i}, "Unlock B" + i), grade: graded ? "lab-only" : ""},
              reset: offer("actReset", {key: i}, "Reset")})));
            const port = host.querySelector(".ct-scroll"), row = port.querySelector("tbody tr");
            const inside = el => {
              const r = el.getBoundingClientRect(), view = port.getBoundingClientRect();
              return r.left >= view.left - 1 && r.right <= view.left + port.clientWidth + 1 &&
                [r.left + 2, r.right - 2, r.left + r.width / 2].every(x => el.contains(document.elementFromPoint(x, r.y + r.height / 2)));
            };
            const buttons = row.querySelectorAll("button");
            for (const x of [0, port.scrollWidth]) {
              port.scrollLeft = x;
              if (buttons.length !== 2 || !inside(row.cells[0]) || Array.from(buttons).some(button =>
                button.scrollWidth > button.clientWidth + 1 || button.scrollHeight > button.clientHeight + 1 || !inside(button)))
                errors.push([size, n, cols, x]);
            }
          }
          return errors;
        });
        if (cases.length) failures.push({inherit, width, total: cases.length, first: cases[0]});
      }
    }
    assert.deepEqual(failures, []);
    assert.equal(await page.getByRole("grid", {name: "read"}).count(), 1);
  });
});

test("focus exposes the entire action when a word is too wide to pin", async t => {
  const check = await fixture(t, () => {
    const of = record(field("name", "string"), field("note", "string", {width: 64}),
      field("unlock", "offer"), field("reset", "offer"), field("last", "string", {width: 40}));
    const key = {name: "key", type: "key", hidden: true};
    mount([command("read", [], {type: "list", of}), command("act", [key]), command("actTwo", [key])]);
    show([{id: "A", name: "A".repeat(48), note: "note", last: "end",
      unlock: offer("act", {key: "A"}, "Unlock".repeat(4) + "Board"), reset: offer("actTwo", {key: "A"}, "Reset")}]);
  });
  await check("keyboard, mouse and touch agree", async page => {
    const port = page.locator(".ct-scroll");
    const first = page.locator("tbody td").first();
    const unlock = page.locator("td button").first();
    assert.ok((await unlock.boundingBox()).x >= (await port.boundingBox()).width);
    await page.locator("tbody tr").first().focus();
    for (const id of ["act", "actTwo"]) {
      await page.keyboard.press("ArrowRight");
      const focused = page.locator("td button:focus");
      assert.equal(await focused.getAttribute("data-command"), id);
      const rect = await focused.boundingBox(), name = await first.boundingBox(), view = await port.boundingBox();
      assert.ok(rect.x >= name.x + name.width - 1 && rect.x + rect.width <= view.x + view.width + 1);
      const point = [rect.x + rect.width / 2, rect.y + rect.height / 2];
      await page.keyboard.press("Enter");
      await page.mouse.click(...point);
      await page.clock.runFor(10);
      await page.touchscreen.tap(...point);
      await page.clock.runFor(10);
      assert.deepEqual(await page.evaluate(() => sent.splice(0).map(x => x.id)), [id, id, id]);
    }
  });
});

test("moving down keeps the same action and a grade change cancels it", async t => {
  const check = await fixture(t, () => {
    const of = record(field("name", "string"), field("unlock", "offer"), field("reset", "offer"));
    const key = {name: "key", type: "key", hidden: true};
    mount([command("read", [], {type: "list", of}), command("act", [key]), command("actTwo", [key])]);
    window.draw = grade => show(["A", "B"].map(id => ({id, name: id, unlock: offer("act", {key: id}),
      reset: {...offer("actTwo", {key: id}), grade}})));
    draw("");
  });
  await check("same action on the next row", async page => {
    await page.locator("td [data-command=actTwo]").first().focus();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    assert.deepEqual(await page.evaluate(() => sent), [{id: "actTwo", request: {key: "B"}}]);
  });
  await check("only the grade changes", async page => {
    await page.locator("td [data-command=actTwo]").first().focus();
    await page.keyboard.down("Enter");
    await page.evaluate(() => draw("lab-only"));
    await page.keyboard.up("Enter");
    assert.deepEqual(await page.evaluate(() => sent), []);
  });
});
