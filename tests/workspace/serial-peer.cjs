"use strict";

// A headless page on the real workspace, the app's own Socket.IO handlers and simulated boards.
// The page's requests and its polling socket go over stdio to tests/workspace/test_wire_terminal.py,
// which answers them with the Flask test client. Nothing reaches a port, a radio or the network.

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");

const origin = "https://workspace.invalid";

async function open(t, start, ...options) {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_terminal", start, ...options], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const closed = once(app, "close");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  let line = Promise.resolve();
  // One question at a time, in order.
  function ask(data) {
    const asked = line.then(async () => {
      app.stdin.write(JSON.stringify(data) + "\n");
      const reply = await replies.next();
      assert.ok(!reply.done);
      return JSON.parse(reply.value);
    });
    line = asked.catch(() => {});
    return asked;
  }
  t.after(async () => {
    app.stdin.end();
    await browser.close();
    assert.deepEqual(await closed, [0, null]);
  });

  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 900}});
  page.setDefaultTimeout(8000);
  // The first navigation also waits for Python to start Flask. Page assets then
  // pass through the same pipe one at a time, even on a busy machine.
  page.setDefaultNavigationTimeout(60000);
  const errors = [], posts = [];
  page.on("pageerror", error => errors.push(error.message));

  // Engine.IO long polling, held in this process. Each event the app emits to the test peer
  // is queued for the page's next poll.
  let next = 0, active;
  function push(peer, packet) {
    peer.queue.push(packet);
    peer.wake?.();
  }
  const deliver = (reply, peer = active) => {
    for (const event of reply.events || []) push(peer, "42" + JSON.stringify(event));
    return reply;
  };
  async function poll(route, peer) {
    if (!peer.queue.length) await new Promise(resolve => { peer.wake = resolve; });
    peer.wake = null;
    await route.fulfill({status: 200, contentType: "text/plain; charset=UTF-8",
      body: peer === active ? peer.queue.splice(0).join("\x1e") : "1"}).catch(() => {});
  }
  async function socket(route, request, url) {
    const text = body => route.fulfill({status: 200, contentType: "text/plain; charset=UTF-8", body});
    const sid = url.searchParams.get("sid");
    if (request.method() === "GET" && !sid) {
      active?.wake?.();
      active = {sid: String(++next), queue: [], wake: null};
      return text("0" + JSON.stringify({sid: active.sid, upgrades: [], pingInterval: 600000,
        pingTimeout: 600000, maxPayload: 1000000}));
    }
    if (request.postData() === "1") await page.beforeClose?.();
    const peer = active;
    if (sid !== peer.sid) return text("1");
    if (request.method() === "GET") return poll(route, peer);
    for (const packet of (request.postData() || "").split("\x1e")) {
      if (packet === "1") {
        // The page closed its transport: the app's socket goes with it.
        await ask({socket: "disconnect"});
      } else if (packet.startsWith("40")) {
        const reply = await ask({socket: "connect", auth: JSON.parse(packet.slice(2) || "{}")});
        page.onConnected?.();
        push(peer, reply.connected ? '40{"sid":"page"}' : '44{"message":"refused"}');
        deliver(reply, peer);
      } else if (packet.startsWith("42")) {
        // An event that asks for an acknowledgement carries its number before the array.
        const [, id, json] = packet.match(/^42(\d*)(\[[\s\S]*)$/);
        const [name, data] = JSON.parse(json);
        const reply = deliver(await ask({socket: "emit", name, data, ack: id !== ""}), peer);
        if (id !== "") {
          await page.beforeAck?.(name, reply.ack);
          if (!page.loseAck?.(name, reply.ack)) push(peer, "43" + id + JSON.stringify([reply.ack ?? null]));
        }
      }
    }
    return text("ok");
  }

  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname + url.search;
    if (url.origin !== origin) {
      errors.push(url.href);
      return route.abort();
    }
    if (url.pathname === "/socket.io/") return socket(route, request, url);
    if (start === "/reform") {
      const asset = /^\/static\/.+\.(js|css)$/.test(url.pathname);
      if (!asset && path !== "/reform" && path !== "/api/devices") return route.abort();
    } else if (!(/^\/api\/work\/describe\?page=(inventory|preferences)$/.test(path) || url.pathname.startsWith("/work/") ||
        url.pathname === "/static/vendor/socket.io.min.js" ||
        // The older terminal page and what its frame loads.
        url.pathname.startsWith("/terminal/") || url.pathname === "/static/style.css" ||
        url.pathname === "/manifest.webmanifest" ||
        ["/api/work/commands", "/api/work/invoke", "/api/work/boards", "/api/work/query"]
          .includes(url.pathname))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const body = request.postData();
    const event = url.pathname === "/api/work/invoke" && body ? JSON.parse(body) : null;
    if (event) posts.push(event);
    const reply = await ask({path, body, headers: request.headers()});
    // A test can hold a reply after the app has acted on the request.
    if (event && page.hold) await page.hold(event);
    if (event && page.lose?.(event)) return route.fulfill({status: 502, body: ""});
    return route.fulfill(reply);
  }, {socket: true});

  return {
    page, errors, posts, origin,
    closeTransport() {
      push(active, "1");
    },
    async say(port, text) {
      deliver(await ask({say: [port, text]}));
    },
    async delayLines(port, lines) {
      const reply = await ask({say: [port, lines]});
      return () => deliver(reply);
    },
    async emptyCommand(port) {
      deliver(await ask({socket: "emit", name: "send_command", data: {port, command: ""}}));
    },
    async refused(port) {
      deliver(await ask({refused: port}));
    },
    async link(port, connected) {
      deliver(await ask({link: [port, connected]}));
    },
    async wire(port) {
      return (await ask({wire: port})).wire;
    },
    // Spend the app's command budget, then move its rate-limit clock past the window.
    async exhaust() {
      deliver(await ask({exhaust: true}));
    },
    async later(seconds) {
      deliver(await ask({later: seconds}));
    },
  };
}

async function stopWhile(rig, id, press) {
  const {page} = rig;
  let asked, release;
  const started = new Promise(resolve => { asked = resolve; });
  const held = new Promise(resolve => { release = resolve; });
  page.hold = event => event.id === id ? (asked(), held) : null;
  await page.route("**/api/broadcast/intent", route => {
    assert.equal(route.request().postDataJSON().verb, "stop_all");
    return route.fulfill({json: {}});
  }, {times: 1});
  await press();
  await started;
  await page.keyboard.press("Control+Shift+F12");
  page.hold = null;
  release();
}

module.exports = {open, stopWhile};
