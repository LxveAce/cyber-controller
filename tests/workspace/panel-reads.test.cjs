"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fixture = require("./panel-dom.cjs");

function setup() {
  window.done = again => ({state: "done", result: "Read", again});
  window.refusal = code => ({state: "refused", code, reason: code === "rate" ? "Rate limited." : "Try later."});
  window.next = [];
  window.respond = () => next.shift() || done();
  window.start = (load = "open", first = done(2)) => {
    next.push(first);
    mount([command("read", [{name: "word", type: "text", nullable: true},
      {name: "sift", type: "sift"}], {type: "string"}, load), command("act"),
      command("private", [{name: "secret", type: "secret"}], {type: "string"}, "open")]);
    window.input = document.querySelector("[data-field=word]");
    window.press = () => document.querySelector("button[data-command=read]").click();
    window.act = outcome => answer("act", outcome);
  };
  window.visibility = value => {
    Object.defineProperty(document, "visibilityState", {configurable: true, value});
    document.dispatchEvent(new Event("visibilitychange"));
  };
}

test("automatic reads", async t => {
  const check = await fixture(t, setup);
  const count = page => page.evaluate(() => sent.length);
  const step = async (page, seconds, n) => {
    await page.clock.runFor(seconds * 1000 - 1);
    assert.equal(await count(page), n - 1);
    await page.clock.runFor(1);
    assert.equal(await count(page), n);
  };
  for (const code of ["done", "unknown", "stale", "conflict"]) {
    await check("after " + code, async page => {
      await page.evaluate(() => start("open", done()));
      await page.locator("[data-field=word]").fill("unfinished");
      await page.evaluate(code => {
        answer("elsewhere", done());
        act(refusal("invalid"));
        act(code === "done" ? done() : code === "unknown" ? {state: code} : refusal(code));
      }, code);
      assert.deepEqual(await page.evaluate(() => sent), Array(2).fill({id: "read", request: {word: null, sift: null}}));
      assert.equal(await page.locator("[data-result=read]").getAttribute("data-stale"), "true");
      assert.match(await page.locator("p[data-family=act]").innerText(), /Done|unknown|Refused/);
      await page.clock.runFor(30000);
      assert.equal(await count(page), 2);
    });
  }
  await check("one more after an older read lands", async page => {
    await page.evaluate(() => {
      start("open", new Promise(resolve => window.finish = resolve));
      act(done());
      act(done());
    });
    assert.equal(await count(page), 1);
    await page.evaluate(() => finish(done(1)));
    assert.equal(await count(page), 2);
    await page.clock.runFor(5000);
    assert.equal(await count(page), 2);
  });
  await check("refresh repeats a newly answered manual request without again", async page => {
    await page.evaluate(() => start("open", done()));
    const input = page.locator("[data-field=word]");
    await input.fill("submitted");
    await page.evaluate(() => {
      next.push(new Promise(resolve => window.finish = resolve));
      press();
      act(done());
    });
    await input.fill("unfinished");
    await page.evaluate(() => finish(done()));
    assert.deepEqual(await page.evaluate(() => sent.map(x => x.request.word)), [null, "submitted", "submitted"]);
  });
  await check("backoff, recovery and the end of a loop", async page => {
    await page.evaluate(() => {
      start();
      next.push(refusal("rate"), refusal("offline"), refusal("unavailable"), {state: "unknown"}, done(1), done());
    });
    await step(page, 2, 2);
    assert.match(await page.locator("main").innerText(), /Rate limited. Asked again in 4 s\./);
    for (const [i, seconds] of [4, 8, 16, 30, 1].entries()) await step(page, seconds, i + 3);
    assert.doesNotMatch(await page.locator("main").innerText(), /Asked again/);
    await page.evaluate(() => { visibility("hidden"); visibility("visible"); });
    await page.clock.runFor(60000);
    assert.equal(await count(page), 7);
  });
  await check("a terminal repeat refusal ends the loop", async page => {
    await page.evaluate(() => { start(); next.push(refusal("invalid")); });
    await page.clock.runFor(15000);
    assert.equal(await count(page), 2);
    assert.match(await page.locator("p[data-family=read]").innerText(), /Refused/);
  });
  for (const code of ["rate", "lost", "offline", "unavailable"]) {
    await check("opening " + code, async page => {
      await page.evaluate(code => start("open", code === "lost" ? {state: "lost"} : refusal(code)), code);
      await step(page, 2, 2);
      await page.clock.runFor(6000);
      assert.equal(await count(page), 2);
    });
  }
  await check("a repeat on return from a hidden window", async page => {
    await page.evaluate(() => start());
    await page.evaluate(async () => {
      await panel.update({...context, registry: {...context.registry, revision: 2}, describe: () => description});
      visibility("hidden");
    });
    await page.clock.runFor(5000);
    assert.equal(await count(page), 1);
    await page.evaluate(() => visibility("visible"));
    assert.equal(await count(page), 2);
  });
  for (const load of ["open", "edit"]) {
    await check(load + " refusal keeps an earlier loop", async page => {
      await page.evaluate(load => start(load), load);
      await page.evaluate(() => next.push({...refusal("invalid"), field: "word"}, done(1)));
      await page.locator("[data-field=word]").fill("new");
      if (load === "open") await page.evaluate(() => press());
      await page.clock.runFor(2400);
      assert.deepEqual(await page.evaluate(() => sent.map(x => x.request.word)), [null, "new", null]);
      assert.match(await page.locator("p[data-family=read]").innerText(), /Refused/);
    });
  }
  await check("an automatic refusal marks without focusing", async page => {
    await page.evaluate(() => start("open", {...refusal("invalid"), field: "word"}));
    assert.equal(await page.locator("[data-field=word]").getAttribute("aria-invalid"), "true");
    assert.equal(await page.evaluate(() => document.activeElement.tagName), "BODY");
  });
  await check("due during a manual read waits for its answer", async page => {
    await page.evaluate(() => start());
    await page.evaluate(() => { next.push(new Promise(resolve => window.finish = resolve)); press(); });
    await page.clock.runFor(5000);
    assert.equal(await count(page), 2);
    await page.evaluate(() => finish({state: "unknown"}));
    assert.equal(await count(page), 3);
  });
  await check("no retry with secret input", async page => {
    await page.evaluate(() => start("open", done()));
    await page.locator("[data-field=secret]").fill("sample");
    await page.evaluate(() => { act(done()); answer("private", done(1), {secret: "sample"}); });
    await page.clock.runFor(5000);
    assert.deepEqual(await page.evaluate(() => sent.map(x => x.id)), ["read", "read"]);
  });
  await check("refresh uses the last answer and current sort", async page => {
    await page.evaluate(() => {
      const of = record(field("count", "number"));
      window.respond = () => ({state: "done", result: {rows: [{count: 1}], total: 1}});
      mount([command("read", [{name: "sift", type: "sift"}, {name: "word", type: "text", nullable: true}],
        {type: "paged", of}, "open"), command("act")]);
    });
    await page.locator("[data-field=word]").fill("not submitted");
    await page.evaluate(() => {
      document.querySelector("th button").click();
      answer("act", done());
    });
    assert.deepEqual(await page.evaluate(() => sent.map(x => x.request)),
      [{word: null, sift: null}, {word: null, sift: {sort: "count", down: false, find: ""}}]);
  });
  await check("a new follow target replaces the loop request", async page => {
    await page.evaluate(() => {
      window.respond = () => done(1);
      mount([command("read", [], {type: "run"}), command("track", [{name: "key", type: "key"}])]);
      window.follow = key => show({$run: key, state: "Running", how: "poll", follow: offer("track", {key})});
      follow("one");
    });
    await page.evaluate(() => { follow("one"); follow("two"); });
    await page.clock.runFor(1000);
    assert.deepEqual(await page.evaluate(() => sent.map(x => x.request.key)), ["one", "two", "two"]);
  });
});

test("each held action contributes to one refresh", async t => {
  const check = await fixture(t, () => {
    mount([command("read", [], undefined, "open"), command("editing", [], undefined, "edit"), command("stop")]);
  });
  for (const code of ["done", "unknown", "stale", "conflict"]) {
    await check(code + " followed by a refusal", async page => {
      await page.evaluate(code => {
        host.dispatchEvent(new PointerEvent("pointerdown"));
        answer("stop", ["unknown", "done"].includes(code) ? {state: code, result: "OK"} : {state: "refused", code});
        answer("stop", {state: "refused", code: "invalid", reason: "Busy"});
        dispatchEvent(new PointerEvent("pointerup"));
      }, code);
      await page.clock.runFor(10);
      assert.deepEqual(await page.evaluate(() => sent.map(x => x.id)), ["read", "editing", "read", "editing"]);
      assert.match(await page.locator("p[data-family=stop]").innerText(), /Busy/);
    });
  }
  await check("two STOP replies settling at an outside lift", async page => {
    await page.evaluate(() => {
      const pending = [];
      window.respond = id => id === "stop" ? new Promise(resolve => pending.push(resolve)) : null;
      const stop = host.querySelector("[data-command=stop]");
      stop.click();
      stop.click();
      host.dispatchEvent(new PointerEvent("pointerdown"));
      for (const finish of pending) finish({state: "done", result: "Stopped"});
      dispatchEvent(new PointerEvent("pointerup"));
    });
    await page.clock.runFor(10);
    assert.deepEqual(await page.evaluate(() => sent.map(x => x.id)), ["read", "editing", "stop", "stop", "read", "editing"]);
  });
  await check("two successes", async page => {
    await page.evaluate(() => {
      host.dispatchEvent(new PointerEvent("pointerdown"));
      for (const result of ["first", "second"]) answer("stop", {state: "done", result});
      dispatchEvent(new PointerEvent("pointerup"));
    });
    await page.clock.runFor(10);
    assert.equal(await page.evaluate(() => sent.length), 4);
  });
});
