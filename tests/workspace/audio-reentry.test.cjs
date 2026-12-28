"use strict";

const assert = require("node:assert/strict");
const {test: run} = require("node:test");
const test = (name, check) => run(name, {timeout: 65000}, check);
const {open} = require("./panel-page.cjs");

const path = "/work/capture/listen";
const server = "tests.workspace.listen_keep_shell";
async function desk(t, options = {}) {
  const view = await open(t, {path, server, hasTouch: true, ...options});
  const {page} = view;
  const live = page.getByRole("region", {name: "Live listening"});
  const button = name => live.getByRole("button", {name, exact: true});
  const start = button("Start receiver · WRITES");
  const notice = live.getByLabel(/I understand/);
  const keep = live.getByLabel("Keep running when I leave");
  const select = live.getByRole("combobox", {name: "Receiver", exact: true});
  const calls = id => view.invokes.filter(row => row.id === "listen." + id);
  const confirm = () => page.getByRole("dialog").getByRole("button", {name: "Confirm", exact: true}).press("Enter");
  async function begin() {
    await live.getByText("Receiver available.", {exact: true}).waitFor();
    await notice.check();
    await start.tap();
    await confirm();
    await live.getByText(/Receiving 99500000 Hz/).waitFor();
    return calls("start").at(-1).reply.result.runId;
  }
  return {...view, live, start, button, notice, keep, select, calls, begin, confirm};
}

// A real navigation can lose the whole keepalive before interception. For the
// confirmed case, hold the reply after the app has received it, then reload.
async function delivered(view) {
  const {page, hold} = view;
  const stop = hold(row => row.id === "listen.halt");
  await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent("pagehide")));
  const entry = await stop.arrived;
  assert.ok(entry.reply.result.released);
  await page.reload();
  stop.release();
}

test("leaving a listening page stops only its own run", async t => {
  const view = await desk(t);
  const {page, begin, calls, errors} = view;
  const run = await begin();
  await delivered(view);
  await page.waitForFunction(() => !!window.workspace &&
    !JSON.parse(sessionStorage.getItem("workspace.unseen"))?.items.some(item => item.leaving));
  await page.locator(".unseen-line").filter({hasText: /Stop receiver/}).waitFor({state: "detached"});
  assert.deepEqual(calls("halt").map(row => row.request), [{runId: run, decoder: false}]);
  assert.equal(calls("start").length, 2);
  assert.deepEqual(errors, []);
});

test("a take keeps running across reload and remains finishable without playback", async t => {
  const {page, live, begin, calls, keep, confirm, errors} = await desk(t);
  const run = await begin();
  const record = page.getByRole("button", {name: "Start recording · WRITES", exact: true});
  const finish = page.getByRole("button", {name: "Finish recording", exact: true});
  await record.click();
  await confirm();
  await finish.and(page.locator(":enabled")).waitFor();
  assert.ok(await keep.isChecked());
  await live.getByText(/[1-9]\d* frames accepted/).waitFor();
  if (process.env.LISTEN_PICTURES) {
    for (const width of [390, 1280]) {
      await page.setViewportSize({width, height: 940});
      await (width === 390 ? keep : live).evaluate(node => node.scrollIntoView({block: "center"}));
      await page.screenshot({path: process.env.LISTEN_PICTURES + "/" + width + ".png"});
    }
  }
  const first = calls("beginAudio").at(-1).reply.result.selected;
  await page.reload();
  await live.getByRole("button", {name: /Stop audio on/}).waitFor();
  assert.ok(!await keep.isVisible());
  assert.equal(calls("halt").length, 0);
  await finish.tap();
  await live.getByText(/Saved .*\.wav/).first().waitFor();
  assert.deepEqual(calls("finishAudio").at(-1).request, {runId: run, record: first});
  assert.equal(calls("beginAudio").length, 2);
  assert.equal(calls("start").length, 2);
  assert.deepEqual(errors, []);
});

async function record(view, logged = false) {
  const {page, confirm, keep} = view;
  const name = logged ? "Record with gap log · WRITES" : "Start recording · WRITES";
  await page.getByRole("button", {name, exact: true}).tap();
  await confirm();
  await keep.and(page.locator(":checked")).waitFor();
  if (!logged) await view.live.getByText(/[1-9]\d* frames accepted/).waitFor();
}

test("a pending stop holds the choice until one fresh check, then needs a new review", async t => {
  const {begin, calls, page, live, select, notice, start, tell, errors} = await desk(t);
  await begin();
  const key = await select.inputValue();
  await tell("hold private-serial");
  await live.getByLabel("Keep running when I leave").check();
  await tell("stop private-serial");
  await page.reload();
  await live.getByText("The last run still holds this receiver.").waitFor().catch(async error => {
    t.diagnostic(await live.innerText());
    t.diagnostic(JSON.stringify(calls("watch").map(c => c.reply.result?.changes)));
    throw error;
  });
  assert.equal(await select.inputValue(), key);
  assert.ok(await start.isDisabled());
  await notice.check();
  assert.ok(await start.isDisabled());
  await tell("release private-serial");
  await live.getByText(/Receiver free/).waitFor();
  assert.equal(await select.inputValue(), key);
  assert.ok(!await notice.isChecked() && await start.isDisabled());
  assert.equal(calls("discover").length, 3);
  assert.equal(calls("start").length, 2);
  await notice.check();
  await start.tap();
  await page.getByRole("dialog").getByText("Confirm", {exact: true}).click();
  await live.getByText(/Receiving 99500000 Hz/).waitFor();
  assert.deepEqual(calls("start").map(c => c.status), [428, 200, 428, 200]);
  assert.deepEqual(errors, []);
});

async function releaseCheck(page, check) {
  const entry = await check.arrived;
  const response = page.waitForResponse(reply =>
    reply.request().headers()["x-workspace-request"] === entry.requestId);
  check.release();
  await (await response).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

for (const via of ["button", "menu command"]) {
  test("manual refresh replaces a pending check even if the old list arrives last via " + via, async t => {
    const {begin, button, page, hold, tell, select, live, notice, start, calls} = await desk(t);
    await begin();
    const key = await select.inputValue();
    await tell("missing");
    const check = hold(row => row.id === "listen.discover");
    await button("Stop receiver").tap();
    assert.ok(!(await check.arrived).reply.result.receivers.some(row => row.key === key));
    await tell("only first");
    if (via === "button") {
      const refresh = button("Refresh receivers");
      await refresh.tap();
      await refresh.and(page.locator(":enabled")).waitFor();
    } else await page.evaluate(() => window.workspace.attempt("listen.discover", {}));
    const count = await select.locator("option").count();
    assert.equal(calls("discover").length, 3);
    assert.ok(calls("discover").at(-1).reply.result.receivers.some(row => row.key === key));
    assert.ok(!await notice.isChecked());
    await releaseCheck(page, check);
    assert.equal(await select.inputValue(), key);
    assert.equal(count, 1);
    assert.equal(await select.locator("option").count(), 1);
    assert.doesNotMatch(await live.innerText(), /Receiver missing|Checking the same receiver/);
    await notice.check();
    assert.ok(await start.isEnabled());
  });
}

test("a menu refresh after a change of receiver updates the new choice", async t => {
  const {begin, button, page, hold, select, tell, start, notice} = await desk(t);
  await begin();
  const check = hold(row => row.id === "listen.discover");
  await button("Stop receiver").tap();
  await check.arrived;
  await select.selectOption({label: "RTL-SDR #7"});
  // Restoring the new receiver's frequency is itself an edit that retires earlier reads.
  await page.getByText("Defaults · RTL-SDR #7").waitFor();
  const key = await select.inputValue();
  await tell("missing");
  const answer = await page.evaluate(() => window.workspace.attempt("listen.discover", {}));
  assert.equal(answer.state, "done");
  assert.equal(answer.result.receivers.length, 1);
  await releaseCheck(page, check);
  assert.equal(await select.inputValue(), key);
  assert.equal(await select.locator("option").count(), 1);
  await notice.check();
  assert.ok(await start.isEnabled());
});

test("an edit retiring the check leaves availability unknown", async t => {
  const {begin, button, page, hold, live, notice, start} = await desk(t);
  await begin();
  const check = hold(row => row.id === "listen.discover");
  await button("Stop receiver").tap();
  await check.arrived;
  await live.getByLabel("Frequency (Hz)").fill("100000000");
  await releaseCheck(page, check);
  await notice.check();
  assert.ok(await start.isDisabled());
  assert.match(await start.getAttribute("title"), /Refresh.*check/);
  assert.doesNotMatch(await live.innerText(), /Receiver missing/);
});

test("a busy receiver in the fresh check blocks Start before the next status", async t => {
  const {begin, button, page, hold, tell, select, notice, start} = await desk(t);
  await begin();
  const key = await select.inputValue();
  const poll = hold(row => row.id === "listen.watch");
  await poll.arrived;
  const stop = hold(row => row.id === "listen.halt");
  const check = hold(row => row.id === "listen.discover");
  await button("Stop receiver").tap();
  assert.ok((await stop.arrived).reply.result.released);
  await tell("only first");
  await tell("claim");
  stop.release();
  assert.ok((await check.arrived).reply.result.receivers.find(row => row.key === key).busy);
  await releaseCheck(page, check);
  await notice.check();
  assert.ok(await start.isDisabled());
  assert.equal(await start.getAttribute("title"), "A different job has this receiver.");
  assert.equal(await select.locator("option").count(), 1);
  await tell("free");
  poll.release();
});

test("incomplete ownership blocks an acknowledged idle receiver until status recovers", async t => {
  const {live, notice, start, tell, page} = await desk(t);
  await live.getByText("Receiver available.").waitFor();
  await notice.check();
  assert.ok(await start.isEnabled());
  await tell("unavailable");
  await page.locator('[data-result="listen.watch"]').getByText(/Receiver status unavailable/).waitFor();
  assert.ok(await start.isDisabled());
  assert.match(await start.getAttribute("title"), /Receiver status unavailable/);
  await tell("recover");
  await start.and(page.locator(":enabled")).waitFor();
});

test("unreadable decoder history on another receiver still allows Start after refresh", async t => {
  const {live, page, tell, button, start, notice} = await desk(t);
  await live.getByText("Receiver available.").waitFor();
  await tell("history");
  const status = page.locator('[data-result="listen.watch"]');
  await status.getByText("rtl_433", {exact: true}).first().waitFor();
  const refresh = button("Refresh receivers");
  await refresh.tap();
  await refresh.and(page.locator(":enabled")).waitFor();
  await notice.check();
  assert.ok(await start.isEnabled());
  assert.match(await status.innerText(), /decoder observations/i);
  assert.match(await status.innerText(), /Updated \(UTC\)\s+\d{4}-\d\d-\d\d \d\d:\d\d:\d\d/);
  assert.equal(await status.locator('[data-path="asOf"]').count(), 0);
  assert.equal(await page.locator(".ws-result").filter({hasText: "Refresh receivers"}).count(), 0);
});

for (const action of ["select", "stop all", "leave"]) {
  test("a late receiver check cannot undo " + action, async t => {
    const {page, hold, live, start, notice, select, begin, button, calls, errors} = await desk(t);
    await begin();
    const first = await select.inputValue();
    const check = hold(entry => entry.id === "listen.discover");
    await button("Stop receiver").tap();
    await check.arrived;
    if (action === "select") {
      await select.selectOption({label: "RTL-SDR #7"});
      assert.notEqual(await select.inputValue(), first);
      await notice.check();
      assert.ok(await start.isEnabled());
    } else if (action === "stop all") await page.locator("#stop-all").tap();
    else await page.reload();
    if (action === "leave") check.release();
    else await releaseCheck(page, check);
    await live.waitFor();
    if (action !== "leave") {
      await page.waitForFunction(() => !document.body.innerText.includes("Checking the same receiver"));
      assert.ok(!await live.getByText(/Receiver free/).isVisible());
    }
    if (action === "select") {
      assert.notEqual(await select.inputValue(), first);
      assert.equal(await select.locator("option:checked").innerText(), "RTL-SDR #7");
      assert.ok(await start.isEnabled() && await notice.isChecked());
    } else assert.ok(await start.isDisabled() && !await notice.isChecked());
    assert.equal(calls("start").length, 2);
    assert.deepEqual(errors, []);
  });
}

test("leave during a submitted recording and stop the exact logged take after return", async t => {
  const view = await desk(t);
  const {begin, page, live, calls, hold, requests, errors} = view;
  const run = await begin();
  const sent = hold(entry => entry.id === "listen.logAudio" && entry.decision);
  let keepAtSend;
  await page.route("**/api/work/invoke", async route => {
    const request = route.request();
    if (request.postDataJSON().id === "listen.logAudio" && request.headers()["x-workspace-decision"]) {
      keepAtSend = await view.keep.isChecked();
    }
    return route.fallback();
  });
  await record(view, true);
  const first = (await sent.arrived).reply.result.logs[0];
  assert.equal(keepAtSend, true);
  await page.reload();
  sent.release();
  const pcm = requests.filter(url => url.endsWith("/pcm")).length;
  await live.getByRole("button", {name: /Stop audio on/}).waitFor();
  await page.getByRole("button", {name: "Finish logged WAV", exact: true}).tap();
  await live.getByText(/Saved .*\.wav/).first().waitFor();
  assert.deepEqual(calls("finishLoggedAudio").at(-1).request, {runId: run, record: first.record});
  assert.equal(calls("halt").length, 0);
  assert.equal(calls("logAudio").length, 2);
  assert.equal(requests.filter(url => url.endsWith("/pcm")).length, pcm);
  assert.ok(calls("audioGaps").length <= 1);
  assert.deepEqual(errors, []);
});

for (const action of ["uncheck", "finish", "keep"]) {
  test("leave policy after " + action, async t => {
    const view = await desk(t);
    const {begin, page, live, keep, calls, errors} = view;
    await begin();
    if (action === "keep") await keep.check();
    else {
      await record(view);
      if (action === "uncheck") await keep.uncheck();
      else {
        await page.getByRole("button", {name: "Finish recording", exact: true}).tap();
        await live.getByText(/Saved .*\.wav/).first().waitFor();
        assert.ok(!await keep.isChecked());
      }
    }
    if (action === "keep") {
      await page.reload();
      await live.getByRole("button", {name: /Stop audio on/}).waitFor();
    } else {
      await delivered(view);
      await live.getByText(/Saved .*\.wav/).first().waitFor();
    }
    assert.equal(calls("halt").length, action === "keep" ? 0 : 1);
    assert.equal(calls("start").length, 2);
    assert.deepEqual(errors, []);
  });
}

test("a dropped stop stays unseen, the next document does not stop the earlier run", async t => {
  const {begin, page, live, calls, errors} = await desk(t, {init: () => {
    const fetch = window.fetch;
    window.fetch = (url, options) => {
      if (url === "/api/work/invoke" && options?.keepalive) {
        const event = JSON.parse(options.body);
        if (event.id === "listen.halt") {
          const sent = JSON.parse(sessionStorage.getItem("haltAttempts") || "[]");
          sessionStorage.setItem("haltAttempts", JSON.stringify([...sent, event.request]));
          return Promise.reject(new TypeError("No delivery"));
        }
      }
      return fetch(url, options);
    };
  }});
  const run = await begin();
  await page.reload();
  const attempts = () => page.evaluate(() => JSON.parse(sessionStorage.getItem("haltAttempts")));
  assert.deepEqual(await attempts(), [{runId: run, decoder: false}]);
  await page.locator(".unseen-line").filter({hasText: /Stop receiver.*not seen/}).waitFor();
  await live.getByRole("button", {name: /Stop audio on/}).waitFor();
  await page.reload();
  await live.getByRole("button", {name: /Stop audio on/}).waitFor();
  assert.deepEqual(await attempts(), [{runId: run, decoder: false}]);
  assert.equal(calls("halt").length, 0);
  assert.equal(calls("start").length, 2);
  assert.deepEqual(errors, []);
});

test("a missing description leaves the stop control and a timed warning", async t => {
  const {live, notice, start, confirm, button, calls} = await desk(t, {describe: "fail"});
  await live.getByText("Receiver available.").waitFor();
  await notice.check();
  await start.tap();
  await confirm();
  await live.getByText(/No status since/).waitFor();
  await button("Stop receiver").tap();
  await live.getByText(/Receiver released/).waitFor();
  assert.equal(calls("halt").length, 1);
});

test("a late start after STOP ALL never plays or repeats", async t => {
  const {page, live, start, confirm, notice, calls, hold, requests} = await desk(t);
  await live.getByText("Receiver available.").waitFor();
  await notice.check();
  const sent = hold(row => row.id === "listen.start" && row.decision);
  await start.tap();
  await confirm();
  const run = (await sent.arrived).reply.result.runId;
  await live.getByRole("button", {name: /Stop audio on/}).waitFor();
  await page.locator("#stop-all").tap();
  await live.getByText(/Receiver released/).waitFor();
  sent.release();
  await notice.and(page.locator(":enabled")).waitFor();
  await live.getByText(/Receiver released/).waitFor();
  assert.equal(calls("start").length, 2);
  assert.deepEqual(calls("halt").map(row => row.request.runId), [run]);
  assert.ok(!requests.some(url => url.endsWith("/pcm")));
});

for (const exit of ["link", "Reconnect"]) {
  test("a take continues through " + exit, async t => {
    const view = await desk(t);
    const {begin, page, live, calls, errors} = view;
    const run = await begin();
    await record(view);
    let pcmAfter = 0, returning = false;
    page.on("request", request => {
      if (returning && request.url().includes("/pcm?")) pcmAfter++;
    });
    page.on("framenavigated", () => { returning = true; });
    if (exit === "link") {
      await page.route("**/work/capture/drive", route =>
        route.fulfill({contentType: "text/html", body: "<title>Drive</title>"}));
      await page.locator('a[href="/work/capture/drive"]').first().click();
      await page.waitForURL("**/work/capture/drive");
      await page.goBack();
    } else {
      await page.evaluate(() => {
        const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
        workspace.update({documentId: boot.documentId, revision: boot.revision + 1, connected: false});
      });
      await page.getByRole("button", {name: "Reconnect", exact: true}).first().click();
    }
    await live.getByRole("button", {name: /Stop audio on/}).waitFor();

    await page.getByRole("button", {name: "Finish recording", exact: true}).tap();
    await live.getByText(/Saved .*\.wav.*Dropped blocks 0/).waitFor();
    assert.equal(calls("finishAudio").at(-1).request.runId, run);
    assert.equal(calls("halt").length, 0);
    assert.equal(calls("beginAudio").length, 2);
    assert.equal(pcmAfter, 0);
    assert.deepEqual(errors, []);
  });
}

test("an idle menu start reaches the list and a paused page resumes a single read", async t => {
  const {page, live, notice, confirm, calls, hold, errors} = await desk(t);
  await live.getByText("Receiver available.").waitFor();
  await notice.check();
  await page.keyboard.press("F10");
  for (const name of ["Run", "Capture", "Listen"]) {
    await page.getByRole("menuitem", {name, exact: true}).press("Enter");
  }
  await page.getByRole("menuitem", {name: /^Start receiver/}).first().press("Enter");
  await confirm();
  const list = page.locator('[data-result="listen.watch"]');
  await list.getByText("active", {exact: true}).first().waitFor({timeout: 3000});
  const editing = live.getByLabel("Frequency (Hz)");
  await editing.fill("99600000");
  const next = hold(row => row.id === "listen.watch");
  const sample = await next.arrived;
  const count = calls("watch").length;
  await page.waitForTimeout(1250);
  assert.equal(calls("watch").length, count);
  const response = page.waitForResponse(reply =>
    reply.request().headers()["x-workspace-request"] === sample.requestId);
  next.release();
  await (await response).finished();
  assert.ok(await editing.evaluate(node => node === document.activeElement));
  assert.equal(await editing.inputValue(), "99600000");
  const visibility = hidden => page.evaluate(hidden => {
    Object.defineProperty(document, "hidden", {configurable: true, value: hidden});
    Object.defineProperty(document, "visibilityState", {configurable: true, value: hidden ? "hidden" : "visible"});
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
  await visibility(true);
  await page.waitForTimeout(1350);
  assert.equal(calls("watch").length, count);
  const resumed = hold(row => row.id === "listen.watch");
  await visibility(false);
  await resumed.arrived;
  resumed.release();
  assert.equal(calls("watch").length, count + 1);
  assert.equal(calls("start").length, 2);
  assert.deepEqual(errors, []);
  t.diagnostic("Automatic status reads " + (count + 1) + ", maximum outstanding 1.");
});

test("disk completion is independent of release and keeps the exact file visible", async t => {
  const view = await desk(t);
  const {page, live, begin, button, tell, calls, errors} = view;
  await begin();
  await tell("hold disk");
  await record(view);
  const id = calls("beginAudio").at(-1).reply.result.selected;
  await button("Stop receiver").tap();
  await live.getByText(new RegExp("Finishing " + id + ".*Receiver released")).waitFor();
  await page.reload();
  await live.getByText(new RegExp("Finishing " + id + ".*Receiver released")).waitFor();
  const listed = page.waitForResponse(reply => reply.url().endsWith("/api/work/invoke") &&
    reply.request().postDataJSON().id === "listen.audioFiles");
  await tell("save");
  assert.equal((await listed).status(), 200);
  await live.getByText(/Saved .*\.wav/).waitFor();
  await page.getByRole("region", {name: "Audio recording", exact: true}).getByText(/Saved .*\.wav/).waitFor();
  assert.equal(calls("audioFiles").length, 1);
  assert.equal(calls("halt").length, 1);
  assert.deepEqual(errors, []);
});

test("a failed save remains visible on return", async t => {
  const view = await desk(t);
  const {page, live, begin, tell, calls} = view;
  await begin();
  await record(view);
  await tell("fail");
  await page.getByRole("button", {name: "Finish recording", exact: true}).tap();
  await live.getByText(/Could not verify a finished WAV/).waitFor();
  await page.reload();
  await live.getByText(/Could not verify a finished WAV/).waitFor();
  assert.equal(calls("beginAudio").length, 2);
});

test("a missing receiver cannot be replaced with a free one", async t => {
  const {begin, button, select, tell, start, notice, live, calls} = await desk(t);
  await begin();
  const key = await select.inputValue();
  await tell("missing");
  await button("Stop receiver").tap();
  await live.getByText(/Receiver missing/).waitFor();
  assert.equal(await select.inputValue(), key);
  await notice.check();
  assert.ok(await start.isDisabled());
  assert.equal(calls("discover").length, 2);
});

test("the decoder keeps its own stop after reload", async t => {
  const {page, live, start, notice, confirm, calls, keep, requests} = await desk(t);
  await live.getByText("Receiver available.").waitFor();
  await live.getByRole("combobox", {name: "Mode", exact: true}).selectOption("rtl_433");
  await notice.check();
  await start.tap();
  await confirm();
  await page.locator('[data-result="listen.watch"]').getByText("Weather", {exact: true}).first().waitFor();
  assert.ok(!await keep.isVisible());
  await page.reload();
  await live.getByRole("button", {name: /Stop decoder on/}).tap();
  await live.getByText(/Receiver released/).waitFor();
  assert.equal(calls("halt").length, 1);
  assert.equal(calls("halt")[0].request.decoder, true);
  assert.ok(!requests.some(path => path.endsWith("/pcm")));
});

test("two receivers come free in reverse order without changing either choice", async t => {
  const {begin, tab, tell, live, calls, select, errors} = await desk(t);
  const first = await begin();
  const key = await select.inputValue();
  const secondPage = await tab(path);
  const other = secondPage.getByRole("region", {name: "Live listening"});
  await other.getByRole("button", {name: /Stop audio on RTL-SDR #2/}).waitFor();
  const choose = other.getByRole("combobox", {name: "Receiver", exact: true});
  await choose.selectOption({label: "RTL-SDR #7"});
  const next = await choose.inputValue();
  await other.getByLabel(/I understand/).check();
  await other.getByRole("button", {name: /^Start receiver/}).tap();
  await secondPage.getByRole("dialog").getByText("Confirm", {exact: true}).click();
  await other.getByText(/Receiving 99500000/).waitFor();
  const second = calls("start").at(-1).reply.result.runId;
  assert.notEqual(first, second);
  await tell("hold private-serial");
  await tell("hold second");
  await tell("stop private-serial");
  await tell("stop second");
  await live.getByText(/last run still holds/).waitFor();
  await other.getByText(/last run still holds/).waitFor();
  await tell("release second");
  await other.getByText(/Receiver free/).waitFor();
  assert.ok(await live.getByText(/last run still holds/).isVisible());
  await tell("release private-serial");
  await live.getByText(/Receiver free/).waitFor();
  assert.equal(await select.inputValue(), key);
  assert.equal(await choose.inputValue(), next);
  assert.equal(calls("discover").length, 4);
  assert.equal(calls("start").length, 4);
  assert.deepEqual(errors, []);
});

test("an intervening owner invalidates a held availability reply", async t => {
  const {live, begin, start, notice, hold, tell, button, calls} = await desk(t);
  await begin();
  const check = hold(entry => entry.id === "listen.discover");
  await button("Stop receiver").tap();
  await check.arrived;
  await tell("claim");
  await live.getByText(/A different job has this receiver/).waitFor();
  check.release();
  await notice.check();
  assert.ok(await start.isDisabled());
  await tell("free");
  await live.getByText(/Refresh receivers to check/).waitFor();
  assert.equal(calls("discover").length, 2);
  assert.ok(await start.isDisabled() && !await notice.isChecked());
});

test("after a lost read, dim the list, keep Stop, retry and preserve the edit", async t => {
  const {page, live, begin, button, calls, errors} = await desk(t);
  await begin();
  const field = live.getByLabel("Frequency (Hz)");
  await field.fill("99900000");
  let failing = true;
  await page.route("**/api/work/invoke", route =>
    failing && route.request().postDataJSON().id === "listen.watch" ? route.abort() : route.fallback());
  await page.locator('[data-result="listen.watch"][data-stale=true]').waitFor();
  await live.getByText(/No status since/).waitFor();
  assert.ok(await button("Stop receiver").isEnabled());
  assert.equal(await field.inputValue(), "99900000");
  failing = false;
  await live.getByText(/No status since/).waitFor({state: "hidden", timeout: 30000});
  assert.equal(calls("start").length, 2);
  assert.equal(calls("discover").length, 1);
  assert.deepEqual(errors, []);
});

test("losing operator access silences playback but leaves the exact Stop in reach", async t => {
  const {page, begin, calls, button, live, notice, requests, errors} = await desk(t);
  const run = await begin();
  const mono = () => requests.filter(path => path.endsWith("/pcm")).length;
  assert.ok(mono() > 0);
  assert.ok(await page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    return workspace.update({documentId: boot.documentId, revision: boot.revision + 1,
      role: "viewer", denied: true});
  }));
  await live.getByText(/Reconnect to check/).waitFor();
  assert.ok(!await notice.isChecked());
  const count = mono();
  await button("Stop receiver").tap();
  await live.getByText(/Receiver released/).waitFor();
  assert.equal(mono(), count);
  assert.deepEqual(calls("halt").map(row => row.request), [{runId: run, decoder: false}]);
  assert.equal(calls("discover").length, 1);
  assert.equal(calls("start").length, 2);
  assert.deepEqual(errors, []);
});
