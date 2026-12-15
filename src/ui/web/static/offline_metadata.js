/* PCAP files and SigMF sample bytes stay in the browser. Results are inert text. */
(function () {
  "use strict";

  var ENDPOINT = "/api/offline-metadata/summarize";
  var FORMATS = {
    sigmf: "Select matching .sigmf-meta and .sigmf-data files together to preview up to 16 single-channel samples. Only metadata goes to CC. You can also open or paste metadata alone.",
    pcap: "Choose one classic PCAP 2.4 file up to 16 MiB. Your browser counts all packets and shows timestamps and lengths for the first 16. It does not upload the file or decode payloads. PCAPNG and compressed files are unsupported.",
    "remote-id": "Use one detector JSON object or one mesh line beginning with “Drone:” or “Pilot:”.",
    subghz: "Use a JSON array of positive EV1527 pulse durations in microseconds, including the sync gap.",
    ble: "Use hex bytes for iBeacon manufacturer data (include the company ID) or Eddystone service data (omit FEAA).",
    replay: "Use a CyberControllerTransportTranscript@1 JSON file without secrets. Replay sends it to this CC server. All writes and received lines are simulated. No board is contacted.",
  };
  var MAX_BYTES = 262144; // The server checks the same limit independently.
  var MAX_PCAP_BYTES = 16 * 1024 * 1024;
  var MAX_VALUE_CHARS = 2000; // applies to the JSON text of structured values too
  var SAMPLE_READERS = {
    i8: "getInt8", u8: "getUint8", i16: "getInt16", u16: "getUint16",
    i32: "getInt32", u32: "getUint32", f32: "getFloat32", f64: "getFloat64",
  };

  var PCAP_FORMATS = {
    0xa1b2c3d4: { little: false, digits: 6 },
    0xd4c3b2a1: { little: true, digits: 6 },
    0xa1b23c4d: { little: false, digits: 9 },
    0x4d3cb2a1: { little: true, digits: 9 },
  };

  function summarizePcap(view) {
    if (view.byteLength < 4) return { status: "invalid", message: "Incomplete file header." };
    var magic = view.getUint32(0);
    var format = PCAP_FORMATS[magic];
    if (!format) {
      return { status: "unsupported", message: magic === 0x0a0d0d0a ?
        "PCAPNG is unsupported. Use classic PCAP 2.4." : "Unrecognized format. Use uncompressed classic PCAP 2.4." };
    }
    if (view.byteLength < 24) return { status: "invalid", message: "Incomplete PCAP header." };
    var little = format.little;
    if (view.getUint16(4, little) !== 2 || view.getUint16(6, little) !== 4) {
      return { status: "unsupported", message: "Only PCAP version 2.4 is supported." };
    }
    var snap = view.getUint32(16, little);
    if (!snap) return { status: "invalid", message: "The PCAP snapshot length must be positive." };
    var link = view.getUint32(20, little) & 0xffff;
    var names = { 1: "Ethernet", 101: "Raw IP", 105: "IEEE 802.11", 113: "Linux cooked", 127: "Radiotap" };
    var scale = 10 ** format.digits;
    var count = 0, captured = 0, original = 0, shortened = 0;
    var rows = [];
    var first, last;
    function timestamp(seconds, fraction) {
      return seconds + "." + String(fraction).padStart(format.digits, "0");
    }
    var offset = 24;
    while (offset < view.byteLength) {
      if (view.byteLength - offset < 16) return { status: "invalid", message: "Truncated packet header." };
      var seconds = view.getUint32(offset, little);
      var fraction = view.getUint32(offset + 4, little);
      var size = view.getUint32(offset + 8, little);
      var length = view.getUint32(offset + 12, little);
      if (fraction >= scale || size > snap || size > length) {
        return { status: "invalid", message: "Invalid timestamp or length in packet " + (count + 1) + "." };
      }
      if (size > view.byteLength - offset - 16) return { status: "invalid", message: "Truncated packet data." };
      offset += 16 + size;
      if (!count) first = timestamp(seconds, fraction);
      if (offset === view.byteLength) last = timestamp(seconds, fraction);
      count++;
      captured += size;
      original += length;
      if (size < length) shortened++;
      if (count <= 16) rows.push(count + "  " + timestamp(seconds, fraction) + "  " + size + " / " + length);
    }
    var lines = [
      "PCAP 2.4, " + view.byteLength + " bytes, " + (little ? "little" : "big") + "-endian, " +
        (format.digits === 6 ? "microseconds" : "nanoseconds"),
      "Link type: " + link + (names[link] ? " (" + names[link] + ")" : ""),
      "Snapshot length: " + snap + " bytes",
      "Packets: " + count + " (" + shortened + " shorter than original)",
      "Captured / original bytes: " + captured + " / " + original,
    ];
    if (count) {
      lines.push("First / last packet (Unix seconds): " + first + " / " + last,
        "", "Packet  Unix seconds  Captured / original bytes", rows.join("\n"));
    }
    return { status: "summarized", message: "Local PCAP summary ready.", detail: lines.join("\n") };
  }

  function sigmfFiles(files) {
    var pair = {};
    var stem;
    if (files.length > 2) return { status: "invalid", message: "Select one SigMF recording at a time." };
    for (var file of files) {
      var match = /^(.+)\.sigmf-(meta|data)$/i.exec(file.name);
      if (!match) {
        return { status: "unsupported", message: "Unsupported file type. Select .sigmf-meta and .sigmf-data files." };
      }
      var kind = match[2].toLowerCase();
      if (pair[kind]) return { status: "invalid", message: "Select only one file of each type." };
      if (stem && stem !== match[1]) {
        return { status: "invalid", message: "Both filenames must match before the .sigmf-meta and .sigmf-data extensions." };
      }
      stem = match[1];
      pair[kind] = file;
    }
    if (!pair.meta) {
      return { status: "invalid", message: "Select the matching .sigmf-meta file together with the samples." };
    }
    if (pair.data && !pair.data.size) {
      return { status: "invalid", message: "The sample file is empty." };
    }
    return pair;
  }

  async function previewSamples(file, summary) {
    var dt = summary.datatype;
    var global = summary.recognized_global;
    if (global["core:metadata_only"]) {
      return { status: "unsupported", message: "This descriptor declares a metadata-only recording." };
    }
    if (summary.num_channels !== null && summary.num_channels !== 1) {
      return { status: "unsupported", message: "Sample preview supports one channel." };
    }
    if (summary.captures.truncated || global["core:trailing_bytes"] ||
        summary.captures.entries.some(function (entry) { return entry.recognized["core:header_bytes"]; })) {
      return { status: "unsupported", message: "Sample preview requires a complete capture list without headers or trailing bytes." };
    }
    var width = dt.bytes_per_channel_sample;
    if (!Object.prototype.hasOwnProperty.call(SAMPLE_READERS, dt.element_format) ||
        !Number.isInteger(width) || width < 1 || width > 16) {
      return { status: "unsupported", message: "Unsupported sample format." };
    }
    if (!Number.isSafeInteger(file.size) || file.size % width) {
      return { status: "invalid", message: "The data file must contain whole samples of " + width + " bytes each." };
    }
    var count = file.size / width;
    var shown = Math.min(16, count);
    var view;
    try {
      view = new DataView(await file.slice(0, shown * width).arrayBuffer());
      if (view.byteLength !== shown * width) throw new Error();
    } catch (e) {
      return { status: "request-failure", message: "Could not read the local samples. Select both files again." };
    }
    var read = SAMPLE_READERS[dt.element_format];
    var little = dt.byte_order === "little";
    var lines = ["First " + shown + " of " + count + " samples (" + dt.raw +
      (summary.num_channels === null ? ", assuming one channel" : "") + ")"];
    for (var i = 0; i < shown; i++) {
      var first = view[read](i * width, little);
      var second = dt.complex ? view[read](i * width + width / 2, little) : 0;
      if (!Number.isFinite(first) || !Number.isFinite(second)) {
        return { status: "invalid", message: "The sample preview contains a non-finite value." };
      }
      lines.push(i + "  " + (dt.complex ? "I=" + first + "  Q=" + second : first));
    }
    return { status: "summarized", message: "Local sample preview ready.", detail: lines.join("\n") };
  }

  // Only these pairs prove the server refused the request before
  // running the summarizer. A status on its own is ambiguous, as is
  // a known error with a different status. Leave the outcome
  // unconfirmed in either case.
  var KNOWN_REJECTIONS = {
    "400": ["incomplete-body", "invalid-body"],
    "411": ["length-required"],
    "413": ["payload-too-large"],
    "415": ["unsupported-content-type"],
  };
  function isEstablishedRejection(status, error) {
    if (!error) return false;
    var allowed = KNOWN_REJECTIONS[String(status)];
    return !!allowed && allowed.indexOf(error) !== -1;
  }

  // The request limit counts UTF-8 bytes. When TextEncoder is missing
  // or throws, match its treatment of UTF-16 surrogates. A valid pair
  // encodes as four bytes. A lone surrogate becomes the replacement
  // character U+FFFD, which takes three.
  function utf8Bytes(s) {
    if (typeof TextEncoder !== "undefined") {
      try { return new TextEncoder().encode(s).length; } catch (e) {}
    }
    var bytes = 0;
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      if (c < 0x80) {
        bytes += 1;
      } else if (c < 0x800) {
        bytes += 2;
      } else if (c >= 0xD800 && c <= 0xDBFF) {            // high surrogate
        var lo = i + 1 < s.length ? s.charCodeAt(i + 1) : 0;
        if (lo >= 0xDC00 && lo <= 0xDFFF) { bytes += 4; i++; }  // valid pair -> one supplementary code point
        else { bytes += 3; }                                    // unpaired high surrogate -> U+FFFD
      } else if (c >= 0xDC00 && c <= 0xDFFF) {            // unpaired low surrogate -> U+FFFD
        bytes += 3;
      } else {                                            // rest of the BMP
        bytes += 3;
      }
    }
    return bytes;
  }

  // Keep links, locations and extensions inert even inside nested values.
  // Use bounded JSON text for objects and arrays. The server sends large
  // integers as decimal strings so numeric conversion could lose digits.
  function toText(v) {
    if (v === null || v === undefined) return String(v);
    if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") return String(v);
    var s;
    try { s = JSON.stringify(v); } catch (e) { s = String(v); }
    if (typeof s !== "string") s = String(v);
    if (s.length > MAX_VALUE_CHARS) s = s.slice(0, MAX_VALUE_CHARS) + "…[truncated]";
    return s;
  }

  function create(doc, root) {
    var decoder = root.querySelector("#od-decoder");
    var fileInput = root.querySelector("#od-file");
    var textFormats = fileInput && fileInput.accept;
    var input = root.querySelector("#od-input");
    var analyzeBtn = root.querySelector("#od-analyze");
    var clearBtn = root.querySelector("#od-clear");
    var statusEl = root.querySelector("#od-status");
    var detailEl = root.querySelector("#od-detail");
    if (!input || !analyzeBtn || !clearBtn || !statusEl || !detailEl) return null;

    var gen = 0;              // monotonic; a response whose token != gen is stale and dropped
    var controller = null;    // current AbortController

    function setState(state, statusText) {
      root.setAttribute("data-state", state);
      statusEl.textContent = statusText;
    }

    function invalidateInFlight() {
      gen++;
      if (controller) { try { controller.abort(); } catch (e) {} controller = null; }
    }

    function viewActive() {
      // The rail controller marks the active view with class "on"; drop a response if we've navigated away.
      return root.classList ? root.classList.contains("on") : true;
    }

    function csrfToken() {
      if (typeof window !== "undefined" && window.CSRF_TOKEN) return window.CSRF_TOKEN;
      var m = doc.querySelector('meta[name="csrf-token"]');
      return m ? m.getAttribute("content") : "";
    }

    // Filenames and URLs in the result are untrusted text.
    function line(parts) { return parts.join(""); }

    function renderDiagnostics(out, result) {
      var diags = result.diagnostics || [];
      for (var i = 0; i < diags.length; i++) {
        out.push(line(["  - ", String(diags[i].field), " [", String(diags[i].code), "]: ", String(diags[i].detail)]));
      }
      if (result.diagnostics_truncated) out.push("  - (diagnostics truncated)");
    }

    function renderEntries(out, label, block) {
      out.push(line([label, ": count=", String(block.count), block.truncated ? " (entries truncated)" : ""]));
      var entries = block.entries || [];
      for (var i = 0; i < entries.length; i++) {
        var e = entries[i];
        var rec = e.recognized || {};
        var recKeys = Object.keys(rec);
        for (var k = 0; k < recKeys.length; k++) {
          out.push(line(["    ", recKeys[k], " = ", toText(rec[recKeys[k]]), "  (recognized)"]));
        }
        var un = e.uninterpreted || {};
        var unKeys = Object.keys(un);
        for (var u = 0; u < unKeys.length; u++) {
          out.push(line(["    ", unKeys[u], " = ", toText(un[unKeys[u]].value),
                         "  (uninterpreted / ", String(un[unKeys[u]].semantics), ")"]));
        }
      }
    }

    function renderSummary(result) {
      var s = result.summary || {};
      var out = [];
      out.push(line(["Format: ", String(s.format), " v", String(s.version)]));
      if (s.conformance_note) out.push(String(s.conformance_note));
      var dt = s.datatype || {};
      out.push(line(["Datatype: ", String(dt.raw), " -> ", dt.complex ? "complex " : "real ", String(dt.element_format),
                     ", ", String(dt.bytes_per_channel_sample), " bytes/channel-sample, byte order ", String(dt.byte_order)]));
      out.push(line(["Channels: ", s.num_channels === null || s.num_channels === undefined ? "unknown (not supplied)" : String(s.num_channels)]));
      var rg = s.recognized_global || {};
      var rgKeys = Object.keys(rg);
      if (rgKeys.length) {
        out.push("Recognized global:");
        for (var i = 0; i < rgKeys.length; i++) out.push(line(["  ", rgKeys[i], " = ", toText(rg[rgKeys[i]])]));
      }
      var ug = s.uninterpreted_global || {};
      var ugKeys = Object.keys(ug);
      if (ugKeys.length) {
        out.push("Uninterpreted global (values preserved, not interpreted):");
        for (var j = 0; j < ugKeys.length; j++) {
          out.push(line(["  ", ugKeys[j], " = ", toText(ug[ugKeys[j]].value), "  (", String(ug[ugKeys[j]].semantics), ")"]));
        }
      }
      if (s.captures) renderEntries(out, "Captures", s.captures);
      if (s.annotations) renderEntries(out, "Annotations", s.annotations);
      var ext = s.extensions_opaque || [];
      if (ext.length) {
        out.push("Extensions (opaque, uninterpreted):");
        for (var x = 0; x < ext.length; x++) out.push(line(["  ", String(ext[x].name), " v", String(ext[x].version)]));
      }
      var inert = s.inert_references || {};
      var inKeys = Object.keys(inert);
      if (inKeys.length) {
        out.push("Inert references (shown as text only, never opened or fetched):");
        for (var y = 0; y < inKeys.length; y++) out.push(line(["  ", inKeys[y], " = ", toText(inert[inKeys[y]])]));
      }
      return out.join("\n");
    }

    function render(result) {
      var status = result.status;
      if (replayMode() && status === "summarized" &&
          (result.simulated !== true || result.hardware_evidence !== false || !result.summary)) {
        setState("request-failure", "Could not confirm a simulated result.");
        detailEl.textContent = "";
        return;
      }
      if (result.decoder && status === "summarized" && result.summary) {
        setState("summarized", replayMode() ? "Simulated replay complete." : result.decoder + " decoded.");
        detailEl.textContent = Object.keys(result.summary).map(function (label) {
          return label + ": " + toText(result.summary[label]);
        }).join("\n");
      } else if (result.decoder && (status === "invalid" || status === "unsupported")) {
        setState(status, result.decoder + (status === "invalid" ? " (invalid input)." : " (unsupported input)."));
        detailEl.textContent = result.message;
      } else if (status === "summarized") {
        setState("summarized", "Summarized. Recognized descriptors were checked (not a full-conformance verdict).");
        detailEl.textContent = renderSummary(result);
      } else if (status === "unsupported") {
        var o = ["Unsupported for this subset (accepted version: SigMF 1.2.6)."];
        renderDiagnostics(o, result);
        setState("unsupported", "Unsupported.");
        detailEl.textContent = o.join("\n");
      } else if (status === "invalid") {
        var oi = ["Invalid metadata:"];
        renderDiagnostics(oi, result);
        setState("invalid", "Invalid.");
        detailEl.textContent = oi.join("\n");
      } else {
        setState("request-failure", "Unexpected response.");
        detailEl.textContent = "The backend returned an unrecognized result shape.";
      }
    }

    function signalMode() {
      return decoder && decoder.value !== "sigmf";
    }

    function replayMode() {
      return decoder && decoder.value === "replay";
    }

    function pcapMode() {
      return decoder && decoder.value === "pcap";
    }

    function promptText() {
      if (pcapMode()) return "Choose a PCAP file, then Analyze.";
      if (replayMode()) return "Choose a transcript or paste JSON, then select Replay.";
      return signalMode() ? "Choose a file or paste text, then Analyze." : "Choose SigMF files or paste metadata, then Analyze.";
    }

    async function analyzePcap(file, myGen) {
      detailEl.textContent = "";
      if (!file || !file.size) {
        setState("empty", file ? "The selected file is empty." : promptText());
        return;
      }
      if (fileInput.files.length !== 1) {
        setState("invalid", "Choose one PCAP file at a time.");
        return;
      }
      if (file.size > MAX_PCAP_BYTES) {
        setState("unsupported", "Choose a PCAP file no larger than 16 MiB.");
        return;
      }
      setState("busy", "Reading PCAP locally…");
      var view;
      try {
        view = new DataView(await file.arrayBuffer());
        if (view.byteLength !== file.size) throw new Error();
      } catch (e) {
        if (myGen === gen && viewActive()) setState("request-failure", "Could not read the local PCAP file.");
        return;
      }
      if (myGen !== gen || !viewActive()) return;
      var result = summarizePcap(view);
      setState(result.status, result.message);
      detailEl.textContent = result.detail || "";
    }

    function analyze() {
      invalidateInFlight();
      var myGen = gen;
      var file = fileInput && fileInput.files[0];
      if (pcapMode()) return analyzePcap(file, myGen);
      var samples;
      if (file && !signalMode()) {
        var pair = sigmfFiles(fileInput.files);
        if (!pair.meta) {
          setState(pair.status, pair.message);
          detailEl.textContent = "";
          return;
        }
        file = pair.meta;
        samples = pair.data;
      }
      var body = file || input.value || "";
      var nbytes = file ? file.size : utf8Bytes(body);
      if (!nbytes) {
        setState("empty", file ? "The selected file is empty." : promptText());
        detailEl.textContent = "";
        return;
      }
      if (nbytes > MAX_BYTES) {   // avoid sending a body the server would reject for size
        setState("request-failure", "Input is " + nbytes + " bytes; exceeds the " + MAX_BYTES + "-byte limit. Not sent.");
        detailEl.textContent = "";
        return;
      }
      controller = (typeof AbortController !== "undefined") ? new AbortController() : null;
      setState("busy", replayMode() ? "Simulating transcript…" : "Analyzing…");
      detailEl.textContent = "";
      fetch(ENDPOINT, {
        method: "POST",
        headers: {
          "Content-Type": signalMode() ? "application/vnd.cc." + decoder.value : "application/octet-stream",
          "X-CSRF-Token": csrfToken(),
        },
        body: body,
        cache: "no-store",
        signal: controller ? controller.signal : undefined,
      }).then(function (res) {
        return res.text().then(function (t) { return { ok: res.ok, status: res.status, text: t }; });
      }).then(async function (r) {
        if (myGen !== gen || !viewActive()) return;   // stale: discarded/replaced/navigated-away
        controller = null;
        var parsed = null;
        try { parsed = JSON.parse(r.text); } catch (e) { parsed = null; }
        if (!r.ok) {
          var code = parsed && parsed.error ? parsed.error : ("http-" + r.status);
          if (isEstablishedRejection(r.status, parsed && parsed.error)) {
            // A documented status/error pair: the API guarantees rejection before the summarizer runs.
            setState("request-failure", "Request failed (" + code + ").");
            detailEl.textContent = signalMode() ? "The request was rejected before decoding." :
              "The request was rejected before analysis. No metadata was interpreted.";
          } else {
            // The status and error code must agree before we can say
            // that analysis never started.
            setState("request-failure", "Request outcome unconfirmed (" + code + ").");
            detailEl.textContent = "The backend reported an error, but the processing outcome could not be confirmed. No summary was shown.";
          }
          return;
        }
        if (!parsed) { setState("request-failure", "Malformed backend response."); detailEl.textContent = ""; return; }
        if (samples && parsed.status === "summarized" && parsed.summary) {
          var preview = await previewSamples(samples, parsed.summary);
          if (myGen !== gen || !viewActive()) return;
          setState(preview.status, preview.message);
          detailEl.textContent = (preview.detail ? preview.detail + "\n\n" : "") + renderSummary(parsed);
        } else if (samples && parsed.status === "invalid" && (parsed.diagnostics || []).some(function (d) {
          return d.field === "global.core:datatype" && d.code === "grammar";
        })) {
          setState("unsupported", "Unsupported sample format. Check core:datatype.");
          detailEl.textContent = "Use real or complex 8-bit integers, 16- or 32-bit integers, or 32- or 64-bit floats. " +
            "Include _le or _be for values wider than 8 bits.";
        } else {
          render(parsed);
        }
      }).catch(function (err) {
        if (myGen !== gen || !viewActive()) return;   // aborted or navigated away: not a user-facing failure
        if (err && err.name === "AbortError") return;
        controller = null;
        // A rejected promise can mean the connection failed or the response
        // was unreadable. In either case the server may have received the
        // data and started analysis.
        setState("request-failure", "Request outcome unconfirmed.");
        detailEl.textContent = "The request could not be completed, so its outcome could not be confirmed. The backend may not have been reached, or a response may not have been readable.";
      });
    }

    function clear() {
      invalidateInFlight();
      input.value = "";
      if (fileInput) fileInput.value = "";
      setState("empty", promptText());
      detailEl.textContent = "";
    }

    function updateDecoder() {
      clear();
      analyzeBtn.textContent = replayMode() ? "Replay" : "Analyze";
      root.querySelector("#od-format").textContent = FORMATS[decoder.value];
      var row = root.querySelector("#od-file-row");
      row.hidden = false;
      var label = root.querySelector("#od-label");
      var transfer = root.querySelector("#od-transfer");
      if (transfer) transfer.hidden = pcapMode();
      input.hidden = label.hidden = pcapMode();
      if (pcapMode()) {
        if (row.firstChild) row.firstChild.textContent = "Open a packet capture ";
        fileInput.multiple = false;
        fileInput.accept = ".pcap,.cap";
        return;
      }
      if (row.firstChild) row.firstChild.textContent = signalMode() ? "Open a saved text file " : "Open SigMF files ";
      fileInput.multiple = !signalMode();
      fileInput.accept = signalMode() ? textFormats : ".sigmf-meta,.sigmf-data";
      label.textContent = replayMode() ? "Or paste transcript JSON" :
        signalMode() ? "Or paste text" : "Or paste metadata";
    }

    function inputChanged() {
      invalidateInFlight();
      setState("empty", replayMode() ? "Select Replay to simulate the transcript." : "Input changed. Analyze to summarize.");
      detailEl.textContent = "";
    }

    analyzeBtn.addEventListener("click", analyze);
    clearBtn.addEventListener("click", clear);
    if (decoder) {
      var option = doc.createElement("option");
      option.value = "replay";
      option.textContent = "Transcript replay (simulated)";
      decoder.appendChild(option);
      decoder.addEventListener("change", updateDecoder);
    }
    if (fileInput) fileInput.addEventListener("change", function () {
      if (fileInput.files.length) input.value = "";
      inputChanged();
    });
    input.addEventListener("input", function () {
      if (fileInput) fileInput.value = "";
      inputChanged();
    });

    // Leaving cancels the request and clears the busy state. Invalidate
    // its reply too, since it can arrive after the user returns.
    // Opening the view alone must never send data.
    function syncVisibility() {
      if (viewActive()) return;
      var wasBusy = root.getAttribute("data-state") === "busy";
      invalidateInFlight();
      if (wasBusy) {
        setState("empty", replayMode() ? "Replay canceled. Select Replay to retry." :
          "Analysis canceled (left the view). Analyze to retry.");
        detailEl.textContent = "";
      }
    }

    if (decoder) updateDecoder();
    else setState("empty", promptText());
    return { analyze: analyze, clear: clear, render: render, renderSummary: renderSummary,
             syncVisibility: syncVisibility, _invalidate: invalidateInFlight, _gen: function () { return gen; } };
  }

  function init() {
    if (typeof document === "undefined") return;
    var root = document.getElementById("view-offline-data");
    if (!root) return;
    window.CCOfflineData = create(document, root);
  }

  // The browser supplies the DOM. Tests supply a stand-in.
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { create: create };
  }
  if (typeof document !== "undefined") {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
    else init();
  }
})();
