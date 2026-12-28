(function () {
  "use strict";

  // The desktop shell and Basic-auth links can put credentials in the URL.
  // Relative fetch requests inherit them, and browsers reject such URLs.
  // The initial page request has already set the session cookie, so it's
  // safe to strip the credentials from the address before the first fetch.
  // Subsequent requests use the cookie.
  if (location.username || location.password) {
    location.replace(location.origin + location.pathname + location.search + location.hash);
    return;
  }

  var views = window.CCViews;
  delete window.CCViews;
  var ctx = {
    esc, ageOf, gaugeColor, getJSON, postJSON, wireBtn, whenFirstShown,
    nativePick, revealNativeControls, notifyDesktop, recoverSocketAfterAuthChange,
    ensureSocket, appendLine, bindTerminal, unbindTerminalEl,
    invalidateSubscription, resubscribeSubscription,
    get socket() { return socket; },
    dashBoundPort: null
  };

  ctx.remoteAccess = function () {
    // Report listening scope separately from a suggested network address. A local desktop listener
    // cannot be reached from another device, and a network bind alone does not prove connectivity.
    var remote = document.getElementById("set-remote");
    var remoteScope = document.getElementById("set-remote-scope");
    var remoteNote = document.getElementById("set-remote-source");
    function loadRemote() {
      if (!remote) return;
      getJSON("/api/remote-access").then(function (r) {
        var url, addressLabel;
        if (r.local_only === true) {
          url = location.origin + "/reform";
          addressLabel = "Local URL";
          if (remoteScope) remoteScope.textContent = "this computer only";
          if (remoteNote) remoteNote.textContent = "This desktop server is available on this computer only. A network server must be started separately to use another device.";
        } else if (r.local_only === false) {
          url = (r.lan_ip && r.port) ? (location.protocol + "//" + r.lan_ip + ":" + r.port + "/reform") : "unavailable";
          addressLabel = "Suggested address";
          if (remoteScope) remoteScope.textContent = "network listening enabled";
          if (remoteNote) remoteNote.textContent = "Availability from another device depends on the server interface and firewall. This address has not been tested for connectivity.";
        } else {
          url = "server listening mode unavailable";
          addressLabel = "Address";
          if (remoteScope) remoteScope.textContent = "mode unavailable";
          if (remoteNote) remoteNote.textContent = "The server did not report its listening mode. Network access has not been verified.";
        }
        var pw;
        if (r.source === "saved") pw = "(the password you set below)";
        else if (r.source === "env") pw = "(set via the CC_WEB_PASS environment variable)";
        else if (r.revealed) pw = r.password;
        else if (typeof r.message === "string" && r.message) pw = r.message;
        else pw = "(one-time — shown only on the host PC's console; set your own below)";
        remote.innerHTML =
          esc(addressLabel) + "&nbsp;<b>" + esc(url) + "</b><br>" +
          "user&nbsp;&nbsp;&nbsp;&nbsp;" + esc(r.username || "admin") + "<br>" +
          "password&nbsp;" + esc(pw);
        var chip = document.getElementById("pw-source-chip");
        if (chip) {
          var label = { saved: "saved on this PC", env: "from CC_WEB_PASS", generated: "one-time" }[r.source] || r.source;
          chip.textContent = label;
          chip.className = "chip" + (r.source === "saved" ? " on" : "");
        }
        var uf = document.getElementById("pw-user");
        if (uf && !uf.value) uf.value = r.username || "admin";
      }).catch(function () {
        remote.textContent = "remote-access info unavailable";
        if (remoteScope) remoteScope.textContent = "mode unavailable";
        if (remoteNote) remoteNote.textContent = "Could not read the current server mode.";
      });
    }
    return loadRemote;
  };

  var initSettings = views["settings"](ctx);

  views["first-run"](ctx);

  views["navigation"](ctx);

  var bindSafety = views["device-gate"](ctx);

  views["device-identify"](ctx);

  // Only the desktop shell can return an absolute path from a file dialog.
  // Qt publishes the bridge asynchronously and signals ccbridge-ready.
  // Check at the time of use so an early call can still fall back to the
  // manual path field. In a browser that field is the only option.
  function hasNativeBridge() {
    return !!(window.ccbridge && typeof window.ccbridge.pick === "function");
  }
  function nativePick(kind, cb) {
    if (!hasNativeBridge()) return false;
    window.ccbridge.pick(kind, function (path) { if (path) cb(path); });
    return true;
  }
  // The bridge may arrive after the controls are built.
  function revealNativeControls() {
    if (!hasNativeBridge()) return;
    document.querySelectorAll("[data-native-only]").forEach(function (el) { el.hidden = false; });
  }
  window.addEventListener("ccbridge-ready", revealNativeControls);

  // Long operations can finish while the window is in the background.
  // The desktop shell has a tray. In a browser, permission determines
  // whether a notification can appear. A failure here must never change
  // the result of the operation.
  var _notifyAsked = false;
  function notifyDesktop(title, body) {
    try {
      if (window.ccbridge && typeof window.ccbridge.notify === "function") {
        window.ccbridge.notify(String(title || "Cyber Controller"), String(body || ""));
        return;
      }
      if (typeof Notification === "undefined") return;
      if (Notification.permission === "granted") {
        new Notification(title || "Cyber Controller", { body: body || "" });
      } else if (Notification.permission === "default" && !_notifyAsked) {
        _notifyAsked = true;   // ask once; if granted, later events notify
        Notification.requestPermission().then(function (p) {
          if (p === "granted") new Notification(title || "Cyber Controller", { body: body || "" });
        }).catch(function () {});
      }
    } catch (e) { /* A failed notice must not interrupt the caller. */ }
  }
  window.__ccNotify = notifyDesktop;   // shared by panels that finish work in the background

  // Pop out uses the hash to reopen the current view. The new window
  // shares this origin's session cookie, so it needs no second login.
  var popBtn = document.querySelector('.topbar .icon-btn[title="Pop out (detach)"]');
  if (popBtn) popBtn.addEventListener("click", function () {
    var on = document.querySelector('.rail .navitem.on');
    var v = on ? on.dataset.view : "device";
    window.open(location.pathname + "#" + v, "cc_" + v, "width=1200,height=820");
  });

  // Deep-link on load: if the URL carries #<view>, open that surface (used by Pop out).
  (function () {
    var h = (location.hash || "").replace(/^#/, "");
    if (h && ctx.crumbNames[h]) {
      var it = document.querySelector('.rail .navitem[data-view="' + h + '"]');
      if (it) it.click();
    }
  })();

  // Escape values only when building markup for innerHTML.
  // textContent already treats input as literal text and would
  // show the escape sequences to the reader.
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function ageOf(iso) {
    if (!iso) return "—";
    var t = Date.parse(iso);
    if (isNaN(t)) return "—";
    var s = Math.max(0, Math.round((Date.now() - t) / 1000));
    if (s < 2) return "now";
    if (s < 60) return s + "s";
    if (s < 3600) return Math.round(s / 60) + "m";
    return Math.round(s / 3600) + "h";
  }
  function gaugeColor(v, invert) {
    if (v == null) return "var(--dim)";
    // A high reading means high load for CPU, RAM and disk.
    // For a battery, the warning belongs at the low end.
    var bad = invert ? 100 - v : v;
    if (bad < 60) return "var(--green)";
    if (bad < 85) return "var(--yellow)";
    return "var(--red)";
  }
  function getJSON(url) {
    return fetch(url, { headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" }, credentials: "same-origin" })
      .then(function (r) {
        if (r.ok) return r.json();
        // Callers compare 401 and 403 by number. A 400 says what to change in the request.
        if (r.status !== 400) return Promise.reject(r.status);
        return r.json().catch(function () { return null; }).then(function (data) {
          return Promise.reject((data && data.error) || r.status);
        });
      });
  }
  function postJSON(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
      credentials: "same-origin",
      body: JSON.stringify(body || {}),
    }).then(function (r) {
      return r.json().then(function (data) { return r.ok ? data : Promise.reject(data.error || r.status); });
    });
  }

  // Run fn the first time el carries the "on" class, which is how a view or sub-tab becomes visible.
  // Reads that start a process or reach the network on the host wait for this instead of running
  // when the page loads.
  function whenFirstShown(el, fn) {
    var observer = new MutationObserver(check);
    function check() {
      if (!el.classList.contains("on")) return;
      observer.disconnect();
      fn();
    }
    observer.observe(el, { attributes: true, attributeFilter: ["class"] });
    check();
  }

  function wireBtn(id, fn) {
    var b = document.getElementById(id);
    if (b) b.addEventListener("click", fn);
  }

  views["device-dash"](ctx);

  views["hunt"](ctx);

  views["hunt-ble"](ctx);

  // Dashboard and Operate can both display the same port. Share one
  // socket and deliver each serial_output event to every terminal
  // registered for that port, keeping other devices' output separate.
  var socket = null;
  var serialSinks = {};   // port -> [DOM elements]
  var subscribedPorts = Object.create(null);
  var serialAsk = 0;
  // A password change revokes the old cookie and disconnects its socket.
  // Socket.IO won't retry a server disconnect. Only the tab that saved
  // or cleared the password has a response with the new cookie, so only
  // that tab may reconnect once. A tab with a revoked cookie must stay
  // disconnected.
  var reconnectAfterAuthChange = false;

  var FOLLOW_EPS = 4;   // allow fractional pixels at the bottom
  var NO_ECHO = NaN;   // no pending scroll event can match this coordinate

  // Hidden terminal panes still receive output and trim to 300 lines.
  // Keep the reader's place across that gap by tracking a line node.
  // Its pixel offset can change while the pane is hidden. Someone at
  // the bottom should keep following output when the pane reappears.
  // Check for user scrolling before each append, ignoring echoes of
  // our own writes. Panes survive disconnects in built{}, so install
  // the listeners and observer just once per pane.
  function ensurePaneController(el) {
    if (el._ccPane) return el._ccPane;
    var s = { follow: true, anchorNode: null, anchorTop: 0, anchorEvicted: false,
              expected: NO_ECHO, laidOut: el.clientHeight > 0 };
    el._ccPane = s;
    el.style.overflowAnchor = "none";   // avoid compensating twice for a trim
    // Only readers looking back can lose their place to the line limit.
    // Tell them once when their line drops out. Keep the notice above
    // the output and out of the tab order. Following the tail or starting
    // a new session clears it.
    s.notice = null; s.evictShown = false;
    if (el.parentNode) {
      s.notice = document.createElement("div");
      s.notice.className = "term-notice";
      s.notice.setAttribute("role", "status");
      s.notice.setAttribute("aria-live", "polite");
      // Screen readers need the live region to exist before its text changes.
      // Leave it mounted and empty until a line is lost. The :empty rule
      // gives it zero height, so it takes no space and needs no visibility
      // toggle that could trigger a second announcement.
      el.parentNode.insertBefore(s.notice, el);
    }
    s.showEvicted = function () {
      if (s.evictShown || !s.notice) return;
      s.evictShown = true;
      s.notice.textContent = "Older output was removed while you were scrolled up.";   // update the existing live region once
    };
    s.clearEvicted = function () {
      if (!s.evictShown || !s.notice) return;
      s.evictShown = false;
      s.notice.textContent = "";
    };
    // Read the position back because the browser may clamp it.
    // A later event at that same position is our own scroll echo.
    s.write = function (fn) { fn(); s.expected = el.scrollTop; };
    function paneTop() { return el.getBoundingClientRect().top; }
    function offsetOf(n) { return n.getBoundingClientRect().top - paneTop(); }
    s.snapTail = function () { el.scrollTop = el.scrollHeight; };
    s.repinAnchor = function () { el.scrollTop += offsetOf(s.anchorNode) - s.anchorTop; };
    // Pin the line itself after a trim or when the pane reappears.
    // Adding up the removed lines' heights can lose fractional pixels.
    s.apply = function (onShow) {
      if (s.follow) { s.snapTail(); }
      else if (s.anchorNode && s.anchorNode.isConnected) { s.repinAnchor(); }
      else if (onShow) { el.scrollTop = 0; s.anchorEvicted = true; s.showEvicted(); }
    };
    s.captureAnchor = function () {
      var kids = el.childNodes, top = paneTop();
      for (var i = 0; i < kids.length; i++) {
        if (kids[i].nodeType === 1 && kids[i].getBoundingClientRect().bottom - top > 0) {
          s.anchorNode = kids[i]; s.anchorTop = kids[i].getBoundingClientRect().top - top;
          s.anchorEvicted = false; return;
        }
      }
      s.anchorNode = null;
    };
    // The browser can repeat our last scroll position on show or send
    // a delayed event for a scroll we made. Any other position reflects
    // a reader move, regardless of the input device.
    s.reconcile = function () {
      if (el.clientHeight <= 0) return;
      // Reaching the bottom resumes following even when the stream is quiet.
      // There may be no further scroll event to signal the change.
      if (el.scrollHeight - el.clientHeight - el.scrollTop <= FOLLOW_EPS) { s.follow = true; s.anchorNode = null; s.expected = NO_ECHO; s.clearEvicted(); return; }   // retire the old coordinate so a later return here is not misread as an echo
      if (Math.abs(el.scrollTop - s.expected) < 1) return;   // our own scroll left the reader in history
      s.follow = false; s.captureAnchor(); s.expected = NO_ECHO;   // a move away and back counts as two reader moves
    };
    el.addEventListener("scroll", s.reconcile);
    var ro = null;
    if (window.ResizeObserver) {
      ro = new ResizeObserver(function () {
        var now = el.clientHeight > 0;
        if (now && !s.laidOut) {   // the browser may have restored a stale position
          s.write(function () { s.apply(true); });   // a missing anchor puts the reader at the top
        }
        s.laidOut = now;
      });
      ro.observe(el);
    }
    s.dispose = function () { el.removeEventListener("scroll", s.reconcile); if (ro) ro.disconnect(); if (s.notice && s.notice.parentNode) s.notice.parentNode.removeChild(s.notice); el._ccPane = null; };
    return s;
  }

  function appendLine(el, cls, text) {
    if (!el) return;
    var s = ensurePaneController(el);
    // Clearing the pane detaches the old anchor. Start the next session
    // at the tail even if the reader was browsing earlier output.
    if (el.childNodes.length === 0) { s.follow = true; s.anchorNode = null; s.anchorEvicted = false; s.expected = NO_ECHO; s.clearEvicted(); }
    var laidOut = el.clientHeight > 0;
    if (!laidOut) {
      s.laidOut = false;   // output arriving while hidden: track the hidden state here too, not only via the observer
    } else if (!s.laidOut) {
      // The first line after a pane reappears can beat ResizeObserver.
      // The browser's restored position may point at a different line.
      // Use the saved anchor or tail before accepting any new scroll.
      s.laidOut = true;
      s.write(function () { s.apply(true); });
    } else {
      // A scroll and a new line can land in the same frame. Read the current
      // position first so following the tail won't undo a reader's move.
      s.reconcile();
    }
    var div = document.createElement("div");
    div.className = cls;
    div.textContent = text;
    el.appendChild(div);
    while (el.childNodes.length > 300) {
      var first = el.firstChild;
      if (first === s.anchorNode) { s.anchorNode = null; s.anchorEvicted = true; s.showEvicted(); }   // history reader's own line aged out
      el.removeChild(first);
    }
    // Hidden panes have no useful layout. Wait until they reappear before
    // pinning the reader's line or following the tail.
    if (laidOut) s.write(function () { s.apply(false); });
  }
  function ensureSocket() {
    if (socket || !window.io) return socket;
    // Keep Socket.IO on long polling. Flask-SocketIO runs in threading mode
    // under Werkzeug, and the frozen build omits simple-websocket. An upgrade
    // can appear to succeed at the handshake and then drop the connection,
    // silencing flash_progress, crack_log and serial_output. Polling handles
    // the event rate without depending on WebSocket support.
    socket = window.io({ auth: { csrf: window.CSRF_TOKEN || "" }, transports: ["polling"], upgrade: false });
    socket.on("serial_output", function (msg) {
      if (!msg || !msg.port) return;
      var style = msg.app === true ? "wa" : "rx";
      (serialSinks[msg.port] || []).forEach(function (el) { appendLine(el, style, msg.line); });
    });
    socket.on("serial_notice", function (msg) {
      if (!msg || !msg.port) return;
      (serialSinks[msg.port] || []).forEach(function (el) { appendLine(el, "wa", msg.message); });
    });
    socket.on("serial_open", function (msg) {
      resubscribeSubscription(msg.port);
    });
    socket.on("connect", function () {
      // Serial subscriptions belong to a socket session. After a reconnect
      // the server needs a fresh subscribe_serial for every port still on
      // screen before it can forward output again.
      subscribedPorts = Object.create(null);
      Object.keys(serialSinks).forEach(function (p) {
        if (serialSinks[p] && serialSinks[p].length) subscribePort(p);
      });
    });
    socket.on("disconnect", function (reason) {
      // The server can revoke this socket when the password changes even
      // though this tab already has a fresh HTTP cookie. Socket.IO leaves
      // a server disconnect closed until the client asks to reconnect.
      // Wait for our own save or clear response before making that request
      // so the polling handshake carries the new cookie. Consume the flag
      // once. Leave transport failures to Socket.IO's normal reconnection
      // handling.
      if (reason === "io server disconnect" && reconnectAfterAuthChange) {
        reconnectAfterAuthChange = false;
        if (socket) socket.connect();   // the "connect" handler above then re-subscribes every open sink
      }
    });
    return socket;
  }
  function recoverSocketAfterAuthChange() {
    // The password response and forced disconnect can arrive in either
    // order. The response supplies the new cookie. If the socket is still
    // up, wait for the disconnect. Otherwise use the new cookie now.
    // Either order allows just one reconnect attempt.
    if (!socket) return;                   // nothing was streaming; a later ensureSocket() connects fresh
    if (socket.connected) {
      reconnectAfterAuthChange = true;     // wait for the server disconnect
    } else {
      reconnectAfterAuthChange = false;
      socket.connect();                    // the new cookie is ready
    }
  }
  function subscribePort(port) {
    if (!port) return;
    ensureSocket();
    if (!socket || socket.disconnected || subscribedPorts[port]) return;
    var attempt = {state: "joining", opened: false};
    subscribedPorts[port] = attempt;
    socket.timeout(5000).emit("subscribe_serial", {
      port: port, ask: ++serialAsk, csrf: window.CSRF_TOKEN || ""
    }, function (error, ack) {
      if (subscribedPorts[port] !== attempt) return;
      if (!error && ack && ack.port === port && ack.following === true) {
        attempt.state = "following";
      } else if (!error && ack && ack.reason === "limited") {
        attempt.state = "limited";
        setTimeout(function () {
          if (subscribedPorts[port] !== attempt) return;
          attempt.state = "waiting";
          resubscribeSubscription(port);
        }, 2000);
      } else {
        attempt.state = "waiting";
        if (attempt.opened) resubscribeSubscription(port);
      }
    });
  }
  function bindTerminal(port, el, resetLine) {
    if (!port || !el) return;
    serialSinks[port] = serialSinks[port] || [];
    if (serialSinks[port].indexOf(el) === -1) {
      serialSinks[port].push(el);
      if (resetLine) { el.innerHTML = ""; appendLine(el, "p", resetLine); }
    }
    subscribePort(port);
  }
  function unbindTerminalEl(el) {
    // Dashboard and Operate reuse terminal elements. Remove the element
    // from every port before binding it again, or output from the last
    // device could appear under the new device's name.
    if (!el) return;
    Object.keys(serialSinks).forEach(function (p) {
      var i = serialSinks[p].indexOf(el);
      if (i !== -1) serialSinks[p].splice(i, 1);
    });
  }
  // A link-open event can restore the subscription before the next inventory arrives.
  function invalidateSubscription(port) {
    delete subscribedPorts[port];
    if (ctx.dashBoundPort === port) ctx.dashBoundPort = null;
  }
  function resubscribeSubscription(port) {
    var attempt = subscribedPorts[port];
    // Either the inventory or the socket can see the link return before the reply.
    if (attempt && attempt.state === "joining") attempt.opened = true;
    if (attempt && attempt.state !== "waiting") return;
    delete subscribedPorts[port];
    if (serialSinks[port] && serialSinks[port].length) subscribePort(port);
  }

  views["operate-console"](ctx);

  views["device-fw"](ctx);

  // Each browser remembers its own expanded cards across reloads.
  // Private windows can deny storage access. In that case keep the
  // template's collapsed default.
  (function persistCollapsibles() {
    document.querySelectorAll("details.collapsible[id]").forEach(function (d) {
      var key = "cc.collapse." + d.id;
      try {
        var saved = localStorage.getItem(key);
        if (saved === "1") d.open = true;
        else if (saved === "0") d.open = false;
      } catch (e) { /* storage unavailable */ }
      d.addEventListener("toggle", function () {
        try { localStorage.setItem(key, d.open ? "1" : "0"); } catch (e) { /* ignore */ }
      });
    });
  })();

  views["terminal"](ctx);

  initSettings();

  views["operate-macros"](ctx);

  bindSafety();

  views["operate-broadcast"](ctx);

  views["xcomm-stream"](ctx);

  views["xcomm-rules"](ctx);

  views["device-sw"](ctx);

  views["hunt-tail"](ctx);

  var bindCaptures = views["crack"](ctx);

  views["device-flipper"](ctx);

  views["operate-antenna"](ctx);

  views["device-orbic"](ctx);

  bindCaptures();

  views["device-mesh"](ctx);

  views["map-flock"](ctx);

  views["map-offline"](ctx);

  views["drive-share"](ctx);

  views["hunt-sense"](ctx);

  // Device inventory is shared. Other polling depends on the visible
  // view, and the timer stops when the window is hidden so a background
  // workspace needn't keep asking the host for updates.
  ctx.refreshHealth(); ctx.refreshDevices(); ctx.refreshTargets();   // seed the shared data before the first poll
  function _activeView() {
    var el = document.querySelector(".main .view.on");
    return el ? el.dataset.view : "";
  }
  function _activeHuntSub() {
    var el = document.querySelector('.view[data-view="hunt"] .sub.on');
    return el ? el.dataset.sub : "";
  }
  function _pollTick() {
    var v = _activeView();
    // Operate and Terminal also use the device list. Refresh it even
    // while the dashboard is hidden so a disconnected device can't stay
    // selected in another view.
    ctx.refreshDevices();
    if (v === "device") { ctx.refreshHealth(); ctx.refreshTargets(); }
    else if (v === "hunt") {
      ctx.refreshTargets();
      if (_activeHuntSub() === "ble") ctx.refreshBleObservations();
      // Other Hunt tabs have no use for sensing data.
      if (_activeHuntSub() === "sense" && window.__ccRefreshSense) window.__ccRefreshSense();
    }
    // Remaining views are static or receive socket events.
  }
  // An idle window can wait up to 20 seconds between polls to spare
  // the host extra requests. Navigation, an action or a return to the
  // window calls _forcePoll for an immediate refresh and resets the
  // delay to five seconds.
  var _POLL_MIN = 5000, _POLL_MAX = 20000, _pollEvery = _POLL_MIN, _pollTimer = null;
  function _schedule() {
    _pollTimer = setTimeout(function () {
      _pollTick();
      _pollEvery = Math.min(Math.round(_pollEvery * 1.5), _POLL_MAX);   // idle → slower
      _schedule();
    }, _pollEvery);
  }
  function _startPoll() { if (!_pollTimer) { _pollEvery = _POLL_MIN; _schedule(); } }
  function _stopPoll() { if (_pollTimer) { clearTimeout(_pollTimer); _pollTimer = null; } }
  function _forcePoll() {                    // instant refresh + reset to the fast cadence
    _pollEvery = _POLL_MIN;
    _pollTick();
    if (_pollTimer) { clearTimeout(_pollTimer); _pollTimer = null; _schedule(); }
  }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { _stopPoll(); }
    else { _forcePoll(); _startPoll(); }   // catch-up on re-show, then resume fast
  });
  window.__ccPollTick = _forcePoll;        // nav handlers + actions force an instant refresh on switch
  if (_activeView() === "hunt" && _activeHuntSub() === "ble") ctx.refreshBleObservations();
  if (!document.hidden) { _startPoll(); }
})();
