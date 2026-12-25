"use strict";

const assert = require("node:assert/strict");
const { spawn, spawnSync } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { chromium } = require("playwright-core");

const LATE = Symbol("late");
const KILL_MS = 5000;

function within(promise, ms) {
  let timer;
  const late = new Promise(resolve => { timer = setTimeout(resolve, ms, LATE); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

function alive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return error.code === "EPERM";
  }
}

async function gone(pid, ms) {
  for (const until = Date.now() + ms; alive(pid); ) {
    if (Date.now() >= until) return false;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  return true;
}

// `py` starts Python as a child of its own, so ending only the launcher leaves Python running.
function kill(pid) {
  if (process.platform === "win32") {
    const done = spawnSync("taskkill", ["/pid", String(pid), "/T", "/F"],
      { windowsHide: true, timeout: KILL_MS });
    return done.error ? done.error.message : "";
  }
  try {
    process.kill(pid, "SIGKILL");
    return "";
  } catch (error) {
    return error.message;
  }
}

// Whether the process ended is read from its id, not from what closing it said.
async function left(name, pid, graceMs) {
  if (await gone(pid, graceMs)) return [];
  const said = kill(pid);
  if (await gone(pid, KILL_MS)) return [name + " did not end and was killed"];
  return [name + " is still running" + (said ? " (" + said + ")" : "")];
}

// Starts the Python test client named by `module`, which answers one JSON line for each line
// it is sent, and a page for it to serve. `first` is the line the client prints as it starts.
//
// The page asks the app for state until it closes, so at the end of a test a request still in
// flight gets its reply before the client is told to end. A client ended first fails whichever
// case is running. Every step of the ending runs whatever the step before it did, and each has
// a limit. A step that fails or runs late, a browser or client that had to be killed, and one
// still running after that each fail the test by name.
async function deskClient(t, module, { routesMs = 5000, browserMs = 15000, clientMs = 15000 } = {}) {
  const app = spawn("py", ["-3.12", "-m", module],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const exit = once(app, "close").then(([code]) => code);
  let browser, browserPid, page;
  t.after(async () => {
    const faults = [];
    async function step(what, work, ms) {
      try {
        if (await within(work(), ms) !== LATE) return true;
        faults.push(what + " did not finish in time");
      } catch (error) {
        faults.push(what + " failed: " + error.message);
      }
      return false;
    }
    if (page && !page.isClosed()) {
      await step("answering the page's requests in flight",
        () => page.unrouteAll({ behavior: "wait" }), routesMs);
    }
    if (browser) {
      const closed = await step("closing the browser", () => browser.close(), browserMs);
      if (browserPid) faults.push(...await left("the browser", browserPid, closed ? KILL_MS : 0));
    }
    await step("ending the test client's input", async () => app.stdin.end(), KILL_MS);
    let code = await within(exit, clientMs);
    faults.push(...await left("the test client", app.pid, 0));
    if (code === LATE) code = await within(exit, KILL_MS);
    assert.deepEqual(faults, []);
    assert.equal(code, 0);
  });

  const lines = createInterface({ input: app.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "Desktop test client stopped");
    return JSON.parse(line.value);
  }
  const first = await receive();
  let queue = Promise.resolve();
  function send(message) {
    queue = queue.then(() => {
      app.stdin.write(JSON.stringify(message) + "\n");
      return receive();
    });
    return queue;
  }

  browser = await chromium.launch({ channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"] });
  const session = await browser.newBrowserCDPSession();
  const { processInfo } = await session.send("SystemInfo.getProcessInfo");
  browserPid = processInfo.find(one => one.type === "browser").id;
  await session.detach();
  page = await browser.newPage({ serviceWorkers: "block" });
  return { first, send, page };
}

module.exports = { deskClient };
