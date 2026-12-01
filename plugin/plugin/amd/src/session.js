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
 * Lab session control: start and stop buttons, status line, polling of the state.
 *
 * Permissions are decided by the server; the flags here only choose what to draw.
 *
 * @module     mod_gns3lab/session
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */

import Ajax from 'core/ajax';
import {reportRefusal, tabId} from 'mod_gns3lab/seat';
import {saveCancelPromise} from 'core/notification';

/** Statuses that change by themselves: poll often. */
const TRANSIENT = ['queued', 'starting', 'stopping'];

/** Poll interval while the session changes, ms (SPEC §3). */
const POLL_TRANSIENT = 3000;

/** Poll interval of a running lab, for node states and the time left, ms. */
const POLL_RUNNING = 15000;

/** Manager steps with an own text (CONTRACTS §2.3); an unknown step shows the text of its status. */
const STAGES = [
    'wait_slot', 'ct_prepare', 'student_dir', 'ct_start', 'slot_ready', 'lab_submit', 'lab_wait', 'ready',
    'lab_stop', 'lab_stop_wait', 'ct_stop', 'ct_park',
];

/** Language strings of the session bar. */
export const STRING_KEYS = [
    'status_none', 'status_queued', 'status_starting', 'status_running', 'status_stopping', 'status_stopped',
    'status_failed', 'timeleft', 'startlab', 'startagain', 'stoplab', 'managernotconfigured', 'labnotready',
    'failedretry', 'failedadmin', 'stopconfirmtitle', 'stopconfirm', 'stopconfirmkept', 'conflictlink',
    'maintenanceannounced', 'maintenanceactive', 'maintenancenote', 'slotvmid', 'failed_setup', 'setupfailed_detail',
    'setupfailed_nomessage', 'setupdebug_detail', 'setupdebug_nomessage', 'setupoutput', 'setupoutput_title',
    'setupoutput_note', 'setupoutput_close',
    'labvars', 'labvars_help',
    ...STAGES.map(stage => 'stage_' + stage),
];

/**
 * Seconds as h:mm:ss or mm:ss.
 *
 * @param {number} left seconds
 * @returns {string}
 */
const duration = left => {
    const h = Math.floor(left / 3600);
    const m = String(Math.floor(left / 60) % 60).padStart(2, '0');
    const s = String(left % 60).padStart(2, '0');
    return h ? `${h}:${m}:${s}` : `${m}:${s}`;
};

export class Session {
    /**
     * Constructor.
     *
     * @param {HTMLElement} root the application element
     * @param {object} options
     * @param {number} options.cmid course module id
     * @param {number} options.userid whose lab, 0 for the current user
     * @param {object} options.strings language strings
     * @param {Function} options.onState called with (state, before) after every state from the server
     * @param {Function} [options.api] the transport of web service calls, Ajax.call by default
     */
    constructor(root, {cmid, userid, strings, onState, api = requests => Ajax.call(requests)}) {
        this.api = api;
        this.root = root;
        this.cmid = cmid;
        this.userid = userid;
        this.strings = strings;
        this.onState = onState;
        this.state = null;
        this.timer = null;
        this.busy = false;
        this.pollFailed = false; // the message on the page is from a failed poll of the state
        const region = name => root.querySelector(`[data-region="${name}"]`);
        this.statusEl = region('status');
        this.timeEl = region('timeleft');
        this.slotEl = region('slot');
        this.startBtn = region('start');
        this.stopBtn = region('stop');
        this.messageEl = region('message');
        this.maintenanceEl = region('maintenance');
        this.setupEl = region('setuperror');
        this.varsEl = region('labvars');
        this.setupOutBtn = region('setupoutput');
        this.setupOutDialog = null;
        if (this.setupOutBtn) {
            this.setupOutBtn.addEventListener('click', () => this.showSetupOutput());
        }
        this.startBtn.addEventListener('click', () => this.act('mod_gns3lab_start_session'));
        this.stopBtn.addEventListener('click', () => this.stop());
        setInterval(() => this.renderTime(), 1000);
    }

    /**
     * Maintenance mode of the lab manager (manager CONTRACTS §2.11).
     *
     * @returns {{state: string, startsat: number, message: string}} state off when nothing is announced
     */
    get maintenance() {
        return (this.state && this.state.maintenance) || {state: 'off', startsat: 0, message: ''};
    }

    /**
     * Current session or null.
     *
     * @returns {object|null}
     */
    get session() {
        return (this.state && this.state.session) || null;
    }

    /**
     * Reads the state from the server and schedules the next poll.
     *
     * @returns {Promise<object|null>} state, null on error
     */
    async refresh() {
        clearTimeout(this.timer);
        try {
            const [state] = await Promise.all(this.api([{
                methodname: 'mod_gns3lab_get_state',
                args: {cmid: this.cmid, userid: this.userid},
            }]));
            // A poll that failed once (a network blip: "Failed to fetch") must not stay on the page after the
            // next one succeeds. A message of a start or stop stays: it is about that action.
            if (this.pollFailed) {
                this.pollFailed = false;
                this.showMessage('');
            }
            this.apply(state);
            return state;
        } catch (error) {
            this.pollFailed = true;
            this.showMessage(error.message || String(error));
            this.timer = setTimeout(() => this.refresh(), POLL_RUNNING);
            return null;
        }
    }

    /**
     * Starts or stops the lab.
     *
     * @param {string} methodname external function
     */
    async act(methodname) {
        if (this.busy) {
            return;
        }
        this.busy = true;
        this.render();
        try {
            const [session] = await Promise.all(this.api([{methodname, args: {cmid: this.cmid, tabid: tabId()}}]));
            this.pollFailed = false;
            this.showMessage('');
            this.apply({...this.state, session});
        } catch (error) {
            // A conflict names the activity with the other running lab and links to it.
            const link = error.errorcode === 'sessionconflictat' ? error.link : null;
            // The lab is driven from another page or login: the page puts up the wall (docs/seat.md).
            reportRefusal(error);
            this.showMessage(error.message || String(error), link);
        } finally {
            this.busy = false;
            this.render();
        }
    }

    /**
     * Stops the lab after the user confirms: a stray click must not stop it.
     */
    async stop() {
        const text = this.state.resume ? this.strings.stopconfirmkept : this.strings.stopconfirm;
        try {
            await saveCancelPromise(this.strings.stopconfirmtitle, text, this.strings.stoplab);
        } catch (cancelled) {
            return;
        }
        await this.act('mod_gns3lab_stop_session');
    }

    /**
     * Takes a new state: redraws, tells the interface, schedules polling.
     *
     * @param {object} state result of get_state (or a state with a fresh session)
     */
    apply(state) {
        const before = this.session;
        this.state = state;
        const session = this.session;
        this.root.dataset.session = session ? session.status : 'none';
        this.onState(state, before);
        this.render();
        clearTimeout(this.timer);
        if (session && TRANSIENT.includes(session.status)) {
            this.timer = setTimeout(() => this.refresh(), POLL_TRANSIENT);
        } else if (session && session.status === 'running') {
            this.timer = setTimeout(() => this.refresh(), POLL_RUNNING);
        } else if (this.maintenance.state !== 'off') {
            // Without a live lab nothing else polls: the page must still see the maintenance end.
            this.timer = setTimeout(() => this.refresh(), POLL_RUNNING);
        }
    }

    /**
     * Draws the status line and the buttons.
     */
    render() {
        if (!this.state) {
            // Nothing is known before the first answer: draw nothing rather than a wrong status.
            this.startBtn.hidden = true;
            this.stopBtn.hidden = true;
            return;
        }
        const state = this.state;
        const session = this.session;
        const status = session ? session.status : 'none';
        let text = this.strings['status_' + status] || status;
        if (session) {
            text = this.sessionText(session) || text;
        } else if (!state.managerconfigured) {
            text = this.strings.managernotconfigured;
        } else if (!state.labready) {
            text = this.strings.labnotready;
        }
        this.statusEl.textContent = text;
        this.statusEl.dataset.status = status;
        // The manager's own text (in Russian) stays available as a detail.
        this.statusEl.title = (session && session.statusmessage) || '';

        const live = session && !['stopped', 'failed'].includes(status);
        this.renderSlot(live ? session.slotvmid : 0);
        // A failed setup step: of a failed lab, or of an authoring run kept running for debugging (stage setup_debug).
        this.renderSetupError(['failed', 'running'].includes(status) ? session.setuperror || null : null, status === 'running');
        this.renderVars(session ? session.vars : null);
        const retry = status === 'failed' && session.errorretryable;
        this.startBtn.textContent = retry ? this.strings.startagain : this.strings.startlab;
        this.startBtn.hidden = !state.canuse || !!live;
        this.stopBtn.hidden = !state.canuse || !live || status === 'stopping';
        // The manager refuses new labs while a maintenance is announced or running.
        this.startBtn.disabled = this.busy || !state.labready || this.maintenance.state !== 'off';
        this.stopBtn.disabled = this.busy;
        this.renderTime();
    }

    /**
     * Which setup step of the lab failed (manager CONTRACTS §2.3 `setup_error`). The server sends it only to the author of
     * the lab and to an observer; the student sees the general text of SETUP_FAILED. The line is the guest's: text only.
     *
     * @param {object|null} err {step, node, exitcode, message, stdout, stderr} or null
     * @param {boolean} debug the lab runs on for debugging (manager CONTRACTS §2.8, stage setup_debug)
     */
    renderSetupError(err, debug = false) {
        if (!this.setupEl) {
            return;
        }
        const key = (debug ? 'setupdebug' : 'setupfailed') + (err && err.message ? '_detail' : '_nomessage');
        const text = !err ? '' : this.setupText(key, err);
        this.setupEl.classList.toggle('debug', !!(err && debug));
        this.setupEl.textContent = text;
        this.setupEl.hidden = !text;
        this.setupError = err || null;
        if (this.setupOutBtn) {
            this.setupOutBtn.hidden = !(err && (err.stdout || err.stderr));
        }
        if (!this.setupOutBtn || this.setupOutBtn.hidden) {
            this.closeSetupOutput();
        }
    }

    /**
     * The values of the student drawn for this lab (manager CONTRACTS §2.3 `vars`, docs/lab-setup/README.md §15). The
     * server sends them only to the author of the lab and to an observer: they are the answers of the student's task.
     * Text only.
     *
     * @param {Array|null|undefined} vars [{name, value}]
     */
    renderVars(vars) {
        if (!this.varsEl) {
            return;
        }
        const list = Array.isArray(vars) ? vars : [];
        const text = list.map(v => `${v.name} = ${v.value}`).join(', ');
        this.varsEl.textContent = text ? this.strings.labvars.replace('{$a}', text) : '';
        this.varsEl.title = text ? this.strings.labvars_help : '';
        this.varsEl.hidden = !text;
    }

    /**
     * A string of the failed setup step with its fields put in.
     *
     * @param {string} key string key
     * @param {object} err setup error
     * @returns {string}
     */
    setupText(key, err) {
        return this.strings[key].replace(/\{\$a->(\w+)\}/g, (m, k) => String({step: err.step, node: err.node,
            code: err.exitcode, message: err.message}[k] ?? ''));
    }

    /**
     * The window with the end of the output of the failed setup step (manager CONTRACTS §2.3 `setup_error.output`):
     * stdout and stderr as the guest wrote them, text only.
     */
    showSetupOutput() {
        const err = this.setupError;
        if (!err || !(err.stdout || err.stderr)) {
            return;
        }
        this.closeSetupOutput();
        const make = (tag, className, text) => {
            const el = document.createElement(tag);
            if (className) {
                el.className = className;
            }
            if (text !== undefined) {
                el.textContent = text;
            }
            return el;
        };
        const dialog = make('dialog', 'setupout');
        dialog.dataset.region = 'setupoutdialog';
        const title = make('h2', 'setupout-h', this.setupText('setupoutput_title', err));
        title.id = 'gns3lab-setupout-' + Date.now();
        dialog.setAttribute('aria-labelledby', title.id);
        dialog.append(title);
        [['stdout', err.stdout], ['stderr', err.stderr]].filter(([, text]) => text).forEach(([name, text]) => {
            const block = make('section', 'setupout-stream');
            block.dataset.stream = name;
            block.append(make('h3', '', name), make('pre', '', text));
            dialog.append(block);
        });
        dialog.append(make('p', 'setupout-note', this.strings.setupoutput_note));
        const close = make('button', 'btn btn-secondary', this.strings.setupoutput_close);
        close.type = 'button';
        close.addEventListener('click', () => this.closeSetupOutput());
        dialog.append(close);
        dialog.addEventListener('close', () => dialog.remove());
        this.root.append(dialog);
        this.setupOutDialog = dialog;
        dialog.showModal();
        // The end of a stream is what tells the cause: show the ends, not the beginnings.
        dialog.querySelectorAll('pre').forEach(pre => {
            pre.scrollTop = pre.scrollHeight;
        });
        close.focus();
    }

    /** Closes the window of the output of the setup step, if it is open. */
    closeSetupOutput() {
        if (this.setupOutDialog) {
            const dialog = this.setupOutDialog;
            this.setupOutDialog = null;
            if (dialog.open) {
                dialog.close();
            }
            dialog.remove();
        }
    }

    /**
     * Number of the slot (Proxmox VMID of its container) that runs the lab, to name when asking for help.
     *
     * @param {number} vmid VMID, 0 while no slot is given (queued) or once the lab is over
     */
    renderSlot(vmid) {
        if (!this.slotEl) {
            return;
        }
        this.slotEl.textContent = vmid > 0 ? this.strings.slotvmid.replace('{$a}', vmid) : '';
        this.slotEl.hidden = !(vmid > 0);
    }

    /**
     * Text of a session in the site language: its step and progress, or why it failed.
     *
     * @param {object} session session
     * @returns {string} empty if the session says nothing more than its status
     */
    sessionText(session) {
        if (session.status === 'failed' && session.errorcode === 'SETUP_FAILED') {
            // The same lab fails the same way: nothing to retry, the teacher fixes the setup (CONTRACTS §2.5).
            return this.strings.failed_setup;
        }
        if (session.status === 'failed' && session.errorcode) {
            return session.errorretryable
                ? this.strings.failedretry
                : this.strings.failedadmin.replace('{$a}', session.errorcode);
        }
        if (!TRANSIENT.includes(session.status) || !STAGES.includes(session.stage)) {
            return '';
        }
        const text = this.strings['stage_' + session.stage];
        return session.progress >= 0 ? `${text} ${session.progress}%` : text;
    }

    /**
     * Time left before the manager stops the lab, and the maintenance notice.
     *
     * A lab stops at its own limit or when the announced maintenance starts, whichever comes first.
     */
    renderTime() {
        const now = Math.floor(Date.now() / 1000);
        const maintenance = this.maintenance;
        const announced = maintenance.state === 'announced' && maintenance.startsat > 0;
        this.renderMaintenance(maintenance, announced ? Math.max(0, maintenance.startsat - now) : 0);
        const session = this.session;
        const ends = [session && session.expiresat, announced && maintenance.startsat].filter(t => t > 0);
        if (!session || session.status !== 'running' || !ends.length) {
            this.timeEl.hidden = true;
            return;
        }
        this.timeEl.textContent = this.strings.timeleft.replace('{$a}', duration(Math.max(0, Math.min(...ends) - now)));
        this.timeEl.hidden = false;
    }

    /**
     * The maintenance notice: a countdown while announced, then that the labs are stopped.
     *
     * @param {{state: string, message: string}} maintenance maintenance mode
     * @param {number} left seconds before the labs stop, 0 once they are being stopped
     */
    renderMaintenance(maintenance, left) {
        if (!this.maintenanceEl) {
            return;
        }
        let text = '';
        if (maintenance.state === 'announced' && left > 0) {
            text = this.strings.maintenanceannounced.replace('{$a}', duration(left));
        } else if (maintenance.state !== 'off') {
            text = this.strings.maintenanceactive;
        }
        if (text && maintenance.message) {
            text += ' ' + this.strings.maintenancenote.replace('{$a}', maintenance.message);
        }
        if (this.maintenanceEl.textContent !== text) {
            this.maintenanceEl.textContent = text;
        }
        this.maintenanceEl.hidden = !text;
    }

    /**
     * Shows or clears an error message.
     *
     * @param {string} text message, empty to clear
     * @param {string|null} link URL of a page that helps, shown after the message
     */
    showMessage(text, link = null) {
        this.messageEl.textContent = text;
        if (text && link) {
            const a = document.createElement('a');
            a.href = link;
            a.textContent = this.strings.conflictlink;
            this.messageEl.append(' ', a);
        }
        this.messageEl.hidden = !text;
    }

    /**
     * Node status from a fresh state, asked by a console that the gateway closed.
     *
     * @param {string} nodeId node id
     * @returns {Promise<{status: string|null, stale: boolean}>} stale: the manager has only an old snapshot
     */
    async freshNodeStatus(nodeId) {
        const state = await this.refresh();
        const session = state && state.session;
        if (!session || session.status !== 'running') {
            return {status: null, stale: false};
        }
        const node = session.nodes.find(n => n.nodeid === nodeId);
        return {status: node ? node.status : null, stale: session.nodesstale};
    }
}
