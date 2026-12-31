'use strict';
// Run after build.js. Use the same browser as check_canvas.js.
const {chromium} = require('playwright');
const {spawn} = require('child_process');
const assert = require('assert/strict');
const path = require('path');

async function scenario(browser, base, width) {
    const page = await browser.newPage({viewport: {width, height: width < 500 ? 844 : 768},
        colorScheme: width < 500 ? 'dark' : 'light'});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.setDefaultTimeout(6000);
    const get = q => page.locator(q).first();
    const click = q => get(q).click();
    const shot = key => page.screenshot({path: path.join(__dirname, 'dist', 'focus-' + width + key + '.png')});
    const panel = get('[data-region="focusPanel"]');
    const rows = get('[data-region="focusRows"]');
    const layer = n => click('[data-layer="l' + n + '"]');
    const option = key => click('[data-option="' + key + '"]');
    await page.goto(base + '/index.ru.html?fast' + (process.argv.includes('--min') ? '&min' : ''));
    await click('[data-region="start"]');
    await get('[data-region="status"]').filter({hasText: 'Лаба работает'}).waitFor({timeout: 15000});
    await page.waitForTimeout(1400);
    await layer(3);
    const subnet = '.subnet-object[data-subnet="10.1.10.0/24"]';
    await get(subnet).waitFor();
    await page.waitForTimeout(500);
    assert.equal(await get(subnet + ' .subnet-info text').textContent(), '3');
    await get(subnet + ' rect').hover();
    assert.equal(await page.locator('.subnet-edge.preview-edge').count(), 3);
    await click(subnet + ' rect');
    assert.match(await rows.innerText(), /Gi0\/2\.10/);
    await shot('ip');
    await click('[data-network="10.1.10.0/24"][data-endpoint*="Gi0/2.10"]');
    await click('[data-show="l2"]');
    assert.match(await rows.innerText(), /VLAN 10/);
    assert.doesNotMatch(await rows.innerText(), /VLAN 99/);
    assert.ok(await page.locator('.l2-path.on .port-name:visible').count());
    await option('stp');
    assert.match(await rows.innerText(), /STP/);
    await shot('vlan');
    await click('[data-show="l1"]');
    assert.match(await rows.innerText(), /R2 Gi0\/2 ↔ SW1 e0\/0/i);
    await click('[data-show="l3"]');
    assert.match(await rows.innerText(), /10\.1\.10\.1\/24/);
    await click('[data-region="focusClose"]');
    await option('ports');
    assert.ok(await page.locator('[data-member]:visible').count());
    await option('ospf');
    assert.ok(await page.locator('.study-overlay .peer').count());
    await option('ospf');
    const pc = '.node[data-node$="000007"] .ico';
    await click(pc);
    await get('[data-region="pathTarget"]').selectOption('10.1.10.12');
    assert.match(await rows.innerText(), /PC1 → PC2 ✓/);
    assert.match(await rows.innerText(), /PC2 → PC1 ✓/);
    await shot('path');
    await click('[data-region="focusTitle"]');
    assert.equal(await rows.isVisible(), false);
    await click('[data-region="focusTitle"]');
    await get('[data-region="pathTarget"]').selectOption('10.2.20.5');
    assert.match(await rows.innerText(), /PC1 → R2/);
    assert.equal(await page.locator('.out-path').count(), 1);
    const box = await panel.boundingBox();
    assert.ok(box.x >= 0 && box.x + box.width <= width);
    await layer(1);
    assert.equal(await get('[data-region="pathTarget"]').isVisible(), false);
    assert.deepEqual(errors, []);
    await page.close();
    console.log('PASS  cross-layer focus, port labels, STP, OSPF and paths at ' + width);
}

(async() => {
    const port = 18154, base = 'http://127.0.0.1:' + port;
    const server = spawn(process.execPath, [path.join(__dirname, 'server.js'), port], {stdio: 'ignore'});
    const browser = await chromium.launch({executablePath: process.env.CHROMIUM_BIN || '/usr/bin/chromium'});
    try {
        for (const width of [1366, 390]) await scenario(browser, base, width);
    } finally {
        await browser.close();
        server.kill();
    }
})().catch(e => { console.error(e); process.exitCode = 1; });
