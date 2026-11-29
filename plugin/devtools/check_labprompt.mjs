// Checks the pure functions of plugin/amd/src/labprompt.js without Moodle or a browser: the lab as the prompts for a neural
// network tell it ([[LAB]] of prompts/checks.*.md and prompts/setup.*.md) — the system of every device, its cabled
// interfaces with peers, segments and addresses, the names of interfaces in the guest where they are known, the network
// mechanism of a Linux guest — and the shell of a device by its system.
//
//   node plugin/devtools/check_labprompt.mjs        (Node 22; exit code 1 if a scenario fails)
import assert from 'node:assert/strict';
import {register} from 'node:module';

// amd/src imports its siblings as 'mod_gns3lab/<name>': point that prefix at the source directory.
const srcUrl = new URL('../plugin/amd/src/', import.meta.url).href;
register('data:text/javascript,' + encodeURIComponent(`
const src = ${JSON.stringify(srcUrl)};
export async function resolve(specifier, context, next) {
    if (specifier.startsWith('mod_gns3lab/')) {
        return {url: new URL(specifier.slice('mod_gns3lab/'.length) + '.js', src).href, shortCircuit: true, format: 'module'};
    }
    return next(specifier, context);
}
export async function load(url, context, next) {
    return next(url, url.startsWith(src) ? {...context, format: 'module'} : context);
}`));
const {promptLab, familyOf, shellOf, guestName, networkOf} = await import(srcUrl + 'labprompt.js');

let failed = 0;
const scenario = (name, fn) => {
    try {
        fn();
        console.log(`ok    ${name}`);
    } catch (e) {
        failed++;
        console.log(`FAIL  ${name}\n      ${String(e.message).split('\n').join('\n      ')}`);
    }
};

const ports = (n, format, perAdapter = 1, skip = null) => {
    const out = [];
    for (let a = 0; a < n; a++) {
        for (let p = 0; a !== skip && p < perAdapter; p++) {
            out.push({adapter: a, port: p, name: format.replace('{adapter}', a).replace('{port}', p)});
        }
    }
    return out;
};
const end = (node, adapter, port = 0) => ({node, adapter, port});
const LAB = {
    nodes: [
        {name: 'ISP', image: 'ISP', kind: 'qemu', category: 'router', os: null, uplink_port: 0,
            ports: ports(3, 'Ethernet{adapter}', 1, 0)},
        {name: 'R1', image: 'Cisco IOU L3', kind: 'iou', category: 'router', os: {family: 'ios'},
            ports: ports(2, 'Ethernet{adapter}/{port}', 4)},
        {name: 'GW', image: 'MikroTik', kind: 'qemu', category: 'router', guest: 'routeros',
            os: {family: 'routeros', name: 'MikroTik RouterOS 7'}, ports: ports(3, 'Ethernet{adapter}')},
        {name: 'PC1', image: 'Debian 12', kind: 'qemu', category: 'host', os: {family: 'linux', name: 'Debian 12 (bookworm)'},
            random_ifnames: true, ports: ports(2, 'Ethernet{adapter}')},
        {name: 'WIN', image: 'Windows 11', kind: 'qemu', category: 'host', os: {family: 'windows', name: 'Windows 11'},
            ports: ports(1, 'Ethernet{adapter}')},
        {name: 'BOX', image: 'Appliance', kind: 'qemu', category: 'server', os: null, ports: ports(1, 'Ethernet{adapter}')},
    ],
    links: [
        {a: end('ISP', 1), b: end('GW', 0)},
        {a: end('GW', 1), b: end('R1', 0, 1)},
        {a: end('R1', 1, 0), b: end('PC1', 0)},
        {a: end('GW', 2), b: end('WIN', 0)},
    ],
    segments: [
        {name: 'LAN', subnet: {fixed: '10.0.1.0/24'}, gateway: end('R1', 1, 0), members: [end('PC1', 0), {...end('PC1', 1), host: 50}],
            configure: 'manager'},
        {name: 'OFFICE', subnet: {fixed: '192.168.5.0/24'}, vlan: {fixed: 20}, members: [end('WIN', 0)], configure: 'student'},
    ],
};

scenario('the family of a device: the catalog, else its kind or guest', () => {
    assert.equal(familyOf({kind: 'qemu', os: {family: 'windows'}}), 'windows');
    assert.equal(familyOf({kind: 'iou'}), 'ios');
    assert.equal(familyOf({kind: 'vpcs'}), 'vpcs');
    assert.equal(familyOf({kind: 'qemu', guest: 'routeros'}), 'routeros');
    assert.equal(familyOf({kind: 'qemu', os: {family: 'bsd'}}), null);
    assert.equal(familyOf({kind: 'qemu'}), null);
    assert.equal(familyOf(null), null);
});

scenario('the shell of a device by its system', () => {
    assert.equal(shellOf({kind: 'qemu', os: {family: 'windows'}}), 'powershell');
    assert.equal(shellOf({kind: 'qemu', guest: 'routeros'}), 'routeros');
    assert.equal(shellOf({kind: 'qemu', os: {family: 'linux'}}), 'sh');
    assert.equal(shellOf({kind: 'qemu'}), 'sh');
});

scenario('names in the guest: IOS as GNS3, RouterOS ether from 1, Linux and Windows unknown', () => {
    assert.equal(guestName('ios', 1, 'Ethernet1/0'), 'Ethernet1/0');
    assert.equal(guestName('routeros', 0, 'Ethernet0'), 'ether1');
    assert.equal(guestName('linux', 0, 'Ethernet0'), null);
    assert.equal(guestName('windows', 0, 'Ethernet0'), null);
    assert.equal(guestName('vpcs', 0, 'Ethernet0'), null);
});

const out = promptLab(LAB, n => ({scripts: n.kind === 'qemu' && n.uplink_port === undefined}));
const by = new Map(out.nodes.map(n => [n.name, n]));

scenario('every device keeps its order, image, system and the fields of its block', () => {
    assert.deepEqual(out.nodes.map(n => n.name), ['ISP', 'R1', 'GW', 'PC1', 'WIN', 'BOX']);
    assert.deepEqual(by.get('PC1').os, {family: 'linux', name: 'Debian 12 (bookworm)'});
    assert.deepEqual(by.get('R1').os, {family: 'ios'});
    assert.equal(by.get('BOX').os, null);
    assert.equal(by.get('PC1').scripts, true);
    assert.equal(by.get('PC1').random_ifnames, true);
    assert.equal('random_ifnames' in by.get('WIN'), false);
});

scenario('interfaces: only cabled or segment ports, with the peer and the name in the guest', () => {
    assert.deepEqual(by.get('GW').interfaces, [
        {port: 'Ethernet0', adapter: 0, guest: 'ether1', peer: 'ISP Ethernet1'},
        {port: 'Ethernet1', adapter: 1, guest: 'ether2', peer: 'R1 Ethernet0/1'},
        {port: 'Ethernet2', adapter: 2, guest: 'ether3', peer: 'WIN Ethernet0'},
    ]);
    assert.deepEqual(by.get('R1').interfaces.map(i => [i.port, i.guest, i.peer]),
        [['Ethernet0/1', 'Ethernet0/1', 'GW Ethernet1'], ['Ethernet1/0', 'Ethernet1/0', 'PC1 Ethernet0']]);
    assert.deepEqual(by.get('BOX').interfaces, [], 'a device without cables has no interfaces');
});

scenario('the provider is marked as the way to the Internet, without its external port', () => {
    assert.deepEqual(by.get('ISP').interfaces.map(i => i.adapter), [1]);
    assert.equal(by.get('ISP').internet, true);
    assert.equal('internet' in by.get('GW'), false);
});

scenario('segment addresses by the plan: gateway last, members from .1, a fixed host keeps its number', () => {
    assert.deepEqual(by.get('PC1').interfaces, [
        {port: 'Ethernet0', adapter: 0, peer: 'R1 Ethernet1/0', segment: 'LAN', address: '10.0.1.1/24'},
        {port: 'Ethernet1', adapter: 1, peer: null, segment: 'LAN', address: '10.0.1.50/24'},
    ]);
    assert.equal(by.get('R1').interfaces[1].address, '10.0.1.254/24');
    assert.deepEqual(out.segments[0], {name: 'LAN', subnet: '10.0.1.0/24', configure: 'manager',
        gateway: {port: 'R1 Ethernet1/0', ip: '10.0.1.254/24'},
        members: [{port: 'PC1 Ethernet0', ip: '10.0.1.1/24'}, {port: 'PC1 Ethernet1', ip: '10.0.1.50/24'}]});
    assert.deepEqual(out.segments[1], {name: 'OFFICE', subnet: '192.168.5.0/24', vlan: 20, configure: 'student',
        members: [{port: 'WIN Ethernet0', ip: '192.168.5.1/24'}]});
    assert.deepEqual(by.get('WIN').interfaces[0], {port: 'Ethernet0', adapter: 0, peer: 'GW Ethernet2', segment: 'OFFICE',
        address: '192.168.5.1/24'});
});

scenario('a segment without a fixed subnet gives no addresses', () => {
    const lab = {...LAB, segments: [{name: 'AUTO', subnet: {auto: true}, members: [end('PC1', 0)]}]};
    const pc = promptLab(lab).nodes.find(n => n.name === 'PC1');
    assert.deepEqual(pc.interfaces[0], {port: 'Ethernet0', adapter: 0, peer: 'R1 Ethernet1/0', segment: 'AUTO'});
});

scenario('a lab without segments has no "segments"; a catalog lab without ports names ports "adapter/port"', () => {
    const lab = promptLab({nodes: [{name: 'A', kind: 'qemu'}, {name: 'B', kind: 'qemu'}], links: [{a: end('A', 0), b: end('B', 1)}]});
    assert.equal('segments' in lab, false);
    assert.deepEqual(lab.nodes[0].interfaces, [{port: '0/0', adapter: 0, peer: 'B 1/0'}]);
    assert.deepEqual(lab.nodes[1].interfaces, [{port: '1/0', adapter: 1, peer: 'A 0/0'}]);
});

scenario('the network mechanism of a Linux guest goes into its system; other systems and unknown values do not', () => {
    assert.equal(networkOf({net_config: 'ifupdown'}), 'ifupdown');
    assert.equal(networkOf({net_config: 'routeros'}), null); // RouterOS is its family already
    assert.equal(networkOf({net_config: 'template'}), null);
    assert.equal(networkOf({}), null);
    const nodes = [
        {name: 'PC1', kind: 'qemu', os: {family: 'linux', name: 'Debian 13'}, net_config: 'ifupdown'},
        {name: 'PC2', kind: 'qemu', os: {family: 'linux'}, net_config: 'networkmanager'},
        {name: 'PC3', kind: 'qemu', os: null, net_config: 'netplan'}, // an older manager without `os`
        {name: 'GW', kind: 'qemu', guest: 'routeros', os: {family: 'routeros'}, net_config: 'routeros'},
        {name: 'WIN', kind: 'qemu', os: {family: 'windows'}, net_config: 'ifupdown'}, // a catalog the manager refuses
        {name: 'BOX', kind: 'qemu', os: null},
    ];
    const by = new Map(promptLab({nodes, links: []}).nodes.map(n => [n.name, n]));
    assert.deepEqual(by.get('PC1').os, {family: 'linux', name: 'Debian 13', network: 'ifupdown'});
    assert.deepEqual(by.get('PC2').os, {family: 'linux', network: 'networkmanager'});
    assert.deepEqual(by.get('PC3').os, {family: 'linux', network: 'netplan'});
    assert.deepEqual(by.get('GW').os, {family: 'routeros'});
    assert.deepEqual(by.get('WIN').os, {family: 'windows'});
    assert.equal(by.get('BOX').os, null);
    assert.equal(shellOf(nodes[2]), 'sh');
});

scenario('broken input does not throw', () => {
    assert.deepEqual(promptLab({}), {nodes: []});
    assert.deepEqual(promptLab({nodes: [{name: 'A'}], links: [null, {a: 'x', b: 'y'}], segments: [null, 'x']}).nodes[0].interfaces, []);
});

if (failed) {
    console.log(`${failed} scenario(s) failed`);
    process.exit(1);
}
