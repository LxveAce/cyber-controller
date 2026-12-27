"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { execFileSync } = require("node:child_process");
const { readFileSync, writeFileSync } = require("node:fs");
const path = require("node:path");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const manifest = require("../../src/ui/web/workspace/pages/operate/missions.json");
const { review, simulate, examples } = require("../../src/ui/web/workspace/pages/operate/missions.js");

const catalog = { pages: ["missions"], roles: ["operator", "viewer"], contexts: ["missions"],
  handlers: ["missions.review", "missions.simulate"], capabilities: ["fixture"] };
const snapshot = { version: manifest.version, revision: "fixture", commands: manifest.commands, disabled: {} };
const access = { role: "operator", host: "browser", capabilities: { fixture: true }, context: "missions",
  documentId: "demo", revision: 1 };
const inspect = mission => review(JSON.stringify(mission));

test("only the fixture registry permits reviews and only operators can simulate", () => {
  const registry = createRegistry(snapshot, catalog);
  assert.equal(manifest.slug, "missions");
  for (const command of registry.commands) {
    assert.deepEqual(command.dangerClass, ["READ"]);
    assert.ok(registry.reason(command.id, { ...access, capabilities: {} }));
    assert.equal(registry.reason(command.id, access), null);
  }
  const viewer = { ...access, role: "viewer" };
  assert.equal(registry.reason("missions.review", viewer), null);
  assert.ok(registry.reason("missions.simulate", viewer));
  const event = { documentId: "demo", id: "missions.simulate", revision: 1,
    registryRevision: "fixture", request: { plan: JSON.stringify(examples[0]) } };
  assert.throws(() => registry.resolve(event, viewer));
  assert.throws(() => registry.resolve({ ...event, revision: 0 }, access));
  assert.throws(() => registry.resolve({ ...event, request: { plan: 1 } }, access));
});

test("repeats retain stable step identities and skipped delays never advance time", () => {
  const mission = structuredClone(examples[0]);
  mission.repeat_count = 1;
  mission.steps[1].delay_after = 30;
  const plan = inspect(mission);
  assert.equal(plan.total_delay, 6);
  assert.deepEqual(plan.steps.map(step => step.start_offset), [0, 2, 2, 3, 3, 5, 5, 6]);
  assert.match(plan.steps[5].skip_reason, /disconnected/);
  const results = simulate(plan);
  assert.deepEqual(results.map(row => row.planned.seq), [0, 2, 3, 4, 6, 7]);
  assert.equal(results[3].planned.iteration, 1);
  for (const result of results) {
    assert.equal(result.planned, plan.steps[result.planned.seq]);
    assert.equal(result.status, "sent");
  }
  assert.throws(() => { plan.steps[0].step.command = "changed"; }, TypeError);
});

test("a refusal blocks dependent steps while failed or uncertain writes end the chain", () => {
  for (const [i, expected] of ["sent", "refused-unsafe", "failed", "not-known"].entries()) {
    const plan = inspect({ ...examples[i], repeat_count: 1 });
    const result = simulate(plan);
    assert.equal(result[1].status, expected);
    assert.equal(result[2].status, i === 0 ? "sent" : "not-run");
    assert.equal(result[3].status, i < 2 ? "sent" : "not-run");
  }
});

test("unmet conditions give reasons even if the entire plan is skipped", () => {
  const conditions = ["previous_success", "target_found", "handshake_captured"];
  const plan = inspect({ ...examples[0], steps: conditions.map(condition =>
    ({ ...examples[0].steps[0], condition })) });
  assert.equal(plan.active, 0);
  assert.ok(plan.steps.every(step => !step.will_run && step.skip_reason));
  assert.deepEqual(simulate(plan), []);
});

test("invalid drafts reject unknown data without repeating it in diagnostics", () => {
  assert.throws(() => review("{"), /JSON/);
  assert.throws(() => review(" ".repeat(16385)), /characters/);
  const base = examples[0];
  for (const change of [{ name: "" }, { steps: [] }, { steps: Array(17).fill(base.steps[0]) },
    { devices: ["Demo B"] }, { devices: ["Demo A", "Demo A"] }, { repeat_count: -1 },
    { repeat_count: 4 }, { repeat_count: 0.5 }, { extra: true }]) {
    assert.throws(() => inspect({ ...base, ...change }));
  }
  for (const change of [{ device_port: "Other" }, { command: "<private>" }, { command: "Sample clock\n" },
    { delay_after: -1 }, { delay_after: "3" }, { delay_after: null }, { delay_after: 61 },
    { condition: "constructor" }, { extra: true }]) {
    assert.throws(() => inspect({ ...base, steps: [{ ...base.steps[0], ...change }] }),
      error => /Step 1/.test(error.message) && !error.message.includes("<private>"));
  }
});

test("the installed preview catalog and synthetic engine traces agree with the page", engineCheck);
test("offline shell supports keyboard review, linked results, rejection and access changes", headless);

function engineCheck() {
  const cases = examples.map(item => ({ ...item, repeat_count: 1 }));
  const source = `
import json, sys
from src.ui.web.workspace.kit import bindings, routes
from src.ui.web.workspace.kit.registry import Access
from src.core.mission_planner import MissionContext, plan_mission
from src.core.mission_runner import MissionRunner, SendRefused
from src.core.toolkit.plan_lint import lint_plan
from src.core.toolkit.virtual_time import VirtualTime
from src.models.mission import Mission

for preview in (True, False):
    book = bindings.catalogue(routes.ROOT, preview=preview)
    snapshot = book.registry.snapshot(Access("operator", "browser", {"fixture": True}))
    ids = {cmd["id"] for cmd in snapshot["commands"] if cmd["page"] == "missions"}
    assert ids == ({"missions.review", "missions.simulate"} if preview else set())
    assert any(item["slug"] == "missions" for item in book.modules)

def fake_send(port, command):
    assert port == "Demo A"
    if command == "Closed link":
        raise SendRefused("Simulated failure")
    if command == "Lost receipt":
        raise RuntimeError("Simulated lost receipt")

runner = MissionRunner(fake_send, sleep=lambda delay: None, is_armed=lambda port: False,
    classify=lambda line: "lab-only" if line == "Restricted sample" else "")
traces = []
for draft in json.load(sys.stdin):
    assert not lint_plan(draft)
    plan = plan_mission(Mission.from_dict(draft), MissionContext(frozenset(["Demo A"])))
    timeline = VirtualTime({"plan": [(p.start_offset, p.seq) for p in plan.steps]}, clock=lambda: 0)
    rows = [[event.value, float(event.at)] for event in timeline.events]
    results = [[r.planned.seq, r.status.value] for r in runner.run(plan).results]
    traces.append([rows, results])
print(json.dumps(traces))
`;
  const output = execFileSync(process.platform === "win32" ? "py" : "python3",
    [...(process.platform === "win32" ? ["-3.12"] : []), "-c", source],
    { input: JSON.stringify(cases), encoding: "utf8", windowsHide: true });
  assert.deepEqual(JSON.parse(output), cases.map(data => {
    const plan = inspect(data);
    return [plan.steps.map(s => [s.seq, s.start_offset]), simulate(plan).map(r => [r.planned.seq, r.status])];
  }));
}

function specimen() {
  const root = path.join(__dirname, "../../src/ui/web/workspace");
  const read = file => readFileSync(path.join(root, file), "utf8");
  const page = "pages/operate/missions";
  const styles = ["kit/frame", "kit/tokens", page];
  const scripts = ["kit/routes", "kit/tokens", "kit/frame", "kit/registry", page];
  const html = read("shell.html")
    .replace("</head>", () => styles.map(file => "<style>" + read(file + ".css") + "</style>").join("") + "</head>")
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => scripts.map(file => "<script>" + read(file + ".js") + "</script>").join("") + "</body>");
  return { html, fixtures: {}, mount() {} };
}

async function headless(t) {
  const { chromium } = require("playwright-core");
  const { withOfflinePage } = require("./headless.cjs");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  let proof;
  for (const [mode, width, height] of [["dark", 1280, 800], ["light", 1024, 768],
    ["forced", 960, 720], ["zoom", 512, 384]]) {
    const options = { viewport: { width, height }, deviceScaleFactor: mode === "zoom" ? 2 : 1,
      reducedMotion: "reduce", forcedColors: mode === "forced" ? "active" : "none" };
    await withOfflinePage(browser, options, specimen(), async page => {
      await page.evaluate(async ({ mode, catalog, snapshot, routes, access }) => {
        document.body.dataset.theme = mode === "light" ? "light" : "dark";
        if (mode === "light") document.body.dataset.density = "touch";
        const router = WorkspaceRoutes.createRouter(routes, { available: ["missions"] });
        const route = router.resolve("/work/operate/missions");
        const initial = { ...access, devices: [], page: "Missions", breadcrumb: "Operate / Missions",
          session: "Offline rehearsal", connected: false, safety: null };
        WorkspaceFrame.mount(document, { initial });
        document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol(route.stage), "Operate");
        const registry = CCCommandRegistry.createRegistry(snapshot, catalog);
        window.panel = await router.mountPage(route.slug, CCMissions, document.getElementById("document"),
          { ...initial, registry, copy: text => { window.copied = text; } });
      }, { mode, catalog, snapshot, routes, access });

      async function bounds() {
        const overflow = await page.evaluate(() => [...document.querySelectorAll("html,body,main,.missions,.missions *")]
          .filter(node => node.clientWidth && node.scrollWidth > node.clientWidth && !node.matches("select"))
          .map(node => node.tagName + "." + node.className));
        assert.deepEqual(overflow, []);
      }
      const key = chord => page.keyboard.press(chord);
      const button = name => page.getByRole("button", { name, exact: true });
      const run = button("Run simulation");
      const check = button("Review plan");
      const details = page.locator(".missions").getByRole("tabpanel");
      const input = page.getByLabel("Mission JSON");
      assert.equal(await page.evaluate(() => navigator.onLine), false);
      await page.locator("#menus button").first().focus();
      await key("Tab");
      assert.ok(await page.locator("#reconnect:focus-visible").count());
      await key("Tab");
      assert.ok(await page.locator("#existing-pages:focus-visible").count());
      await key("Tab");
      assert.ok(await page.locator("#stop-all:focus-visible").count());
      await page.getByLabel("Example").selectOption({ label: "Safety refusal" });
      assert.ok(await run.isDisabled());
      await check.focus();
      await key("Enter");
      await key("Tab");
      assert.ok(await run.evaluate(node => node.matches(":focus-visible")));
      await key("F5");
      await key("Tab");
      await key("ArrowDown");
      assert.match(await details.textContent(), /Demo B is disconnected/);
      await key("ArrowDown");
      assert.match(await details.textContent(), /Simulated resultRefused/);
      assert.match(await details.textContent(), /TX · lab-only/);
      assert.equal(await page.locator('[role="tab"][aria-selected="true"]:focus-visible').count(), 1);
      await bounds();
      if (mode === "dark") proof = await page.screenshot();
      await key("End");
      assert.match(await details.textContent(), /Not run/);
      await key("Home");
      assert.match(await details.textContent(), /unconfirmed/);
      await page.getByLabel("History").selectOption({ index: 1 });
      assert.ok(await run.isDisabled());
      assert.equal(await details.count(), 0);
      await page.locator(".missions summary").first().click();
      await button("Copy").click();
      assert.equal(await input.inputValue(), await page.evaluate(() => window.copied));
      await input.fill('{"steps":[]}');
      await check.click();
      assert.equal(await input.getAttribute("aria-invalid"), "true");
      assert.match(await page.locator(".missions").textContent(), /Rejected/);
      assert.ok(await run.isDisabled());
      await bounds();
      await input.fill(JSON.stringify({ ...examples[3], name: "<img src=x>" }));
      await check.click();
      await key("Control+Enter");
      assert.equal(await page.locator(".missions img").count(), 0);
      assert.match(await page.locator(".missions").textContent(), /Simulation 2/);
      await page.getByRole("tab", { name: /Lost receipt/ }).click();
      assert.match(await details.textContent(), /Unknown/);
      assert.equal(await page.evaluate(() => panel.update({ documentId: "other", revision: 2 })), false);
      assert.equal(await page.evaluate(() => panel.update({ documentId: "demo", revision: 1 })), false);
      await page.evaluate(() => panel.update({ documentId: "demo", revision: 2, role: "viewer" }));
      await check.click();
      assert.ok(await run.isDisabled());
      assert.match(await run.getAttribute("aria-description"), /unavailable/);
      await page.evaluate(() => panel.update({ documentId: "demo", revision: 3, capabilities: {} }));
      assert.equal(await check.count(), 0);
      assert.doesNotMatch(await page.locator(".missions").textContent(), /Lost receipt/);
      await page.evaluate(() => panel.destroy());
      assert.equal(await page.locator(".missions").count(), 0);
      t.diagnostic(mode + " passed keyboard and overflow checks");
    });
  }
  if (process.env.MISSIONS_PROOF) writeFileSync(process.env.MISSIONS_PROOF, proof, { flag: "wx" });
}
