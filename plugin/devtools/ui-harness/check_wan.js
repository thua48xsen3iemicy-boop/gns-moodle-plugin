'use strict';
/**
 * Checks the mode `wan` of the scheme (docs/lab-constructor/README.md §2.3) in Chromium: the whole topology is drawn,
 * L1 is the only layer, its cards carry the MAC table of a switch (no owner names) and the address of the port on the
 * cable of the provider (R1 Gi0/0 toward NAT1 in the demo lab), no overview or findings, no card has a question mark, the consoles add nothing to
 * the scheme, no mask is read or written, and a teacher sees everything unless the switch "As the student sees it" is on.
 *
 *   cd plugin/devtools/ui-harness && npm install && node check_wan.js [--min] [--shots <dir>]
 *
 * --min runs the minified modules of plugin/amd/build instead of amd/src.
 *
 * Playwright with Chromium must be installed (require('playwright')). The exit code is the number of failed checks.
 */
const {execFileSync, spawn} = require('child_process');
const fs = require('fs');
const http = require('http');
const path = require('path');
const {chromium} = require('playwright');

const PORT = 18131;
const BASE = `http://127.0.0.1:${PORT}`;
const MIN = process.argv.includes('--min');
const shotArg = process.argv.indexOf('--shots');
const SHOTS = path.resolve(shotArg > 0 ? process.argv[shotArg + 1] : path.join(__dirname, 'dist/shots'));

let failed = 0;
const check = (name, ok, detail = '') => {
    console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  ' + detail : ''}`);
    if (!ok) {
        failed++;
    }
};
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

/**
 * Polls until the function returns something truthy.
 *
 * @param {Function} fn async function
 * @param {number} ms how long to wait
 * @returns {Promise<*>} the value, or null on timeout
 */
async function until(fn, ms = 8000) {
    const end = Date.now() + ms;
    for (;;) {
        const value = await fn().catch(() => null);
        if (value) {
            return value;
        }
        if (Date.now() > end) {
            return null;
        }
        await sleep(50);
    }
}

const get = url => new Promise((resolve, reject) => {
    http.get(url, res => {
        res.resume();
        resolve(res.statusCode);
    }).on('error', reject);
});

const demo = JSON.parse(fs.readFileSync(path.join(__dirname, '../../plugin/demo/ospf-multi-area.gns3'), 'utf8')).topology;
const idOf = name => demo.nodes.find(n => n.name === name).node_id;
const NAMES = demo.nodes.map(n => n.name);
const [R1, PC1] = ['R1', 'PC1'].map(idOf);
// The address of R1 toward NAT1 stays; the other addresses of the lab do not.
const WAN_IP = '192.168.122.10';
const HIDDEN = ['10.0.12.1', '10.0.23.1', '10.1.10.11', '10.2.20.5'];
const URL = (query = '') => `${BASE}/index.en.wan.html?fast${MIN ? '&min' : ''}${query}`;

const node = (page, id) => page.locator(`.node[data-node="${id}"]`);
const calls = page => page.evaluate(() => ({...window.__stub.calls}));
const sceneText = page => page.locator('[data-region="svg"]').evaluate(e => e.textContent);
const screenText = page => page.evaluate(() => Array.from(document.querySelectorAll('.xterm-rows')).map(e => e.innerText).join('\n'));

/**
 * Opens the console of a node the way a student does: a double click on it.
 *
 * @param {Page} page page
 * @param {string} id node id
 */
async function openConsole(page, id) {
    const box = await node(page, id).locator('circle.halo').boundingBox();
    await page.mouse.dblclick(box.x + box.width / 2, box.y + box.height / 2);
}

/**
 * Opens the card of a node from its wheel (the key ContextMenu on the focused node) on a layer of the card.
 *
 * @param {Page} page page
 * @param {string} id node id
 * @param {string} layer l1, l2 or l3
 * @returns {Promise<string>} the text of the card
 */
async function cardText(page, id, layer) {
    await node(page, id).focus();
    await page.keyboard.press('ContextMenu');
    const wheel = page.locator('[data-region="radial"] .wedge');
    await wheel.first().waitFor();
    await wheel.nth(1).click();
    await page.locator('.object-card').waitFor();
    await page.locator(`[data-card-layer="${layer}"]`).click();
    await sleep(200);
    const text = await page.locator('.object-card').innerText();
    await page.keyboard.press('Escape');
    return text;
}

/**
 * Starts the lab of the page and waits until the scheme is the live one.
 *
 * @param {Page} page page
 */
async function start(page) {
    await page.locator('[data-region="start"]').click();
    await page.locator('[data-region="status"]', {hasText: 'The lab is running'}).waitFor({timeout: 15000});
    await page.locator(`.node[data-node="${PC1}"].st-started`).waitFor();
    await sleep(800);
}

/**
 * Shows a layer of the scheme.
 *
 * @param {Page} page page
 * @param {string} layer l1, l2, l3 or rt
 */
async function layer(page, layer) {
    await page.locator('[data-region="layerSeg"]:not([hidden])').waitFor({timeout: 5000}).catch(() => null);
    await page.locator(`[data-layer="${layer}"]`).click();
    await sleep(300);
}

/**
 * Makes the stage of the page reachable as window.canvasStage (the way check_canvas.js does).
 *
 * @param {Page} page page
 */
async function captureStage(page) {
    await page.evaluate(() => new Promise(resolve => require(['mod_gns3lab/stage'], ({Stage}) => {
        const original = Stage.prototype.applyView;
        Stage.prototype.applyView = function(...args) {
            window.canvasStage = this;
            return original.apply(this, args);
        };
        resolve();
    })));
    await page.locator('[data-region="zoomFit"]').click();
    await page.waitForFunction(() => window.canvasStage);
}

/**
 * A page with its errors collected.
 *
 * @param {Browser} browser browser
 * @param {string[]} problems where the errors go
 * @returns {Promise<Page>}
 */
async function newPage(browser, problems) {
    const context = await browser.newContext({viewport: {width: 1440, height: 860}});
    await context.addInitScript(() => localStorage.setItem('gns3lab.mode', JSON.stringify('panel')));
    const page = await context.newPage();
    page.on('pageerror', e => problems.push('pageerror: ' + e.message));
    page.on('console', m => {
        if (m.type() === 'error' && !/WebSocket connection|Failed to load resource/.test(m.text())) {
            problems.push('console: ' + m.text());
        }
    });
    return page;
}

(async() => {
    fs.mkdirSync(SHOTS, {recursive: true});
    execFileSync(process.execPath, [path.join(__dirname, 'build.js')], {cwd: __dirname, stdio: 'ignore'});
    const server = spawn(process.execPath, [path.join(__dirname, 'server.js'), PORT], {stdio: 'ignore'});
    const browser = await chromium.launch();
    const problems = [];
    try {
        const ready = await until(async() => (await get(`${BASE}/gw/stats`)) === 200, 10000);
        check('the fake gateway is up', !!ready);
        if (!ready) {
            throw new Error('server did not start');
        }

        /* ---------------- the student ---------------- */
        const page = await newPage(browser, problems);
        await page.goto(URL());
        await page.locator('.node').first().waitFor();
        await start(page);
        check('the whole scheme is drawn: every node, no silhouette', (await page.locator('.node').count()) === NAMES.length
            && (await page.locator('.node.silhouette').count()) === 0);
        check('...every cable', (await page.locator('.link').count()) === demo.links.length);
        const names = await sceneText(page);
        check('...and every name', NAMES.every(n => names.includes(n)));
        check('the mode is announced in the title bar', (await page.locator('.demo', {hasText: 'External addresses'}).count()) === 1);

        await captureStage(page);
        // Only L1: no other layer button, the keys 2-4 change nothing.
        await page.locator('[data-region="layerSeg"]:not([hidden])').waitFor({timeout: 5000}).catch(() => null);
        const buttons = await page.locator('[data-region="layerSeg"] [data-layer]').evaluateAll(list => list.map(e => e.dataset.layer));
        check('the scheme offers L1 alone', JSON.stringify(buttons) === '["l1"]', JSON.stringify(buttons));
        await page.locator('[data-region="svg"]').click({position: {x: 5, y: 400}});
        for (const key of ['2', '3', '4']) {
            await page.keyboard.press(key);
        }
        await sleep(200);
        check('...the keys 2-4 do not leave it', await page.evaluate(() => window.canvasStage.layer) === 'l1');
        await page.screenshot({path: path.join(SHOTS, 'wan-0-l1.png')});
        const l1 = await sceneText(page);
        check('the scheme labels the port of R1 toward the provider with its address', l1.includes('Gi0/0' + WAN_IP));
        check('...and no other address of the lab', HIDDEN.every(ip => !l1.includes(ip)), HIDDEN.filter(ip => l1.includes(ip)).join());

        // No overview of findings and no findings in a card: the cable SW2 - SRV1 is down in the demo lab.
        check('the button "Overview" is not there', await page.locator('[data-region="overview"]').isHidden());
        const linkCard = async p => {
            await p.evaluate(() => {
                const s = window.canvasStage;
                s.select({kind: 'link', id: 'l-09'});
                s.call('details', s.sel);
            });
            await p.locator('.object-card').waitFor();
            const text = await p.locator('.object-card').innerText();
            await p.keyboard.press('Escape');
            return text;
        };
        const down = await linkCard(page);
        check('the card of a cable that is down says nothing about why', /SW2 ↔ SRV1/.test(down) && !/Issues/.test(down),
            JSON.stringify(down.slice(0, 300)));

        const pc1l1 = await cardText(page, PC1, 'l1');
        check('the card of PC1: L1 as usual, no MAC column, no question mark', /\bup\b/.test(pc1l1) && !/MAC address/.test(pc1l1)
            && !pc1l1.includes('?'), JSON.stringify(pc1l1.slice(0, 260)));
        check('...and no tab L2 or L3 in the card', !/\bL2\b|\bL3\b/.test(pc1l1.split('Facts')[0]), JSON.stringify(pc1l1.slice(0, 80)));
        const r1l1 = await cardText(page, R1, 'l1');
        check('the card of R1 has its address toward the provider', /Address toward the provider[\s\S]*Gi0\/0\s+192\.168\.122\.10/.test(r1l1)
            && !r1l1.includes('10.0.12.1') && !r1l1.includes('?'), JSON.stringify(r1l1.slice(0, 400)));
        const pc1 = await cardText(page, PC1, 'l1');
        check('PC1 (no cable to the provider) has no address', !pc1.includes('10.1.10.11') && !/Address toward the provider/.test(pc1));

        // The MAC table of a switch: a learned address shows its port, not the node it belongs to (even when the page
        // knows the MAC of that node: the student matches it).
        await page.evaluate(([sw, pc]) => {
            const s = window.canvasStage, f = s.fx.nodes.get(sw), host = s.fx.nodes.get(pc);
            host.ifs[0].mac = '02:00:00:00:01:01';
            f.macs = {entries: [{mac: '02:00:00:00:01:01', iface: f.ifs[1].name, vlan: 1}], truncated: false};
        }, [idOf('SW1'), PC1]);
        await node(page, idOf('SW1')).focus();
        await page.keyboard.press('ContextMenu');
        await page.locator('[data-region="radial"] .wedge').nth(1).click();
        await page.locator('.object-card').waitFor();
        const toggle = page.locator('.object-card .mac-toggle');
        check('the L1 card of a switch has the MAC table', (await toggle.count()) === 1);
        await toggle.click();
        const table = await page.locator('.object-card').innerText();
        check('...which shows the learned address and its port, not its node', /02:00:00:00:01:01\s+e0\/1/.test(table)
            && !/· PC1/.test(table), JSON.stringify(table.slice(0, 300)));
        await page.screenshot({path: path.join(SHOTS, 'wan-1-mac.png')});
        await page.keyboard.press('Escape');

        // A command in the console of the workplace adds nothing to the scheme (the harness answers 10.1.10.77).
        await openConsole(page, PC1);
        check('the console of the workplace opens', !!(await until(async() => /PC1>$/.test((await screenText(page)).trimEnd()))));
        await sleep(400);
        await page.keyboard.type('show ip');
        await page.keyboard.press('Enter');
        await until(async() => /10\.1\.10\.77[\s\S]*PC1>$/.test((await screenText(page)).trimEnd()), 4000);
        await sleep(600);
        check('what the console showed is not laid over the scheme', !(await sceneText(page)).includes('10.1.10.77'));
        const used = await calls(page);
        check('no mask is read or written', !used.mod_gns3lab_reveal && !used.mod_gns3lab_get_reveal, JSON.stringify(used));
        await page.close();

        /* ---------------- a teacher ---------------- */
        const teacher = await newPage(browser, problems);
        await teacher.goto(URL('&observer'));
        await teacher.locator(`.node[data-node="${PC1}"]`).waitFor();
        await sleep(800);
        await captureStage(teacher);
        check('a teacher has the button "Overview"', await teacher.locator('[data-region="overview"]').isVisible());
        check('...and the findings of a cable that is down', /Issues/.test(await linkCard(teacher)));
        await layer(teacher, 'l3');
        check('a teacher sees every layer and every address', (await sceneText(teacher)).includes('10.0.12.1'));
        const asStudent = teacher.locator('[data-region="asStudent"]');
        check('...and has the switch "As the student sees it"', await asStudent.isVisible());
        await asStudent.click();
        const student = await until(async() => await teacher.evaluate(() => window.canvasStage.layer) === 'l1'
            && (await teacher.locator('[data-region="layerSeg"] [data-layer]').count()) === 1, 3000);
        check('the switch shows what the student sees: L1 alone', !!student);
        check('...without the button "Overview"', await teacher.locator('[data-region="overview"]').isHidden());
        await asStudent.click();
        check('the switch off: every layer again', !!(await until(async() =>
            (await teacher.locator('[data-region="layerSeg"] [data-layer]').count()) === 4, 3000)));
        check('...without asking for a mask', !(await calls(teacher)).mod_gns3lab_get_reveal);
        await teacher.close();

        check('no errors in the page', problems.length === 0, problems.join(' | '));
    } catch (e) {
        check('the run went to the end', false, String(e.stack || e));
    } finally {
        await browser.close();
        server.kill();
    }
    console.log(failed ? `\n${failed} failed` : '\nall checks passed');
    process.exit(failed);
})();
