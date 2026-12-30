'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { open } = require('./panel-page.cjs');
const { createGrid } = require('../../src/ui/web/workspace/kit/grid');
const followers = require('../../src/ui/web/workspace/pages/analyze/followers');
const path = '/work/analyze/followers';
const command = 'followers.refresh';
const config = { server: 'tests.workspace.test_followerspage', path, init: () => {
  const schedule = window.setTimeout;
  const clear = window.clearTimeout;
  const timers = new Map();
  let tick = 0;
  window.setTimeout = (fn, delay, ...args) => {
    if (delay !== 5000) return schedule(fn, delay, ...args);
    timers.set(--tick, fn);
    return tick;
  };
  window.clearTimeout = id => timers.delete(id) || clear(id);
  window.advance = () => {
    const due = [...timers.values()];
    timers.clear();
    for (const fn of due) fn();
  };
  window.timerCount = () => timers.size;
  window.visible = value => {
    Object.defineProperty(document, 'hidden', { configurable: true, value: !value });
    document.dispatchEvent(new Event('visibilitychange'));
  };
  window.change = (revision, extra = {}) => {
    const [boot] = JSON.parse(document.getElementById('workspace-config').textContent);
    return workspace.update({ documentId: boot.documentId, revision: boot.revision + revision, ...extra });
  };
  window.copied = [];
  Object.defineProperty(window, 'CCFollowers', { configurable: true, set(api) {
    Object.defineProperty(window, 'CCFollowers', { value: { ...api, mount(host, context) {
      window.appearance = context.appearance;
      return api.mount(host, context);
    } } });
  } });
  Object.defineProperty(navigator, 'clipboard', { value: { writeText: text => copied.push(text) } });
} };

test('saved choices keep zero and unique whole keys', () => {
  for (const threshold of [0, 1, 0.73]) {
    assert.equal(followers.preferences({ threshold }).threshold, threshold);
  }
  for (const threshold of [-1, 2, null, '0', NaN]) {
    assert.equal(followers.preferences({ threshold }).threshold, 0.5);
  }
  const key = 'sample"} or exists(label) or {"';
  assert.deepEqual([...followers.preferences({ ignored: [key, key, '', false, null] }).ignored], [key]);
  assert.equal(followers.preferences().ignored.size, 0);
});

test('only a complete page for the requested rank and minimum can be shown', () => {
  const request = { minPersistence: 0.5, offset: 0 };
  const row = { device: 'a', label: 'Tag', persistence: 0.5, windows: 2 };
  const read = (rows, extra) => followers.observations({ ...request, kind: 'tailSightings',
    numWindows: 4, windowSeconds: 300, devices: { rows, total: rows.length, next: null }, ...extra }, request);
  assert.equal(read([row]), 'ready');
  for (const extra of [{ offset: 128 }, { minPersistence: 0 }, { kind: 'other' }]) {
    assert.equal(read([row], extra), 'stale');
  }
  for (const flag of ['stale', 'expired']) assert.equal(read([{ ...row, [flag]: true }]), 'stale');
  for (const changes of [{ persistence: 1.1 }, { windows: -1 }, { windows: 5 }, { device: '' },
    { windows: 0.5 }, { label: null }, { label: {} }]) {
    assert.equal(read([{ ...row, ...changes }]), 'failed');
  }
  assert.equal(read([row, row]), 'failed');
  assert.equal(read([row], { devices: { rows: [row], total: 129, next: null } }), 'failed');
});

test('a late response cannot replace empty groups or restore a hidden selection', async () => {
  const rows = [{device: 'watch', label: 'Watch', persistence: 0.5, windows: 2}];
  const pending = [];
  const grid = createGrid({ documentId: "sample", revision: 1, ...followers.schema, table: 'sightings', emit() {},
    post(url, request) {
      assert.equal(url, '/api/work/query');
      assert.equal(request.table, 'sightings');
      return new Promise(resolve => pending.push((page, total) => resolve({
        revision: request.revision, requestRevision: request.requestRevision, valid: true,
        page, total, matched: page.length, nextCursor: null
      })));
    }
  });
  const load = grid.load();
  pending.shift()(rows, rows.length);
  await load;
  await grid.select(0);
  assert.equal(grid.state().actionable, true);
  const slow = grid.load();
  const recent = grid.load({ expression: 'persistence >= 1.00' });
  pending.pop()([], rows.length);
  await recent;
  pending.pop()(rows, rows.length);
  await slow;
  assert.equal(grid.state().status, 'noMatches');
  assert.equal(grid.state().actionable, false);
  const empty = grid.load({ revision: 2 });
  pending.shift()([], 0);
  await empty;
  assert.equal(grid.state().status, 'noRows');
  assert.deepEqual(grid.state().page, []);
  grid.destroy();
});

function controls(page) {
  const pane = page.locator('.followers');
  const cells = pane.getByRole('gridcell');
  const button = name => pane.getByRole('button', { name, exact: true });
  const slider = pane.getByRole('slider', { name: 'Minimum persistence' });
  const shown = n => pane.getByText(new RegExp('\\b' + n + ' visible on this page')).waitFor();
  const fits = async () => assert.deepEqual(await page.evaluate(() =>
    [...document.querySelectorAll('html, body, main, #document, .followers, .followers-line, ' +
      '.followers-table, .cc-grid, .cg-bar, .followers details, .followers summary')]
      .filter(node => node.scrollWidth > node.clientWidth)
      .map(node => node.className || node.tagName)), []);
  return { pane, cells, button, slider, shown, fits };
}

function check(view) {
  assert.deepEqual(view.errors, []);
  assert.deepEqual(view.invokes.map(i => i.id).filter(id => id !== command), []);
  for (const { request } of view.invokes) assert.deepEqual(Object.keys(request).sort(), ['minPersistence', 'offset']);
  assert.deepEqual([...new Set(view.requests.filter(p => p.startsWith('/api/') &&
    !['/api/work/invoke', '/api/work/state', '/api/work/commands', '/api/work/outcomes/seen',
      '/api/work/describe', '/api/work/routes'].includes(p)))], []);
}

test('Analyze navigation and both older links open the live page', async t => {
  const view = await open(t, { ...config, path: '/work/operate/calculator' });
  const { page } = view;
  const link = page.locator('#navigation a').filter({ hasText: 'Followers' });
  assert.equal(await link.getAttribute('href'), path);
  if (!await link.isVisible()) await page.locator('[aria-controls="stage-analyze"]').click();
  await link.click();
  await controls(page).shown(6);
  for (const alias of ['/#subtab-hunt-tail', '/reform#hunt-tail']) {
    const tab = await view.tab(alias);
    await controls(tab).shown(6);
    assert.equal(new URL(tab.url()).pathname, path);
  }
  assert.equal(view.invokes.length, 3);
  check(view);
});

test('keyboard, local filters, personal devices and display changes', async t => {
  const view = await open(t, config);
  const { page } = view;
  const { pane, button, cells, slider, shown, fits } = controls(page);
  const ignore = button('Ignore');
  const press = key => page.keyboard.press(key);
  await shown(6);
  assert.equal(view.invokes.length, 1);
  assert.equal(await cells.count(), 24);
  assert.match(await pane.innerText(), /cannot confirm a follower, identify a person or establish intent/);
  assert.match(await pane.innerText(), /takes no action against devices/);
  assert.match(await pane.innerText(), /ArgeliusLabs\/Chasing-Your-Tail-NG \(MIT\)/);
  assert.equal(await cells.nth(1).textContent(), '<b>Tag "or"</b>');
  assert.equal(await cells.nth(2).textContent(), '1.00');
  assert.equal(await cells.nth(22).textContent(), '0.50');
  assert.equal(await pane.locator('b').count(), 0);
  assert.ok(await ignore.isDisabled());
  await slider.press('ArrowRight');
  await shown(4);
  assert.equal(await pane.locator('output').textContent(), '0.51');
  await press('ArrowLeft');
  await shown(6);
  await fits();
  await cells.first().focus();
  await press('ArrowDown');
  assert.match(await pane.locator('[aria-selected=true]').innerText(), /Sample B/);
  await press('Tab');
  assert.ok(await ignore.evaluate(el => el === document.activeElement && el.matches(':focus-visible')));
  await press('Enter');
  await shown(5);
  assert.ok(await ignore.isDisabled());
  assert.equal(await pane.locator('summary').innerText(), 'Ignored personal devices (1)');
  assert.equal(view.invokes.length, 3);
  assert.ok((await view.tell('legacy')).some(row => row.device === 'Sample B'));
  const other = await view.tab(path);
  await controls(other).shown(6);
  await other.close();
  await page.reload();
  await shown(5);
  await pane.locator('summary').press('Enter');
  await press('Tab');
  assert.equal(await page.evaluate(() => document.activeElement.textContent), 'Restore Sample B');
  await press('Space');
  await shown(6);
  await cells.nth(1).click();
  await button('Filter by this value').click();
  await shown(3);
  await cells.nth(10).click();
  await button('Add to filter').click();
  await shown(1);
  assert.equal(await cells.first().textContent(), 'Sample C');
  await ignore.click();
  await shown(0);
  await button('Restore Sample C').click();
  await shown(1);
  assert.equal(await cells.first().textContent(), 'Sample C');
  assert.equal(await pane.locator('[aria-selected=true]').count(), 0);
  assert.ok(await ignore.isDisabled());
  await button('Clear filter').click();
  await shown(6);
  await button('Windows').click();
  assert.equal(await cells.first().textContent(), 'Sample E');
  await cells.first().click();
  await button('Copy').click();
  assert.match(await page.evaluate(() => copied[0]), /^Sample E\tWatch\t0.50\t2$/);
  const download = page.waitForEvent('download');
  await button('Export').click();
  assert.equal((await download).suggestedFilename(), 'followers.csv');
  await button('Columns').click();
  await button('Hide').click();
  assert.equal(await cells.count(), 18);
  await button('Reset').click();
  await button('Columns').click();
  await cells.first().focus();
  await press('End');
  assert.match(await pane.locator('[aria-selected=true]').innerText(), /Sample B/);
  await page.setViewportSize({ width: 480, height: 400 });
  await page.evaluate(() => appearance.profile({ density: 'touch', theme: 'light' }, 10));
  assert.equal(await pane.getAttribute('data-theme'), 'light');
  assert.equal(await pane.locator('.cc-grid').getAttribute('data-density'), 'touch');
  await fits();
  await page.evaluate(() => change(1));
  await shown(6);
  assert.equal(await pane.getByRole('grid').getAttribute('aria-rowcount'), '7');
  await fits();
  check(view);
});

test('a hidden first page still reaches the last rank and returns when it expires', async t => {
  const view = await open(t, config);
  const { page } = view;
  const { pane, shown, button, fits } = controls(page);
  await shown(6);
  await view.tell('many');
  await page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById('workspace-config').textContent);
    const ignored = Array.from({ length: 128 }, (_, n) => 'device-' + String(n).padStart(3, '0'));
    sessionStorage.setItem('workspace.followers', JSON.stringify({ session: boot.receiptKey, ignored }));
  });
  await page.reload();
  await shown(0);
  assert.match(await pane.innerText(), /1–128 of 129/);
  assert.match(await pane.innerText(), /hide every row/);
  assert.ok(await button('Previous').isDisabled());
  const held = view.hold(i => i.id === command);
  await button('Refresh sightings').click();
  await held.arrived;
  await button('Next').click();
  await shown(1);
  await release(page, held);
  assert.match(await pane.innerText(), /device-128/);
  assert.ok(await button('Next').isDisabled());
  await button('Previous').click();
  await shown(0);
  await button('Next').click();
  await shown(1);
  await view.tell('expire');
  await button('Refresh sightings').click();
  await pane.getByText(/1–128 of 128/).waitFor();
  assert.deepEqual(view.invokes.map(i => i.request.offset), [0, 0, 0, 128, 0, 128, 128, 0]);
  await pane.locator('summary').click();
  await button('Restore device-000').click();
  await shown(1);
  assert.ok(await button('Next').isDisabled());
  await fits();
  check(view);
});

test('choices follow the sign-in and tab, including zero, bad storage and expiry', async t => {
  const view = await open(t, config);
  const { page } = view;
  const { pane, slider, shown, cells, button } = controls(page);
  await shown(6);
  await slider.press('Home');
  await cells.first().waitFor();
  await cells.first().click();
  await button('Ignore').click();
  await shown(5);
  await page.reload();
  await shown(5);
  assert.equal(await slider.inputValue(), '0');
  await view.tell('expire');
  await button('Refresh sightings').click();
  await pane.getByText(/No sightings meet/).waitFor();
  await pane.locator('summary').click();
  await button('Restore Sample A').click();
  assert.equal(await cells.count(), 0);
  await page.evaluate(() => {
    const saved = JSON.parse(sessionStorage.getItem('workspace.followers'));
    saved.ignored = ['expired'];
    sessionStorage.setItem('workspace.followers', JSON.stringify(saved));
  });
  await view.tell('sign in');
  await page.reload();
  await shown(0);
  assert.equal(await slider.inputValue(), '0.5');
  assert.equal(await pane.locator('summary').textContent(), 'Ignored personal devices (0)');
  await page.evaluate(() => {
    sessionStorage.setItem('workspace.followers', '{');
    sessionStorage.setItem('workspace.followers.preview', '{"threshold":1}');
    sessionStorage.setItem('cc.tail', 'untouched');
  });
  await page.reload();
  await shown(0);
  assert.equal(await slider.inputValue(), '0.5');
  await page.evaluate(() => {
    Storage.prototype.setItem = () => { throw Error('Full'); };
  });
  await slider.press('End');
  await pane.getByText(/may reset on reload/).waitFor();
  assert.equal(await slider.inputValue(), '1');
  assert.equal(await page.evaluate(() => sessionStorage.getItem('cc.tail')), 'untouched');
  await page.addInitScript(() => {
    Object.defineProperty(window, 'sessionStorage', { get() { throw Error('Blocked'); } });
  });
  await page.reload();
  await pane.getByText(/Tab storage unavailable/).waitFor();
  await shown(0);
  check(view);
});

async function release(page, held) {
  const entry = await held.arrived;
  const delivered = page.waitForResponse(r =>
    r.request().headers()['x-workspace-request'] === entry.requestId);
  held.release();
  await (await delivered).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => resolve())));
}

test('a refresh that finishes in a hidden tab waits for visibility before polling again', async t => {
  const view = await open(t, config);
  const { page } = view;
  const { shown, button } = controls(page);
  await shown(6);
  await view.tell('later');
  const poll = view.hold(i => i.id === command);
  await button('Refresh sightings').click();
  await poll.arrived;
  await page.evaluate(() => visible(false));
  const before = await page.evaluate(() => timerCount());
  await release(page, poll);
  await shown(4);
  assert.equal(await page.evaluate(() => timerCount()), before);
  await view.tell('expire');
  await page.evaluate(() => visible(true));
  await shown(0);
  assert.equal(view.invokes.length, 3);
  check(view);
});

test('polling, manual and palette refresh share one page and stop on failure or close', async t => {
  const view = await open(t, config);
  const { page } = view;
  const { pane, cells, button, shown, slider } = controls(page);
  await shown(6);
  await slider.focus();
  await pane.locator('[role=status]').filter({ hasText: 'visible on this page' }).evaluate(status => {
    window.statusWrites = 0;
    new MutationObserver(records => { window.statusWrites += records.length; })
      .observe(status, { childList: true, characterData: true, subtree: true });
  });
  const poll = view.hold(i => i.id === command);
  await page.evaluate(() => advance());
  await poll.arrived;
  await page.evaluate(() => { advance(); advance(); });
  await release(page, poll);
  assert.equal(await page.evaluate(() => statusWrites), 0);
  assert.ok(await slider.evaluate(el => el === document.activeElement));
  assert.equal(view.invokes.length, 2);
  await page.evaluate(() => { visible(false); advance(); });
  await view.tell('later');
  await page.evaluate(() => visible(true));
  await shown(4);
  assert.equal(view.invokes.length, 3);
  await cells.first().click();
  await button('Ignore').click();
  await shown(3);
  await view.tell('expire');
  await page.keyboard.press('Control+k');
  const palette = page.getByRole('combobox', { name: 'Find a page or command' });
  await palette.fill(command);
  await palette.press('Enter');
  await shown(0);
  assert.equal(view.invokes.length, 4);
  assert.equal(await page.locator('#work-raw').textContent(), '');
  assert.equal(await page.locator('.cc-grid').count(), 1);
  await view.tell('many');
  await button('Refresh sightings').click();
  await shown(128);
  await cells.first().click();
  await view.tell('fail');
  await page.evaluate(() => advance());
  await pane.getByText(/Sightings unavailable/).waitFor();
  assert.equal(await cells.count(), 0);
  assert.ok(await button('Ignore').isDisabled());
  await view.tell('recover');
  await page.evaluate(() => { advance(); visible(false); visible(true); });
  await button('Retry').click();
  await shown(128);
  assert.equal(view.invokes.length, 7);
  assert.ok(await button('Ignore').isDisabled());
  const held = view.hold(i => i.id === command);
  await page.evaluate(() => advance());
  await held.arrived;
  await page.evaluate(() => workspace.destroy());
  held.release();
  await page.evaluate(() => { visible(false); visible(true); advance(); });
  assert.equal(await pane.count(), 0);
  assert.equal(view.invokes.length, 8);
  check(view);
});

test('superseded reads cannot restore rows, selections or Raw after changes or denial', async t => {
  const view = await open(t, config);
  const { page } = view;
  const { pane, cells, button, slider, shown } = controls(page);
  await shown(6);
  const hold = async () => {
    const held = view.hold(i => i.id === command);
    await button('Refresh sightings').click();
    await held.arrived;
    return held;
  };
  const first = await hold();
  await slider.press('End');
  await shown(2);
  await release(page, first);
  assert.equal(await cells.count(), 8);
  const old = await hold();
  await view.tell('later');
  await page.evaluate(() => change(1));
  await shown(0);
  await release(page, old);
  assert.equal(await cells.count(), 0);
  await slider.press('Home');
  await shown(6);
  await cells.first().click();
  await button('Ignore').click();
  await shown(5);
  await cells.first().click();
  const blocked = await hold();
  await page.evaluate(() => change(2, { role: 'guest' }));
  await pane.getByText(/Access denied/).waitFor();
  await release(page, blocked);
  assert.equal(await pane.locator('details').isVisible(), false);
  assert.doesNotMatch(await pane.textContent(), /Sample/);
  assert.equal(await cells.count(), 0);
  assert.equal(await slider.count(), 0);
  assert.equal(await page.locator('#work-raw').textContent(), '');
  check(view);
});

test('mismatched and malformed replies retire the previous selection and stop polling', async t => {
  const view = await open(t, config);
  const { page } = view;
  const { pane, cells, button, shown } = controls(page);
  await shown(6);
  await cells.first().click();
  const original = view.invokes[0].reply.result;
  for (const [result, status] of [
    [{ ...original, offset: 128 }, /Stale observations/],
    [{ ...original, devices: { ...original.devices, rows: Array(6).fill(original.devices.rows[0]) } },
      /Sightings unavailable/]
  ]) {
    await page.route('**/api/work/invoke', route => {
      const request = route.request();
      const { id, revision, documentId } = request.postDataJSON();
      return route.fulfill({ json: { id, revision, documentId, result,
        requestId: request.headers()['x-workspace-request'] } });
    }, { times: 1 });
    await button('Refresh sightings').click();
    await pane.getByText(status).waitFor();
    assert.equal(await cells.count(), 0);
    assert.equal(await page.locator('#work-raw').textContent(), '');
    await page.evaluate(() => advance());
    await button('Retry').click();
    await shown(6);
    assert.ok(await button('Ignore').isDisabled());
  }
  assert.equal(view.invokes.length, 3);
  check(view);
});
