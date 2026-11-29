'use strict';
/**
 * Checks the card of the image in the node card (manager CONTRACTS §2.6) in Chromium: the default accounts of the image
 * and a word about its system, as lab_definition::to_topology puts them into the reference topology.
 *
 * index.<lang>.card.html: R1 has an account without a password, with a note, and a text in two languages; SRV1 has two
 * accounts and one text for every language; PC1 has no card. The card stays on the live topology of a running lab
 * (lab.js loadLive), the language of the page picks the text, and nothing of it is taken as markup.
 *
 *   cd plugin/devtools/ui-harness && npm install && node check_imagecard.js [--min] [--shots=DIR]
 *
 * --min runs the minified modules of plugin/amd/build instead of amd/src; --shots writes screenshots of the cards.
 * Playwright with Chromium must be installed (require('playwright')). The exit code is the number of failed checks.
 */
const {execFileSync, spawn} = require('child_process');
const http = require('http');
const path = require('path');
const {chromium} = require('playwright');

const PORT = 18133;
const BASE = `http://127.0.0.1:${PORT}`;
const MIN = process.argv.includes('--min');
const SHOTS = (process.argv.find(a => a.startsWith('--shots=')) || '').slice(8);

let failed = 0;
const check = (name, ok, detail = '') => {
    console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail && !ok ? '  ' + detail : ''}`);
    if (!ok) {
        failed++;
    }
};
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

const get = url => new Promise((resolve, reject) => {
    http.get(url, res => {
        res.resume();
        resolve(res.statusCode);
    }).on('error', reject);
});

/**
 * Makes the stage of the page reachable as window.canvasStage (as check_routes.js does): the next view change sets it.
 *
 * @param {Page} page page
 */
async function grabStage(page) {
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
 * Opens the card of a node by its name, as a click on it does.
 *
 * @param {Page} page page
 * @param {string} name node name
 * @returns {Promise<string>} the text of the card
 */
async function card(page, name) {
    await page.evaluate(n => {
        const s = window.canvasStage, node = [...s.model.nodes.values()].find(x => x.name === n);
        s.select({kind: 'node', id: node.id});
        s.call('details', s.sel);
    }, name);
    await page.locator('.object-drawer.open .object-card').waitFor();
    await sleep(300);
    return page.locator('.object-card').innerText();
}

(async() => {
    execFileSync(process.execPath, [path.join(__dirname, 'build.js')], {cwd: __dirname, stdio: 'ignore'});
    const server = spawn(process.execPath, [path.join(__dirname, 'server.js'), PORT], {stdio: 'ignore'});
    const browser = await chromium.launch();
    try {
        for (let i = 0; i < 100 && await get(`${BASE}/gw/stats`).catch(() => 0) !== 200; i++) {
            await sleep(100);
        }
        const problems = [];
        const page = await browser.newPage({viewport: {width: 1440, height: 900}});
        page.on('pageerror', e => problems.push(String(e)));
        await page.goto(`${BASE}/index.en.card.html?fast${MIN ? '&min' : ''}`);
        await page.locator('.node').first().waitFor();
        await grabStage(page);

        let text = await card(page, 'R1');
        check('R1: the default login with the account of the image', /Default login/.test(text) && /admin/.test(text), text);
        check('R1: an empty password reads as none', /\(no password\)/.test(text));
        check('R1: the note of the account in the language of the page', /asks for a new password/.test(text)
            && !/попросит/.test(text));
        check('R1: the word about the system, one paragraph per line', /About the system/.test(text)
            && await page.locator('.object-card .card-about p').count() === 2);
        if (SHOTS) {
            await page.locator('.object-card .card-login').scrollIntoViewIfNeeded();
            await page.locator('.object-drawer').screenshot({path: path.join(SHOTS, 'card-r1-en.png')});
        }

        text = await card(page, 'SRV1');
        check('SRV1: two accounts and their passwords', /root/.test(text) && /gns3/.test(text) && /student/.test(text));
        check('SRV1: a password is text, not markup', await page.locator('.object-card .card-login td', {hasText: '<student>'}).count() === 1);
        check('SRV1: one text for every language', /oldest Linux distributions/.test(text));

        text = await card(page, 'PC1');
        check('PC1: no card of the image', !/Default login|About the system/.test(text));

        // The running lab: the live topology of the slot knows no catalog, the card comes from the reference by node name.
        await page.locator('[data-region="start"]').click();
        await page.locator('[data-region="status"]', {hasText: 'The lab is running'}).waitFor({timeout: 15000});
        await sleep(800);
        text = await card(page, 'R1');
        check('a running lab keeps the card', /admin/.test(text) && /RouterOS is the router/.test(text), text);

        const ru = await browser.newPage({viewport: {width: 420, height: 860}, colorScheme: 'dark'});
        ru.on('pageerror', e => problems.push(String(e)));
        await ru.goto(`${BASE}/index.ru.card.html?fast${MIN ? '&min' : ''}`);
        await ru.locator('.node').first().waitFor();
        await grabStage(ru);
        text = await card(ru, 'R1');
        check('ru: the Russian texts', /Вход по умолчанию/.test(text) && /попросит задать новый пароль/.test(text)
            && /RouterOS — операционная система/.test(text) && /\(без пароля\)/.test(text), text);
        if (SHOTS) {
            await ru.locator('.object-card .card-login').scrollIntoViewIfNeeded();
            await ru.screenshot({path: path.join(SHOTS, 'card-r1-ru-phone-dark.png')});
        }
        check('no errors on the pages', problems.length === 0, problems.join(' | '));
    } catch (e) {
        check('the scenario ran to the end', false, String(e && e.stack || e));
    } finally {
        await browser.close();
        server.kill();
    }
    process.exit(failed);
})();
