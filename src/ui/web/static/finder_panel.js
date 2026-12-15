(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCFinder = factory(root);
})(typeof window === "undefined" ? globalThis : window, function (browser) {
  "use strict";
  var WORDS = ["VERY COLD", "COLD", "WARM", "WARMER", "HOT", "VERY HOT", "HOLY MOLY!"];
  var GAPS = [1500, 1100, 800, 560, 360, 200, 85];
  var PITCHES = [1000, 1250, 1500, 1800, 2150, 2550, 3000];
  function meter(data) {
    var level = Number.isInteger(data.level) ? Math.max(0, Math.min(6, data.level)) : 0;
    return { level: level, word: data.state === "live" || data.state === "coasting" ? WORDS[level] : String(data.state || "listening").toUpperCase(),
      fraction: data.smoothed == null ? 0 : Math.max(0, Math.min(1, (data.smoothed + 110) / 70)),
      gap: GAPS[level], pitch: PITCHES[level], audible: data.state === "live" };
  }
  function trailPath(points) {
    var valid = (points || []).filter(function (p) { return Number.isFinite(p.lat) && Number.isFinite(p.lon); });
    if (!valid.length) return "";
    var lats = valid.map(function (p) { return p.lat; }), lons = valid.map(function (p) { return p.lon; });
    var south = Math.min.apply(null, lats), west = Math.min.apply(null, lons);
    var height = Math.max(0.0001, Math.max.apply(null, lats) - south);
    var width = Math.max(0.0001, Math.max.apply(null, lons) - west);
    return valid.map(function (p, i) { return (i ? "L" : "M") + (10 + 80 * (p.lon - west) / width).toFixed(1) + " " + (90 - 80 * (p.lat - south) / height).toFixed(1); }).join(" ");
  }
  function mapTrail(points) {
    return (points || []).filter(function (p) {
      return p && Number.isFinite(p.lat) && Math.abs(p.lat) <= 90 &&
        Number.isFinite(p.lon) && Math.abs(p.lon) <= 180 &&
        Number.isInteger(p.level) && p.level >= 0 && p.level <= 6;
    }).map(function (p) { return { lat: p.lat, lon: p.lon, level: p.level }; });
  }
  function drawTrail(map, points, fallback) {
    var trail = mapTrail(points);
    fallback.hidden = !!map;
    if (map) {
      if (trail.length) map.setTrail(trail);
      else map.clearTrail();
    } else fallback.firstChild.setAttribute("d", trailPath(trail));
  }
  function signalPath(points) {
    return (points || []).filter(function (p) { return Number.isFinite(p.age_s) && Number.isFinite(p.rssi) && p.age_s <= 30; })
      .map(function (p, i) { return (i ? "L" : "M") + (90 - p.age_s * 80 / 30).toFixed(1) + " " +
        (90 - Math.max(0, Math.min(1, (p.rssi + 110) / 70)) * 80).toFixed(1); }).join(" ");
  }
  if (!browser || !browser.document) return { meter: meter, trailPath: trailPath, mapTrail: mapTrail, drawTrail: drawTrail, signalPath: signalPath };
  var document = browser.document, host = document.getElementById("finder-root");
  if (!host) return { meter: meter, trailPath: trailPath, mapTrail: mapTrail, drawTrail: drawTrail, signalPath: signalPath, syncVisibility: function () {} };
  var active = false, timer = null, cursor = 0, snapshot = null, audio = null, lastBeep = 0, map = null, volume = "medium";
  function el(tag, text) { var node = document.createElement(tag); if (text != null) node.textContent = String(text); return node; }
  var input = el("input"), follow = el("button", "Follow"), stop = el("button", "Stop");
  var reset = el("button", "Reset peak and trail"), sound = el("button", "Sound: medium");
  var cooler = el("button", "Meter colder"), hotter = el("button", "Meter hotter");
  input.setAttribute("aria-label", "Device address or key");
  var controls = el("div"), status = el("p", "Choose a device to follow."), word = el("h3", "LISTENING");
  controls.className = "field-card"; controls.append(input, follow, stop, reset, cooler, hotter, sound);
  var reading = el("p", "-- dBm"), peak = el("p", "Peak --"), trend = el("p", "Trend --");
  var gauge = el("progress"), heat = el("div"), sources = el("ul"), trailLabel = el("p", "Waiting for a GPS fix");
  gauge.max = 7; gauge.value = 0; gauge.setAttribute("aria-label", "Signal heat");
  var boxes = WORDS.map(function (label) { var box = el("span", label); heat.appendChild(box); return box; });
  var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 100 100"); svg.setAttribute("role", "img"); svg.setAttribute("aria-label", "Walking trail");
  var path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("fill", "none"); path.setAttribute("stroke", "currentColor"); svg.appendChild(path);
  var trace = svg.cloneNode(true), tracePath = trace.firstChild;
  trace.setAttribute("aria-label", "Recent signal trace");
  var mapRoot = el("div"); host.replaceChildren(controls, status, word, reading, peak, trend, gauge, heat, sources, trace, trailLabel, svg, mapRoot);
  function csrf() { var meta = document.querySelector('meta[name="csrf-token"]'); return meta ? meta.content : ""; }
  function command(body) {
    return browser.fetch("/api/alerts/finder", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() }, body: JSON.stringify(body) })
      .then(function (response) { if (!response.ok) throw new Error("Finder request failed"); return response.json(); })
      .then(function () { cursor = 0; return poll(); }).catch(function (error) { status.textContent = error.message; });
  }
  function render(data) {
    snapshot = data; var display = meter(data);
    word.textContent = display.word; reading.textContent = data.rssi == null ? "-- dBm" : Math.round(data.rssi) + " dBm";
    peak.textContent = "Peak " + (data.peak == null ? "--" : Math.round(data.peak) + " dBm");
    trend.textContent = "Trend " + (data.trend || "--");
    gauge.value = data.state === "live" || data.state === "coasting" ? display.level + display.fraction : 0;
    boxes.forEach(function (box, i) { box.setAttribute("aria-current", i === display.level && data.state === "live" ? "true" : "false"); });
    status.textContent = (data.address || "No device") + " · " + data.state + " · " + (Number.isFinite(data.age_s) ? Math.round(data.age_s) + " s ago" : "not heard yet");
    sources.replaceChildren();
    (data.sources || []).forEach(function (source) { sources.appendChild(el("li", source.name + " · " + Math.round(source.rssi) + " dBm · " + source.rate.toFixed(1) + "/s · " + Math.round(source.age_s) + " s")); });
    tracePath.setAttribute("d", signalPath(data.trace));
    drawTrail(map, data.trail, svg);
    trailLabel.textContent = data.trail && data.trail.length ? data.trail.length + " placed readings" : "Waiting for a GPS fix";
  }
  function poll() {
    if (!active) return Promise.resolve();
    return browser.fetch("/api/alerts/finder?cursor=" + cursor, { credentials: "same-origin" })
      .then(function (response) { if (!response.ok) throw new Error("Finder unavailable"); return response.json(); })
      .then(function (data) { cursor = data.next_cursor || 0; render(data); })
      .catch(function (error) { status.textContent = error.message; });
  }
  function beep() {
    if (!active || volume === "off" || !snapshot || snapshot.state !== "live") return;
    var display = meter(snapshot), now = Date.now(); if (now - lastBeep < display.gap) return; lastBeep = now;
    var AudioContext = browser.AudioContext || browser.webkitAudioContext; if (!AudioContext) return;
    audio = audio || new AudioContext();
    var oscillator = audio.createOscillator(), gain = audio.createGain(), at = audio.currentTime;
    oscillator.frequency.value = display.pitch; gain.gain.setValueAtTime(0, at);
    gain.gain.linearRampToValueAtTime(volume === "high" ? 0.45 : volume === "low" ? 0.1 : 0.22, at + 0.004);
    gain.gain.linearRampToValueAtTime(0, at + 0.03);
    oscillator.connect(gain); gain.connect(audio.destination); oscillator.start(at); oscillator.stop(at + 0.031);
  }
  function visible() { var panel = host.closest(".sub"); return !!panel && !panel.hidden && panel.getAttribute("aria-hidden") !== "true" && !!host.offsetParent; }
  function syncVisibility() {
    var shouldRun = visible(); if (shouldRun === active) return; active = shouldRun;
    if (timer) { browser.clearInterval(timer); timer = null; }
    if (active) {
      if (browser.CCGeoMap && !map) map = browser.CCGeoMap.mount(mapRoot, { kinds: ["alerts"], follow: true });
      drawTrail(map, snapshot && snapshot.trail, svg);
      poll(); timer = browser.setInterval(function () { poll(); beep(); }, 250);
    } else { if (map) { map.clearTrail(); map.destroy(); map = null; } svg.hidden = false; if (audio) { audio.close(); audio = null; } }
  }
  follow.addEventListener("click", function () { if (input.value.trim()) command({ action: "start", key: input.value.trim() }); });
  stop.addEventListener("click", function () { command({ action: "stop" }); });
  reset.addEventListener("click", function () { command({ action: "reset" }); });
  cooler.addEventListener("click", function () { command({ action: "trim", amount: -4 }); });
  hotter.addEventListener("click", function () { command({ action: "trim", amount: 4 }); });
  sound.addEventListener("click", function () { var choices = ["medium", "high", "low", "off"]; volume = choices[(choices.indexOf(volume) + 1) % choices.length]; sound.textContent = "Sound: " + volume; });
  document.addEventListener("visibilitychange", syncVisibility);
  return { meter: meter, trailPath: trailPath, mapTrail: mapTrail, drawTrail: drawTrail, signalPath: signalPath, syncVisibility: syncVisibility,
    follow: function (key) { input.value = key; return command({ action: "start", key: key }); } };
});
