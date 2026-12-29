(function (global) {
  "use strict";

  var SERVICES = ["wigle", "wdgwars", "wardrift"];
  var names = { wigle: "WiGLE", wdgwars: "WDG Wars", wardrift: "Wardrift" };

  function element(tag, className, label) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (label !== undefined) node.textContent = String(label);
    return node;
  }

  function request(path, method, data) {
    var options = { method: method || "GET", credentials: "same-origin", headers: {} };
    if (data !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.headers["X-CSRF-Token"] = global.CSRF_TOKEN || "";
      options.body = JSON.stringify(data);
    }
    return global.fetch(path, options).then(function (response) {
      return response.json().then(function (value) {
        if (!response.ok && value.error !== "confirm_required") throw new Error(value.error || "Request failed");
        return value;
      });
    });
  }

  function previewFiles(files, services) {
    var query = new URLSearchParams();
    files.forEach(function (file) { query.append("file", file); });
    services.forEach(function (name) { query.append("service", name); });
    return request("/api/uploads/preview?" + query.toString());
  }

  function ageText(seconds) {
    if (seconds == null) return "age unknown";
    if (seconds < 60) return "less than a minute ago";
    var unit = seconds < 3600 ? "minute" : seconds < 86400 ? "hour" : "day";
    var count = Math.floor(seconds / { minute: 60, hour: 3600, day: 86400 }[unit]);
    return count + " " + unit + (count === 1 ? "" : "s") + " ago";
  }

  function mount(root, uploads = global.CCFieldStatus.uploads) {
    var timer = null;
    var status = element("p", "field-state", "Loading share status");
    var errorNote = element("p", "field-note");
    errorNote.hidden = true;
    var connection = element("p", "field-note", "Checking local access");
    var services = element("div", "uploads-services");
    var path = element("textarea", "uploads-path");
    var selection = element("div", "field-actions");
    var preview = element("pre", "field-note");
    var queueHeading = element("h4", "", "Waiting files");
    queueHeading.tabIndex = -1;
    var requeue = element("pre", "field-note");
    var remaining = element("h4", "", "Other waiting files");
    var waiting = element("pre", "field-note");
    var ledger = element("pre", "field-note");
    var stats = element("div", "uploads-services");
    var checks = {};
    var markers = {};
    var results = {};

    function say(error) {
      errorNote.hidden = false;
      errorNote.textContent = error.message || String(error);
    }
    function chosen() { return SERVICES.filter(function (name) { return checks[name].checked; }); }
    function files() { return path.value.split(/\r?\n/).map(function (value) { return value.trim(); }).filter(Boolean); }
    function show(node, value) {
      node.textContent = JSON.stringify(value, function (key, entry) {
        return key === "state" && entry === "unconfirmed" ? "Answered without confirming" : entry;
      }, 2);
    }
    function showStats(value) {
      stats.textContent = "";
      SERVICES.forEach(function (name) {
        var row = value.services && value.services[name] || {};
        var card = element("section", "field-card");
        card.setAttribute("aria-label", names[name] + " statistics");
        var title = element("h4");
        var initials = element("span", "", row.initials);
        initials.setAttribute("aria-hidden", "true");
        title.appendChild(initials);
        title.appendChild(element("span", "", " " + names[name] + (row.account ? " · " + row.account : "")));
        card.appendChild(title);
        card.appendChild(element("p", "field-note", "State: " + (row.state || "unavailable") +
          (row.age_seconds == null ? "" : " · Cached " + ageText(row.age_seconds))));
        if (row.detail) card.appendChild(element("p", "field-note", row.detail));
        var numbers = row.numbers || {};
        Object.keys(numbers).forEach(function (key) {
          card.appendChild(element("p", "", key.replace(/_/g, " ") + ": " + numbers[key]));
        });
        if (row.growth) card.appendChild(element("p", "field-note",
          "Growth: " + row.growth.change + " over " + row.growth.days + " days"));
        var history = row.history || [];
        if (history.length) {
          card.appendChild(element("h5", "", "Saved totals"));
          history.forEach(function (point) {
            card.appendChild(element("p", "field-note",
              new Date(point.time * 1000).toLocaleString() + " · " + ageText(point.age_seconds) + " · " + point.total));
          });
        }
        stats.appendChild(card);
      });
    }
    function showFiles(node, files) {
      node.hidden = !files.length;
      if (node.hidden) {
        node.textContent = "";
        return;
      }
      show(node, files.map(function (file) {
        return { name: file.name, ready: file.ready, services: file.services };
      }));
    }
    function showUploads(snapshot) {
      var state = snapshot.state;
      var needsFiles = snapshot.requeue.length > 0;
      queueHeading.textContent = needsFiles ? "Files to requeue" : "Waiting files";
      if (!needsFiles && !snapshot.waiting.length) queueHeading.textContent = snapshot.text;
      showFiles(requeue, snapshot.requeue);
      remaining.hidden = !needsFiles || !snapshot.waiting.length;
      showFiles(waiting, snapshot.waiting);
      if (!state) {
        status.textContent = snapshot.text;
        connection.textContent = "Connection status unavailable";
        SERVICES.forEach(function (name) {
          markers[name].textContent = "Key status unavailable";
          results[name].textContent = "Account status unavailable";
        });
        return;
      }
      status.textContent = (state.mode === "auto" ? "Automatic uploads" : "Manual uploads") + " · " + snapshot.text;
      connection.textContent = state.connection && state.connection.local_only ?
        "The workspace is listening on this computer only. Internet and handheld connectivity have not been checked." :
        "The workspace may be available beyond this computer. Account checks are available only at this computer. Internet and handheld connectivity have not been checked.";
      SERVICES.forEach(function (name) {
        var service = state.services && state.services[name];
        markers[name].textContent = service && service.configured ? "Key saved" : "Key needed";
        var last = service && service.test;
        results[name].textContent = last ?
          "Last account check: " + (last.ok ? "accepted" : "not accepted") +
          (last.time ? " at " + new Date(last.time * 1000).toLocaleString() : "") +
          (last.detail ? ". " + last.detail : "") +
          ". This result may predate a key change." : "Account not checked in this session";
      });
    }
    function refresh() {
      errorNote.hidden = true;
      return Promise.all([
        uploads.update(request("/api/uploads/state")),
        request("/api/uploads/ledger").then(function (value) { show(ledger, value.entries || value); }).catch(say),
        request("/api/uploads/stats").then(showStats).catch(say)
      ]);
    }
    function button(label, action) {
      var node = element("button", "", label);
      node.type = "button";
      node.addEventListener("click", function () { Promise.resolve().then(action).catch(say); });
      return node;
    }

    root.textContent = "";
    root.classList.add("uploads-panel");
    root.appendChild(status);
    root.appendChild(errorNote);
    root.appendChild(connection);
    root.appendChild(element("h3", "", "Services and keys"));
    SERVICES.forEach(function (name) {
      var card = element("section", "field-card");
      var title = element("h4", "", names[name]);
      var marker = element("span", "field-note", "Checking key");
      marker.setAttribute("data-upload-status", name);
      markers[name] = marker;
      var result = element("p", "field-note", "Account not checked in this session");
      results[name] = result;
      var key = element("input", "uploads-key");
      key.type = "password";
      key.autocomplete = "new-password";
      key.placeholder = "New key";
      var checkLabel = element("label", "field-row");
      var check = element("input");
      check.type = "checkbox";
      checks[name] = check;
      checkLabel.appendChild(check);
      checkLabel.appendChild(element("span", "", "Send to " + names[name]));
      var actions = element("div", "field-actions");
      actions.appendChild(button("Save key", function () {
        if (!key.value) throw new Error("Enter a key first");
        return request("/api/uploads/keys", "POST", { service: name, key: key.value }).then(function () {
          key.value = "";
          return refresh();
        });
      }));
      actions.appendChild(button("Clear key", function () {
        return request("/api/uploads/keys/" + name, "DELETE", {}).then(refresh);
      }));
      actions.appendChild(button("Test", function () {
        result.textContent = "Checking account";
        return request("/api/uploads/test", "POST", { service: name }).then(refresh, function (error) {
          result.textContent = error.message || String(error);
        });
      }));
      card.appendChild(title);
      card.appendChild(marker);
      card.appendChild(result);
      card.appendChild(key);
      card.appendChild(actions);
      card.appendChild(checkLabel);
      services.appendChild(card);
    });
    root.appendChild(services);
    root.appendChild(element("h3", "", "Finished files"));
    root.appendChild(element("p", "field-note", "Enter one local file path per line. Preview before sharing."));
    path.setAttribute("aria-label", "Files to share");
    root.appendChild(path);
    root.appendChild(selection);
    selection.appendChild(button("Preview", function () {
      return previewFiles(files(), chosen()).then(function (value) { show(preview, value); });
    }));
    selection.appendChild(button("Queue selected", async function () {
      var payload = { files: files(), services: chosen(), confirm: false };
      var value = await request("/api/uploads/queue", "POST", payload);
      if (value.error === "confirm_required") {
        var lines = (value.reasons || []).concat(value.notes || []);
        var aircraft = payload.files.filter(function (file) { return /aircraft\.json\.gz$/i.test(file); });
        if (payload.services.includes("wardrift") && aircraft.length) {
          var report = await previewFiles(aircraft, ["wardrift"]);
          if (report.files.length !== aircraft.length) throw new Error("Incomplete aircraft preview");
          report.files.forEach(function (file) {
            if (file.kind === "aircraft_gz") {
              if (!file.services.wardrift.reason) throw new Error("Aircraft age unavailable");
              lines.push(file.name + " (Wardrift)\n" + file.services.wardrift.reason);
            }
          });
        }
        preview.textContent = lines.join("\n");
        if (!global.confirm(preview.textContent + "\n\nShare these files with the selected services?")) return;
        payload.confirm = true;
        if (value.again > 0) payload.again = true;
        value = await request("/api/uploads/queue", "POST", payload);
      }
      show(preview, value);
      return refresh();
    }));
    selection.appendChild(button("Retry refusals", function () {
      return request("/api/uploads/retry", "POST", {}).then(refresh);
    }));
    root.appendChild(preview);
    root.appendChild(element("h3", "", "Upload ledger"));
    root.appendChild(queueHeading);
    root.appendChild(requeue);
    root.appendChild(remaining);
    root.appendChild(waiting);
    root.appendChild(ledger);
    root.appendChild(element("h3", "", "Statistics"));
    var signIn = element("div", "field-card");
    signIn.appendChild(element("h4", "", "Wardrift account"));
    var username = element("input");
    username.type = "text";
    username.autocomplete = "username";
    username.placeholder = "Username";
    var password = element("input");
    password.type = "password";
    password.autocomplete = "current-password";
    password.placeholder = "Password";
    var signInResult = element("p", "field-note");
    signIn.appendChild(username);
    signIn.appendChild(password);
    signIn.appendChild(button("Sign in", function () {
      return request("/api/uploads/stats/sign-in", "POST",
        { username: username.value, password: password.value }).then(function (answer) {
          password.value = "";
          signInResult.textContent = answer.state === "signed_in" ? "Signed in" : "Sign-in not accepted";
          return refresh();
        }, function (error) {
          password.value = "";
          throw error;
        });
    }));
    signIn.appendChild(button("Sign out", function () {
      return request("/api/uploads/stats/sign-out", "POST", {}).then(function () {
        signInResult.textContent = "Signed out";
        return refresh();
      });
    }));
    signIn.appendChild(signInResult);
    root.appendChild(signIn);
    root.appendChild(button("Refresh statistics", function () {
      return request("/api/uploads/stats/refresh", "POST", {}).then(refresh);
    }));
    root.appendChild(stats);

    function visible() {
      return root.getClientRects().length > 0;
    }
    function syncVisibility() {
      if (timer) { global.clearInterval(timer); timer = null; }
      if (visible()) {
        refresh();
        timer = global.setInterval(refresh, 2000);
      }
    }
    uploads.subscribe(showUploads);
    syncVisibility();
    return { syncVisibility: syncVisibility, refresh: refresh, focusQueue: function () { queueHeading.focus(); } };
  }

  var root = global.document && global.document.getElementById("uploads-root");
  var panel = root ? mount(root) : { syncVisibility: function () {} };
  global.CCUploads = panel;
  if (typeof module !== "undefined") module.exports = { mount: mount, services: SERVICES };
})(typeof window !== "undefined" ? window : globalThis);
