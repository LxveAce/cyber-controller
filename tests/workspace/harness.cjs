"use strict";

// Passed directly to the browser as well as used in Node. Keep all state per invocation.
function createHarness({ routes = {}, start = 0 } = {}) {
  const replies = new Map(Object.entries(structuredClone(routes)));
  const calls = [];
  const timers = new Map();
  if (!Number.isSafeInteger(start)) throw new RangeError("Expected integer start time");
  let time = start;
  let nextId = 0;

  function deadline(delay) {
    if (!Number.isSafeInteger(delay) || delay < 0 || !Number.isSafeInteger(time + delay)) {
      throw new RangeError("Expected non-negative milliseconds within clock range");
    }
    return time + delay;
  }

  function setTimeout(callback, delay = 0) {
    const id = ++nextId;
    timers.set(id, { at: deadline(delay), callback });
    return id;
  }

  function advance(milliseconds) {
    const end = deadline(milliseconds);
    for (let count = 0; ; count++) {
      let first;
      for (const [id, timer] of timers) {
        if (timer.at <= end && (!first || timer.at < first.at)) first = { id, ...timer };
      }
      if (!first) break;
      if (count === 10000) throw new Error("Too many timers in a single clock advance");
      time = first.at;
      timers.delete(first.id);
      first.callback();
    }
    time = Math.max(time, end);
  }

  async function fetch(path, { method = "GET" } = {}) {
    if (typeof path !== "string" || !/^\/(?!\/)[^\\\s]*$/.test(path)) {
      throw new Error("Expected a local fixture path");
    }
    const key = method.toUpperCase() + " " + path;
    if (!replies.has(key)) throw new Error("No synthetic response for " + key);
    calls.push({ key, at: time });
    const { status = 200, body } = replies.get(key);
    return Response.json(body, { status });
  }

  return {
    fetch, calls, now: () => time, setTimeout, advance,
    clearTimeout: id => timers.delete(id),
  };
}

function contrast(foreground, background) {
  function luminance(rgb) {
    const [r, g, b] = rgb.map(channel => {
      const value = channel / 255;
      return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  }
  const a = luminance(foreground);
  const b = luminance(background);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

module.exports = { createHarness, contrast };
