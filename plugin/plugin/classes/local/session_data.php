<?php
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

namespace mod_gns3lab\local;

use core_external\external_multiple_structure;
use core_external\external_single_structure;
use core_external\external_value;

/**
 * A lab manager session as returned by the external functions.
 *
 * The manager's JSON is not passed through: only the fields described here reach the browser.
 * The topology is the exception, it goes as a JSON string (the .gns3 format is big and changes
 * between GNS3 versions), the viewer parses it.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class session_data {
    /** Statuses after which the session does not change any more. */
    public const FINAL_STATUSES = ['stopped', 'failed'];

    /** Characters of each stream of the output of a failed setup step (manager CONTRACTS §2.3 setup_error.output). */
    public const OUTPUT_CHARS = 4000;

    /**
     * Description of a session for execute_returns().
     *
     * @param int $required VALUE_REQUIRED or VALUE_OPTIONAL
     * @return external_single_structure
     */
    public static function structure(int $required = VALUE_REQUIRED): external_single_structure {
        return new external_single_structure([
            'sessionid' => new external_value(PARAM_ALPHANUMEXT, 'Session id on the lab manager'),
            'status' => new external_value(PARAM_ALPHA, 'queued, starting, running, stopping, stopped or failed'),
            'stage' => new external_value(PARAM_ALPHANUMEXT, 'Step of the manager inside the status, empty if unknown'),
            'progress' => new external_value(PARAM_INT, 'Percent of the current step, -1 if unknown'),
            'statusmessage' => new external_value(PARAM_TEXT, 'Status text from the lab manager (in Russian)'),
            'errorcode' => new external_value(PARAM_ALPHANUMEXT, 'Why a failed session failed, empty otherwise'),
            'errorretryable' => new external_value(PARAM_BOOL, 'Starting again may help'),
            'startedat' => new external_value(PARAM_INT, 'Start time, 0 if not started'),
            'expiresat' => new external_value(PARAM_INT, 'Time the lab will be stopped, 0 if unknown'),
            'topology' => new external_value(PARAM_RAW, 'Live .gns3 document as JSON, empty unless running'),
            'nodes' => new external_multiple_structure(new external_single_structure([
                'nodeid' => new external_value(PARAM_ALPHANUMEXT, 'Node id in the live project'),
                'status' => new external_value(PARAM_ALPHA, 'started, stopped or suspended'),
                'consoletype' => new external_value(PARAM_ALPHA, 'telnet, vnc or none'),
                'extralines' => new external_value(PARAM_INT,
                    'Additional console lines of the node, 0..3 (manager CONTRACTS §6.4)', VALUE_DEFAULT, 0),
            ]), 'Node states, empty unless running'),
            'nodesstale' => new external_value(PARAM_BOOL, 'Node states are an old snapshot: the slot did not answer'),
            'slotvmid' => new external_value(PARAM_INT, 'Proxmox VMID of the slot container running the lab, 0 if none'),
            'features' => new external_multiple_structure(
                new external_value(PARAM_ALPHANUMEXT, 'Feature name, such as consoles or facts'),
                'What this session offers (CONTRACTS §7), empty if the manager did not say'
            ),
            'checkserror' => new external_value(
                PARAM_BOOL,
                'The checks of the activity do not fit this lab: no checks (CONTRACTS §2.3 checks_error)',
                VALUE_DEFAULT,
                false
            ),
            'isosources' => new external_multiple_structure(
                new external_value(PARAM_ALPHANUMEXT, 'Node id'),
                'Nodes whose guest directory can become an ISO image (CONTRACTS §2.12), empty without feature iso',
                VALUE_DEFAULT,
                []
            ),
            'isotargets' => new external_multiple_structure(
                new external_value(PARAM_ALPHANUMEXT, 'Node id'),
                'Nodes that take that ISO image into their CD-ROM drive, empty without feature iso',
                VALUE_DEFAULT,
                []
            ),
            'setuperror' => new external_single_structure([
                'step' => new external_value(PARAM_ALPHANUMEXT, 'Id of the setup step that failed'),
                'node' => new external_value(PARAM_TEXT, 'Its node'),
                'exitcode' => new external_value(PARAM_INT, 'Its exit code (always 1 on RouterOS)'),
                'message' => new external_value(PARAM_RAW, 'Last line of its stderr, text of the guest, may be empty'),
                'stdout' => new external_value(PARAM_RAW, 'End of its stdout, text of the guest, may be empty', VALUE_DEFAULT, ''),
                'stderr' => new external_value(PARAM_RAW, 'End of its stderr, text of the guest, may be empty', VALUE_DEFAULT, ''),
            ], 'Which setup step failed (CONTRACTS §2.3 setup_error): only to the lab author and observers', VALUE_OPTIONAL),
            'vars' => new external_multiple_structure(new external_single_structure([
                'name' => new external_value(PARAM_ALPHANUMEXT, 'Name of the value in the lab (vars)'),
                'value' => new external_value(PARAM_RAW, 'The value drawn for the project of this session, as text'),
            ]), 'Values of the student (CONTRACTS §2.3 vars): only to the lab author and observers', VALUE_OPTIONAL),
        ], 'Lab session', $required);
    }

    /**
     * Converts a manager session to the structure above.
     *
     * Which setup step failed (setuperror) is for the author of the lab and for observers only: the student gets the
     * general text of SETUP_FAILED (docs/lab-setup/README.md §6). So are the values drawn for the student's project
     * (vars, §15): they are the answers of the student's task. The caller decides, after checking the capability.
     *
     * @param \stdClass $session session from manager_client
     * @param bool $setupdetail add setuperror and vars: the user is the author of the lab or may observe
     * @return array
     */
    public static function export(\stdClass $session, bool $setupdetail = false): array {
        $running = $session->status === 'running';
        $nodes = [];
        if ($running && isset($session->nodes) && $session->nodes instanceof \stdClass) {
            foreach (get_object_vars($session->nodes) as $nodeid => $node) {
                $type = (string) ($node->console_type ?? 'none');
                // Additional console lines only of a text console (manager CONTRACTS §2.3, §6.4).
                $lines = is_int($node->extra_consoles ?? null) && $type === 'telnet' ? $node->extra_consoles : 0;
                $nodes[] = [
                    'nodeid' => (string) $nodeid,
                    'status' => (string) ($node->status ?? ''),
                    'consoletype' => $type,
                    'extralines' => max(0, min(lab_definition::MAX_EXTRA_CONSOLES, $lines)),
                ];
            }
        }
        $topology = '';
        if ($running && isset($session->topology) && $session->topology instanceof \stdClass) {
            $topology = json_encode($session->topology, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
        }
        $error = $session->status === 'failed' && isset($session->error) && $session->error instanceof \stdClass
            ? $session->error : null;
        $progress = $session->progress ?? null;
        return [
            'sessionid' => $session->session_id,
            'status' => $session->status,
            'stage' => is_string($session->stage ?? null) ? $session->stage : '',
            'progress' => is_int($progress) ? max(0, min(100, $progress)) : -1,
            'statusmessage' => (string) ($session->status_message ?? ''),
            // An unknown code counts as not retryable (CONTRACTS §2.5).
            'errorcode' => $error && is_string($error->code ?? null) ? $error->code : '',
            'errorretryable' => $error && ($error->retryable ?? false) === true,
            'startedat' => self::timestamp($session->started_at ?? null),
            'expiresat' => self::timestamp($session->expires_at ?? null),
            'topology' => $topology,
            'nodes' => $nodes,
            'nodesstale' => $running && ($session->nodes_stale ?? false) === true,
            'slotvmid' => self::slot_vmid($session),
            'features' => self::features($session),
            'checkserror' => !empty($session->checks_error),
            'isosources' => self::iso_nodes($session, 'sources'),
            'isotargets' => self::iso_nodes($session, 'targets'),
        ] + ($setupdetail ? self::setup_error($session) + self::vars($session) : []);
    }

    /**
     * The values of the student's project (manager CONTRACTS §2.3 `vars`) as ['vars' => [[name, value]…]] in the order
     * of their names; only for the author and observers (export()).
     *
     * @param \stdClass $session session from manager_client
     * @return array empty when the lab has no values
     */
    public static function vars(\stdClass $session): array {
        $vars = $session->vars ?? null;
        if (!$vars instanceof \stdClass) {
            return [];
        }
        $out = [];
        foreach (get_object_vars($vars) as $name => $value) {
            if (preg_match('/^[a-z][a-z0-9_]{0,31}$/', (string) $name) && (is_string($value) || is_int($value))) {
                $out[] = ['name' => (string) $name, 'value' => \core_text::substr((string) $value, 0, 64)];
            }
        }
        usort($out, fn($a, $b) => strcmp($a['name'], $b['name']));
        return $out ? ['vars' => array_slice($out, 0, 20)] : [];
    }

    /**
     * The failed setup step of a session (manager CONTRACTS §2.3) as ['setuperror' => …]: of a session failed with
     * SETUP_FAILED, or of an authoring run the manager keeps running for debugging (stage setup_debug, §2.8).
     *
     * @param \stdClass $session session from manager_client
     * @return array empty unless the session failed in a setup step
     */
    public static function setup_error(\stdClass $session): array {
        $error = $session->error ?? null;
        $setup = $session->setup_error ?? null;
        $failed = $session->status === 'failed' && $error instanceof \stdClass && ($error->code ?? null) === 'SETUP_FAILED';
        $debug = $session->status === 'running' && ($session->stage ?? null) === 'setup_debug';
        if (!($failed || $debug) || !$setup instanceof \stdClass || !is_string($setup->step ?? null)) {
            return [];
        }
        return ['setuperror' => [
            'step' => \core_text::substr($setup->step, 0, 32),
            'node' => \core_text::substr((string) ($setup->node ?? ''), 0, 80),
            'exitcode' => is_int($setup->exit_code ?? null) ? $setup->exit_code : 0,
            'message' => \core_text::substr((string) ($setup->message ?? ''), 0, 200),
            // The ends of its output (manager 0.47.0 with slot 0.32.0): none from an older manager.
            'stdout' => self::output_tail($setup, 'stdout'),
            'stderr' => self::output_tail($setup, 'stderr'),
        ]];
    }

    /**
     * The end of one stream of setup_error.output, at most OUTPUT_CHARS characters: what the manager sends.
     *
     * @param \stdClass $setup setup_error of the manager
     * @param string $stream stdout or stderr
     * @return string empty without the output
     */
    private static function output_tail(\stdClass $setup, string $stream): string {
        $output = $setup->output ?? null;
        $text = $output instanceof \stdClass && is_string($output->$stream ?? null) ? $output->$stream : '';
        $length = \core_text::strlen($text);
        return $length > self::OUTPUT_CHARS ? \core_text::substr($text, $length - self::OUTPUT_CHARS) : $text;
    }

    /**
     * Node ids of the ISO sources or targets of a running session (manager CONTRACTS §2.12).
     *
     * @param \stdClass $session session from manager_client
     * @param string $which sources or targets
     * @return string[]
     */
    public static function iso_nodes(\stdClass $session, string $which): array {
        $iso = $session->iso ?? null;
        if ($session->status !== 'running' || !self::has_feature($session, 'iso') || !$iso instanceof \stdClass) {
            return [];
        }
        $ids = $iso->$which ?? null;
        if (!is_array($ids)) {
            return [];
        }
        return array_values(array_filter($ids, fn($id) => is_string($id) && self::has_node($session, $id)));
    }

    /**
     * Proxmox VMID of the slot of a live session (manager CONTRACTS §2.3), 0 if the manager did not give one.
     *
     * Only for showing: the student can name it when asking an administrator for help.
     *
     * @param \stdClass $session session from manager_client
     * @return int
     */
    private static function slot_vmid(\stdClass $session): int {
        $vmid = $session->slot_vmid ?? null;
        $live = in_array($session->status, ['starting', 'running', 'stopping'], true);
        return $live && is_int($vmid) && $vmid > 0 ? $vmid : 0;
    }

    /**
     * Short description of a session for the course page of a teacher (an entry of GET /sessions?instance_id=).
     *
     * The session id and the topology are not part of it. The list of the manager does not carry the features of a
     * session (CONTRACTS §2.4), so `facts` is "unknown" until the page has opened the session itself.
     *
     * @param \stdClass $session session from manager_client
     * @return array status, startedat, expiresat (0 if unknown) and facts: yes, no or unknown
     */
    public static function summary(\stdClass $session): array {
        $facts = 'unknown';
        if (is_array($session->features ?? null)) {
            $facts = self::has_feature($session, 'facts') ? 'yes' : 'no';
        }
        return [
            'status' => $session->status,
            'startedat' => self::timestamp($session->started_at ?? null),
            'expiresat' => self::timestamp($session->expires_at ?? null),
            'facts' => $facts,
        ];
    }

    /**
     * Description of the summary above for execute_returns().
     *
     * @return external_single_structure
     */
    public static function summary_structure(): external_single_structure {
        return new external_single_structure([
            'status' => new external_value(PARAM_ALPHA, 'queued, starting, running, stopping, stopped or failed'),
            'startedat' => new external_value(PARAM_INT, 'Start time, 0 if not started'),
            'expiresat' => new external_value(PARAM_INT, 'Time the lab will be stopped, 0 if unknown'),
            'facts' => new external_value(PARAM_ALPHA, 'The session reports facts: yes, no or unknown'),
        ], 'Session without topology', VALUE_DEFAULT, null, NULL_ALLOWED);
    }

    /**
     * Features of a session (CONTRACTS §7): what the manager offers for it, such as consoles or facts.
     *
     * @param \stdClass $session session from manager_client
     * @return string[] feature names; empty if the manager did not say
     */
    public static function features(\stdClass $session): array {
        $features = is_array($session->features ?? null) ? $session->features : [];
        return array_values(array_filter($features, fn($f) => is_string($f) && preg_match('/^[a-z0-9_-]+$/i', $f)));
    }

    /**
     * Whether a session offers a feature.
     *
     * @param \stdClass $session session from manager_client
     * @param string $feature feature name
     * @return bool
     */
    public static function has_feature(\stdClass $session, string $feature): bool {
        return in_array($feature, self::features($session), true);
    }

    /**
     * Whether a node belongs to the topology of a running session.
     *
     * @param \stdClass $session session from manager_client
     * @param string $nodeid node id
     * @return bool
     */
    public static function has_node(\stdClass $session, string $nodeid): bool {
        foreach ($session->topology->topology->nodes ?? [] as $node) {
            if (isset($node->node_id) && $node->node_id === $nodeid) {
                return true;
            }
        }
        return false;
    }

    /**
     * Console type of a node, from the node states of the session.
     *
     * @param \stdClass $session session from manager_client
     * @param string $nodeid node id
     * @return string telnet, vnc, none, or an empty string if the manager did not say
     */
    public static function console_type(\stdClass $session, string $nodeid): string {
        $nodes = $session->nodes ?? null;
        if (!$nodes instanceof \stdClass || !isset($nodes->{$nodeid}->console_type)) {
            return '';
        }
        return (string) $nodes->{$nodeid}->console_type;
    }

    /**
     * ISO 8601 time from the manager to a Unix timestamp.
     *
     * @param mixed $value time string or null
     * @return int 0 if missing or unreadable
     */
    protected static function timestamp(mixed $value): int {
        if (!is_string($value) || $value === '') {
            return 0;
        }
        $time = strtotime($value);
        return $time === false ? 0 : $time;
    }
}
