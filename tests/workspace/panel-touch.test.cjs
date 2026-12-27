"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");

function setup() {
  host.style.setProperty("--row", "28px");
  const key = {name: "key", type: "key", hidden: true};
  const row = record(field("name", "string"), field("open", "offer"), field("set", "offer"));
  mount([command("read", [], record(field("edit", "offer"), {name: "rows", of: {type: "list", of: row}})),
    command("act"), command("stop"), command("actSet", [key]), command("actEdit", [key]), command("open", [key])]);
  window.respond = () => ({state: "lost"});
  window.draw = label => show({edit: offer("actEdit", {key: label}, label), rows: [
    {id: "A", name: "Alpha", open: {...offer("open", {key: "A"}), select: true}, set: offer("actSet", {key: "A"})}
  ]});
  draw("first");
  window.cancel = () => document.dispatchEvent(new CustomEvent("cancelConfirmation"));
  window.start = (id, when) => {
    sent.length = 0;
    host.querySelector("p[data-family=act]").textContent = "";
    const node = host.querySelector(id === "open" ? "tbody td" : "button[data-command=" + id + "]");
    node.scrollIntoView({block: "nearest", inline: "nearest"});
    if (when === "down") node.addEventListener("pointerdown", cancel, {once: true});
    if (when === "up") node.addEventListener("pointerup", cancel, {once: true});
    if (when === "reply") node.addEventListener("pointerup", () => draw("second"), {once: true});
    window.clicks = [];
    window.clicked = new Promise(resolve => {
      const timeout = setTimeout(resolve, 1200);
      const finish = event => {
        clicks.push([event.type, event.detail, event.pointerType, node.textContent]);
        if (event.type === "dblclick" || id !== "open") {
          clearTimeout(timeout);
          resolve();
        }
      };
      node.addEventListener("click", finish, {once: true});
      if (id === "open") node.addEventListener("dblclick", finish, {once: true});
    });
    const box = node.getBoundingClientRect();
    return [box.x + box.width / 2, box.y + box.height / 2];
  };
}

test("touch with the browser clock running", async t => {
  const check = await fixture(t, setup);
  for (const [name, options] of [
    ["desktop", {width: 900, height: 700}],
    ["fitted phone", {width: 412, mobile: true, fitted: true}],
    ["unfitted phone", {width: 412, mobile: true}]
  ]) for (const busy of [false, true]) {
    await check(name + (busy ? " busy" : " idle"), async page => {
      if (busy) await page.evaluate(() => setInterval(() => {
        const until = performance.now() + 40;
        while (performance.now() < until) {}
      }, 50));
      const failures = {};
      for (let i = 0; i < 15; i++) {
        for (const [id, when, key] of [
          ["act"], ["stop"], ["actSet", "", "A"], ["actEdit", "", "first"], ["open", "", "A"],
          ["act", "down"], ["act", "up"], ["actEdit", "reply", "first"]
        ]) {
          const point = await page.evaluate(([id, when]) => start(id, when), [id, when]);
          await page.touchscreen.tap(...point);
          if (id === "open") await page.touchscreen.tap(...point);
          const actual = await page.evaluate(async when => {
            await clicked;
            const cancelled = Array.from(host.querySelectorAll(".ws-warning")).some(node =>
              node.textContent === "Not sent. Cancelled." && node.getClientRects().length);
            const result = {clicks, sent: sent.slice(), cancelled};
            if (when === "reply") {
              result.updated = host.querySelector("[data-offer][data-command=actEdit]").textContent.startsWith("second");
              draw("first");
            }
            return result;
          }, when);
          const expectCancel = when === "down" || when === "up";
          const expected = expectCancel ? [] : [{id, request: key ? {key} : {}}];
          if (actual.clicks[0]?.[2] !== "touch" || (expectCancel && !actual.cancelled) ||
              (when === "reply" && (!actual.clicks[0][3].startsWith("first") || !actual.updated)) ||
              JSON.stringify(actual.sent) !== JSON.stringify(expected)) {
            const failure = failures[id + " " + (when || "tap")] ||= {missed: 0, actual};
            failure.missed++;
          }
        }
      }
      assert.deepEqual(failures, {});
    }, {...options, realClock: true});
  }
});
