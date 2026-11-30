'use strict';
/**
 * Checks the mode `wan` of the scheme (docs/lab-constructor/README.md §2.3) in Chromium: the whole topology is drawn,
 * L1 works as usual, L2 shows nothing, L3 only the addresses on the cable of the provider (R1 Gi0/0 toward NAT1 in the
 * demo lab), no card has a question mark, the consoles add nothing to the scheme, no mask is read or written, and a
 * teacher sees everything unless the switch "As the student sees it" is on.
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
const CLOSED = 'The scheme of this lab does not show it';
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

        await layer(page, 'l1');
        await page.screenshot({path: path.join(SHOTS, 'wan-0-l1.png')});
        const pc1l1 = await cardText(page, PC1, 'l1');
        check('L1 works as usual: the port of PC1 is up, no question mark', /\bup\b/.test(pc1l1) && !pc1l1.includes('?'),
            JSON.stringify(pc1l1.slice(0, 200)));
        const r1l1 = await cardText(page, R1, 'l1');
        check('...and on R1', /\bup\b/.test(r1l1) && !r1l1.includes('?'), JSON.stringify(r1l1.slice(0, 200)));

        await layer(page, 'l2');
        await page.screenshot({path: path.join(SHOTS, 'wan-2-l2.png')});
        const l2 = await page.locator('[data-region="lyrL2"]').evaluate(e => e.textContent.trim());
        check('L2 on the scheme: no VLAN, no segment', l2 === '' && (await page.locator('.l2-scene *').count()) === 0, JSON.stringify(l2.slice(0, 200)));
        check('...but the nodes are there over pale cables', (await page.locator('.node').first().isVisible())
            && (await page.locator('.ghost-wire').count()) === demo.links.length);
        const banner = await page.locator('[data-region="canvasEmpty"]').innerText();
        check('...and it says the scheme does not show it', banner.includes(CLOSED), JSON.stringify(banner));
        await page.locator('[data-region="overview"]').click();
        const overview = await page.locator('[data-region="overviewPanel"]').innerText();
        check('...the overview of L2 has no findings and no VLAN', /0 issues/i.test(overview) && !/VLAN \d/.test(overview),
            JSON.stringify(overview.slice(0, 200)));
        await page.locator('[data-region="overview"]').click();
        const sw1l2 = await cardText(page, idOf('SW1'), 'l2');
        check('L2 shows nothing: the card of SW1 says so, no question mark, no VLAN',
            sw1l2.includes(CLOSED) && !sw1l2.includes('?') && !/VLAN \d/.test(sw1l2), JSON.stringify(sw1l2.slice(0, 200)));

        await layer(page, 'l3');
        const l3 = await sceneText(page);
        check('L3: the address of R1 toward the provider is on the scheme', l3.includes(WAN_IP), JSON.stringify(l3.slice(0, 200)));
        check('L3: no other address of the lab is', HIDDEN.every(ip => !l3.includes(ip)), HIDDEN.filter(ip => l3.includes(ip)).join(','));
        await page.screenshot({path: path.join(SHOTS, 'wan-1-l3.png')});

        const r1 = await cardText(page, R1, 'l3');
        check('the L3 card of R1 has the address toward the provider only, without routes or reach', r1.includes(WAN_IP)
            && !r1.includes('10.0.12.1') && !/Gi0\/1/.test(r1) && !/Reach/i.test(r1) && !r1.includes('?'), JSON.stringify(r1.slice(0, 300)));
        const pc1 = await cardText(page, PC1, 'l3');
        check('PC1 (no cable to the provider) has no L3 on its card', pc1.includes(CLOSED) && !pc1.includes('10.1.10.11')
            && !pc1.includes('?'), JSON.stringify(pc1.slice(0, 200)));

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
        await layer(teacher, 'l3');
        check('a teacher sees every address', (await sceneText(teacher)).includes('10.0.12.1'));
        const asStudent = teacher.locator('[data-region="asStudent"]');
        check('...and has the switch "As the student sees it"', await asStudent.isVisible());
        await asStudent.click();
        const student = await until(async() => !(await sceneText(teacher)).includes('10.0.12.1'), 3000);
        check('the switch shows what the student sees: the address toward the provider only', !!student
            && (await sceneText(teacher)).includes(WAN_IP));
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
