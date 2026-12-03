// Exercise the real xterm.js parser and console connection without Moodle or a browser.
import assert from 'node:assert/strict';
import {register} from 'node:module';

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(name, context, next) {
    if (name === 'core/ajax') {
        return {url: 'data:text/javascript,export default {}', shortCircuit: true};
    }
    if (name === 'mod_gns3lab/seat') {
        return {url: 'data:text/javascript,export const tabId = () => "test", reportRefusal = () => {}', shortCircuit: true};
    }
    return next(name, context);
}`));

const {ConsoleConnection} = await import('../plugin/amd/src/console.js');
const {Terminal} = (await import('../plugin/amd/src/xterm.js')).default;

class Socket {
    static OPEN = 1;
    readyState = Socket.OPEN;
    sent = [];

    constructor(url) {
        this.url = new URL(url);
    }

    send(data) {
        this.sent.push(typeof data === 'string' ? data : JSON.parse(new TextDecoder().decode(data)));
    }

    close() {
        this.readyState = 3;
    }

    output(text) {
        this.onmessage({data: new TextEncoder().encode(text).buffer});
    }

    marker(data) {
        this.onmessage({data});
    }
}

globalThis.WebSocket = Socket;
const query = '\x1b[6n\x1b[?6n\x1bP$qm\x1b\\\x1bP$qinvalid\u009c';

async function check(readonly, scenario) {
    const term = new Terminal({cols: 91, rows: 24});
    const conn = new ConsoleConnection({
        cmid: 1, userid: 0, nodeId: 'node', term,
        strings: {consoleconnected: 'Connected'},
        onState: () => {},
        api: () => [Promise.resolve({ticket: 'test', gatewayurl: 'ws://example.test', readonly})],
    });
    try {
        await conn.connect();
        assert.equal(conn.ws.url.searchParams.get('terminal'), '2');
        assert.equal(conn.ws.url.searchParams.get('history'), '1');
        conn.ws.onopen();
        conn.ws.sent.length = 0; // Ignore the initial terminal size.
        await scenario(conn.ws, term, () => new Promise(resolve => term.write('', resolve)));
    } finally {
        conn.close();
        term.dispose();
    }
}

await check(false, async(ws, term, settled) => {
    ws.marker('terminal-2');
    ws.marker('history');
    ws.output('old login: ' + query + '\x1b[?1004h\x1b[6');
    ws.output('n'); // A cut between history and live output must not form a cursor query.
    await settled();
    assert.deepEqual(ws.sent, []);
    assert.equal(term.options.disableStdin, false);
    ws.output(query);
    await settled();
    assert.equal(ws.sent.length, 4);
    assert.match(ws.sent[0].reply, /^\x1b\[\d+;\d+R$/);
    assert.match(ws.sent[1].reply, /^\x1b\[\?\d+;\d+R$/);
    assert.deepEqual(ws.sent.slice(2), [{reply: '\x1bP1$r0m\x1b\\'}, {reply: '\x1bP0$r\x1b\\'}]);
    term.input('\x1b[1;2R', true); // Shift+F3 can have the same bytes as a cursor report.
    term.input('abc', true);
    assert.deepEqual(ws.sent.slice(4), ['\x1b[1;2R', 'abc']);
});

for (const negotiated of [true, false]) {
    await check(false, async(ws, term, settled) => {
        if (negotiated) ws.marker('terminal-2');
        // systemd 257 writes two cursor queries to measure the serial viewport. The transport may
        // deliver them together with a login prompt the first time the console is opened.
        ws.output('boot\r\n\x1b[6n\x1b[327');
        ws.output('66;32766H\x1b[6');
        ws.output('nDebian login: ');
        await settled();
        term.input('\r', true);
        assert.deepEqual(ws.sent, ['\r']);
        const buffer = term.buffer.active;
        const lines = Array.from({length: buffer.length}, (_, row) => buffer.getLine(row).translateToString(true));
        assert.ok(lines.some(line => line.trimEnd() === 'Debian login:'), JSON.stringify(lines));
        ws.sent.length = 0;
        // A lone cursor query is not the probe, even if there is no next frame.
        ws.output('\x1b[6n');
        await new Promise(resolve => setTimeout(resolve, 60));
        await settled();
        assert.equal(ws.sent.length, 1);
        assert.match(negotiated ? ws.sent[0].reply : ws.sent[0], /^\x1b\[\d+;\d+R$/);
    });
}

await check(true, async(ws, term, settled) => {
    ws.marker('terminal-2');
    ws.marker('history');
    ws.output(query);
    ws.output(query);
    await settled();
    assert.deepEqual(ws.sent, []);
    assert.equal(term.options.disableStdin, true);
});

console.log('Terminal history, live reports, keyboard input, readonly and legacy gateway OK');
