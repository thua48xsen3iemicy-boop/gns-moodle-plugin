'use strict';

// Mobile terminal input against a simulated Telnet console. Run with --min to exercise the Moodle build.
const assert = require('node:assert/strict');
const {execFileSync, spawn} = require('node:child_process');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

const port = 18142;
const base = `http://127.0.0.1:${port}`;
const nodeId = JSON.parse(readFileSync(path.join(__dirname, '../../plugin/demo/ospf-multi-area.gns3'), 'utf8'))
    .topology.nodes.find(node => node.name === 'R1').node_id;

async function ready() {
    for (let i = 0; i < 100; i++) {
        if (await fetch(`${base}/gw/stats`).then(r => r.ok, () => false)) return;
        await new Promise(resolve => setTimeout(resolve, 50));
    }
    throw new Error('Harness server did not start');
}

async function openTerminal(page, context) {
    await page.locator('[data-region="start"]').tap();
    await page.locator('[data-region="status"]', {hasText: 'The lab is running'}).waitFor();
    const node = page.locator(`.node[data-node="${nodeId}"].st-started`);
    const cdp = await context.newCDPSession(page);
    const touch = (type, box) => cdp.send('Input.dispatchTouchEvent', {
        type, touchPoints: box ? [{x: box.x + box.width / 2, y: box.y + box.height / 2}] : [],
    });
    await touch('touchStart', await node.locator('circle.halo').boundingBox());
    const wheel = page.locator('[data-region="radial"]');
    await wheel.getByText('Console', {exact: true}).waitFor();
    await touch('touchEnd');
    await wheel.locator('.wedge:not(.off)', {hasText: 'Console'}).dispatchEvent('click');
    const viewport = page.locator('.dive .xterm-screen');
    await viewport.tap().catch(async error => {
        const state = await page.evaluate(() => ({
            width: innerWidth, mobile: matchMedia('(max-width: 760px)').matches,
            dive: document.querySelector('[data-region="dive"]').hidden,
            terminals: document.querySelectorAll('.xterm').length,
            toast: document.querySelector('[data-region="toast"]').textContent,
        }));
        throw new Error(JSON.stringify(state), {cause: error});
    });
    return cdp;
}

async function main() {
    execFileSync(process.execPath, [path.join(__dirname, 'build.js')], {cwd: __dirname, stdio: 'inherit'});
    const server = spawn(process.execPath, [path.join(__dirname, 'server.js'), port], {stdio: 'ignore'});
    let browser;
    try {
        await ready();
        browser = await chromium.launch({executablePath: process.env.CHROMIUM_BIN || undefined});
        const context = await browser.newContext({viewport: {width: 390, height: 800}, hasTouch: true, isMobile: true});
        const page = await context.newPage();
        page.setDefaultTimeout(10000);
        page.on('pageerror', error => console.error(error));
        const frames = [];
        let socket;
        await page.routeWebSocket('**/gw/console/**', ws => {
            socket = ws;
            ws.onMessage(frame => { if (typeof frame === 'string') frames.push(frame); });
            // A size probe buffered on the serial connection can arrive with the first login prompt.
            ws.send(Buffer.from('\x1b[6n\x1b[32766;32766H'));
            ws.send(Buffer.from('\x1b[6nDebian login: '));
        });
        await page.goto(`${base}/index.en.html?fast${process.argv.includes('--min') ? '&min' : ''}`);
        const cdp = await openTerminal(page, context);
        const strip = page.locator('[data-region="keys"]');
        const input = page.locator('.dive .xterm-helper-textarea');
        const output = page.locator('.dive .xterm-rows');
        const arrow = glyph => strip.getByRole('button', {name: glyph, exact: true});
        const exactly = async(expected, action) => {
            const from = frames.length;
            await action();
            await new Promise(resolve => setTimeout(resolve, 100));
            assert.deepEqual(frames.slice(from), expected);
        };

        await output.filter({hasText: 'Debian login:'}).waitFor();
        await page.keyboard.press('Enter');
        await new Promise(resolve => setTimeout(resolve, 100));
        assert.deepEqual(frames, ['\r']);
        socket.send(Buffer.from('\r\ndebian:~$ '));
        await output.filter({hasText: 'debian:'}).waitFor();
        await exactly(['\x1b[A'], () => arrow('↑').tap());
        await exactly(['\x1b[B'], () => arrow('↓').evaluate(button => {
            const field = document.activeElement;
            button.dispatchEvent(new PointerEvent('pointerdown', {pointerType: 'touch', bubbles: true, cancelable: true}));
            field.blur();
            button.dispatchEvent(new MouseEvent('click', {bubbles: true, detail: 1}));
        }));
        assert.ok(await input.evaluate(field => document.activeElement === field));

        const ctrl = strip.getByRole('button', {name: /^Ctrl \(/});
        const alt = strip.getByRole('button', {name: /^Alt \(/});
        const background = button => button.evaluate(element => getComputedStyle(element).backgroundColor);
        const idleCtrl = await background(ctrl);
        const idleAlt = await background(alt);
        await exactly(['\x18', '\x17', '\t', '\x1b[A', '\x01'], async() => {
            await ctrl.tap();
            assert.equal(await ctrl.getAttribute('aria-pressed'), 'true');
            assert.notEqual(await background(ctrl), idleCtrl);
            await cdp.send('Input.insertText', {text: 'x'});
            await cdp.send('Input.insertText', {text: 'w'});
            await strip.getByRole('button', {name: 'Tab', exact: true}).tap();
            await arrow('↑').tap();
            assert.notEqual(await background(ctrl), idleCtrl);
            await cdp.send('Input.insertText', {text: 'a'});
        });
        await exactly(['\x1b\x18', '\x1bf', '\x1bb', 'x'], async() => {
            await alt.tap();
            assert.equal(await alt.getAttribute('aria-pressed'), 'true');
            assert.notEqual(await background(alt), idleAlt);
            await cdp.send('Input.insertText', {text: 'x'});
            await ctrl.tap();
            assert.equal(await ctrl.getAttribute('aria-pressed'), 'false');
            assert.equal(await background(ctrl), idleCtrl);
            await cdp.send('Input.insertText', {text: 'f'});
            await cdp.send('Input.insertText', {text: 'b'});
            await alt.tap();
            assert.equal(await alt.getAttribute('aria-pressed'), 'false');
            assert.equal(await background(alt), idleAlt);
            await cdp.send('Input.insertText', {text: 'x'});
        });

        await exactly(['x', '\x7f', '\x7f', '\r'], () => input.evaluate(field => {
            // A soft keyboard can send a 229 keydown followed by a native edit, without a useful keypress.
            const imeKey = type => new KeyboardEvent(type, {key: 'Unidentified', keyCode: 229, bubbles: true});
            field.dispatchEvent(imeKey('keydown'));
            field.dispatchEvent(new InputEvent('input', {inputType: 'insertText', data: 'x', composed: true, bubbles: true}));
            field.dispatchEvent(imeKey('keyup'));
            for (const cancelable of [true, false]) {
                const edit = {inputType: 'deleteContentBackward', composed: true, bubbles: true};
                if (field.dispatchEvent(new InputEvent('beforeinput', {...edit, cancelable}))) {
                    field.value = '';
                    field.dispatchEvent(new InputEvent('input', edit));
                }
            }
            field.dispatchEvent(imeKey('keydown'));
            field.dispatchEvent(new InputEvent('beforeinput', {inputType: 'insertLineBreak', bubbles: true, cancelable: true}));
            field.dispatchEvent(imeKey('keyup'));
        }));
        assert.ok(await input.evaluate(field => field.value.length > 0));
        await exactly(['字'], async() => {
            await cdp.send('Input.imeSetComposition', {text: '字', selectionStart: 1, selectionEnd: 1});
            await cdp.send('Input.insertText', {text: '字'});
        });

        // Full-screen programs can request application cursor keys. Returning to the shell restores normal arrows.
        socket.send(Buffer.from('\x1b[?1049h\x1b[?1hGNU nano'));
        await output.filter({hasText: 'GNU nano'}).waitFor();
        await exactly(['\x1bOD', '\x1bOC', '\x1bOA', '\x1bOB'], async() => {
            for (const glyph of ['←', '→', '↑', '↓']) await arrow(glyph).tap();
        });
        assert.ok(await input.evaluate(field => document.activeElement === field));
        await exactly(['z', '\x7f'], async() => {
            await page.keyboard.type('z');
            await page.keyboard.press('Backspace');
        });
        socket.send(Buffer.from('\x1b[?1l\x1b[?1049l\r\nBack in shell'));
        await output.filter({hasText: 'Back in shell'}).waitFor();
        await exactly(['\x1b[D'], () => arrow('←').tap());

        const compose = text => cdp.send('Input.imeSetComposition', {
            text, selectionStart: text.length, selectionEnd: text.length,
        });
        await exactly(['draft', '\x1b[A', 'z', '\x1b[B', 'n'], async() => {
            await compose('draft');
            await arrow('↑').tap();
            await cdp.send('Input.insertText', {text: 'z'});
            await arrow('↓').tap();
            await cdp.send('Input.insertText', {text: 'n'});
        });
        await exactly(['\x18', '\x1bf'], async() => {
            await input.blur();
            await ctrl.tap();
            assert.ok(await input.evaluate(field => document.activeElement === field));
            await compose('x');
            await cdp.send('Input.insertText', {text: 'x'});
            await ctrl.tap();
            await alt.tap();
            await compose('f');
            await cdp.send('Input.insertText', {text: 'f'});
            await alt.tap();
        });
        await exactly(['\x1b[B', 'z'], async() => {
            await input.blur();
            await arrow('↓').tap();
            assert.ok(await input.evaluate(field => document.activeElement === field));
            await cdp.send('Input.insertText', {text: 'z'});
        });
        for (const [modifier, text, sequence] of [[ctrl, 'x', '\x18'], [alt, 'f', '\x1bf']]) {
            await exactly([sequence, 'z'], async() => {
                const box = await modifier.boundingBox();
                await cdp.send('Input.dispatchTouchEvent', {
                    type: 'touchStart', touchPoints: [{x: box.x + box.width / 2, y: box.y + box.height / 2}],
                });
                assert.equal(await modifier.getAttribute('aria-pressed'), 'true');
                await compose(text);
                await cdp.send('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []});
                assert.equal(await modifier.getAttribute('aria-pressed'), 'false');
                await cdp.send('Input.insertText', {text: 'z'});
            });
        }
        await exactly(['sample-secret', '\r'], async() => {
            socket.send(Buffer.from('\r\nPassword: '));
            await output.filter({hasText: 'Password:'}).waitFor();
            await compose('sample-secret');
            assert.ok(await page.locator('.dive .composition-view').isHidden());
            await cdp.send('Input.insertText', {text: 'sample-secret'});
            await page.keyboard.press('Enter');
            assert.ok(!(await output.innerText()).includes('sample-secret'));
        });
    } finally {
        await browser?.close();
        server.kill();
    }
    console.log('Mobile terminal sticky modifiers, touch arrows, software keyboard edits and hardware keys OK');
}

main().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
