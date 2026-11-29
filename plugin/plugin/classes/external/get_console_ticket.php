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

namespace mod_gns3lab\external;

use core_external\external_api;
use core_external\external_function_parameters;
use core_external\external_single_structure;
use core_external\external_value;
use mod_gns3lab\local\closed_consoles;
use mod_gns3lab\local\lab_access;
use mod_gns3lab\local\lab_definition;
use mod_gns3lab\local\lab_library;
use mod_gns3lab\local\manager_client;
use mod_gns3lab\local\reveal;
use mod_gns3lab\local\seat;
use mod_gns3lab\local\session_data;

/**
 * One-time ticket to open a node console through the console gateway (SPEC §4).
 *
 * The browser connects to the gateway directly with the ticket; Moodle never sees the WebSocket.
 * A ticket for another user's lab is always read only, whatever the browser asks.
 *
 * The owner gets a ticket only from the page that holds the seat of the student (mode `tab` or `login` of the activity,
 * docs/seat.md): a second person on the same account cannot open a console next to the student.
 *
 * A node with a graphical console (console_type vnc) is open to an observer too: the browser shows the screen view
 * only (noVNC viewOnly), and the gateway passes the frames as they come; the teacher is trusted (manager CONTRACTS §6).
 *
 * In a fog that starts from named nodes a student gets no ticket for a node they have not found yet (the mask of
 * mod_gns3lab_reveal, docs/lab-constructor/README.md §2.2). An observer sees everything.
 *
 * A node of a library lab marked "no console" (lab_definition::NOCONSOLE) gives its owner no ticket at all: the student
 * works with it over the network, SSH from a workstation node. Whoever may observe keeps the console, as on the page.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class get_console_ticket extends external_api {
    /**
     * Parameters.
     *
     * @return external_function_parameters
     */
    public static function execute_parameters(): external_function_parameters {
        return new external_function_parameters([
            'cmid' => new external_value(PARAM_INT, 'Course module id'),
            'nodeid' => new external_value(PARAM_ALPHANUMEXT, 'Node id in the live project'),
            'userid' => new external_value(PARAM_INT, 'Whose lab, 0 for the current user', VALUE_DEFAULT, 0),
            'tabid' => new external_value(PARAM_ALPHANUMEXT, 'Id of this page load (one-seat rule)', VALUE_DEFAULT, ''),
        ]);
    }

    /**
     * Issues the ticket.
     *
     * @param int $cmid course module id
     * @param string $nodeid node id
     * @param int $userid whose lab, 0 for the current user
     * @param string $tabid page id for the one-seat rule
     * @return array
     */
    public static function execute(int $cmid, string $nodeid, int $userid = 0, string $tabid = ''): array {
        global $USER;

        ['cmid' => $cmid, 'nodeid' => $nodeid, 'userid' => $userid, 'tabid' => $tabid] = self::validate_parameters(
            self::execute_parameters(),
            ['cmid' => $cmid, 'nodeid' => $nodeid, 'userid' => $userid, 'tabid' => $tabid]
        );
        $access = lab_access::from_cmid($cmid);
        self::validate_context($access->context);
        [$userid, $readonly] = $access->resolve_user($userid);
        if (!$readonly) {
            // The owner's console is the seat's main job: a second login gets no ticket (docs/seat.md). An observer has
            // no seat, and a teacher looking at a student's lab can be many.
            seat::require_seat($access, $userid, $tabid);
        }

        $client = \core\di::get(manager_client::class);
        $session = $client->find_session($userid, (int) $access->instance->id);
        if ($session === null || $session->status !== 'running') {
            throw new \moodle_exception('sessionnotrunning', 'gns3lab');
        }
        // The manager checks the node too, but the plugin does it first.
        if (!session_data::has_node($session, $nodeid)) {
            throw new \moodle_exception('nodenotinsession', 'gns3lab');
        }
        if (!$readonly && !reveal::console_allowed($access->instance, $userid, $session, $nodeid)) {
            throw new \moodle_exception('nodenotfound', 'gns3lab');
        }
        if (!$readonly && self::closed($access, $session, $nodeid)) {
            throw new \moodle_exception('consoleclosed', 'gns3lab');
        }
        $type = session_data::console_type($session, $nodeid);
        if ($type !== '' && $type !== 'telnet' && $type !== 'vnc') {
            throw new \moodle_exception('consolenotsupported', 'gns3lab');
        }

        $ticket = $client->issue_console_ticket($session->session_id, $nodeid, $readonly, (int) $USER->id);
        $gatewayurl = self::gateway_url($ticket->gateway_url ?? null);
        return [
            'ticket' => $ticket->ticket,
            'gatewayurl' => $gatewayurl,
            'expiresin' => (int) ($ticket->expires_in ?? 30),
            'readonly' => $readonly,
        ];
    }

    /**
     * Whether the node is closed to its owner: marked NOCONSOLE in the library lab the session runs, matched by name.
     *
     * The session runs the definition it was started with (its lab_def), not necessarily the version the activity points
     * to now: a teacher may have chosen another version, renamed the node there, turned to a catalog lab or deleted the
     * old lab meanwhile. The version of the activity decides when it has the hash of the session (the same lab for the lab
     * manager, only the plugin's marks may differ). Otherwise a node closed in any definition ever published with that
     * hash stays closed (closed_consoles); a hash the site does not know refuses every console of the session, as what
     * is closed cannot be told. A session of a catalog lab (no lab_def) has no closed node.
     *
     * @param lab_access $access access to the activity
     * @param \stdClass $session running session
     * @param string $nodeid node id in the live project
     * @return bool
     * @throws \moodle_exception consolepolicyunknown when the closed nodes of the session cannot be told
     */
    protected static function closed(lab_access $access, \stdClass $session, string $nodeid): bool {
        if (has_capability('mod/gns3lab:observe', $access->context)) {
            return false;
        }
        $labdef = $session->lab_def ?? null;
        if (!is_string($labdef) || $labdef === '') {
            return false;
        }
        $closed = self::closed_names($access, $labdef);
        if ($closed === null) {
            throw new \moodle_exception('consolepolicyunknown', 'gns3lab');
        }
        $names = reveal::live_ids($session)['nodes'];
        return in_array($names[$nodeid] ?? '', $closed, true);
    }

    /**
     * Names of the closed nodes of the library lab with this hash (see closed()).
     *
     * @param lab_access $access access to the activity
     * @param string $labdef lab_def of the session
     * @return string[]|null null when the site has never published this hash
     */
    protected static function closed_names(lab_access $access, string $labdef): ?array {
        global $DB;

        $current = (int) ($access->instance->labversionid ?? 0);
        if ($current > 0) {
            $definition = $DB->get_field('gns3lab_lab_versions', 'definition', [
                'id' => $current,
                'labdef' => \core_text::substr($labdef, 0, 80),
                'status' => lab_library::PUBLISHED,
            ]);
            if (is_string($definition) && $definition !== '') {
                return lab_definition::closed_names(lab_definition::decode($definition));
            }
        }
        return closed_consoles::names($labdef);
    }

    /**
     * Gateway URL for the browser: the one the manager returned, otherwise the site setting.
     *
     * @param mixed $frommanager gateway_url from the ticket answer
     * @return string URL without the trailing slash
     */
    public static function gateway_url(mixed $frommanager): string {
        $url = is_string($frommanager) && $frommanager !== '' ? $frommanager : (string) get_config('gns3lab', 'gatewayurl');
        $url = rtrim(trim($url), '/');
        if (!preg_match('~^wss?://[^\s/?#]+(/[^\s?#]*)?$~i', $url)) {
            throw new \moodle_exception('gatewaynotconfigured', 'gns3lab');
        }
        return $url;
    }

    /**
     * Result.
     *
     * @return external_single_structure
     */
    public static function execute_returns(): external_single_structure {
        return new external_single_structure([
            'ticket' => new external_value(PARAM_RAW, 'One-time ticket, valid for a few seconds'),
            'gatewayurl' => new external_value(PARAM_RAW, 'Gateway base URL, ws:// or wss://'),
            'expiresin' => new external_value(PARAM_INT, 'Ticket lifetime, seconds'),
            'readonly' => new external_value(PARAM_BOOL, 'Input is dropped by the gateway'),
        ]);
    }
}
