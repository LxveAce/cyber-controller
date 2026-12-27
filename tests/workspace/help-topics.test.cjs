"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const {open} = require("./panel-page.cjs");

test("Settings opens the offline Help topics and the Report a Bug form", async t => {
  const view = await open(t, {path: "/work/settings/help"});
  const {page, errors} = view;
  await page.context().setOffline(true);
  await page.reload();
  assert.equal(await page.evaluate(() => navigator.onLine), false);
  const topics = page.getByRole("navigation", {name: "Help topics"});
  const topic = name => topics.getByRole("button", {name, exact: true});
  const article = page.locator(".ws-help article");
  await topics.waitFor();
  assert.deepEqual(await topics.locator("button:disabled").allTextContents(), []);
  await article.getByText(/^# Workspace guide/).waitFor();

  for (const [name, file] of [
    ["How-to", "HOWTO.md"],
    ["Workspace guide", "WORKSPACE_GUIDE.md"],
    ["Recon guide", "RECON.md"]
  ]) {
    await topic(name).click();
    const text = article.getByRole("region", {name, exact: true});
    await text.waitFor();
    const expected = readFileSync(join(__dirname, "../../docs", file), "utf8").replaceAll("\r\n", "\n");
    assert.equal(await text.textContent(), expected);
  }
  await topic("Terms of service and use").click();
  await article.getByText(/^# Cyber Controller — Terms of Service & Terms of Use/).waitFor();

  for (const [name, row] of [
    ["Recon parity table", "Find live hosts"],
    ["Keyboard shortcuts", "Ctrl+Shift+F12"],
    ["Workspace layout", "Menu bar"]
  ]) {
    await topic(name).click();
    await article.locator("tbody tr").first().getByText(row, {exact: true}).waitFor();
  }
  await topic("User Guide").click();
  await article.getByRole("tabpanel", {name: "Layout"}).filter({hasText: /^Choose a stage/}).waitFor();
  await topic("Offline credits").click();
  await article.getByText("Cyber Controller by LxveAce for LxveLabs · MIT License.", {exact: true}).waitFor();
  await topic("About Cyber Controller").click();
  await article.getByText(/^Cyber Controller v\d/).waitFor();

  await page.locator("#menus").getByRole("menuitem", {name: "Help", exact: true}).click();
  await page.getByRole("menu").getByText("Reference", {exact: true}).click();
  await page.getByRole("menu").getByRole("menuitem", {name: /^Report a Bug/}).click();
  const report = page.locator("section:has(> h2:text-is('Report a Bug'))");
  await report.getByText("Refused. Offline. Command was not sent.", {exact: true}).waitFor();
  assert.ok(!view.invokes.some(entry => entry.id === "help.support"));
  await report.getByText(/^Nothing is sent\..*It can miss private details\./).waitFor();
  assert.deepEqual(errors, []);
});
