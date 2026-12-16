"use strict";

// Requires Chrome and an external installation of playwright-core.
// node tests/workspace/headless.cjs [output.png]
const assert = require("node:assert/strict");
const { writeFile } = require("node:fs/promises");
const { createHarness, contrast } = require("./harness.cjs");
const inventory = require("./fixtures.cjs");

async function withOfflinePage(browser, options, { html, fixtures, mount }, exercise) {
  const context = await browser.newContext({ ...options, offline: true, serviceWorkers: "block" });
  try {
    const errors = [];
    await context.route("**/*", route => {
      errors.push("Unexpected network request");
      return route.abort();
    });
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    page.on("pageerror", error => errors.push(error.message));
    page.on("console", message => {
      if (message.type() === "error") errors.push(message.text());
    });
    // Standalone specimens inline their own styles and scripts in the raw shell.
    // Keep those replacements, but omit the server bootstrap and its template tags.
    if (html.includes("{% if boot %}")) {
      html = html.replace(/<head>[^]*?<\/head>/, head => head
        .replace(/<script id="workspace-config"[^]*?<\/script>/, "")
        .replace(/<link [^>]*href="[^"]*{{[^>]+>|<script defer [^>]*src="[^"]*{{[^>]+><\/script>/g, "")
        .replace(/{%[^%]*%}/g, ""));
    }
    await page.setContent(html);
    const harness = await page.evaluateHandle(createHarness, fixtures);
    await page.evaluate(mount, harness);
    const result = await exercise(page, harness);
    assert.deepEqual(errors, []);
    return result;
  } finally {
    await context.close();
  }
}

async function press(page, key, expectedId, { closesDialog = false } = {}) {
  await page.keyboard.press(key);
  if (closesDialog) {
    await page.evaluate(async () => {
      const dialog = document.querySelector("dialog[open]");
      if (!dialog) return;
      await new Promise((resolve, reject) => {
        const timeout = setTimeout(() => reject(new Error("Dialog stayed open")), 5000);
        dialog.addEventListener("close", () => {
          clearTimeout(timeout);
          resolve();
        }, { once: true });
      });
    });
  }
  const focus = await page.evaluate(() => {
    const element = document.activeElement;
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return {
      id: element.id,
      visible: element.matches(":focus-visible") && style.outlineStyle !== "none" &&
        parseFloat(style.outlineWidth) >= 2 && rect.width > 0 && rect.height > 0 &&
        rect.top >= 0 && rect.left >= 0 && rect.bottom <= innerHeight && rect.right <= innerWidth &&
        element.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2)),
    };
  });
  assert.deepEqual(focus, { id: expectedId, visible: true }, key + " should focus " + expectedId);
}

async function checkLayout(page) {
  const pairs = await page.evaluate(() => {
    const pairs = [];
    const root = document.querySelector("dialog[open]") || document.body;
    const rgb = color => color.match(/\d+/g).slice(0, 3).map(Number);
    function background(element) {
      const color = getComputedStyle(element).backgroundColor;
      return color === "rgba(0, 0, 0, 0)" ? background(element.parentElement) : rgb(color);
    }
    if (document.documentElement.scrollWidth > innerWidth) throw new Error("Horizontal page overflow");
    for (const element of root.querySelectorAll("*")) {
      if (!element.getClientRects().length) continue;
      const style = getComputedStyle(element);
      const label = element.id || element.tagName;
      if (element.scrollWidth > element.clientWidth || element.scrollHeight > element.clientHeight) {
        throw new Error("Content overflow in " + label);
      }
      if (Array.from(element.childNodes).some(n => n.nodeType === Node.TEXT_NODE && n.data.trim())) {
        pairs.push([label, rgb(style.color), background(element), 4.5]);
      }
      if (element.matches("button")) {
        const surface = background(element.parentElement);
        pairs.push([label + " edge", rgb(style.borderTopColor), surface, 3]);
        if (element.matches(":focus-visible")) {
          pairs.push([label + " outline", rgb(style.outlineColor), surface, 3]);
        }
      }
      if (matchMedia("(prefers-reduced-motion: reduce)").matches &&
          (style.animationName !== "none" || style.transitionDuration !== "0s")) {
        throw new Error("Unexpected motion on " + label);
      }
    }
    return pairs;
  });
  assert.ok(pairs.length, "no visible text or controls");
  for (const [label, foreground, background, minimum] of pairs) {
    const ratio = contrast(foreground, background);
    assert.ok(ratio >= minimum, label + " contrast " + ratio + " below " + minimum);
  }
}

async function screenshot(page) {
  const png = await page.screenshot({ type: "png" });
  const sample = await page.evaluate(async base64 => {
    const bytes = Uint8Array.from(atob(base64), c => c.charCodeAt(0));
    const image = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
    const ctx = new OffscreenCanvas(image.width, image.height).getContext("2d");
    ctx.drawImage(image, 0, 0);
    const button = document.activeElement;
    const rect = button.getBoundingClientRect();
    const style = getComputedStyle(button);
    const scale = devicePixelRatio;
    const x = rect.left - parseFloat(style.outlineOffset) - parseFloat(style.outlineWidth) / 2;
    const y = rect.y + rect.height / 2;
    const pixel = x => Array.from(ctx.getImageData(x * scale, y * scale, 1, 1).data);
    return {
      actual: [image.width, image.height],
      expected: [innerWidth * scale, innerHeight * scale],
      ring: pixel(x), surface: pixel(x - 2),
      color: style.outlineColor.match(/\d+/g).slice(0, 3).map(Number),
    };
  }, png.toString("base64"));
  assert.deepEqual(sample.actual, sample.expected, "PNG dimensions");
  assert.deepEqual(sample.ring, [...sample.color, 255], "painted focus ring");
  assert.ok(contrast(sample.ring, sample.surface) >= 3, "painted focus contrast");
  return png;
}

async function walk(page, harness) {
  assert.equal(await page.evaluate(() => navigator.onLine), false);
  assert.equal(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight), true,
    "inventory should fit without vertical scrolling");
  await harness.evaluate(h => h.advance(1000));
  assert.equal(await page.textContent("#age"), "Snapshot age 1 s");
  assert.equal(await page.getByRole("main", { name: "Inventory" }).count(), 1);
  assert.equal(await page.getByRole("cell", { name: "Uncertain write" }).count(), 1);
  if (page.viewportSize().width >= 1024) {
    const entries = await page.getByRole("listitem").evaluateAll(items =>
      items.filter(item => item.getBoundingClientRect().bottom <= innerHeight).length);
    assert.equal(entries, 11);
  }
  await press(page, "Tab", "stop");
  await checkLayout(page);
  await press(page, "Tab", "review");
  await checkLayout(page);
  const png = await screenshot(page);
  await press(page, "Enter", "close");
  assert.equal(await page.getByRole("dialog", { name: "Uncertain write" }).count(), 1);
  await checkLayout(page);
  await press(page, "Shift+Tab", "dialog-stop");
  await checkLayout(page);
  await press(page, "Tab", "close");
  await press(page, "Escape", "review", { closesDialog: true });
  await press(page, "Space", "close");
  await press(page, "Enter", "review", { closesDialog: true });
  assert.equal(await harness.evaluate(h => h.calls.length), 1, "closing must not request a stop");
  await press(page, "Enter", "close");
  await press(page, "Tab", "dialog-stop");
  await press(page, "Space", "review", { closesDialog: true });
  assert.equal(await page.getByRole("status").textContent(), "Simulated stop requested");
  await press(page, "Shift+Tab", "stop");
  await press(page, "Enter", "stop");
  assert.deepEqual(await harness.evaluate(h => h.calls), [
    { key: "GET /fixtures/inventory", at: 0 },
    { key: "POST /fixtures/stop", at: 1000 },
    { key: "POST /fixtures/stop", at: 1000 },
  ]);
  return png;
}

async function run(output) {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({
    channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"],
  });
  try {
    const viewport = { width: 1024, height: 768 };
    const modes = {
      dark: { viewport, colorScheme: "dark" },
      light: { viewport, colorScheme: "light" },
      forced: { viewport, forcedColors: "active", reducedMotion: "reduce" },
      // Browser zoom halves the CSS viewport and doubles the pixels per CSS unit.
      zoom: { viewport: { width: viewport.width / 2, height: viewport.height / 2 },
        deviceScaleFactor: 2, colorScheme: "dark", reducedMotion: "reduce" },
    };
    let proof;
    for (const [name, options] of Object.entries(modes)) {
      const png = await withOfflinePage(browser, options, inventory, async (page, harness) => {
        const media = await page.evaluate(() => ({
          dark: matchMedia("(prefers-color-scheme: dark)").matches,
          forced: matchMedia("(forced-colors: active)").matches,
          reduced: matchMedia("(prefers-reduced-motion: reduce)").matches,
          scale: devicePixelRatio,
        }));
        assert.equal(media.dark, options.colorScheme === "dark");
        assert.equal(media.forced, options.forcedColors === "active");
        assert.equal(media.reduced, options.reducedMotion === "reduce");
        assert.equal(media.scale, options.deviceScaleFactor || 1);
        return walk(page, harness);
      });
      if (name === "dark") proof = png;
      else assert.ok(!png.equals(proof), name + " did not change the screenshot");
      console.log(name + " passed keyboard, focus, contrast, overflow and PNG checks");
    }
    if (output) await writeFile(output, proof, { flag: "wx" });
  } finally {
    await browser.close();
  }
}

module.exports = { withOfflinePage, press, checkLayout, screenshot, run };

if (require.main === module) {
  run(process.argv[2]).catch(error => {
    console.error(error);
    process.exitCode = 1;
  });
}
