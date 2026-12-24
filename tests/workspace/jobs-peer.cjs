"use strict";
const assert = require("node:assert/strict");

module.exports = async function jobsPeer(page, origin, app) {
  // Transport stays in memory. Flask authenticates the peer and emits each progress event.
  let poll, connections = 0;
  const queue = [];
  function flush() {
    if (!poll || !queue.length) return;
    const reply = poll;
    poll = null;
    return reply.fulfill({body: queue.splice(0).join("\x1e")});
  }
  const peer = {
    get connections() { return connections; },
    send(data) { queue.push(data); return flush(); },
    close() { return this.send("1"); }
  };
  await page.route(origin + "/socket.io/**", async route => {
    const request = route.request();
    const query = new URL(request.url()).searchParams;
    assert.equal(query.get("transport"), "polling");
    if (!query.has("sid")) {
      ++connections;
      return route.fulfill({body: '0{"sid":"offline","upgrades":[],"pingInterval":60000,"pingTimeout":60000}'});
    }
    if (request.method() === "GET") {
      poll = route;
      return flush();
    }
    const message = request.postData();
    if (message.startsWith("40")) {
      await app.request({auth: JSON.parse(message.slice(2))});
      await peer.send('40{"sid":"offline"}');
    }
    return route.fulfill({body: "ok"});
  });
  await page.routeWebSocket("**/*", socket => socket.close());
  return peer;
};
