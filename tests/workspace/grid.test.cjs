'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const path = require('node:path');
const kit = path.resolve(__dirname, '../../src/ui/web/workspace/kit');
const { createGrid } = require(path.join(kit, 'grid.js'));
const contract = require(path.join(kit, 'grid.json'));

function fixture() {
    const requests = [];
    const events = [];
    const fields = [
        ['id', 'Record', 'integer'],
        ['station', 'Station', 'string'],
        ['group', 'Group', 'string'],
        ['duration', 'Duration', 'number', 'ms'],
        ['complete', 'Complete', 'boolean'],
        ['note', 'Note', 'string']
    ].map(([id, label, type, unit = null]) =>
        ({ id, label, type, unit, nullable: id === 'note', cardinality: 'one' }));
    function post(url, request) {
        requests.push({ url, ...request });
        const { cursor, limit, revision, expression, sort } = request;
        const total = 1000000 + revision - 1;
        const matched = expression === 'id > 0' ? total - 1 : total;
        const start = Number(cursor);
        const page = Array.from({ length: Math.min(limit, matched - start) }, (_, offset) => {
            const index = start + offset;
            const id = sort[0]?.direction === 'desc' ? total - index - 1 : total - matched + index;
            return {
                id, station: 'Bench ' + (id % 12 + 1),
                group: ['North', 'East', 'West', 'South'][id % 4],
                duration: id % 397, complete: id % 5 !== 0,
                note: id === 0 ? '=1,"two"\nthree' : id % 7 ? 'Sample ' + id : null
            };
        });
        return { revision, valid: true, matched, total, page,
            nextCursor: start + page.length < matched ? String(start + page.length) : null };
    }
    return { documentId: 'samples', revision: 1, table: 'measurements', schemaVersion: 1,
        rowKey: 'id', fields, post, requests, events, emit: event => events.push(event) };
}

test('bounded seeks and a range across pages use the current cursor and revision', async () => {
    const source = fixture();
    const grid = createGrid(source);
    await grid.load();
    const first = source.requests[0];
    assert.equal(first.url, '/api/work/query');
    assert.equal(first.table, source.table);
    assert.equal(first.schemaVersion, 1);
    assert.equal(first.expression, '');
    assert.ok(first.limit <= contract.limit);
    grid.select(0);
    await grid.load({ start: first.limit });
    assert.equal(source.requests.at(-1).cursor, String(first.limit));
    await grid.select(first.limit + 2, { range: true });
    assert.equal(grid.state().keys.length, first.limit + 3);
    await grid.load({ start: 999999 });
    assert.equal(grid.state().page[0].id, 999999);
    assert.equal(grid.state().matched, 1000000);
    assert.ok(source.requests.length < 8);
    assert.ok(source.requests.every(r => r.limit <= contract.limit));
});

test('sorted inserts retain identity, filtered selection blocks actions until visible', async () => {
    const source = fixture();
    const grid = createGrid(source);
    await grid.load();
    grid.select(0);
    await grid.load({ expression: 'id > 0' });
    assert.deepEqual(grid.state().keys, [0]);
    assert.equal(grid.state().hidden, 1);
    assert.equal(grid.copy(), false);
    assert.equal(grid.export(), false);
    assert.ok(!source.events.some(e => ['copy', 'export'].includes(e.type)));
    await grid.load({ expression: '' });
    assert.equal(grid.state().hidden, 0);
    await grid.sort('id');
    await grid.sort('id');
    grid.select(0);
    await grid.load({ revision: 2 });
    assert.equal(grid.state().page[1].id, 999999);
    assert.deepEqual(grid.state().keys, [999999]);
    grid.copy();
    assert.match(source.events.at(-1).text, /^999999\t/);
    assert.equal(source.events.at(-1).revision, 2);
    assert.ok(source.events.every(e => e.documentId === source.documentId));
    assert.equal(source.events.filter(e => e.type === 'sort').length, 2);
});

test('output uses visible columns in display order and quotes data safely', async () => {
    const source = fixture();
    const grid = createGrid(source);
    await grid.load();
    grid.select(0);
    grid.column('group', 'hide');
    grid.column('duration', 'pin');
    grid.column('complete', 'left');
    grid.copy();
    assert.equal(source.events.at(-1).text, "0\t0\tfalse\tBench 1\t'=1,\"two\" three");
    grid.export();
    assert.equal(source.events.at(-1).text,
        'Duration (ms),Record,Complete,Station,Note\r\n0,0,false,Bench 1,"\'=1,""two""\nthree"');
    assert.equal(source.events.at(-1).type, 'export');
    grid.column('group', 'show');
    grid.column('duration', 'unpin');
    grid.column('id', 'reset');
    assert.deepEqual(grid.state().columns.map(c => c.id), source.fields.map(f => f.id));
});

test('out-of-order replies, invalid expressions and malformed pages cannot replace good rows', async () => {
    const source = fixture();
    const pending = [];
    const grid = createGrid({ ...source, post: (...args) =>
        new Promise(resolve => pending.push(extra => resolve({ ...source.post(...args), ...extra }))) });
    const slow = grid.load();
    const current = grid.load({ start: 5 });
    pending[1]();
    await current;
    pending[0]();
    await slow;
    assert.equal(grid.state().page[0].id, 5);
    grid.select(5);
    const invalid = grid.load({ expression: 'id ==' });
    assert.equal(grid.copy(), false);
    pending[2]({ valid: false, diagnostic: { start: 3, end: 5 } });
    await invalid;
    assert.equal(grid.state().status, 'invalid');
    assert.equal(grid.state().expression, '');
    assert.equal(grid.state().page[0].id, 5);
    const stale = grid.load({ revision: 3 });
    pending[3]({ revision: 2 });
    await stale;
    assert.equal(grid.state().status, 'stale');
    assert.equal(grid.export(), false);
    const duplicate = grid.load();
    pending[4]({ page: [{ id: 0 }, { id: 0 }] });
    await duplicate;
    assert.equal(grid.state().status, 'failed');
    assert.equal(grid.state().page[0].id, 5);
});

test('empty and unavailable sources report distinct states and suspend output', async () => {
    for (const status of ['noDevice', 'noRows', 'noMatches', 'unavailable', 'denied', 'failed']) {
        const source = fixture();
        const grid = createGrid({ ...source, post: (url, request) => {
            if (request.revision === 1) return source.post(url, request);
            if (status === 'failed') throw new Error('offline');
            if (status === 'noMatches' || status === 'noRows') {
                return { revision: 2, valid: true, matched: 0, total: status === 'noRows' ? 0 : 1,
                    page: [], nextCursor: null };
            }
            return { status };
        } });
        await grid.load();
        grid.select(1);
        await grid.load({ revision: 2 });
        assert.equal(grid.state().status, status);
        assert.equal(grid.copy(), false);
        assert.equal(grid.export(), false);
        if (status === 'denied') assert.deepEqual(grid.state().page, []);
    }
});

if (process.env.GRID_PROOF) test('headless grid navigation, scrolling and layout', async t => {
    const { chromium } = require('playwright-core');
    const browser = await chromium.launch({ channel: 'chrome', headless: true });
    t.after(() => browser.close());
    const page = await browser.newPage({ viewport: { width: 1024, height: 768 }, offline: true });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.setContent('<!doctype html><style>html,body,main {margin:0;height:100%}</style><main></main>');
    await page.addStyleTag({ path: path.join(kit, 'grid.css') });
    await page.addScriptTag({ path: path.join(kit, 'grid.js') });
    await page.addScriptTag({ content: 'window.source = (' + fixture.toString() + ')()' });
    await page.evaluate(async () => {
        const original = source.post;
        source.post = (...args) => {
            if (!window.delay) return original(...args);
            window.delay = false;
            return new Promise(resolve => { window.resume = () => resolve(original(...args)); });
        };
        window.grid = CCGrid.mount(document.querySelector('main'), window.source);
        await grid.ready;
    });
    const viewport = page.getByRole('grid');
    const active = () => page.evaluate(() => document.activeElement.textContent);
    const press = key => page.keyboard.press(key);
    const button = name => page.getByRole('button', { name, exact: true });
    const rows = page.locator('[role=row][aria-selected]');
    const checkBounds = async () => {
        assert.ok(await rows.count() <= contract.limit);
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
            document.documentElement.scrollHeight <= innerHeight), true);
    };
    assert.equal(await viewport.getAttribute('aria-rowcount'), '1000001');
    await press('Tab');
    assert.equal(await active(), 'Columns');
    await button('Columns').click();
    await button('Pin').click();
    await button('Wider').click();
    await button('Narrower').click();
    await button('Unpin').click();
    await button('Move right').click();
    await button('Move left').click();
    await button('Hide').click();
    await button('Show').click();
    await button('Reset').click();
    await button('Columns').click();
    await page.getByRole('gridcell', { name: '0', exact: true }).first().click();
    await press('ArrowDown');
    await press('Shift+ArrowDown');
    await press('Shift+ArrowDown');
    assert.equal(await page.locator('[aria-selected=true]').count(), 3);
    await press('ArrowRight');
    assert.equal(await active(), 'Bench 4');
    await press('ArrowLeft');
    await press('Control+c');
    await button('Export').click();
    assert.deepEqual(await page.evaluate(() => source.events
        .filter(e => ['copy', 'export'].includes(e.type)).map(e => e.type)), ['copy', 'export']);
    await page.getByRole('gridcell', { name: '3', exact: true }).first().click();
    await press('PageDown');
    assert.ok(Number(await active()) > 3);
    await press('PageUp');
    assert.equal(await active(), '3');
    await press('End');
    assert.equal(await active(), '999999');
    await press('Home');
    assert.equal(await active(), '0');
    await press('Space');
    await press('Control+g');
    const go = page.getByRole('spinbutton', { name: 'Row' });
    assert.equal(await go.evaluate(el => el === document.activeElement), true);
    await press('Escape');
    assert.equal(await active(), '0');
    await press('Control+g');
    await go.fill('500001');
    await press('Enter');
    assert.equal(await active(), '500000');
    await checkBounds();
    await viewport.evaluate(el => { el.scrollTop = el.scrollHeight; });
    await rows.last().getByText('999999', { exact: true }).waitFor();
    await checkBounds();
    await viewport.evaluate(el => { el.scrollTop = 0; });
    await rows.first().getByText('0', { exact: true }).first().waitFor();
    await page.evaluate(async () => {
        window.delay = true;
        const el = document.querySelector('[role=grid]');
        const scrolled = () => new Promise(resolve => el.addEventListener('scroll', resolve, { once: true }));
        el.scrollTop = el.scrollHeight / 2;
        await scrolled();
        el.scrollTop = el.scrollHeight;
        await scrolled();
        window.resume();
    });
    await rows.last().getByText('999999', { exact: true }).waitFor();
    await viewport.evaluate(el => { el.scrollTop = 0; });
    await rows.first().getByText('0', { exact: true }).first().waitFor();
    await button('Record').click();
    await button('Record').click();
    await rows.first().getByRole('gridcell').first().click();
    await page.evaluate(() => grid.load({ revision: 2 }));
    assert.equal(await page.locator('[aria-selected=true]').getAttribute('aria-rowindex'), '3');
    await page.evaluate(() => grid.load({ expression: 'id > 0', sort: [] }));
    assert.ok(await button('Copy').isDisabled());
    assert.ok(await button('Export').isDisabled());
    await page.evaluate(() => grid.load({ expression: '' }));
    await rows.nth(5).getByRole('gridcell').first().click();
    await button('Filter by this value').click();
    await button('Add to filter').click();
    assert.deepEqual(await page.evaluate(() => source.events
        .filter(e => e.type === 'filterByValue' || e.type === 'addToFilter').map(e => e.expression)),
        ['id == 5', 'id == 5']);
    await button('Columns').click();
    await button('Pin').click();
    await button('Columns').click();
    await page.setViewportSize({ width: 360, height: 640 });
    await page.evaluate(() => { document.body.dataset.theme = 'light'; });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await viewport.evaluate(el => { el.scrollLeft = el.scrollWidth; });
    assert.equal(await rows.first().getByRole('gridcell').first()
        .evaluate(el => el.getBoundingClientRect().left), 0);
    await checkBounds();
    await page.emulateMedia({ forcedColors: 'active' });
    await page.evaluate(() => {
        document.body.style.zoom = 2;
        document.querySelector('.cc-grid').dataset.density = 'touch';
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    await viewport.evaluate(el => { el.scrollTop = el.scrollHeight; });
    await rows.last().getByText('1000000', { exact: true }).waitFor();
    await checkBounds();
    await page.emulateMedia({ forcedColors: 'none' });
    await page.evaluate(() => {
        document.body.style.zoom = 1;
        document.body.dataset.theme = 'dark';
        document.querySelector('.cc-grid').dataset.density = 'default';
    });
    await page.setViewportSize({ width: 1024, height: 768 });
    await button('Record').click();
    await rows.nth(6).getByRole('gridcell').nth(1).click();
    await press('Shift+ArrowDown');
    await press('Shift+ArrowDown');
    await checkBounds();
    assert.ok(await rows.count() >= 16);
    assert.deepEqual(errors, []);
    await page.screenshot({ path: process.env.GRID_PROOF });
    await page.evaluate(() => grid.destroy());
    assert.equal(await viewport.count(), 0);
});
