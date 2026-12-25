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

// `py` starts Python as a child of its own, so ending only the launcher leaves Python running.
function kill(pid) {
  if (process.platform === "win32") {
    spawnSync("taskkill", ["/pid", String(pid), "/T", "/F"], { windowsHide: true, timeout: KILL_MS });
    return;
  }
  try {
    process.kill(pid, "SIGKILL");
  } catch {
    // It has already ended.
  }
}

// Starts the Python test client named by `module`, which answers one JSON line for each line
// it is sent, and a page for it to serve. `first` is the line the client prints as it starts.
//
// The page asks the app for state until it closes, so at the end of a test a request still in
// flight gets its reply before the client is told to end. A client ended first fails whichever
// case is running. Each step of the ending has a limit. A step that passes its limit is left
// behind, the later steps still run, a browser or a client that will not end is killed, and the
// test fails naming what was late and anything still running after that.
async function deskClient(t, module, { routesMs = 5000, browserMs = 15000, clientMs = 15000 } = {}) {
  const app = spawn("py", ["-3.12", "-m", module],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const ended = once(app, "close").then(([code]) => code);
  let browser, browserPid, page;
  t.after(async () => {
    const late = [];
    try {
      if (page && !page.isClosed() &&
          await within(page.unrouteAll({ behavior: "wait" }), routesMs) === LATE) {
        late.push("a request from the page was still waiting for its reply");
      }
      if (browser && await within(browser.close(), browserMs) === LATE) {
        late.push("the browser did not close");
        const gone = once(browser, "disconnected");
        kill(browserPid);
        if (browser.isConnected() && await within(gone, KILL_MS) === LATE) {
          late.push("the browser is still running");
        }
      }
    } finally {
      app.stdin.end();
    }
    let code = await within(ended, clientMs);
    if (code === LATE) {
      late.push("the test client did not end");
      kill(app.pid);
      code = await within(ended, KILL_MS);
      if (code === LATE) late.push("the test client is still running");
    }
    assert.deepEqual(late, []);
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
