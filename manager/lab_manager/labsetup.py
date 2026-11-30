"""The teacher's own setup steps of a lab: field `setup` of gns3lab.lab/2 (docs/lab-setup/README.md, CONTRACTS 2.6).

A step belongs to one node and runs once, when the student's project is created, after the built-in setup of that node
(the commands of the image, random interface names, the network of the segments), steps in the order of the list:

- a QEMU node with a guest agent takes `run`, a script of its guest's shell: a `ProvisionCommand` after the built-in ones;
- an IOL node takes `config`, lines of `startup-config`: they go into `NodeSpec.nvram_config` before its final `end`;
  or `console`, lines typed into its console after it booted, in privileged EXEC: a `ProvisionCommand` the slot types
  line by line and saves with `write memory` (slot `iol-console`, CONTRACTS 4.2);
- a VPCS node takes `config`, VPCS commands: they go into `NodeSpec.startup_script` after the address of the segment.

A failed `run` fails the lab (lab constructor §7.4). The slot keeps only the last line of the command's stderr in its error
text (`provision_failure` of the slot, cut to 200 characters), so the manager wraps `run` to make that line a marker:

    gns3lab-setup <id> exit <code>: <the last non-empty stderr line of the step>

and failure() finds it in the slot's error: SETUP_FAILED with `setup_error` instead of a retryable SLOT_OPERATION_FAILED.
Slot 0.32.0 adds `error.output`, the ends of stdout and stderr of the failed command: `setup_error.output` (output_of()).
Stage 2 (a report of every command from the slot) makes the wrapper unnecessary.

A `console` step needs no wrapper: the slot names the command and the line IOS rejected (`IOL console command <n> line
<m> failed on node <node>: <IOS line>`), and failure() finds the step by the number of the command among the
provisioning commands of the node in the ticket: the console steps are the last ones, in the order of `setup`.
"""

import re

from . import iosconfig, labvars
from . import scripts as scripts_mod

FIELDS = {"id", "title", "node", "run", "config", "console", "shell", "timeout"}
RUN_FIELDS = {"id", "title", "node", "run", "shell", "timeout"}
CONFIG_FIELDS = {"id", "title", "node", "config"}
CONSOLE_FIELDS = {"id", "title", "node", "console", "timeout"}
SHELLS = scripts_mod.SHELLS
STAGE1_SHELLS = ("sh", "routeros")  # powershell needs `setup-windows` (stage 2)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
MAX_STEPS = 30
MAX_TITLE = 120
MAX_RUN_BYTES = 8000  # ProvisionCommand.command of the slot takes 8192 characters; the wrapper takes the rest
MAX_COMMAND = 8192
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 120  # ProvisionCommand.timeout_seconds of the slot
MAX_TOTAL_TIMEOUT = 600
MAX_IOS_CONFIG = iosconfig.MAX_CONFIG
MAX_VPCS_SCRIPT = 4096
MAX_CONSOLE = 4000  # Characters of `console`: about a hundred lines typed one by one within the step's timeout
MAX_CONSOLE_LINE = 250  # Characters of a line of `console`: the slot sets `terminal width 512`, the prompt takes the rest
# A node with console steps waits for the first prompt of IOS and saves the configuration: what the first start of the lab
# may take more (SLOT_IOL_CLI_BOOT_TIMEOUT of the slot, 180 s by default, and its 60 s for `write memory`).
CONSOLE_NODE_SECONDS = 240
# `reload` (and its abbreviations from `rel`) would restart IOS in the middle of the slot's exchange.
RELOAD_RE = re.compile(r"^\s*(?:do\s+)?rel(?:o(?:a(?:d)?)?)?(?:\s|$)", re.I | re.M)
# A line of `console` that starts with a value of the lab ({{var.<name>}}, also after `do`).
VALUE_FIRST_RE = re.compile(r"^\s*(?:do\s+)?\{\{\s*var\b", re.I | re.M)
# The error of the slot for a console step (slot 0.33.0, CONTRACTS 4.2).
IOL_RE = re.compile(r"IOL console (?:command (\d{1,4}) line (\d{1,5}) (failed|timed out)|(failed)) on node "
                    r"([A-Za-z0-9][A-Za-z0-9_.-]*)( before the first command)?(?: after (\d{1,4}) s)?: (.*)")
CONFIG_RE = re.compile(r"[\x20-\x7e\n]*")  # Printable ASCII and line feeds: what IOS and VPCS read from a file
MARKER = "gns3lab-setup"
MESSAGE_CHARS = 100  # Of the step's stderr line in the marker: the marker stays within the slot's 200 characters
# The marker in the error text of the slot: "... on node SRV1: gns3lab-setup web exit 100: E: Unable to locate ..."
OUTPUT_CHARS = 4000  # Of each stream in `setup_error.output`: what the slot keeps (PROVISION_OUTPUT_LIMIT)
# Escape sequences of terminals (colours of apt, cursor moves) and the other control characters but tab and line feed.
ESCAPE_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
MARKER_RE = re.compile(r"\bgns3lab-setup ([a-z0-9][a-z0-9_-]{0,31}) exit (-?\d{1,6})(?::[ ]?(.*))?")

EOFS = "GHIJKLMNOPQRSTUVWXYZ"  # Ends of the here-document of the sh wrapper
# /bin/sh: the step is the -c script of a shell of its own (its `exit`, `set -e` and `cd` stay inside), taken from a quoted
# here-document. A step the shell cannot parse (a missing `fi`) fails in that shell with exit 2 ("sh: 3: Syntax error: …"),
# and the wrapper, parsed already, still prints the marker; inside `( … )` the syntax error took the wrapper with it.
# The stderr of the step goes through a file so that its last line can be repeated in the marker, the marker is the
# last line of stderr, the exit code is kept. `{eof}` ends the here-document: the shortest word that is not a line of the
# step (eof_of()). With a one-letter end and an `id` of 32 the wrapper takes all 192 characters the slot leaves next to
# 8000 bytes of `run`: `mktemp` has no fallback (it is in coreutils and in busybox), the script has no final line feed.
SH_WRAPPER = ('e=$(mktemp)\nsh -c "$(cat<<\\{eof}\n{run}\n{eof}\n)" 2>$e\n'
              'c=$?;cat $e>&2;[ $c = 0 ]||printf \'\\n%s\\n\' "' + MARKER + ' {id} exit $c: '
              '$(grep . $e|tail -1|cut -c-' + str(MESSAGE_CHARS) + ')">&2;rm -f $e;exit $c')
# RouterOS: an error of the script is caught and raised again as the marker with its text (`:onerror`, RouterOS 7.13+,
# the same as `:serialize` of the facts). RouterOS gives no exit code (the slot reports -1): the marker says `exit 1`.
# The text is not cut here (`:pick` was not tried on the stand): failure() cuts the message to MESSAGE_CHARS.
# Checked on CHR 7.25.1: `:onerror e in={ { :local x 1; /ip address add … interface=ether99 } } do={:error "… $e"}`
# ends the script with "… input does not match any value of interface".
ROUTEROS_WRAPPER = ':onerror gns3labError in={{\n{run}\n}} do={{:error "' + MARKER + ' {id} exit 1: $gns3labError"}}\n'


def is_int(value):
    return type(value) is int


def step_nodes(nodes, images: dict) -> dict:
    """Node name -> {"kind": "run" | "ios" | "vpcs" | None, "family"}: what a step of the node is made of.

    `run`: a QEMU node with a guest agent that is not the "Internet" node (the nodes a check script may run on);
    `ios`, `vpcs`: `config`; None: the node takes no step.
    """
    out = {}
    for node in nodes:
        image = images.get(node.get("image")) if isinstance(node, dict) else None
        if image is None or not isinstance(node.get("name"), str):
            continue
        kind = None
        if image.kind == "qemu" and image.qga and image.uplink_port is None:
            kind = "run"
        elif image.kind == "iou":
            kind = "ios"
        elif image.kind == "vpcs":
            kind = "vpcs"
        out[node["name"]] = {"kind": kind, "family": scripts_mod.family_of(image.net_config)}
    return out


def check(raw, *, nodes: dict, known: set, problem, specs: dict | None = None, declared=frozenset()) -> list:
    """Validate and normalize `setup`. Reports through problem(path, code, message); returns the steps.

    nodes: step_nodes() of the sound nodes; known: the names of every node sent (a node with its own problem is
    reported there, not again here). specs: the sound values of the lab (labvars.check), declared: the names of every
    value sent (one with its own problem is reported there). A step takes them as {{var.<name>}} (labvars.py).
    """
    specs = specs or {}
    if not isinstance(raw, list):
        problem("setup", "bad_type", "list")
        return []
    if len(raw) > MAX_STEPS:
        problem("setup", "out_of_range", f"at most {MAX_STEPS} steps")
        return []
    out, seen, total = [], set(), 0
    for k, item in enumerate(raw):
        path = f"setup[{k}]"
        if not isinstance(item, dict):
            problem(path, "bad_type", "object expected")
            continue
        ok = True

        def bad(field, code, message=""):
            nonlocal ok
            ok = False
            problem(f"{path}.{field}" if field else path, code, message)

        for key in sorted(set(item) - FIELDS):
            bad(key, "unknown_field")
        sid = item.get("id")
        if sid is None:
            bad("id", "required")
        elif not isinstance(sid, str) or not ID_RE.fullmatch(sid):
            bad("id", "bad_name", ID_RE.pattern)
        elif sid in seen:
            bad("id", "duplicate_name", sid)
        else:
            seen.add(sid)
        title = item.get("title")
        if title is None:
            bad("title", "required")
        elif not isinstance(title, str):
            bad("title", "bad_type", "string")
        elif not 1 <= len(title.strip()) <= MAX_TITLE:
            bad("title", "out_of_range", f"1..{MAX_TITLE} characters")
        node = item.get("node")
        info = None
        var = labvars.node_var(node)
        if node is None:
            bad("node", "required")
        elif not isinstance(node, str):
            bad("node", "bad_type", "node name")
        elif var is not None:
            info = node_of_value(var, specs, declared, nodes, bad)
            if info is None:
                ok = False
        elif node not in known:
            bad("node", "unknown_node", node[:80])
        elif node not in nodes:
            ok = False  # The node has its own problem
        elif nodes[node]["kind"] is None:
            bad("node", "setup_node_unsupported",
                "a QEMU node with a guest agent (not the Internet node), an IOL or a VPCS node")
        else:
            info = nodes[node]
        if info is None:
            continue

        def references(field, text):
            """{{var.<name>}} of a text: each must name a value of the lab."""
            nonlocal ok
            for loose in labvars.bad_placeholders(text):
                bad(field, "unknown_reference", f"{loose[:80]}: a value is {{{{var.<name>}}}}, the name of a-z, 0-9, _")
            for name in labvars.names_in(text):
                if name in declared and name not in specs:
                    ok = False  # The value has its own problem
                elif name not in specs:
                    bad(field, "unknown_reference", f"{{{{var.{name}}}}}: the lab has no such value")

        entry = {"id": sid, "title": title.strip() if isinstance(title, str) else title, "node": node}
        if info["kind"] == "run":
            for key in sorted(set(item) & (FIELDS - RUN_FIELDS)):
                bad(key, "unknown_field", f"{node} takes `run`")
            run = item.get("run")
            shell = item.get("shell")
            # A value in `run` is quoted for the shell of the step: its size counts the longest value quoted so.
            quote = scripts_mod.QUOTES[shell if shell in STAGE1_SHELLS else info["family"] or "sh"]
            if run is None:
                bad("run", "required")
            elif not isinstance(run, str) or not run.strip():
                bad("run", "bad_type", "non-empty string")
            elif len(labvars.worst(run, specs, quote).encode()) > MAX_RUN_BYTES:
                bad("run", "too_large", f"at most {MAX_RUN_BYTES} bytes"
                    + (", each {{var.<name>}} counted as its longest value quoted" if labvars.names_in(run) else ""))
            elif len(wrap({"run": labvars.worst(run, specs, quote), "id": "x" * 32}, "sh")) > MAX_COMMAND:
                # Only a step with all the one-letter lines G..Z takes a longer end of the here-document (eof_of()).
                bad("run", "too_large", f"at most {MAX_RUN_BYTES} bytes with the wrapper of the step")
            if isinstance(run, str):
                references("run", run)
            if shell is not None:
                if shell not in SHELLS:
                    bad("shell", "out_of_range", ", ".join(SHELLS))
                elif shell not in STAGE1_SHELLS:
                    bad("shell", "shell_mismatch", f"{shell} steps are not supported by this manager")
                elif info["family"] is not None and shell != info["family"]:
                    bad("shell", "shell_mismatch", f"the guest of {node} runs {info['family']}")
            timeout = item.get("timeout", DEFAULT_TIMEOUT)
            if not is_int(timeout):
                bad("timeout", "bad_type", "integer")
            elif not 1 <= timeout <= MAX_TIMEOUT:
                bad("timeout", "out_of_range", f"1..{MAX_TIMEOUT}")
            else:
                total += timeout
            entry.update(run=run, timeout=timeout)
            if shell is not None:
                entry["shell"] = shell
        elif info["kind"] == "ios" and "console" in item:
            for key in sorted(set(item) & (FIELDS - CONSOLE_FIELDS)):
                bad(key, "unknown_field", "a step has `config` or `console`, not both" if key == "config"
                    else f"{node} takes `config` or `console`")
            console = item["console"]
            # The sizes count each {{var.<name>}} as its longest value (a value has no `?` and no line feed).
            longest = labvars.worst(console, specs) if isinstance(console, str) else console
            if not isinstance(console, str) or not console.strip():
                bad("console", "bad_type", "non-empty string")
            elif not CONFIG_RE.fullmatch(console):
                bad("console", "bad_format", "printable ASCII lines")
            elif len(longest) > MAX_CONSOLE:
                bad("console", "too_large", f"at most {MAX_CONSOLE} characters")
            else:
                long = next((n for n, line in enumerate(longest.split("\n"), 1) if len(line) > MAX_CONSOLE_LINE), None)
                if long is not None:
                    bad("console", "too_large", f"line {long}: at most {MAX_CONSOLE_LINE} characters")
                elif "?" in console:
                    bad("console", "bad_format", "no '?': IOS shows the help for it")
                elif RELOAD_RE.search(console):
                    bad("console", "bad_format", "no reload")
                elif VALUE_FIRST_RE.search(console):
                    # A value is an argument: a line that starts with one could be a command (`reload`)
                    bad("console", "bad_format", "a line starts with a command, not with {{var.<name>}}")
            if isinstance(console, str):
                references("console", console)
            timeout = item.get("timeout", DEFAULT_TIMEOUT)
            if not is_int(timeout):
                bad("timeout", "bad_type", "integer")
            elif not 1 <= timeout <= MAX_TIMEOUT:
                bad("timeout", "out_of_range", f"1..{MAX_TIMEOUT}")
            else:
                total += timeout
            entry.update(console=console, timeout=timeout)
        else:
            for key in sorted(set(item) & (FIELDS - CONFIG_FIELDS)):
                bad(key, "unknown_field", f"a `config` step has no `{key}`" if info["kind"] == "ios"
                    else f"{node} takes `config`")
            config = item.get("config")
            if config is None:
                bad("config", "required", "`config` or `console`" if info["kind"] == "ios" else "")
            elif not isinstance(config, str) or not config.strip():
                bad("config", "bad_type", "non-empty string")
            elif not CONFIG_RE.fullmatch(config):
                bad("config", "bad_format", "printable ASCII lines")
            if isinstance(config, str):
                references("config", config)
            entry["config"] = config
        if ok:
            out.append(entry)
    if total > MAX_TOTAL_TIMEOUT:
        problem("setup", "out_of_range", f"the timeouts add up to {total} s, at most {MAX_TOTAL_TIMEOUT}")
    return out


def node_of_value(var: str, specs: dict, declared, nodes: dict, bad):
    """What a step on `{{var.<name>}}` is made of (step_nodes() of a node), when the value is of type `node` and every
    node it may land on takes the same kind of step in the same shell; else None (the problem reported through bad)."""
    ref = labvars.PLACEHOLDER % var
    spec = specs.get(var)
    if spec is None:
        if var not in declared:
            bad("node", "unknown_reference", f"{ref}: the lab has no such value")
        return None
    if spec["type"] != "node":
        bad("node", "bad_type", f"{ref} is a value of type {spec['type']}, a step takes one of type node")
        return None
    if any(name not in nodes for name in spec["from"]):
        return None  # A node with its own problem
    takes = [(name, nodes[name]) for name in spec["from"]]
    none = [name for name, info in takes if info["kind"] is None]
    if none:
        bad("node", "setup_node_unsupported", f"{none[0]} of {ref} takes no step: a QEMU node with a guest agent (not "
                                              "the Internet node), an IOL or a VPCS node")
        return None
    if len({(info["kind"], info["family"]) for _, info in takes}) > 1:
        bad("node", "setup_node_unsupported",
            f"every node of {ref} must take the same step in the same shell: "
            + ", ".join(f"{name} {info['kind']}" + (f"/{info['family']}" if info["family"] else "")
                        for name, info in takes))
        return None
    return takes[0][1]


def shell_of(step: dict, family) -> str:
    """The shell a `run` step is written in: its own `shell`, else the guest's family, else /bin/sh (what the slot
    runs on every guest it does not know as RouterOS)."""
    return step.get("shell") or family or "sh"


def eof_of(run: str) -> str:
    """The end of the here-document of a step: the first of `G`…`Z`, then `G1`, `G2`…, that is not a line of the step.

    A step that has the one-letter lines takes a longer end and may not fit the slot: check() refuses it (too_large)."""
    lines = set(run.split("\n"))
    for eof in EOFS:
        if eof not in lines:
            return eof
    n = 1
    while f"G{n}" in lines:
        n += 1
    return f"G{n}"


def wrap(step: dict, shell: str) -> str:
    """The provisioning command of a `run` step: the script with the failure marker (module docstring)."""
    if shell == "routeros":
        return ROUTEROS_WRAPPER.format(run=step["run"], id=step["id"])
    return SH_WRAPPER.format(run=step["run"], id=step["id"], eof=eof_of(step["run"]))


def lines_of(steps) -> list:
    """The `config` lines of the steps in order, without the empty lines at their ends (console steps have none)."""
    return [line for step in steps if "config" in step for line in step["config"].strip("\n").split("\n")]


def console_steps(steps) -> list:
    """The `console` steps among `steps`, in their order."""
    return [step for step in steps if "console" in step]


def console_commands(steps) -> list:
    """The provisioning commands of the console steps of an IOL node: the text as written, one command a step (the
    slot types it line by line, counting the lines as written, and saves the configuration after the last command)."""
    return [{"command": step["console"], "timeout_seconds": step["timeout"]} for step in console_steps(steps)]


def has_console(definition: dict | None) -> bool:
    """Does the lab type commands into the console of an IOL node (the slot needs `iol-console`)?"""
    return any("console" in step for step in (definition or {}).get("setup") or [])


def ios_config(name: str, base, steps) -> str:
    """`nvram_config` of an IOL node with its steps: the configuration of the segments (or the same header the
    compiler gives a configured node) with the lines of the `config` steps before the final `end`. Not checked for size.

    A node with console steps only gets the header too: `no ip domain-lookup` (a mistyped command is not a host name to
    look up for seconds), `exec-timeout 0 0` and `logging synchronous` on the console the slot types into."""
    lines = lines_of(steps)
    if base is None:
        return "\n".join([*iosconfig.head(name), *iosconfig.CONSOLE, *lines, "end"]) + "\n"
    assert base.endswith("\nend\n"), "a configuration of iosconfig ends with `end`"
    return base[:-len("end\n")] + "\n".join([*lines, "end"]) + "\n"


def vpcs_script(base: str, steps) -> str:
    """`startup_script` of a VPCS node with its steps: their lines after what the node already runs at start."""
    text = (base or "").rstrip("\n")
    return text + ("\n" if text else "") + "\n".join(lines_of(steps)) + "\n"


def by_node(definition: dict) -> dict:
    """Node name -> its steps in the order of `setup`."""
    out = {}
    for step in definition.get("setup") or []:
        out.setdefault(step["node"], []).append(step)
    return out


def total_timeout(definition: dict) -> int:
    """How much longer the first start of the lab may take: the timeouts of its `run` and `console` steps, and for each
    IOL node with console steps the wait for its first prompt and the saving of its configuration."""
    steps = definition.get("setup") or []
    nodes = {step["node"] for step in steps if "console" in step}
    return sum(step.get("timeout", 0) for step in steps if "run" in step or "console" in step) \
        + CONSOLE_NODE_SECONDS * len(nodes)


def output_of(output) -> dict | None:
    """`setup_error.output` from `error.output` of the slot: {"stdout", "stderr"} as plain text, else None.

    Terminal escapes and control characters go (a carriage return of a progress line ends a line), each stream keeps its
    last OUTPUT_CHARS characters, and the marker line of the wrapper at the end of a stream goes: `message` says it.
    A slot older than 0.32.0 sends no output: None, and `setup_error` has no `output`.
    """
    if not isinstance(output, dict):
        return None
    out = {}
    for name in ("stdout", "stderr"):
        text = output.get(name)
        text = text if isinstance(text, str) else ""
        text = CONTROL_RE.sub("", ESCAPE_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n")))
        lines = text.rstrip("\n").split("\n")
        if MARKER_RE.match(lines[-1]):  # sh: the last line of stderr; RouterOS: of stdout too (its `:error`)
            text = "\n".join(lines[:-1]).rstrip("\n") + ("\n" if len(lines) > 1 else "")
        out[name] = text[-OUTPUT_CHARS:]
    return out if any(text.strip() for text in out.values()) else None


def may_be_setup(text: str) -> bool:
    """May the error text of the slot be the failure of a setup step (failure() decides)?"""
    return MARKER in (text or "") or IOL_RE.search(text or "") is not None


def console_failure(text: str, definition: dict, ticket: dict | None):
    """The step and message of a failed console step from the error of the slot (`IOL console command <n> line <m> …`)
    and the ticket it ran: the console steps of a node are the last of its provisioning commands. Else None."""
    found = IOL_RE.search(text or "")
    if found is None or not isinstance(ticket, dict):
        return None
    name = found[5]
    own = console_steps(by_node(definition).get(name, []))
    spec = next((n for n in ticket.get("nodes") or [] if isinstance(n, dict) and n.get("name") == name), None)
    if not own or spec is None:
        return None
    if found[6]:  # Before the first command: the console asks for a login or a password
        step, message = own[0], found[8]
    elif found[1] is None:
        return None
    else:
        index = int(found[1]) - 1 - (len(spec.get("provisioning") or []) - len(own))
        if not 0 <= index < len(own):
            return None  # A command of the image
        step = own[index]
        timed = f"timed out after {found[7]} s: " if found[3] == "timed out" else ""
        message = f"line {found[2]}: {timed}{found[8]}"
    return step, message


def failure(text: str, definition: dict | None, output=None, ticket=None):
    """`setup_error` of a failed operation of the slot whose error text carries the marker of a step of this lab (or,
    with the ticket of the deploy, the error of the slot for a console step), else None: {"step", "node", "exit_code",
    "message"} and, from `error.output` of the slot (0.32.0), "output"."""
    if definition and IOL_RE.search(text or ""):
        found = console_failure(text, definition, ticket)
        if found is None:
            return None
        step, message = found
        failed = {"step": step["id"], "node": step["node"], "exit_code": 1,
                  "message": message.strip()[:MESSAGE_CHARS].strip()}
        shown = output_of(output)
        if shown is not None:
            failed["output"] = shown
        return failed
    found = None
    for found in MARKER_RE.finditer(text or ""):
        pass
    if found is None or not definition:
        return None
    step = next((s for s in definition.get("setup") or [] if s["id"] == found[1] and "run" in s), None)
    if step is None:
        return None
    failed = {"step": step["id"], "node": step["node"], "exit_code": int(found[2]),
              "message": (found[3] or "").strip()[:MESSAGE_CHARS].strip()}
    shown = output_of(output)
    if shown is not None:
        failed["output"] = shown
    return failed


def prompt_fingerprint() -> dict:
    """What the prompt for a neural network must know of the format (plugin/plugin/prompts/setup.*.md).

    The prompt files carry a copy of it; tests/test_setup_prompt.py fails when the format moves on without them.
    """
    return {"format": "gns3lab.lab/2", "field": "setup", "step_fields": sorted(FIELDS),
            "run": sorted(RUN_FIELDS), "config": sorted(CONFIG_FIELDS), "console": sorted(CONSOLE_FIELDS),
            "kinds": {"run": "qemu with a guest agent", "config": ["iou", "vpcs"], "console": ["iou"]},
            "shells": list(STAGE1_SHELLS),
            "limits": {"steps": MAX_STEPS, "title": MAX_TITLE, "run_bytes": MAX_RUN_BYTES,
                       "timeout": MAX_TIMEOUT, "timeout_default": DEFAULT_TIMEOUT,
                       "timeout_total": MAX_TOTAL_TIMEOUT, "ios_config": MAX_IOS_CONFIG,
                       "vpcs_script": MAX_VPCS_SCRIPT, "console": MAX_CONSOLE, "console_line": MAX_CONSOLE_LINE},
            "vars": labvars.prompt_fingerprint()}
