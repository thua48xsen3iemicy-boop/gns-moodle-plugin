// This file is part of Moodle - https://moodle.org/
//
// Moodle is free software: you can redistribute it and/or modify
// it under the terms of the GNU General Public License as published by
// the Free Software Foundation, either version 3 of the License, or
// (at your option) any later version.
//
// Moodle is distributed in the hope that it will be useful,
// but WITHOUT ANY WARRANTY; without even the implied warranty of
// MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
// GNU General Public License for more details.
//
// You should have received a copy of the GNU General Public License
// along with Moodle.  If not, see <https://www.gnu.org/licenses/>.

/**
 * Model of a lab: the .gns3 topology as plain objects, and small helpers shared by the student interface modules.
 *
 * @module     mod_gns3lab/model
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */

/**
 * Escapes text for HTML. Everything that comes from a .gns3 file or from the lab manager goes through it.
 *
 * @param {*} s value
 * @returns {string}
 */
export const esc = s => String(s === null || s === undefined ? '' : s)
    .replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

/**
 * Natural order: Gi0/2 before Gi0/10.
 *
 * @param {*} a first
 * @param {*} b second
 * @returns {number}
 */
export const natSort = (a, b) => String(a).localeCompare(String(b), undefined, {numeric: true});

/**
 * Limits a number to a range.
 *
 * @param {number} v value
 * @param {number} a lowest
 * @param {number} b highest
 * @returns {number}
 */
export const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

/**
 * Icons a lab may give a node instead of the one of its category (lab_definition::ICONS).
 *
 * @type {string[]}
 */
export const ICONS = ['router', 'switch', 'pc', 'server', 'firewall', 'cloud', 'hypervisor'];

/**
 * Category of a node, it chooses the icon: router, switch, pc, server, cloud, firewall, hypervisor.
 *
 * @param {object} n node of the model
 * @returns {string}
 */
export const catOf = n => {
    const s = (n.symbol || '').toLowerCase(), t = n.type;
    const img = String((n.props && (n.props.hda_disk_image || n.props.path || n.props.image)) || '');
    if (/proxmox|\bpve/i.test(s + ' ' + img)) {
        return 'hypervisor';
    }
    if (t === 'cloud' || t === 'nat' || /cloud|nat\b|nat\./.test(s)) {
        return 'cloud';
    }
    if (/firewall|asa/.test(s)) {
        return 'firewall';
    }
    if (['ethernet_switch', 'ethernet_hub', 'frame_relay_switch', 'atm_switch'].includes(t) || /switch|hub/.test(s)) {
        return 'switch';
    }
    if (/router/.test(s)) {
        return 'router';
    }
    if (t === 'vpcs' || /vpcs|computer|\bpc|laptop|workstation/.test(s)) {
        return 'pc';
    }
    return 'server';
};

/**
 * Operating system of a node when it is not what its type says: "routeros" for MikroTik, otherwise null.
 *
 * The lab manager names it (`guest` of the image catalog and of the live topology, CONTRACTS §2.6); in an uploaded
 * .gns3 the disk image of a QEMU node tells it (MikroTik CHR images: chr-7.x.img, mikrotik-*, routeros-*).
 *
 * @param {object} n node of the .gns3
 * @returns {string|null}
 */
export const guestOf = n => {
    if (n.guest === 'routeros') {
        return 'routeros';
    }
    const img = String((n.properties && n.properties.hda_disk_image) || '');
    return n.node_type === 'qemu' && /(^|[^a-z])(chr|mikrotik|routeros)([^a-z]|$)/i.test(img) ? 'routeros' : null;
};

/**
 * A text of the image catalog in the language of the page (manager CONTRACTS §2.6): one string for every language, or
 * {Moodle language code: string}. The language of the page first ("pt-br" is "pt_br"), then its base language, then
 * English, then whichever there is.
 *
 * @param {*} value string or object from the catalog
 * @param {string} [lang] language of the page, the lang of the document by default
 * @returns {string} the text, '' when there is none
 */
export const localText = (value, lang) => {
    if (typeof value === 'string') {
        return value.trim();
    }
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
        return '';
    }
    const page = String(lang ?? (typeof document === 'undefined' ? '' : document.documentElement.lang) ?? '')
        .toLowerCase().replace(/-/g, '_');
    const texts = Object.entries(value).filter(([, text]) => typeof text === 'string' && text.trim());
    for (const code of [page, page.split('_')[0], 'en']) {
        const hit = code && texts.find(([key]) => key === code);
        if (hit) {
            return hit[1].trim();
        }
    }
    return texts.length ? texts[0][1].trim() : '';
};

/**
 * Default accounts of the image of a node for its card (`credentials` of the image catalog, manager CONTRACTS §2.6).
 *
 * @param {object} n node of the reference topology
 * @returns {Array<{username: string, password: string, note: string}>} at most four, [] when the image names none
 */
export const credentialsOf = n => (Array.isArray(n.credentials) ? n.credentials : [])
    .filter(c => c && typeof c.username === 'string' && c.username && typeof c.password === 'string')
    .slice(0, 4)
    .map(c => ({username: c.username, password: c.password, note: localText(c.note)}));

/**
 * Name of a port for a link label.
 *
 * In the live topology of a session the properties are empty, but GNS3 returns ports with the device port names.
 *
 * @param {object} node node of the model
 * @param {number} adapter adapter number
 * @param {number} port port number
 * @returns {string}
 */
export const portName = (node, adapter, port) => {
    const gp = node.ports && node.ports.find(x => x.adapter_number === adapter && x.port_number === port);
    if (gp && (gp.short_name || gp.name)) {
        return gp.short_name || gp.name;
    }
    const pm = node.props && node.props.ports_mapping;
    if (Array.isArray(pm)) {
        const p = pm.find(x => x.port_number === port);
        if (p && p.name) {
            return p.name;
        }
    }
    if (node.type === 'ethernet_switch' || node.type === 'ethernet_hub') {
        return 'Ethernet' + port;
    }
    return adapter + '/' + port;
};

/**
 * Whether a node is a plain host (a PC or a server): its ports are named E0, E1, ... on the scheme.
 *
 * @param {object} node node of the model
 * @returns {boolean}
 */
/**
 * The node is the provider of the lab (ISP): the node with the external port, a GNS3 cloud or NAT, or a node drawn as a
 * cloud. A provider does not know the networks behind its client and needs no way back to them: it answers the address
 * a packet came from (NAT on the border router).
 *
 * @param {object} node node of the model
 * @returns {boolean}
 */
export const isProvider = node => !!node && (node.uplink === true || node.cat === 'cloud' || node.icon === 'cloud');

export const isHost = node => ['pc', 'server'].includes(node.cat) && !node.guest
    && !['iou', 'dynamips', 'ethernet_switch', 'ethernet_hub'].includes(node.type);

/**
 * Port name of a host as the scheme shows it: E and the number ("e0", "eth0", "Ethernet0" and "0/0" become "E0").
 * Other nodes and names of another form are kept as they are.
 *
 * @param {object} node node of the model
 * @param {string} text port name from the label, the port list or the fallback "adapter/port"
 * @param {number} adapter adapter number
 * @param {number} port port number
 * @returns {string}
 */
export const hostPort = (node, text, adapter, port) => {
    if (!isHost(node)) {
        return text;
    }
    const m = /^(?:e|eth|ethernet)\s*(\d+)$/i.exec(String(text).trim());
    if (m) {
        return 'E' + m[1];
    }
    return text === adapter + '/' + port && !port ? 'E' + adapter : text;
};

/**
 * Link filters of GNS3 as a list for the details card: {k: title, v: value, s: short form for a label}.
 *
 * @param {object} f filters object of a link
 * @returns {Array}
 */
export const fmtFilters = f => {
    const out = [];
    if (!f) {
        return out;
    }
    if (f.delay && f.delay.length) {
        const jitter = f.delay[1];
        out.push({
            k: 'Задержка', v: f.delay[0] + ' мс' + (jitter ? ' ± ' + jitter : ''),
            s: f.delay[0] + (jitter ? '±' + jitter : '') + ' мс',
        });
    }
    if (f.packet_loss && f.packet_loss.length) {
        out.push({k: 'Потери', v: f.packet_loss[0] + ' %', s: 'loss ' + f.packet_loss[0] + '%'});
    }
    if (f.corrupt && f.corrupt.length) {
        out.push({k: 'Порча пакетов', v: f.corrupt[0] + ' %', s: 'corrupt ' + f.corrupt[0] + '%'});
    }
    if (f.frequency_drop && f.frequency_drop.length) {
        out.push({k: 'Дроп', v: 'каждый ' + f.frequency_drop[0] + '-й пакет', s: 'drop 1/' + f.frequency_drop[0]});
    }
    if (f.bpf && f.bpf.length) {
        out.push({k: 'BPF-фильтр', v: String(f.bpf[0]), s: 'bpf'});
    }
    return out;
};

/**
 * Builds the model of a lab from a .gns3 document.
 *
 * Coordinates: x/y of a GNS3 node is its top left corner, the centre is x + w/2, y + h/2.
 * Links to unknown nodes are dropped.
 *
 * @param {object} doc .gns3 document: name, version, topology.nodes/links/drawings
 * @returns {{name: string, version: string, nodes: Map, links: Array, drawings: Array}}
 */
export const buildModel = doc => {
    const t = doc.topology || {};
    const nodes = new Map();
    for (const n of (t.nodes || [])) {
        if (!n || !n.node_id) {
            continue;
        }
        const w = +n.width || 60, h = +n.height || 45, x = +n.x || 0, y = +n.y || 0;
        const node = {
            id: n.node_id, name: n.name || '—', type: n.node_type || '', symbol: n.symbol || '',
            x, y, w, h, cx: x + w / 2, cy: y + h / 2, props: n.properties || {}, ports: Array.isArray(n.ports) ? n.ports : null,
            consoleType: n.console_type || (n.properties && n.properties.console_type) || null,
            status: n.status || null,
            // The lab keeps the clipboard out of the console of this node (lab_definition::NOPASTE).
            nopaste: n.nopaste === true,
            // The student gets no console of this node and reaches it over the network (lab_definition::NOCONSOLE).
            noconsole: n.noconsole === true,
            // Additional console lines of the node, each its own login (manager CONTRACTS §6.4); set by lab.js loadLive.
            extralines: Number.isInteger(n.extra_lines) && n.extra_lines > 0 ? Math.min(3, n.extra_lines) : 0,
        };
        node.cat = catOf(node);
        // The icon only draws the node: what the device is (snippets, hosts, switches) stays its category.
        node.icon = ICONS.includes(n.icon) ? n.icon : node.cat;
        node.guest = guestOf(n);
        // The card of the image: its default accounts and a word about its system (lab_definition::to_topology).
        node.credentials = credentialsOf(n);
        node.about = localText(n.about);
        // The node with the external port of the lab (lab_definition::to_topology, the ticket of a library lab).
        node.uplink = n.uplink === true || Number.isInteger(n.uplink_port);
        nodes.set(n.node_id, node);
    }
    const links = [];
    for (const l of (t.links || [])) {
        const ends = (l.nodes || []).slice(0, 2).map(e => ({
            nodeId: e.node_id, adapter: e.adapter_number, port: e.port_number,
            text: e.label && e.label.text ? String(e.label.text) : null,
        }));
        if (ends.length < 2 || !nodes.has(ends[0].nodeId) || !nodes.has(ends[1].nodeId)) {
            continue;
        }
        ends.forEach(e => {
            const node = nodes.get(e.nodeId);
            // A link created through the API gets the label GNS3 makes itself, "adapter/port" (the slot creates the
            // live links so): the device port name ("e0/0") is the one the student knows. A label of its own stays.
            const generated = e.text === e.adapter + '/' + e.port;
            e.text = hostPort(node, (!generated && e.text) || portName(node, e.adapter, e.port), e.adapter, e.port);
        });
        links.push({
            id: l.link_id || ('link-' + links.length), a: ends[0], b: ends[1], filters: l.filters || {},
            suspend: !!l.suspend, type: l.link_type || 'ethernet',
        });
    }
    return {
        name: doc.name || '—', version: doc.version || '', nodes, links,
        drawings: Array.isArray(t.drawings) ? t.drawings : [],
    };
};
