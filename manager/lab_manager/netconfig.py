"""Guest network setup for lab segments: one script per QEMU node (lab constructor README §4.1).

The script runs once as a `ProvisionCommand` through QGA, after the commands of the image. It
  1. checks that the network mechanism declared by the image (`net_config`) really runs in the guest,
  2. finds the interfaces by MAC (the guest's ethernet interfaces sorted by MAC; adapter N is the N-th,
     because GNS3 gives adapter N the base MAC + N), never by name,
  3. writes the files of the mechanism, removes what would override them, and applies them (ifupdown: the
     interfaces first go down with their old stanzas and their DHCP clients are stopped),
  4. switches cloud-init's network part off (when the guest has cloud-init), so that it cannot rewrite the files
     on the next boot.

Nothing but validated addresses (ipaddress) and adapter numbers is put into the text: the guest's
MAC and interface names are read in the guest and checked there against a pattern. Set ROOT in the
environment to run the script against a fake tree (tests); in the guest it is empty.

`routeros` (MikroTik CHR) is no /bin/sh mechanism: its agent runs the command as a RouterOS script (slot 0.15.0,
CONTRACTS 4.2), so routeros_script() writes one. Same rules: adapter N is the N-th ethernet interface by ascending
MAC, addresses and the default route are static and survive a reboot (RouterOS keeps every change).
"""

from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Interface

MECHANISMS = ("ifupdown", "networkmanager", "netplan", "networkd")  # /bin/sh scripts
NET_CONFIGS = (*MECHANISMS, "routeros")  # what images.json may declare
MAX_SCRIPT = 8192  # ProvisionCommand.command of the slot
TIMEOUT_SECONDS = 120


class ScriptTooLarge(ValueError):
    pass


@dataclass(frozen=True)
class Iface:
    adapter: int
    address: IPv4Interface
    gateway: IPv4Address | None = None  # Default route through this address, on this interface


PRELUDE = r'''set -eu
R="${ROOT-}"
die() { echo "$*" >&2; exit 1; }
has() { command -v "$1" >/dev/null 2>&1; }
active() { systemctl is-active --quiet "$1" 2>/dev/null; }
cloud_off() {
  if [ -d "$R/etc/cloud/cloud.cfg.d" ]; then
    printf 'network: {config: disabled}\n' > "$R/etc/cloud/cloud.cfg.d/99-gns3lab-network.cfg"
  fi
}
finish() { cloud_off; apply; }
found=none
if active NetworkManager; then found=networkmanager
elif has netplan && active systemd-networkd; then found=netplan
elif active systemd-networkd; then found=networkd
elif has ifup; then found=ifupdown; fi
'''

# The declared mechanism must be the one that works in the guest (lab constructor README §4.1).
CHECKS = {
    "ifupdown": "has ifup && ! active NetworkManager && ! active systemd-networkd",
    "networkmanager": "active NetworkManager",
    "netplan": "has netplan && active systemd-networkd",
    "networkd": "active systemd-networkd",
}

FIND = r'''list=$(for p in "$R"/sys/class/net/*; do
  n=${p##*/}
  if [ "$n" = lo ]; then continue; fi
  case $(readlink -f "$p") in */virtual/*) continue;; esac
  t=1
  if [ -r "$p/type" ]; then read t < "$p/type"; fi
  if [ "$t" != 1 ]; then continue; fi
  read a < "$p/address" || continue
  echo "$(echo "$a" | tr A-F a-f) $n"
done | sort)
pick() {
  line=$(printf '%s\n' "$list" | sed -n "$(($1 + 1))p")
  if [ -z "$line" ]; then die "adapter $1 not found in the guest"; fi
  MAC=${line% *}
  IF=${line#* }
  case $MAC in *[!0-9a-f:]*) die "bad MAC of adapter $1";; esac
  if [ ${#MAC} -ne 17 ]; then die "bad MAC of adapter $1"; fi
  case $IF in *[!A-Za-z0-9_.-]*|'') die "bad interface name of adapter $1";; esac
  MACH=$(printf %s "$MAC" | tr -d :)
}
'''

# The guest may still be asking DHCP for an interface (ifup@<if> of allow-hotplug; without a server dhclient tries for
# minutes and writes no pid file until it has a lease). That ifup holds the interface's lock, and ifdown would wait
# for it past the time of the command: stop the unit and the dhclient of the interface first (ifupdown here, ifnames).
DHCP_STOP = r'''t() { if has timeout; then timeout -k 5 20 "$@"; else "$@"; fi; }
nodhcp() {
  for c in /proc/[0-9]*/cmdline; do
    l=$(tr '\0' ' ' < "$c" 2>/dev/null) || continue
    case $l in dhclient*" $1 "|*/dhclient*" $1 ") c=${c#/proc/}; kill "${c%/cmdline}" 2>/dev/null || true;; esac
  done
}
'''

# cfg ADAPTER ADDRESS/PREFIX NETMASK [GATEWAY] writes the config; finish = cloud_off + apply.
BODIES = {
    "ifupdown": DHCP_STOP + r'''D="$R/etc/network"
F="$D/interfaces.d/gns3lab"
N="$D/gns3lab.new"
mkdir -p "$D/interfaces.d"
: > "$N"
NAMES=""
cfg() {
  pick "$1"
  { echo "auto $IF"; echo "iface $IF inet static"; echo "    address ${2%/*}"; echo "    netmask $3"
    if [ -n "${4-}" ]; then echo "    gateway $4"; fi; } >> "$N"
  NAMES="$NAMES $IF"
}
apply() {
  # Down with the stanza the interface came up with, before any file changes: an ifdown that reads the new static
  # stanza leaves the DHCP client of the old one running, and dhcpcd then adds a 169.254.x.x address (IPv4LL).
  for i in $NAMES; do
    if has systemctl; then t systemctl stop "ifup@$i.service" >/dev/null 2>&1 || true; fi
    nodhcp "$i"
    t ifdown --force "$i" >/dev/null 2>&1 || true
    if has dhcpcd; then dhcpcd -x "$i" >/dev/null 2>&1 || true; fi
  done
  mv "$N" "$F"
  if ! grep -Eqs '^[[:space:]]*source(-directory)?[[:space:]]+/etc/network/interfaces\.d' "$D/interfaces"; then
    echo 'source /etc/network/interfaces.d/*' >> "$D/interfaces"
  fi
  for f in "$D/interfaces" "$D"/interfaces.d/*; do
    if [ ! -f "$f" ] || [ "$f" = "$F" ]; then continue; fi
    awk -v "names=$NAMES" 'BEGIN { n = split(names, a, " "); for (i = 1; i <= n; i++) mine[a[i]] = 1 }
/^[[:space:]]*(auto|allow-[a-z-]+|iface|mapping|source|source-directory|no-auto-down|no-scripts)[[:space:]]/ {
  skip = 0
  if ($1 == "iface" && ($2 in mine)) skip = 1
  else if ($1 == "auto" || $1 ~ /^allow-/) {
    out = $1; hit = 0; kept = 0
    for (i = 2; i <= NF; i++) { if ($i in mine) hit = 1; else { out = out " " $i; kept = 1 } }
    if (hit) { if (kept) print out; else print "# gns3lab: " $0; next }
  }
}
skip { print "# gns3lab: " $0; next }
{ print }' "$f" > "$f.gns3lab-tmp"
    cat "$f.gns3lab-tmp" > "$f"
    rm -f "$f.gns3lab-tmp"
  done
  for i in $NAMES; do
    ifdown --force "$i" || true
    if has ip; then ip -4 addr flush dev "$i" || true; fi  # What the old DHCP client left
    ifup "$i"
  done
}
''',
    "networkmanager": r'''D="$R/etc/NetworkManager"
umask 077
mkdir -p "$D/conf.d" "$D/system-connections"
printf '[main]\nno-auto-default=*\n' > "$D/conf.d/90-gns3lab.conf"
IDS=""
cfg() {
  pick "$1"
  id=gns3lab-$MACH
  f="$D/system-connections/$id.nmconnection"
  { printf '[connection]\nid=%s\ntype=ethernet\nuuid=00000000-0000-4000-8000-%s\nautoconnect-priority=100\n\n' "$id" "$MACH"
    printf '[ethernet]\nmac-address=%s\n\n' "$MAC"
    printf '[ipv4]\nmethod=manual\naddress1=%s%s\n' "$2" "${4:+,$4}"; } > "$f"
  chmod 600 "$f"
  IDS="$IDS $id"
}
apply() {
  nmcli connection reload
  for id in $IDS; do nmcli connection up "$id"; done
}
''',
    "netplan": r'''D="$R/etc/netplan"
F="$D/90-gns3lab.yaml"
umask 077
mkdir -p "$D/gns3lab-disabled"
for f in "$D"/*.yaml; do
  if [ -f "$f" ] && [ "$f" != "$F" ]; then mv "$f" "$D/gns3lab-disabled/"; fi
done
printf 'network:\n  version: 2\n  renderer: networkd\n  ethernets:\n' > "$F"
cfg() {
  pick "$1"
  { printf '    gns3lab%s:\n      match:\n        macaddress: "%s"\n      dhcp4: false\n      addresses: [%s]\n' "$1" "$MAC" "$2"
    if [ -n "${4-}" ]; then printf '      routes:\n        - to: 0.0.0.0/0\n          via: %s\n' "$4"; fi; } >> "$F"
}
apply() {
  chmod 600 "$F"
  netplan apply
}
''',
    "networkd": r'''D="$R/etc/systemd/network"
mkdir -p "$D"
NAMES=""
cfg() {
  pick "$1"
  { printf '[Match]\nMACAddress=%s\n\n[Network]\nDHCP=no\nAddress=%s\n' "$MAC" "$2"
    if [ -n "${4-}" ]; then printf 'Gateway=%s\n' "$4"; fi; } > "$D/10-gns3lab-$MACH.network"
  NAMES="$NAMES $IF"
}
apply() {
  networkctl reload
  for i in $NAMES; do networkctl reconfigure "$i"; done
}
''',
}


# RouterOS: ethernet interfaces into an array keyed by MAC. RouterOS keeps the keys of an array sorted, and its
# MACs are upper case of one length, so `ids` lists them by ascending MAC: adapter N is item N. What the script
# set before (comment gns3lab) is removed first, so running it again gives the same result.
ROUTEROS_PRELUDE = ''':local macs ({})
:foreach i in=[/interface ethernet find] do={:set ($macs->[/interface ethernet get $i mac-address]) $i}
:local ids ({})
:foreach m,i in=$macs do={:set ids ($ids, $i)}
/ip address remove [find comment="gns3lab"]
/ip route remove [find comment="gns3lab"]
'''


# The slot runs the script as soon as the agent answers; RouterOS may still be bringing its ports up then.
ROUTEROS_WAIT_SECONDS = 90  # within TIMEOUT_SECONDS of the command


def routeros_script(ifaces: list[Iface]) -> str:
    need = max(int(i.adapter) for i in ifaces) + 1
    parts = [f':local t 0\n:while ([:len [/interface ethernet find]] < {need} && $t < {ROUTEROS_WAIT_SECONDS}) '
             f'do={{:delay 1s; :set t ($t + 1)}}\n', ROUTEROS_PRELUDE]
    for iface in sorted(ifaces, key=lambda i: i.adapter):
        n = int(iface.adapter)
        parts.append(
            f':if ([:len $ids] <= {n}) do={{:error "adapter {n} not found in the guest"}}\n'
            f':local n{n} [/interface ethernet get [:pick $ids {n}] name]\n'
            # The default configuration of CHR asks DHCP on ether1: a static address replaces it.
            f'/ip dhcp-client remove [find interface=$n{n}]\n'
            f'/ip address add address={iface.address} interface=$n{n} comment=gns3lab\n'
        )
        if iface.gateway is not None:
            parts.append(f'/ip route add dst-address=0.0.0.0/0 gateway={iface.gateway} comment=gns3lab\n')
    return "".join(parts)


def script(mechanism: str, ifaces: list[Iface]) -> str:
    """The provisioning script for `ifaces` of one node (non-empty, by ascending adapter)."""
    if mechanism == "routeros":
        text = routeros_script(ifaces)
        if len(text) > MAX_SCRIPT:
            raise ScriptTooLarge(f"network script is {len(text)} characters, the slot takes {MAX_SCRIPT}")
        return text
    if mechanism not in MECHANISMS:
        raise ValueError(f"unknown net_config {mechanism!r}")
    parts = [PRELUDE,
             f'if ! {{ {CHECKS[mechanism]}; }}; then die "net_config mismatch: declared {mechanism}, found $found"; fi\n',
             FIND, BODIES[mechanism]]
    for iface in sorted(ifaces, key=lambda i: i.adapter):
        args = [str(int(iface.adapter)), str(iface.address), str(iface.address.network.netmask)]
        if iface.gateway is not None:
            args.append(str(iface.gateway))
        parts.append("cfg " + " ".join(args) + "\n")
    parts.append("finish\n")
    text = "".join(parts)
    if len(text) > MAX_SCRIPT:
        raise ScriptTooLarge(f"network script is {len(text)} characters, the slot takes {MAX_SCRIPT}")
    return text
