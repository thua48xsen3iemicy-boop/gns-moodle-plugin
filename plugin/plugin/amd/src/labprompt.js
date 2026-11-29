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
 * The lab as the prompts for a neural network tell it ([[LAB]] of prompts/checks.*.md and prompts/setup.*.md): every device
 * with its system and, for Linux, how it configures its network (and `internet: true` on the provider of the lab) and the
 * interfaces it is cabled by, each with its
 * peer, its segment and address, and its name in the guest where the name is known; then the segments with their planned
 * addresses.
 *
 * Pure functions without DOM access. The checks block (checksform.js: lab editor and activity form) and the setup block
 * (setupform.js) give the same input, so both prompts describe a lab the same way.
 *
 * @module     mod_gns3lab/labprompt
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */

import {parseSubnet, plan} from 'mod_gns3lab/segments';

/** Families of systems of the image catalog (manager CONTRACTS §2.6 `os`). */
export const FAMILIES = ["linux", "windows", "routeros", "ios", "vpcs", "other"];

/** The network mechanisms of a Linux guest (manager CONTRACTS §2.6 `net_config`, manager 0.45.0). */
export const LINUX_NETWORKS = ["ifupdown", "networkmanager", "netplan", "networkd"];

/**
 * How a Linux device configures its network, as the image catalog says: the prompt names it so that a step or a script
 * uses that mechanism instead of trying every one.
 *
 * @param {Object|null} node device {net_config}
 * @return {string|null} ifupdown, networkmanager, netplan or networkd; null when unknown or not Linux
 */
export const networkOf = node => (node && LINUX_NETWORKS.includes(node.net_config) ? node.net_config : null);

/**
 * The family of the system of a device: the catalog's `os`, else what its kind and guest tell, else null.
 *
 * @param {Object|null} node device {kind, guest, os}
 * @return {string|null}
 */
export const familyOf = node => {
  if (!node) {
    return null;
  }
  const family = node.os && typeof node.os === "object" ? node.os.family : node.os;
  if (FAMILIES.includes(family)) {
    return family;
  }
  return node.kind === "iou" ? "ios" : node.kind === "vpcs" ? "vpcs" : node.guest === "routeros" ? "routeros" : null;
};

/**
 * The shell of a script or a setup step on a device: RouterOS for MikroTik, PowerShell for Windows, else `sh` (the slot
 * runs /bin/sh).
 *
 * @param {Object|null} node device {kind, guest, os}
 * @return {string}
 */
export const shellOf = node => {
  const family = familyOf(node);
  return family === "routeros" ? "routeros" : family === "windows" ? "powershell" : "sh";
};

/**
 * The name of an interface in the guest where it does not depend on the guest: IOS names it as GNS3 does, RouterOS
 * numbers its ether ports from 1 in the order of the adapters. Linux and Windows choose names of their own (and random
 * ones with random_ifnames): the prompt tells how to find those by the adapter (by MAC). VPCS has one interface and
 * no name for it.
 *
 * @param {string|null} family family of the system
 * @param {number} adapter adapter
 * @param {string} name port name of GNS3
 * @return {string|null}
 */
export const guestName = (family, adapter, name) => family === "ios" ? name
  : family === "routeros" ? `ether${adapter + 1}` : null;

const endKey = e => `${e.node}|${e.adapter}/${e.port}`;
const isEnd = e => !!e && typeof e.node === "string" && Number.isInteger(e.adapter) && Number.isInteger(e.port);

/**
 * The lab for a prompt.
 *
 * @param {Object} lab nodes [{name, image, kind, category, os ({family, name} or null), guest, net_config, uplink_port
 *     (adapter or null), random_ifnames, ports [{adapter, port, name}] (none: names "adapter/port")}], links [{a, b}] (ends {node,
 *     adapter, port}), segments (as in the lab definition gns3lab.lab/2: name, subnet.fixed, vlan.fixed, gateway,
 *     members, configure)
 * @param {Function} [extra] node → fields of its block (scripts, step, shell) put after kind and category
 * @return {{nodes: Array, segments: Array}} segments only when the lab has some
 */
export const promptLab = (lab, extra = () => ({})) => {
  const nodes = Array.isArray(lab.nodes) ? lab.nodes : [];
  const byName = new Map(nodes.map(n => [n.name, n]));
  const portName = e => {
    const node = byName.get(e.node);
    const port = node && Array.isArray(node.ports) ? node.ports.find(p => p.adapter === e.adapter && p.port === e.port) : null;
    return port && port.name ? port.name : `${e.adapter}/${e.port}`;
  };
  const endText = e => `${e.node} ${portName(e)}`;
  /* the peer of every cabled port */
  const peers = new Map();
  (Array.isArray(lab.links) ? lab.links : []).forEach(l => {
    if (isEnd(l && l.a) && isEnd(l.b)) {
      peers.set(endKey(l.a), l.b);
      peers.set(endKey(l.b), l.a);
    }
  });
  /* the segments with the addresses the lab manager gives (segments.js plan), and the segment of every member port */
  const inSegment = new Map();
  const segments = (Array.isArray(lab.segments) ? lab.segments : []).filter(g => g && typeof g === "object").map(g => {
    const subnet = g.subnet && typeof g.subnet === "object" ? g.subnet.fixed || null
      : (typeof g.subnet === "string" ? g.subnet : null);
    const net = parseSubnet(subnet);
    const members = (Array.isArray(g.members) ? g.members : []).filter(isEnd);
    const gateway = isEnd(g.gateway) ? g.gateway : null;
    const addresses = net ? plan(net, gateway, members) : null;
    const ip = value => (value && net ? `${value}/${net.prefix}` : null);
    const out = {name: String(g.name || ""), subnet};
    if (g.vlan && g.vlan.fixed !== undefined) {
      out.vlan = g.vlan.fixed;
    }
    out.configure = g.configure === "student" ? "student" : "manager";
    const mark = (e, address) => inSegment.set(endKey(e), {segment: out.name, address, configure: out.configure});
    if (gateway) {
      out.gateway = Object.assign({port: endText(gateway)}, ip(addresses && addresses.gateway) ? {ip: ip(addresses.gateway)} : {});
      mark(gateway, ip(addresses && addresses.gateway));
    }
    out.members = members.map((m, j) => {
      const address = ip(addresses && addresses.members[j]);
      mark(m, address);
      return Object.assign({port: endText(m)}, address ? {ip: address} : {});
    });
    return out;
  });
  const out = nodes.map(n => {
    const family = familyOf(n);
    const network = family === "linux" || family === null ? networkOf(n) : null;
    const os = family || network ? Object.assign({family: family || "linux"}, n.os && n.os.name ? {name: String(n.os.name)} : {},
      network ? {network} : {}) : null;
    const ports = Array.isArray(n.ports) && n.ports.length ? n.ports
      : [...new Set([...peers.keys(), ...inSegment.keys()].filter(k => k.startsWith(n.name + "|")))].map(k => {
        const [adapter, port] = k.slice(n.name.length + 1).split("/").map(Number);
        return {adapter, port};
      });
    const interfaces = ports.filter(p => p.adapter !== n.uplink_port).map(p => {
      const end = {node: n.name, adapter: p.adapter, port: p.port};
      const peer = peers.get(endKey(end)), seg = inSegment.get(endKey(end));
      if (!peer && !seg) {
        return null; // a free port tells the prompt nothing
      }
      const name = p.name || `${p.adapter}/${p.port}`;
      const item = {port: name, adapter: p.adapter};
      const guest = guestName(family, p.adapter, name);
      if (guest) {
        item.guest = guest;
      }
      item.peer = peer ? endText(peer) : null;
      if (seg) {
        item.segment = seg.segment;
        if (seg.address) {
          item.address = seg.address;
        }
      }
      return item;
    }).filter(Boolean);
    return Object.assign({name: n.name, image: n.image || "", kind: n.kind || "", category: n.category || "", os},
      Number.isInteger(n.uplink_port) ? {internet: true} : {}, extra(n), n.random_ifnames ? {random_ifnames: true} : {},
      {interfaces});
  });
  return segments.length ? {nodes: out, segments} : {nodes: out};
};
