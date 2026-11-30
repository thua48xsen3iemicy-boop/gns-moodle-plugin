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
 * The "Setup" block of the lab editor: the teacher's own setup steps of a lab (`setup` of gns3lab.lab/2,
 * docs/lab-setup/README.md §4, §6a; plugin docs/lab-setup.md).
 *
 * The main path is the prompt for a neural network (promptwindow.js): the teacher describes what to set up, copies the
 * prompt, pastes the answer, sees its steps as cards with the problems the editor finds itself, asks the lab manager and
 * replaces the steps of the lab (or appends to them) in one change the editor can undo. The fields of each step and the
 * JSON of the whole list are folded under the cards for small edits. The block never talks to the lab manager itself:
 * the host checks a candidate lab (validate).
 *
 * With the lab manager's `setup-vars` the block also edits the values of the student (`vars` of the lab,
 * docs/lab-setup/README.md §15): values the manager draws for each project, which the steps take as {{var.<name>}}
 * (in `run`, `config`, `console`, and as the whole `node` of a step for a value of type node).
 *
 * @module     mod_gns3lab/setupform
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */

import {answerJSON, open as openWindow} from 'mod_gns3lab/promptwindow';
import {familyOf, promptLab as labForPrompt, shellOf} from 'mod_gns3lab/labprompt';

/**
 * Limits of the setup (CONTRACTS §2.6): steps, title length, bytes of `run`, timeout of a step and of all of them,
 * characters of `console` and of one of its lines.
 */
export const LIMITS = {steps: 30, title: 120, runBytes: 8000, timeout: 120, timeoutDefault: 60, timeoutTotal: 600,
  console: 4000, consoleLine: 250};
const ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const FIELDS = ["id", "title", "node", "run", "shell", "timeout", "config", "console"];
const RUN_ONLY = ["run", "shell", "timeout"];
/* `reload` and its abbreviations from `rel` (also after `do`): the lab manager refuses them in `console` */
const RELOAD_RE = /^\s*(?:do\s+)?rel(?:o(?:a(?:d)?)?)?(?:\s|$)/im;
const SHELLS = ["sh", "powershell", "routeros"];
const PATH_RE = /^setup\[(\d+)\](?:\.(.+))?$/;
const VARS_PATH_RE = /^vars(?:\.(.+))?$/;
/* the values of the student (CONTRACTS §2.6 `vars`): names, kinds and their fields */
export const VARS = {max: 20, from: 50, choice: 64, passwordMin: 4, passwordMax: 64, passwordDefault: 10, intBound: 1e9,
  types: {password: ["length", "charset"], int: ["min", "max"], choice: ["from"], node: ["from"]},
  charsets: ["alnum", "lower", "digits"]};
const VAR_NAME_RE = /^[a-z][a-z0-9_]{0,31}$/;
const VAR_RE = /\{\{var\.([a-z][a-z0-9_]{0,31})\}\}/g;
const VAR_WHOLE_RE = /^\{\{var\.([a-z][a-z0-9_]{0,31})\}\}$/;
const VAR_LOOSE_RE = /\{\{\s*var\s*\.([^{}]{0,64})\}\}/g;
/* a line of `console` that starts with a value: the lab manager refuses it (a value is an argument, not a command) */
const VAR_FIRST_RE = /^\s*(?:do\s+)?\{\{\s*var\b/im;
const CHOICE_RE = /^[A-Za-z0-9._:/,@+=-](?:[A-Za-z0-9 ._:/,@+=-]{0,62}[A-Za-z0-9._:/,@+=-])?$/;

const clone = v => JSON.parse(JSON.stringify(v));
const isObject = v => !!v && typeof v === "object" && !Array.isArray(v);
const bytes = text => new TextEncoder().encode(String(text)).length;

/**
 * The name of the value a `node` field is, when it is {{var.<name>}} as a whole.
 *
 * @param {*} node the field
 * @return {string|null}
 */
export const nodeVar = node => {
  const m = typeof node === "string" ? VAR_WHOLE_RE.exec(node) : null;
  return m ? m[1] : null;
};

/**
 * The names of the values a text takes, without repeats, and what looks like a value but is not one ({{var.PW}}).
 *
 * @param {*} text a field of a step
 * @return {{names: Array<string>, bad: Array<string>}}
 */
export const varsIn = text => {
  if (typeof text !== "string") {
    return {names: [], bad: []};
  }
  const names = [...new Set([...text.matchAll(VAR_RE)].map(m => m[1]))];
  const bad = [...text.matchAll(VAR_LOOSE_RE)].map(m => m[0]).filter(x => !VAR_WHOLE_RE.test(x));
  return {names, bad};
};

/**
 * The problems of the values of the student (CONTRACTS §2.6 `vars`) the editor sees without the lab manager.
 *
 * @param {*} vars the object of values (null: none)
 * @param {Array} nodes devices of the lab [{name}]
 * @param {Function} str texts
 * @return {Array<string>}
 */
export const varsProblems = (vars, nodes, str) => {
  if (vars === null || vars === undefined) {
    return [];
  }
  if (!isObject(vars)) {
    return [str("ed_vars_p_object")];
  }
  const names = Object.keys(vars);
  const out = names.length > VARS.max ? [str("ed_vars_p_toomany", VARS.max)] : [];
  const lab = new Set(nodes.map(n => n.name));
  names.forEach(name => {
    const spec = vars[name];
    const say = (key, a) => out.push(name + ": " + str(key, a));
    if (!VAR_NAME_RE.test(name)) {
      say("ed_vars_p_name");
      return;
    }
    if (!isObject(spec) || !VARS.types[spec.type]) {
      say("ed_vars_p_type", Object.keys(VARS.types).join(", "));
      return;
    }
    Object.keys(spec).filter(k => k !== "type" && !VARS.types[spec.type].includes(k))
      .forEach(k => say("ed_vars_p_field", k));
    if (spec.type === "password") {
      if (spec.length !== undefined && !(Number.isInteger(spec.length) && spec.length >= VARS.passwordMin
          && spec.length <= VARS.passwordMax)) {
        say("ed_vars_p_length", {min: VARS.passwordMin, max: VARS.passwordMax});
      }
      if (spec.charset !== undefined && !VARS.charsets.includes(spec.charset)) {
        say("ed_vars_p_charset", VARS.charsets.join(", "));
      }
    } else if (spec.type === "int") {
      const ok = v => Number.isInteger(v) && Math.abs(v) <= VARS.intBound;
      if (!ok(spec.min) || !ok(spec.max) || spec.min > spec.max) {
        say("ed_vars_p_int", VARS.intBound);
      }
    } else if (!Array.isArray(spec.from) || !spec.from.length || spec.from.length > VARS.from
        || !spec.from.every(x => typeof x === "string") || new Set(spec.from).size !== spec.from.length) {
      say("ed_vars_p_from", VARS.from);
    } else if (spec.type === "choice" && !spec.from.every(x => CHOICE_RE.test(x))) {
      say("ed_vars_p_choice", VARS.choice);
    } else if (spec.type === "node") {
      spec.from.filter(x => !lab.has(x)).forEach(x => say("ed_setup_p_unknownnode", x));
    }
  });
  return out;
};

/**
 * One value of the student in words for the block: its kind and what it is drawn from.
 *
 * @param {Object} spec {type, ...}
 * @param {Function} str texts
 * @return {string}
 */
const varText = (spec, str) => {
  if (!isObject(spec)) {
    return "?";
  }
  if (spec.type === "password") {
    return str("ed_vars_password", {length: Number.isInteger(spec.length) ? spec.length : VARS.passwordDefault,
      charset: spec.charset || VARS.charsets[0]});
  }
  if (spec.type === "int") {
    return str("ed_vars_int", {min: spec.min, max: spec.max});
  }
  if (spec.type === "choice" || spec.type === "node") {
    return str("ed_vars_" + spec.type, (Array.isArray(spec.from) ? spec.from : []).join(", "));
  }
  return String(spec.type);
};

/**
 * What a device of the lab takes as a step: `run` (QEMU with a guest agent, not the external connection, not Windows:
 * the lab manager runs no PowerShell steps yet), `config` (IOL and VPCS) or "" (none). The lab manager checks it again:
 * a QEMU image without a guest agent says so there.
 *
 * @param {Object|null} node device {kind, uplink, os}
 * @return {string}
 */
export const stepKind = node => !node ? "" : node.kind === "qemu" ? (node.uplink || familyOf(node) === "windows" ? "" : "run")
  : node.kind === "iou" || node.kind === "vpcs" ? "config" : "";

/**
 * The shell of a `run` step on a device: RouterOS for a MikroTik guest, PowerShell for Windows (the `os` of its image),
 * else `sh` (the slot runs /bin/sh).
 *
 * @param {Object|null} node device {kind, guest, os}
 * @return {string}
 */
export const familyShell = node => shellOf(node);

/**
 * Whether a device takes `console` steps: an IOL node, when the lab manager has `setup-iol-console`.
 *
 * @param {Object|null} node device {kind}
 * @param {boolean} on the lab manager types commands into the console of IOL
 * @return {boolean}
 */
export const takesConsole = (node, on) => !!on && !!node && node.kind === "iou";

/**
 * The problems of the `console` of a step (CONTRACTS §2.6): text, characters, size, help and reload.
 *
 * @param {*} text the field
 * @param {Function} str texts
 * @return {Array<string>}
 */
const consoleProblems = (text, str) => {
  if (typeof text !== "string" || !text.trim()) {
    return [str("ed_setup_p_needconsole")];
  }
  if (/[^\n\x20-\x7e]/.test(text)) {
    return [str("ed_setup_p_ascii")];
  }
  if (text.length > LIMITS.console) {
    return [str("ed_setup_p_consolelarge", LIMITS.console)];
  }
  const long = text.split("\n").findIndex(line => line.length > LIMITS.consoleLine);
  if (long >= 0) {
    return [str("ed_setup_p_consoleline", {line: long + 1, max: LIMITS.consoleLine})];
  }
  if (text.includes("?")) {
    return [str("ed_setup_p_question")];
  }
  if (VAR_FIRST_RE.test(text)) {
    return [str("ed_setup_p_varfirst")];
  }
  return RELOAD_RE.test(text) ? [str("ed_setup_p_reload")] : [];
};

/**
 * The problems of a list of steps the editor sees without the lab manager (docs/lab-setup/README.md §4).
 *
 * @param {Array} list steps
 * @param {Array} nodes devices of the lab [{name, kind, guest, uplink}]
 * @param {Function} str texts
 * @param {Object} [opts] {console: the lab manager has `setup-iol-console`, vars: the values of the lab (an object or
 *     null), withVars: the lab manager has `setup-vars`}
 * @return {{steps: Array<Array<string>>, general: Array<string>}} texts per step and of the whole list
 */
export const problemsOf = (list, nodes, str, opts = {}) => {
  const byName = new Map(nodes.map(n => [n.name, n]));
  const vars = isObject(opts.vars) ? opts.vars : {};
  /* the values a text takes must be values of the lab, and the lab manager must take them */
  const texts = (step, out) => ["run", "config", "console"].forEach(field => {
    const found = varsIn(step[field]);
    found.bad.forEach(x => out.push(str("ed_setup_p_badvar", x)));
    found.names.filter(name => !vars[name]).forEach(name => out.push(str("ed_setup_p_unknownvar", name)));
    if (found.names.length && !opts.withVars) {
      out.push(str("ed_setup_p_novars"));
    }
  });
  const seen = new Set();
  let total = 0;
  const steps = list.map(step => {
    const out = [];
    if (!isObject(step)) {
      out.push(str("ed_setup_p_notobject"));
      return out;
    }
    Object.keys(step).filter(k => !FIELDS.includes(k)).forEach(k => out.push(str("ed_setup_p_unknownfield", k)));
    if (typeof step.id !== "string" || !ID_RE.test(step.id)) {
      out.push(str("ed_setup_p_badid", step.id === undefined ? "" : String(step.id)));
    } else if (seen.has(step.id)) {
      out.push(str("ed_setup_p_dupid", step.id));
    }
    seen.add(step.id);
    const title = typeof step.title === "string" ? step.title.trim() : "";
    if (!title || title.length > LIMITS.title) {
      out.push(str("ed_setup_p_title", LIMITS.title));
    }
    const name = nodeVar(step.node);
    let node = typeof step.node === "string" ? byName.get(step.node) : null;
    if (name !== null) {
      /* a step on a value of type node: every device of its list must take the same step */
      const spec = vars[name];
      const all = spec && spec.type === "node" && Array.isArray(spec.from) ? spec.from.map(x => byName.get(x)) : [];
      if (!opts.withVars) {
        out.push(str("ed_setup_p_novars"));
      } else if (!spec) {
        out.push(str("ed_setup_p_unknownvar", name));
      } else if (spec.type !== "node") {
        out.push(str("ed_setup_p_varnotnode", name));
      } else if (all.length && all.every(Boolean)) {
        const kinds = new Set(all.map(n => stepKind(n) + "/" + (stepKind(n) === "run" ? familyShell(n) : n.kind)));
        if (kinds.size > 1 || !stepKind(all[0])) {
          out.push(str("ed_setup_p_varmixed", name));
        } else {
          node = all[0];
        }
      }
    }
    texts(step, out);
    const kind = stepKind(node);
    /* a value has said above what is wrong with its devices */
    if (name === null && (typeof step.node !== "string" || !step.node)) {
      out.push(str("ed_setup_p_nonode"));
    } else if (name === null && !node) {
      out.push(str("ed_setup_p_unknownnode", step.node));
    } else if (name === null && !kind) {
      out.push(str("ed_setup_p_nosteps", step.node));
    }
    if (kind === "run") {
      if (step.config !== undefined) {
        out.push(str("ed_setup_p_field", "config"));
      }
      if (typeof step.run !== "string" || !step.run.trim()) {
        out.push(str("ed_setup_p_needrun"));
      } else if (bytes(step.run) > LIMITS.runBytes) {
        out.push(str("ed_setup_p_runlarge", LIMITS.runBytes));
      }
      if (step.shell !== undefined && !SHELLS.includes(step.shell)) {
        out.push(str("ed_setup_p_badshell", String(step.shell)));
      } else if (step.shell !== undefined && step.shell !== familyShell(node)) {
        out.push(str("ed_setup_p_shell", familyShell(node)));
      }
      if (step.timeout !== undefined && !(Number.isInteger(step.timeout) && step.timeout >= 1
          && step.timeout <= LIMITS.timeout)) {
        out.push(str("ed_setup_p_timeout", LIMITS.timeout));
      }
      total += Number.isInteger(step.timeout) ? step.timeout : LIMITS.timeoutDefault;
    } else if (kind === "config" && step.console !== undefined) {
      if (node.kind !== "iou") {
        out.push(str("ed_setup_p_field", "console"));
      } else if (!opts.console) {
        out.push(str("ed_setup_p_noconsole"));
      }
      ["run", "shell"].filter(k => step[k] !== undefined).forEach(k => out.push(str("ed_setup_p_field", k)));
      if (step.config !== undefined) {
        out.push(str("ed_setup_p_both"));
      }
      out.push(...consoleProblems(step.console, str));
      if (step.timeout !== undefined && !(Number.isInteger(step.timeout) && step.timeout >= 1
          && step.timeout <= LIMITS.timeout)) {
        out.push(str("ed_setup_p_timeout", LIMITS.timeout));
      }
      total += Number.isInteger(step.timeout) ? step.timeout : LIMITS.timeoutDefault;
    } else if (kind === "config") {
      RUN_ONLY.filter(k => step[k] !== undefined).forEach(k => out.push(str("ed_setup_p_field", k)));
      if (typeof step.config !== "string" || !step.config.trim()) {
        out.push(str("ed_setup_p_needconfig"));
      } else if (/[^\n\x20-\x7e]/.test(step.config)) {
        out.push(str("ed_setup_p_ascii"));
      }
    }
    return out;
  });
  const general = [];
  if (list.length > LIMITS.steps) {
    general.push(str("ed_setup_p_toomany", LIMITS.steps));
  }
  if (total > LIMITS.timeoutTotal) {
    general.push(str("ed_setup_p_total", {total, max: LIMITS.timeoutTotal}));
  }
  return {steps, general};
};

/**
 * The steps of an answer of a neural network: {"setup": [...]} or a bare list, also inside a fenced json block.
 *
 * @param {string} raw answer
 * @return {Array<Object>}
 * @throws {Error} when it is not a list of objects
 */
export const answerSteps = raw => {
  const value = answerJSON(raw);
  const list = Array.isArray(value) ? value : isObject(value) && Array.isArray(value.setup) ? value.setup : null;
  if (!list || !list.every(isObject)) {
    throw new Error("not a list of setup steps");
  }
  return list;
};

/**
 * The values of the student an answer carries: {"vars": {...}, "setup": [...]} (CONTRACTS §2.6 `vars`).
 *
 * @param {string} raw answer
 * @return {Object|null} null when the answer has no `vars` (or it is not an object)
 */
export const answerVars = raw => {
  try {
    const value = answerJSON(raw);
    return isObject(value) && isObject(value.vars) ? value.vars : null;
  } catch (e) {
    return null;
  }
};

/**
 * The block for the lab editor.
 *
 * @param {Object} o the host: esc, str and S (strings), get() (the steps, a list) and set(list) (one undoable change),
 *     lab() with nodes [{name, image, kind, category, guest, os, uplink, uplink_port, random_ifnames, ports}], links
 *     [{a, b}] (ends {node, adapter, port}) and segments of the definition (labprompt.js promptLab), editable (the lab
 *     manager has `lab-setup`), prompt (text of prompts/setup.<lang>.md or ""), validate(list) giving a promise of the
 *     manager's problems of the lab with these steps, problems() (the manager's problems of the last check of the lab,
 *     {path, code, message}), fieldError(text) (used only when the block is not in root), root (where the block and the
 *     window of the prompt are)
 * @return {{html: Function, change: Function, action: Function, fix: Function}} the HTML of the block, a change of one
 *     of its fields and a click on one of its buttons (both true when the block took it), and the window that fixes one
 *     step that failed in an authoring run (false when the lab has no such step). With the lab manager's `setup-vars`:
 *     withVars, getVars() (the values of the lab, an object or null), setVars(object|null) and setBoth(list, vars)
 *     (the steps and the values in one undoable change); validate(list, vars) then also takes the values.
 */
export const create = o => {
  const esc = o.esc, str = o.str, S = o.S || {};
  const editable = !!o.editable;
  const withVars = editable && !!o.withVars;
  const steps = () => (Array.isArray(o.get()) ? o.get() : []);
  const labVars = () => (o.getVars && isObject(o.getVars()) && Object.keys(o.getVars()).length ? o.getVars() : null);
  const nodes = () => (o.lab() || {}).nodes || [];
  const byName = name => nodes().find(n => n.name === name) || null;
  /* the device a step lands on: its own, or the first of its value of type node (they all take the same step) */
  const nodeFor = (name, vars = labVars()) => {
    const v = nodeVar(name);
    const spec = v !== null && vars ? vars[v] : null;
    return v === null ? byName(name)
      : spec && spec.type === "node" && Array.isArray(spec.from) ? byName(spec.from[0]) : null;
  };
  const opts = vars => ({console: o.console, withVars, vars: vars === undefined ? labVars() : vars});
  const memo = {task: "", answer: ""};
  const open = {manual: false, json: false, vars: false};

  /* ---------- the prompt ---------- */
  /* the devices with their systems, what a step is on them and their cabled interfaces, the segments with addresses */
  const labJSON = () => {
    const ctx = o.lab() || {};
    return JSON.stringify(labForPrompt(ctx, n => {
      const kind = stepKind(n);
      /* an IOL node takes startup-config lines or commands typed into its console */
      return kind === "run" ? {step: kind, shell: familyShell(n)}
        : takesConsole(n, o.console) ? {step: ["config", "console"]} : {step: kind || null};
    }), null, 2);
  };
  /* the steps with the values of the lab: the answer comes back in the same shape */
  const promptText = (task, list = steps()) => String(o.prompt).replace("[[LAB]]", () => labJSON())
    .replace("[[SETUP]]", () => (list.length || labVars() ? JSON.stringify(Object.assign(labVars() ? {vars: labVars()} : {},
      {setup: list}), null, 2) : str("ed_setup_prompt_nosetup")))
    .replace("[[TASK]]", () => task || str("ed_setup_prompt_notask"));

  /* ---------- a step as a card ---------- */
  const problemLine = p => `${S["problem_" + p.code] || p.code}${p.message ? " (" + p.message + ")" : ""}`;
  const card = (step, i, problems, attr, vars) => {
    const node = nodeFor(step.node, vars);
    const kind = stepKind(node) || (step.run !== undefined ? "run" : step.config !== undefined ? "config" : "");
    const v = nodeVar(step.node);
    const spec = v !== null && vars ? vars[v] : null;
    const meta = [step.node || "—", spec && Array.isArray(spec.from) ? spec.from.join(", ")
      : node ? node.image || node.kind : ""];
    if (kind === "run") {
      meta.push(step.shell || familyShell(node), str("ed_setup_seconds", Number.isInteger(step.timeout) ? step.timeout
        : LIMITS.timeoutDefault));
    } else if (kind === "config" && step.console !== undefined) {
      meta.push(str("ed_setup_kind_console"), str("ed_setup_seconds", Number.isInteger(step.timeout) ? step.timeout
        : LIMITS.timeoutDefault));
    } else if (kind === "config") {
      meta.push(str("ed_setup_kind_config"));
    }
    const code = kind === "config" ? (step.console !== undefined ? step.console : step.config)
      : step.run !== undefined ? step.run : step.config !== undefined ? step.config : step.console;
    return `<article class="ed-ans-script ed-setup-card${problems.length ? " bad" : ""}" ${attr}="${i}">
      <header><b>${esc(typeof step.title === "string" && step.title.trim() ? step.title : str("ed_setup_untitled"))}</b>
        <code>${esc(typeof step.id === "string" ? step.id : "")}</code></header>
      <div class="ed-ans-meta">${meta.filter(Boolean).map(x => `<span>${esc(x)}</span>`).join("")}</div>
      <pre class="mono">${esc(typeof code === "string" ? code : "")}</pre>
      ${problems.length ? `<ul class="ed-ans-problems" role="alert">${problems.map(x => `<li>${esc(x)}</li>`).join("")}</ul>`
        : ""}
    </article>`;
  };

  /* ---------- the window of the prompt ---------- */
  /* answer: {vars} of the answer being reviewed; vars(answerVars) gives the values the lab would have with it */
  const windowOf = (extra, answer, vars) => openWindow(Object.assign({
    esc, root: o.root, t: (key, a) => str("ed_setup_prompt" + key, a),
    parse: raw => {
      const list = answerSteps(raw);
      answer.vars = withVars ? answerVars(raw) : null;
      return list;
    },
    local: list => problemsOf(list, nodes(), str, opts(vars(answer.vars))).steps,
    general: list => problemsOf(list, nodes(), str, opts(vars(answer.vars))).general
      .concat(answer.vars ? varsProblems(answer.vars, nodes(), str).map(x => str("ed_vars") + ": " + x) : []),
    card: (step, i, problems) => card(step, i, problems, "data-answer-step", vars(answer.vars)),
    problemName: code => S["problem_" + code] || code,
  }, extra));
  /* the values of the lab with those of an answer: they replace the values of the same name */
  const merged = extra => (extra ? Object.assign({}, labVars() || {}, extra) : labVars());
  /* the steps of the answer in place of those of the lab, or after them */
  const openPrompt = tab => {
    const answer = {vars: null};
    /* "Replace" takes the values of the answer as the values of the lab; an answer without them keeps the lab's */
    const replaced = () => (answer.vars ? answer.vars : labVars());
    const apply = (list, vars) => (answer.vars ? o.setBoth(clone(list), clone(vars)) : o.set(clone(list)));
    const actions = [{name: "replace", label: str("ed_setup_prompt_replace"), primary: true,
      run: list => apply(list, replaced())}];
    if (steps().length) {
      actions.push({
        name: "append", label: str("ed_setup_prompt_append"),
        blocked: list => {
          const ids = new Set(steps().map(x => x.id));
          const clash = list.map(x => x.id).filter(id => ids.has(id));
          /* a value of the same name must be the same value */
          const own = labVars() || {};
          const vars = Object.keys(answer.vars || {}).filter(k => own[k] && JSON.stringify(own[k]) !== JSON.stringify(
            answer.vars[k]));
          return clash.length ? str("ed_setup_prompt_appendclash", clash.join(", "))
            : vars.length ? str("ed_vars_appendclash", vars.join(", ")) : "";
        },
        run: list => apply(steps().concat(list), merged(answer.vars)),
      });
    }
    return windowOf({
      memo, tab, promptText,
      /* the answer as the whole setup of the lab: what "Replace" gives */
      validate: list => o.validate(clone(list), replaced()),
      locate: (p, list) => {
        const m = PATH_RE.exec(p.path || "");
        /* a device the lab lacks: the editor has said so in its own words */
        if (m && m[2] === "node" && p.code === "unknown_node" && list[+m[1]]) {
          return false;
        }
        return m ? {i: +m[1], field: m[2] || ""} : null;
      },
      actions,
    }, answer, vars => vars || labVars());
  };
  /**
   * The window that fixes one step: the task names the step, its code and the error, the answer replaces that step only.
   *
   * @param {{step: string, node: string, exitcode: number, message: string, stdout: string, stderr: string}} err
   *   setup_error of an authoring run, with the ends of the output of the step (empty from an older manager)
   * @return {boolean} false when the lab has no such step
   */
  const fix = err => {
    const list = steps();
    const at = list.findIndex(x => x.id === err.step);
    if (at < 0 || !editable || !o.prompt) {
      return false;
    }
    const step = list[at];
    const code = typeof step.run === "string" ? step.run : typeof step.config === "string" ? step.config
      : typeof step.console === "string" ? step.console : "";
    /* the lines before the error line usually tell the cause: the ends of both streams go into the task */
    const output = [["stdout", err.stdout], ["stderr", err.stderr]].filter(([, text]) => text)
      .flatMap(([name, text]) => [name + ":", text.replace(/\n+$/, ""), ""]);
    const fixMemo = {answer: "", task: [str("ed_setup_fix_task", {step: err.step, node: err.node || step.node || "",
      code: err.exitcode, message: err.message || str("ed_setup_fix_nomessage")}), "",
    ...(output.length ? [str("ed_setup_fix_output"), ...output] : []), str("ed_setup_fix_code"), code, "",
    str("ed_setup_fix_ask")].join("\n")};
    const chosen = answer => Math.max(0, answer.findIndex(x => x.id === err.step));
    /* values in the answer join those of the lab (a value of the same name is replaced) */
    const parsed = {vars: null};
    windowOf({
      memo: fixMemo, tab: "prompt", note: str("ed_setup_fix_note", err.step), promptText,
      validate: answer => {
        const next = steps().slice();
        next[at] = clone(answer[chosen(answer)]);
        return o.validate(next, merged(parsed.vars));
      },
      /* the problems of the fixed step go onto its card; those of the other steps are not the answer's */
      locate: (p, answer) => {
        const m = PATH_RE.exec(p.path || "");
        return m && +m[1] === at ? {i: chosen(answer), field: m[2] || ""} : null;
      },
      actions: [{
        name: "replacestep", label: str("ed_setup_fix_apply", err.step), primary: true,
        blocked: answer => answer.length === 1 || answer.some(x => x.id === err.step) ? "" : str("ed_setup_fix_one", err.step),
        run: answer => {
          const next = steps().slice();
          const i = next.findIndex(x => x.id === err.step);
          next[i < 0 ? at : i] = clone(answer[chosen(answer)]);
          if (parsed.vars) {
            o.setBoth(next, clone(merged(parsed.vars)));
          } else {
            o.set(next);
          }
        },
      }],
    }, parsed, vars => merged(vars));
    return true;
  };

  /* ---------- the block ---------- */
  /* the lab manager's problems of the values (path vars or vars.<name>…) */
  const managerVarProblems = () => (o.problems ? o.problems() : []).filter(p => VARS_PATH_RE.test(p.path || ""))
    .map(p => `${VARS_PATH_RE.exec(p.path)[1] ? VARS_PATH_RE.exec(p.path)[1] + ": " : ""}${problemLine(p)}`);
  const managerProblems = () => {
    const out = new Map();
    (o.problems ? o.problems() : []).forEach(p => {
      const m = PATH_RE.exec(p.path || "");
      if (m) {
        const list = out.get(+m[1]) || [];
        list.push(`${m[2] ? m[2] + ": " : ""}${problemLine(p)}`);
        out.set(+m[1], list);
      }
    });
    return out;
  };
  const manualHTML = list => {
    const opt = (value, label, current) =>
      `<option value="${esc(value)}"${value === current ? " selected" : ""}>${esc(label)}</option>`;
    const field = (label, control, help) => `<label class="ed-field"><span>${esc(label)}</span>${control}${
      help ? `<small>${esc(help)}</small>` : ""}</label>`;
    const input = (name, value, extra) => `<input class="form-control form-control-sm" data-stfield="${name}"
      value="${esc(value === undefined || value === null ? "" : value)}"${extra || ""}>`;
    const area = (name, value, rows) => `<textarea class="form-control form-control-sm mono" data-stfield="${name}"
      rows="${rows}" spellcheck="false">${esc(value === undefined || value === null ? "" : value)}</textarea>`;
    const takers = nodes().filter(n => stepKind(n));
    /* a value of type node is a device too: the step lands on the one drawn for the student */
    const vars = labVars() || {};
    const nodeVars = withVars ? Object.keys(vars).filter(k => isObject(vars[k]) && vars[k].type === "node")
      .map(k => "{{var." + k + "}}") : [];
    const items = list.map((step, i) => {
      const node = nodeFor(step.node);
      const kind = stepKind(node) || (step.config !== undefined ? "config" : "run");
      const known = takers.some(n => n.name === step.node) || nodeVars.includes(step.node);
      const nodeOpts = (step.node && !known ? opt(step.node, step.node, step.node) : "")
        + takers.map(n => opt(n.name, n.name, step.node)).join("")
        + nodeVars.map(v => opt(v, str("ed_vars_nodeoption", v), step.node)).join("");
      const shellOpts = opt("", str("ed_setup_shell_auto"), step.shell || "")
        + ["sh", "routeros"].map(x => opt(x, x, step.shell)).join("");
      const timeout = field(str("ed_setup_timeout"), input("timeout", step.timeout, ` inputmode="numeric" placeholder="${
        LIMITS.timeoutDefault}"`), str("ed_setup_timeout_help"));
      /* an IOL node: startup-config lines or commands in its console (with `setup-iol-console`, or a step that has them) */
      const consoleMode = kind === "config" && step.console !== undefined;
      const modes = kind === "config" && node && node.kind === "iou" && (o.console || consoleMode)
        ? field(str("ed_setup_mode"), `<select class="form-select form-select-sm" data-stfield="stmode">${
          opt("config", str("ed_setup_mode_config"), consoleMode ? "console" : "config")}${
          opt("console", str("ed_setup_mode_console"), consoleMode ? "console" : "config")}</select>`) : "";
      const code = kind === "run"
        ? field(str("ed_setup_run"), area("run", step.run, 5), str("ed_setup_run_help"))
          + field(str("ed_setup_shell"), `<select class="form-select form-select-sm" data-stfield="shell">${shellOpts}</select>`)
          + timeout
        : consoleMode
          ? modes + field(str("ed_setup_console"), area("console", step.console, 5), str("ed_setup_console_help"))
            + timeout
          : modes + field(str("ed_setup_config"), area("config", step.config, 5),
            str(node && node.kind === "vpcs" ? "ed_setup_config_help_vpcs" : "ed_setup_config_help_iou"));
      return `<fieldset class="ed-script ed-setup-step" data-step="${i}">
        <legend>${esc(step.title || step.id || str("ed_setup_untitled"))}</legend>
        ${field(str("ed_setup_node"), `<select class="form-select form-select-sm" data-stfield="node">${
          step.node ? "" : opt("", "—", "")}${nodeOpts}</select>`)}
        ${field(str("ed_setup_title"), input("title", step.title, ` maxlength="${LIMITS.title}"`))}
        ${field(str("ed_setup_id"), input("id", step.id, ' maxlength="32"'), str("ed_setup_id_help"))}
        ${code}
        <div class="ed-setup-move">
          <button type="button" class="btn btn-sm btn-outline-secondary" data-act="stepup" data-step="${i}"${
            i ? "" : " disabled"}>${esc(str("ed_setup_up"))}</button>
          <button type="button" class="btn btn-sm btn-outline-secondary" data-act="stepdown" data-step="${i}"${
            i < list.length - 1 ? "" : " disabled"}>${esc(str("ed_setup_down"))}</button>
          <button type="button" class="btn btn-sm btn-outline-danger" data-act="delstep" data-step="${i}">${
            esc(str("ed_setup_delete"))}</button>
        </div>
      </fieldset>`;
    }).join("");
    return `<details class="ed-setup-fold" data-setup-fold="manual"${open.manual ? " open" : ""}>
      <summary data-act="setupfold" data-fold-name="manual">${esc(str("ed_setup_manual"))}</summary>
      ${items}
      <button type="button" class="btn btn-sm btn-outline-primary" data-act="addstep">${esc(str("ed_setup_add"))}</button>
    </details>`;
  };
  /* the values of the student: a line for each, their problems, and the JSON of all of them */
  const varsHTML = () => {
    const vars = labVars();
    if (!withVars && !vars) {
      return "";
    }
    const problems = varsProblems(vars, nodes(), str).concat(managerVarProblems());
    const lines = vars ? Object.keys(vars).map(k => `<li><code>{{var.${esc(k)}}}</code> — ${esc(varText(vars[k], str))}</li>`)
      .join("") : "";
    return `<div class="ed-setup-vars" data-region="setupvars">
      <h4>${esc(str("ed_vars"))}</h4>
      <p class="muted">${esc(str(withVars ? "ed_vars_help" : "ed_vars_kept"))}</p>
      ${lines ? `<ul class="ed-setup-varlist">${lines}</ul>` : `<p class="muted">${esc(str("ed_vars_none"))}</p>`}
      ${problems.length ? `<ul class="ed-ans-problems" role="alert">${problems.map(x => `<li>${esc(x)}</li>`).join("")}</ul>`
        : ""}
      <details class="ed-setup-fold" data-setup-fold="vars"${open.vars ? " open" : ""}>
        <summary data-act="setupfold" data-fold-name="vars">${esc(str("ed_vars_json"))}</summary>
        <label class="ed-field"><textarea class="form-control form-control-sm mono" data-setupvars rows="6"
          spellcheck="false" placeholder="{}"${withVars ? "" : " readonly"}>${esc(vars ? JSON.stringify(vars, null, 2)
          : "")}</textarea><small>${esc(str("ed_vars_json_help"))}</small></label>
      </details>
    </div>`;
  };
  const html = () => {
    const list = steps();
    if (!editable && !list.length && !labVars()) {
      return "";
    }
    const own = problemsOf(list, nodes(), str, opts());
    const theirs = managerProblems();
    const cards = list.map((step, i) => card(step, i, own.steps[i].concat(theirs.get(i) || []), "data-setup-step",
      labVars())).join("");
    const general = own.general.length ? `<ul class="ed-ans-problems" role="alert">${
      own.general.map(x => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
    return `<section class="ed-setup" data-region="setup">
      <h3>${esc(str("ed_setup"))}</h3>
      <p class="muted">${esc(str(editable ? "ed_setup_help" : "ed_setup_kept"))}</p>
      ${editable && o.prompt ? `<div class="ed-prompt-open ed-setup-main">
        <button type="button" class="btn btn-sm btn-primary" data-act="setupprompt">${esc(str("ed_setup_prompt"))}</button>
        <button type="button" class="btn btn-sm btn-outline-secondary" data-act="setupanswer">${
          esc(str("ed_setup_prompt_paste"))}</button></div>` : ""}
      ${general}
      ${varsHTML()}
      <div class="ed-setup-steps">${cards || `<p class="muted">${esc(str("ed_setup_none"))}</p>`}</div>
      ${editable ? manualHTML(list) : ""}
      <details class="ed-setup-fold" data-setup-fold="json"${open.json ? " open" : ""}>
        <summary data-act="setupfold" data-fold-name="json">${esc(str("ed_setup_json"))}</summary>
        <label class="ed-field"><textarea class="form-control form-control-sm mono" data-setupjson rows="8"
          spellcheck="false" placeholder="[]"${editable ? "" : " readonly"}>${esc(list.length ? JSON.stringify(list, null, 2)
          : "")}</textarea><small>${esc(str("ed_setup_json_help"))}</small></label>
      </details>
      <p class="ed-error" data-region="setupfielderror" role="alert" hidden></p>
    </section>`;
  };

  /* ---------- changes ---------- */
  /* a field the block refuses says why under the block itself (the checks block below has its own place) */
  const fieldError = message => {
    const p = o.root && o.root.querySelector('[data-region="setupfielderror"]');
    if (p) {
      p.textContent = message;
      p.hidden = !message;
    } else if (o.fieldError) {
      o.fieldError(message);
    }
  };
  const jsonChange = t => {
    const raw = t.value.trim();
    let list = [];
    if (raw !== "") {
      try {
        const value = JSON.parse(raw);
        list = Array.isArray(value) ? value : isObject(value) && Array.isArray(value.setup) ? value.setup : null;
      } catch (err) {
        list = null;
      }
      if (!list || !list.every(isObject)) {
        fieldError(str("ed_setup_jsoninvalid"));
        return;
      }
    }
    if (JSON.stringify(list) !== JSON.stringify(steps())) {
      o.set(list);
    }
  };
  /* the JSON of the values: an object of objects, empty for none */
  const varsChange = t => {
    const raw = t.value.trim();
    let vars = null;
    if (raw !== "") {
      try {
        vars = JSON.parse(raw);
      } catch (err) {
        vars = undefined;
      }
      if (!isObject(vars) || !Object.values(vars).every(isObject)) {
        fieldError(str("ed_vars_jsoninvalid"));
        return;
      }
    }
    const next = vars && Object.keys(vars).length ? vars : null;
    if (JSON.stringify(next) !== JSON.stringify(labVars())) {
      o.setVars(next);
    }
  };
  /* one field of a step; an empty value leaves the field out, a device of another kind moves the code to its field */
  const stepChange = t => {
    const box = t.closest("[data-step]");
    const list = steps();
    const i = box ? +box.dataset.step : -1;
    if (!list[i]) {
      return;
    }
    const f = t.dataset.stfield, raw = t.value;
    const next = clone(list[i]);
    if (f === "timeout") {
      const text = raw.trim(), v = Number(text);
      if (text !== "" && !(Number.isInteger(v) && v >= 1 && v <= LIMITS.timeout)) {
        fieldError(str("ed_setup_timeoutinvalid", LIMITS.timeout));
        return;
      }
      if (text === "") {
        delete next.timeout;
      } else {
        next.timeout = v;
      }
    } else if (f === "run" || f === "config" || f === "console") {
      if (raw.trim() === "") {
        delete next[f];
      } else {
        next[f] = raw.replace(/\r\n?/g, "\n");
      }
    } else if (f === "stmode") {
      /* the lines move to the other field; a console step keeps its time limit, a config step has none */
      const from = raw === "console" ? "config" : "console";
      const text = typeof next[from] === "string" && next[from].trim() ? next[from] : "!";
      delete next[from];
      next[raw === "console" ? "console" : "config"] = text;
      if (raw !== "console") {
        delete next.timeout;
      }
    } else if (f === "node") {
      next.node = raw;
      const target = nodeFor(raw);
      const kind = stepKind(target);
      if (next.console !== undefined && !(kind === "config" && target.kind === "iou")) {
        /* commands of an IOL console on another kind of device: they become its code */
        if (kind === "run" && next.run === undefined) {
          next.run = next.console;
        } else if (kind === "config" && next.config === undefined) {
          next.config = next.console;
        }
        delete next.console;
      }
      if (kind === "config" && next.config === undefined && next.console === undefined) {
        if (next.run !== undefined) {
          next.config = next.run;
        }
        RUN_ONLY.forEach(k => delete next[k]);
      } else if (kind === "config" && next.console !== undefined) {
        ["run", "shell"].forEach(k => delete next[k]);
      } else if (kind === "run" && next.run === undefined && next.config !== undefined) {
        next.run = next.config;
        delete next.config;
      }
      if (kind === "run" && next.shell !== undefined && next.shell !== familyShell(target)) {
        delete next.shell; // the shell of the new device
      }
    } else if (raw.trim() === "") {
      delete next[f];
    } else {
      next[f] = raw.trim();
    }
    if (JSON.stringify(next) === JSON.stringify(list[i])) {
      return;
    }
    const all = list.slice();
    all[i] = next;
    o.set(all);
  };
  const addStep = () => {
    const list = steps();
    const taken = new Set(list.map(x => x.id));
    let k = list.length + 1;
    while (taken.has("step" + k)) {
      k++;
    }
    const node = nodes().find(n => stepKind(n));
    const step = {id: "step" + k, title: str("ed_setup_newtitle", k)};
    if (node) {
      step.node = node.name;
      step[stepKind(node)] = stepKind(node) === "run" ? "true" : "!";
    }
    open.manual = true;
    o.set(list.concat([step]));
  };
  const moveStep = (i, by) => {
    const list = steps().slice();
    const j = i + by;
    if (!list[i] || !list[j]) {
      return;
    }
    [list[i], list[j]] = [list[j], list[i]];
    o.set(list);
  };

  return {
    html,
    change: t => {
      if (t.dataset.setupjson !== undefined && editable) {
        jsonChange(t);
        return true;
      }
      if (t.dataset.setupvars !== undefined && withVars) {
        varsChange(t);
        return true;
      }
      if (t.dataset.stfield !== undefined && editable) {
        stepChange(t);
        return true;
      }
      return false;
    },
    action: (name, el) => {
      if ((name === "setupprompt" || name === "setupanswer") && editable && o.prompt) {
        openPrompt(name === "setupanswer" ? "answer" : "prompt");
      } else if (name === "setupfold") {
        open[el.dataset.foldName] = !open[el.dataset.foldName];
      } else if (name === "addstep" && editable) {
        addStep();
      } else if (name === "delstep" && editable) {
        o.set(steps().filter((x, i) => i !== +el.dataset.step));
      } else if ((name === "stepup" || name === "stepdown") && editable) {
        moveStep(+el.dataset.step, name === "stepup" ? -1 : 1);
      } else {
        return false;
      }
      return true;
    },
    fix,
    /**
     * The name of a place of a problem of the lab manager in the setup: the title (or id) of the step and the field.
     *
     * @param {string} path path of the problem
     * @return {string|null} null when it is not a path in the setup
     */
    where: path => {
      if (path === "setup") {
        return str("ed_setup");
      }
      const v = VARS_PATH_RE.exec(path || "");
      if (v) {
        return str("ed_vars_where", v[1] || "");
      }
      const m = PATH_RE.exec(path || "");
      if (!m) {
        return null;
      }
      const step = steps()[+m[1]] || {};
      return str("ed_setup_where", (step.title || step.id || "#" + (+m[1] + 1)) + (m[2] ? " · " + m[2] : ""));
    },
  };
};
