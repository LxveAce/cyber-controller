"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const path = "/work/scan/sensing";

function clock() {
    const set = window.setInterval;
    const clear = window.clearInterval;
    const timers = new Map();
    let tick = 0;
    const now = Date.now();
    Date.now = () => now + tick;
    window.setInterval = (fn, interval, ...args) => {
        if (interval !== 1000 && interval !== 2000) return set(fn, interval, ...args);
        const id = -timers.size - 1;
        timers.set(id, {fn, interval});
        return id;
    };
    window.clearInterval = id => timers.delete(id) || clear(id);
    window.advance = ms => {
        tick += ms;
        for (const {fn, interval} of timers.values()) if (interval <= ms) fn();
    };
}

async function bounds(page) {
    const overflow = await page.evaluate(() => {
        const elements = [document.documentElement, document.querySelector("main"),
            ...document.querySelectorAll(".sensing, .sense-body, .sense-panel, .sense-row, .sense-tabs, " +
                ".sense-grid, .cg-bar, .sensing dialog, .sensing button:not(.cg-cell button)")];
        return elements.filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
            .map(el => [el.className || el.tagName, el.clientWidth, el.scrollWidth]);
    });
    assert.deepEqual(overflow, []);
}

test("Scan opens Sensing, uses the shared recorder and remains usable without native samples", async t => {
    const view = await open(t, {path: "/work/operate/calculator",
        server: "tests.workspace.test_sensingpage", init: clock});
    const {page, origin, tell, invokes, errors} = view;
    const navigation = page.getByRole("navigation", {name: "Stages and pages"});
    await navigation.getByRole("button", {name: /^Scan/}).click();
    await navigation.getByRole("link", {name: "Sensing", exact: true}).click();
    const root = page.locator(".ws-page").getByRole("region", {name: "Sensing", exact: true});
    const role = (type, name) => root.getByRole(type, {name, exact: true});
    const button = name => role("button", name);
    const tab = name => role("tab", name);
    const field = name => role("textbox", name);
    const seen = words => root.getByText(words).filter({visible: true}).first().waitFor();
    const dialog = page.getByRole("dialog");
    const confirm = dialog.getByRole("button", {name: "Confirm", exact: true});
    const press = key => page.keyboard.press(key);
    async function review(name, check = () => {}) {
        await button(name + " · WRITES").click();
        await confirm.waitFor();
        assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
        assert.ok(await dialog.getByRole("button", {name: "STOP ALL"}).isVisible());
        check(await dialog.innerText());
        await press("Tab");
        await press("Enter");
        await dialog.waitFor({state: "detached"});
    }

    await seen("Room · Occupied");
    assert.equal(page.url(), origin + path);
    await page.goto(origin + path);
    await seen("Room · Occupied");
    assert.equal(page.url(), origin + path);
    await seen("No server configured");
    await seen("Node link unverified");
    await seen("Older entries omitted: 2");
    await bounds(page);
    assert.ok(await root.getByRole("tabpanel").locator(".sense-columns").evaluate(el =>
        el.firstElementChild.offsetTop === el.lastElementChild.offsetTop));
    await tab("Sense").focus();
    await press("ArrowRight");
    assert.equal(await tab("RuView").getAttribute("aria-selected"), "true");
    await press("End");
    assert.ok(await button("Stop recording · STOP").isDisabled());
    await press("Home");
    assert.ok(await tab("Sense").evaluate(el =>
        el === document.activeElement && el.matches(":focus-visible") && getComputedStyle(el).outlineStyle !== "none"));
    const filter = role("searchbox", "Filter");
    const east = role("gridcell", "East");
    const west = role("gridcell", "West");
    await east.click();
    await press("ArrowDown");
    assert.ok(await west.evaluate(el => el === document.activeElement));
    await button("Filter by this value").click();
    await east.waitFor({state: "hidden"});
    assert.equal(await filter.inputValue(), 'node_id == "West"');
    await seen("Room · Occupied");
    await button("Clear").click();
    await east.waitFor();
    await filter.fill('node_id == "West"');
    await press("Enter");
    await east.waitFor({state: "hidden"});
    await seen("Room · Occupied");
    await filter.fill("bad");
    await press("Enter");
    await seen("Invalid filter");
    await press("Escape");
    assert.equal(await filter.inputValue(), 'node_id == "West"');
    await button("Clear").click();
    await east.waitFor();
    await tell("many");
    await button("Refresh readings").click();
    await seen("256 of 256");
    await root.getByRole("row", {selected: true}).filter({hasText: "West"}).waitFor();
    await east.click();
    await press("End");
    const grid = role("grid", "Accepted readings");
    await role("gridcell", "Node 253").waitFor();
    assert.ok(await grid.evaluate(el => el.scrollTop > 0));
    assert.ok(await grid.getByRole("row").count() <= 129);

    const address = await tell("address");
    await tab("Server").click();
    const profile = field("Profile name");
    const url = field("RuView server address");
    const token = root.getByLabel("Token, if the server wants one", {exact: true});
    await profile.fill("Studio");
    await url.fill(address);
    await token.fill("z9");
    await button("Save · WRITES").click();
    await confirm.waitFor();
    assert.doesNotMatch(await dialog.innerText(), /z9/);
    await press("Escape");
    await dialog.waitFor({state: "detached"});
    await seen("Cancelled.");
    assert.equal(await token.inputValue(), "");
    assert.equal(await profile.inputValue(), "Studio");
    assert.ok(await button("Save · WRITES").evaluate(el => el === document.activeElement));
    await token.fill("z9");
    await review("Save", words => {
        assert.ok(words.includes(address));
        assert.doesNotMatch(words, /z9/);
    });
    await seen("Profile · Studio");
    await page.reload();
    await seen("Profile · Studio");
    await seen("RuView · Simulation");
    await tab("Server").click();
    assert.equal(await url.inputValue(), address);
    assert.doesNotMatch(await token.inputValue(), /z9/);
    const mask = await token.inputValue();
    assert.ok(mask);
    await button("Save · WRITES").click();
    await confirm.waitFor();
    await press("Escape");
    await dialog.waitFor({state: "detached"});
    await seen("Cancelled.");
    assert.equal(await token.inputValue(), mask);
    const saving = view.hold(e => e.id === "sensing.save" && e.decision);
    await profile.fill("Study");
    await review("Save");
    await saving.arrived;
    await profile.fill("Office");
    saving.release();
    await seen("Profile · Study");
    assert.equal(await profile.inputValue(), "Office");
    assert.equal(await token.inputValue(), mask);
    await review("Save");
    await seen("Profile · Office");
    assert.equal(invokes.findLast(e => e.id === "sensing.config").reply.result.token_set, true);
    assert.equal(await token.inputValue(), mask);
    await role("combobox", "Saved RuView profiles").selectOption("Studio");
    await button("Use profile · WRITES").click();
    await confirm.waitFor();
    await press("Escape");
    await dialog.waitFor({state: "detached"});
    await seen("Cancelled.");
    assert.equal(await token.inputValue(), mask);
    await review("Use profile", words => assert.match(words, /Studio/));
    await seen("Profile · Studio");
    await button("Check server operations").click();
    await seen(/^available$/);
    await seen(/^unavailable$/);
    await button("Refresh catalog").click();
    await role("combobox", "Inspect catalog entry").selectOption("1");
    await root.getByRole("definition").filter({hasText: "Quiet"}).waitFor();
    await tell("literal");
    await tell("empty");
    await profile.fill("Unsent");
    await page.evaluate(() => advance(2000));
    await seen("Room · Unknown");
    assert.equal(await profile.inputValue(), "Unsent");
    assert.ok(await profile.evaluate(el => el === document.activeElement));
    await tab("Sense").click();
    await seen("Historical");
    await tab("RuView").click();
    await seen("<b>still</b>");
    await seen("Withheld for privacy");
    assert.equal(await root.locator("b").count(), 0);
    await root.getByText("Pose keypoints").click();
    await seen("Wrist");

    await tab("Calibration").click();
    assert.ok(await button("Start calibration · WRITES").isDisabled());
    const node = role("combobox", "Calibration node");
    assert.equal(await node.getByRole("option").count(), 2);
    await node.selectOption("0");
    await review("Start calibration");
    await seen("Request acknowledged.");
    await seen("Frames 0 (minimum 120)");
    await review("Finish calibration");
    await button("Check calibration").click();
    await seen("Measured state · collecting");

    await tab("Recordings").click();
    await seen("0 of 1,024 requests kept");
    const name = field("Name for a new recording");
    const exact = role("checkbox", "Use this exact name");
    await name.fill("trial");
    await button("New ending").click();
    await seen(/Proposed name · trial_[a-f0-9]{6}/);
    await exact.check();
    await review("Start", words => {
        assert.match(words, /Studio/);
        assert.match(words, /trial/);
        assert.match(words, /overwrite/);
    });
    await seen("Recording started.");
    await seen("Reported · trial");
    await seen("1 of 1,024 requests kept");
    await seen("Last written");
    assert.ok(!await exact.isChecked());
    await exact.check();
    await seen("Name already in use");
    assert.ok(await button("Start · WRITES").isDisabled());
    await button("Stop recording · STOP").click();
    await seen("Recording stopped.");
    await button("Refresh list").click();
    await button("Refresh local history").click();
    await name.fill("again");
    await button("Start · WRITES").click();
    await confirm.waitFor();
    await press("Control+Shift+F12");
    await dialog.waitFor({state: "detached"});
    await page.locator("#receipts").waitFor();
    assert.equal(invokes.filter(e => e.id === "sensing.start" && e.decision).length, 1);
    assert.equal(invokes.filter(e => e.id === "sensing.stop").length, 1);
    await page.reload();
    await seen("Profile · Studio");
    for (const [width, height] of [[1024, 768], [640, 400]]) {
        await page.setViewportSize({width, height});
        await page.emulateMedia(width === 640 ? {forcedColors: "active", reducedMotion: "reduce"} :
            {colorScheme: "light"});
        for (const item of await root.getByRole("tab").all()) {
            await item.click();
            await bounds(page);
        }
        assert.ok(await page.locator("#stop-all").isVisible());
    }

    await tell("live");
    await page.reload();
    await seen("RuView · Live");
    const late = view.hold(e => e.id === "sensing.reading");
    const lists = invokes.filter(e => e.id === "sensing.list").length;
    await page.evaluate(() => advance(2000));
    await late.arrived;
    const count = () => invokes.filter(e => e.id === "sensing.reading").length;
    const before = count();
    await page.evaluate(() => advance(11000));
    await seen("RuView · Stale");
    assert.equal(await root.getByText("RuView · Live").count(), 0);
    assert.equal(count(), before);
    assert.equal(invokes.filter(e => e.id === "sensing.list").length, lists);
    await tab("Server").click();
    await role("combobox", "Saved RuView profiles").selectOption("Office");
    await review("Use profile");
    await seen("Profile · Office");
    await tell("simulation");
    late.release();
    await seen("RuView · Simulation");
    assert.ok(count() > before);
    await tell("live");
    await tell("viewer");
    await page.reload();
    await seen("RuView · Live");
    await tab("Server").click();
    assert.equal(await url.count(), 0);
    await tab("Recordings").click();
    assert.equal(await root.getByRole("heading", {name: "Local recording requests"}).count(), 0);
    assert.ok(await button("Start · WRITES").isDisabled());
    assert.ok(await button("Stop recording · STOP").isDisabled());
    const end = count();
    await page.evaluate(() => { window.workspace.destroy(); advance(20000); });
    assert.equal(await root.count(), 0);
    assert.equal(count(), end);
    assert.deepEqual(errors, []);
});

async function recorder(t, selectNode = false) {
    const view = await open(t, {path, server: "tests.workspace.test_sensingpage", init: clock});
    const {page} = view;
    await view.tell("configure");
    await page.reload();
    const root = page.locator(".ws-page").getByRole("region", {name: "Sensing", exact: true});
    await root.getByText("RuView · Simulation").waitFor();
    if (selectNode) {
        await root.getByRole("tab", {name: "Calibration"}).click();
        await root.getByRole("combobox", {name: "Calibration node"}).selectOption("0");
    }
    await root.getByRole("tab", {name: "Recordings"}).click();
    await root.getByText("0 of 1,024 requests kept").waitFor();
    await root.getByRole("textbox", {name: "Name for a new recording"}).fill("walk");
    const start = root.getByRole("button", {name: "Start · WRITES", exact: true});
    const confirm = page.getByRole("dialog").getByRole("button", {name: "Confirm"});
    return {...view, root, start, confirm};
}

test("toolbar Start reviews the recording even with a calibration node selected", async t => {
    const {page, confirm, invokes} = await recorder(t, true);
    const toolbar = page.getByRole("toolbar", {name: "Document and devices"});
    await toolbar.getByRole("button", {name: "Start", exact: true}).click();
    await confirm.waitFor();
    assert.equal(invokes.findLast(e => e.id === "sensing.start" || e.id === "sensing.begin")?.id,
        "sensing.start");
    assert.match(await page.getByRole("dialog").innerText(), /Start recording walk/);
    await page.keyboard.press("Escape");
});

test("Run menu stops the recording on the selected server", async t => {
    const {page, start, confirm, root, invokes} = await recorder(t);
    await start.click();
    await confirm.click();
    await root.getByText("Recording started.").waitFor();
    await page.keyboard.press("F10");
    for (const name of ["Run", "Scan", "Sensing"]) {
        await page.getByRole("menuitem", {name, exact: true}).press("Enter");
    }
    const menuStop = page.getByRole("menuitem", {name: /^Stop recording/});
    assert.ok(await menuStop.isEnabled());
    const sent = page.waitForResponse(response => response.url().endsWith("/api/work/invoke") &&
        response.request().postDataJSON().id === "sensing.stop");
    await menuStop.press("Enter");
    await sent;
    const stop = invokes.find(e => e.id === "sensing.stop");
    assert.equal(stop.request.selection, invokes.find(e => e.id === "sensing.start").request.selection);
    assert.equal(stop.reply.result.outcome, "stopped");
});

for (const event of ["Stop", "a document update"]) {
    test("the Start reply after " + event + " shows its outcome and refreshes both lists", async t => {
        const {page, start, confirm, root, hold} = await recorder(t);
        const late = hold(e => e.id === "sensing.start" && e.decision);
        await start.click();
        await confirm.click();
        await late.arrived;
        if (event === "Stop") {
            await root.getByRole("button", {name: "Stop recording · STOP"}).click();
            await root.getByText("Recording stopped.").waitFor();
        } else {
            assert.ok(await page.evaluate(() => {
                const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
                return window.workspace.update({documentId: boot.documentId, revision: boot.revision + 1});
            }));
        }
        await root.getByText("1 of 1,024 requests kept").waitFor();
        const refreshes = ["sensing.list", "sensing.history"].map(id => page.waitForRequest(request =>
            request.url().endsWith("/api/work/invoke") && request.postDataJSON().id === id));
        late.release();
        await Promise.all(refreshes);
        await root.getByRole("button", {name: "Start · WRITES", disabled: false}).waitFor();
        assert.ok(await root.getByText("Recording started.").isVisible());
        if (event === "Stop") {
            assert.ok(await root.getByText("Recording stopped.").isVisible());
            await root.getByText("No current name known. Check the server before starting again.").waitFor();
        } else {
            await root.getByText(/Last reported · walk_/).waitFor();
        }
        await root.getByText("Last written").waitFor();
    });
}
