(function () {
  "use strict";

  const firmwareView = window.CCViews["device-fw"];
  window.CCViews["device-fw"] = function (ctx) {
    firmwareView(ctx);

    const root = document.getElementById("fw-queue");
    if (!root) return;
    const profileSelect = root.querySelector("#fw-queue-profile");
    const addButton = root.querySelector("#fw-queue-add");
    const runButton = root.querySelector("#fw-queue-run");
    const clearButton = root.querySelector("#fw-queue-clear");
    const stopButton = root.querySelector("#fw-queue-stop");
    const message = root.querySelector("#fw-queue-message");
    const list = root.querySelector("#fw-queue-jobs");
    const { display, refused, boardUnknown, flashMode } = CCFirmwareDisplay;
    const jobs = [];
    let running = false;
    let active = null;
    let early = [];
    let stopAfter = false;

    document.querySelectorAll(".fw-flash[data-profile]").forEach(function (button) {
      const option = document.createElement("option");
      option.value = button.dataset.profile;
      option.textContent = button.dataset.profile;
      profileSelect.appendChild(option);
    });

    function modeOf(job) {
      return job.mode || (job.writes ? job.writes + ", the profile's mode" : "profile mode");
    }

    function render() {
      list.textContent = "";
      jobs.forEach(function (job, index) {
        const item = document.createElement("li");
        item.className = "field-row";
        const label = document.createElement("span");
        const details = [job.port, job.profile, job.variant, modeOf(job), job.status === "Ended" && job.id].filter(Boolean);
        item.appendChild(label);
        if (job.status === "Ended") display(label, { text: job.result, facts: job.facts }, details);
        else label.textContent = [...details, job.status].join(" · ");
        [["Up", -1], ["Down", 1]].forEach(function ([word, step]) {
          const button = document.createElement("button");
          button.type = "button";
          button.className = "btn sm";
          button.textContent = word;
          button.disabled = running || index + step < 0 || index + step >= jobs.length;
          button.addEventListener("click", function () {
            jobs.splice(index, 1);
            jobs.splice(index + step, 0, job);
            render();
          });
          item.appendChild(button);
        });
        list.appendChild(item);
      });
      addButton.disabled = running || !profileSelect.options.length;
      profileSelect.disabled = running;
      runButton.disabled = running || !jobs.some(job => job.status === "Ready") || !ctx.socket?.connected;
      clearButton.disabled = running || !jobs.length;
      stopButton.hidden = !running;
      stopButton.disabled = !active?.id || active.stopAsked;
    }

    addButton.addEventListener("click", function () {
      if (running) return;
      const chosen = document.querySelector("#fw-ports .dev-row.sel");
      const port = chosen?.dataset.port;
      // The queue is reviewed for the board on the port now; another one put there later gets nothing.
      const board = chosen?.dataset.board || "";
      const profile = profileSelect.value;
      const button = Array.from(document.querySelectorAll(".fw-flash[data-profile]"))
        .find(item => item.dataset.profile === profile);
      if (!port || !button) {
        message.textContent = "Select a target port and firmware first.";
        return;
      }
      const row = button.closest(".fwrow");
      const select = row?.querySelector(".fw-mode");
      const mode = select?.value || "";
      jobs.push({ port, board, profile, variant: row?.querySelector(".fw-variant")?.value || "",
        mode, writes: flashMode(mode, select?.dataset?.mode).mode, status: "Ready", id: null });
      message.textContent = "Review the order, then flash the queue.";
      render();
    });

    clearButton.addEventListener("click", function () {
      if (running) return;
      jobs.length = 0;
      message.textContent = "Queue cleared.";
      render();
    });

    function end(ending) {
      active.status = "Ended";
      active.result = ending.text;
      active.facts = ending.facts;
      active = null;
      early = [];
    }

    function lost() {
      end({ text: boardUnknown });
      running = false;
      message.textContent = "Queue paused. Check this board before retrying.";
      render();
    }

    function next() {
      if (stopAfter) {
        running = false;
        stopAfter = false;
        message.textContent = "Queue paused after the safe stop. Review each result before continuing.";
        render();
        return;
      }
      active = jobs.find(job => job.status === "Ready");
      if (!active) {
        running = false;
        message.textContent = "Queue finished. Review each result before retrying a board.";
        render();
        return;
      }
      active.status = "Starting";
      early = [];
      render();
      const request = { port: active.port, profile_id: active.profile, variant: active.variant };
      if (active.writes) request.mode = active.writes;
      if (active.board) request.board = active.board;
      const job = active;
      ctx.postJSON("/api/flash", request).then(function (reply) {
        if (active !== job) return;
        if (reply?.profile !== job.profile || reply.port !== job.port ||
            typeof reply.flash !== "string" || !reply.flash.trim()) {
          lost();
          return;
        }
        active.id = reply.flash;
        active.status = "Running · " + reply.flash;
        render();
        const buffered = early;
        early = [];
        for (const event of buffered) if (active === job) receive(event);
      }, function (error) {
        if (active !== job) return;
        if (!refused(error)) return lost();
        end({ text: "Did not start" });
        message.textContent = "The flash request was refused. Check the selected port and build.";
        render();
        next();
      });
    }

    function receive(event) {
      if (!running || !active || event.profile !== active.profile || event.port !== active.port) return;
      if (!active.id) {
        early.push(event);
        return;
      }
      if (event.flash !== active.id) return;
      if (event.done === true || event.busy === true) {
        end(CCFirmwareEnd("flash", event));
      } else {
        active.status = "Running · " + active.id + (typeof event.percent === "number" ?
          " · " + event.percent + "%" : "");
        render();
        return;
      }
      render();
      next();
    }

    runButton.addEventListener("click", function () {
      if (running || !ctx.socket?.connected) return;
      const ready = jobs.filter(job => job.status === "Ready");
      if (!ready.length) return;
      const review = ready.map(job => job.port + " · " + job.profile +
        (job.variant ? " · " + job.variant : " · build chosen by profile") +
        " · " + modeOf(job)).join("\n");
      if (!window.confirm("Flash these jobs in order?\n\n" + review +
          "\n\nEach write may erase settings and cannot be interrupted mid-write. Keep each board connected until its final result.")) return;
      ready.forEach(job => { job.id = null; job.stopAsked = false; });
      running = true;
      stopAfter = false;
      message.textContent = "Flashing one job at a time.";
      next();
    });

    stopButton.addEventListener("click", function () {
      if (!active?.id || active.stopAsked || !window.confirm("Request a safe stop for job " + active.id +
          "? A write already in progress continues to its final result.")) return;
      const job = active;
      job.stopAsked = true;
      stopAfter = true;
      ctx.postJSON("/api/cancel", { port: job.port, work: job.id }).then(function (reply) {
        if (active === job && reply.cancel_requested === true) {
          message.textContent = "Stop requested. Waiting for the final result.";
        }
      }, function (error) {
        if (active === job) {
          message.textContent = "Stop was not accepted. Wait for the final result.";
          job.stopAsked = false;
          stopAfter = false;
          render();
        }
      });
      render();
    });

    ctx.ensureSocket();
    if (ctx.socket) {
      ctx.socket.on("connect", render);
      ctx.socket.on("flash_progress", event => { if (event?.done === true || !event?.busy) receive(event); });
      ctx.socket.on("flash_busy", event => receive({ ...event, busy: true }));
      ctx.socket.on("disconnect", function () {
        if (!running || !active) return;
        lost();
      });
    }
    render();
  };
})();
