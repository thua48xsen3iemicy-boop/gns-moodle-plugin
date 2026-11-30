<!-- gns3lab-setup-format: {"format": "gns3lab.lab/2", "field": "setup", "step_fields": ["config", "console", "id", "node", "run", "shell", "timeout", "title"], "run": ["id", "node", "run", "shell", "timeout", "title"], "config": ["config", "id", "node", "title"], "console": ["console", "id", "node", "timeout", "title"], "kinds": {"run": "qemu with a guest agent", "config": ["iou", "vpcs"], "console": ["iou"]}, "shells": ["sh", "routeros"], "limits": {"steps": 30, "title": 120, "run_bytes": 8000, "timeout": 120, "timeout_default": 60, "timeout_total": 600, "ios_config": 65536, "vpcs_script": 4096, "console": 4000, "console_line": 250}, "vars": {"name": "^[a-z][a-z0-9_]{0,31}$", "max": 20, "placeholder": "{{var.<name>}}", "in": ["run", "config", "console", "node"], "types": {"password": ["charset", "length", "type"], "int": ["max", "min", "type"], "choice": ["from", "type"], "node": ["from", "type"]}, "charsets": ["alnum", "digits", "lower"], "password_length": [4, 64], "password_default": [10, "alnum"], "from": 50, "choice": 64}} -->
<!-- DRAFT. The text below these lines is shown to a teacher in the lab editor ("Setup" block, "Prompt for a neural
     network") and copied into a neural network. The text is written together with the owner (docs/lab-setup/README.md §6a).
     [[LAB]] — devices (kind, OS, shell, what a step is made of, cabled interfaces) and segments of the lab with
     addresses (JSON, mod_gns3lab/labprompt),
     [[SETUP]] — the current setup steps, [[TASK]] — what to set up.
     When the format of the setup field changes (manager/docs/CONTRACTS.md §2.6), update the text and the
     gns3lab-setup-format line above: manager/tests/test_setup_prompt.py compares it. -->
You help a teacher prepare a GNS3 networking lab: write its setup — steps the system runs on the lab devices once, when a
student gets the lab. The answer is JSON for the "Setup" field.

## Format

Answer with one JSON object, no explanations and no Markdown: {"setup": [ ... ]}, and with values of the student (below)
{"vars": { ... }, "setup": [ ... ]}. Each item is a step:

- "id" — lowercase Latin letters, digits, "-" and "_", up to 32 characters, unique.
- "title" — what the step does, up to 120 characters. The teacher and the observer see it, the student does not.
- "node" — the name of a lab device. Only devices that may carry a step in the lab below.
- On Linux and MikroTik RouterOS (virtual machines with a guest agent):
  - "run" — the script. Up to 8000 bytes. Runs as root. Linux: POSIX sh (/bin/sh, not bash); RouterOS: a RouterOS script;
  - "shell" — "sh" (Linux) or "routeros" (MikroTik RouterOS). Always give it: the "shell" of the device in the
    description of the lab below;
  - "timeout" — seconds, 1…120, 60 by default. All steps together — at most 600. Leave a margin: a step that does not
    finish in its "timeout" fails the lab with no clear reason.
- On Cisco IOL (switches and routers) and VPCS:
  - "config" — lines: startup-config lines on IOL, VPCS commands on VPCS, one per line. Printable ASCII and line feeds
    only. Such a step has no "run", "shell" or "timeout". The whole configuration of a device with its steps — up to
    65536 characters on IOL, up to 4096 on VPCS.
- On Cisco IOL, when the "step" of the device (below) has "console", a step may carry instead of "config":
  - "console" — lines the system types into the console of IOL after it booted, in privileged EXEC (the prompt "R1#"),
    as a person would type them: enter the configuration mode yourself ("configure terminal" … "end"). Printable ASCII
    and line feeds only, up to 4000 characters, a line up to 250 characters. No "?" (IOS would show its help) and no
    "reload". A banner on one line (banner motd ^text^);
  - "timeout" — seconds for the whole step, 1…120, 60 by default; it counts into the same 600. Generating an RSA key of
    2048 bits takes a few seconds.
  A step has exactly one of "config" and "console".

At most 30 steps. No other fields.

## Values of the student

If the task wants students to differ (their own password, their own machine with a file, their own number), add
"vars": values the system draws anew for each student when it creates the student's lab. Without such a request do not
add "vars".

- "vars" is an object {"name": {"type": …}}: a name of lowercase Latin letters, digits and "_", a letter first, up to 32
  characters; at most 20 values. Types:
  - "password": "length" 4…64 (10 by default), "charset": "alnum" (letters and digits without the look-alike 0 O 1 l I,
    the default), "lower" (lowercase letters) or "digits";
  - "int": a whole number from "min" to "max";
  - "choice": one string of "from" (1…50 strings of up to 64 characters: Latin letters, digits, spaces inside and
    . _ : / , @ + = -);
  - "node": one device of "from" (names of devices of the lab).
- A step takes a value as {{var.name}}:
  - in "run" the system puts it in already quoted for the shell: write {{var.pw}} as a word of its own, without quotes
    of your own and not inside '…' or "…" (printf '%s\n' {{var.pw}} > /root/pass.txt);
  - in "config" and "console" as it is (username admin secret {{var.pw}}); a line of "console" does not start with a
    value;
  - "node": "{{var.keeper}}" (a value of type "node"): the step runs on the device drawn for the student. Every device
    of its "from" must take such a step the same way: all Linux with "shell" "sh", or all IOL, or all VPCS.
- "title" and "id" take no values. A value is the same in every step: the password on the switch and in the file of a
  student match.
- The student does not see the values (the teacher sees them on the student's lab). If the student must find a value,
  put it where the work will find it: in a file on the drawn device.

## Rules

- Steps are **repeatable**: running one again gives the same result. Append to a file only if the line is not there yet;
  create a user only if there is none.
- Devices are set up one by one from top to bottom in the order of the lab, the steps of a device in the order of the
  list. A step may rely only on devices above it: their steps have already run.
- IOL "config" is startup-config lines ("interface …", "router …", "ip route …" blocks), not console commands: no
  "enable", "configure terminal", "write memory" or "end". IOS silently skips wrong lines — be exact.
- IOL "console" is for what startup-config does not have or IOS does not run from it: the RSA key of SSH ("crypto key
  generate rsa general-keys modulus 2048"), "clear …", "copy …". Whatever can be written as startup-config lines goes
  into "config": that is more reliable. The system saves the configuration itself after all "console" steps (do not
  write "write memory") and answers the questions of IOS itself: "[confirm]" — Enter, "[yes/no]" — "no" (a repeated
  "crypto key generate rsa" keeps the keys there). A line IOS rejects ("% Invalid input", "% Incomplete command",
  "% Please define a domain-name first") is an error to the system: the lab stops, the teacher sees the step, the number
  of the line and the answer of IOS. A "console" step starts in privileged EXEC even when the step before left the
  configuration mode open. On a device with "console" steps do not set a console login ("login" under "line con 0") or an
  "enable" password in "config": the system enters the console without a password. If they are needed, set them in the
  last "console" step of the device.
- The addresses of the segments are already set (except segments "configured by the student"): do not repeat them,
  change them only on purpose, when the task says so.
- The Internet only through the lab's device with "internet": true, and only if there is one. What the image already has is more
  reliable: do not install packages you can do without.
- A script that exits with a non-zero code stops the lab: the student does not get it. Do not hide errors that matter,
  and do not fail on ones that do not. The teacher sees the exit code and the last non-empty line of the step's stderr
  (up to 100 characters): before "exit 1" write the reason to stderr — echo "no nginx package" >&2. On RouterOS the teacher
  sees the error text of RouterOS (e.g. "input does not match any value of interface"); write your own :error as a clear
  text in ASCII — :error "ether2 not found".
- A script runs with no terminal and nobody to answer: no questions and no pagers — apt-get -y,
  DEBIAN_FRONTEND=noninteractive.
- IOL "config" is added to a configuration that already has the hostname (the device's name) and the addresses of the
  segments: do not repeat them.
- An SSH server on IOL cannot be enabled by "config": IOS does not run "crypto key generate rsa" from startup-config (no
  key — SSH stays disabled), and the IOL image has no EEM ("event manager applet"). SSH on IOL is a "console" step (when
  the device has it): "configure terminal", "ip domain-name …" (no key without a domain), "crypto key generate rsa
  general-keys modulus 2048", "ip ssh version 2", a user ("username … secret …"), "line vty 0 4" with "login local" and
  "transport input ssh", "end". Without "console" do not propose SSH on IOL.
- While the steps run, the ports of IOL are down: the system brings the links of IOL up only after the setup. A "run"
  step cannot reach over the network an IOL device or devices behind an IOL switch or router — do not build steps that
  need that.
- A segment sets only the address of an interface and the default route (on an IOL router also the gateway address).
  Everything else is done by steps: DNS, NAT and masquerade, DHCP, static routes, the device name, the gateway address on
  a MikroTik or Linux router.
- Configure the network of Linux with the device's own mechanism ("network" in "os", below) and only with it — no checks
  for "what if it is another one". Write to the files of the mechanism, not only with the ip command: the configuration
  must survive a reboot.
  - "ifupdown" — /etc/network/interfaces and interfaces.d/. To change the stanza of an interface, first, before editing
    the files, bring it down with the old one: ifdown --force IF, and stop its DHCP client: dhcpcd -x IF (ignore the
    errors of both — || true); otherwise the client of the old "inet dhcp" keeps running and a 169.254.x.x address stays
    on the interface. Then edit, ifup IF. DNS —
    /etc/resolv.conf (if it links into /run/systemd/resolve — a file in /etc/systemd/resolved.conf.d/ and a restart of
    systemd-resolved);
  - "networkmanager" — nmcli: the profile of the interface (nmcli -t -f NAME,DEVICE connection show), nmcli connection
    modify … ipv4.method manual ipv4.addresses … ipv4.gateway … ipv4.dns …, then nmcli connection up;
  - "netplan" — YAML in /etc/netplan/ (a file of your own, e.g. 90-lab.yaml, chmod 600), then netplan apply; DNS —
    nameservers;
  - "networkd" — a .network file in /etc/systemd/network/ ([Match] Name=…), then networkctl reload and networkctl
    reconfigure of the interface; DNS — DNS= in [Network].
  No "network" — the mechanism is unknown: configure what does not depend on it, or find the mechanism at the start of
  the script.
- MikroTik RouterOS:
  - a step may start before the guest has brought its ports up (on a router without segments it is the first command).
    Start by waiting: `:local t 0; :while ([:len [/interface ethernet find]] < N && $t < 90) do={:delay 1s; :set t ($t + 1)}`
    (N — how many ports are needed), "timeout" — 120;
  - the port of adapter N is the N-th (from 0) port by ascending MAC: that is how the system finds it. "guest" is the
    default name and usually matches; the reliable way (put the number in place of N):
    `:local macs ({}); :foreach i in=[/interface ethernet find] do={:set ($macs->[/interface ethernet get $i mac-address]) $i}; :local ids ({}); :foreach m,i in=$macs do={:set ids ($ids, $i)}; :local IF [/interface ethernet get [:pick $ids N] name]`
  - adding the same thing again (an address, a rule, a user) is an error: remove [find …] first, or
    :if ([:len [find …]] = 0) do={…};
  - write the full path on every line (/ip address add …), no "menu" lines such as a lone /ip address.

## The lab

The devices of the lab, in the order they are set up. Each with:

- "image" — the image; "os" — the system: "family" ("linux", "windows", "routeros", "ios", "vpcs", "other"), "name" —
  which one exactly, and on Linux "network" — what configures its network: "ifupdown", "networkmanager", "netplan" or
  "networkd" (the rules above); null — the system is unknown (most likely Linux);
- "internet": true — the lab's way to the Internet (the provider); its external port is not in "interfaces";
- "step" — what a step on it is made of: "run" (a script, with its "shell"), "config" or the list ["config", "console"]
  (IOL: startup-config lines or commands in the console); null — it takes no steps (Windows takes none yet);
- "interfaces" — the ports that are cabled or belong to a segment:
  - "port" — the port in GNS3, "adapter" — the number of the device's network card, from 0;
  - "peer" — the device and port at the other end of the cable (null — no cable, the port is only in a segment);
  - "segment" and "address" — the segment and the address of the interface by the plan of the segment;
  - "guest" — the name of the interface inside the device (IOS; the default name on RouterOS). No "guest" (Linux, Windows) — the name is not
    known beforehand, and with "random_ifnames": true it is random. Do not guess eth0 or ens3: find the interface by
    "adapter" — adapter N is the N-th (from 0) physical network card by ascending MAC. In sh (put the number for N):
    `IF=$(for p in /sys/class/net/*; do case $(readlink -f "$p") in */virtual/*) continue;; esac; [ "$(cat "$p/type")" = 1 ] && echo "$(cat "$p/address") ${p##*/}"; done | sort | sed -n "$((N + 1))p" | cut -d" " -f2)`

"segments" — the segments: subnet, VLAN, gateway, members with addresses and who sets them up: the system ("manager") or
the student ("student").

[[LAB]]

## Already there

[[SETUP]]

If there are steps already, return the whole new list: keep the fitting ones, fix or add what is needed. Return "vars"
whole if you change or add values (they replace the old ones); if you leave them as they are, you may leave them out. The task names
the exceptions: if it asks only to add steps, return only the new ones, with ids not taken yet; if it asks to fix one
step, return only that step, with the same id.

## What to set up

[[TASK]]
