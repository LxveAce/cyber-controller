"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const { createRegistry, parse, format, schema } = require("../../src/ui/web/workspace/pages/scan/hosts.js");
const manifest = require("../../src/ui/web/workspace/pages/scan/hosts.json");
const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const read = file => fs.readFileSync(path.join(workspace, file), "utf8");

function fixture() {
    const hosts = ["office", "printer", "archive", "clock", "studio", "spare"].map((name, i) => ({
        id: "host-" + i, address: "192.0.2." + (10 + i), name, state: i === 5 ? "down" : "up",
        vendor: null, route: i === 0 ? ["example.test", name + ".test"] : null
    }));
    const services = [
        [0, 443, "https"], [1, 631, "ipp"], [2, 443, "https"], [2, 80, "http"],
        [3, 123, "ntp"], [4, 443, "https"]
    ].map(([i, port, service], n) => ({ id: "service-" + n, address: hosts[i].address,
        port, service, state: "open", protocol: port === 123 ? "udp" : "tcp" }));
    const sightings = [{ id: "s1", kind: "Example", name: "<img src=x>", seen: null }];
    const snapshot = { hosts, services, sightings };
    const archive = { runId: "baseline", state: "completed", hosts: [hosts[0],
        { id: "old", address: "192.0.2.90", name: "retired", state: "unknown" }],
        services: services.slice(0, 1), sightings, output: { frames: [{ channel: "stdout", text: "Example record" }] } };
    const stdout = text => ({ channel: "stdout", text });
    const frames = [stdout("Inventory recording    example.test    192.0.2.0/24\n")];
    for (const h of hosts.slice(0, 5)) {
        frames.push(stdout(h.address.padEnd(16) + h.name + ".test\n"));
        for (const s of services.filter(s => s.address === h.address)) {
            frames.push(stdout("    " + (s.port + "/" + s.protocol).padEnd(12) + s.service + "\n"));
        }
    }
    frames.push({ channel: "stderr", text: "Partial recording    5 of 6 hosts read" });
    return {
        synthetic: true, targets: ["192.0.2.0/24", "example.test"],
        scans: [archive, { ...archive, runId: "survey", profile: "Survey" }],
        inventory: { ...snapshot, state: "completed" },
        imported: { ...archive, file: "sample.xml", runId: "imported" },
        partial: { snapshot: { ...snapshot, hosts: hosts.slice(0, 5) }, frames },
        complete: { snapshot, frames: [stdout("Read all 6 hosts.")] },
        post(endpoint, request, rows) {
            if (endpoint !== "/api/work/query" || request.documentId !== "demo") throw Error("Unexpected request");
            const { cursor, limit, expression, revision, requestRevision, sort } = request;
            const pages = new Map([["", rows], ['state != "down"', rows.filter(row => row.state !== "down")],
                ['service == "https"', rows.filter(row => row.service === "https")],
                ['name == "missing"', []]]);
            for (const row of rows) {
                pages.set("address == " + row.address, rows.filter(item => item.address === row.address));
            }
            if (!pages.has(expression)) return { revision, requestRevision, valid: false,
                diagnostic: { start: 0, end: 1, message: "Unknown sample expression" } };
            const page = [...pages.get(expression)];
            if (sort.length) {
                const { id, direction } = sort[0];
                page.sort((a, b) => String(a[id]).localeCompare(String(b[id]), "en", { numeric: true })
                    * (direction === "asc" ? 1 : -1));
            }
            return { revision, requestRevision, valid: true, total: rows.length, matched: page.length,
                page: page.slice(cursor, cursor + limit), nextCursor: null };
        }
    };
}

test("the page manifest matches the Scan route and rejects unexpected metadata", () => {
    const scan = JSON.parse(read("kit/routes.json")).stages.find(stage => stage.id === "scan");
    const hosts = scan.pages.find(page => page.slug === "hosts");
    assert.equal(manifest.slug, hosts.slug);
    assert.throws(() => createRegistry({ ...manifest, slug: "targets" }), /slug/);
    assert.throws(() => createRegistry({ ...manifest, unexpected: true }), /registry/);
});

test("registry classifies every action and gates access, host, locality and revision", () => {
    const registry = createRegistry(manifest);
    const access = { role: "operator", host: "browser", context: "hosts", documentId: "demo",
        revision: 9, capabilities: { fixture: true, local: false } };
    assert.equal(registry.commands.length, 12);
    for (const item of registry.commands) {
        assert.equal(item.page, manifest.slug);
        assert.equal(item.handler, item.id);
        assert.ok(registry.reason(item.id, { ...access, capabilities: {} }));
        assert.ok(registry.reason(item.id, { ...access, role: "guest" }));
        assert.ok(registry.reason(item.id, { ...access, host: "unknown" }));
    }
    const event = { registryRevision: registry.revision, id: "hosts.delete-scan", documentId: "demo",
        revision: 9, request: { runId: "sample" } };
    assert.equal(registry.resolve(event, access).confirmation, "required");
    assert.throws(() => registry.resolve({ ...event, revision: 8 }, access), /stale/);
    assert.throws(() => registry.resolve({ ...event, request: {} }, access), /request/);
    assert.throws(() => registry.resolve(event, { ...access, role: "viewer" }), /unavailable/);
    assert.match(registry.reason("hosts.check", access), /computer/);
    assert.equal(registry.reason("hosts.check", { ...access, capabilities: { fixture: true, local: true } }), null);
});

test("fixture requests round-trip as JSON and retain all optional fields", () => {
    const text = '{"target":"example.test","profile":"Services","engine":"Fixture reader","service":"a\\"b"}';
    const input = parse(text);
    assert.equal(format(input), text);
    assert.deepEqual(Object.keys(input), Object.keys(manifest.commands[0].requestSchema));
    assert.equal(parse("{}"), null);
    assert.equal(parse("[]"), null);
    assert.throws(() => parse("invalid"));
});

test("each synthetic table declares a stable key and registered fields", () => {
    for (const tab of ["Hosts", "Services", "Sightings"]) {
        const fields = schema(tab);
        assert.equal(fields.find(f => f.id === "id").nullable, false);
        const rows = fixture().complete.snapshot[tab.toLowerCase()];
        assert.equal(new Set(rows.map(r => r.id)).size, rows.length);
        for (const field of fields) {
            assert.ok(rows.every(row => Object.hasOwn(row, field.id)));
            assert.equal(field.cardinality, "one");
        }
    }
});

function shell(role = "operator") {
    const html = read("shell.html")
        .replace(/{% if standalone %}.*?{% endif %}/, "")
        .replace("{{ frame | tojson }}", read("kit/frame.json"))
        .replace(/<link rel="stylesheet".*?>/, "")
        .replace(/<script defer .*?<\/script>/, "");
    const styles = ["kit/frame", "kit/tokens", "kit/run-bar", "kit/grid", "pages/scan/hosts"];
    const scripts = ["kit/routes", "kit/frame", "kit/registry", "kit/run-bar", "kit/grid", "kit/query", "pages/scan/hosts"];
    const content = styles.map(name => "<style>" + read(name + ".css") + "</style>").join("") +
        scripts.map(name => "<script>" + read(name + ".js") + "</script>").join("") +
        "<script>window.source = (" + fixture.toString() + ")();window.manifest = " +
        JSON.stringify(manifest) + ";window.role = " + JSON.stringify(role) +
        ";window.stages = " + JSON.stringify(JSON.parse(read("kit/routes.json")).stages) + ";</script>";
    return {
        html: html.replace("</body>", () => content + "</body>"), fixtures: {},
        mount() {
            window.events = [];
            const stage = window.stages.find(stage => stage.id === "scan");
            const page = stage.pages.find(page => page.slug === "hosts");
            const frame = WorkspaceFrame.mount(document, {
                initial: { documentId: "demo", revision: 1, page: page.label,
                    session: "Fixture session", breadcrumb: stage.label + " / " + page.label, connected: false }
            });
            document.querySelector(".stage").textContent = stage.label;
            window.view = WorkspaceRoutes.mountComponent(CCHosts, document.getElementById("document"), {
                registry: CCHosts.createRegistry(window.manifest), documentId: "demo", revision: 1,
                role: window.role, host: "browser", fixture: window.source, local: true,
                stopAll: frame.requestStop, onEvent(event) {
                    window.events.push(event);
                    if (event.type === "status" && event.run) {
                        document.getElementById("document-status").textContent = [
                            "Run " + event.run, event.shown + "/" + event.total + " hosts",
                            event.selected + " selected", "Drops unknown", event.field
                        ].join(" · ");
                    }
                },
                copy: text => { window.copied = text; }, save: output => { window.saved = output; }
            });
        }
    };
}

async function bounds(page) {
    const overflow = await page.evaluate(() => {
        const items = [document.documentElement, document.querySelector("main"),
            ...document.querySelectorAll(".hosts-page, .hosts-page :is(.hosts-layout,.hosts-results,.hosts-actions,.hosts-tabs,.hosts-nav,.rb-command,.rb-form,.rb-tools,.hosts-panel,button:not(.cg-cell button))")];
        return items.filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
            .map(el => [el.className || el.tagName, el.clientWidth, el.scrollWidth]);
    });
    assert.deepEqual(overflow, []);
}

if (process.env.HOSTS_PROOF) test("offline shell, replay, keyboard, reviews and overflow", async t => {
    const { chromium } = require("playwright-core");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
        args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    const desktop = { viewport: { width: 1440, height: 900 } };
    const proof = await withOfflinePage(browser, desktop, shell(), async page => {
        const view = page.locator(".hosts-page");
        const button = name => view.getByRole("button", { name, exact: true });
        const tab = name => view.getByRole("tab", { name, exact: true });
        const field = name => view.getByLabel(name, { exact: true });
        const press = key => page.keyboard.press(key);
        const focus = () => page.evaluate(() => document.activeElement.textContent);
        const job = () => page.evaluate(() => window.view.job);
        const select = async name => {
            await tab(name).click();
            if (["Hosts", "Services", "Sightings"].includes(name)) await view.getByRole("gridcell").first().waitFor();
        };
        assert.equal(await page.evaluate(() => navigator.onLine), false);
        assert.equal(await tab("Raw output").getAttribute("aria-selected"), "true");
        await bounds(page);
        await field("Command").fill("invalid");
        assert.equal(await button("Run").isDisabled(), true);
        await field("Target").fill("outside.test");
        assert.equal(await button("Run").isDisabled(), true);
        await field("Target").fill("192.0.2.0/24");
        await press("Enter");
        assert.equal((await job()).state, "running");
        assert.equal(await field("Command").isEditable(), false);
        assert.equal(await view.locator(".hosts-index button").count(), 9);
        assert.deepEqual(await view.locator(".hosts-index button").nth(5).locator("span").allTextContents(),
            ["443/tcp", "https", "3"]);
        assert.match(await view.locator(".hosts-actions").first().textContent(), /5 hosts · 6 service records/);
        assert.match(await view.locator(".rb-output").textContent(), /Partial recording/);
        assert.equal(await page.evaluate(() => window.view.update({
            documentId: "demo", revision: -1, state: "failed", runId: window.view.job.runId
        })), false);
        await tab("Raw output").focus();
        await press("ArrowLeft");
        await press("ArrowRight");
        assert.equal(await page.evaluate(() => {
            const focused = document.activeElement;
            const rect = focused.getBoundingClientRect();
            return focused.textContent === "Raw output" && focused.matches(":focus-visible") &&
                getComputedStyle(focused).outlineStyle !== "none" &&
                rect.left >= 0 && rect.right <= innerWidth && rect.top >= 0 && rect.bottom <= innerHeight;
        }), true);
        await bounds(page);
        const png = await page.screenshot();
        await press("ArrowRight");
        assert.equal(await focus(), "Hosts");
        await view.getByRole("gridcell").first().focus();
        await press("ArrowDown");
        assert.equal(await focus(), "192.0.2.11");
        await press("Enter");
        assert.match(await view.locator(".hosts-panel").textContent(), /Ports of 192.0.2.11.*Route to 192.0.2.11/);
        await select("Services");
        await button("Port").click();
        await view.getByRole("gridcell").first().click();
        await button("Filter by this value").click();
        assert.match(await field("Filter services").inputValue(), /^address == /);
        await field("Filter services").fill("bad");
        await press("Enter");
        assert.match(await view.locator(".cg-status").textContent(), /Invalid filter.*address == /);
        await select("Sightings");
        assert.equal(await view.locator("img").count(), 0);
        await press("Control+f");
        await field("Find in raw output").fill("printer");
        assert.equal(await button("Resume scroll").count(), 1);
        await button("Save output").click();
        assert.equal(await page.evaluate(() => window.saved.runId), (await job()).runId);
        await button("Finish replay").click();
        assert.equal((await job()).state, "completed");
        assert.match(await view.locator(".rb-output").textContent(), /Read all 6 hosts/);
        await select("Changes");
        await button("Compare").click();
        assert.match(await view.locator(".hosts-changes").textContent(), /Hosts added.*Hosts gone.*192.0.2.90/);
        await button("Delete scan · ERASES").click();
        assert.equal(await focus(), "Cancel");
        await press("Escape");
        assert.equal(await page.locator("dialog[open]").count(), 0);
        await field("History").selectOption("0");
        assert.equal(await job(), null);
        await field("Job").selectOption("impact");
        await field("Target").focus();
        await press("F5");
        assert.match(await page.getByRole("dialog").textContent(), /This scan can take a service down/);
        assert.equal(await focus(), "Cancel");
        await press("Escape");
        await field("Target").focus();
        await press("Control+Enter");
        await button("Run service impact scan · TX").click();
        assert.equal((await job()).consent.badge, "TX");
        await tab("Raw output").focus();
        await press("Shift+F5");
        assert.equal((await job()).state, "interrupted");
        await field("Scans").selectOption("survey");
        assert.equal(await field("Command").isVisible(), false);
        assert.equal(await button("Delete survey · ERASES").count(), 1);
        await button("Import Nmap XML… · WRITES").click();
        await page.getByRole("dialog").getByRole("button", { name: /Import/ }).click();
        assert.match(await view.locator(".hosts-notice").first().textContent(), /Imported/);
        await button("Inventory").click();
        await view.getByRole("gridcell").first().waitFor();
        await field("Show hosts that are down").uncheck();
        assert.equal(await view.getByRole("grid").getAttribute("aria-rowcount"), "6");
        await button("Scan").click();
        await field("Job").selectOption("intrusive");
        await field("Target").focus();
        await press("F5");
        await press("Control+Shift+F12");
        assert.equal(await page.locator("dialog[open]").count(), 0);
        assert.equal(await job(), null);
        await field("Job").selectOption("scan");
        await field("Target").press("F5");
        await page.evaluate(() => {
            const { documentId, revision, runId } = window.view.job;
            window.view.update({ documentId, revision, runId, state: "state unknown",
                frames: [{ channel: "stdout", loss: "gap", count: 4 }] });
        });
        assert.equal((await job()).state, "state unknown");
        assert.equal((await job()).losses.gap, 4);
        await page.evaluate(() => {
            const { documentId, revision, runId } = window.view.job;
            window.view.update({ documentId, revision, runId, state: "failed", exit: 1 });
        });
        assert.equal((await job()).state, "failed");
        assert.equal((await job()).rows.length, 5);
        return png;
    });
    for (const width of [1024, 512, 390]) {
        await withOfflinePage(browser, { viewport: { width, height: 768 }, deviceScaleFactor: width === 512 ? 2 : 1,
            reducedMotion: "reduce", forcedColors: width === 390 ? "active" : "none" }, shell(), async page => {
            await bounds(page);
            await page.locator(".rb-form input").first().focus();
            await page.keyboard.press("F5");
            await bounds(page);
            await page.getByRole("tab", { name: "Hosts", exact: true }).click();
            await page.getByRole("gridcell").first().waitFor();
            await bounds(page);
        });
    }
    await withOfflinePage(browser, desktop, shell("viewer"), async page => {
        assert.equal(await page.getByRole("button", { name: "Scan", exact: true }).isDisabled(), true);
        assert.equal(await page.locator(".rb-command").count(), 0);
        assert.equal(await page.getByRole("button", { name: /Delete scan/ }).isDisabled(), true);
    });
    await withOfflinePage(browser, desktop, shell("guest"), async page => {
        assert.match(await page.locator(".hosts-page [role=alert]").innerText(), /unavailable/i);
        await page.evaluate(() => window.view.destroy());
        assert.equal(await page.locator(".hosts-page").count(), 0);
    });
    if (process.env.HOSTS_PROOF !== "check") fs.writeFileSync(process.env.HOSTS_PROOF, proof, { flag: "wx" });
});
