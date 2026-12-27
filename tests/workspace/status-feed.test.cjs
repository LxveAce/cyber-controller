"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {workspace} = require("./served.cjs");

const path = "/work/settings/notifications";
const ready = page => page.waitForFunction(() => typeof window.workspace?.attempt === "function");
const rawHas = (page, word) => page.waitForFunction(
  text => document.getElementById("work-raw").textContent.includes(text), word);

test("a fresh served page draws the real status response without a dialog", async t => {
  const page = await workspace(t);
  const reply = page.waitForResponse(response => response.url().endsWith("/api/work/status"));
  await page.goto("/work/operate/calculator");
  await ready(page);
  const status = await (await reply).json();
  await page.waitForFunction(() => document.querySelector("#activity").textContent.includes("s ago"));
  const shown = await page.evaluate(() => ["activity", "lamp", "warnings", "drive", "dock-tab-alerts-pane"]
    .map(id => document.getElementById(id).textContent));
  t.diagnostic(JSON.stringify(shown));
  assert.match(shown[0], /0 recording.*0 running.*TX 0.*No device selected/);
  assert.equal(shown[1], "SAFE");
  assert.equal(shown[2], "0 warnings");
  assert.equal(shown[3], "Drive · 0 queued · No notices");
  assert.equal(shown[4], "No current alerts");
  assert.deepEqual(status.failures, []);
  assert.equal(await page.locator("dialog[open]").count(), 0);
});

async function feed(t, url = path) {
  const page = await workspace(t);
  await page.clock.install();
  await page.addInitScript(() => {
    const handlers = {};
    window.io = options => window.testSocket = {
      options, connected: false, on(event, fn) { (handlers[event] ??= []).push(fn); },
      off() {}, emit(event) { this.requested = event; }, disconnect() {}
    };
    window.eventForTest = (name, data) => {
      return Promise.all((handlers[name] || []).map(fn => fn(data)));
    };
    window.pushStatus = (revision, value, fields = {}) => {
      const at = Date.now() / 1000;
      eventForTest("workspace_status", {instance: "a", revision, at, safety: {at, good_for: 30, value}, ...fields});
    };
  });
  await page.route("**/api/work/status", route => route.fulfill({json: {
    instance: "a", at: Date.now() / 1000, revision: 1, safety: {at: Date.now() / 1000, good_for: 30, value: {armed: false, sure: true}}
  }}));
  await page.goto(url);
  await ready(page);
  await page.locator("#lamp").filter({hasText: "SAFE"}).waitFor();
  return page;
}

const safety = {
  still_running: [{port: "demo", what: ["survey"]}],
  not_known: [{why: "ended_armed", words: "Another board lost contact while armed."}]
};
const summary = "demo · No stop observed for survey · 1 more";
const line = page => page.locator("#field-safety-root");

async function checkLine(page, words) {
  assert.equal(await line(page).isVisible(), true, words);
  assert.equal(await line(page).getAttribute("role"), "status");
  assert.equal(await line(page).locator("span").textContent(), words);
  assert.deepEqual(await line(page).getByRole("button", {includeHidden: true}).allTextContents(), ["Details"]);
}

test("a viewer keeps one safety announcement through quiet, dismissals and failed alerts", async t => {
  const page = await feed(t);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.evaluate(state => {
    const root = document.querySelector("#field-safety-root");
    window.changes = [];
    new MutationObserver(() => changes.push(root.innerText))
      .observe(root, {subtree: true, characterData: true, childList: true});
    const alerts = {at: Date.now() / 1000, good_for: 30, value: [{state: "dismissed"}], temporary: true};
    pushStatus(2, state, {alerts, operator: true});
  }, safety);
  await checkLine(page, summary);
  assert.equal(await page.locator("#field-safety-root + #announcements").count(), 1);
  await page.evaluate(state => {
    pushStatus(3, state, {operator: true, alerts: {value: null, unknown_because: "Alerts unavailable"}});
  }, safety);
  await checkLine(page, summary);
  await page.evaluate(state => {
    pushStatus(4, state, {operator: false, alerts: {value: null, unknown_because: "Local operator access required."}});
  }, safety);
  await page.clock.fastForward(1100);
  await checkLine(page, summary);
  assert.equal(await page.evaluate(() => changes.length), 1);
  await line(page).getByRole("button").click();
  assert.equal(await page.locator("#dialog-title").textContent(), "Safety evidence");
  assert.match(await page.locator("#evidence").innerText(), /Another board lost contact/);
  await page.evaluate(state => pushStatus(5, state, {operator: false}), {not_known: safety.not_known});
  await checkLine(page, safety.not_known[0].words);
  assert.equal(await page.locator("#details").isVisible(), true);
  await page.locator("#cancel").click();
  assert.equal(await page.evaluate(() => changes.length), 2);
  assert.deepEqual(errors, []);
});

test("only a current reading clears the safety line after expiry, read failure or disconnect", async t => {
  const page = await feed(t, "/work/operate/calculator");
  await page.evaluate(state => {
    const at = Date.now() / 1000;
    pushStatus(2, state, {safety: {at, good_for: 2, value: state}});
  }, safety);
  await page.clock.fastForward(2100);
  const stale = "Last known · " + summary;
  await checkLine(page, stale);
  await page.evaluate(() => pushStatus(3, null,
    {safety: {at: Date.now() / 1000 - 31, good_for: 30, value: {still_running: [], not_known: []}}}));
  await checkLine(page, stale);
  await page.evaluate(state => pushStatus(4, state), safety);
  await checkLine(page, summary);
  await page.evaluate(() => pushStatus(5, null));
  await checkLine(page, stale);
  await page.evaluate(async state => {
    pushStatus(6, state);
    const fetch = window.fetch;
    window.fetch = (url, options) => url === "/api/work/status"
      ? Promise.resolve(new Response(null, {status: 503})) : fetch(url, options);
    await eventForTest("safety_changed");
  }, safety);
  await checkLine(page, stale);
  await page.clock.fastForward(1100);
  await checkLine(page, stale);
  await page.evaluate(() => pushStatus(7, {still_running: [], not_known: []}));
  assert.equal(await line(page).isVisible(), false);
  await page.evaluate(state => {
    pushStatus(8, state);
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    workspace.update({documentId: boot.documentId, revision: boot.revision + 1, connected: false});
  }, safety);
  await checkLine(page, stale);
});

test("the detached document mirrors current and last known safety beside STOP ALL", async t => {
  const page = await feed(t, "/work/devices/inventory");
  await page.evaluate(state => pushStatus(2, state), safety);
  const [child] = await Promise.all([page.waitForEvent("popup"),
    page.locator("#tools button").filter({hasText: "Detach"}).click()]);
  assert.equal(await child.evaluate(() => getComputedStyle(document.body).display), "grid");
  await checkLine(child, summary);
  for (const target of [page, child]) {
    const colors = new Set();
    for (const [width, theme] of [[360, "light"], [1280, "dark"]]) {
      await target.setViewportSize({width, height: 720});
      await target.evaluate(theme => { document.body.dataset.theme = theme; }, theme);
      colors.add(await line(target).evaluate(root => getComputedStyle(root).color));
      assert.ok(await line(target).evaluate(root => {
        const box = root.getBoundingClientRect();
        const stop = document.querySelector("#stop-all, .ws-detach-bar .ws-danger").getBoundingClientRect();
        return box.left >= 0 && box.right <= innerWidth && box.top >= stop.bottom &&
          box.bottom <= innerHeight && root.scrollWidth <= root.clientWidth;
      }), theme + " at " + width);
    }
    assert.equal(colors.size, 2);
  }
  await page.evaluate(() => pushStatus(3, null));
  await checkLine(child, "Last known · " + summary);
  await line(child).getByRole("button").click();
  assert.equal(await page.locator("#details").isVisible(), true);
  assert.match(await page.locator("#evidence").innerText(), /Last known · Another board lost contact/);
  await page.locator("#cancel").click();
  await page.evaluate(() => pushStatus(4, {still_running: [], not_known: []}));
  assert.equal(await line(child).isVisible(), false);
  await child.getByRole("button", {name: "Re-dock"}).click();
  assert.equal(await page.locator("#document").isVisible(), true);
});

test("a pending command and its review survive live readings", async t => {
  const page = await feed(t);
  const lamp = page.locator("#lamp");
  await lamp.filter({hasText: "SAFE"}).waitFor();
  let release;
  const hold = new Promise(resolve => { release = resolve; });
  const sent = page.waitForRequest(request => request.url().endsWith("/api/work/invoke") &&
    request.headers()["x-workspace-confirm"] && request.postDataJSON().id === "driveNotices.apply");
  await page.route("**/api/work/invoke", async route => {
    if (route.request().postDataJSON().id !== "driveNotices.apply") return route.continue();
    if (!route.request().headers()["x-workspace-confirm"]) {
      return route.fulfill({status: 428, json: {decision: "review", consequences: "Check notices."}});
    }
    await hold;
    return route.fulfill({status: 409, json: {}});
  });
  await page.evaluate(() => {
    window.command = workspace.attempt("driveNotices.apply", {mode: "quiet", stamp: "test"});
  });
  const review = page.locator("body > dialog[open]").filter({hasText: "Check notices."});
  await review.waitFor();
  await page.evaluate(() => {
    for (let revision = 2; revision <= 4; ++revision) pushStatus(revision, {armed_rules: ["test"]});
    pushStatus(4, {armed: false, sure: true});
    pushStatus(2, {armed: false, sure: true});
  });
  assert.equal(await lamp.textContent(), "ARMED");
  await review.getByText("Confirm", {exact: true}).click();
  await sent;
  await page.evaluate(() => pushStatus(5, {armed: false, sure: true}));
  assert.equal(await lamp.textContent(), "SAFE");
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.fetch = (url, options) => url === "/api/work/status"
      ? new Promise(resolve => { window.answer = resolve; }) : fetch(url, options);
  });
  release();
  await page.waitForFunction(() => typeof window.answer === "function", null, {timeout: 5000});
  assert.equal(await lamp.textContent(), "NOT SURE");
  await page.evaluate(() => {
    pushStatus(5, {armed: false, sure: true});
    const at = Date.now() / 1000;
    if (document.querySelector("#lamp").textContent !== "NOT SURE") throw Error("Early clear");
    answer(Response.json({instance: "a", revision: 5, at,
      safety: {value: {armed: false, sure: true}, at, good_for: 30}}));
  });
  await page.evaluate(() => window.command);
  await lamp.filter({hasText: "SAFE"}).waitFor();
  await page.clock.fastForward(31000);
  assert.equal(await lamp.textContent(), "NOT SURE");
});

test("partial counts and each reading expire without a document change", async t => {
  const page = await feed(t);
  await page.evaluate(() => {
    const at = Date.now() / 1000;
    const count = (n, complete, good_for) => ({value: {n, complete}, at, good_for});
    pushStatus(7, {armed: false, sure: true}, {
      transmitting: count(1, false, 2), recordings: count(2, false, 9),
      jobs: {value: [{kind: "flash", label: "Flash"}], complete: false, at, good_for: 4}
    });
  });
  const activity = page.locator("#activity");
  assert.equal(await page.locator("#tx").textContent(), "TX 1+");
  assert.match(await activity.innerText(), /2\+ recording.*1\+ running.*TX 1\+/);
  await page.clock.fastForward(3000);
  assert.equal(await page.locator("#tx").textContent(), "TX Unknown");
  assert.match(await activity.innerText(), /2\+ recording/);
  await page.clock.fastForward(8000);
  assert.match(await activity.innerText(), /Unknown recording.*Unknown running.*TX Unknown/);
  await page.evaluate(() => {
    const at = Date.now() / 1000;
    pushStatus(8, {}, {
      transmitting: {value: {n: 0, complete: false}, at, good_for: 10},
      jobs: {value: [], complete: false, at, good_for: 10},
      recordings: {value: {n: 0, complete: true}, at, good_for: 10}
    });
  });
  assert.equal(await page.locator("#tx").textContent(), "TX Unknown");
  assert.match(await activity.innerText(), /0 recording.*Unknown running/);
  assert.match(await page.locator("#dock-tab-tasks-pane").textContent(), /Unknown/);
});

test("dock readings expire and a task stop uses the page command and receipt", async t => {
  const page = await feed(t, "/work/scan/wifi");
  const tasks = page.locator("#dock-tab-tasks-pane");
  // The page's opening read is drawn first, so its reply cannot land on the stop's.
  await rawHas(page, "wifiSurvey");
  await page.evaluate(() => {
    const reading = value => ({value, at: Date.now() / 1000, good_for: 10});
    pushStatus(9, {}, {
      jobs: {...reading([{kind: "survey", label: "Survey", stop: {id: "wifi.stop", request: {runId: "sample"}}},
        {kind: "writing", label: "Writing", must_finish: true}]), complete: true},
      alerts: reading([{message: "Drive alert", severity: "high"}]),
      log: reading(["App ready"])
    });
    pushStatus(9, {}, {jobs: reading([])});
  });
  assert.match(await tasks.textContent(), /Survey.*Writing/);
  assert.match(await page.locator("#dock-tab-log-pane").textContent(), /App ready/);
  assert.match(await page.locator("#dock-tab-alerts-pane").textContent(), /Drive alert/);
  await page.locator("#dock-tab-tasks").click();
  const calls = [];
  let answer, release;
  const waited = new Promise(resolve => { answer = resolve; });
  const seen = new Promise(resolve => { release = resolve; });
  await page.route("**/api/work/invoke", async route => {
    const data = route.request().postDataJSON();
    // The page reads its surveys again once it hears the stop, and that reply replaces the
    // stop's in Raw. It is held until the stop's reply has been read there.
    if (data.id === "wifi.refresh") await seen;
    if (data.id !== "wifi.stop") return route.continue();
    calls.push(data);
    await waited;
    return route.fulfill({json: {...data, result: {kind: "wifiStop", runId: "sample"}}});
  });
  await tasks.getByRole("button", {name: /Stop/}).click();
  assert.match(await tasks.textContent(), /Waiting for a reply\./);
  answer();
  await rawHas(page, "wifiStop");
  assert.deepEqual(calls.map(row => row.request), [{runId: "sample"}]);
  const receipt = page.locator("#document").getByText("Stop requested. Waiting for the survey to end.");
  assert.equal(await receipt.count(), 1);
  assert.match(await tasks.textContent(), /Stop sent\. Waiting for the task to end\./);
  release();
  await rawHas(page, "wifiSurvey");
  assert.equal(await receipt.count(), 1);
  assert.match(await tasks.textContent(), /Stop sent\. Waiting for the task to end\./);
  await page.clock.fastForward(11000);
  assert.match(await tasks.textContent(), /Unknown/);
  assert.doesNotMatch(await page.locator("#dock-tab-log-pane").textContent(), /App ready/);
  assert.equal(await tasks.locator("button").count(), 0);
});

test("a dock stop keeps what it came to after the page's next reply", async t => {
  const page = await feed(t, "/work/scan/wifi");
  const tasks = page.locator("#dock-tab-tasks-pane");
  const told = () => page.evaluate(() => document.getElementById("command-announcement").textContent);
  const kept = () => tasks.getByRole("status").allTextContents();
  // The page reads once as it opens and, with no survey of its own running, not again unasked.
  await rawHas(page, "wifiSurvey");
  await page.evaluate(() => pushStatus(9, {armed: false, sure: true}, {jobs: {
    value: [{kind: "survey", label: "Survey", stop: {id: "wifi.stop", request: {runId: "sample"}}}],
    at: Date.now() / 1000, good_for: 30, complete: true}}));
  await page.locator("#dock-tab-tasks").click();
  // Every command's reply waits here until the test sends it, so nothing can change what a
  // step below is waiting to see.
  const arrived = [];
  const wanted = [];
  await page.route("**/api/work/invoke", route => {
    const next = wanted.shift();
    if (next) next(route);
    else arrived.push(route);
  });
  const asked = async id => {
    const route = arrived.shift() || await new Promise(resolve => wanted.push(resolve));
    assert.equal(route.request().postDataJSON().id, id);
    return route;
  };
  const refresh = page.locator("#document").getByRole("button", {name: "Refresh surveys", exact: true});
  const outcomes = [
    [route => route.fulfill({status: 409, json: {error: "Survey already ended.", refused: true}}),
      "Refused. Survey already ended.", "Stop not sent. Survey already ended."],
    [route => route.abort(), "Interrupted. State unknown. Check the log before trying again.",
      "Stop outcome unknown. It may have run. Check the task before sending it again."]
  ];
  for (const [answer, announced, line] of outcomes) {
    await tasks.getByRole("button", {name: "Stop Survey"}).click();
    const stop = await asked("wifi.stop");
    assert.deepEqual(await kept(), ["Waiting for a reply."]);
    await answer(stop);
    await tasks.getByRole("status").filter({hasText: line}).waitFor();
    assert.equal(await told(), announced);
    await refresh.click();
    const read = await asked("wifi.refresh");
    assert.equal(await told(), announced);
    // The page's own read is answered and the shell clears the announcement for it.
    await read.continue();
    await page.waitForFunction(() => !document.getElementById("command-announcement").textContent);
    assert.deepEqual(await kept(), [line]);
  }
  assert.equal(arrived.length, 0);
});

// A dock of its own with two tasks, one whose stop names its run and one whose stop names none.
// Each stop is answered by hand, and each list is a new revision unless it is the same one again.
const probe = page => page.evaluate(() => {
  const root = document.createElement("div");
  root.id = "probe";
  document.body.append(root);
  window.answers = {};
  const dock = CCDock.mount(root, {documentId: "probe", revision: 1, bindings: [],
    registry: {commands: [{id: "halt", dangerClass: ["STOP"]}], reason: () => null},
    attempt: (id, request) => new Promise(resolve => { answers[request.runId || "hub"] = resolve; })});
  const pane = root.querySelector("#probe-tab-tasks-pane");
  const rows = [{kind: "survey", label: "Survey", stop: {id: "halt", request: {runId: "sample"}}},
    {kind: "hub", label: "Hub", stop: {id: "halt", request: {}}}];
  let revision = 0;
  window.list = ({again = false, age = 0, value = rows, ...fields} = {}) => {
    const at = Date.now() / 1000 - age;
    if (!again) revision++;
    dock.setStatus({instance: "test", at, revision, jobs: {at, good_for: 10, complete: true, value, ...fields}});
  };
  window.press = label => [...pane.querySelectorAll("button")]
    .find(button => button.textContent === "Stop " + label).click();
  window.lines = () => [...pane.querySelectorAll("[role=status]")].map(line => line.textContent);
  window.hub = rows.slice(1);
  list();
});

test("a dock stop row gives its own outcome's reason, whatever is announced", async t => {
  const page = await feed(t);
  await probe(page);
  for (const [outcome, line] of [
    [{state: "refused", reason: "Survey already ended."}, "Stop not sent. Survey already ended."],
    [{state: "refused"}, "Stop not sent."]]) {
    await page.evaluate(outcome => {
      press("Survey");
      // Another command is refused, and announced, before the stop's own outcome arrives.
      document.getElementById("command-announcement").textContent = "Refused. Board busy.";
      answers.sample(outcome);
    }, outcome);
    assert.deepEqual(await page.evaluate(() => lines()), [line, ""]);
  }
});

test("a dock stop that names no run loses its sent line at the next whole task list", async t => {
  const page = await feed(t);
  await probe(page);
  const waiting = "Waiting for a reply.";
  const sent = "Stop sent. Waiting for the task to end.";
  const unknown = "Stop outcome unknown. It may have run. Check the task before sending it again.";
  const notSent = "Stop not sent. Hub is not running.";
  const after = (step, value) => page.evaluate(step, value).then(() => page.evaluate(() => lines()));
  assert.deepEqual(await after(() => { press("Survey"); press("Hub"); }), [waiting, waiting]);
  assert.deepEqual(await after(() => list()), [waiting, waiting]);
  assert.deepEqual(await after(() => { answers.sample({state: "done"}); answers.hub({state: "done"}); }),
    [sent, sent]);
  // A partial list, and one too old to be current, do not show which run is listed.
  assert.deepEqual(await after(() => list({complete: false})), [sent, sent]);
  assert.deepEqual(await after(() => list({age: 11})), []);
  assert.deepEqual(await after(() => list({complete: false})), [sent, sent]);
  assert.deepEqual(await after(() => list()), [sent, ""]);
  // The list already shown, delivered again, is as much a later list: its hub may be a new one.
  assert.deepEqual(await after(() => press("Hub")), [sent, waiting]);
  assert.deepEqual(await after(() => answers.hub({state: "done"})), [sent, sent]);
  assert.deepEqual(await after(() => list({again: true})), [sent, ""]);
  // What errs on the safe side stays on the hub's row across whole lists.
  for (const [outcome, line] of [[{state: "unknown"}, unknown],
    [{state: "refused", reason: "Hub is not running."}, notSent]]) {
    assert.deepEqual(await after(() => press("Hub")), [sent, waiting]);
    assert.deepEqual(await after(() => list()), [sent, waiting]);
    assert.deepEqual(await after(outcome => answers.hub(outcome), outcome), [sent, line]);
    assert.deepEqual(await after(() => list()), [sent, line]);
    assert.deepEqual(await after(() => list({again: true})), [sent, line]);
  }
  // A task that left a whole list starts clean when one like it is listed again.
  assert.deepEqual(await after(() => list({value: hub})), [notSent]);
  assert.deepEqual(await after(() => list()), ["", notSent]);
});

test("a newer poll survives a push and polling resumes on disconnect", async t => {
  const page = await feed(t);
  const lamp = page.locator("#lamp");
  await lamp.filter({hasText: "SAFE"}).waitFor();
  const transport = await page.evaluate(async () => {
    const fetch = window.fetch;
    window.fetch = (url, options) => url === "/api/work/status"
      ? new Promise(resolve => { window.releasePoll = resolve; }) : fetch(url, options);
    const read = eventForTest("safety_changed");
    testSocket.connected = true;
    await eventForTest("connect");
    pushStatus(2, {armed_rules: ["new"]});
    releasePoll(Response.json({instance: "a", at: Date.now() / 1000, revision: 3, safety: {
      at: Date.now() / 1000, good_for: 30, value: {armed: false, sure: true}
    }}));
    await read;
    window.fetch = fetch;
    return [testSocket.options.transports, testSocket.options.upgrade, testSocket.requested];
  });
  assert.deepEqual(transport, [["polling"], false, "watch_workspace_status"]);
  assert.equal(await lamp.textContent(), "SAFE");
  await page.evaluate(async () => {
    const fetch = window.fetch;
    window.fetch = () => new Promise(resolve => { window.releasePoll = resolve; });
    const read = eventForTest("safety_changed");
    pushStatus(4, {armed_rules: ["again"]});
    const at = Date.now() / 1000;
    releasePoll(Response.json({instance: "a", at, revision: 3, safety: {
      at, good_for: 30, value: {armed: false, sure: true}
    }}));
    await read;
    window.fetch = fetch;
  });
  assert.equal(await lamp.textContent(), "ARMED");
  await page.route("**/api/work/status", route => route.fulfill({json: {
    instance: "a", at: Date.now() / 1000, revision: 5, safety: {at: Date.now() / 1000, good_for: 30, value: {armed: false, sure: true}}
  }}));
  await page.evaluate(() => {
    testSocket.connected = false;
    return eventForTest("disconnect");
  });
  assert.equal(await lamp.textContent(), "SAFE");
});


test("server age survives clock skew, renewal and a new app instance", async t => {
  const page = await feed(t);
  await page.evaluate(() => {
    testSocket.connected = true;
    window.sendSample = (instance, revision, label, age) => {
      const reading = value => ({value, at: 100 - age, good_for: 10});
      pushStatus(revision, {}, {instance, at: 100, safety: reading({armed: false, sure: true}),
        jobs: {...reading([{kind: "task", label}]), complete: true},
        transmitting: reading({n: 2, complete: true})});
    };
    sendSample("a", 19, "Old", 11);
  });
  const lamp = page.locator("#lamp");
  const tasks = page.locator("#dock-tab-tasks-pane");
  assert.equal(await lamp.textContent(), "NOT SURE");
  assert.match(await tasks.textContent(), /Unknown/);
  await page.evaluate(() => sendSample("a", 20, "First", 7));
  assert.equal(await lamp.textContent(), "SAFE");
  assert.match(await tasks.textContent(), /First/);
  await page.clock.fastForward(2000);
  await page.evaluate(() => sendSample("a", 20, "Ignored", 0));
  await page.clock.fastForward(4000);
  assert.equal(await lamp.textContent(), "SAFE");
  assert.match(await tasks.textContent(), /First/);
  await page.clock.fastForward(7000);
  assert.equal(await lamp.textContent(), "NOT SURE");
  assert.match(await tasks.textContent(), /Unknown/);
  assert.equal(await page.locator("#tx").textContent(), "TX Unknown");
  await page.evaluate(() => sendSample("b", 1, "Restarted", 0));
  assert.match(await tasks.textContent(), /Restarted/);
  assert.equal(await lamp.textContent(), "SAFE");
});

test("an unanswered routine poll recovers within five seconds without a press", async t => {
  const page = await feed(t);
  const lamp = page.locator("#lamp");
  await page.clock.pauseAt(await page.evaluate(() => Date.now() + 1000));
  await page.evaluate(() => {
    const fetch = window.fetch;
    window.polls = 0;
    window.responding = false;
    window.fetch = (url, options) => {
      if (url !== "/api/work/status") return fetch(url, options);
      ++polls;
      if (!responding) return new Promise((_, reject) => {
        options.signal.addEventListener("abort", () => reject(options.signal.reason));
      });
      const at = Date.now() / 1000;
      return Promise.resolve(Response.json({instance: "a", at, revision: 3,
        safety: {at, good_for: 30, value: {armed_rules: ["current"]}}}));
    };
    pushStatus(2, {armed: false, sure: true});
  });
  await page.clock.runFor(31000);
  assert.equal(await lamp.textContent(), "NOT SURE");
  await page.evaluate(() => { window.responding = true; });
  await page.clock.runFor(5000);
  assert.equal(await lamp.textContent(), "ARMED");
  assert.equal(await page.evaluate(() => polls), 7);
});

test("a connected socket retries a failed or unanswered refresh every five seconds", async t => {
  const page = await feed(t);
  const lamp = page.locator("#lamp");
  await page.clock.pauseAt(await page.evaluate(() => Date.now() + 1000));
  await page.evaluate(async () => {
    testSocket.connected = true;
    pushStatus(2, {armed: false, sure: true});
    const fetch = window.fetch;
    window.reads = 0;
    window.fetch = (url, options) => {
      if (url !== "/api/work/status") return fetch(url, options);
      if (++reads === 1) return Promise.resolve(Response.json({}, {status: 503}));
      if (reads === 2) return new Promise((_, reject) => {
        options.signal.addEventListener("abort", () => reject(options.signal.reason));
      });
      const at = Date.now() / 1000;
      return Promise.resolve(Response.json({instance: "a", at, revision: 6,
        safety: {at, good_for: 30, value: {armed_rules: ["current"]}}}));
    };
    document.getElementById("refresh").click();
  });
  await page.clock.runFor(1);
  assert.match(await lamp.getAttribute("title"), /503/);
  await page.evaluate(() => {
    for (let n = 3; n <= 5; n++) pushStatus(n, {armed: false, sure: true});
  });
  assert.equal(await lamp.textContent(), "NOT SURE");
  await page.clock.runFor(4998);
  assert.equal(await page.evaluate(() => reads), 1);
  await page.clock.runFor(2);
  assert.equal(await page.evaluate(() => reads), 2);
  await page.clock.runFor(5000);
  assert.equal(await page.evaluate(() => reads), 3);
  assert.equal(await lamp.textContent(), "ARMED");
  await page.clock.runFor(5000);
  assert.equal(await page.evaluate(() => reads), 3);
});

test("a connected socket that falls quiet gets a watchdog poll", async t => {
  const page = await feed(t);
  await page.evaluate(() => {
    testSocket.connected = true;
    window.polls = 0;
    const fetch = window.fetch;
    window.fetch = (url, options) => {
      if (url === "/api/work/status") ++polls;
      return fetch(url, options);
    };
    pushStatus(8, {armed_rules: ["test"]});
  });
  await page.clock.fastForward(10000);
  assert.equal(await page.evaluate(() => polls), 0);
  await page.clock.fastForward(10000);
  assert.equal(await page.evaluate(() => polls), 1);
});

test("only a current task with a registered enabled STOP can issue a command", async t => {
  const page = await feed(t);
  const labels = await page.evaluate(() => {
    const root = document.createElement("div");
    root.id = "probe";
    document.body.append(root);
    window.calls = [];
    const commands = ["read", "disabled", "enabled"].map(id =>
      ({id, dangerClass: [id === "read" ? "READ" : "STOP"]}));
    const dock = CCDock.mount(root, {documentId: "probe", revision: 1, bindings: [],
      registry: {commands, reason: id => id === "disabled" ? "Unavailable" : null},
      attempt: (id, request) => {
        calls.push([id, request]);
        return {state: "done"};
      }});
    const tasks = root.querySelector("#probe-tab-tasks-pane");
    const show = revision => {
      const at = Date.now() / 1000;
      const value = ["unknown", "read", "disabled", "enabled"].map(id =>
        ({kind: "scan", label: id, stop: {id, request: {revision}}}));
      dock.setStatus({instance: "test", at, revision, jobs: {at, good_for: 10, complete: true, value}});
      return tasks.querySelector("button");
    };
    const old = show(1);
    window.latest = show(2);
    old.click();
    latest.click();
    return [...tasks.querySelectorAll("button")].map(button => button.textContent);
  });
  assert.deepEqual(labels, ["Stop enabled"]);
  await page.clock.setSystemTime(await page.evaluate(() => Date.now() + 11000));
  assert.deepEqual(await page.evaluate(() => { latest.click(); return calls; }), [["enabled", {revision: 2}]]);
});
