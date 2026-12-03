"""Lab definitions from Moodle, formats gns3lab.lab/1 and /2 (plugin requests П11–П13, lab constructor stage 2).

A definition is untrusted: any teacher with the right capability in any course may send one.
check() verifies everything the slot would verify later, plus the image catalog and the
site's limits, and reports problems with a path the editor can highlight:

    {"path": "nodes[2].adapters", "code": "out_of_range", "message": "1..4"}

Only the manager hashes a definition (lab_def): sha256 of the canonical JSON of the normalized
definition without its title, so renaming a lab does not start a new workspace. Drawings,
labels and texts stay in Moodle; node parameters that are not the teacher's (image file,
disk interface, CLI prompt, provisioning) come from the image catalog only.

gns3lab.lab/2 is lab/1 plus `segments` (segments.py): the manager compiles them into the node setup of the ticket.
It may also carry `checks` (checks.py), the teacher's own setup steps `setup` (labsetup.py, after the segments) and
the values drawn for each project `vars` (labvars.py) that the steps and the check scripts take as {{var.<name>}}.
A lab/1 definition is normalized and hashed exactly as before.
"""

import hashlib
import json
import math
import re
from dataclasses import dataclass

from . import ifnames, iosconfig, labsetup, labvars, netconfig
from . import checks as checks_mod
from . import scripts as scripts_mod
from . import segments as segments_mod
from .images import EXTRA_DISK_GB, MAX_EXTRA_CONSOLES, MAX_EXTRA_DISKS, PORTS_PER_ADAPTER, VPCS_MEMORY_MB

FORMAT = "gns3lab.lab/1"
FORMAT_2 = "gns3lab.lab/2"
FORMATS = (FORMAT, FORMAT_2)
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")  # NodeSpec.name of the slot
MAX_SIZE = 256 * 1024
MAX_NODES = 100  # DeployTicket of the slot
MAX_LINKS = 1000
COORD = 100_000
TOP_KEYS = {"format", "title", "nodes", "links"}
TOP_KEYS_2 = TOP_KEYS | {"segments", "checks", "setup", "vars"}
NODE_KEYS = {"name", "image", "x", "y", "ram_mb", "cpus", "adapters", "uplink_port", "random_ifnames", "disks",
             "extra_consoles"}
ENDPOINT_KEYS = {"node", "adapter", "port"}
CODES = ("required", "unknown_field", "bad_type", "bad_format", "bad_name", "duplicate_name", "unknown_image",
         "image_not_allowed", "out_of_range", "unknown_node", "bad_port", "port_in_use", "self_link",
         "too_many_nodes", "limit_exceeded", "too_large",
         # lab/2
         "segment_not_connected", "segment_overlap", "member_in_two_segments", "gateway_not_router",
         "unsupported_image", "subnet_too_small", "bad_subnet", "vlan_out_of_range", "host_out_of_range",
         "host_in_use", "multiple_gateways", "duplicate_segment",
         # lab/2, stage 3
         "gateway_port_conflict",
         # lab/2, auto-checks (CONTRACTS 2.9)
         "unknown_rule", "group_overlap", "bad_range",
         # uplink node
         "too_many_uplinks", "uplink_port_in_use",
         # lab/2, the teacher's setup steps (docs/lab-setup/README.md §4)
         "setup_node_unsupported", "shell_mismatch",
         # lab/2, the values of each project `vars` (docs/lab-setup/README.md §15)
         "unknown_reference")


class LabInvalid(ValueError):
    def __init__(self, problems):
        super().__init__("; ".join(f"{p['path']}: {p['code']}" for p in problems[:5]))
        self.problems = problems


@dataclass(frozen=True)
class LabDef:
    lab_def: str  # "sha256:<hex>"
    definition: dict  # Normalized, as stored with the workspace
    resources: dict  # {"cores", "memory_mb"} of the slot CT
    warnings: tuple = ()  # [{"path", "code", "message"}]: the lab starts, the teacher should know


def is_int(value):
    return type(value) is int  # bool is not a number here


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def lab_def_of(definition: dict) -> str:
    body = {k: v for k, v in definition.items() if k != "title"}
    return "sha256:" + hashlib.sha256(canonical(body).encode()).hexdigest()


def effective(node: dict, image) -> dict:
    """Node parameters with the image defaults filled in."""
    return {
        "ram_mb": node.get("ram_mb", image.ram_mb.default) if image.ram_mb else VPCS_MEMORY_MB,
        "cpus": node.get("cpus", image.cpus.default) if image.cpus else 1,
        "adapters": node.get("adapters", image.adapters.default) if image.adapters else 1,
    }


def node_busy_cpus(image, cpus: int) -> int:
    """CPUs a node keeps busy all the time (images.busy_cpus), never more than its own vCPUs."""
    return min(image.busy_cpus, cpus) if image.kind == "qemu" else image.busy_cpus if image.kind == "iou" else 0


def resources_of(nodes, images, overhead_mb: int) -> dict:
    """CT size for a lab: node memory plus 10 % and a fixed overhead for GNS3 and the guest
    (rounded up to 256 MiB); cores: QEMU vCPUs, one per two IOL (one per busy IOL, images.busy_cpus),
    one per eight VPCS, at least 2."""
    memory = cores_qemu = iou = busy_iou = vpcs = 0
    for node in nodes:
        image = images[node["image"]]
        values = effective(node, image)
        memory += values["ram_mb"]
        if image.kind == "qemu":
            cores_qemu += values["cpus"]
        elif image.kind == "iou" and image.busy_cpus:
            busy_iou += 1  # It spins on a CPU of its own: two of them in one core would slow both down
        elif image.kind == "iou":
            iou += 1
        else:
            vpcs += 1
    memory_mb = math.ceil((memory * 1.1 + overhead_mb) / 256) * 256
    cores = cores_qemu + busy_iou + math.ceil(iou / 2) + math.ceil(vpcs / 8)
    return {"cores": max(2, cores), "memory_mb": memory_mb}


def busy_cpus(nodes, images) -> int:
    """CPUs that the nodes of a stored definition keep busy all the time (placement)."""
    total = 0
    for node in nodes:
        image = images.get(node["image"])
        if image is not None:
            total += node_busy_cpus(image, effective(node, image)["cpus"])
    return total


def ticket_busy_cpus(nodes, images) -> int:
    """The same for the nodes of a catalog lab's ticket.json: images are found by kind and file name."""
    by_file = {}
    for image in images.values():
        if image.file:
            key = (image.kind, image.file)
            by_file[key] = max(by_file.get(key, 0), image.busy_cpus)
    total = 0
    for node in nodes:
        busy = by_file.get((node.get("kind"), node.get("image")), 0)
        cpus = node.get("cpus") or 1
        total += min(busy, cpus) if node.get("kind") == "qemu" else busy
    return total


def check(lab, images: dict, limits, *, overhead_mb: int = 1024, resolved_images=None) -> LabDef:
    """Validate and normalize a definition. Raises LabInvalid with every problem found."""
    problems, warnings = [], []

    def problem(path, code, message=""):
        problems.append({"path": path, "code": code, "message": message})

    def warn(path, code, message=""):
        warnings.append({"path": path, "code": code, "message": message})

    def unknown(obj, allowed, path):
        for key in sorted(set(obj) - allowed):
            problem(f"{path}.{key}" if path else key, "unknown_field")

    if not isinstance(lab, dict):
        raise LabInvalid([{"path": "", "code": "bad_type", "message": "object expected"}])
    if len(canonical(lab).encode()) > MAX_SIZE:
        raise LabInvalid([{"path": "", "code": "too_large", "message": f"max {MAX_SIZE} bytes"}])
    fmt = lab.get("format")
    unknown(lab, TOP_KEYS_2 if fmt == FORMAT_2 else TOP_KEYS, "")
    if fmt not in FORMATS:
        problem("format", "required" if "format" not in lab else "bad_format", " or ".join(FORMATS))
    title = lab.get("title", "")
    if not isinstance(title, str) or len(title) > 200:
        problem("title", "bad_type", "string up to 200 characters")
    nodes, links = lab.get("nodes"), lab.get("links", [])
    if not isinstance(nodes, list) or not nodes:
        problem("nodes", "required" if nodes is None else "bad_type", "non-empty list")
        raise LabInvalid(problems)
    if not isinstance(links, list):
        problem("links", "bad_type", "list")
        links = []
    max_nodes = min(MAX_NODES, limits.max_nodes)
    if len(nodes) > max_nodes:
        problem("nodes", "too_many_nodes", f"max {max_nodes}")
    if len(links) > MAX_LINKS:
        problem("links", "too_large", f"max {MAX_LINKS} links")

    out_nodes, by_name, uplinks = [], {}, []
    for i, node in enumerate(nodes[:MAX_NODES]):
        path = f"nodes[{i}]"
        if not isinstance(node, dict):
            problem(path, "bad_type", "object expected")
            continue
        unknown(node, NODE_KEYS, path)
        out, ok = {}, True
        name = node.get("name")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            problem(f"{path}.name", "required" if name is None else "bad_name", NAME_RE.pattern)
            ok = False
        elif name in by_name:
            problem(f"{path}.name", "duplicate_name", name)
            ok = False
        image_id = node.get("image")
        resolved = resolved_images[i] if resolved_images is not None else image_id
        image = images.get(resolved) if isinstance(image_id, str) else None
        if image_id is None:
            problem(f"{path}.image", "required")
        elif image is None:
            problem(f"{path}.image", "unknown_image", str(image_id)[:64])
        elif not limits.allows(image.limit_id):
            problem(f"{path}.image", "image_not_allowed", image.id)
            image = None
        for axis in ("x", "y"):
            value = node.get(axis, 0)
            if not is_int(value) or not -COORD <= value <= COORD:
                problem(f"{path}.{axis}", "out_of_range", f"integer -{COORD}..{COORD}")
            else:
                out[axis] = value
        if image is not None:
            for key in ("ram_mb", "cpus", "adapters"):
                if key not in node:
                    continue
                bounds = getattr(image, key)
                value = node[key]
                if bounds is None:
                    problem(f"{path}.{key}", "unknown_field", f"{image.id} has no {key}")
                elif not is_int(value) or not bounds.min <= value <= bounds.max:
                    problem(f"{path}.{key}", "out_of_range", f"{bounds.min}..{bounds.max}")
                else:
                    out[key] = value
        if image is not None and ("uplink_port" in node or image.uplink_port is not None):
            # The outer port of the "Internet" node (CONTRACTS 4.2): QEMU only, and nothing is linked to it.
            value = node.get("uplink_port", image.uplink_port)
            adapters = effective({**node, **out}, image)["adapters"] if image.kind == "qemu" else 0
            if image.kind != "qemu":
                problem(f"{path}.uplink_port", "unknown_field", f"{image.id} is not a qemu image")
            elif image.uplink_port is not None and value != image.uplink_port:
                problem(f"{path}.uplink_port", "out_of_range", f"image reserves adapter {image.uplink_port}")
            elif not is_int(value) or not 0 <= value < adapters:
                problem(f"{path}.uplink_port", "out_of_range", f"0..{adapters - 1}")
            elif uplinks:
                problem(f"{path}.uplink_port", "too_many_uplinks", "one node with uplink_port per lab")
            else:
                out["uplink_port"] = value
                uplinks.append((name, value))
        if "random_ifnames" in node:
            # Random guest interface names (CONTRACTS 2.6): only `true` is kept, so a lab with `false` everywhere
            # has the lab_def it had without the field.
            value = node["random_ifnames"]
            if type(value) is not bool:
                problem(f"{path}.random_ifnames", "bad_type", "boolean")
            elif value and image is not None and not image.random_ifnames:
                problem(f"{path}.random_ifnames", "unsupported_image", f"{image.id} cannot rename its interfaces")
            elif value:
                out["random_ifnames"] = True
        if node.get("disks") != [] and "disks" in node:
            # Additional blank disks (CONTRACTS 2.6): an empty list is no field, so the lab_def does not change.
            value, sizes = node["disks"], []
            low, high = EXTRA_DISK_GB["min"], EXTRA_DISK_GB["max"]
            if not isinstance(value, list):
                problem(f"{path}.disks", "bad_type", "list")
            elif image is not None and not image.extra_disks:
                problem(f"{path}.disks", "unsupported_image", f"{image.id} takes no additional disks")
            elif len(value) > MAX_EXTRA_DISKS:
                problem(f"{path}.disks", "out_of_range", f"max {MAX_EXTRA_DISKS} disks")
            else:
                for j, disk in enumerate(value):
                    if not isinstance(disk, dict):
                        problem(f"{path}.disks[{j}]", "bad_type", "object expected")
                        continue
                    unknown(disk, {"size_gb"}, f"{path}.disks[{j}]")
                    size = disk.get("size_gb")
                    if size is None:
                        problem(f"{path}.disks[{j}].size_gb", "required")
                    elif not is_int(size) or not low <= size <= high:
                        problem(f"{path}.disks[{j}].size_gb", "out_of_range", f"{low}..{high}")
                    else:
                        sizes.append({"size_gb": size})
                if len(sizes) == len(value):
                    out["disks"] = sizes
        if "extra_consoles" in node:
            # Additional console lines (CONTRACTS 2.6, 6.4): only a number above 0 is kept, so a lab with 0 everywhere
            # has the lab_def it had without the field.
            value = node["extra_consoles"]
            if not is_int(value):
                problem(f"{path}.extra_consoles", "bad_type", "integer")
            elif not 0 <= value <= MAX_EXTRA_CONSOLES:
                problem(f"{path}.extra_consoles", "out_of_range", f"0..{MAX_EXTRA_CONSOLES}")
            elif value and image is not None and not image.extra_consoles:
                problem(f"{path}.extra_consoles", "unsupported_image", f"{image.id} takes no additional console lines")
            elif value:
                out["extra_consoles"] = value
        if ok and image is not None:
            out = {"name": name, "image": image.id, **out}
            by_name[name] = out
            out_nodes.append(out)

    out_links, used = [], set()
    for i, link in enumerate(links[:MAX_LINKS]):
        path = f"links[{i}]"
        if not isinstance(link, dict):
            problem(path, "bad_type", "object expected")
            continue
        unknown(link, {"a", "b"}, path)
        ends = []
        for side in ("a", "b"):
            ep, epath = link.get(side), f"{path}.{side}"
            if not isinstance(ep, dict):
                problem(epath, "required" if ep is None else "bad_type")
                continue
            unknown(ep, ENDPOINT_KEYS, epath)
            node_name, adapter, port = ep.get("node"), ep.get("adapter", 0), ep.get("port", 0)
            target = by_name.get(node_name) if isinstance(node_name, str) else None
            if target is None:
                # A node with its own problem is reported there, not again here.
                if not any(isinstance(n, dict) and n.get("name") == node_name for n in nodes):
                    problem(f"{epath}.node", "unknown_node", str(node_name)[:80])
                continue
            image = images[target["image"]]
            adapters = effective(target, image)["adapters"]
            if not (is_int(adapter) and is_int(port) and 0 <= adapter < adapters
                    and 0 <= port < PORTS_PER_ADAPTER[image.kind]):
                problem(epath, "bad_port", f"adapter 0..{adapters - 1}, port 0..{PORTS_PER_ADAPTER[image.kind] - 1}")
                continue
            key = (node_name, adapter, port)
            if "uplink_port" in target and (adapter, port) == (target["uplink_port"], 0):
                problem(epath, "uplink_port_in_use", f"{node_name} {adapter}/{port} is the uplink port")
                continue
            if key in used:
                problem(epath, "port_in_use", f"{node_name} {adapter}/{port}")
                continue
            used.add(key)
            ends.append({"node": node_name, "adapter": adapter, "port": port})
        if len(ends) == 2:
            if ends[0]["node"] == ends[1]["node"]:
                problem(path, "self_link", ends[0]["node"])
            else:
                out_links.append({"a": ends[0], "b": ends[1]})

    out_segments = None
    if fmt == FORMAT_2:
        def port_error(name, adapter, port):
            node = by_name[name]
            image = images[node["image"]]
            adapters = effective(node, image)["adapters"]
            if "uplink_port" in node and (adapter, port) == (node["uplink_port"], 0):
                return "adapter is reserved for the image's external connection"
            if is_int(adapter) and is_int(port) and 0 <= adapter < adapters and 0 <= port < PORTS_PER_ADAPTER[image.kind]:
                return None
            return f"adapter 0..{adapters - 1}, port 0..{PORTS_PER_ADAPTER[image.kind] - 1}"

        out_segments = segments_mod.check(
            lab.get("segments", []), nodes=by_name, known={n.get("name") for n in nodes if isinstance(n, dict)},
            images=images, links=out_links, port_error=port_error, problem=problem, warn=warn,
            connected=not problems)

    out_vars, declared = None, frozenset()
    if fmt == FORMAT_2 and "vars" in lab:
        out_vars = labvars.check(
            lab["vars"], nodes=set(by_name),
            known={n.get("name") for n in nodes if isinstance(n, dict) and isinstance(n.get("name"), str)},
            problem=problem)
        # A value with its own problem is reported there, not again where a step or a script takes it
        declared = frozenset(k for k in lab["vars"] if labvars.NAME_RE.fullmatch(k)) if isinstance(lab["vars"], dict) \
            else frozenset()

    out_checks = None
    if fmt == FORMAT_2 and "checks" in lab:
        out_checks, found = checks_mod.check_definition(
            lab["checks"], {n.get("name") for n in nodes if isinstance(n, dict) and isinstance(n.get("name"), str)},
            script_nodes=script_nodes(by_name.values(), images), var_names=declared)
        problems.extend(found)

    out_setup = None
    if fmt == FORMAT_2 and "setup" in lab:
        out_setup = labsetup.check(
            lab["setup"], nodes=labsetup.step_nodes(by_name.values(), images),
            known={n.get("name") for n in nodes if isinstance(n, dict) and isinstance(n.get("name"), str)},
            problem=problem, specs=out_vars, declared=declared)

    if problems:
        raise LabInvalid(problems)
    resources = resources_of(out_nodes, images, overhead_mb)
    if limits.max_memory_mb is not None and resources["memory_mb"] > limits.max_memory_mb:
        problem("nodes", "limit_exceeded", f"memory {resources['memory_mb']} > {limits.max_memory_mb} MiB")
    if limits.max_cpus is not None and resources["cores"] > limits.max_cpus:
        problem("nodes", "limit_exceeded", f"cores {resources['cores']} > {limits.max_cpus}")
    disk_gb = sum(d["size_gb"] for n in out_nodes for d in n.get("disks", []))
    if limits.max_disk_gb is not None and disk_gb > limits.max_disk_gb:
        problem("nodes", "limit_exceeded", f"additional disks {disk_gb} > {limits.max_disk_gb} GiB")
    if problems:
        raise LabInvalid(problems)
    definition = {"format": fmt, "title": title, "nodes": out_nodes, "links": out_links}
    if out_segments is not None:
        definition["segments"] = out_segments
    if out_checks is not None:
        definition["checks"] = out_checks
    if out_setup:
        # An empty list is no field: the lab_def of a lab without steps does not change.
        definition["setup"] = out_setup
    if out_vars:
        # An empty object is no field, as with `setup`.
        definition["vars"] = out_vars
    preset, configured = {}, set()
    if out_segments is not None:
        try:
            preset = segments_mod.setup(definition, images)  # The scripts and configurations must fit the slot's ticket
        except (netconfig.ScriptTooLarge, iosconfig.ConfigTooLarge) as exc:
            raise LabInvalid([{"path": "segments", "code": "too_large", "message": str(exc)}]) from exc
        configured = set(segments_mod.ios_plans(definition, images))
    if out_setup:
        setup_problems(definition, images, preset)
        families = labsetup.step_nodes(out_nodes, images)
        for k, step in enumerate(out_setup):  # Indexes of `setup` as sent: every step is sound when we get here
            if "run" in step and "shell" not in step and \
                    families[labvars.step_nodes(step, out_vars)[0]]["family"] is None:
                # The slot asks the guest and runs a RouterOS guest's command as a RouterOS script: a step wrapped for
                # /bin/sh would fail there. The catalog tells the guest by `net_config`; without it, `shell` does.
                warn(f"setup[{k}].shell", "shell_assumed",
                     f"the image of {labvars.step_nodes(step, out_vars)[0]} has no net_config: the step runs as "
                     "/bin/sh; "
                     "a MikroTik RouterOS guest needs shell \"routeros\" (or net_config \"routeros\" in the catalog)")
        stepped = {name for step in out_setup for name in labvars.step_nodes(step, out_vars)}
        configured |= {n["name"] for n in out_nodes if images[n["image"]].kind == "iou" and n["name"] in stepped}
    if configured:
        for i, node in enumerate(out_nodes):  # Indexes of `nodes` as sent: every node is sound when we get here
            if node["name"] in configured and not iosconfig.hostname_ok(node["name"]):
                warn(f"nodes[{i}].name", "hostname_not_set",
                     "not an IOS hostname (a letter first, then letters, digits and '-', 63 characters at most)")
    return LabDef(lab_def_of(definition), definition, resources, tuple(warnings))


def setup_problems(definition: dict, images: dict, preset: dict):
    """The final `nvram_config` of an IOL node and `startup_script` of a VPCS node with their steps must fit the slot
    (docs/lab-setup/README.md §4): `too_large` at the last step of the node.

    The worst case of the values (labvars.py): each {{var.<name>}} as its longest value, and a step on a `node` value on
    every node it may land on."""
    problems = []
    specs = definition.get("vars")
    last, steps = {}, {}
    for i, step in enumerate(definition["setup"]):
        for name in labvars.step_nodes(step, specs):
            last[name] = i
            steps.setdefault(name, []).append(labvars.worst_step(step, specs))
    for node in definition["nodes"]:
        name, image = node["name"], images[node["image"]]
        if name not in steps:
            continue
        if image.kind == "iou":
            size = len(labsetup.ios_config(name, preset.get(name, {}).get("nvram_config"), steps[name]))
            limit = labsetup.MAX_IOS_CONFIG
        elif image.kind == "vpcs":
            size = len(labsetup.vpcs_script(vpcs_base(image, preset.get(name, {})), steps[name]))
            limit = labsetup.MAX_VPCS_SCRIPT
        else:
            continue
        if size > limit:
            problems.append({"path": f"setup[{last[name]}]", "code": "too_large",
                             "message": f"the configuration of {name} would be {size} characters, at most {limit}"})
    if problems:
        raise LabInvalid(problems)


def vpcs_base(image, preset: dict) -> str:
    """`startup_script` of a VPCS node before its steps: the image's, then the address of its segment."""
    text = image.slot.startup_script or ""
    if "startup_line" in preset:
        text = text.rstrip("\n")
        text += ("\n" if text else "") + preset["startup_line"] + "\n"
    return text


def script_nodes(nodes, images: dict) -> dict:
    """Node name -> {"ok", "family"}: the nodes a teacher's script may run on (CONTRACTS 2.9 `scripts`)."""
    out = {}
    for node in nodes:
        image = images.get(node.get("image")) if isinstance(node, dict) else None
        if image is not None and isinstance(node.get("name"), str):
            out[node["name"]] = {"ok": image.kind == "qemu" and image.qga and image.uplink_port is None,
                                 "family": scripts_mod.family_of(image.net_config)}
    return out


def check_checks(raw, definition: dict, images: dict):
    """(normalized, problems) of a `gns3lab.checks/1` document of an activity against a normalized definition.

    The document is not part of the definition (CONTRACTS 2.9, activity checks): it is checked against the nodes of
    the lab it is used with, and its {{var.<name>}} against the values of the lab. A node whose image left the catalog
    takes no script.
    """
    return checks_mod.check_definition(raw, {n["name"] for n in definition["nodes"]},
                                       script_nodes=script_nodes(definition["nodes"], images),
                                       var_names=frozenset(definition.get("vars") or ()))


def deploy_ticket(definition: dict, images: dict, *, project_id: str, project_name: str,
                  values: dict | None = None) -> dict:
    """DeployTicket (deploy/1) from a stored definition and the current image catalog.

    values: the values of the project's workspace (labvars.generate) for a lab with `vars`: they go into its setup
    steps. Raises KeyError if an image was removed from the catalog since the definition was checked, and
    labvars.MissingValues if the lab takes a value the project does not have.
    """
    if definition.get("vars") and definition.get("setup"):
        # Only a lab with values: the ticket of any other lab does not change.
        image_of = {n["name"]: images[n["image"]] for n in definition["nodes"]}
        definition = labvars.resolve(definition, values, lambda step, node: labsetup.shell_of(
            step, scripts_mod.family_of(image_of[node].net_config)))
    nodes = []
    setup = segments_mod.setup(definition, images) if definition.get("segments") else {}
    steps = labsetup.by_node(definition)
    for node in definition["nodes"]:
        image = images[node["image"]]
        values = effective(node, image)
        spec = {"name": node["name"], "kind": image.kind, "x": node.get("x", 0), "y": node.get("y", 0)}
        if image.kind != "vpcs":
            spec.update(image=image.file, ram_mb=values["ram_mb"])
        if image.kind == "qemu":
            spec.update(cpus=values["cpus"], adapters=values["adapters"])
        elif image.kind == "iou":
            spec["ethernet_adapters"] = values["adapters"]
        if "uplink_port" in node:
            # Only the "Internet" node carries it: other nodes, and the canonical JSON and lab_revision of
            # labs without one, do not change (CONTRACTS 4.2).
            spec["uplink_port"] = node["uplink_port"]
        if node.get("disks"):
            # Only a node with additional disks carries the field (CONTRACTS 4.2), like uplink_port.
            spec["disks"] = [{"size_gb": d["size_gb"]} for d in node["disks"]]
        if node.get("extra_consoles"):
            # Only a node with additional console lines carries the field (CONTRACTS 4.2), like disks.
            spec["extra_consoles"] = node["extra_consoles"]
        if image.role is not None:
            # Only a node of an image with a role carries it (CONTRACTS 4.2), like uplink_port.
            spec["role"] = image.role
        if not image.qga:
            # Only a node of an image without a guest agent carries it (CONTRACTS 4.2), like role.
            spec["qga"] = False
        if image.console_type == "vnc":
            # Only vnc nodes carry the field: a telnet node stays byte for byte what it was, so the
            # canonical JSON and the lab_revision of existing labs do not change (CONTRACTS 4.2).
            spec["console"] = "vnc"
        options = image.slot.model_dump(exclude_none=True)
        preset = setup.get(node["name"], {})
        if node.get("random_ifnames"):
            # After the commands of the image, before the network of the segments: it finds the adapters by MAC.
            # The names follow the project id, so a resumed project gets the same command (its ticket is stored).
            count = values["adapters"]
            names = ifnames.node_names(project_id, node["name"], count)
            adapters = {a: n for a, n in enumerate(names) if a != node.get("uplink_port")}
            options["provisioning"] = [*options.get("provisioning", []),
                                       {"command": ifnames.script(image.net_config, adapters),
                                        "timeout_seconds": ifnames.TIMEOUT_SECONDS}]
        if "command" in preset:  # After the commands of the image
            options["provisioning"] = [*options.get("provisioning", []),
                                       {"command": preset["command"], "timeout_seconds": netconfig.TIMEOUT_SECONDS}]
        if "nvram_config" in preset:
            # Only a configured IOL node carries the field, so the canonical JSON and the lab_revision of the
            # nodes without it do not change (CONTRACTS 4.2).
            spec["nvram_config"] = preset["nvram_config"]
        if "startup_line" in preset:
            options["startup_script"] = vpcs_base(image, preset)
        own = steps.get(node["name"])
        if own and image.kind == "qemu":
            # The teacher's steps after everything the manager sets up itself, in the order of `setup`.
            family = scripts_mod.family_of(image.net_config)
            options["provisioning"] = [*options.get("provisioning", []),
                                       *({"command": labsetup.wrap(step, labsetup.shell_of(step, family)),
                                          "timeout_seconds": step["timeout"]} for step in own)]
        elif own and image.kind == "iou":
            spec["nvram_config"] = labsetup.ios_config(node["name"], preset.get("nvram_config"), own)
            # Console steps: typed by the slot after the commands of the image, then saved (`iol-console`, CONTRACTS 4.2).
            # Only a node with them carries provisioning: the tickets of other labs do not change.
            options["provisioning"] = [*options.get("provisioning", []), *labsetup.console_commands(own)]
        elif own and image.kind == "vpcs":
            options["startup_script"] = labsetup.vpcs_script(options.get("startup_script", ""), own)
        if not options.get("provisioning"):
            options.pop("provisioning", None)
        spec.update(options)
        nodes.append(spec)
    return {"name": project_name, "project_id": project_id, "nodes": nodes,
            "links": [{"a": dict(link["a"]), "b": dict(link["b"])} for link in definition["links"]]}


def reference_topology(definition: dict, images: dict) -> dict:
    """What a lab.gns3 gives a catalog lab: node symbols (and `guest`) by name (no drawings: they are Moodle's)."""
    nodes = []
    for n in definition["nodes"]:
        if n["image"] in images:
            public = images[n["image"]].public()
            nodes.append({"name": n["name"], "symbol": public["symbol"],
                          **({"guest": public["guest"]} if "guest" in public else {})})
    return {"topology": {"nodes": nodes, "drawings": []}}
