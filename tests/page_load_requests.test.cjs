/* Opening the workspace must not start host work nobody asked for. These reads wait for the user:
 *   /api/crack-tools  starts tool probes and a PowerShell query for Defender,
 *   /api/rayhunter    connects to 192.168.1.1:8080 and starts PowerShell,
 *   /api/os/drives    starts a PowerShell disk listing.
 * Drives the real reform.js blocks through _reform_load_harness.js.
 */
const test = require("node:test"), assert = require("node:assert/strict");
const { start } = require("./_reform_load_harness.js");

const CRACK = "/api/crack-tools", ORBIC = "/api/rayhunter", DRIVES = "/api/os/drives";

test("loading the script requests none of the host-probing reads", () => {
  const page = start();
  for (const url of [CRACK, ORBIC, DRIVES]) assert.equal(page.count(url), 0, url + " was requested at load");
  assert.deepEqual(page.requests, ["/api/os/images"]);
});

test("crack tools are detected when the CRACK view is first shown, once", () => {
  const page = start();
  const view = page.el("view-crack");
  assert.equal(page.count(CRACK), 0);
  view.classList.add("on");
  assert.equal(page.count(CRACK), 1);
  view.classList.remove("on");
  view.classList.add("on");
  assert.equal(page.count(CRACK), 1, "coming back to the view does not probe again");
  page.el("crack-recheck").fire("click");
  assert.equal(page.count(CRACK), 2, "Re-check is the explicit refresh");
});

test("a page opened directly on the CRACK view detects at once", () => {
  const page = start({ shown: ["view-crack"] });    // a deep link, as Pop out uses
  assert.equal(page.count(CRACK), 1);
  assert.equal(page.count(ORBIC), 0);
  assert.equal(page.count(DRIVES), 0);
});

test("the Orbic card reads its status when the user opens it or asks for a check", () => {
  const page = start();
  const card = page.el("orbic-card");
  card.open = false;
  card.fire("click", "summary");                    // the click that opens the card
  assert.equal(page.count(ORBIC), 1);
  card.open = true;
  card.fire("click", "summary");                    // the click that closes it
  assert.equal(page.count(ORBIC), 1);
  card.fire("click", '[data-orbic="refresh"]');
  assert.equal(page.count(ORBIC), 2);
});

test("an Orbic card restored open at load waits for the user", () => {
  const page = start();
  page.el("orbic-card").open = true;                // what the saved collapse state does at load
  assert.equal(page.count(ORBIC), 0);
});

test("removable drives are scanned when Software OS is first shown, and on Rescan", () => {
  const page = start();
  const panel = page.el("subpanel-device-sw");
  assert.equal(page.count(DRIVES), 0);
  panel.classList.add("on");
  assert.equal(page.count(DRIVES), 1);
  panel.classList.remove("on");
  panel.classList.add("on");
  assert.equal(page.count(DRIVES), 1);
  page.el("os-rescan").fire("click");
  assert.equal(page.count(DRIVES), 2);
});
