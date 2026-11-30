'use strict';
/**
 * Checks the segments of the lab editor (docs/lab-constructor/README.md §6, §13.2) in Chromium, end to end: a segment is
 * made on the canvas from two Debian and a VPCS, the addresses appear in the panel and in the preview (facts.js, layer L3),
 * the stub of the lab manager (stubs/ajax.js) returns a finding and notes, the definition goes out as lab/2 and, without
 * segments, as lab/1. A manager without the lab constructor shows no segments.
 *
 *   cd plugin/devtools/ui-harness && npm install && node check_editor.js [--min] [--shots <dir>]
 *
 * It starts the static server of server.js itself (port 18126). --min runs the minified modules of plugin/amd/build.
 * Playwright with Chromium must be installed (require('playwright')). The exit code is the number of failed checks.
 */
const {execFileSync, spawn} = require('child_process');
const fs = require('fs');
const http = require('http');
const path = require('path');
const {chromium} = require('playwright');

const PORT = 18126;
const BASE = `http://127.0.0.1:${PORT}`;
const MIN = process.argv.includes('--min') ? '?min' : '';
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
async function until(fn, ms = 5000) {
    const end = Date.now() + ms;
    for (;;) {
        const value = await fn().catch(() => null);
        if (value) {
            return value;
        }
        if (Date.now() > end) {
            return null;
        }
        await sleep(40);
    }
}

const get = url => new Promise((resolve, reject) => {
    http.get(url, res => {
        res.resume();
        resolve(res.statusCode);
    }).on('error', reject);
});

// Node indexes of the editor lab (build.js EDITOR_LAB): SW1, PC1, PC2, PC3, R1.
const [SW1, PC1, PC2, PC3, R1] = [0, 1, 2, 3, 4];
const tap = (page, i) => page.locator(`.node[data-node="${i}"] .halo`).click();
const act = (page, name) => page.locator(`[data-act="${name}"]`).first();
const texts = (page, selector) => page.locator(selector).allInnerTexts().then(list => list.map(t => t.replace(/\s+/g, ' ').trim()));
// SVG elements have no innerText.
const svgTexts = (page, selector) => page.locator(selector).allTextContents().then(list => list.map(t => t.trim()));
// The badges of the student restrictions on a device of the canvas, in their order.
const flags = (page, i) => page.locator(`.ed-flag[data-node="${i}"]`).evaluateAll(list => list.map(b => b.dataset.flag));
const saved = page => page.evaluate(() => JSON.parse(JSON.stringify(window.__stub.editor.saved)));

(async() => {
    fs.mkdirSync(SHOTS, {recursive: true});
    execFileSync(process.execPath, [path.join(__dirname, 'build.js')], {cwd: __dirname, stdio: 'ignore'});
    const server = spawn(process.execPath, [path.join(__dirname, 'server.js'), PORT], {stdio: 'ignore'});
    const browser = await chromium.launch({executablePath: process.env.CHROMIUM_BIN || undefined});
    try {
        const ready = await until(async() => (await get(`${BASE}/editor.en.html`)) === 200, 10000);
        check('the harness server is up', !!ready);
        if (!ready) {
            throw new Error('server did not start');
        }
        const context = await browser.newContext({viewport: {width: 1440, height: 860}});
        const page = await context.newPage();
        const problems = [];
        page.on('pageerror', e => problems.push('pageerror: ' + e.message));
        page.on('console', m => {
            if (m.type() === 'error') {
                problems.push('console: ' + m.text());
            }
        });

        // ---- ISP reserves its external adapter; the teacher only sees LAN ports.
        await page.goto(`${BASE}/editor.en.html${MIN}`);
        await page.locator('[data-image="lab-uplink"]').click();
        check('ISP is named automatically and exposes two ports, excluding adapter zero',
            await page.locator('.ed-props h2').innerText() === 'ISP1'
            && await page.locator('[data-field="adapters"]').inputValue() === '2'
            && (await texts(page, '.ed-ports td:first-child')).join('|') === 'Ethernet1|Ethernet2');
        const count = page.locator('[data-field="adapters"]');
        await count.fill('4');
        await count.dispatchEvent('change');
        check('four teacher ports expose adapters 1 through 4',
            (await page.locator('.ed-ports tr').count()) === 4
            && !(await texts(page, '.ed-ports tr')).some(t => t.includes('Ethernet0')));
        await act(page, 'link').click();
        await tap(page, 5);
        await tap(page, PC2);
        check('automatic wiring and link endpoint selectors skip adapter zero',
            !(await texts(page, '[data-end="a"] option')).some(t => t === 'Ethernet0'));
        await act(page, 'save').click();
        await until(async() => (await saved(page))?.nodes.length === 6);
        const ispDefinition = await saved(page);
        const isp = ispDefinition.nodes.find(n => n.name === 'ISP1');
        check('saving preserves the reserved adapter and counts the hidden card internally',
            isp.uplink_port === 0 && isp.adapters === 5
            && ispDefinition.links.some(l => l.a.node === 'ISP1' && l.a.adapter === 1));
        // Reload an old draft without the field: the image metadata restores it.
        await page.goto(`${BASE}/editor.en.isp.html${MIN}`);
        await page.locator('.node').waitFor();
        await act(page, 'save').click();
        await until(async() => (await saved(page))?.nodes.some(n => n.name === 'OLD_ISP'));
        check('opening an older ISP draft restores uplink_port',
            (await saved(page)).nodes.find(n => n.name === 'OLD_ISP').uplink_port === 0);
        // A second Internet node is refused on the page (the manager answers too_many_uplinks anyway).
        await page.locator('[data-image="lab-uplink"]').click();
        check('a second ISP is refused with a toast naming the first one',
            (await page.locator('.node').count()) === 1
            && (await page.locator('[data-region="toast"]').innerText()).includes('OLD_ISP'));

        // ---- right click deletes a device or a link at once, Ctrl+Z brings it back
        await page.goto(`${BASE}/editor.en.html${MIN}`);
        await until(async() => (await page.locator('.node').count()) === 5);
        // ---- icon of a node: the picker changes the drawing only, the image icon is no field
        const nodeIcon = () => page.locator(`.node[data-node="${PC1}"] use`).getAttribute('href');
        await tap(page, PC1);
        const imageIconHref = await nodeIcon();
        check('the icon picker offers the image icon and seven icons, the image icon pressed',
            (await page.locator('.ed-icon').count()) === 8
            && (await page.locator('.ed-icon[data-icon=""]').getAttribute('aria-pressed')) === 'true');
        await page.locator('.ed-icon[data-icon="router"]').click();
        check('picking an icon redraws the node', (await nodeIcon()).endsWith('-ico-router')
            && (await page.locator('.ed-icon[data-icon="router"]').getAttribute('aria-pressed')) === 'true');
        await act(page, 'save').click();
        await until(async() => (await saved(page))?.nodes.find(n => n.name === 'PC1')?.icon === 'router');
        check('the icon is saved with the node', (await saved(page)).nodes.find(n => n.name === 'PC1').icon === 'router');
        await page.locator('.ed-icon[data-icon=""]').click();
        await act(page, 'save').click();
        await until(async() => !('icon' in ((await saved(page))?.nodes.find(n => n.name === 'PC1') || {icon: 1})));
        check('the image icon removes the field', (await nodeIcon()) === imageIconHref
            && !('icon' in (await saved(page)).nodes.find(n => n.name === 'PC1')));
        await page.goto(`${BASE}/editor.en.html${MIN}`);
        await until(async() => (await page.locator('.node').count()) === 5);
        const linksBefore = await page.locator('[data-link]').count();
        await page.locator(`.node[data-node="${PC3}"] .halo`).click({button: 'right'});
        check('a right click deletes the device and its links',
            (await page.locator('.node').count()) === 4
            && (await page.locator('[data-link]').count()) < linksBefore
            && !(await svgTexts(page, '[data-region="names"] text')).includes('PC3'));
        await page.keyboard.press('Control+z');
        check('Ctrl+Z restores the device deleted by a right click',
            (await page.locator('.node').count()) === 5 && (await page.locator('[data-link]').count()) === linksBefore);

        // ---- random guest interface names: a checkbox on nodes of images that can take them, only true is saved
        await page.goto(`${BASE}/editor.en.html${MIN}`);
        await until(async() => (await page.locator('.node').count()) === 5);
        await tap(page, PC3);
        check('a VPCS node offers no random interface names', (await page.locator('[data-field="random_ifnames"]').count()) === 0);
        await tap(page, PC1);
        const names = page.locator('[data-field="random_ifnames"]');
        check('a Debian node offers random interface names, off by default', (await names.count()) === 1 && !(await names.isChecked()));
        await names.check();
        await act(page, 'save').click();
        await until(async() => (await saved(page))?.nodes.find(n => n.name === 'PC1')?.random_ifnames === true);
        check('the ticked node is saved with random_ifnames', (await saved(page)).nodes.find(n => n.name === 'PC1').random_ifnames === true
            && !(await saved(page)).nodes.some(n => n.name !== 'PC1' && 'random_ifnames' in n));
        await page.locator('[data-field="random_ifnames"]').uncheck();
        await act(page, 'save').click();
        await until(async() => !('random_ifnames' in ((await saved(page))?.nodes.find(n => n.name === 'PC1') || {random_ifnames: 1})));
        check('unticking drops the field', !('random_ifnames' in (await saved(page)).nodes.find(n => n.name === 'PC1')));

        // ---- no pasting into the console: a checkbox on every node with a console, only true is saved
        await tap(page, SW1);
        check('a node without a console offers no paste checkbox', (await page.locator('[data-field="nopaste"]').count()) === 0);
        await tap(page, PC1);
        const nopaste = page.locator('[data-field="nopaste"]');
        check('a node with a console offers it, off by default', (await nopaste.count()) === 1 && !(await nopaste.isChecked()));
        await nopaste.check();
        check('the ticked node shows the no-paste badge on the canvas, with its tooltip',
            (await flags(page, PC1)).join() === 'nopaste'
            && (await page.locator(`.ed-flag[data-node="${PC1}"] title`).textContent()) === 'No pasting into the console'
            && (await page.locator(`.node[data-node="${PC1}"]`).getAttribute('aria-label')) === 'PC1, No pasting into the console'
            && (await page.locator('.ed-flag').count()) === 1);
        await act(page, 'save').click();
        await until(async() => (await saved(page))?.nodes.find(n => n.name === 'PC1')?.nopaste === true);
        check('the ticked node is saved with nopaste', (await saved(page)).nodes.find(n => n.name === 'PC1').nopaste === true
            && !(await saved(page)).nodes.some(n => n.name !== 'PC1' && 'nopaste' in n));
        await page.locator('[data-field="nopaste"]').uncheck();
        check('unticking removes the badge', (await page.locator('.ed-flag').count()) === 0);
        await act(page, 'save').click();
        await until(async() => !('nopaste' in ((await saved(page))?.nodes.find(n => n.name === 'PC1') || {nopaste: 1})));
        check('unticking drops nopaste', !('nopaste' in (await saved(page)).nodes.find(n => n.name === 'PC1')));
        // ---- no console for students (plugin only): a checkbox like nopaste, only true is saved
        await tap(page, SW1);
        check('a node without a console offers no closed-console checkbox', (await page.locator('[data-field="noconsole"]').count()) === 0);
        await tap(page, PC1);
        const noconsole = page.locator('[data-field="noconsole"]');
        check('a node with a console offers it, off by default', (await noconsole.count()) === 1 && !(await noconsole.isChecked()));
        await noconsole.check();
        check('the closed-console badge goes on the node', (await flags(page, PC1)).join() === 'noconsole');
        await page.locator('[data-field="nopaste"]').check();
        check('both ticks: two badges, the closed console first', (await flags(page, PC1)).join() === 'noconsole,nopaste');
        await page.locator('[data-field="nopaste"]').uncheck();
        await act(page, 'save').click();
        await until(async() => (await saved(page))?.nodes.find(n => n.name === 'PC1')?.noconsole === true);
        check('the ticked node is saved with noconsole', (await saved(page)).nodes.find(n => n.name === 'PC1').noconsole === true
            && !(await saved(page)).nodes.some(n => n.name !== 'PC1' && 'noconsole' in n));
        await page.locator('[data-field="noconsole"]').uncheck();
        check('unticking removes the closed-console badge', (await page.locator('.ed-flag').count()) === 0);
        await act(page, 'save').click();
        await until(async() => !('noconsole' in ((await saved(page))?.nodes.find(n => n.name === 'PC1') || {noconsole: 1})));
        check('unticking drops noconsole', !('noconsole' in (await saved(page)).nodes.find(n => n.name === 'PC1')));
        // ---- additional terminals (manager CONTRACTS §6.4): a choice on nodes of images that take them, 0 is no field
        await tap(page, PC3);
        check('a VPCS node offers no additional terminals', (await page.locator('[data-field="extra_consoles"]').count()) === 0);
        await tap(page, PC1);
        const lines = page.locator('[data-field="extra_consoles"]');
        check('a Debian node offers none to three, none by default', (await lines.count()) === 1
            && (await lines.inputValue()) === '0' && (await lines.locator('option').count()) === 4);
        await lines.selectOption('2');
        await act(page, 'save').click();
        await until(async() => (await saved(page))?.nodes.find(n => n.name === 'PC1')?.extra_consoles === 2);
        check('the choice is saved with the node', (await saved(page)).nodes.find(n => n.name === 'PC1').extra_consoles === 2);
        await page.locator('[data-field="extra_consoles"]').selectOption('0');
        await act(page, 'save').click();
        await until(async() => !('extra_consoles' in ((await saved(page))?.nodes.find(n => n.name === 'PC1') || {extra_consoles: 1})));
        check('none drops the field', !('extra_consoles' in (await saved(page)).nodes.find(n => n.name === 'PC1')));
        // ---- additional blank disks: a block on nodes of images that take them, up to three, an empty list is no field
        await tap(page, PC3);
        check('a VPCS node offers no additional disks', (await page.locator('[data-act="adddisk"]').count()) === 0);
        await tap(page, PC1);
        const addDisk = page.locator('[data-act="adddisk"]');
        check('a Debian node offers additional disks, none by default',
            (await addDisk.count()) === 1 && (await page.locator('[data-disk]').count()) === 0);
        await addDisk.click();
        await addDisk.click();
        await page.locator('input[data-disk="1"]').fill('5');
        await page.locator('input[data-disk="1"]').dispatchEvent('change');
        await page.locator('input[data-disk="0"]').fill('21');
        await page.locator('input[data-disk="0"]').dispatchEvent('change');
        check('a size out of the range of the image is refused',
            (await page.locator('input[data-disk="0"]').inputValue()) === '1'
            && !(await page.locator('[data-region="fielderror"]').isHidden()));
        await act(page, 'save').click();
        await until(async() => (await saved(page))?.nodes.find(n => n.name === 'PC1')?.disks?.length === 2);
        check('the disks are saved in order, on that node only',
            JSON.stringify((await saved(page)).nodes.find(n => n.name === 'PC1').disks) === '[{"size_gb":1},{"size_gb":5}]'
            && !(await saved(page)).nodes.some(n => n.name !== 'PC1' && 'disks' in n));
        await addDisk.click();
        check('the fourth disk is not offered', (await page.locator('[data-act="adddisk"]').count()) === 0
            && (await page.locator('input[data-disk]').count()) === 3);
        for (let k = 0; k < 3; k++) {
            await page.locator('button[data-act="removedisk"]').first().click();
        }
        await act(page, 'save').click();
        await until(async() => !('disks' in ((await saved(page))?.nodes.find(n => n.name === 'PC1') || {disks: 1})));
        check('removing every disk drops the field', !('disks' in (await saved(page)).nodes.find(n => n.name === 'PC1')));

        // ---- a manager without the lab constructor: no segments, no preview
        await page.goto(`${BASE}/editor.en.plain.html${MIN}`);
        await until(async() => (await page.locator('.node').count()) === 5);
        check('without the lab constructor there is no segments panel and no preview button',
            (await page.locator('[data-act="addsegment"]').count()) === 0 && (await page.locator('[data-act="preview"]').count()) === 0);

        // ---- make a segment on the canvas
        await page.goto(`${BASE}/editor.en.html${MIN}`);
        await until(async() => (await page.locator('.node').count()) === 5);
        check('the editor opens the lab with the segments panel', (await page.locator('[data-act="addsegment"]').count()) === 1);
        check('the preview button waits for a segment', await act(page, 'preview').isDisabled());
        await act(page, 'addsegment').click();
        check('a segment LAN1 is selected, with a default subnet', (await page.locator('.ed-props h2').innerText()) === 'LAN1'
            && (await page.locator('[data-seg="subnet"]').inputValue()) === '192.168.10.0/24');
        check('the hint asks to tap devices', /Tap devices/.test(await page.locator('[data-region="hint"]').innerText()));

        await tap(page, PC1);
        await tap(page, SW1);
        check('a switch cannot join, and the toast says it is a switch whose path the manager finds itself',
            /SW1 is a switch: it need not be added/.test(await page.locator('[data-region="toast"]').innerText()));
        await tap(page, R1);
        check('...nor a router as a member: the toast sends to the Gateway field', (await page.locator('.ed-members tr').count()) === 1
            && /R1 is a router: pick its port in the Gateway field/.test(await page.locator('[data-region="toast"]').innerText()));
        await tap(page, PC2);
        const pick = await until(async() => (await page.locator('[data-pick] option').count()) === 2);
        check('PC2 has two free ports: the panel asks for one', !!pick);
        await page.locator('[data-pick]').selectOption('0/0');
        await act(page, 'pickadd').click();
        await tap(page, PC3);
        const rows = await texts(page, '.ed-members tr');
        check('three members with .1 .2 .3 of the subnet', rows.length === 3 && rows[0].includes('PC1') && rows[0].includes('192.168.10.1/24')
            && rows[1].includes('PC2') && rows[1].includes('Ethernet0') && rows[1].includes('192.168.10.2/24')
            && rows[2].includes('PC3') && rows[2].includes('192.168.10.3/24'), JSON.stringify(rows));
        check('the members are marked on the canvas', (await page.locator('.node.member').count()) === 3);

        // ---- VLAN, gateway
        await page.locator('[data-seg="vlan"]').fill('10');
        await page.locator('[data-seg="vlan"]').dispatchEvent('change');
        const options = await texts(page, '[data-seg="gateway"] option');
        check('the gateway can be a free port of a router only', options.length === 9 && options.slice(1).every(o => o.startsWith('R1 · Ethernet')),
            JSON.stringify(options));
        await page.locator('[data-seg="gateway"]').selectOption({label: 'R1 · Ethernet0/0'});
        check('the gateway is marked on the canvas', (await page.locator('.node.gw').count()) === 1);
        check('the gateway is the last working address', await page.locator('[data-seg="gwhost"]').getAttribute('placeholder') === '192.168.10.254');
        await page.locator('[data-seg="subnet"]').fill('192.168.10.5/24');
        await page.locator('[data-seg="subnet"]').dispatchEvent('change');
        check('a subnet with host bits is refused on the spot', /Enter a network/.test(await page.locator('[data-region="fielderror"]').innerText())
            && (await page.locator('[data-seg="subnet"]').inputValue()) === '192.168.10.0/24');

        // ---- the preview
        await act(page, 'preview').click();
        const ips = await until(async() => {
            const list = await svgTexts(page, '.pv-ip');
            return list.length === 4 && list;
        });
        check('the preview shows the host part of every address, the gateway\'s too', JSON.stringify(ips && ips.sort()) === JSON.stringify(['.1', '.2', '.254', '.3']),
            JSON.stringify(ips));
        check('...and the subnet with the name of the segment', (await svgTexts(page, '.pv-subnet')).join() === 'LAN1 192.168.10.0/24');
        check('...and the panel says there are no conflicts', /no address conflicts/.test(await page.locator('.ed-props').innerText()));
        await page.screenshot({path: path.join(SHOTS, 'editor-1-preview.png')});

        // ---- the manager (stub) finds a repeated address
        await page.locator('[data-mhost="0"]').fill('5');
        await page.locator('[data-mhost="0"]').dispatchEvent('change');
        await page.locator('[data-mhost="1"]').fill('5');
        await page.locator('[data-mhost="1"]').dispatchEvent('change');
        check('the preview already says the address is used twice, before the lab manager is asked', await until(async() =>
            /PC2\s*: the address is used twice/.test(await page.locator('.ed-props').innerText())
            && (await page.locator('.ed-members tr.bad').count()) === 1), '');
        await act(page, 'check').click();
        const finding = await until(async() => (await texts(page, '.ed-props .ed-problems:not(.warn):not(.seglist) li'))
            .find(t => t.includes('used twice')));
        check('the finding names the segment and the member', /^LAN1 · PC2\s*: the address is used twice$/.test(finding), String(finding));
        await page.locator('.ed-props .ed-problems:not(.warn):not(.seglist) .rowbtn').first().click();
        check('...it leads to the segment, where the row of the member is marked', (await page.locator('.ed-members tr.bad').count()) === 1
            && (await texts(page, '.ed-members tr.bad'))[0].startsWith('PC2'));
        await page.screenshot({path: path.join(SHOTS, 'editor-2-finding.png')});
        await page.locator('[data-mhost="1"]').fill('');
        await page.locator('[data-mhost="1"]').dispatchEvent('change');
        check('a change clears the findings', (await page.locator('.ed-members tr.bad').count()) === 0);
        await act(page, 'check').click();
        const notes = await until(async() => {
            const list = await texts(page, '.ed-props .ed-problems.warn li');
            return list.length === 1 && list;
        });
        // R1 is a Cisco IOL router, which the manager sets up (no note); SW1 is a Linux switch, which stays the student's.
        check('a valid lab brings the notes of the manager apart from the findings, only for what it does not set up', !!notes
            && notes.length === 1 && /^LAN1\s*:/.test(notes[0]) && notes[0].includes('the student sets the VLAN'), JSON.stringify(notes));
        check('...and the resources', /needs 3 GB of memory/.test(await page.locator('.ed-props').innerText()));

        // ---- save as lab/2
        await act(page, 'save').click();
        const out = await until(async() => saved(page));
        check('the definition goes out as lab/2 with the segment', !!out && out.format === 'gns3lab.lab/2' && out.segments.length === 1
            && out.segments[0].name === 'LAN1' && out.segments[0].vlan.fixed === 10 && out.segments[0].subnet.fixed === '192.168.10.0/24'
            && out.segments[0].gateway.node === 'R1' && out.segments[0].members.map(m => m.node).join() === 'PC1,PC2,PC3'
            && out.segments[0].members[0].host === 5, JSON.stringify(out && out.segments));

        // ---- renaming and deleting devices keeps the segments sound
        await tap(page, PC3);
        await page.locator('[data-field="name"]').fill('HOST3');
        await page.locator('[data-field="name"]').dispatchEvent('change');
        await act(page, 'save').click();
        await sleep(150);
        check('a renamed device is renamed in its segment', (await saved(page)).segments[0].members[2].node === 'HOST3');
        await page.locator('[data-act="delete"]').first().click();
        await act(page, 'save').click();
        await sleep(150);
        const after = await saved(page);
        check('a deleted device leaves its segment', after.segments[0].members.map(m => m.node).join() === 'PC1,PC2'
            && after.nodes.length === 4);

        // ---- no segments: lab/1 as before
        await page.locator('.node[data-node="0"] .halo').click({position: {x: 1, y: 1}}).catch(() => null);
        await page.keyboard.press('Escape');
        await page.locator('.seglist .rowbtn').first().click();
        await page.locator('[data-act="delete"]').first().click();
        await act(page, 'save').click();
        await sleep(150);
        const plain = await saved(page);
        check('without segments the definition goes out as lab/1, as before', plain.format === 'gns3lab.lab/1' && !('segments' in plain),
            JSON.stringify(Object.keys(plain)));
        check('...and the preview button waits again', await act(page, 'preview').isDisabled());
        await act(page, 'undo').click();
        check('undo brings the segment back', (await page.locator('.seglist .rowbtn').count()) === 1);

        // ---- a lab that already has a segment, in Russian and in the dark theme
        await page.goto(`${BASE}/editor.ru.segments.html${MIN}${MIN ? '&' : '?'}theme=dark`);
        await until(async() => (await page.locator('.node').count()) === 5);
        const list = await texts(page, '.seglist .rowbtn');
        check('the stored segment is listed (ru)', list.length === 1 && list[0].startsWith('LAN1 192.168.10.0/24 · VLAN 10'), JSON.stringify(list));
        check('the strings are Russian', (await act(page, 'addsegment').innerText()) === 'Добавить сегмент');
        await act(page, 'preview').click();
        await sleep(150);
        check('the preview works on an opened lab (two members and the gateway)', (await svgTexts(page, '.pv-ip')).length === 3);
        await page.screenshot({path: path.join(SHOTS, 'editor-3-dark-ru.png')});
        await page.locator('.seglist .rowbtn').first().click();
        await page.locator('[data-act="addmembers"]').click();
        await tap(page, SW1);
        check('the toast about a switch is Russian too', /SW1 — коммутатор: его не нужно добавлять/.test(
            await page.locator('[data-region="toast"]').innerText()));

        // ---- Cisco IOL switches and a router: the manager sets them up
        await page.goto(`${BASE}/editor.en.iol.html${MIN}`);
        await until(async() => (await page.locator('.node').count()) === 6);
        await page.locator('.seglist .rowbtn').first().click();
        check('the panel of a segment names the IOL devices the lab manager sets up, not the spur',
            (await page.locator('[data-region="managed"]').innerText()) === 'The lab manager sets up: SW1, SW2, R1.');
        await act(page, 'check').click();
        await until(async() => /needs \d/.test(await page.locator('.ed-props').innerText()));
        check('...and the manager has no notes for a lab it sets up completely', (await page.locator('.ed-props .ed-problems.warn').count()) === 0);
        await act(page, 'preview').click();
        const iolIps = await until(async() => {
            const list = await svgTexts(page, '.pv-ip');
            return list.length === 3 && list;
        });
        check('the preview shows the gateway address of the router as well', JSON.stringify(iolIps && iolIps.sort()) === JSON.stringify(['.1', '.2', '.254']),
            JSON.stringify(iolIps));
        await page.screenshot({path: path.join(SHOTS, 'editor-4-iol.png')});
        await act(page, 'addsegment').click();
        const gwOptions = await texts(page, '[data-seg="gateway"] option');
        check('a router port that is a gateway already can be the gateway of another segment (another VLAN)',
            gwOptions.includes('R1 · Ethernet0/0'), JSON.stringify(gwOptions));
        check('the second segment lists no IOL devices before it has members', (await page.locator('[data-region="managed"]').count()) === 0);
        await page.goto(`${BASE}/editor.ru.iol.html${MIN}`);
        await until(async() => (await page.locator('.node').count()) === 6);
        await page.locator('.seglist .rowbtn').first().click();
        check('the line is Russian too', (await page.locator('[data-region="managed"]').innerText()) === 'Настроит менеджер: SW1, SW2, R1.');

        // ---- a lab without a router
        await page.goto(`${BASE}/editor.en.norouter.html${MIN}`);
        await until(async() => (await page.locator('.node').count()) === 4);
        await page.locator('.seglist .rowbtn').first().click();
        check('without a router the Gateway field explains instead of listing nothing',
            (await page.locator('[data-seg="gateway"]').count()) === 0
            && /The lab has no router \(an image of the router category in the catalog\)/.test(
                await page.locator('[data-region="nogatewayhelp"]').innerText()));

        // ---- the default network check of a manager that checks labs (docs/autochecks/README.md §4.6)
        await page.goto(`${BASE}/editor.en.checks.html${MIN}`);
        await until(async() => (await page.locator('[data-network]').count()) === 1);
        check('the network check is on by default and the checks document stays empty',
            (await page.locator('[data-network]').inputValue()) === 'auto'
            && (await page.locator('[data-checks]').inputValue()) === '');
        await page.locator('[data-network]').selectOption('off');
        const offDoc = await until(async() => {
            const text = await page.locator('[data-checks]').inputValue();
            return text && JSON.parse(text);
        });
        check('turning it off writes network: off into the checks document',
            JSON.stringify(offDoc) === JSON.stringify({format: 'gns3lab.checks/1', network: 'off'}), JSON.stringify(offDoc));
        await page.locator('[data-network]').selectOption('auto');
        await until(async() => (await page.locator('[data-checks]').inputValue()) === '');
        check('turning it back on leaves no document behind', (await page.locator('[data-checks]').inputValue()) === '');
        check('no scripts without check-scripts', (await page.locator('[data-act="addscript"]').count()) === 0);

        // ---- the teacher's scripts (docs/autochecks/README.md §7)
        await page.goto(`${BASE}/editor.ru.scripts.html${MIN}`);
        await until(async() => (await page.locator('[data-act="addscript"]').count()) === 1);
        const doc = async() => {
            const text = await page.locator('[data-checks]').inputValue();
            return text ? JSON.parse(text) : null;
        };
        await page.locator('[data-act="addscript"]').click();
        await until(async() => (await page.locator('fieldset.ed-script').count()) === 1);
        check('a new script goes into the checks document', JSON.stringify(await doc()) === JSON.stringify(
            {format: 'gns3lab.checks/1', scripts: [{id: 's1', title: 'Скрипт 1', node: 'SW1'}]}), JSON.stringify(await doc()));
        const nodes = await page.locator('[data-sfield="node"] option').allInnerTexts();
        check('only QEMU devices run scripts', nodes.join(',') === 'SW1,PC1,PC2', nodes.join(','));
        const field = name => page.locator(`fieldset.ed-script [data-sfield="${name}"]`);
        await field('node').selectOption('PC1');
        await field('run').fill('systemctl is-active nginx; echo {{nonce}}');
        await field('match').focus();
        await field('match').fill('^active');
        await field('contains').focus();
        await field('contains').fill('{{nonce}}\n\n');
        await field('class').focus();
        await field('class').selectOption('critical');
        await field('group').selectOption('host');
        const filled = await until(async() => {
            const d = await doc();
            return d && d.scripts[0].class === 'critical' && d;
        });
        check('the fields of a script go into the document', JSON.stringify(filled && filled.scripts[0]) === JSON.stringify(
            {id: 's1', title: 'Скрипт 1', node: 'PC1', run: 'systemctl is-active nginx; echo {{nonce}}',
                expect: {match: '^active', contains: ['{{nonce}}']}, class: 'critical'}), JSON.stringify(filled));
        await field('timeout').fill('99');
        await field('title').focus();
        check('a time limit over 60 s is refused on the spot',
            /от 1 до 60/.test(await page.locator('[data-region="fielderror"]').innerText()));
        // A script waits for the scripts above it (check-script-needs, §7.7).
        check('the first script waits for nobody', (await field('needs').count()) === 0);
        await page.locator('[data-act="addscript"]').click();
        await until(async() => (await page.locator('fieldset.ed-script').count()) === 2);
        const second = page.locator('fieldset.ed-script').nth(1);
        check('the second script may wait for the first',
            (await second.locator('[data-sfield="needs"]').count()) === 1
            && (await second.locator('[data-sfield="needs"]').getAttribute('value')) === 's1');
        check('...and the expression says how to pass a value on', /\{\{id\.имя\}\}/.test(await second.innerText()));
        await second.locator('[data-sfield="needs"]').check();
        const linked = await until(async() => {
            const d = await doc();
            return d && d.scripts[1] && d.scripts[1].needs && d;
        });
        check('a ticked box goes into needs', JSON.stringify(linked && linked.scripts[1].needs) === '["s1"]',
            JSON.stringify(linked));
        await page.locator('fieldset.ed-script').nth(1).locator('[data-sfield="needs"]').uncheck();
        await until(async() => {
            const d = await doc();
            return d && d.scripts[1] && !d.scripts[1].needs;
        });
        check('an empty needs leaves the field out', !('needs' in (await doc()).scripts[1]));
        await page.locator('fieldset.ed-script').nth(1).locator('[data-act="delscript"]').click();
        await until(async() => (await page.locator('fieldset.ed-script').count()) === 1);

        // The prompt for a neural network (§7.8): a large window, the prompt on one tab, the answer and its review on the other.
        await page.locator('[data-act="checksprompt"]').click();
        const dialog = page.locator('dialog.ed-prompt-dialog');
        await until(async() => (await dialog.count()) === 1);
        await dialog.locator('[data-prompt-task]').fill('на PC2 работает nginx');
        const prompt = await dialog.locator('[data-prompt-text]').inputValue();
        check('the prompt carries the lab, its scripts and the task', /Ты помогаешь преподавателю/.test(prompt)
            && /"name": "PC2"/.test(prompt) && /"scripts": true/.test(prompt) && /"id": "s1"/.test(prompt)
            && /на PC2 работает nginx/.test(prompt) && !/\[\[(LAB|CHECKS|TASK)\]\]/.test(prompt) && !/<!--/.test(prompt),
            prompt.slice(0, 200));
        const box = await dialog.boundingBox();
        const view = page.viewportSize();
        check('the window takes most of the screen', box && box.width > view.width * 0.8 && box.height > view.height * 0.6,
            JSON.stringify(box));
        await dialog.locator('[data-prompt-tab="answer"]').first().click();
        const answerArea = dialog.locator('[data-prompt-answer]');
        await answerArea.fill('вот: {"scripts": 1}');
        check('an answer without scripts is refused',
            /не JSON со списком скриптов/.test(await dialog.locator('[data-answer-status]').innerText())
            && await dialog.locator('[data-prompt-apply]').isDisabled());
        await answerArea.fill('Готово:\n```json\n{"scripts": [{"id": "web", "title": "nginx", "node": "PC2", "shell": "sh",'
            + ' "run": "systemctl is-active nginx", "expect": {"match": "^active$"}},'
            + ' {"id": "far", "title": "Далёкий", "node": "PC9", "run": "true", "needs": ["nope"]}]}\n```');
        const cards = dialog.locator('[data-answer-script]');
        check('each script of the answer is a card with its code and conditions', (await cards.count()) === 2
            && /systemctl is-active nginx/.test(await cards.nth(0).locator('pre').innerText())
            && /\^active\$/.test(await cards.nth(0).innerText()), await dialog.locator('[data-answer-list]').innerText());
        check('...and the editor tells at once what is wrong', /нет устройства PC9/.test(await cards.nth(1).innerText())
            && /needs nope/.test(await cards.nth(1).innerText()), await cards.nth(1).innerText());
        await dialog.locator('[data-prompt-validate]').click();
        await until(async() => /Ошибок у менеджера: 1/.test(await dialog.locator('[data-prompt-checked]').innerText()));
        check('the lab manager checks the answer before it goes into the lab',
            (await cards.nth(1).innerText()).match(/PC9/g).length === 2 && (await doc()).scripts[0].id === 's1',
            await cards.nth(1).innerText());
        await page.screenshot({path: path.join(SHOTS, 'editor-prompt-answer.png')});
        await dialog.locator('[data-cancel]').click();
        await page.locator('[data-act="checksanswer"]').click();
        await until(async() => (await dialog.count()) === 1);
        check('the answer is kept for the next opening, on its own tab',
            /"id": "far"/.test(await answerArea.inputValue()) && await dialog.locator('[data-pane="answer"]').isVisible());
        await answerArea.fill('[{"id": "web", "title": "nginx", "node": "PC2", "shell": "sh", "run": "systemctl is-active nginx"}]');
        await dialog.locator('[data-prompt-apply]').click();
        const answered = await until(async() => {
            const d = await doc();
            const closed = (await page.locator('dialog.ed-prompt-dialog').count()) === 0;
            return closed && d && d.scripts && d.scripts[0].id === 'web' && d;
        });
        check('the answer replaces the scripts of the lab', !!answered && answered.scripts.length === 1
            && (await page.locator('fieldset.ed-script legend').innerText()) === 'nginx', JSON.stringify(answered));
        await page.locator('[data-act="delscript"]').click();
        await until(async() => (await page.locator('[data-checks]').inputValue()) === '');
        check('deleting the last script leaves no document', (await page.locator('[data-checks]').inputValue()) === ''
            && (await page.locator('fieldset.ed-script').count()) === 0);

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
