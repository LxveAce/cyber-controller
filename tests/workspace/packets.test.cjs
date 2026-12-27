'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { withOfflinePage } = require('./headless.cjs');
const workspace = path.resolve(__dirname, '../../src/ui/web/workspace');
const base = path.join(workspace, 'pages/analyze/packets');
const packets = require(base);
const manifest = require(base + '.json');
const registrySnapshot = {
    version: manifest.version, commands: manifest.commands, revision: 'test', disabled: {}
};
const { createGrid } = require(path.join(workspace, 'kit/grid'));
const { createRegistry } = require(path.join(workspace, 'kit/registry'));

function synthetic() {
    const documentId = 'example';
    const file = 'sample.pcapng';
    const fields = [
        { id: 'frame', label: 'Frame', value: '60 bytes', start: 0, end: 60 },
        { id: 'eth', label: 'Ethernet II', start: 0, end: 14 },
        { id: 'ip', label: 'Internet Protocol Version 4', start: 14, end: 34, children: [
            { id: 'ip.src', label: 'Source', value: '192.0.2.14', start: 26, end: 30 },
            { id: 'ip.dst', label: 'Destination', value: '198.51.100.53', start: 30, end: 34 }
        ] },
        { id: 'udp', label: 'User Datagram Protocol', start: 34, end: 42, children: [
            { id: 'udp.srcport', label: 'Source port', value: 52000, start: 34, end: 36 },
            { id: 'udp.dstport', label: 'Destination port', value: 9000, start: 36, end: 38 },
            { id: 'udp.length', label: 'Length', value: '26 bytes', start: 38, end: 40 },
            { id: 'udp.checksum', label: 'Checksum', value: 'Not supplied', start: 40, end: 42 }
        ] },
        { id: 'data', label: 'Data', value: '18 bytes', start: 42, end: 60 },
        { id: 'elapsed', label: 'Elapsed time', derived: true, value: 0 }
    ];
    const bytes = [
        2, 0, 0, 0, 0, 53, 2, 0, 0, 0, 0, 14, 8, 0, 69, 0,
        0, 46, 0, 12, 0, 0, 64, 17, 0, 0, 192, 0, 2, 14, 198, 51,
        100, 53, 203, 32, 35, 40, 0, 26, 0, 0,
        ...new TextEncoder().encode('sample payload 012')
    ];
    const calls = [];
    function post(url, request) {
        if (url !== '/api/work/query') throw new Error('Unexpected query');
        calls.push(request);
        const { revision, requestRevision, expression, cursor, limit, sort } = request;
        const response = { revision, requestRevision };
        if (expression === 'ip.src ==') {
            return { ...response, valid: false,
                diagnostic: { start: 9, end: 9, message: 'Expected an address.' } };
        }
        const total = 1_000_000 + revision - 1;
        const matched = { '': total, 'ip.src == 192.0.2.14': 500000, 'frame.number == 0': 0 }[expression];
        const start = Number(cursor);
        const page = Array.from({ length: Math.min(limit, matched - start) }, (_, index) => {
            const ordinal = sort[0].direction === 'asc' ? start + index + 1 : matched - start - index;
            const number = expression ? ordinal * 2 : ordinal;
            const inbound = number % 2;
            return {
                'frame.number': number,
                'frame.time': new Date(number * 20).toISOString().slice(11, 23),
                'ip.src': inbound ? '198.51.100.53' : '192.0.2.14',
                'ip.dst': inbound ? '192.0.2.14' : '198.51.100.53',
                'frame.protocol': 'UDP', 'frame.len': 60,
                'frame.info': (inbound ? '9000 → 52000' : '52000 → 9000') + '    Len=18'
            };
        });
        return { ...response, valid: true, matched, total, page,
            nextCursor: start + limit < matched ? String(start + limit) : null };
    }
    return {
        documentId, file, revision: 1, table: 'synthetic', dropped: 7, fixture: true,
        role: 'viewer', host: 'browser', calls, post, fields,
        detail(request) {
            const data = structuredClone({ ...request, fields, bytes });
            if (request.key % 2) {
                for (const group of [data.fields[2], data.fields[3]]) {
                    const [a, b] = group.children;
                    [a.value, b.value] = [b.value, a.value];
                    const width = a.end - a.start;
                    data.bytes.splice(a.start, width * 2, ...bytes.slice(b.start, b.end),
                        ...bytes.slice(a.start, a.end));
                }
            }
            return data;
        }
    };
}

test('field spans are half-open, nested and bounded by captured evidence', () => {
    const { fields } = synthetic();
    const all = packets.flatten(fields, 60);
    assert.equal(packets.covering(all, 35, 36).id, 'udp.srcport');
    assert.equal(packets.covering(all, 35, 37).id, 'udp');
    assert.equal(packets.covering(all, 36, 37).id, 'udp.dstport');
    assert.equal(packets.covering(all, 60, 61), undefined);
    assert.equal(all.at(-1).span, null);
    const partial = packets.flatten(fields, 35);
    assert.equal(partial.find(field => field.id === 'udp.srcport').span, null);
    assert.equal(partial.find(field => field.id === 'udp.srcport').truncated, true);
});

test('the page manifest matches the approved Analyze route and its commands', () => {
    const routes = require(path.join(workspace, 'kit/routes.json'));
    const analyze = routes.stages.find(stage => stage.id === 'analyze');
    const page = analyze.pages.find(item => item.slug === path.basename(base));
    assert.equal(manifest.version, 1);
    assert.equal(manifest.slug, page.slug);
    assert.equal(manifest.page, page.slug);
    for (const command of manifest.commands) assert.equal(command.page, page.slug);
});

test('the shared registry checks host, role, document and request', () => {
    const registry = createRegistry(registrySnapshot, packets.catalog);
    const current = { ...synthetic(), context: 'packets', capabilities: {} };
    const event = { id: 'packets.apply', registryRevision: 'test', documentId: 'example',
        revision: 1, request: { expression: '' } };
    assert.deepEqual(registry.resolve(event, current).dangerClass, ['READ']);
    assert.throws(() => registry.resolve(event, { ...current, role: 'guest' }));
    assert.throws(() => registry.resolve(event, { ...current, host: 'unknown' }));
    assert.throws(() => registry.resolve({ ...event, revision: 2 }, current));
    assert.throws(() => registry.resolve({ ...event, request: {} }, current));
});

test('seek a million frames, retain selection on insert and keep last valid rows', async () => {
    const source = synthetic();
    const grid = createGrid({ ...source, ...packets.schema, emit() {} });
    await grid.load();
    await grid.load({ start: 999990 });
    await grid.select(999999);
    await grid.load({ revision: 2 });
    assert.deepEqual(grid.state().keys, [1000000]);
    assert.equal(grid.state().total, 1000001);
    assert.ok(grid.state().actionable);
    await grid.load({ expression: 'ip.src == 192.0.2.14' });
    const good = grid.state();
    assert.equal(good.hidden, 1);
    await grid.load({ expression: 'ip.src ==' });
    assert.equal(grid.state().status, 'invalid');
    assert.equal(grid.state().expression, good.expression);
    assert.equal(grid.state().page, good.page);
    assert.equal(grid.copy(), false);
    assert.ok(source.calls.every(call => call.limit <= 128));
    assert.equal(source.calls.length, 5);
});

function specimen() {
    const read = name => fs.readFileSync(path.join(workspace, name), 'utf8');
    const assets = ['kit/tokens.css', 'kit/grid.css', 'pages/analyze/packets.css'];
    const scripts = ['kit/routes.js', 'kit/registry.js', 'kit/grid.js', 'kit/query.js', 'pages/analyze/packets.js'];
    const html = read('shell.html')
        .replace(/<link[^>]*>/, '<style>' + read('kit/frame.css') + assets.map(read).join('\n') + '</style>')
        .replace('{{ frame | tojson }}', read('kit/frame.json'))
        .replace(/<script defer.*<\/script>/, '')
        .replace(/{% if standalone %}.*{% endif %}/, ' data-workspace')
        .replace('</body>', () => '<script>' + [read('kit/frame.js'), ...scripts.map(read),
            'const synthetic = ' + synthetic.toString(),
            'const registrySnapshot = ' + JSON.stringify(registrySnapshot)
        ].join(';\n') + '</script></body>');
    return {
        html, fixtures: {},
        async mount(harness) {
            const source = synthetic();
            const initial = { documentId: source.documentId, page: 'Packets', revision: 1,
                session: 'Synthetic data', breadcrumb: 'Analyze / Packets', connected: false,
                document: { file: source.file, shown: 1000000, total: 1000000, selected: 1, dropped: 7 } };
            WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
            document.querySelector('.stage').textContent = 'Analyze';
            document.querySelector('#dock').textContent = 'Log     Tasks     Alerts     Terminal';
            document.querySelector('#dock').style.height = 'var(--ws-dock-collapsed)';
            window.events = [];
            const registry = CCCommandRegistry.createRegistry(registrySnapshot, CCPackets.catalog);
            window.mountPage = (overrides, host = document.querySelector('#document')) => {
                window.view?.destroy();
                window.view = WorkspaceRoutes.mountComponent(CCPackets, host, {
                    ...source, registry, emit: event => events.push(event), ...overrides
                });
                return view.ready;
            };
            await mountPage({});
        }
    };
}

function layout() {
    const viewport = document.querySelector('.cg-viewport');
    const bounds = viewport.getBoundingClientRect();
    const rows = [...document.querySelectorAll('.cg-body .cg-row')];
    const visible = rows.filter(row => {
        const rect = row.getBoundingClientRect();
        return rect.top >= bounds.top && rect.bottom <= bounds.top + viewport.clientHeight;
    });
    const overflow = [...document.querySelectorAll('html,body,main,#document,.packets,.packet-filter,.packet-details')]
        .filter(el => el.scrollWidth > el.clientWidth).map(el => el.className || el.tagName);
    return { mounted: rows.length, complete: visible.length, overflow };
}

test('offline shell, keyboard, linked panes and layout', async t => {
    const { chromium } = require('playwright-core');
    const browser = await chromium.launch({ channel: 'chrome', headless: true,
        args: ['--disable-background-networking', '--host-resolver-rules=MAP * ~NOTFOUND'] });
    t.after(() => browser.close());
    const viewport = { width: 1440, height: 900 };
    const png = await withOfflinePage(browser, { viewport }, specimen(), async page => {
        const grid = page.getByRole('grid', { name: 'Packets' });
        const input = page.getByLabel('Display filter', { exact: true });
        const tree = page.getByRole('tree');
        const press = key => page.keyboard.press(key);
        assert.equal(await grid.getAttribute('aria-rowcount'), '1000001');
        assert.match(await page.locator('.packets').innerText(), /7 dropped/);
        await grid.getByRole('gridcell', { name: '12', exact: true }).click();
        await press('End');
        assert.equal(await grid.locator('[aria-selected=true]').getAttribute('aria-rowindex'), '1000001');
        await press('Control+g');
        await page.getByRole('spinbutton').fill('12');
        await press('Enter');
        await press('Control+c');
        await page.getByRole('button', { name: 'Export', exact: true }).last().click();
        assert.deepEqual(await page.evaluate(() => events.filter(e => e.text).map(e => e.type)),
            ['copy', 'export']);
        const udp = tree.getByText('User Datagram Protocol');
        await udp.click();
        await press('ArrowRight');
        await press('ArrowDown');
        assert.match(await tree.locator('[aria-selected=true]').innerText(), /Source port/);
        assert.equal(await page.locator('.packet-hex [aria-selected=true]').count(), 2);
        assert.equal(await page.locator('.packet-ascii .marked').count(), 2);
        assert.match(await page.locator('.packet-range').innerText(), /0x0022.*0x0023/);
        const report = await page.evaluate(layout);
        assert.deepEqual(report.overflow, []);
        assert.ok(report.complete >= 16 && report.mounted <= 128, JSON.stringify(report));
        console.log(report);
        const proof = await page.screenshot();
        assert.equal(await page.evaluate(() => events.filter(e => e.type === 'document').at(-1)
            .document.field), 'udp.srcport');
        await page.locator('.packet-hex [data-offset="36"]').click();
        assert.match(await tree.locator('[aria-selected=true]').innerText(), /Destination port/);
        await press('Shift+ArrowLeft');
        assert.match(await tree.locator('[aria-selected=true]').innerText(), /User Datagram/);
        await press('/');
        assert.ok(await input.evaluate(el => el === document.activeElement));
        await input.fill('ip.src == 192.0.2.14');
        await press('Enter');
        assert.equal(await grid.getAttribute('aria-rowcount'), '500001');
        await input.fill('ip.src ==');
        await press('Enter');
        assert.equal(await input.getAttribute('aria-invalid'), 'true');
        assert.match(await page.getByRole('alert').innerText(), /Expected an address.*192.0.2.14/);
        assert.equal(await grid.getAttribute('aria-rowcount'), '500001');
        await press('Escape');
        assert.equal(await input.inputValue(), 'ip.src == 192.0.2.14');
        await page.getByRole('button', { name: 'Clear', exact: true }).click();
        assert.equal(await grid.getAttribute('aria-rowcount'), '1000001');
        await page.getByLabel('Filter history').selectOption('ip.src == 192.0.2.14');
        assert.equal(await input.inputValue(), 'ip.src == 192.0.2.14');
        await press('Escape');
        await page.getByLabel('Insert field').selectOption('ip.src');
        assert.equal(await input.inputValue(), 'ip.src');
        await press('Escape');
        await grid.getByRole('gridcell', { name: '192.0.2.14', exact: true }).nth(1).click();
        await page.getByRole('button', { name: 'Filter by this value' }).click();
        assert.equal(await input.inputValue(), 'ip.src == 192.0.2.14');
        await page.getByRole('button', { name: 'Add to filter' }).click();
        assert.match(await input.inputValue(), /and ip.src/);
        await input.fill('frame.number == 0');
        await press('Enter');
        assert.match(await page.locator('.cg-status').innerText(), /No matches/);
        assert.equal(await tree.getByRole('treeitem').count(), 0);
        await page.evaluate(() => mountPage({ dropped: null }));
        assert.match(await page.locator('.packets').innerText(), /Unknown dropped/);
        await grid.evaluate(el => { el.scrollTop = el.scrollHeight; });
        await grid.locator('[aria-rowindex="1000001"]').waitFor();
        assert.ok((await page.evaluate(layout)).mounted <= 128);
        await page.evaluate(() => mountPage({
            detail(request) {
                const record = synthetic().detail(request);
                if (request.key !== 1) return record;
                return new Promise(resolve => { window.finishFirst = () => resolve(record); });
            }
        }));
        await grid.getByRole('gridcell', { name: '1', exact: true }).click();
        await press('ArrowDown');
        await page.evaluate(() => finishFirst());
        assert.equal(await page.locator('.packet-details h2 span').first().innerText(), 'Frame 2');
        await tree.getByText('Internet Protocol Version 4').click();
        await press('ArrowRight');
        assert.match(await tree.innerText(), /Source\s*192\.0\.2\.14/);
        await press('ArrowLeft');
        assert.doesNotMatch(await tree.innerText(), /192\.0\.2\.14/);
        await page.evaluate(() => mountPage({ keys: [2], detail: request =>
            ({ ...synthetic().detail(request), revision: 0 }) }));
        assert.match(await tree.innerText(), /Stale details/);
        assert.equal(await page.locator('.packet-hex').count(), 0);
        await t.test('a newer snapshot refreshes the selected frame and rejects late replies', async () => {
            await page.evaluate(async () => {
                const source = synthetic();
                window.queries = source.calls;
                await mountPage({ keys: [2], post: source.post, detail(request) {
                    const record = source.detail(request);
                    if (request.revision !== 1) return record;
                    record.fields[0].label = 'Obsolete frame';
                    return new Promise(resolve => { window.finishOld = () => resolve(record); });
                } });
                events.length = 0;
                const next = { documentId: source.documentId, revision: 2, file: 'new.pcapng', dropped: 0 };
                await view.update(Object.freeze(next));
                await view.update({ ...next, revision: 1, dropped: 8 });
                await view.update({ ...next, dropped: 9 });
                await view.update({ ...next, documentId: 'other', revision: 3, dropped: 10 });
                finishOld();
            });
            assert.deepEqual(await page.evaluate(() => queries.map(q => q.revision)), [1, 2]);
            assert.ok(await page.evaluate(() => events.every(event => event.revision === 2)));
            assert.equal(await grid.getAttribute('aria-rowcount'), '1000002');
            assert.match(await page.locator('.packet-evidence').innerText(), /new\.pcapng.*0 dropped/);
            assert.equal(await page.locator('.packet-details h2 span').first().innerText(), 'Frame 2');
            assert.ok(await tree.getByRole('treeitem').count() > 0);
            assert.doesNotMatch(await tree.innerText(), /Obsolete frame/);
            const latest = await page.evaluate(() => events.findLast(e => e.type === 'document'));
            assert.equal(latest.revision, 2);
            assert.equal(latest.document.dropped, 0);
            assert.equal(latest.document.total, 1000001);
            await page.evaluate(() => {
                view.destroy();
                view.update({ documentId: synthetic().documentId, revision: 3 });
            });
            assert.equal(await page.evaluate(() => queries.length), 2);
            await page.evaluate(async () => {
                await mountPage({});
                await view.update({ documentId: synthetic().documentId, revision: 2, role: 'guest' });
            });
            assert.equal(await grid.count(), 0);
            assert.match(await page.locator('.packets').innerText(), /Access denied/);
        });
        await page.evaluate(() => mountPage({
            post(url, request) {
                const reply = synthetic().post(url, request);
                if (reply.valid) return reply;
                return new Promise(resolve => { window.finishInvalid = () => resolve(reply); });
            }
        }));
        await input.fill('ip.src ==');
        await press('Enter');
        await input.fill('ip.src == 192.0.2.14');
        await page.evaluate(() => finishInvalid());
        assert.equal(await input.getAttribute('aria-invalid'), null);
        assert.equal(await page.locator('.packet-filter [role=status]').innerText(), 'Pending');
        await page.evaluate(() => mountPage({ post: () => ({ status: 'denied' }) }));
        assert.match(await page.locator('.cg-status').innerText(), /Access denied/);
        assert.equal(await grid.getByRole('gridcell').count(), 0);
        await page.evaluate(() => mountPage({ role: 'guest' }));
        assert.equal(await grid.count(), 0);
        await page.evaluate(() => mountPage({ fixture: false }));
        assert.equal(await grid.count(), 1);
        await page.evaluate(() => mountPage({ fixture: false, table: undefined }));
        assert.equal(await grid.count(), 0);
        assert.match(await page.locator('.packets').innerText(), /No capture open/);
        await page.evaluate(() => {
            const host = document.createElement('section');
            host.className = 'ws-page';
            document.querySelector('#document').append(host);
            return mountPage({ fixture: false }, host);
        });
        const wrapped = await page.evaluate(layout);
        assert.deepEqual(wrapped.overflow, []);
        assert.ok(wrapped.complete >= 16 && wrapped.mounted <= 128, JSON.stringify(wrapped));
        return proof;
    });
    for (const options of [
        { viewport, colorScheme: 'light' },
        { viewport, forcedColors: 'active', reducedMotion: 'reduce' },
        { viewport: { width: 720, height: 450 }, deviceScaleFactor: 2, reducedMotion: 'reduce' }
    ]) {
        await withOfflinePage(browser, options, specimen(), async page => {
            await page.evaluate(() => {
                document.body.dataset.theme = matchMedia('(prefers-color-scheme: light)').matches
                    ? 'light' : 'dark';
            });
            await page.locator('.cg-body [role=gridcell]').first().click();
            await page.keyboard.press('Tab');
            assert.ok(await page.evaluate(() => document.activeElement.matches(':focus-visible')));
            assert.deepEqual((await page.evaluate(layout)).overflow, []);
            if (options.deviceScaleFactor) {
                await page.getByRole('tab', { name: 'Bytes' }).click();
                assert.ok(await page.locator('.packet-hex').first().isVisible());
            }
        });
    }
    if (process.env.PACKETS_PROOF) {
        fs.mkdirSync(path.dirname(process.env.PACKETS_PROOF), { recursive: true });
        if (fs.existsSync(process.env.PACKETS_PROOF)) {
            assert.ok(png.equals(fs.readFileSync(process.env.PACKETS_PROOF)), 'Existing proof differs');
        } else fs.writeFileSync(process.env.PACKETS_PROOF, png, { flag: 'wx' });
    }
});
