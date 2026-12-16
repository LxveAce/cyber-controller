"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const sensing = require("../../src/ui/web/workspace/pages/scan/sensing.js");
const manifest = require("../../src/ui/web/workspace/pages/scan/sensing.json");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const router = require("../../src/ui/web/workspace/kit/routes.js").createRouter(routes);
const read = file => fs.readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");

function sample() {
    const checked_at = 1700000000;
    const list = { recordings: [{ id: "trial", frames: 0, size_bytes: 120, modified_epoch: checked_at }] };
    const nodes = ["East", "West", "North", "South"].map((node_id, i) => ({
        node_id, presence: i === 3, fresh: i !== 3, occupied: false, motion: [0, 0.24, null, 0.8][i],
        confidence: [0.99, 0.78, 0, 0.92][i], tier: "CSI"
    }));
    const quality = ["fresh", "missing", "stale", "recalibrated"].map((state, i) => ({
        start_s: i * 2, end_s: i * 2 + 2, session: "Replay", source: "East", channel: "Motion",
        unit: "ratio", state, trend: [1, null, null, 2][i],
        reading: i === 1 ? null : { value: [0, null, 0.2, 0.1][i] }
    }));
    return {
        synthetic: true, checked_at, quality,
        sensing: { supported: true, nodes,
            summary: { total: 4, fresh: 3, occupied: 0, any_occupied: false },
            not_taken_dropped: 2, not_taken: [
                { port: "Replay A", words: "Node link unverified", said_at: checked_at },
                { port: "Replay B", words: "Missing node identity", said_at: checked_at - 4 }
            ] },
        ruview: { configured: true, reachable: false, latest: { state: "fresh", motion_level: "hidden" } },
        active: "Studio", profiles: [{ name: "Studio", url: "https://studio.invalid" }],
        history: { limit: 2, remaining: 2, requests: [] }, list,
        replies: {
            list, operations: [{ name: "Start", kind: "command", status: "available" },
                { name: "Stop", kind: "command", status: "unavailable" }],
            catalog: { models: [{ id: "Example", size_bytes: 0 }], profiles: [{ name: "Quiet" }] },
            begin: { acknowledged: true },
            check: { measurement: { status: "collecting", capture: "example", frame_count: 120,
                min_frames: 120, elapsed_s: 30, min_duration_s: 30 } },
            finish: { acknowledged: false }, start: {}, stop: {}
        }
    };
}

test("legacy navigation and the Scan page share one registered destination", () => {
    assert.equal(router.resolve("/work/scan/sensing").slug, manifest.slug);
    assert.equal(router.resolve("/reform#ruview").slug, manifest.slug);
    assert.throws(() => sensing.createRegistry({ ...manifest, slug: "wifi" }));
    assert.throws(() => sensing.createRegistry({ ...manifest, commands: [{...manifest.commands[0], dangerClass: []}] }));
});

test("every action requires a marked fixture, permitted role, valid host and current revision", () => {
    const registry = sensing.createRegistry(manifest);
    const access = { documentId: "preview", revision: 4, host: "browser", role: "operator",
        context: "sensing", capabilities: { fixture: true } };
    assert.equal(registry.commands.length, 13);
    for (const command of registry.commands) {
        const { id, requestSchema } = command;
        assert.equal(command.handler, id);
        assert.equal(registry.reason(id, access), null);
        assert.ok(registry.reason(id, { ...access, capabilities: {} }));
        assert.ok(registry.reason(id, { ...access, role: "guest" }));
        assert.ok(registry.reason(id, { ...access, host: "unknown" }));
        if (command.dangerClass[0] !== "READ") assert.ok(registry.reason(id, { ...access, role: "viewer" }));
        const request = Object.fromEntries(Object.entries(requestSchema).map(([key, type]) =>
            [key, { integer: 0, string: "test", boolean: true }[type]]));
        const event = { id, documentId: "preview", revision: 4, registryRevision: registry.revision, request };
        assert.equal(registry.resolve(event, access).confirmation,
            command.dangerClass.includes("WRITES") ? "required" : "none");
        assert.throws(() => registry.resolve({ ...event, revision: 3 }, access), /stale/);
        assert.throws(() => registry.resolve({ ...event, request: { ...request, extra: true } }, access), /request/);
    }
});

test("a rejected sample never becomes evidence for an empty room", () => {
    const { sensing: data } = sample();
    const noRows = sensing.room({ ...data, nodes: [] });
    assert.equal(noRows.result, "Unknown");
    assert.match(noRows.message, /rejected/);
    assert.equal(sensing.room({ ...data, supported: false }).accepted.length, 0);
    assert.equal(sensing.room(null).result, "Unknown");
    assert.equal(sensing.room({ ...data, nodes: [data.nodes[3]] }).result, "Unknown");
    assert.equal(sensing.room({ ...data, nodes: [null] }).accepted.length, 0);
});

test("zero, missing, stale, conflicting and current evidence stay distinct", () => {
    const { sensing: data } = sample();
    const report = sensing.room(data);
    assert.equal(report.result, "Unknown");
    assert.equal(report.accepted[0].motion, 0);
    assert.equal(report.accepted[2].motion, null);
    assert.equal(report.accepted[2].confidence, 0);
    assert.equal(report.accepted[3].age, "Stale");
    data.nodes.pop();
    assert.equal(sensing.room(data).result, "Unknown");
    data.summary.total = 3;
    assert.equal(sensing.room(data).result, "Clear");
    data.nodes[0].presence = true;
    assert.equal(sensing.room(data).accepted.length, 0);
    data.nodes[0].occupied = true;
    data.summary.occupied = 1;
    data.summary.any_occupied = true;
    assert.equal(sensing.room(data).result, "Occupied");
});

test("recording previews refuse reserved, oversized, duplicate and uncheckable names", () => {
    const { list, history } = sample();
    const preview = (name, exact = false) => sensing.proposal(name, exact, "abcd12", list, history);
    for (const name of ["a".repeat(58), "List", "stop", "START", ".abc", "a b"]) assert.ok(preview(name).reason);
    assert.equal(preview("a".repeat(57)).name.length, 64);
    assert.equal(preview("a".repeat(64), true).name.length, 64);
    assert.match(preview("trial", true).reason, /in use/);
    assert.equal(preview(" trial ").name, "trial_abcd12");
    assert.match(sensing.proposal("a", true, "", null, history).reason, /complete/);
    assert.match(sensing.proposal("a", true, "", list, null).reason, /history/);
    assert.match(sensing.proposal("a", true, "", list, { remaining: 0 }).reason, /full/);
});

function shell() {
    const styles = ["kit/frame", "kit/tokens", "kit/grid", "pages/scan/sensing"];
    const scripts = ["kit/frame", "kit/routes", "kit/registry", "kit/grid", "kit/query", "pages/scan/sensing"];
    const stage = routes.stages.find(s => s.id === "scan");
    const html = read("shell.html").replace(/{% if standalone %}.*?{% endif %}/, "")
        .replace("{{ frame | tojson }}", read("kit/frame.json"))
        .replace("</body>", () => styles.map(s => "<style>" + read(s + ".css") + "</style>").join("") +
            scripts.map(s => "<script>" + read(s + ".js") + "</script>").join("") +
            "<script>window.data = " + JSON.stringify({ stage, manifest, fixture: sample() }) + ";</script></body>");
    return { html, fixtures: {}, mount() {
        const { stage, manifest, fixture } = window.data;
        const page = stage.pages.find(p => p.slug === manifest.slug);
        const frame = WorkspaceFrame.mount(document, {
            initial: { documentId: "preview", revision: 1, page: page.label, session: "Offline replay",
                connected: false, devices: [], breadcrumb: stage.label + " / " + page.label }
        });
        document.querySelector(".stage").textContent = stage.label;
        window.events = [];
        fixture.post = (path, req, rows) => {
            if (path !== "/api/work/query" || req.table !== "sensing.nodes") throw Error("Unexpected query");
            const { expression, cursor, limit, revision, requestRevision, sort } = req;
            const examples = new Map([["", rows], ['node_id == "West"', [rows[1]]]]);
            if (!examples.has(expression)) return { revision, requestRevision, valid: false,
                diagnostic: { start: 0, end: 1, message: "Unknown fixture filter." } };
            const result = [...examples.get(expression)];
            if (sort.length) result.sort((a, b) => String(a[sort[0].id]).localeCompare(String(b[sort[0].id])) *
                (sort[0].direction === "asc" ? 1 : -1));
            return { revision, requestRevision, valid: true, matched: result.length, total: rows.length,
                page: result.slice(cursor, cursor + limit), nextCursor: null };
        };
        window.view = WorkspaceRoutes.mountComponent(CCSensing, document.getElementById("document"), {
            documentId: "preview", revision: 1, role: "operator", host: "browser", fixture,
            registry: CCSensing.createRegistry(manifest), stopAll: frame.requestStop, onEvent(event) {
                window.events.push(event);
                if (event.type === "status") document.getElementById("document-status").textContent =
                    "CSI · " + event.matched + "/" + event.total + " shown · " + event.selected + " selected";
            }
        });
    }};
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

if (process.env.SENSING_PROOF) test("offline shell, evidence, keyboard, review and overflow", async t => {
    const browser = await require("playwright-core").chromium.launch({ channel: "chrome", headless: true,
        args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    const desktop = { viewport: { width: 1440, height: 900 } };
    const proof = await withOfflinePage(browser, desktop, shell(), async page => {
        const root = page.locator(".sensing");
        const content = () => root.getByRole("tabpanel").innerText();
        const tab = name => root.getByRole("tab", { name, exact: true });
        const button = name => root.getByRole("button", { name, exact: true });
        const field = name => root.getByLabel(name, { exact: true });
        const press = key => page.keyboard.press(key);
        const focus = () => page.evaluate(() => document.activeElement.textContent);
        const dialog = root.getByRole("dialog");
        async function review(label) {
            await button(label + " · WRITES").click();
            assert.equal(await focus(), "Cancel");
            assert.match(await dialog.innerText(), /Synthetic fixture/);
            await press("Tab");
            assert.equal(await focus(), label);
            await press("Enter");
            await dialog.waitFor({ state: "detached" });
        }
        assert.equal(await page.evaluate(() => navigator.onLine), false);
        await root.getByRole("gridcell", { name: "East" }).waitFor();
        assert.match(await content(), /Room · Unknown/);
        assert.match(await content(), /Provider unavailable/);
        assert.match(await content(), /Node link unverified/);
        assert.match(await content(), /Older entries omitted: 2/);
        assert.match(await content(), /recalibrated/);
        await tab("Sense").focus();
        await press("ArrowRight");
        assert.equal(await focus(), "RuView");
        assert.doesNotMatch(await content(), /hidden/);
        await press("End");
        assert.equal(await focus(), "Recordings");
        assert.ok(await button("Stop recording · STOP").isDisabled());
        await press("Home");
        assert.equal(await focus(), "Sense");
        assert.ok(await tab("Sense").evaluate(el => el.matches(":focus-visible") && getComputedStyle(el).outlineStyle !== "none"));
        await bounds(page);
        assert.ok(await root.getByRole("tabpanel").locator(".sense-columns").evaluate(el =>
            el.firstElementChild.offsetTop === el.lastElementChild.offsetTop &&
            el.getBoundingClientRect().bottom <= document.querySelector("main").getBoundingClientRect().bottom));
        const png = await page.screenshot();
        await press("Tab");
        await press("Tab");
        assert.ok(await field("Filter").evaluate(el => el === document.activeElement));
        await field("Filter").fill('node_id == "West"');
        await press("Enter");
        assert.equal(await root.getByRole("gridcell", { name: "East" }).count(), 0);
        await field("Filter").fill("bad");
        await press("Enter");
        assert.match(await content(), /Invalid filter/);
        await press("Escape");
        assert.equal(await field("Filter").inputValue(), 'node_id == "West"');
        await button("Clear").click();
        await root.getByRole("gridcell", { name: "East" }).click();
        await press("ArrowDown");
        assert.equal(await focus(), "West");
        assert.ok(await page.evaluate(() => {
            const fixture = window.data.fixture;
            fixture.sensing.nodes.unshift({ ...fixture.sensing.nodes[0], node_id: "New" });
            fixture.sensing.summary.total++;
            fixture.sensing.summary.fresh++;
            return view.update({ documentId: "preview", revision: 2, fixture });
        }));
        await root.locator('[role="row"][aria-selected="true"]').filter({ hasText: "West" }).waitFor();
        assert.ok(await page.evaluate(() => {
            const fixture = window.data.fixture;
            fixture.sensing.nodes = [];
            return view.update({ documentId: "preview", revision: 3, fixture });
        }));
        assert.match(await content(), /Historical/);
        assert.match(await content(), /No accepted sample/);
        assert.equal(await page.evaluate(() => view.update({ documentId: "preview", revision: 1 })), false);
        await page.evaluate(() => {
            const fixture = window.data.fixture;
            fixture.ruview = { configured: true, reachable: true, status: { source_state: "synthetic" },
                latest: { state: "fresh", motion_level: "<b>still</b>", confidence: 0 },
                nodes: [{ node_id: 0 }], vitals: { withheld: true, heart_rate_bpm: 12345 },
                pose: { persons: [{ id: 0, keypoints: [{ name: "Wrist", x: 0 }] }] } };
            view.update({ documentId: "preview", revision: 4, fixture });
        });
        await tab("RuView").click();
        assert.match(await content(), /Simulation/);
        assert.match(await content(), /Withheld for privacy/);
        assert.doesNotMatch(await content(), /12345/);
        assert.match(await content(), /<b>still<\/b>/);
        assert.equal(await root.locator("b").count(), 0);
        await root.locator("summary").filter({ hasText: "Pose keypoints" }).click();
        assert.match(await content(), /Wrist/);
        await tab("Server").click();
        assert.ok(await field("Token, if the server wants one").isDisabled());
        await button("Use profile · WRITES").click();
        await press("Escape");
        await dialog.waitFor({ state: "detached" });
        assert.equal(await focus(), "Use profile · WRITES");
        await review("Use profile");
        await field("Profile name").fill("Archive");
        await review("Save");
        assert.match(await content(), /Saved in this preview only/);
        await button("Check server operations").click();
        assert.match(await content(), /unavailable/);
        await button("Refresh catalog").click();
        await field("Inspect catalog entry").selectOption("1");
        assert.match(await content(), /Quiet/);
        await tab("Calibration").click();
        assert.ok(await button("Start calibration · WRITES").isDisabled());
        await field("Calibration node").selectOption("0");
        await review("Start calibration");
        assert.match(await content(), /Request acknowledged/);
        assert.match(await content(), /Measured state · Unknown/);
        assert.ok(await button("Finish calibration · WRITES").isDisabled());
        await button("Check calibration").click();
        await review("Finish calibration");
        assert.match(await content(), /Request refused/);
        await tab("Recordings").click();
        const name = field("Name for a new recording");
        await name.fill("trial");
        const first = await content();
        await button("New ending").click();
        assert.notEqual(await content(), first);
        await field("Use this exact name").check();
        assert.match(await content(), /Name already in use/);
        assert.ok(await button("Start · WRITES").isDisabled());
        await name.fill("trial-2");
        await review("Start");
        assert.match(await content(), /Recording outcome unknown/);
        assert.match(await content(), /unanswered/);
        await button("Stop recording · STOP").click();
        await button("Refresh list").click();
        await button("Refresh local history").click();
        assert.match(await content(), /1 of 2 requests kept/);
        await button("Start · WRITES").click();
        await press("Control+Shift+F12");
        await dialog.waitFor({ state: "detached" });
        assert.ok(await page.locator("#receipts").isVisible());
        await button("Start · WRITES").click();
        await page.evaluate(() => view.update({ documentId: "preview", revision: 5, role: "viewer" }));
        assert.equal(await dialog.count(), 0);
        assert.ok(await button("Start · WRITES").isDisabled());
        assert.doesNotMatch(await content(), /Local recording requests/);
        await tab("Server").click();
        assert.equal(await field("RuView server address").count(), 0);
        await page.evaluate(() => view.update({ documentId: "preview", revision: 6, role: "guest" }));
        assert.match(await root.innerText(), /denied/);
        await page.evaluate(() => view.update({ documentId: "preview", revision: 7, role: "operator", fixture: {} }));
        assert.match(await root.innerText(), /Open a synthetic fixture/);
        await page.evaluate(() => view.destroy());
        assert.equal(await root.count(), 0);
        return png;
    });
    for (const options of [
        { viewport: { width: 1024, height: 768 }, colorScheme: "light" },
        { viewport: { width: 640, height: 400 }, deviceScaleFactor: 2, reducedMotion: "reduce", forcedColors: "active" }
    ]) {
        await withOfflinePage(browser, options, shell(), async page => {
            await page.evaluate(light => {
                document.body.dataset.theme = light ? "light" : "dark";
                view.update({ documentId: "preview", revision: 2, density: light ? "compact" : "touch" });
            }, options.colorScheme === "light");
            for (const tab of await page.getByRole("tab").all()) {
                await tab.click();
                await bounds(page);
            }
            assert.ok(await page.locator("#stop-all").isVisible());
        });
    }
    await withOfflinePage(browser, desktop, shell(), async page => {
        await page.evaluate(() => {
            const fixture = window.data.fixture;
            fixture.post = (_, request, rows) => {
                const { cursor, limit, revision, requestRevision } = request;
                const total = 1_000_000;
                const length = Math.min(limit, total - cursor);
                const page = Array.from({ length }, (_, i) => ({
                    ...rows[0], node_id: "Replay " + (cursor + i + 1)
                }));
                return { revision, requestRevision, valid: true, matched: total, total, page,
                    nextCursor: cursor + length < total ? cursor + length : null };
            };
            view.update({ documentId: "preview", revision: 2, fixture });
        });
        const grid = page.getByRole("grid", { name: "Accepted readings" });
        await grid.getByRole("gridcell", { name: "Replay 1", exact: true }).click();
        await page.keyboard.press("End");
        await grid.getByRole("gridcell", { name: "Replay 1000000", exact: true }).waitFor();
        assert.ok(await grid.evaluate(el => el.scrollTop > 0));
        assert.ok(await grid.getByRole("row").count() <= 129);
    });
    if (process.env.SENSING_PROOF !== "check") fs.writeFileSync(process.env.SENSING_PROOF, proof, { flag: "wx" });
});
