'use strict';
/**
 * Builds the harness: compiles amd/src to AMD (a stand-in for `grunt amd`, without minifying), renders the real
 * Mustache template with the demo data and the language strings, and copies styles.css and RequireJS.
 *
 * With --amd-build[ --only=a,b] it also writes minified modules with source maps to plugin/amd/build (see README.md).
 */
const fs = require('fs');
const path = require('path');
const babel = require('@babel/core');
const Mustache = require('mustache');

const plugin = path.resolve(__dirname, '../../plugin');
const src = path.join(plugin, 'amd/src');
// The prompt for a neural network as editor.php gives it (classes/local/checks_prompt.php): without the leading comments.
const checksPrompt = lang => fs.readFileSync(path.join(plugin, `prompts/checks.${lang}.md`), 'utf8')
    .replace(/^(?:<!--[\s\S]*?-->\s*)+/, '').trim();
// The prompt of the setup block (classes/local/setup_prompt.php): the same reading.
const setupPrompt = lang => fs.readFileSync(path.join(plugin, `prompts/setup.${lang}.md`), 'utf8')
    .replace(/^(?:<!--[\s\S]*?-->\s*)+/, '').trim();
const dist = path.join(__dirname, 'dist');
const THIRD_PARTY = new Set(['xterm', 'xterm-addon-fit']);

/**
 * Compiles an ES module of the plugin to an AMD module with its id.
 *
 * @param {string} name module name without the component
 * @param {string} code source
 * @returns {{code: string, map: object}}
 */
function compile(name, code) {
    return babel.transformSync(code, {
        babelrc: false,
        configFile: false,
        sourceType: 'module',
        filename: name + '.js',
        sourceMaps: true,
        comments: false,
        plugins: [require('@babel/plugin-transform-dynamic-import'), [require('@babel/plugin-transform-modules-amd'), {}]],
        moduleIds: true,
        moduleId: 'mod_gns3lab/' + name,
    });
}

/**
 * Reads the strings of a language file of the plugin.
 *
 * @param {string} lang en or ru
 * @returns {object} key → text
 */
function strings(lang) {
    const text = fs.readFileSync(path.join(plugin, 'lang', lang, 'gns3lab.php'), 'utf8');
    const out = {};
    for (const m of text.matchAll(/^\$string\['([^']+)'\] = '((?:[^'\\]|\\.)*)';$/gm)) {
        out[m[1]] = m[2].replace(/\\(['\\])/g, '$1');
    }
    // the few core strings the templates take from Moodle itself ({{#str}}back{{/str}})
    return Object.assign({back: lang === 'ru' ? 'Назад' : 'Back'}, out);
}

fs.rmSync(dist, {recursive: true, force: true});
fs.mkdirSync(path.join(dist, 'amd'), {recursive: true});
const str = (lang, key) => strings(lang)[key];

const modules = fs.readdirSync(src).filter(f => f.endsWith('.js')).map(f => f.slice(0, -3));
for (const name of modules) {
    const code = fs.readFileSync(path.join(src, name + '.js'), 'utf8');
    if (THIRD_PARTY.has(name)) {
        fs.writeFileSync(path.join(dist, 'amd', name + '.js'), code);
        continue;
    }
    fs.writeFileSync(path.join(dist, 'amd', name + '.js'), compile(name, code).code);
}

fs.cpSync(path.join(__dirname, 'stubs'), path.join(dist, 'stubs'), {recursive: true});
fs.writeFileSync(path.join(dist, 'styles.css'), fs.readFileSync(path.join(plugin, 'styles.css'), 'utf8')
    .replace(/\[\[font:mod_gns3lab\|([^\]]+)\]\]/g, 'fonts/$1'));
fs.cpSync(path.join(plugin, 'fonts'), path.join(dist, 'fonts'), {recursive: true});
fs.copyFileSync(require.resolve('requirejs/require.js'), path.join(dist, 'require.js'));
for (const lang of ['en', 'ru']) {
    fs.writeFileSync(path.join(dist, `strings.${lang}.json`), JSON.stringify(strings(lang)));
}

// The demo data is what the activity page gets when the lab manager is not set up (classes/local/demo.php).
// ospf-multi-area is the default lab; the other labs of plugin/demo open as index.<lang>.<lab>.html.
const read = f => JSON.parse(fs.readFileSync(path.join(plugin, 'demo', f), 'utf8'));
const demoOf = (lab, labname) => ({
    topology: read(`${lab}.gns3`),
    live: read(`${lab}.live.json`),
    facts: {ok: read(`${lab}.facts.json`), broken: read(`${lab}.facts-broken.json`)},
    source: 'demo',
    labname,
    // An observer (?observer) follows the student's consoles from the fake gateway (/gw/console/activity, server.js).
    consoleactivity: true,
});
const EXTRA_LABS = {'linux-switch-vlan': {ru: 'Лаба 5 · Linux-коммутатор', en: 'Lab 5 · Linux switch'}};
const data = demoOf('ospf-multi-area', 'Lab 4');
fs.writeFileSync(path.join(dist, 'demo.json'), JSON.stringify(data));
for (const lab of Object.keys(EXTRA_LABS)) {
    fs.writeFileSync(path.join(dist, `demo.${lab}.json`), JSON.stringify(demoOf(lab, 'Lab 5')));
}

/**
 * Renders the real template of the lab page.
 *
 * @param {string} lang language
 * @param {object} extra overrides of the template context
 * @returns {string} HTML
 */
function page(lang, extra = {}) {
    const str = strings(lang);
    const tpl = fs.readFileSync(path.join(plugin, 'templates/viewer.mustache'), 'utf8');
    const icons = fs.readFileSync(path.join(plugin, 'templates/icons.mustache'), 'utf8');
    const view = {
        uniqid: 'u1',
        labname: lang === 'ru' ? 'Лаба 4 · OSPF multi-area' : 'Lab 4 · OSPF multi-area',
        assignmenthtml: lang === 'ru'
            ? '<p>Проверьте связность узлов топологии.</p><ol><li>Исследуйте порты.</li><li>Проверьте VLAN и адреса.</li></ol>'
                + '<p>Справка: <a class="autolink" title="OSPF" href="#glossary-ospf">OSPF</a>.</p>'
            : '<p>Check connectivity between topology nodes.</p><ol><li>Explore the ports.</li><li>Check VLANs and addresses.</li></ol>'
                + '<p>Reference: <a class="autolink" title="OSPF" href="#glossary-ospf">OSPF</a>.</p>',
        backurl: '#back',
        isdemo: true,
        previewerror: false,
        cancontrol: true,
        cmid: 1,
        datajson: JSON.stringify(data),
        str: () => (text, render) => {
            const key = render(text).split(',')[0].trim();
            if (!(key in str)) {
                throw new Error('Missing string ' + key);
            }
            return str[key];
        },
        js: () => () => '',
        ...extra,
    };
    return Mustache.render(tpl, view, {'mod_gns3lab/icons': icons, 'mod_gns3lab/canvas_icons': fs.readFileSync(path.join(plugin, 'templates/canvas_icons.mustache'), 'utf8'), ...THEME_PARTIAL});
}
// The light / dark switch of the bar (its own {{#js}} block in Moodle; here the shell starts it before the page).
const THEME_PARTIAL = {'mod_gns3lab/theme_toggle': fs.readFileSync(path.join(plugin, 'templates/theme_toggle.mustache'), 'utf8')};
const THEME_INIT = "require(['mod_gns3lab/theme'], function(theme) { theme.init('u1'); });";
const LAB_INIT = "require(['mod_gns3lab/lab'], function(lab) { lab.init('u1', 1, q.has('observer') ? 7 : 0); });";
const EDITOR_INIT = "require(['mod_gns3lab/editor'], function(editor) { editor.init('u1'); });";
const shell = (lang, lab, body, mode = 'live', start = '', init = LAB_INIT) => fs.readFileSync(path.join(__dirname, 'index.template.html'), 'utf8')
    .replaceAll('{{lang}}', lang).replaceAll('{{lab}}', lab).replaceAll('{{mode}}', mode).replaceAll('{{start}}', start)
    .replace('{{init}}', () => THEME_INIT + init).replace('{{body}}', () => body);
// The modes of the scheme (docs/lab-constructor/README.md §2): index.<lang>.seen.html, .fog.html, .fog-start.html
// where the fog starts from PC1 (the activity setting `fogstart`), and .wan.html (only external addresses, §2.3).
const MODES = {seen: {mode: 'seen', start: []}, fog: {mode: 'fog', start: []}, 'fog-start': {mode: 'fog', start: ['PC1']},
    wan: {mode: 'wan', start: []}};
for (const lang of ['en', 'ru']) {
    fs.writeFileSync(path.join(dist, `index.${lang}.html`), shell(lang, '', page(lang)));
    for (const [lab, names] of Object.entries(EXTRA_LABS)) {
        const body = page(lang, {labname: names[lang], datajson: JSON.stringify(demoOf(lab, 'Lab 5'))});
        fs.writeFileSync(path.join(dist, `index.${lang}.${lab}.html`), shell(lang, lab, body));
    }
}
for (const lang of ['en', 'ru']) {
    for (const [name, m] of Object.entries(MODES)) {
        const body = page(lang, {
            datajson: JSON.stringify({...data, factsview: m.mode, fogstart: m.start}),
            modetag: str(lang, `ui_mode_${m.mode}_tag`),
            modehelp: str(lang, `ui_mode_${m.mode}_help`),
        });
        fs.writeFileSync(path.join(dist, `index.${lang}.${name}.html`), shell(lang, '', body, m.mode, m.start.join(',')));
    }
}

// Auto-checks (docs/autochecks.md): index.<lang>.checks.html is an activity with them switched on; the stub answers
// mod_gns3lab_get_checks, _start_check and _get_check_run (?checksreport=counts|after, ?checksmax=N).
for (const lang of ['en', 'ru']) {
    const body = page(lang, {datajson: JSON.stringify({...data, checks: true})});
    fs.writeFileSync(path.join(dist, `index.${lang}.checks.html`), shell(lang, '', body));
}

// The seat (classes/local/seat.php, docs/seat.md): the activity lets one browser page drive the lab, index.<lang>.seat.html;
// ?seat=othertab or ?seat=otherlogin opens it with the seat held by somebody else.
for (const lang of ['en', 'ru']) {
    const body = page(lang, {datajson: JSON.stringify({...data, seatmode: 'tab'})});
    fs.writeFileSync(path.join(dist, `index.${lang}.seat.html`), shell(lang, '', body));
}

// No pasting into the consoles of some nodes (`nopaste` of a node of a library lab): index.<lang>.nopaste.html marks SW1
// and the node with a graphical console, the others take the clipboard. SW1 is also drawn with the icon of a router
// (`icon` of a node, chosen in the lab editor).
for (const lang of ['en', 'ru']) {
    const doc = data.topology;
    const topology = {...doc, topology: {...doc.topology, nodes: doc.topology.nodes.map(n =>
        (n.name === 'SW1' || n.console_type === 'vnc' ? {...n, nopaste: true, ...(n.name === 'SW1' ? {icon: 'router'} : {})}
            : n))}};
    const body = page(lang, {datajson: JSON.stringify({...data, topology})});
    fs.writeFileSync(path.join(dist, `index.${lang}.nopaste.html`), shell(lang, '', body));
}

// A lab worked over SSH: index.<lang>.ssh.html closes the console of R1 to the student (`noconsole` of a node of a library
// lab, lab_definition::NOCONSOLE); open it with ?closed=R1 so that the stub refuses its ticket as the server does, and with
// ?lines=R2:2 for additional console lines of the workstation (manager CONTRACTS §6.4). check_lines.js drives it.
for (const lang of ['en', 'ru']) {
    const doc = data.topology;
    const topology = {...doc, topology: {...doc.topology, nodes: doc.topology.nodes.map(n =>
        (n.name === 'R1' ? {...n, noconsole: true} : n))}};
    const body = page(lang, {datajson: JSON.stringify({...data, topology})});
    fs.writeFileSync(path.join(dist, `index.${lang}.ssh.html`), shell(lang, '', body));
}

// The card of the image (manager CONTRACTS §2.6, lab_definition::to_topology): index.<lang>.card.html gives R1 the default
// account of MikroTik with a note and a word about RouterOS in two languages, SRV1 an account and one text for every
// language; the other nodes have no card. check_imagecard.js drives it.
const CARDS = {
    R1: {credentials: [{username: 'admin', password: '', note: {ru: 'при первом входе попросит задать новый пароль',
        en: 'asks for a new password at the first login'}}],
    about: {ru: 'RouterOS — операционная система маршрутизаторов MikroTik (Рига, с 1996 года).\nCHR — её версия для виртуальных машин.',
        en: 'RouterOS is the router operating system of MikroTik (Riga, since 1996).\nCHR is its version for virtual machines.'}},
    SRV1: {credentials: [{username: 'root', password: 'gns3'}, {username: 'student', password: '<student>'}],
        about: 'Debian is one of the oldest Linux distributions, announced on 16 August 1993.'},
};
for (const lang of ['en', 'ru']) {
    const doc = data.topology;
    const topology = {...doc, topology: {...doc.topology, nodes: doc.topology.nodes.map(n => ({...n, ...(CARDS[n.name] || {})}))}};
    const body = page(lang, {datajson: JSON.stringify({...data, topology})});
    fs.writeFileSync(path.join(dist, `index.${lang}.card.html`), shell(lang, '', body));
}

// Texts and boxes a teacher put on a library lab (lab_definition::drawings, the same SVG): index.<lang>.notes.html; open it
// with ?livenodrawings so that the live project has none of its own, as a lab from Moodle (check_annotations.js).
const NOTE_DRAWINGS = [
    {drawing_id: 'note-0', x: -260, y: -260, z: 0, rotation: 0, svg: '<svg xmlns="http://www.w3.org/2000/svg" width="300" '
        + 'height="200"><rect x="0" y="0" width="300" height="200" rx="8" fill="#388e3c" fill-opacity="0.12" stroke="#388e3c" '
        + 'stroke-width="2"/><text x="8" y="26" font-size="18" font-weight="bold" fill="#388e3c">Office &lt;Moscow&gt;</text></svg>'},
    {drawing_id: 'note-1', x: 120, y: -300, z: 1, rotation: 0, svg: '<svg xmlns="http://www.w3.org/2000/svg" width="120" '
        + 'height="35"><text x="0" y="14" font-size="14" font-style="italic" fill="#d32f2f">Area 0</text><text x="0" y="31.5" '
        + 'font-size="14">backbone</text></svg>'},
];
for (const lang of ['en', 'ru']) {
    const doc = data.topology;
    const topology = {...doc, topology: {...doc.topology, drawings: NOTE_DRAWINGS}};
    const body = page(lang, {datajson: JSON.stringify({...data, topology})});
    fs.writeFileSync(path.join(dist, `index.${lang}.notes.html`), shell(lang, '', body));
}

// The lab editor of the library (classes/local/lab_definition.php, editor.php): a catalog of the lab manager with the
// lab constructor, a lab of a switch, two Debian, a VPCS and a router, no segments yet. editor.<lang>.html is a manager
// with the lab constructor; editor.<lang>.plain.html is one without it (a lab/1 manager); editor.<lang>.segments.html
// opens a lab that already has a segment; editor.<lang>.norouter.html is one without a router; editor.<lang>.iol.html is
// a lab of Cisco IOL switches and a router, which the lab manager sets up itself (lab constructor README §15).
const image = (id, title, kind, category, extra = {}) => ({
    id, title, kind, category, symbol: ':/symbols/x.svg', console_type: 'telnet', ram_mb: null, cpus: null,
    adapters: {default: 1, min: 1, max: 8}, port_name: kind === 'iou' ? 'Ethernet{adapter}/{port}' : 'Ethernet{adapter}',
    ports_per_adapter: kind === 'iou' ? 4 : 1, preconfig: false, ...extra,
});
const EDITOR_IMAGES = [
    image('lab-uplink', 'ISP', 'qemu', 'router', {uplink_port: 0, console_type: 'none', capture: false,
        adapters: {default: 3, min: 3, max: 16}}),
    image('debian12', 'Debian 12', 'qemu', 'host', {preconfig: true, random_ifnames: true,
        os: {family: 'linux', name: 'Debian 12 (bookworm)'},
        extra_disks: {max: 3, size_gb: {default: 1, min: 1, max: 20}}, extra_consoles: {max: 3}}),
    image('vpcs', 'VPCS', 'vpcs', 'host', {preconfig: true, adapters: null, port_name: 'Ethernet0'}),
    image('linux-switch', 'Linux Switch', 'qemu', 'switch', {adapters: {default: 8, min: 1, max: 16}, console_type: 'none'}),
    image('cisco-iou-l3', 'Cisco IOU L3', 'iou', 'router', {adapters: {default: 2, min: 1, max: 4}}),
    image('cisco-iou-l2', 'Cisco IOU L2', 'iou', 'switch', {adapters: {default: 1, min: 1, max: 4}}),
];
const end = (node, adapter, port = 0) => ({node, adapter, port});
const EDITOR_LAB = {
    format: 'gns3lab.lab/1',
    nodes: [
        {name: 'SW1', image: 'linux-switch', x: 0, y: 0, adapters: 8},
        {name: 'PC1', image: 'debian12', x: -200, y: 160, adapters: 1},
        {name: 'PC2', image: 'debian12', x: 0, y: 160, adapters: 2},
        {name: 'PC3', image: 'vpcs', x: 200, y: 160},
        {name: 'R1', image: 'cisco-iou-l3', x: 0, y: -160, adapters: 2},
    ],
    links: [
        {a: end('SW1', 0), b: end('PC1', 0)}, {a: end('SW1', 1), b: end('PC2', 0)}, {a: end('SW1', 2), b: end('PC3', 0)},
        {a: end('SW1', 3), b: end('R1', 0, 0)},
    ],
};
const EDITOR_SEGMENTED = {
    ...EDITOR_LAB, format: 'gns3lab.lab/2',
    segments: [{name: 'LAN1', subnet: {fixed: '192.168.10.0/24'}, vlan: {fixed: 10}, gateway: end('R1', 0, 0),
        members: [end('PC1', 0), {...end('PC3', 0), host: 20}]}],
};
// A lab without a router: the Gateway field of the segment has nothing to offer and says why.
const EDITOR_NOROUTER = {
    format: 'gns3lab.lab/2',
    nodes: EDITOR_LAB.nodes.filter(n => n.name !== 'R1'),
    links: EDITOR_LAB.links.filter(l => l.b.node !== 'R1'),
    segments: [{name: 'LAN1', subnet: {fixed: '192.168.10.0/24'}, members: [end('PC1', 0)]}],
};
// SW1 - SW2, PC1 on SW1, PC2 and the router on SW2, SW3 is a spur behind SW2 that nobody is cabled to.
const EDITOR_IOL = {
    format: 'gns3lab.lab/2',
    nodes: [
        {name: 'SW1', image: 'cisco-iou-l2', x: -100, y: 0}, {name: 'SW2', image: 'cisco-iou-l2', x: 100, y: 0},
        {name: 'SW3', image: 'cisco-iou-l2', x: 100, y: 120},
        {name: 'PC1', image: 'debian12', x: -200, y: 160, adapters: 1}, {name: 'PC2', image: 'vpcs', x: 0, y: 160},
        {name: 'R1', image: 'cisco-iou-l3', x: 100, y: -160, adapters: 2},
    ],
    links: [
        {a: end('PC1', 0), b: end('SW1', 0, 0)}, {a: end('SW1', 0, 3), b: end('SW2', 0, 3)},
        {a: end('PC2', 0), b: end('SW2', 0, 0)}, {a: end('R1', 0, 0), b: end('SW2', 0, 2)},
        {a: end('SW2', 0, 1), b: end('SW3', 0, 0)},
    ],
    segments: [{name: 'USERS', subnet: {fixed: '192.168.10.0/24'}, vlan: {fixed: 10}, gateway: end('R1', 0, 0),
        members: [end('PC1', 0), end('PC2', 0)]}],
};
/**
 * Renders the real template of the lab editor with the strings editor.php sends.
 *
 * @param {string} lang language
 * @param {object} def definition the editor opens
 * @param {boolean} constructor the manager has the lab constructor
 * @returns {string} HTML
 */
function editorPage(lang, def, constructor, extra = {}) {
    const all = strings(lang);
    const texts = {};
    for (const [key, text] of Object.entries(all)) {
        if (key.startsWith('ed_problem_') && key !== 'ed_problem') {
            texts['problem_' + key.slice(11)] = text;
        } else if (key.startsWith('ed_warning_')) {
            texts['warning_' + key.slice(11)] = text;
        } else if (key.startsWith('ed_') || key.startsWith('authoring') || key.startsWith('chk_class_') || key === 'stoplab') {
            texts[key] = text;
        }
    }
    const data = {labid: 1, definition: def, version: 1, status: 'draft', images: EDITOR_IMAGES,
        limits: {max_nodes: 30}, canpublish: true, labconstructor: constructor, catalogerror: '', strings: texts, ...extra};
    const view = {
        uniqid: 'u1', labname: 'Lab', libraryurl: '#library', canpublish: true, labconstructor: constructor,
        datajson: JSON.stringify(data),
        str: () => (text, render) => {
            const key = render(text).split(',')[0].trim();
            if (!(key in all)) {
                throw new Error('Missing string ' + key);
            }
            return all[key];
        },
        js: () => () => '',
    };
    const icons = fs.readFileSync(path.join(plugin, 'templates/icons.mustache'), 'utf8');
    return Mustache.render(fs.readFileSync(path.join(plugin, 'templates/editor.mustache'), 'utf8'), view, {'mod_gns3lab/icons': icons, ...THEME_PARTIAL});
}
// The checks block of the activity form (mod_form.php checksdef_elements, docs/autochecks.md §12): a bare form with the
// lab choice of Moodle, the hidden field and the block as the form draws it. checksform.<lang>.html is an activity on
// version 11 that uses the checks of its lab; checksform.<lang>.own.html has checks of its own.
const checksformPage = (lang, doc) => {
    const all = strings(lang);
    const texts = {};
    for (const [key, text] of Object.entries(all)) {
        if (key.startsWith('ed_problem_') && key !== 'ed_problem') {
            texts['problem_' + key.slice(11)] = text;
        } else if (key.startsWith('ed_script') || key.startsWith('checksdef_') || key.startsWith('ed_network')
                || key.startsWith('ed_checks') || key.startsWith('chk_class_')) {
            texts[key] = text;
        }
    }
    // The devices as checks_lab::context gives them: the system, the ports and the external port for the prompt.
    const lab11 = {found: true, catalog: false, nodes: [
        {name: 'PC1', image: 'Debian 12', kind: 'qemu', category: 'host', scripts: true,
            os: {family: 'linux', name: 'Debian 12 (bookworm)'}, guest: '', uplink: null, randomifnames: true,
            ports: [{adapter: 0, port: 0, name: 'Ethernet0'}, {adapter: 1, port: 0, name: 'Ethernet1'}]},
        {name: 'PC2', image: 'VPCS', kind: 'vpcs', category: 'host', scripts: false, os: {family: '', name: ''}, guest: '',
            uplink: null, randomifnames: false, ports: [{adapter: 0, port: 0, name: 'Ethernet0'}]}],
    links: [{a: {node: 'PC1', adapter: 0, port: 0}, b: {node: 'PC2', adapter: 0, port: 0}}], segments: '[]', labchecks: JSON.stringify({format: 'gns3lab.checks/1',
        network: 'off', scripts: [{id: 'ssh', title: 'SSH', node: 'PC1', run: 'systemctl is-active ssh'}]}),
    // The setup steps of the version, without their code (checks_lab::context): the checks prompt says what is given.
    setup: [{id: 'web', title: 'nginx on PC1', node: 'PC1'}]};
    const data = {courseid: 2, labversionid: 11, labref: '', lab: lab11, withscripts: true, withneeds: true,
        prompt: checksPrompt(lang), strings: texts};
    const esc = v => String(v).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
    return `<form class="mform" style="max-width:52rem;margin:1rem auto;overflow:auto;height:calc(100vh - 2rem)">
  <label>Lab <select name="labversionid"><option value="0">Lab manager</option><option value="11" selected>Lab v2</option>
    <option value="12">Lab v3</option></select></label>
  <label>lab_ref <input name="labref" value=""></label>
  <input type="hidden" name="checksdef" value="${esc(doc ? JSON.stringify(doc) : '')}">
  <div id="gns3lab-checksform" class="gns3lab-checksform" data-json="${esc(JSON.stringify(data))}"></div>
</form>`;
};
const CHECKSFORM_INIT = "require(['mod_gns3lab/checksform'], function(f) { f.init('gns3lab-checksform'); });";
for (const lang of ['en', 'ru']) {
    fs.writeFileSync(path.join(dist, `checksform.${lang}.html`),
        shell(lang, '', checksformPage(lang, null), 'live', '', CHECKSFORM_INIT));
    fs.writeFileSync(path.join(dist, `checksform.${lang}.own.html`), shell(lang, '',
        checksformPage(lang, {format: 'gns3lab.checks/1', scripts: [{id: 'web', title: 'nginx', node: 'PC1', run: 'true'}]}),
        'live', '', CHECKSFORM_INIT));
    // The lab editor when the checks belong to the activities (activitychecks): a lab of an earlier version with checks.
    fs.writeFileSync(path.join(dist, `editor.${lang}.activitychecks.html`), shell(lang, '',
        editorPage(lang, {...EDITOR_LAB, checks: {format: 'gns3lab.checks/1', network: 'off'}}, true,
            {labchecks: true, labscripts: true, activitychecks: true, checksprompt: checksPrompt(lang)}), 'live', '', EDITOR_INIT));
}
for (const lang of ['en', 'ru']) {
    fs.writeFileSync(path.join(dist, `editor.${lang}.html`), shell(lang, '', editorPage(lang, EDITOR_LAB, true), 'live', '', EDITOR_INIT));
    const oldIsp = {format: 'gns3lab.lab/1', nodes: [
        {name: 'OLD_ISP', image: 'lab-uplink', x: 0, y: 0, adapters: 3},
    ], links: []};
    fs.writeFileSync(path.join(dist, `editor.${lang}.isp.html`),
        shell(lang, '', editorPage(lang, oldIsp, true), 'live', '', EDITOR_INIT));
    fs.writeFileSync(path.join(dist, `editor.${lang}.plain.html`), shell(lang, '', editorPage(lang, EDITOR_LAB, false), 'live', '', EDITOR_INIT));
    fs.writeFileSync(path.join(dist, `editor.${lang}.segments.html`),
        shell(lang, '', editorPage(lang, EDITOR_SEGMENTED, true), 'live', '', EDITOR_INIT));
    fs.writeFileSync(path.join(dist, `editor.${lang}.iol.html`),
        shell(lang, '', editorPage(lang, EDITOR_IOL, true), 'live', '', EDITOR_INIT));
    fs.writeFileSync(path.join(dist, `editor.${lang}.norouter.html`),
        shell(lang, '', editorPage(lang, EDITOR_NOROUTER, true), 'live', '', EDITOR_INIT));
    // A manager that checks labs (labchecks): the network check switch and the checks document.
    fs.writeFileSync(path.join(dist, `editor.${lang}.checks.html`),
        shell(lang, '', editorPage(lang, EDITOR_LAB, true, {labchecks: true}), 'live', '', EDITOR_INIT));
    // A manager that also runs the teacher's scripts (labscripts, `check-scripts`) and links them (`check-script-needs`).
    fs.writeFileSync(path.join(dist, `editor.${lang}.scripts.html`), shell(lang, '',
        editorPage(lang, EDITOR_LAB, true, {labchecks: true, labscripts: true, labscriptneeds: true,
            checksprompt: checksPrompt(lang)}), 'live', '', EDITOR_INIT));
}

// Authoring uses the real mock manager through the local server's Moodle stand-in.
const AUTHORING_LAB = {format: 'gns3lab.lab/1', nodes: [
    {name: 'PC1', image: 'debian12', x: -100, y: 0},
    {name: 'PC2', image: 'debian12', x: 100, y: 0},
    {name: 'SW1', image: 'linux-switch', x: 0, y: -150},
], links: []};
for (const lang of ['ru', 'en']) {
    fs.writeFileSync(path.join(dist, `editor.${lang}.authoring.html`), shell(lang, '',
        editorPage(lang, AUTHORING_LAB, false, {imagecapture: true, userid: 42, manageimages: true,
            labname: 'Authoring lab', authoringurl: `authoring.${lang}.html`}), 'live', '', EDITOR_INIT));
    fs.writeFileSync(path.join(dist, `authoring.${lang}.html`), shell(lang, '', page(lang, {
        labname: 'Authoring lab', datajson: JSON.stringify({...data, authoring: 1,
            definition: JSON.stringify(AUTHORING_LAB), seatmode: 'off', factsview: 'live'}),
    })));
}

// The setup block of the lab editor (setupform.js, docs/lab-setup.md): editor.<lang>.setup.html is a manager with
// lab-setup and a lab with a segment, an ISP and one step; editor.<lang>.setup-kept.html is a manager without lab-setup
// (the steps are read only); editor.<lang>.setup-console.html a manager with setup-iol-console (console steps of IOL); editor.<lang>.setup-authoring.html runs the lab through the mock manager, whose authoring
// page (authoring.<lang>.setup.html) offers "Prompt: fix the step" when a setup step fails.
const EDITOR_SETUP = {
    ...EDITOR_SEGMENTED,
    nodes: EDITOR_SEGMENTED.nodes.concat([{name: 'ISP1', image: 'lab-uplink', x: 200, y: -160, adapters: 3, uplink_port: 0}]),
    setup: [{id: 'web', title: 'nginx on PC1', node: 'PC1', timeout: 90, run: 'apt-get install -y nginx >/dev/null'}],
};
const EDITOR_VARS = {
    ...EDITOR_SETUP,
    vars: {pw: {type: 'password', length: 8}, keeper: {type: 'node', from: ['PC1', 'PC2']}},
    setup: [{id: 'r1', title: 'SSH on R1', node: 'R1', console: 'configure terminal\nusername u secret {{var.pw}}\nend'},
        {id: 'keep', title: 'Password in a file', node: '{{var.keeper}}', shell: 'sh',
            run: "printf '%s\\n' {{var.pw}} > /root/secret.txt"}],
};
const SETUP_AUTHORING = {format: 'gns3lab.lab/2', nodes: AUTHORING_LAB.nodes, links: [], segments: [],
    setup: [{id: 'web', title: 'nginx on PC1', node: 'PC1', run: 'apt-get install -y nginx'},
        {id: 'motd', title: 'motd on PC2', node: 'PC2', run: 'echo hi > /etc/motd'}]};
for (const lang of ['en', 'ru']) {
    const flags = {labsetup: true, setupprompt: setupPrompt(lang)};
    fs.writeFileSync(path.join(dist, `editor.${lang}.setup.html`), shell(lang, '',
        editorPage(lang, EDITOR_SETUP, true, flags), 'live', '', EDITOR_INIT));
    fs.writeFileSync(path.join(dist, `editor.${lang}.setup-kept.html`), shell(lang, '',
        editorPage(lang, EDITOR_SETUP, true), 'live', '', EDITOR_INIT));
    // A manager with setup-iol-console: a step of an IOL node may type commands into its console.
    fs.writeFileSync(path.join(dist, `editor.${lang}.setup-console.html`), shell(lang, '',
        editorPage(lang, EDITOR_SETUP, true, {...flags, labsetupconsole: true}), 'live', '', EDITOR_INIT));
    // A manager with setup-vars: the values of the student (`vars`) and a step on a value of type node.
    fs.writeFileSync(path.join(dist, `editor.${lang}.setup-vars.html`), shell(lang, '',
        editorPage(lang, EDITOR_VARS, true, {...flags, labsetupconsole: true, labsetupvars: true}), 'live', '', EDITOR_INIT));
    fs.writeFileSync(path.join(dist, `editor.${lang}.setup-authoring.html`), shell(lang, '',
        editorPage(lang, SETUP_AUTHORING, true, {...flags, imagecapture: true, userid: 42, manageimages: false,
            labname: 'Authoring lab', authoringurl: `authoring.${lang}.setup.html`}), 'live', '', EDITOR_INIT));
    fs.writeFileSync(path.join(dist, `authoring.${lang}.setup.html`), shell(lang, '', page(lang, {
        labname: 'Authoring lab', datajson: JSON.stringify({...data, authoring: 1, labsetup: true,
            definition: JSON.stringify(SETUP_AUTHORING), seatmode: 'off', factsview: 'live'}),
    })));
}

// The course page of a teacher (course.php): index.<lang>.course.html, with two groups to pick from; the stub plays five
// students in three labs (stubs/ajax.js); &lab=<cmid> opens a lab. ?laberror makes the second lab fail, ?coursefail the
// whole call, ?nogrades hides the grades.
// The lab of the address (?lab=<cmid>) is passed the way course.php does; the harness reads it in the browser.
const COURSE_INIT = "window.GNS3LAB_STUB.course = true; require(['mod_gns3lab/course'], function(course) {"
    + " course.init('u1', 2, parseInt(new URLSearchParams(location.search).get('lab'), 10) || 0); });";
for (const lang of ['en', 'ru']) {
    const str = strings(lang);
    const view = {
        uniqid: 'u1', courseid: 2, coursename: 'Networks 101', courseurl: '#course', labbase: 'lab.html',
        hasgroups: true, groups: [{id: 5, name: 'Group A'}, {id: 6, name: 'Group B'}],
        labid: 0, gradebookurl: '#gradebook', summaryurl: `index.${lang}.course.html?id=2`,
        labs: [[1, 'Lab 4 · OSPF multi-area'], [2, 'Lab 5 · Linux switch'], [3, 'Lab 6 · Warm-up']].map(([cmid, name]) => ({
            cmid, name, url: `index.${lang}.course.html?id=2&lab=${cmid}`, current: false})),
        str: () => (text, render) => {
            const key = render(text).split(',')[0].trim();
            if (!(key in str)) {
                throw new Error('Missing string ' + key);
            }
            return str[key];
        },
        js: () => () => '',
    };
    const body = Mustache.render(fs.readFileSync(path.join(plugin, 'templates/course.mustache'), 'utf8'), view, THEME_PARTIAL);
    fs.writeFileSync(path.join(dist, `index.${lang}.course.html`), shell(lang, '', body, 'live', '', COURSE_INIT));
}

// The activity page (view.php, templates/overview.mustache) with the small scheme of the reference lab: index.<lang>.overview.html.
const OVERVIEW_INIT = "require(['mod_gns3lab/preview'], function(preview) { preview.init('u1'); });";
for (const lang of ['en', 'ru']) {
    const str = strings(lang);
    const view = {
        uniqid: 'u1', openurl: `index.${lang}.html`, isdemo: true, courselabsurl: `index.${lang}.course.html`,
        previewjson: JSON.stringify({topology: data.topology, source: str.demosource}),
        str: () => (text, render) => {
            const key = render(text).split(',')[0].trim();
            if (!(key in str)) {
                throw new Error('Missing string ' + key);
            }
            return str[key];
        },
        js: () => () => '',
    };
    const body = Mustache.render(fs.readFileSync(path.join(plugin, 'templates/overview.mustache'), 'utf8'), view,
        {'mod_gns3lab/canvas_icons': fs.readFileSync(path.join(plugin, 'templates/canvas_icons.mustache'), 'utf8')});
    fs.writeFileSync(path.join(dist, `index.${lang}.overview.html`), shell(lang, '', body, 'live', '', OVERVIEW_INIT));
}

// A user who may only look: no session bar.
fs.writeFileSync(path.join(dist, 'index.viewer.html'), shell('ru', '', page('ru', {cancontrol: false})));

if (process.argv.includes('--amd-build')) {
    const {minify} = require('terser');
    const out = path.join(plugin, 'amd/build');
    const only = (process.argv.find(a => a.startsWith('--only=')) || '').slice(7).split(',').filter(Boolean);
    (async() => {
        for (const name of modules.filter(n => !THIRD_PARTY.has(n) && (!only.length || only.includes(n)))) {
            const code = fs.readFileSync(path.join(src, name + '.js'), 'utf8');
            const c = compile(name, code);
            const res = await minify(c.code, {
                ecma: 2020,
                sourceMap: {content: c.map, filename: name + '.min.js', url: name + '.min.js.map'},
                format: {comments: false},
            });
            fs.writeFileSync(path.join(out, name + '.min.js'), res.code + '\n');
            fs.writeFileSync(path.join(out, name + '.min.js.map'), res.map);
        }
        copyMin();
    })();
} else {
    copyMin();
}

/**
 * The minified modules of amd/build, as Moodle serves them: index.*.html?min runs them.
 */
function copyMin() {
    fs.mkdirSync(path.join(dist, 'amd-min'), {recursive: true});
    for (const f of fs.readdirSync(path.join(plugin, 'amd/build')).filter(n => n.endsWith('.min.js'))) {
        fs.copyFileSync(path.join(plugin, 'amd/build', f), path.join(dist, 'amd-min', f.replace('.min.js', '.js')));
    }
}
console.log('built', modules.length, 'modules');
