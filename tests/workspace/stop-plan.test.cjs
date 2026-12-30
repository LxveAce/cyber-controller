"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright-core");
const {withOfflinePage} = require("./headless.cjs");

const read = file => readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
const html = read("shell.html")
  .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
  .replace(/{% if standalone %}.*?{% endif %}/, "")
  .replace("</head>", () => "<style>" + read("kit/frame.css") + "</style></head>")
  .replace("</body>", () => "<script>" + read("kit/frame.js") + "</script></body>");
const plan = "/api/broadcast/intents?view=stop_plan";
const stop = "/api/broadcast/intent";
const button = (root, name) => root.getByRole("button", {name, exact: true});
const region = (page, name) => page.getByRole("region", {name, exact: true});
const focused = node => node.evaluate(el => el === document.activeElement);
const note = "A note from the planner.";
const reply = words => ({stop_plan: [{port: "A", words}], note});

let browser;
test.before(async () => {
  browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
});
test.after(() => browser.close());

function exercise(run, role = "operator", host = "browser") {
  return withOfflinePage(browser, {}, {html, fixtures: {}, mount() {}}, async page => {
    await page.evaluate(({role, host}) => {
      const stored = new Map();
      Object.defineProperty(window, "sessionStorage", {value: {
        getItem: key => stored.get(key) ?? null,
        setItem: (key, value) => stored.set(key, value),
        removeItem: key => stored.delete(key),
      }});
      window.calls = [];
      window.initial = {documentId: "sample", revision: 1, role, host, connected: true,
        devices: [{id: "A", port: "A"}], receiptKey: "sample"};
      const requests = [];
      window.answer = (index, body, status = 200) => {
        requests[index]({status, json: async () => body});
      };
      window.frame = WorkspaceFrame.mount(document, {
        initial, now: () => new Date(2000, 0, 1, 15, 4, 5),
        fetch(url, {method = "GET", body} = {}) {
          calls.push([method, url, body]);
          return new Promise(resolve => requests.push(resolve));
        },
      });
    }, {role, host});
    const main = page.getByRole("main");
    const open = button(main, "STOP ALL plan");
    const section = region(main, "STOP ALL plan");
    const refresh = button(section, "Refresh plan");
    const hide = button(section, "Hide plan");
    const answer = (index, body, status) => page.evaluate(args => answer(...args), [index, body, status]);
    await run({page, main, open, section, refresh, hide, answer});
  });
}

for (const host of ["browser", "webview", "qtwebengine"]) {
  for (const role of ["operator", "viewer"]) {
    test(role + " opens the plan by keyboard in " + host, () =>
      exercise(async ({page, main, open, section, hide, refresh, answer}) => {
        assert.equal(await open.isVisible(), true);
        await main.focus();
        await page.keyboard.press("Tab");
        assert.ok(await focused(open));
        await page.keyboard.press("Enter");
        assert.ok(await focused(hide));
        assert.ok(await section.getByRole("heading", {name: "STOP ALL plan"}).isVisible());
        assert.deepEqual(await page.evaluate(() => calls), [["GET", plan, undefined]]);
        const first = "A: <b>words from this board</b>.";
        await answer(0, reply(first));
        assert.equal(await section.getByRole("listitem").textContent(), first);
        assert.match(await section.innerText(), /04:05/);
        assert.ok(await section.getByText(note, {exact: true}).isVisible());
        await refresh.click();
        await answer(1, reply("A: the name changed."));
        assert.equal(await section.getByRole("listitem").textContent(), "A: the name changed.");
        assert.ok(!(await section.innerText()).includes(first));
        await hide.click();
        assert.ok(await focused(open));
        assert.ok(await section.isHidden());
        assert.equal(await page.evaluate(() => calls.length), 2);
        assert.equal(await page.evaluate(() => sessionStorage.getItem("workspace.stop")), null);
      }, role, host));
  }
}

test("two presses leave immediately and a late read cannot replace either result", () =>
  exercise(async ({page, main, open, section, refresh, answer}) => {
    await open.click();
    await answer(0, reply("A: before the press."));
    const emergency = button(page.getByRole("toolbar"), "STOP ALL");
    await refresh.click();
    await emergency.click();
    await page.keyboard.press("Control+Shift+F12");
    const post = ["POST", stop, JSON.stringify({verb: "stop_all"})];
    assert.deepEqual(await page.evaluate(() => calls), [
      ["GET", plan, undefined], ["GET", plan, undefined], post, post,
    ]);
    for (const index of [3, 2]) await answer(index, {results: [{port: "A", status: "sent"}]});
    const results = region(main, "STOP ALL");
    assert.equal(await results.getByRole("cell", {name: "Sent", exact: true}).count(), 2);
    await answer(1, reply("A: late."));
    assert.match(await section.innerText(), /before the last STOP ALL press/);
    assert.doesNotMatch(await section.innerText(), /late/);
    assert.doesNotMatch(await results.innerText(), /before the press|late|planner/);
    assert.doesNotMatch(await page.evaluate(() => sessionStorage.getItem("workspace.stop")),
      /before the press|late|planner/);
    await refresh.click();
    await answer(4, reply("A: current."));
    await emergency.click();
    assert.match(await section.innerText(), /read before the last STOP ALL press/);
    assert.ok(await section.getByText("A: current.", {exact: true}).isVisible());
  }));

test("only the newest complete read can fill the plan", () =>
  exercise(async ({page, open, section, refresh, answer}) => {
    await open.click();
    await refresh.click();
    await answer(1, {stop_plan: [], note});
    await answer(0, reply("A: older."));
    assert.ok(await section.getByText("No board is connected.").isVisible());
    assert.doesNotMatch(await section.innerText(), /older/);
    const failures = [[503, reply("A: unavailable.")], [200, {}], [200, {stop_plan: [null]}],
      [200, {stop_plan: [{port: 4, words: "bad"}]}], [200, {stop_plan: [{port: "A"}]}]];
    for (const [index, [status, body]] of failures.entries()) {
      await refresh.click();
      await answer(index + 2, body, status);
      assert.ok(await section.getByText("The plan could not be read. STOP ALL is not affected.",
        {exact: true}).isVisible());
      assert.equal(await section.getByRole("listitem").count(), 0);
    }
    assert.ok(await button(page.getByRole("toolbar"), "STOP ALL").isEnabled());
  }));

test("hide, sign out, loss of access and disconnect retire outstanding reads", () =>
  exercise(async ({page, open, section, hide, answer}) => {
    for (const [index, action] of ["hide", "sign out", "denied", "lock", "offline"].entries()) {
      await open.click();
      if (action === "hide") await hide.click();
      if (action === "sign out") {
        await page.evaluate(() => { document.getElementById("sign-out").hidden = false; });
        await button(page.getByRole("banner"), "Sign out").click();
      }
      if (action === "denied") await page.evaluate(() => frame.statusFailed("Signed out", true));
      if (action === "lock") await page.evaluate(() => frame.update({...initial, revision: 2, role: "viewer"}));
      if (action === "offline") await page.evaluate(() => frame.update({...initial, revision: 3, connected: false}));
      await answer(index, reply("A: expired."));
      assert.ok(await section.isHidden(), action);
      assert.doesNotMatch(await page.getByRole("main").textContent(), /expired/);
    }
    assert.ok(await open.isHidden());
    assert.ok(await button(page.getByRole("toolbar"), "STOP ALL").isEnabled());
  }));
