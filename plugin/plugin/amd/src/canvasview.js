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
 * Canvas rendering, screen sized labels and connection selection for the student topology.
 * Session, reveal, facts and console ownership remain in the existing lab controller.
 *
 * @module mod_gns3lab/canvasview
 * @copyright 2026 mod_gns3lab contributors
 * @license https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
/* eslint-disable curly, max-len, jsdoc/require-jsdoc, no-eq-null */
import {svgEl as el, store} from 'mod_gns3lab/dom';
import {clamp, isHost, isProvider, esc} from 'mod_gns3lab/model';
import {factsStatus, layerHelp, layerIssues} from 'mod_gns3lab/canvasfacts';
import {PILL_H, canvasL2, linkDirections} from 'mod_gns3lab/canvasmodel';
import {linkOfIf, portStp, reach, trace, v4, stpBlocks, stpRoot, stpShort} from 'mod_gns3lab/facts';

export const STRING_KEYS = [
    'ui_path', 'ui_canvas_title', 'ui_canvas_l4', 'ui_canvas_duplex',
    'ui_canvas_blocked', 'ui_canvas_stp_blocked', 'ui_canvas_stp_root', 'ui_canvas_stp_self', 'ui_canvas_unknown', 'ui_canvas_disconnected', 'ui_canvas_objects',
    'ui_canvas_card_layers', 'ui_canvas_interface', 'ui_canvas_admin', 'ui_canvas_oper',
    'ui_assignments', 'ui_assignments_empty', 'ui_canvas_practice', 'ui_overview', 'ui_canvas_l1_help', 'ui_canvas_l2_help', 'ui_canvas_l3_help',
    'ui_canvas_collection_error', 'ui_canvas_empty_l2', 'ui_canvas_empty_l3', 'ui_canvas_subnet',
    'ui_canvas_domain', 'ui_canvas_interfaces', 'ui_canvas_node', 'ui_canvas_port',
    'ui_canvas_subnet_foot', 'ui_canvas_logical_link', 'ui_canvas_passing', 'ui_canvas_tag',
    'ui_canvas_untagged', 'ui_canvas_physical', 'ui_canvas_link_foot', 'ui_canvas_connection',
    'ui_canvas_state', 'ui_canvas_config', 'ui_canvas_ipv4', 'ui_canvas_filters',
    'ui_canvas_name', 'ui_canvas_value', 'ui_canvas_exploration', 'ui_canvas_node_foot',
    'ui_canvas_vlan_object', 'ui_canvas_vlan_mixed', 'ui_canvas_vlan_foot', 'ui_canvas_mac_missing',
    'ui_canvas_mac_back', 'ui_canvas_mac_open', 'ui_canvas_gateways', 'ui_canvas_address',
    'ui_canvas_guests', 'ui_canvas_type', 'ui_canvas_all_vlans', 'ui_canvas_disabled',
    'ui_canvas_no_l2', 'ui_canvas_no_layer_data', 'ui_canvas_directions', 'ui_canvas_issues',
    'ui_canvas_related', 'ui_canvas_members', 'ui_canvas_no_objects', 'ui_canvas_no_issues',
    'ui_canvas_no_check', 'ui_canvas_inspect_note', 'ui_canvas_routes', 'ui_canvas_route_dst', 'ui_canvas_route_via',
    'ui_canvas_route_state', 'ui_canvas_route_ok', 'ui_canvas_route_ecmp', 'ui_canvas_route_default', 'ui_canvas_reach',
    'ui_canvas_reach_there', 'ui_canvas_reach_back', 'ui_canvas_reach_direct', 'ui_canvas_reach_ok', 'ui_canvas_reach_oneway',
    'ui_canvas_reach_fail', 'ui_canvas_reach_unknown', 'ui_canvas_route_foot', 'ui_canvas_reach_nat', 'ui_canvas_reach_provider',
];

/**
 * Short name of a route on its arrow: 0/0 for the default route, the network otherwise.
 *
 * @param {object} r route of facts.js
 * @returns {string}
 */
const routeName = r => r.dst;

/**
 * Class of a route arrow by its state: a loop or an error is bad, a doubt a warning, a backup unused.
 *
 * @param {object} r route of facts.js
 * @returns {string}
 */
const routeClass = r => r.loop || r.sev === 'bad' ? 'bad' : r.sev === 'warn' ? 'warn' : r.status === 'unused' ? 'unused' : 'ok';

/** Radius of a port dot on L1, in screen pixels. */
export const PORT_DOT = 4.5;

/**
 * From this zoom a cable is drawn as its two directions with TX and RX. It is about two wheel notches (x1.2 each)
 * past the start of the "Addresses" level (zoom 1.6), so that neighbouring cables have room for their labels.
 */
const DUPLEX_K = 2.3;

/** Distance between the control points of fanned L2 lines with the same ends; the curves part by half of it. */
const FAN = 20;

/**
 * Order of two subnets by their address ("10.0.12.0/30" before "10.0.12.8/29", then the shorter mask first).
 *
 * @param {string} a subnet key
 * @param {string} b subnet key
 * @returns {number}
 */
const subnetOrder = (a, b) => {
    const num = key => {
        const [ip, pre] = String(key).split('/');
        const parts = ip.split('.').map(Number);
        return parts.length === 4 && parts.every(Number.isFinite) ? [((parts[0] * 256 + parts[1]) * 256 + parts[2]) * 256 + parts[3], Number(pre) || 0] : null;
    };
    const x = num(a), y = num(b);
    if (!x || !y) return String(a).localeCompare(String(b));
    return x[0] - y[0] || x[1] - y[1];
};

/** Colours of the subnets on L3, in the order of the subnets. */
const NET_COLORS = ['#73c7ed', '#60dfaf', '#f0bd73', '#da9fe8', '#ff9f8f', '#b7e07a', '#8bb5fa', '#f2a5c8', '#7fe0d6', '#e6d27a'];

/** Top of the HUD controls under the layer note, in pixels of the scheme area (styles.css .hud-tools). */
const TOOLS_TOP = 106;

export class CanvasView {
    constructor(stage) {
        this.stage = stage;
        this.options = {ports: false, routes: false, stp: false, ospf: false};
        this.target = stage.r('pathTarget');
        this.target.onchange = () => stage.applySel();
        this.panel = stage.r('focusPanel');
        const title = stage.r('focusTitle');
        title.onclick = () => {
            const folded = this.panel.classList.toggle('folded');
            title.setAttribute('aria-expanded', String(!folded));
        };
        stage.r('focusClose').onclick = () => {
            stage.select(null);
            stage.call('closeOverlays');
            stage.svg.focus();
        };
        stage.r('focusInfo').onclick = () => stage.call('details', stage.sel);
        this.panel.querySelectorAll('[data-show]').forEach(button => {
            button.onclick = () => stage.setLayer(button.dataset.show);
        });
        stage.r('focusRows').onclick = event => {
            const row = event.target.closest('[data-network]');
            if (row) stage.select({kind: 'subnet', id: row.dataset.network, member: row.dataset.endpoint});
        };
        this.controls = stage.r('factOptions');
        // Preview one broadcast domain or subnet with a mouse. A tap always pins it.
        stage.svg.addEventListener('pointerover', event => {
            if (event.pointerType !== 'mouse' || stage.sel) return;
            const item = event.target.closest('.subnet-object, .l2-virtual');
            if (!item || item === this.preview) return;
            this.preview = item;
            const domain = this.l2?.virtuals.get(item.dataset.virtual)?.domain;
            if (domain) this.l2.segments.filter(p => p.domain === domain).forEach(p => p.g?.classList.add('preview-edge'));
            if (item.dataset.subnet) {
                stage.svg.querySelectorAll('[data-subnet]').forEach(g => {
                    if (g.dataset.subnet === item.dataset.subnet) g.classList.add('preview-edge');
                });
            }
            item.addEventListener('pointerleave', () => this.clearPreview(), {once: true});
            this.scheduleLabels();
        });
        this.controls.onclick = event => {
            const button = event.target.closest('[data-option]');
            if (!button) return;
            const key = button.dataset.option;
            this.options[key] = !this.options[key];
            button.setAttribute('aria-pressed', String(this.options[key]));
            stage.applySel();
            this.view();
        };
        this.rails = [];
        this.subnets = [];
        this.nodeLayer = null;
        this.frame = null;
        document.fonts.ready.then(() => this.scheduleLabels());
        document.fonts.addEventListener('loadingdone', () => this.scheduleLabels());
        ['pointerdown', 'pointerup', 'wheel', 'keydown'].forEach(type => stage.r('canvasUi').addEventListener(type, e => e.stopPropagation()));
        // The HUD background is sized to its HTML controls: re-fit it when they change on their own, e.g. the checks
        // button appears once the checks state arrives or a counter grows a digit.
        const actions = stage.r('canvasActions');
        if (actions && window.ResizeObserver) new ResizeObserver(() => { if (this.hudBg) this.renderHud(); }).observe(actions);
        // The HUD (layers, overview, assignment, facts) slides beyond the left edge; a tongue there brings it back.
        this.hudOff = store.get('hudoff', false) === true;
        const fold = stage.r('hudFold'), tongue = stage.r('hudTongue');
        if (fold && tongue) {
            fold.onclick = () => this.setHudOff(true);
            tongue.onclick = () => this.setHudOff(false);
            this.applyHud();
        }
    }

    /**
     * Hides the HUD beyond the left edge of the scheme or brings it back; the choice is kept in the browser.
     *
     * @param {boolean} off true hides the HUD
     */
    setHudOff(off) {
        if (this.hudOff === off) return;
        this.hudOff = off;
        store.set('hudoff', off);
        this.applyHud();
        const s = this.stage;
        if (off) s.r('hudTongue').focus({preventScroll: true});
        else s.r('hudFold').focus({preventScroll: true});
    }

    applyHud() {
        const s = this.stage, fold = s.r('hudFold');
        s.wrap.classList.toggle('hud-off', this.hudOff);
        if (fold) fold.setAttribute('aria-expanded', String(!this.hudOff));
        const layer = s.r('hudTongueLayer');
        if (layer) layer.textContent = String(s.layer || '').toUpperCase();
    }

    reset() {
        this.rails = [];
        this.hasStp = false;
        this.l2 = this.stage.layer === 'l2' && this.stage.der ? canvasL2(this.stage) : null;
        // Re-resolve the selection against the current filtered snapshot, even outside L2.
        this.logical = this.l2 || (this.stage.der && ['segment', 'switchvlan'].includes(this.stage.sel?.kind)
            ? canvasL2(this.stage) : null);
        this.nodeLayer = null;
        this.subnets = (this.stage.der?.l3.subnets || []).map(x => ({...x, cx: x.x, cy: x.y}));
        this.routeArrows = [];
        this.leads = this.stage.L.leads;
    }

    duplex(link, geometry, group) {
        const stage = this.stage;
        group.classList.add('dimmable');
        group.querySelector('.wire').classList.add('physical-wire');
        const g = el('g', {class: 'duplex', 'aria-hidden': 'true'}, group);
        const directions = linkDirections(link).map(({from, to, sign}) => {
            const line = el('line', {class: 'wire', 'data-tx-node': from.nodeId, 'data-rx-node': to.nodeId}, g);
            const arrow = el('path', {class: 'duplex-arrow'}, g);
            const labels = [[from, 'TX'], [to, 'RX']].filter(([e]) => stage.endShown(e)).map(([end, role]) => {
                const endpointGroup = el('g', {class: 'duplex-end', 'data-role': role, 'data-node-end': end.nodeId}, g);
                const lead = el('line', {class: 'duplex-label-lead'}, endpointGroup);
                const text = el('text', {class: 'duplex-label', 'text-anchor': 'middle', 'dominant-baseline': 'central'}, endpointGroup);
                text.textContent = role;
                return {end, g: endpointGroup, lead, text};
            });
            return {line, arrow, labels, sign};
        });
        el('title', {}, group).textContent = stage.s('ui_canvas_duplex');
        this.rails.push({link, geometry, g, directions, group});
    }

    renderL2() {
        const s = this.stage, {virtuals, segments} = this.l2;
        const zones = el('g', {}, s.L.l2), lines = el('g', {}, s.L.l2), pills = el('g', {}, s.L.l2);
        this.nodeLayer = el('g', {}, s.L.l2);
        const groups = new Map();
        const color = vlan => ({1: '#8ba6b4', 10: '#60dfaf', 20: '#f0bd73', 30: '#8bb5fa', 99: '#da9fe8'}[vlan] || `hsl(${(Number(vlan) * 47) % 360} 65% 70%)`);
        virtuals.forEach(v => {
            if (!groups.has(v.orig.id)) groups.set(v.orig.id, []);
            groups.get(v.orig.id).push(v);
        });
        groups.forEach(vs => {
            // The chassis outline holds the VLANs of one switch; its title is just the switch name.
            const n = vs[0].orig, pad = 12;
            const x0 = Math.min(...vs.map(v => v.cx - v.w / 2)) - pad, x1 = Math.max(...vs.map(v => v.cx + v.w / 2)) + pad;
            const y0 = Math.min(...vs.map(v => v.cy)) - PILL_H / 2 - pad, y1 = Math.max(...vs.map(v => v.cy)) + PILL_H / 2 + pad;
            const g = el('g', {class: 'l2-chassis dimmable', 'data-node': n.id}, zones);
            el('rect', {x: x0, y: y0, width: x1 - x0, height: y1 - y0, rx: 12}, g);
            const label = el('g', {class: 'auto-label', 'data-priority': 1}, g);
            el('text', {x: x0 + 8, y: y0 - 6}, label).textContent = n.name;
            s.grow(x0, y0 - 20, x1, y1);
        });
        // Segments between the same two ends (parallel cables carrying one VLAN) are fanned out, or they cover each other.
        // The side comes from the pair of ends, not from the cable: one stored B→A would otherwise land on one stored A→B.
        const endKey = (vertex, nodeId) => vertex || 'N|' + nodeId;
        const fans = new Map();
        segments.forEach(segment => {
            const ka = endKey(segment.va, segment.link.a.nodeId), kb = endKey(segment.vb, segment.link.b.nodeId);
            const key = [ka, kb].sort().join('#');
            if (!fans.has(key)) fans.set(key, []);
            fans.get(key).push(segment);
            segment.side = ka < kb ? 1 : -1;
        });
        fans.forEach(list => list.forEach((segment, i) => {
            segment.fan = list.length > 1 ? (i - (list.length - 1) / 2) * FAN * segment.side : null;
        }));
        segments.forEach(segment => {
            const {link, va, vb, vlan} = segment;
            const a = virtuals.get(va) || s.model.nodes.get(link.a.nodeId), b = virtuals.get(vb) || s.model.nodes.get(link.b.nodeId);
            const dx = b.cx - a.cx, dy = b.cy - a.cy, length = Math.hypot(dx, dy) || 1;
            const bend = segment.fan ?? (vlan == null ? 0 : segment.tag === 'u' ? -7 : 7);
            const mx = (a.cx + b.cx) / 2 - dy / length * bend, my = (a.cy + b.cy) / 2 + dx / length * bend;
            const d = `M${a.cx} ${a.cy} Q${mx} ${my} ${b.cx} ${b.cy}`;
            // An 802.1Q trunk carries its VLANs on one cable: each of its lines gets the trunk casing.
            const trunk = s.der.l2.links.get(link.id)?.kind === 'trunk';
            segment.trunk = trunk;
            const g = el('g', {class: 'link l2-path dimmable' + (vlan == null ? ' l2-p2p' : '') + (trunk ? ' l2-trunk' : '') + (!segment.active ? ' down' : '') +
                (segment.blocked ? ' problem' : '') + (segment.mismatch ? ' mismatch' : '') + (segment.unknown ? ' unknown' : '') +
                (segment.assumed ? ' assumed' : ''),
                'data-link': link.id, 'data-segment': segment.id, tabindex: '0', role: 'button',
                'aria-label': s.model.nodes.get(link.a.nodeId).name + ' ↔ ' + s.model.nodes.get(link.b.nodeId).name + ' · ' +
                    (vlan == null ? 'p2p' : (trunk ? 'trunk · ' : '') + 'VLAN ' + vlan + (trunk && segment.tag === 'u' ? ' (native)' : ''))}, lines);
            g.style.setProperty('--vlan-color', color(vlan));
            el('path', {d, class: 'hit'}, g);
            if (trunk) el('path', {d, class: 'casing'}, g);
            el('path', {d, class: 'stroke'}, g);
            // The colour tells the VLAN and the pill the details: a line carries a caption only for a problem.
            if (segment.assumed) el('title', {}, g).textContent = s.s('ui_canvas_unknown');
            const caption = segment.mismatch ? `native VLAN ${va.split('|')[2]} ↔ ${vb.split('|')[2]} !`
                : segment.blocked ? `VLAN ${vlan} · ${s.s('ui_canvas_blocked')} !` : '';
            if (caption) {
                const label = el('g', {class: 'auto-label', 'data-priority': 1}, g);
                // On the curve itself: the control point of a fanned line is far from it.
                el('text', {x: (a.cx + 2 * mx + b.cx) / 4, y: (a.cy + 2 * my + b.cy) / 4 - 7, class: 'caption'}, label).textContent = caption;
            }
            // Anchor each endpoint on its own VLAN curve, including parallel trunks.
            [[link.a, .24], [link.b, .76]].forEach(([end, t]) => {
                if (!s.endShown(end)) return;
                const u = 1 - t;
                const group = el('g', {class: 'auto-label port-name', 'data-priority': 2}, g);
                el('text', {class: 'caption', x: u * u * a.cx + 2 * u * t * mx + t * t * b.cx,
                    y: u * u * a.cy + 2 * u * t * my + t * t * b.cy - 5}, group).textContent = end.text;
            });
            this.markStp(segment, g, a, b, {x: mx, y: my});
            segment.g = g;
            segment.ends = [[link.a.nodeId, a, b], [link.b.nodeId, b, a]];
            segment.mid = {x: (a.cx + 2 * mx + b.cx) / 4, y: (a.cy + 2 * my + b.cy) / 4};
        });
        // One "trunk" pill per trunk cable, amid its VLAN lines, from the middle zoom on (class l2). It keeps its size on
        // screen, and the label layout moves it aside or hides it when it would cover another pill.
        const trunks = new Map();
        segments.filter(x => x.trunk).forEach(x => {
            if (!trunks.has(x.link.id)) trunks.set(x.link.id, []);
            trunks.get(x.link.id).push(x);
        });
        trunks.forEach(list => {
            const x = list.reduce((sum, p) => sum + p.mid.x, 0) / list.length, y = list.reduce((sum, p) => sum + p.mid.y, 0) / list.length;
            const first = list.find(p => p.tag !== 'u') || list[0];
            const g = el('g', {class: 'l2-trunk-pill auto-label dimmable l2', 'data-priority': 3, 'data-segment': first.id,
                'data-link': first.link.id, 'aria-hidden': 'true'}, pills);
            g.dataset.fixedX = x;
            g.dataset.fixedY = y;
            el('rect', {x: x - 17, y: y - 7.5, width: 34, height: 15, rx: 7.5}, g);
            el('text', {x, y: y + .5}, g).textContent = 'trunk';
            list.forEach(p => { p.pill = g; });
        });
        virtuals.forEach(v => {
            const mixed = v.domain?.vlans.length > 1;
            const g = el('g', {class: 'l2-virtual dimmable' + (mixed ? ' mixed' : '') + (!v.domain ? ' idle' : '') + (s.factsFailed(v.orig.id) ? ' collection-error' : ''),
                transform: `translate(${v.cx} ${v.cy})`, 'data-virtual': v.id, tabindex: '0', role: 'button', 'aria-label': v.orig.name + ' · VLAN ' + v.vlan}, this.nodeLayer);
            g.style.setProperty('--vlan-color', color(v.vlan));
            el('rect', {x: -v.w / 2, y: -PILL_H / 2, width: v.w, height: PILL_H, rx: PILL_H / 2}, g);
            el('circle', {cx: -v.w / 2 + 13, cy: 0, r: 4, class: 'vmark'}, g);
            el('text', {x: -v.w / 2 + 23, y: 0, class: 'vtitle'}, g).textContent = 'VLAN ' + v.vlan + (mixed ? ' !' : '');
            // The "i" opens the card of the VLAN, as on a subnet pill of L3; a tap elsewhere on the pill only selects.
            const info = el('g', {class: 'vlan-info', 'data-virtual-info': v.id, transform: `translate(${v.w / 2 - 13} 0)`}, g);
            el('circle', {r: 13, class: 'hit'}, info);
            el('circle', {r: 7.5, class: 'dot'}, info);
            el('text', {y: 1}, info).textContent = 'i';
            el('title', {}, info).textContent = s.s('ui_act_info');
            // The root bridge of the spanning tree of this VLAN, as the console showed it (docs/live-state.md §8.2).
            const root = stpRoot(s.fx && s.fx.nodes.get(v.orig.id), v.vlan) === true;
            if (root) {
                g.classList.add('stp-root');
                // On the top edge, left of the "i".
                const tag = el('g', {class: 'stp-root-tag', transform: `translate(${v.w / 2 - 38} ${-PILL_H / 2})`}, g);
                el('rect', {x: -15, y: -7, width: 30, height: 14, rx: 7}, tag);
                el('text', {x: 0, y: .5}, tag).textContent = 'root';
            }
            // Domain and members are in the tooltip and the card, not on the scheme.
            el('title', {}, g).textContent = (v.domain
                ? mixed ? `VLAN ${v.domain.vlans.join('+')} !` : `${v.domain.members.length} ${s.s('ui_canvas_members')}`
                : s.s('ui_canvas_disconnected')) + (root ? ' · ' + s.s('ui_canvas_stp_root') : '');
            v.g = g;
        });
    }

    /**
     * Marks the ends of an L2 line whose switch port the spanning tree keeps from forwarding in that VLAN: a "cut" sign
     * on the line beside the port, and the line dashed. Only what the facts say: nothing is guessed from the topology.
     *
     * @param {object} segment segment of canvasL2
     * @param {SVGElement} g group of the line
     * @param {object} a start of the line (centre of a VLAN pill or a node)
     * @param {object} b end of the line
     * @param {{x: number, y: number}} m control point of the curve
     */
    markStp(segment, g, a, b, m) {
        const s = this.stage, notes = [];
        const length = Math.hypot(b.cx - a.cx, b.cy - a.cy) || 1;
        [[segment.va, segment.pa, a, 0], [segment.vb, segment.pb, b, 1]].forEach(([vertex, iface, from, side]) => {
            if (!vertex || !vertex.startsWith('S|') || !iface) return;
            const port = portStp(iface, Number(vertex.split('|')[2]));
            if (!port) return;
            this.hasStp = true;
            const pos = side ? .62 : .38;
            const label = el('g', {class: 'auto-label stp-label', 'data-priority': 2}, g);
            el('text', {x: a.cx + pos * (b.cx - a.cx), y: a.cy + pos * (b.cy - a.cy) + 12,
                class: 'caption'}, label).textContent = stpShort(port);
            notes.push(`${from.orig?.name || from.name || ''} ${iface.name}: ${stpShort(port)}`);
            if (!stpBlocks(port)) return;
            // Just outside the pill (or the icon) of the switch, on the curve.
            const away = Math.min(.42, Math.max(.08, ((from.w ? from.w / 2 : 26) + 14) / length));
            const t = side ? 1 - away : away, u = 1 - t;
            const x = u * u * a.cx + 2 * u * t * m.x + t * t * b.cx, y = u * u * a.cy + 2 * u * t * m.y + t * t * b.cy;
            const angle = Math.atan2(2 * u * (m.y - a.cy) + 2 * t * (b.cy - m.y), 2 * u * (m.x - a.cx) + 2 * t * (b.cx - m.x));
            const mark = el('g', {class: 'stp-block', transform: `translate(${x} ${y}) rotate(${angle * 180 / Math.PI})`}, g);
            el('circle', {r: 7}, mark);
            el('line', {x1: 0, y1: -4.5, x2: 0, y2: 4.5}, mark);
            el('title', {}, mark).textContent = `${iface.name} · ${s.s('ui_canvas_stp_blocked')} (${stpShort(port)})`;
            g.classList.add('stp-blocked');
        });
        if (notes.length) {
            // One tooltip per line: an assumed line already says that the facts of its end node are missing.
            const title = g.querySelector(':scope > title') || el('title', {}, g);
            title.textContent = (title.textContent ? title.textContent + ' · ' : '') + 'STP · ' + notes.join(' · ');
        }
    }

    /**
     * Static and default routes on L3: an arrow from the node to its next hop, bent to the left of its way so that the
     * routes of two neighbours to each other part. A next hop that is not on the scheme ends in a short stub towards
     * the subnet of the route with "?" (nobody has the address) or "×" (the route does not work at all).
     * Routes of one node with the same end and state share one arrow.
     */
    renderRoutes() {
        const s = this.stage, D = s.der, k = s.view.k;
        this.routeArrows = [];
        if (!D || !D.l3.rt) return;
        const shown = id => { const n = s.model.nodes.get(id); return n && !['hidden', 'silhouette'].includes(n.state) ? n : null; };
        const groups = new Map();
        D.l3.rt.routes.forEach(r => {
            if (!shown(r.nodeId)) return;
            const to = r.to && shown(r.to.nodeId) ? r.to.nodeId : null, cls = routeClass(r);
            const key = [r.nodeId, to || 'stub|' + (r.toward || ''), cls].join(' ');
            if (!groups.has(key)) groups.set(key, {from: r.nodeId, to, toward: r.toward, cls, list: []});
            groups.get(key).list.push(r);
        });
        const pairs = new Map();
        groups.forEach(gr => {
            const S = s.model.nodes.get(gr.from), lane = gr.from + '>' + (gr.to || 'stub|' + gr.toward);
            const index = pairs.get(lane) || 0;
            pairs.set(lane, index + 1);
            const names = gr.list.map(routeName), label = names.slice(0, 2).join(', ') + (names.length > 2 ? ' +' + (names.length - 2) : '');
            const def = gr.list.some(r => r.def);
            const g = el('g', {class: `route-arrow dimmable ${gr.cls}${def ? ' default' : ''}${gr.list.some(r => r.ecmp) ? ' ecmp' : ''}`,
                'data-route-node': gr.from, 'data-route-to': gr.to || ''}, s.L.l3);
            el('title', {}, g).textContent = gr.list.map(r => `${S.name} → ${r.def ? s.s('ui_canvas_route_default') : r.dst} via ${r.via}`
                + (r.why ? ' — ' + r.why : r.ecmp ? ' — ' + s.s('ui_canvas_route_ecmp') : '')).join('\n');
            let a, c, b, end = null;
            if (gr.to) {
                const T = s.model.nodes.get(gr.to), dx = T.cx - S.cx, dy = T.cy - S.cy, len = Math.hypot(dx, dy) || 1;
                const ux = dx / len, uy = dy / len, bend = Math.min(46, len * .2) + index * 16;
                c = {x: (S.cx + T.cx) / 2 + uy * bend, y: (S.cy + T.cy) / 2 - ux * bend};
                const from = this.toward(S, c, 30), to = this.toward(T, c, 34);
                a = from; b = to;
            } else {
                const x = gr.toward && this.subnets.find(x => x.key === gr.toward);
                let dx = x ? x.x - S.cx : 0, dy = x ? x.y - S.cy : -1;
                const len = Math.hypot(dx, dy) || 1;
                dx /= len; dy /= len;
                // Off the line to the subnet, so that the stub does not hide it; several stubs fan out.
                const turn = (gr.toward ? .5 : 0) + index * .35, ux = dx * Math.cos(turn) + dy * Math.sin(turn), uy = dy * Math.cos(turn) - dx * Math.sin(turn);
                a = {x: S.cx + ux * 30, y: S.cy + uy * 30}; b = {x: S.cx + ux * 86, y: S.cy + uy * 86};
                c = {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2};
                end = gr.list.some(r => r.status === 'nohop') ? '?' : '×';
            }
            el('path', {class: 'stroke', d: `M${a.x} ${a.y} Q${c.x} ${c.y} ${b.x} ${b.y}`}, g);
            el('path', {class: 'hit', d: `M${a.x} ${a.y} Q${c.x} ${c.y} ${b.x} ${b.y}`}, g);
            if (end) {
                const mark = el('g', {class: 'route-end', transform: `translate(${b.x} ${b.y})`}, g);
                el('circle', {r: 8}, mark);
                el('text', {y: 1}, mark).textContent = end;
            } else {
                const ang = Math.atan2(b.y - c.y, b.x - c.x) * 180 / Math.PI;
                el('path', {class: 'head', d: 'M0 0 L-10 -5 L-10 5 Z', transform: `translate(${b.x} ${b.y}) rotate(${ang})`}, g);
            }
            // The label sits on the bend of the curve, where the quadratic Bézier is at t = 0.5.
            const mx = (a.x + 2 * c.x + b.x) / 4, my = (a.y + 2 * c.y + b.y) / 4;
            const group = el('g', {class: 'auto-label', 'data-priority': 3}, g);
            el('text', {x: mx, y: my - 4 / k, class: 'route-label'}, group).textContent = label;
            this.routeArrows.push({g, from: gr.from, to: gr.to, list: gr.list});
        });
    }

    /**
     * The point at a distance from the centre of a node towards another point.
     *
     * @param {{cx: number, cy: number}} n node
     * @param {{x: number, y: number}} p point
     * @param {number} d distance
     * @returns {{x: number, y: number}}
     */
    toward(n, p, d) {
        const dx = p.x - n.cx, dy = p.y - n.cy, len = Math.hypot(dx, dy) || 1;
        return {x: n.cx + dx / len * d, y: n.cy + dy / len * d};
    }

    renderL3() {
        const s = this.stage;
        this.renderRoutes();
        this.subnets.forEach((x, index) => {
            x.edges = [];
            // Each subnet has its own colour, as each VLAN on L2: the pill, its lines and its address labels.
            const color = NET_COLORS[index % NET_COLORS.length];
            x.members.forEach(m => {
                const n = s.model.nodes.get(m.nodeId);
                const line = el('line', {x1: n.cx, y1: n.cy, x2: x.cx, y2: x.cy, class: 'subnet-edge dimmable' + (m.down || m.dup ? ' down' : ''),
                    'data-subnet': x.key}, s.L.l3);
                line.style.setProperty('--net-color', color);
                const group = el('g', {class: 'auto-label dimmable', 'data-priority': 2, 'data-subnet': x.key}, s.L.l3);
                const label = el('text', {x: n.cx + (x.cx - n.cx) * .4, y: n.cy + (x.cy - n.cy) * .4 - 5 / s.view.k, class: 'pip'}, group);
                group.dataset.member = JSON.stringify([m.nodeId, m.iface.name]);
                label.textContent = this.portText(n, m.iface);
                el('tspan', {class: 'member-ip'}, label).textContent = ' · ' + m.c.ip;
                x.edges.push({line, label, node: n});
            });
            const g = el('g', {class: 'subnet-object dimmable' + (x.issues.length ? ' warn' : ''), transform: `translate(${x.cx} ${x.cy})`,
                'data-subnet': x.key, tabindex: '0', role: 'button', 'aria-label': x.key + ', ' + x.members.length + ' ' + s.s('ui_canvas_interfaces')}, s.L.l3);
            g.style.setProperty('--net-color', color);
            const title = (x.issues.length ? '! ' : '') + x.key;
            // Compact pill in screen pixels: the address and a count that opens the card (a tap on the pill only selects).
            x.hw = Math.round((title.length * 6.2 + 12 + 22 + Math.max(0, String(x.members.length).length - 2) * 10) / 2); x.hh = 11;
            const pill = el('g', {class: 'subnet-pill', transform: `scale(${1 / s.view.k})`}, g);
            el('rect', {x: -x.hw, y: -x.hh, width: 2 * x.hw, height: 2 * x.hh, rx: x.hh}, pill);
            el('text', {x: -8, y: 1}, pill).textContent = title;
            const info = el('g', {class: 'subnet-info', 'data-subnet-info': x.key, transform: `translate(${x.hw - 12} 0)`}, pill);
            el('circle', {r: 13, class: 'hit'}, info);
            el('circle', {r: x.members.length > 9 ? 9 : 7.5, class: 'dot'}, info);
            el('text', {y: 1}, info).textContent = String(x.members.length);
            el('title', {}, info).textContent = s.s('ui_act_info');
            x.g = g; s.grow(x.x - x.hw, x.y - x.hh, x.x + x.hw, x.y + x.hh);
        });
    }

    /**
     * Name of an interface on the scheme: a host shows the name of its cable end (E0, E1, ...), other nodes the device name.
     *
     * @param {object} n node of the model
     * @param {object} iface interface from the facts
     * @returns {string}
     */
    portText(n, iface) {
        if (!isHost(n)) return iface.name;
        // A subinterface keeps its suffix: ens3.10 on the cable end E0 is E0.10.
        const f = this.stage.fx && this.stage.fx.nodes.get(n.id);
        const parent = !iface.port && iface.parent && f && f.byName.get(iface.parent);
        if (parent && iface.name.startsWith(parent.name)) return this.portText(n, parent) + iface.name.slice(parent.name.length);
        const p = iface.port;
        const end = p && this.stage.model.links.flatMap(l => [l.a, l.b])
            .find(e => e.nodeId === n.id && e.adapter === p.adapter && e.port === p.port);
        return end ? end.text : iface.name;
    }

    /**
     * Directions of the lines drawn from each node on the current layer.
     *
     * @returns {Map<string, Array<{x: number, y: number}>>} node id: unit vectors in scene coordinates
     */
    spokes() {
        const s = this.stage, out = new Map();
        const add = (id, from, to) => {
            const dx = to.cx - from.cx, dy = to.cy - from.cy, len = Math.hypot(dx, dy);
            if (!len) return;
            if (!out.has(id)) out.set(id, []);
            out.get(id).push({x: dx / len, y: dy / len});
        };
        if (s.layer === 'l3') {
            this.subnets.forEach(x => {
                if (x.g && x.g.style.display !== 'none') x.edges.forEach(e => add(e.node.id, e.node, x));
            });
        } else if (s.layer === 'l2') {
            (this.l2?.segments || []).forEach(segment => (segment.ends || []).forEach(([id, from, to]) => add(id, from, to)));
        } else {
            s.model.links.forEach(l => {
                const a = s.model.nodes.get(l.a.nodeId), b = s.model.nodes.get(l.b.nodeId);
                add(a.id, a, b); add(b.id, b, a);
            });
        }
        return out;
    }

    /**
     * Side of a node for its name: below if no line leaves that way, else above, right or left; the freest one at worst.
     *
     * @param {Array<{x: number, y: number}>} dirs directions of the lines of the node
     * @returns {string} bottom, top, right or left
     */
    static labelSide(dirs) {
        const sides = {bottom: [0, 1], top: [0, -1], right: [1, 0], left: [-1, 0]};
        const score = ([x, y]) => Math.max(-1, ...dirs.map(d => d.x * x + d.y * y));
        const order = Object.keys(sides);
        // cos 55°: a line closer than that to the side would cross the name.
        return order.find(side => score(sides[side]) < 0.57)
            || order.reduce((best, side) => score(sides[side]) < score(sides[best]) - 0.01 ? side : best);
    }

    positionSubnets() {
        const s = this.stage, {k} = s.view;
        const busy = [...s.model.nodes.values()].map(n => {
            const p = s.toScreen(n.cx, n.cy), r = Math.max(14, 26 * k); return {x: p.x - r, y: p.y - r, w: 2 * r, h: 2 * r};
        });
        // Pills keep clear of the nodes and of each other only: near the screen edge or under a panel they stay put,
        // so the scheme moves as one picture while it is dragged.
        const intersects = (a, b) => a.x < b.x + b.w + 5 && a.x + a.w + 5 > b.x && a.y < b.y + b.h + 5 && a.y + a.h + 5 > b.y;
        // The view is a scale and a shift: a point on the screen goes back to the scheme through the origin.
        const zero = s.toScreen(0, 0);
        const box = (x, at) => ({x: at.x - x.hw, y: at.y - x.hh, w: 2 * x.hw, h: 2 * x.hh});
        const free = (x, at) => !busy.some(o => intersects(box(x, at), o));
        const place = (x, at) => {
            x.g.style.display = at ? '' : 'none'; x.g.setAttribute('tabindex', at ? '0' : '-1');
            const w = at ? {x: (at.x - zero.x) / k, y: (at.y - zero.y) / k} : {x: x.x, y: x.y};
            x.cx = w.x; x.cy = w.y;
            x.g.setAttribute('transform', `translate(${x.cx} ${x.cy})`);
            x.g.querySelector('.subnet-pill').setAttribute('transform', `scale(${1 / k})`);
            if (at) busy.push(box(x, at));
            x.edges.forEach(({line, label, node}) => {
                line.style.display = at ? '' : 'none'; label.parentNode.style.display = at ? '' : 'none';
                line.setAttribute('x2', x.cx); line.setAttribute('y2', x.cy);
                label.setAttribute('x', node.cx + (x.cx - node.cx) * .4); label.setAttribute('y', node.cy + (x.cy - node.cy) * .4 - 5 / k);
            });
        };
        // Several subnets on the same cable (a few addresses on one interface, a wrong mask on one end): they would each
        // look for a free place of their own and scatter round the cable. They go as one stack across their cable instead,
        // in the order of their addresses, so that every line of the stack leaves its nodes the same way.
        const visible = this.subnets.filter(x => x.g);
        const groups = new Map();
        visible.forEach(x => {
            const where = new Map();
            x.members.forEach(m => {
                const link = linkOfIf(s.model, s.fx && s.fx.nodes.get(m.nodeId), m.iface);
                if (link) where.set('L|' + link.id, [link.a.nodeId, link.b.nodeId]);
                else where.set('I|' + m.nodeId + '|' + m.iface.name, [m.nodeId]);
            });
            const key = [...where.keys()].sort().join(' ');
            if (!groups.has(key)) groups.set(key, {list: [], ids: [...new Set([...where.values()].flat())]});
            groups.get(key).list.push(x);
        });
        const done = new Set();
        groups.forEach(({list, ids}) => {
            if (list.length < 2) return;
            const nodes = ids.map(id => s.model.nodes.get(id)).filter(Boolean);
            if (!nodes.length) return;
            list.sort((a, b) => subnetOrder(a.key, b.key));
            const pts = nodes.map(n => s.toScreen(n.cx, n.cy));
            const o = {x: pts.reduce((a, p) => a + p.x, 0) / pts.length, y: pts.reduce((a, p) => a + p.y, 0) / pts.length};
            if (nodes.length === 1) {
                // The subnets of one interface on no cable: their own place, as facts.js chose it for the first.
                Object.assign(o, s.toScreen(list[0].x, list[0].y));
            }
            // Along the cable of two nodes; a stack of more nodes, or of one, is a column.
            let d = {x: 1, y: 0};
            if (pts.length === 2) {
                const dx = pts[1].x - pts[0].x, dy = pts[1].y - pts[0].y, len = Math.hypot(dx, dy);
                if (len > 1) d = {x: dx / len, y: dy / len};
            }
            // Across the cable, downwards on the screen: the stack reads top to bottom (or left to right).
            let nx = -d.y, ny = d.x;
            if (ny < 0 || (Math.abs(ny) < 1e-6 && nx < 0)) { nx = -nx; ny = -ny; }
            const hw = Math.max(...list.map(x => x.hw)), hh = Math.max(...list.map(x => x.hh));
            const step = Math.min(Math.abs(nx) > 1e-6 ? (2 * hw + 8) / Math.abs(nx) : Infinity,
                Math.abs(ny) > 1e-6 ? (2 * hh + 6) / Math.abs(ny) : Infinity);
            const slots = t => list.map((x, i) => {
                const u = (i - (list.length - 1) / 2) * step;
                return {x: o.x + d.x * t + nx * u, y: o.y + d.y * t + ny * u};
            });
            // The stack slides along its cable to keep clear of the nodes and of the pills placed before it.
            const shifts = [0];
            for (let t = 18; t <= 180; t += 18) shifts.push(t, -t);
            const at = shifts.map(slots).find(set => set.every((p, i) => free(list[i], p)));
            if (!at) return;
            list.forEach((x, i) => { place(x, at[i]); done.add(x); });
        });
        visible.forEach(x => {
            if (done.has(x)) return;
            const origin = s.toScreen(x.x, x.y), offsets = [[0, 0]];
            for (const r of [24, 48, 80, 120, 176, 240]) for (let a = 0; a < 360; a += 45) offsets.push([r * Math.cos(a * Math.PI / 180), r * Math.sin(a * Math.PI / 180)]);
            const offset = offsets.find(([dx, dy]) => free(x, {x: origin.x + dx, y: origin.y + dy}));
            place(x, offset ? {x: origin.x + offset[0], y: origin.y + offset[1]} : null);
        });
    }

    renderHud() {
        const s = this.stage, hud = s.r('layerSeg'), tools = s.r('hudTools');
        const maxW = Math.max(220, Math.min(370, s.wrap.clientWidth - 24));
        // The HUD is as wide as its content: compact layer buttons, the layer note and the overview/facts controls.
        let natural = 0;
        if (tools) { tools.style.width = 'max-content'; natural = tools.offsetWidth; }
        const key = [maxW, s.layer, s.layers.join(), natural, tools ? tools.offsetHeight : 0].join('/');
        if (this.hudKey !== key) {
            this.hudKey = key; hud.textContent = '';
            const bg = el('rect', {x: 14, y: 14, height: 0, rx: 14, class: 'hud-bg'}, hud);
            const text = (cls, x, y, value) => { const t = el('text', {class: cls, x, y}, hud); t.textContent = value; return t; };
            const kicker = text('hud-kicker', 29, 36, s.s('ui_canvas_title'));
            const bw = 36, gap = 6;
            s.layers.forEach((layer, i) => {
                const g = el('g', {class: 'layer-button' + (s.layer === layer ? ' active' : ''), tabindex: '0', role: 'button',
                    'data-layer': layer, 'aria-label': layerHelp(s, layer), 'aria-pressed': String(s.layer === layer)}, hud);
                el('rect', {x: 29 + i * (bw + gap), y: 46, width: bw, height: 28, rx: 7}, g);
                el('text', {x: 29 + i * (bw + gap) + bw / 2, y: 60}, g).textContent = layer.toUpperCase();
                el('title', {}, g).textContent = layerHelp(s, layer);
                g.onclick = () => s.setLayer(layer);
                g.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); s.setLayer(layer); s.r('layerSeg').querySelector(`[data-layer="${layer}"]`).focus(); } };
            });
            const note = text('hud-note', 29, 94, layerHelp(s, s.layer));
            const measure = t => { try { return t.getComputedTextLength(); } catch (e) { return 0; } };
            // The kicker row also holds the button that hides the HUD at its right end.
            this.hudW = clamp(Math.max(4 * bw + 3 * gap, measure(kicker) + 30, measure(note), natural) + 30, 200, maxW);
            bg.setAttribute('width', this.hudW);
            this.hudBg = bg;
        }
        if (tools) tools.style.width = (this.hudW - 30) + 'px';
        const fold = s.r('hudFold');
        if (fold) fold.style.left = (14 + this.hudW - 36) + 'px';
        this.applyHud();
        const height = TOOLS_TOP - 14 + (tools ? tools.offsetHeight + 12 : 0);
        this.hudBg.setAttribute('height', height);
        s.hudBottom = 14 + height;
        s.hudRight = 14 + this.hudW;
    }

    prepareLabels() {
        const s = this.stage;
        s.vp.querySelectorAll('.node').forEach(g => {
            const label = g.querySelector('.auto-label') || el('g', {class: 'auto-label node-caption', 'data-priority': 0}, g);
            g.querySelectorAll(':scope > .nname,:scope > .nsub,:scope > .nadj').forEach(e => label.appendChild(e));
        });
        s.L.links.querySelectorAll('.link:not(.l2-path)').forEach(g => {
            const texts = [...g.querySelectorAll(':scope > .plabel,:scope > .pip')];
            texts.forEach(t => {
                const x = Number(t.getAttribute('x')), y = Number(t.getAttribute('y'));
                const key = x + '/' + y;
                let label = [...g.querySelectorAll('.auto-label')].find(e => e.dataset.anchor === key);
                if (!label) label = el('g', {class: 'auto-label', 'data-priority': 2, 'data-anchor': key}, g);
                label.appendChild(t);
            });
        });
        s.L.labels.querySelectorAll('.ppill,.subnet,.vpill,.bpill,.wpill').forEach(g => {
            if (g.classList.contains('subnet')) {
                g.setAttribute('tabindex', '0');
                g.setAttribute('role', 'button');
                g.setAttribute('aria-label', g.textContent);
            } else g.classList.add('auto-label');
        });
        // Pills are scaled about their anchor, keeping their measured background and type together.
        s.svg.querySelectorAll('.ppill,.subnet,.gpill,.vpill,.bpill,.wpill').forEach(g => {
            const t = g.querySelector('text');
            if (!t) return;
            g.dataset.fixedX = t.getAttribute('x') || 0;
            g.dataset.fixedY = t.getAttribute('y') || 0;
        });
    }

    view() {
        const s = this.stage, inv = 1 / s.view.k;
        s.svg.style.setProperty('--node-ring', clamp(s.view.k, .5, 1.1) + 'px');
        s.svg.dataset.factlayer = s.layer;
        this.controls.hidden = s.layer === 'l1';
        this.controls.querySelector('[data-option="ospf"]').hidden = s.layer !== 'l3' || !s.der?.rt.edges.length;
        this.controls.querySelector('[data-option="stp"]').hidden = s.layer !== 'l2' || !this.hasStp;
        s.svg.classList.toggle('show-stp', this.options.stp);
        this.controls.querySelector('[data-option="routes"]').hidden = s.layer !== 'l3';
        s.svg.classList.toggle('all-ports', this.options.ports);
        s.svg.classList.toggle('show-routes', this.options.routes);
        s.svg.querySelectorAll('.pdot').forEach(dot => dot.setAttribute('r', PORT_DOT * inv));
        // A cable is one line until the scheme is zoomed in well; then its two directions with TX and RX.
        s.svg.dataset.duplex = s.view.k >= DUPLEX_K ? 'on' : 'off';
        s.svg.querySelectorAll('[data-fixed-x]').forEach(g => {
            const x = Number(g.dataset.fixedX), y = Number(g.dataset.fixedY);
            g.setAttribute('transform', `translate(${x} ${y}) scale(${inv}) translate(${-x} ${-y})`);
        });
        this.rails.forEach(({link, geometry: g, directions}) => {
            // The two directions run between the port dots on the node rings, as the single wire does.
            const half = Math.max(0, Math.hypot(g.pb.x - g.pa.x, g.pb.y - g.pa.y) / 2);
            const mx = (g.pa.x + g.pb.x) / 2, my = (g.pa.y + g.pb.y) / 2;
            directions.forEach(({line, arrow, labels, sign}) => {
                const point = (x, y) => ({x: mx + g.dx * x - g.dy * y, y: my + g.dy * x + g.dx * y});
                const y = -sign * 3 * inv, a = point(-sign * half, y), b = point(sign * half, y);
                Object.entries({x1: a.x, y1: a.y, x2: b.x, y2: b.y}).forEach(([k, v]) => line.setAttribute(k, v));
                const x = sign * half * .35, tip = point(x, y), p = point(x - sign * 5 * inv, y - 3 * inv), q = point(x - sign * 5 * inv, y + 3 * inv);
                arrow.setAttribute('d', `M${p.x} ${p.y} L${tip.x} ${tip.y} L${q.x} ${q.y}`);
                arrow.style.display = half * 2 * s.view.k < 28 ? 'none' : '';
                labels.forEach(label => {
                    const inset = Math.min(24 * inv, Math.max(0, half - 12 * inv));
                    const lx = (label.end === link.a ? -1 : 1) * (half - inset);
                    const at = point(lx, -sign * 13 * inv), start = point(lx, y), end = point(lx, -sign * 8 * inv);
                    label.g.style.display = half * 2 * s.view.k >= 44 && (s.lod >= 1 || s.sel?.kind === 'link' && s.sel.id === link.id) ? '' : 'none';
                    label.text.setAttribute('x', at.x); label.text.setAttribute('y', at.y);
                    Object.entries({x1: start.x, y1: start.y, x2: end.x, y2: end.y}).forEach(([k, v]) => label.lead.setAttribute(k, v));
                });
            });
        });
        this.scheduleLabels();
        const status = factsStatus(s);
        s.svg.dataset.source = status.state;
        s.r('factStatus').dataset.state = status.state;
        s.r('canvasFacts').textContent = status.text;
        s.r('issueCount').textContent = layerIssues(s).length;
        // `wan` has no overview of findings: the button and its panel are not there.
        const wan = s.reveal?.mode === 'wan';
        s.r('overview').hidden = wan;
        if (wan && !s.r('overviewPanel').hidden) s.call('closeOverlays');
        // While the page waits for the facts it asked for, the button stays busy (lab.js paintRefresh).
        const refresh = s.r('canvasRefresh');
        refresh.disabled = !s.factsLive || !s.liveDoc || refresh.dataset.state === 'busy';
        // After the texts above: the HUD measures them.
        this.renderHud();
        this.positionSubnets();
        let empty = '';
        if (s.layer === 'l3' && !this.subnets.length) empty = s.s('ui_canvas_empty_l3');
        else if (s.layer === 'l2' && (!this.l2 || (!this.l2.virtuals.size && !this.l2.segments.length))) empty = s.s('ui_canvas_empty_l2');
        s.r('canvasEmpty').textContent = empty; s.r('canvasEmpty').hidden = !empty;

    }

    // The overlay uses the same filtered nodes and derived facts as the visible layers.
    stroke(from, to, type, text) {
        const s = this.stage, a = s.model.nodes.get(from), b = s.model.nodes.get(to);
        if (!a || !b) return;
        const group = el('g', {class: type}, this.overlay);
        el('line', {x1: a.cx, y1: a.cy, x2: b.cx, y2: b.cy}, group);
        if (!text) return;
        const label = el('g', {class: 'auto-label', 'data-priority': 1}, group);
        el('text', {x: (a.cx + b.cx) / 2, y: (a.cy + b.cy) / 2 - 14, class: 'pip'}, label).textContent = text;
    }

    protocols(sel, nodes, add) {
        const s = this.stage;
        if (!this.options.ospf || !s.der) return;
        const seeds = new Set(nodes);
        if (sel?.kind === 'subnet') this.subnets.find(x => x.key === sel.id)?.members.forEach(m => seeds.add(m.nodeId));
        s.der.rt.edges.forEach(e => {
            if (sel && !seeds.has(e.a) && !seeds.has(e.b)) return;
            const state = e.miss ? '×' : String(e.state).toUpperCase();
            const text = 'OSPF · A' + e.area + ' · ' + state;
            this.stroke(e.a, e.b, e.miss ? 'missing-peer' : 'peer', text);
            nodes.add(e.a);
            nodes.add(e.b);
            const peer = id => s.model.nodes.get(id).name + ' ' + (e.ifs[id] || '?');
            add(peer(e.a) + ' ↔ ' + peer(e.b) + ' · ' + text + (e.reason ? ' · ' + e.reason : ''));
        });
    }

    // An IP is a usable destination only when it uniquely identifies a visible endpoint.
    path(id, nodes, subnets, rows, add) {
        const s = this.stage, target = this.target;
        if (!s.fx?.nodes.has(id) || !s.der || isProvider(s.model.nodes.get(id))) return;
        const name = key => s.model.nodes.get(key)?.name || '?';
        const choices = [...s.der.l3.byIp].filter(([, list]) => list.length === 1 && list[0].nodeId !== id);
        const options = '<option value="">' + esc(s.s('ui_path')) + '</option>' +
            choices.map(([ip, [m]]) => '<option value="' + esc(ip) + '">' + esc(name(m.nodeId) + ' · ' + ip) + '</option>').join('');
        if (options !== this.lastOptions) {
            const old = target.value;
            target.innerHTML = options;
            target.value = old;
            this.lastOptions = options;
        }
        target.hidden = !choices.length;
        if (!target.value) return;
        const dest = s.der.l3.byIp.get(target.value)[0].nodeId;
        const there = trace(s.model, s.fx, s.der, id, target.value);
        // Use the same border NAT assumption as reach() for an external destination.
        const last = there.hops[there.hops.length - 1];
        const border = isProvider(s.model.nodes.get(dest)) && last && last.nodeId !== id ? v4(last.iface)[0]?.ip : null;
        const reply = border || there.src;
        const back = there.ok && reply && s.der.l3.byIp.get(reply)?.length === 1
            ? trace(s.model, s.fx, s.der, dest, reply) : null;
        rows.clear();
        nodes.clear();
        subnets.clear();
        this.markReach(null);
        const show = (result, key) => {
            const way = result.path.map(name).join(' → ');
            add(s.s(key) + ' · ' + way + (result.fail ? ' · ' + result.fail.text : ' ✓'));
            result.path.forEach((node, i) => {
                nodes.add(node);
                if (i) this.stroke(result.path[i - 1], node, key.endsWith('back') ? 'return-path' : 'out-path',
                    key.endsWith('back') ? '' : String(i));
            });
        };
        show(there, 'ui_canvas_reach_there');
        if (there.ok && border) add(s.s('ui_canvas_reach_nat').replace('{$a}', name(last.nodeId) + ' ' + border));
        if (back) show(back, 'ui_canvas_reach_back');
        else if (there.ok) add(s.s('ui_canvas_reach_unknown'));
        there.hops.forEach(h => add(name(h.nodeId) + ' · ' + h.iface.name + (h.route ? ' → ' + h.route.via : '')));
    }


    // Match actual broadcast domains, never VLAN numbers alone. A trunk can carry several domains.
    focus(sel, domains, links, subnets, nodes) {
        const s = this.stage, D = s.der;
        if (this.panel.hidden) return;
        const name = id => s.model.nodes.get(id)?.name || '?';
        const port = e => name(e.nodeId) + ' ' + (s.endShown(e) ? e.text : '?');
        const cable = l => port(l.a) + ' ↔ ' + port(l.b);
        const segment = sel.kind === 'segment' && this.logical?.segments.find(p => p.id === sel.id);
        const virtual = sel.kind === 'switchvlan' && this.logical?.virtuals.get(sel.id);
        const link = segment?.link || (sel.kind === 'link' && s.model.links.find(l => l.id === sel.id));
        const endpoint = m => JSON.stringify([m.nodeId, m.iface.name]);
        const wire = m => linkOfIf(s.model, s.fx.nodes.get(m.nodeId), m.iface);
        const rows = new Set();
        const add = text => rows.add('<div>' + esc(text) + '</div>');
        let title = sel.kind === 'node' ? name(sel.id) : sel.id;
        if (virtual) {
            title = name(virtual.orig.id) + ' · VLAN ' + virtual.vlan;
            if (virtual.domain) domains.add(virtual.domain);
            nodes.add(virtual.orig.id);
        }
        if (link) {
            title = cable(link);
            if (segment?.domain) domains.add(segment.domain);
            if (!segment) D?.l2.domains.filter(d => d.links.includes(link.id)).forEach(d => domains.add(d));
            if (s.layer !== 'l2') links.add(link.id);
        }
        if (sel.kind === 'node') {
            D?.l2.domains.filter(d => d.nodes.has(sel.id)).forEach(d => domains.add(d));
            s.model.links.filter(l => [l.a, l.b].some(e => e.nodeId === sel.id)).forEach(l => links.add(l.id));
        }
        const members = [];
        this.subnets.forEach(x => x.members.forEach(m => {
            const match = sel.kind === 'subnet' ? x.key === sel.id && (!sel.member || endpoint(m) === sel.member)
                : sel.kind === 'node' ? m.nodeId === sel.id : domains.has(m.dom) || (link && !segment && wire(m) === link);
            if (!match) return;
            members.push(m);
            if (sel.kind === 'subnet') {
                if (m.dom) domains.add(m.dom);
                const l = wire(m);
                if (l) links.add(l.id);
                if (sel.member) title = name(m.nodeId) + ' · ' + this.portText(s.model.nodes.get(m.nodeId), m.iface);
            }
            if (s.layer === 'l3') subnets.add(x.key);
        }));
        if (sel.kind === 'vlan') title = [...domains][0]?.label || 'VLAN';
        if (!link && sel.kind !== 'node' && !(sel.member && links.size)) domains.forEach(d => d.links.forEach(id => links.add(id)));
        if (s.layer === 'l1') {
            s.model.links.filter(l => links.has(l.id)).forEach(l => add(cable(l)));
        } else if (s.layer === 'l2') {
            this.l2?.segments.forEach(p => {
                if (p !== segment && !(virtual && [p.va, p.vb].includes(virtual.id)) &&
                    !domains.has(p.domain) && !(links.has(p.link.id) && !domains.size)) return;
                if (this.options.stp) {
                    [[p.link.a, p.pa], [p.link.b, p.pb]].forEach(([end, iface]) => {
                        const stp = portStp(iface, p.vlan);
                        if (stp && s.endShown(end)) add(port(end) + ' · STP ' + stpShort(stp));
                    });
                }
                const trunk = p.trunk ? 'trunk · ' : '';
                add(cable(p.link) + (p.vlan == null ? '' : ' · ' + trunk + 'VLAN ' + p.vlan));
            });
        } else {
            members.forEach(m => {
                const label = name(m.nodeId) + ' ' + this.portText(s.model.nodes.get(m.nodeId), m.iface) + ' · ' + m.c.ip + '/' + m.c.pre;
                rows.add('<button type="button" data-network="' + esc(m.c.key) + '" data-endpoint="' +
                    esc(endpoint(m)) + '">' + esc(label) + '</button>');
            });
        }
        // Do not project a logical selection onto unrelated VLANs of the same trunk.
        if (s.layer !== 'l1' && sel.kind !== 'link') links.clear();
        if (s.layer !== 'l2') domains.forEach(d => {
            if (d.vlans.length) add('VLAN ' + d.vlans.join(' + ') + ' · ' + d.switches.map(name).join(', '));
        });
        if (s.layer === 'l3') {
            domains.clear();
            if (sel.kind === 'node' && this.options.routes) {
                (D?.l3.rt.byNode.get(sel.id) || []).forEach(r => add(r.dst + ' → ' + r.via + (r.why ? ' · ' + r.why : '')));
            }
            this.protocols(sel, nodes, add);
            if (sel.kind === 'node') this.path(sel.id, nodes, subnets, rows, add);
        }
        if (!rows.size) add(s.s('ui_canvas_no_layer_data'));
        s.r('focusTitle').textContent = title;
        const body = s.r('focusRows'), html = [...rows].join('');
        if (this.lastRows !== html) {
            body.innerHTML = html;
            this.lastRows = html;
        }
        s.r('focusInfo').hidden = !!(segment || virtual) && s.layer !== 'l2';
        this.panel.querySelectorAll('[data-show]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.show === s.layer)));
    }


    clearPreview() {
        if (!this.preview) return;
        this.stage.svg.querySelectorAll('.preview-edge').forEach(g => g.classList.remove('preview-edge'));
        this.preview = null;
        this.scheduleLabels();
    }

    select() {
        this.clearPreview();
        const s = this.stage, sel = s.sel, D = s.der;
        s.svg.classList.toggle('has-sel', !!sel);
        this.markReach(null);
        s.vp.querySelectorAll('.on,.sel,.connection-related,.connection-primary,.connection-dim').forEach(e => e.classList.remove('on', 'sel', 'connection-related', 'connection-primary', 'connection-dim', 'by-subnet'));
        const mark = (attr, id, primary = false) => s.svg.querySelectorAll(`[${attr}="${CSS.escape(String(id))}"]`).forEach(e => e.classList.add(...(primary ? ['on', 'sel'] : ['on'])));
        const nodes = new Set(), links = new Set(), subnets = new Set(), domains = new Set();
        s.svg.dataset.connectionFocus = sel ? 'true' : 'false';
        this.overlay?.remove();
        this.overlay = el('g', {class: 'study-overlay', 'pointer-events': 'none'}, s.L.l3);
        this.target.hidden = true;
        if (sel?.kind !== 'node' || this.source !== sel.id || s.layer !== 'l3' || s.layers.length === 1) this.target.value = '';
        this.source = sel?.kind === 'node' ? sel.id : null;
        this.panel.hidden = !sel || s.layers.length === 1;
        if (this.panel.hidden) {
            this.panel.classList.remove('folded');
            s.r('focusTitle').setAttribute('aria-expanded', 'true');
            s.r('focusTitle').textContent = '';
            s.r('focusRows').textContent = '';
            this.lastRows = null;
        }
        if (s.layer !== 'l3' || sel?.kind !== 'node') {
            this.target.textContent = '';
            this.lastOptions = null;
        }
        if (!sel) {
            if (s.layer === 'l3') this.protocols(null, nodes, () => {});
            this.scheduleLabels();
            return;
        }
        if (sel.kind === 'node') {
            nodes.add(sel.id); mark('data-node', sel.id, true);
            if (s.layer === 'l3' && D) {
                D.l3.subnets.forEach(x => { if (x.members.some(m => m.nodeId === sel.id)) subnets.add(x.key); });
                if (this.options.routes) this.markReach(sel.id);
            }
            else if (s.layer === 'l2' && this.l2) {
                this.l2.virtuals.forEach(v => { if (v.orig.id === sel.id && v.domain) domains.add(v.domain); });
                D.l2.domains.forEach(d => { if (d.nodes.has(sel.id)) domains.add(d); });
            } else s.model.links.forEach(l => { if (l.a.nodeId === sel.id || l.b.nodeId === sel.id) links.add(l.id); });
        } else if (sel.kind === 'switchvlan' && this.l2) {
            const v = this.l2.virtuals.get(sel.id);
            mark('data-virtual', sel.id, true);
            if (v && v.domain) domains.add(v.domain);
            // facts.js omits domains without host members. Their accepted switch paths still exist.
            if (v && !v.domain) {
                const vertices = new Set([v.id]);
                const grow = () => {
                    let added = false;
                    this.l2.segments.filter(p => p.active && (vertices.has(p.va) || vertices.has(p.vb))).forEach(p => {
                        p.g.classList.add('on');
                        [p.va, p.vb].filter(id => !vertices.has(id)).forEach(id => {
                            vertices.add(id);
                            added = true;
                        });
                    });
                    return added;
                };
                while (grow()) {
                    // Every round adds the vertices reached through the segments found in the round before.
                }
                vertices.forEach(id => { mark('data-virtual', id); const peer = this.l2.virtuals.get(id); if (peer) mark('data-node', peer.orig.id); });
            }
            if (v) mark('data-node', v.orig.id);
        } else if (sel.kind === 'segment' && this.l2) {
            const p = this.l2.segments.find(p => p.id === sel.id);
            if (p) {
                mark('data-segment', p.id, true); [p.link.a, p.link.b].forEach(e => nodes.add(e.nodeId)); [p.va, p.vb].forEach(id => mark('data-virtual', id));
                // The other VLANs of the same trunk cable are lit with it.
                if (p.trunk) this.l2.segments.filter(q => q.link === p.link && q !== p && q.g).forEach(q => q.g.classList.add('on'));
                if (p.pill) p.pill.classList.add('on');
            }
        } else if (sel.kind === 'link') { links.add(sel.id); mark('data-link', sel.id, true); }
        else if (sel.kind === 'subnet') { subnets.add(sel.id); mark('data-subnet', sel.id, true); }
        else if (sel.kind === 'vlan' && D) { const d = D.l2.domains.find(d => d.id === sel.id); if (d) domains.add(d); }
        this.focus(sel, domains, links, subnets, nodes);
        subnets.forEach(id => {
            const subnet = D && D.l3.subnets.find(x => x.key === id);
            mark('data-subnet', id);
            if (subnet) subnet.members.forEach(m => nodes.add(m.nodeId));

        });
        domains.forEach(d => {
            d.nodes.forEach(id => nodes.add(id));
            if (this.l2) {
                this.l2.virtuals.forEach(v => { if (v.domain === d) mark('data-virtual', v.id); });
                this.l2.segments.forEach(segment => { if (segment.domain === d) segment.g.classList.add('on'); });
            }
        });
        links.forEach(id => {
            mark('data-link', id);
            const l = s.model.links.find(l => l.id === id);
            if (l) { nodes.add(l.a.nodeId); nodes.add(l.b.nodeId); }
        });
        // The routes of a selected node and those that lead to it, with their next hops.
        if (this.options.routes && !this.target.value && sel.kind === 'node') (this.routeArrows || []).forEach(r => {
            if (r.from !== sel.id && r.to !== sel.id) return;
            r.g.classList.add('on');
            nodes.add(r.from);
            if (r.to) nodes.add(r.to);
        });
        // In route mode show both directions for the selected subnet at every zoom.
        if (sel.kind === 'subnet' && s.layer === 'l3' && D) {
            const subnet = D.l3.subnets.find(x => x.key === sel.id), members = new Set(subnet ? subnet.members.map(m => m.nodeId) : []);
            (this.routeArrows || []).forEach(r => {
                if (members.has(r.from) || (r.to && members.has(r.to))) r.g.classList.add('on', 'by-subnet');
            });
        }
        nodes.forEach(id => mark('data-node', id));
        // Never highlight other VLANs of a related chassis.
        if (this.l2 && sel.kind === 'node') this.l2.virtuals.forEach(v => { if (v.orig.id === sel.id) mark('data-virtual', v.id, true); });
        s.vp.querySelectorAll('.node,.link,.l2-virtual,.l2-chassis,.subnet-object,.subnet-edge,[data-subnet].auto-label,.route-arrow').forEach(g => {
            g.classList.add(g.classList.contains('on') ? 'connection-related' : 'connection-dim');
            if (g.classList.contains('sel')) g.classList.add('connection-primary');
        });
        this.view();
    }

    /**
     * Paints the subnet pills by what the selected node reaches (facts.js reach): connected, there and back, only there,
     * not at all or not known. Null clears it.
     *
     * @param {string|null} id node
     */
    markReach(id) {
        const s = this.stage, kinds = ['direct', 'ok', 'oneway', 'fail', 'unknown'];
        this.subnets.forEach(x => {
            if (!x.g) return;
            kinds.forEach(kind => x.g.classList.remove('reach-' + kind));
            const old = x.g.querySelector(':scope > title.reach');
            if (old) old.remove();
        });
        if (!id || !s.der || !s.fx) return;
        const map = reach(s.model, s.fx, s.der, id);
        this.subnets.forEach(x => {
            const r = map.get(x.key);
            if (!x.g || !r) return;
            x.g.classList.add('reach-' + r.kind);
            el('title', {class: 'reach'}, x.g).textContent = this.reachText(r);
        });
    }

    /**
     * One line of the reach of a subnet: its kind, the way there and back, or where it ends.
     *
     * @param {object} r see facts.js reach
     * @returns {string}
     */
    reachText(r) {
        const s = this.stage, name = id => s.model.nodes.get(id)?.name || '?';
        const way = t => t.path.map(name).join(' → ') + (t.fail ? ' ✕ ' + t.fail.text : '');
        const text = s.s('ui_canvas_reach_' + r.kind);
        const nat = r.nat ? ' (' + s.s('ui_canvas_reach_nat').replace('{$a}', name(r.nat.nodeId) + ' ' + r.nat.ip) + ')' : '';
        return [text, r.there && s.s('ui_canvas_reach_there') + ': ' + way(r.there), r.back && s.s('ui_canvas_reach_back') + ': ' + way(r.back) + nat]
            .filter(Boolean).join('\n');
    }

    scheduleLabels() {
        if (this.frame !== null) return;
        this.frame = requestAnimationFrame(() => { this.frame = null; this.layoutLabels(); });
    }

    layoutLabels() {
        const s = this.stage, svg = s.svg, root = svg.getBoundingClientRect(), inv = 1 / s.view.k;
        const labels = [...svg.querySelectorAll('.auto-label')];
        const visible = e => {
            for (let n = e; n && n !== svg; n = n.parentElement) {
                const style = getComputedStyle(n);
                if (style.visibility === 'hidden' || style.display === 'none' || Number(style.opacity) === 0) return false;
            }
            return true;
        };
        const box = e => { const r = e.getBoundingClientRect(); return {x: r.left - root.left, y: r.top - root.top, w: r.width, h: r.height}; };
        const overlaps = (a, b) => a.x < b.x + b.w + 3 && a.x + a.w + 3 > b.x && a.y < b.y + b.h + 3 && a.y + a.h + 3 > b.y;
        labels.forEach(g => { g.classList.remove('label-hidden'); g.style.translate = ''; });
        // Interface names matter to the student: each sits on its own plate, sized to the text at this zoom.
        svg.querySelectorAll('.plabel').forEach(t => {
            let bg = t.previousElementSibling;
            // The plate shares the level-of-detail classes of its text, so both appear and hide together.
            if (!bg || !bg.classList.contains('plabel-bg')) {
                bg = t.parentNode.insertBefore(el('rect', {class: ['plabel-bg', ...[...t.classList].filter(c => c !== 'plabel')].join(' ')}), t);
            }
            if (!visible(t)) { bg.setAttribute('width', 0); return; }
            const r = t.getBBox(), px = 4 * inv, py = 1.5 * inv;
            Object.entries({x: r.x - px, y: r.y - py, width: r.width + 2 * px, height: r.height + 2 * py, rx: 3 * inv})
                .forEach(([k, v]) => bg.setAttribute(k, v));
        });
        const spokes = this.spokes();
        labels.forEach(g => {
            const name = g.querySelector('.nname'), node = g.closest('.node');
            // Placed even while the layer fades in (opacity 0): the bounding box is already known then.
            if (!name || !node) return;
            // The name goes where no line leaves the node, so it does not cover the connections.
            const side = CanvasView.labelSide(spokes.get(node.dataset.node) || []), gap = 4 * inv;
            const lines = [name, ...[...g.querySelectorAll('.nsub,.nadj')].filter(visible)];
            const heights = lines.map(t => t.getBBox().height), total = heights.reduce((a, b) => a + b, 0) + gap * (lines.length - 1);
            const x = side === 'right' ? 33 : side === 'left' ? -33 : 0;
            let y = side === 'bottom' ? (s.layer === 'l2' ? 23 : 25) : side === 'top' ? -25 - total : -total / 2;
            lines.forEach((t, i) => {
                t.setAttribute('dy', '0'); t.setAttribute('x', x); t.setAttribute('y', y);
                t.style.textAnchor = side === 'right' ? 'start' : side === 'left' ? 'end' : '';
                y += heights[i] + gap;
            });
            g.dataset.side = side;
        });
        if (!this.leads) return;
        this.leads.textContent = '';
        const occupied = [...svg.querySelectorAll('.node .ico,.l2-virtual > rect,.subnet-object rect,.drawing text,.duplex-label')]
            .filter(visible).map(box).filter(r => r.w && r.h);
        // Keep endpoint labels whole near the edge. Other labels stay anchored while panning.
        labels.map(g => {
            const texts = [...g.querySelectorAll('text')].filter(visible);
            if (!texts.length) return null;
            const boxes = texts.map(box), x = Math.min(...boxes.map(b => b.x)), y = Math.min(...boxes.map(b => b.y));
            return {g, r: {x, y, w: Math.max(...boxes.map(b => b.x + b.w)) - x, h: Math.max(...boxes.map(b => b.y + b.h)) - y},
                priority: Number(g.dataset.priority || 2) - (g.closest('.sel') ? 20 : g.closest('.on') ? 10 : 0)};
        }).filter(Boolean).sort((a, b) => a.priority - b.priority).forEach(({g, r, priority}) => {
                const offsets = [[0, 0]];
                for (const d of [14, 28, 44, 64, 88]) {
                    offsets.push([0, -d], [0, d], [-d, 0], [d, 0], [-d, -d], [d, -d], [-d, d], [d, d]);
                    if (priority > 1 && d >= 44) break;
                }
                const offset = offsets.find(([dx, dy]) => {
                    const c = {...r, x: r.x + dx, y: r.y + dy};
                    if (g.dataset.member && (c.x < 2 || c.x + c.w > root.width - 2)) return false;
                    return !occupied.some(b => overlaps(c, b));
                });
                if (!offset) { g.classList.add('label-hidden'); return; }
                const [dx, dy] = offset;
                // Individual translate is applied in the parent scene coordinates, before the SVG transform.
                g.style.translate = `${dx * inv}px ${dy * inv}px`;
                occupied.push({...r, x: r.x + dx, y: r.y + dy});
                if (Math.hypot(dx, dy) >= 14) {
                    const x = r.x + r.w / 2, y = r.y + r.h / 2;
                    el('line', {class: 'label-lead', x1: (x - s.view.tx) * inv, y1: (y - s.view.ty) * inv,
                        x2: (x + dx - s.view.tx) * inv, y2: (y + dy - s.view.ty) * inv}, this.leads);
                }
            });
    }
}
