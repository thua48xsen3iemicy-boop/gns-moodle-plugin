"""Per-student values of a lab: field `vars` of gns3lab.lab/2 (docs/lab-setup/README.md §15, CONTRACTS 2.6).

The teacher names values and their kind; the manager draws them with a CSPRNG (`secrets`) when it creates the project of
a workspace (store.create_session) and keeps them with the workspace: a resumed project has the same values, a new
workspace (a new version of the lab, a purge) gets new ones.

    "vars": {"pw": {"type": "password", "length": 8},
             "keeper": {"type": "node", "from": ["BUH1", "BUH2", "SALE1"]}}

A setup step takes a value as `{{var.<name>}}`: in `run` quoted for the shell of the step (scripts.QUOTES, like
`{{id.group}}` of the check scripts), in `config` and `console` as it is (every value is printable ASCII without
anything a shell or IOS reads specially), and as the whole `node` of the step (`"node": "{{var.keeper}}"`, a value of
type `node`). Titles are fixed text. The check scripts take the same placeholder (scripts.py, CONTRACTS 2.9).

Sizes are checked against the longest value a placeholder may take, a step on a `node` value against every node it may
land on. Values never go into the log or into an error text of the manager; the session object gives them to the plugin
(CONTRACTS 2.3), which shows them to the author and to observers only.
"""

import copy
import re
import secrets

from . import scripts as scripts_mod

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MAX_VARS = 20
TYPES = ("password", "int", "choice", "node")
FIELDS = {"password": {"type", "length", "charset"}, "int": {"type", "min", "max"},
          "choice": {"type", "from"}, "node": {"type", "from"}}
# No look-alike characters: a student types the value read from a file or a screen.
CHARSETS = {"alnum": "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789",
            "lower": "abcdefghijkmnpqrstuvwxyz",
            "digits": "0123456789"}
DEFAULT_CHARSET = "alnum"
PASSWORD_LENGTH = (4, 64)
DEFAULT_LENGTH = 10
INT_BOUND = 10 ** 9  # min and max of an `int` within ±INT_BOUND: at most 11 characters
MAX_FROM = 50
MAX_CHOICE = 64
# A value of `choice`: letters, digits, spaces inside and . _ : / , @ + = - : nothing sh, PowerShell, RouterOS (inside
# their quotes) or IOS reads specially, no `?` (the help of IOS) and no `{` (a placeholder).
CHOICE_RE = re.compile(r"[A-Za-z0-9._:/,@+=-](?:[A-Za-z0-9 ._:/,@+=-]{0,62}[A-Za-z0-9._:/,@+=-])?")
PLACEHOLDER = "{{var.%s}}"
PLACEHOLDER_RE = re.compile(r"\{\{var\.([a-z][a-z0-9_]{0,31})\}\}")
# Anything that looks like a placeholder: a misspelt one is a problem, not text that silently stays as it is.
LOOSE_RE = re.compile(r"\{\{\s*var\s*\.([^{}]{0,64})\}\}")


class MissingValues(ValueError):
    """The definition takes values the workspace does not have."""


def is_int(value):
    return type(value) is int


def check(raw, *, nodes: set, known: set, problem) -> dict:
    """Validate and normalize `vars`. Reports through problem(path, code, message); returns {name: spec} with the
    defaults filled in (an empty dict when nothing is sound).

    nodes: the names of the sound nodes; known: of every node sent (a node with its own problem is reported there).
    """
    if not isinstance(raw, dict):
        problem("vars", "bad_type", "object: name -> {type, ...}")
        return {}
    if len(raw) > MAX_VARS:
        problem("vars", "out_of_range", f"at most {MAX_VARS} values")
        return {}
    out = {}
    for name in sorted(raw):
        spec = raw[name]
        path = f"vars.{name[:40]}"
        if not NAME_RE.fullmatch(name):
            problem(path, "bad_name", NAME_RE.pattern)
            continue
        if not isinstance(spec, dict):
            problem(path, "bad_type", "object expected")
            continue
        kind = spec.get("type")
        if kind is None:
            problem(f"{path}.type", "required", ", ".join(TYPES))
            continue
        if kind not in TYPES:
            problem(f"{path}.type", "out_of_range", ", ".join(TYPES))
            continue
        ok = True

        def bad(field, code, message=""):
            nonlocal ok
            ok = False
            problem(f"{path}.{field}", code, message)

        for key in sorted(set(spec) - FIELDS[kind]):
            bad(key, "unknown_field", f"a value of type {kind} has {', '.join(sorted(FIELDS[kind] - {'type'}))}")
        entry = {"type": kind}
        if kind == "password":
            length = spec.get("length", DEFAULT_LENGTH)
            low, high = PASSWORD_LENGTH
            if not is_int(length):
                bad("length", "bad_type", "integer")
            elif not low <= length <= high:
                bad("length", "out_of_range", f"{low}..{high}")
            charset = spec.get("charset", DEFAULT_CHARSET)
            if charset not in CHARSETS:
                bad("charset", "out_of_range", ", ".join(CHARSETS))
            entry.update(length=length, charset=charset)
        elif kind == "int":
            for key in ("min", "max"):
                value = spec.get(key)
                if value is None:
                    bad(key, "required")
                elif not is_int(value):
                    bad(key, "bad_type", "integer")
                elif not -INT_BOUND <= value <= INT_BOUND:
                    bad(key, "out_of_range", f"-{INT_BOUND}..{INT_BOUND}")
                else:
                    entry[key] = value
            if ok and entry["min"] > entry["max"]:
                bad("max", "out_of_range", f"at least min ({entry['min']})")
        else:
            items = spec.get("from")
            if items is None:
                bad("from", "required")
            elif not isinstance(items, list) or not all(isinstance(x, str) for x in items):
                bad("from", "bad_type", "a list of strings")
            elif not 1 <= len(items) <= MAX_FROM:
                bad("from", "out_of_range", f"1..{MAX_FROM} items")
            else:
                seen = set()
                for i, value in enumerate(items):
                    if value in seen:
                        bad(f"from[{i}]", "duplicate_name", value[:MAX_CHOICE])
                    elif kind == "choice" and not CHOICE_RE.fullmatch(value):
                        bad(f"from[{i}]", "bad_format",
                            f"1..{MAX_CHOICE} characters: letters, digits, spaces inside and . _ : / , @ + = -")
                    elif kind == "node" and value not in known:
                        bad(f"from[{i}]", "unknown_node", value[:80])
                    elif kind == "node" and value not in nodes:
                        ok = False  # The node has its own problem
                    seen.add(value)
                entry["from"] = list(items)
        if ok:
            out[name] = entry
    return out


def names_in(text) -> list:
    """The names of the values a text takes, in order of appearance, without repeats."""
    return list(dict.fromkeys(PLACEHOLDER_RE.findall(text))) if isinstance(text, str) else []


def bad_placeholders(text) -> list:
    """What looks like a placeholder of a value in a text but is not one ({{var.PW}}, {{ var.pw }})."""
    if not isinstance(text, str):
        return []
    return [m[0] for m in LOOSE_RE.finditer(text) if not PLACEHOLDER_RE.fullmatch(m[0])]


def node_var(value):
    """The name of the value a `node` field is, when it is a placeholder as a whole; else None."""
    found = PLACEHOLDER_RE.fullmatch(value) if isinstance(value, str) else None
    return found[1] if found else None


def values_of(spec: dict) -> list | None:
    """Every value a spec may take, when they are listed (choice, node); None otherwise."""
    return list(spec["from"]) if spec["type"] in ("choice", "node") else None


def longest(spec: dict, quote=None) -> int:
    """The longest a value of the spec gets, quoted by quote(value) when given (the values are ASCII: characters are
    bytes)."""
    quote = quote or (lambda value: value)
    if spec["type"] == "password":
        return len(quote("a" * spec["length"]))
    if spec["type"] == "int":
        return max(len(quote(str(spec["min"]))), len(quote(str(spec["max"]))))
    return max(len(quote(value)) for value in spec["from"])


def worst(text: str, specs: dict, quote=None) -> str:
    """The text with each placeholder as long as its longest value: what the sizes are checked against."""
    return PLACEHOLDER_RE.sub(lambda m: "x" * longest(specs[m[1]], quote) if m[1] in specs else m[0], text)


def substitute(text: str, values: dict, quote=None) -> str:
    """The text with the values in; quote(value) wraps each (in `run`). Raises MissingValues for a value not drawn."""
    def one(m):
        if m[1] not in values:
            raise MissingValues(m[1])
        return quote(values[m[1]]) if quote else values[m[1]]

    return PLACEHOLDER_RE.sub(one, text)


def draw(spec: dict) -> str:
    """One value of a spec from the CSPRNG; every value is a string (an `int` in decimal)."""
    if spec["type"] == "password":
        alphabet = CHARSETS[spec["charset"]]
        return "".join(secrets.choice(alphabet) for _ in range(spec["length"]))
    if spec["type"] == "int":
        return str(spec["min"] + secrets.randbelow(spec["max"] - spec["min"] + 1))
    return secrets.choice(spec["from"])


def generate(definition: dict | None) -> dict | None:
    """The values of a new project of the lab: {name: value}, None when the lab has none."""
    specs = (definition or {}).get("vars") or {}
    return {name: draw(spec) for name, spec in sorted(specs.items())} or None


def step_nodes(step: dict, specs: dict | None) -> list:
    """The nodes a step may land on: its own, or every node of its `node` value."""
    name = node_var(step.get("node"))
    if name is not None and specs and name in specs:
        return list(specs[name]["from"])
    return [step["node"]]


def worst_step(step: dict, specs: dict | None) -> dict:
    """A step with the longest values in its `config` and `console`: the final configurations are checked with it."""
    if not specs:
        return step
    out = dict(step)
    for field in ("config", "console"):
        if isinstance(out.get(field), str):
            out[field] = worst(out[field], specs)
    return out


def resolve_nodes(definition: dict | None, values: dict | None) -> dict | None:
    """The definition with the `node` of each step that names a value replaced by that value (setup failures name the
    step's node; the texts of the steps stay as they are)."""
    if not definition or not definition.get("vars") or not definition.get("setup"):
        return definition
    out = dict(definition)
    out["setup"] = [dict(step, node=_node_of(step, values)) for step in definition["setup"]]
    return out


def _node_of(step: dict, values: dict | None) -> str:
    name = node_var(step["node"])
    if name is None:
        return step["node"]
    if not values or name not in values:
        raise MissingValues(name)
    return values[name]


def resolve(definition: dict, values: dict | None, shell_of) -> dict:
    """The definition with the values of a project in its setup steps (labdef.deploy_ticket).

    shell_of(step, node) -> the shell of a `run` step on that node: its values are quoted for it. A lab without `vars`
    is returned as it is. Raises MissingValues when a value was not drawn.
    """
    if not definition.get("vars") or not definition.get("setup"):
        return definition
    out = copy.deepcopy(definition)
    values = values or {}
    for step in out["setup"]:
        step["node"] = _node_of(step, values)
        if "run" in step:
            step["run"] = substitute(step["run"], values, scripts_mod.QUOTES.get(shell_of(step, step["node"]),
                                                                         scripts_mod.quote_sh))
        for field in ("config", "console"):
            if field in step:
                step[field] = substitute(step[field], values)
    return out


def prompt_fingerprint() -> dict:
    """What the prompt of the setup must know of `vars` (labsetup.prompt_fingerprint)."""
    return {"name": NAME_RE.pattern, "max": MAX_VARS, "placeholder": PLACEHOLDER % "<name>",
            "in": ["run", "config", "console", "node"],
            "types": {kind: sorted(fields) for kind, fields in FIELDS.items()},
            "charsets": sorted(CHARSETS), "password_length": list(PASSWORD_LENGTH),
            "password_default": [DEFAULT_LENGTH, DEFAULT_CHARSET], "from": MAX_FROM, "choice": MAX_CHOICE}
