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

use core\http_client;
use GuzzleHttp\Exception\GuzzleException;

/**
 * Server-to-server client of the lab manager API (docs/SPEC.md §3).
 *
 * Every request carries the site secret as a bearer token and the site URL in X-Moodle-Site.
 * Responses are decoded with objects as stdClass, so empty JSON objects in .gns3 data stay objects
 * when they are encoded again for the browser.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class manager_client {
    /** @var string base URL without the trailing slash */
    protected string $baseurl;

    /** @var string site secret */
    protected string $secret;

    /** How long the answer of GET /api/v1/info is kept, seconds. */
    public const INFO_TTL = 300;

    /** How soon a failed GET /api/v1/info is asked again, seconds. */
    public const INFO_RETRY = 30;

    /** How long the maintenance state of the manager is kept, seconds (manager CONTRACTS §2.11: at most 30). */
    public const MAINTENANCE_TTL = 30;

    /** Format of the facts snapshot the plugin reads (docs/live-state.md). */
    public const FACTS_SCHEMA = 'gns3lab.facts/1';

    /** Most sessions in one POST /forecasts (CONTRACTS §2.9a). */
    public const FORECAST_BATCH = 200;

    /** @var int timeout of one request, seconds */
    protected int $timeout;

    /** @var http_client|null HTTP client, created on first use unless set */
    protected ?http_client $http = null;

    /**
     * Constructor: reads the plugin settings.
     *
     * Code gets the client from the DI container, \core\di::get(manager_client::class), so tests can replace it.
     */
    public function __construct() {
        $config = get_config('gns3lab');
        $this->baseurl = rtrim(trim((string) ($config->managerurl ?? '')), '/');
        $this->secret = (string) ($config->managersecret ?? '');
        $this->timeout = max(1, (int) ($config->httptimeout ?? 10));
    }

    /**
     * Replaces the HTTP client, for tests with a Guzzle mock handler.
     *
     * @param http_client $http client to use
     */
    public function set_http_client(http_client $http): void {
        $this->http = $http;
    }

    /**
     * Whether the manager URL and secret are set.
     *
     * @return bool
     */
    public static function is_configured(): bool {
        $config = get_config('gns3lab');
        return trim((string) ($config->managerurl ?? '')) !== '' && (string) ($config->managersecret ?? '') !== '';
    }

    /**
     * What the manager accepts and offers (CONTRACTS §2.1), cached for a few minutes.
     *
     * A manager without GET /api/v1/info only knows SPEC §3: then nothing beyond it is sent.
     * The answer is cached per manager URL; a failed request is retried sooner than a good answer expires.
     *
     * @param bool $fresh ask the manager even if the cache has an answer
     * @return \stdClass known (bool: the manager answered info), failed (bool: the request failed, so nothing is
     *     known about the manager; a manager without the route is not failed), options (string[]), features (string[]),
     *     limits (stdClass|null: per-site limits for lab definitions), lab_formats (string[])
     */
    public function get_info(bool $fresh = false): \stdClass {
        $cache = \cache::make('mod_gns3lab', 'info');
        $key = 'm' . md5($this->baseurl);
        $hit = $cache->get($key);
        if (!$fresh && $hit && $hit->until > time()) {
            return $hit->info;
        }
        $info = (object) [
            'known' => false, 'failed' => false, 'options' => [], 'features' => [], 'limits' => null, 'lab_formats' => [],
        ];
        $ttl = self::INFO_TTL;
        try {
            $data = $this->expect_object($this->request('GET', '/api/v1/info'));
            $info->known = true;
            $info->options = self::strings($data->options ?? []);
            $info->features = self::strings($data->features ?? []);
            $info->limits = ($data->limits ?? null) instanceof \stdClass ? $data->limits : null;
            $info->lab_formats = self::strings($data->lab_formats ?? []);
        } catch (manager_exception $e) {
            if (!$e->is_not_found()) {
                $ttl = self::INFO_RETRY;
                $info->failed = true;
            }
        }
        $cache->set($key, (object) ['until' => time() + $ttl, 'info' => $info]);
        return $info;
    }

    /**
     * Maintenance mode of the manager (CONTRACTS §2.11), cached for half a minute.
     *
     * @return \stdClass|null the maintenance object; null if the manager has no maintenance mode
     */
    public function get_maintenance(): ?\stdClass {
        if (!$this->has_feature('maintenance')) {
            return null;
        }
        $cache = \cache::make('mod_gns3lab', 'info');
        $key = 'n' . md5($this->baseurl);
        $hit = $cache->get($key);
        if ($hit && $hit->until > time()) {
            return $hit->maintenance;
        }
        $maintenance = $this->expect_object($this->request('GET', '/api/v1/maintenance'));
        $cache->set($key, (object) ['until' => time() + self::MAINTENANCE_TTL, 'maintenance' => $maintenance]);
        return $maintenance;
    }

    /**
     * Whether the manager announces a feature in GET /api/v1/info.
     *
     * @param string $feature feature name, such as lab_definitions
     * @return bool
     */
    public function has_feature(string $feature): bool {
        return in_array($feature, $this->get_info()->features, true);
    }

    /**
     * Whether the manager takes lab definitions in the format of the lab library (CONTRACTS §2.6).
     *
     * @return bool
     */
    public function supports_lab_definitions(): bool {
        return $this->has_feature('lab_definitions')
            && in_array(lab_definition::FORMAT, $this->get_info()->lab_formats ?? [], true);
    }

    /**
     * Whether the manager has the lab constructor: lab definitions with segments (gns3lab.lab/2, CONTRACTS §2.6).
     *
     * @return bool
     */
    public function supports_lab_constructor(): bool {
        return $this->supports_lab_definitions()
            && $this->has_feature('lab_constructor')
            && in_array(lab_definition::FORMAT_2, $this->get_info()->lab_formats ?? [], true);
    }

    /**
     * Whether the manager runs the teacher's setup steps of a lab (`setup` of lab/2, CONTRACTS §2.6, `lab-setup`).
     *
     * @return bool
     */
    public function supports_lab_setup(): bool {
        return $this->supports_lab_constructor() && $this->has_feature('lab-setup');
    }

    /**
     * Whether the manager draws values for each project of a lab (`vars` of lab/2 and {{var.<name>}} in the setup steps
     * and the check scripts, CONTRACTS §2.6, `setup-vars`).
     *
     * @return bool
     */
    public function supports_setup_vars(): bool {
        return $this->supports_lab_setup() && $this->has_feature('setup-vars');
    }

    /**
     * Image catalog for the lab editor (MANAGER_REQUESTS П10), cached like the info.
     *
     * @return \stdClass[] images with id, title, kind, category, symbol, console_type, ram_mb, cpus, adapters,
     *     port_name, ports_per_adapter, with the lab constructor preconfig and, for MikroTik images, guest "routeros";
     *     empty if the manager has no catalog
     */
    public function get_images(bool $fresh = false): array {
        if (!$this->has_feature('images')) {
            return [];
        }
        $cache = \cache::make('mod_gns3lab', 'info');
        $key = 'i' . md5($this->baseurl);
        $hit = $cache->get($key);
        if (!$fresh && $hit && $hit->until > time()) {
            return $hit->images;
        }
        $data = $this->expect_object($this->request('GET', '/api/v1/images'));
        $images = [];
        foreach (is_array($data->images ?? null) ? $data->images : [] as $image) {
            if ($image instanceof \stdClass && isset($image->id, $image->kind) && is_string($image->id)) {
                $images[] = $image;
            }
        }
        $cache->set($key, (object) ['until' => time() + self::INFO_TTL, 'images' => $images]);
        return $images;
    }

    /**
     * Checks a lab definition without storing it (MANAGER_REQUESTS П12).
     *
     * A definition with problems comes back as manager_exception lab_invalid, with problems in details.
     *
     * @param array $lab lab definition gns3lab.lab/1 or gns3lab.lab/2
     * @return \stdClass lab_def (hash), resources {cores, memory_mb}, warnings [{path, code, message}]
     */
    public function validate_lab(array $lab): \stdClass {
        $result = $this->expect_object(
            $this->request('POST', '/api/v1/labs/validate', ['lab' => lab_definition::for_manager($lab)])
        );
        if (!isset($result->lab_def) || !is_string($result->lab_def) || $result->lab_def === '') {
            throw new manager_exception('badresponse', 200, 'validate without lab_def');
        }
        return $result;
    }

    /**
     * Checks the auto-checks of an activity against the lab they are for, storing nothing (CONTRACTS §2.9, activity
     * checks; feature activity-checks).
     *
     * A document that does not fit is a manager_exception checks_invalid with problems in details; a lab definition
     * with problems is lab_invalid.
     *
     * @param string|array $lab reference lab (lab_ref) or a lab definition from the lab library
     * @param array $checks gns3lab.checks/1
     * @return \stdClass checks_def (hash), warnings
     */
    public function validate_checks(string|array $lab, array $checks): \stdClass {
        $result = $this->expect_object($this->request('POST', '/api/v1/checks/validate', [
            is_array($lab) ? 'lab' : 'lab_ref' => is_array($lab) ? lab_definition::for_manager($lab) : $lab,
            'checks' => checks::for_manager($checks),
        ]));
        if (!is_string($result->checks_def ?? null) || $result->checks_def === '') {
            throw new manager_exception('badresponse', 200, 'checks validate without checks_def');
        }
        return $result;
    }

    /**
     * Replaces the auto-checks of a live session (CONTRACTS §2.9, PUT /sessions/{id}/checks-definition).
     *
     * checks_invalid: they do not fit the lab of this session (an earlier version of the lab); session_not_running:
     * the session is over.
     *
     * @param string $sessionid session id
     * @param array|null $checks gns3lab.checks/1 of the activity, null for the lab's own
     * @return \stdClass checks_def, checks_source
     */
    public function put_checks_definition(string $sessionid, ?array $checks): \stdClass {
        return $this->expect_object($this->request(
            'PUT',
            '/api/v1/sessions/' . rawurlencode($sessionid) . '/checks-definition',
            ['checks' => $checks === null ? null : checks::for_manager($checks)]
        ));
    }

    /**
     * Reference labs available on the manager.
     *
     * @return \stdClass[] objects with lab_ref, title, description
     */
    public function list_labs(): array {
        $labs = $this->request('GET', '/api/v1/labs');
        if (!is_array($labs)) {
            throw new manager_exception('badresponse', 200, 'labs is not a list');
        }
        return $labs;
    }

    /**
     * The .gns3 document of a reference lab, for the preview before a session starts.
     *
     * @param string $labref reference lab
     * @return \stdClass
     */
    public function get_lab_topology(string $labref): \stdClass {
        return $this->expect_object($this->request('GET', '/api/v1/labs/' . rawurlencode($labref) . '/topology'));
    }

    /**
     * The live session of a user in an activity or, if there is none, the last finished one.
     *
     * @param int $userid Moodle user id
     * @param int $instanceid gns3lab instance id
     * @return \stdClass|null null if the user never had a session there
     */
    public function find_session(int $userid, int $instanceid): ?\stdClass {
        try {
            return $this->expect_session($this->request(
                'GET',
                '/api/v1/sessions',
                null,
                ['user_id' => $userid, 'instance_id' => $instanceid]
            ));
        } catch (manager_exception $e) {
            if ($e->is_not_found()) {
                return null;
            }
            throw $e;
        }
    }

    /**
     * Starts a session or returns the live one of the same activity (idempotent).
     *
     * Options and the client description are sent only when GET /api/v1/info says the manager takes them:
     * the manager refuses unknown fields (CONTRACTS §1.2). A failed info request (a blip of the manager, cached for
     * INFO_RETRY seconds) is asked again; if it still fails and the activity has a time limit, the lab is not started:
     * without the option the manager would give it its own, possibly longer, default.
     *
     * @param int $userid Moodle user id
     * @param int $instanceid gns3lab instance id
     * @param int $courseid course id
     * @param string|array $lab reference lab (lab_ref) or a lab definition from the lab library
     * @param int $maxduration session limit of the activity in minutes, 0 for the manager default
     * @param array|null $checks auto-checks of the activity (CONTRACTS §2.9), null for the lab's own; sent only to a
     *     manager with activity-checks
     * @return \stdClass session
     */
    public function create_session(
        int $userid,
        int $instanceid,
        int $courseid,
        string|array $lab,
        int $maxduration = 0,
        ?array $checks = null
    ): \stdClass {
        global $CFG;

        $body = [
            'user_id' => $userid,
            'instance_id' => $instanceid,
            is_array($lab) ? 'lab' : 'lab_ref' => is_array($lab) ? lab_definition::for_manager($lab) : $lab,
            'course_id' => $courseid,
        ];
        $info = $this->get_info();
        if (!empty($info->failed)) {
            $info = $this->get_info(true);
            if (!empty($info->failed) && $maxduration > 0) {
                throw new manager_exception('unreachable', 0, 'GET /api/v1/info failed: the time limit cannot be sent');
            }
        }
        if ($maxduration > 0 && in_array('max_duration', $info->options, true)) {
            $body['options'] = ['max_duration' => $maxduration];
        }
        if (in_array('slot-history', $info->features, true) && ($ip = self::launch_ip()) !== null) {
            $body['launch_ip'] = $ip;
        }
        if ($checks !== null && in_array('activity-checks', $info->features, true)) {
            $body['checks'] = checks::for_manager($checks);
        }
        if ($info->known) {
            $body['client'] = [
                'plugin_version' => (string) get_config('mod_gns3lab', 'version'),
                'moodle_release' => \core_text::substr((string) $CFG->release, 0, 64),
            ];
        }
        return $this->expect_session($this->request('POST', '/api/v1/sessions', $body));
    }

    /**
     * Finds the latest authoring session of the current Moodle author.
     *
     * @param int $userid author
     * @param int $labid library lab id
     * @return \stdClass|null the session, null if there is none
     */
    public function find_authoring_session(int $userid, int $labid): ?\stdClass {
        try {
            return $this->expect_session($this->request(
                'GET',
                '/api/v1/sessions',
                null,
                ['user_id' => $userid, 'library_lab_id' => $labid]
            ));
        } catch (manager_exception $e) {
            if ($e->is_not_found()) {
                return null;
            }
            throw $e;
        }
    }

    /**
     * Starts an authoring session using the ordinary manager session lifecycle.
     *
     * @param int $userid author
     * @param int $labid library lab id
     * @param array $definition lab definition
     * @return \stdClass the session
     */
    public function create_authoring_session(int $userid, int $labid, array $definition): \stdClass {
        $body = [
            'user_id' => $userid, 'library_lab_id' => $labid, 'lab' => lab_definition::for_manager($definition),
            'options' => ['mode' => 'authoring'],
        ];
        if ($this->has_feature('slot-history') && ($ip = self::launch_ip()) !== null) {
            $body['launch_ip'] = $ip;
        }
        return $this->expect_session($this->request('POST', '/api/v1/sessions', $body));
    }

    /**
     * Address of the current Moodle request, using the same proxy settings as Moodle's logs.
     *
     * @return string|null a usable IPv4 or IPv6 address
     */
    protected static function launch_ip(): ?string {
        $ip = filter_var(getremoteaddr(''), FILTER_VALIDATE_IP);
        return $ip === false ? null : $ip;
    }

    /**
     * Starts asynchronous image capture.
     *
     * @param string $sessionid authoring session
     * @param array $nodes nodes to capture
     * @param bool $force capture without a confirmed guest shutdown
     * @return \stdClass the capture state
     */
    public function capture_images(string $sessionid, array $nodes, bool $force = false): \stdClass {
        return $this->expect_object($this->request(
            'POST',
            '/api/v1/sessions/' . rawurlencode($sessionid) . '/capture',
            ['nodes' => $nodes, 'force' => $force]
        ));
    }

    /**
     * Reads the durable capture result.
     *
     * @param string $sessionid authoring session
     * @return \stdClass the capture state
     */
    public function capture_state(string $sessionid): \stdClass {
        return $this->expect_object($this->request('GET', '/api/v1/sessions/' . rawurlencode($sessionid) . '/capture'));
    }

    /**
     * Changes the presentation of a derived image; permission is checked by the external function.
     *
     * @param string $imageid image id
     * @param array $changes fields to change
     * @return \stdClass the changed image
     */
    public function patch_image(string $imageid, array $changes): \stdClass {
        $result = $this->expect_object($this->request('PATCH', '/api/v1/images/' . rawurlencode($imageid), $changes));
        $this->get_images(true);
        return $result;
    }

    /**
     * Asks the manager to stop a session.
     *
     * @param string $sessionid session id
     * @param int $requestedby Moodle id of who stops another user's lab (journal of the manager), 0 for the owner
     * @return \stdClass session, normally with status "stopping"
     */
    public function stop_session(string $sessionid, int $requestedby = 0): \stdClass {
        $body = $requestedby > 0 ? ['requested_by_user_id' => $requestedby] : null;
        return $this->expect_session($this->request('POST', '/api/v1/sessions/' . rawurlencode($sessionid) . '/stop', $body));
    }

    /**
     * Live sessions of the whole site and counts of the slots, for the administrator's page (CONTRACTS §2.13).
     * Only with the `live-sessions` feature.
     *
     * @return \stdClass {slots: {total, free, unavailable}, sessions: sessions with user_id, instance_id, course_id,
     *     library_lab_id, created_at}
     */
    public function list_live_sessions(): \stdClass {
        $data = $this->expect_object($this->request('GET', '/api/v1/live-sessions'));
        if (!isset($data->slots) || !is_object($data->slots) || !is_array($data->sessions ?? null)) {
            throw new manager_exception('badresponse', 200, 'live sessions without slots or sessions');
        }
        foreach (['total', 'free', 'unavailable'] as $count) {
            if (!is_int($data->slots->{$count} ?? null)) {
                throw new manager_exception('badresponse', 200, "live sessions without slots.{$count}");
            }
        }
        $data->sessions = array_map(fn($s) => $this->expect_session($s), $data->sessions);
        foreach ($data->sessions as $session) {
            if (!is_int($session->user_id ?? null)) {
                throw new manager_exception('badresponse', 200, 'live session without user_id');
            }
        }
        return $data;
    }

    /**
     * One page of slot launches for this site (CONTRACTS §2.14).
     *
     * @param int $limit page size
     * @param int $offset number of rows to skip
     * @param int[]|null $userids restrict to these Moodle user IDs, or null for all users
     * @return \stdClass the total and the sessions on this page
     */
    public function list_slot_history(int $limit, int $offset, ?array $userids = null): \stdClass {
        $data = $this->expect_object($this->request(
            $userids === null ? 'GET' : 'POST',
            '/api/v1/slot-history',
            $userids === null ? null : ['user_ids' => $userids],
            ['limit' => $limit, 'offset' => $offset]
        ));
        if (!is_int($data->total ?? null) || $data->total < 0 || !is_array($data->sessions ?? null)) {
            throw new manager_exception('badresponse', 200, 'Invalid slot history');
        }
        foreach ($data->sessions as $session) {
            if (!$session instanceof \stdClass || !is_int($session->user_id ?? null) || !is_int($session->slot_vmid ?? null)
                    || !is_string($session->session_id ?? null) || !is_string($session->status ?? null)
                    || !is_string($session->started_at ?? null)) {
                throw new manager_exception('badresponse', 200, 'Invalid slot history entry');
            }
        }
        return $data;
    }

    /**
     * Existing CephFS student directories in this site (CONTRACTS §2.14).
     *
     * @return \stdClass[] directory keys and Moodle user IDs
     */
    public function list_student_directories(): array {
        $data = $this->expect_object($this->request('GET', '/api/v1/student-directories'));
        if (!is_array($data->directories ?? null)) {
            throw new manager_exception('badresponse', 200, 'Invalid student directory list');
        }
        foreach ($data->directories as $row) {
            if (!$row instanceof \stdClass || !is_int($row->user_id ?? null) || $row->user_id <= 0
                    || !is_string($row->student_key ?? null)
                    || !preg_match('/^[a-z0-9][a-z0-9_-]{0,31}-' . $row->user_id . '$/D', $row->student_key)
                    || (isset($row->logical_bytes) && (!is_int($row->logical_bytes) || $row->logical_bytes < 0))) {
                throw new manager_exception('badresponse', 200, 'Invalid student directory');
            }
        }
        return $data->directories;
    }

    /**
     * Asks the manager to delete student work (CONTRACTS §2.10): an activity, a user, a library lab, or one student
     * in an activity. Ids left at 0 are not sent.
     *
     * @param int $instanceid gns3lab instance id, 0 for none
     * @param int $userid Moodle user id, 0 for none
     * @param int $librarylabid lab of the lab library (authoring projects), 0 for none
     * @return \stdClass {workspaces, pending}: pending workspaces still have a live session that is being stopped
     */
    public function purge(int $instanceid = 0, int $userid = 0, int $librarylabid = 0): \stdClass {
        $body = array_filter(['instance_id' => $instanceid, 'user_id' => $userid, 'library_lab_id' => $librarylabid]);
        return $this->expect_purge($this->request('POST', '/api/v1/purges', $body));
    }

    /**
     * Daily safety net: the manager purges the work of activities this site no longer has (CONTRACTS §2.10).
     *
     * @param int[] $instanceids ids of all gns3lab activities of the site, not empty
     * @return \stdClass {workspaces, pending}
     */
    public function reconcile_purges(array $instanceids): \stdClass {
        $ids = array_values(array_map('intval', $instanceids));
        return $this->expect_purge($this->request('POST', '/api/v1/purges/reconcile', ['instance_ids' => $ids]));
    }

    /**
     * Checks the answer of a purge request.
     *
     * @param mixed $data decoded JSON
     * @return \stdClass {workspaces, pending}
     */
    protected function expect_purge(mixed $data): \stdClass {
        $data = $this->expect_object($data);
        if (!is_int($data->workspaces ?? null) || !is_int($data->pending ?? null)) {
            throw new manager_exception('badresponse', 200, 'purge answer without workspaces or pending');
        }
        return $data;
    }

    /**
     * Sessions of all students of an activity, for the observer page: live or the last finished one each.
     *
     * @param int $instanceid gns3lab instance id
     * @return \stdClass[] sessions without topology and nodes, with user_id
     */
    public function list_activity_sessions(int $instanceid): array {
        $sessions = $this->request('GET', '/api/v1/sessions', null, ['instance_id' => $instanceid]);
        if (!is_array($sessions)) {
            throw new manager_exception('badresponse', 200, 'sessions is not a list');
        }
        return array_map(fn($s) => $this->expect_session($s), $sessions);
    }

    /**
     * The teacher's forecasts of sessions (CONTRACTS §2.9a): the last facts snapshot of each graded by the grading of the
     * activity, without the teacher's scripts. Only with the `forecast` feature.
     *
     * @param string[] $sessionids session ids
     * @param array $grading grading of the activity (checks::grading())
     * @return array session id => forecast (\stdClass) or null when the session has none yet or is unknown
     */
    public function get_forecasts(array $sessionids, array $grading): array {
        $out = [];
        foreach (array_chunk(array_values(array_unique($sessionids)), self::FORECAST_BATCH) as $chunk) {
            $data = $this->expect_object($this->request('POST', '/api/v1/forecasts', [
                'session_ids' => $chunk,
                'grading' => $grading,
            ]));
            if (!is_array($data->forecasts ?? null)) {
                throw new manager_exception('badresponse', 200, 'forecasts is not a list');
            }
            foreach ($data->forecasts as $item) {
                if (!($item instanceof \stdClass) || !is_string($item->session_id ?? null)) {
                    continue;
                }
                $forecast = $item->forecast ?? null;
                $out[$item->session_id] = $forecast instanceof \stdClass && is_int($forecast->mark ?? null) ? $forecast : null;
            }
        }
        return $out;
    }

    /**
     * Gets a one-time console ticket for the console gateway.
     *
     * @param string $sessionid session id
     * @param string $nodeid node id from the session topology
     * @param bool $readonly observer ticket: the gateway drops input
     * @param int $issuedfor id of the Moodle user the ticket is for, logged by the manager
     * @return \stdClass with ticket, gateway_url (may be missing), expires_in
     */
    public function issue_console_ticket(string $sessionid, string $nodeid, bool $readonly, int $issuedfor): \stdClass {
        $ticket = $this->expect_object($this->request(
            'POST',
            '/api/v1/sessions/' . rawurlencode($sessionid) . '/console-tickets',
            [
                'node_id' => $nodeid,
                'readonly' => $readonly,
                'issued_for_user_id' => $issuedfor,
            ]
        ));
        if (!isset($ticket->ticket) || !is_string($ticket->ticket) || $ticket->ticket === '') {
            throw new manager_exception('badresponse', 200, 'ticket without ticket');
        }
        return $ticket;
    }

    /**
     * Ticket to the activity of the owner's consoles of a session, for an observer (CONTRACTS §6.3).
     *
     * @param string $sessionid session id
     * @param int $issuedfor the user who asks (journal of the manager only)
     * @return \stdClass ticket, gateway_url, expires_in
     */
    public function issue_activity_ticket(string $sessionid, int $issuedfor): \stdClass {
        $ticket = $this->expect_object($this->request(
            'POST',
            '/api/v1/sessions/' . rawurlencode($sessionid) . '/activity-tickets',
            ['issued_for_user_id' => $issuedfor]
        ));
        if (!isset($ticket->ticket) || !is_string($ticket->ticket) || $ticket->ticket === '') {
            throw new manager_exception('badresponse', 200, 'ticket without ticket');
        }
        return $ticket;
    }

    /**
     * The last facts snapshot of a session (CONTRACTS §2.7, format gns3lab.facts/1 of docs/live-state.md).
     *
     * The manager answers for a stopped session too: then it is the last saved state.
     * A session without any data yet comes back with rev 0 and no nodes.
     *
     * @param string $sessionid session id
     * @param int|null $sincerev rev the caller already has: the manager answers 304 if nothing changed since
     * @return \stdClass|null snapshot with schema, rev, generated_at, ttl, nodes; null if rev is still $sincerev
     */
    public function get_session_facts(string $sessionid, ?int $sincerev = null): ?\stdClass {
        $query = $sincerev !== null ? ['since_rev' => $sincerev] : [];
        $data = $this->request('GET', '/api/v1/sessions/' . rawurlencode($sessionid) . '/state', null, $query, true);
        if ($data === null) {
            return null;
        }
        $facts = $this->expect_object($data);
        if (($facts->schema ?? null) !== self::FACTS_SCHEMA) {
            throw new manager_exception('badresponse', 200, 'unsupported facts schema');
        }
        if (!($facts->nodes ?? null) instanceof \stdClass) {
            throw new manager_exception('badresponse', 200, 'facts without nodes');
        }
        return $facts;
    }

    /**
     * Asks the manager to collect the facts of a running session now (CONTRACTS §2.7).
     *
     * The manager limits how often it really collects; a session that is not running is session_not_running.
     *
     * @param string $sessionid session id
     */
    public function refresh_session_facts(string $sessionid): void {
        $this->request('POST', '/api/v1/sessions/' . rawurlencode($sessionid) . '/state/refresh');
    }

    /**
     * Starts a check of a running session (CONTRACTS §2.9).
     *
     * A session that is not running is session_not_running; a session with a run in progress is check_in_progress
     * with run_id in the details of the exception.
     *
     * @param string $sessionid session id
     * @param int $requestedby id of the Moodle user who asked for the check
     * @param array $grading grading of the activity (checks::grading())
     * @return \stdClass the run, normally queued
     */
    public function start_check(string $sessionid, int $requestedby, array $grading): \stdClass {
        return $this->expect_run($this->request('POST', '/api/v1/sessions/' . rawurlencode($sessionid) . '/checks', [
            'requested_by_user_id' => $requestedby,
            'grading' => $grading,
        ]));
    }

    /**
     * A check run with its result, findings and rules (CONTRACTS §2.9).
     *
     * An unknown run or a run of a deleted session is a manager_exception with is_not_found().
     *
     * @param string $sessionid session id
     * @param string $runid run id
     * @return \stdClass
     */
    public function get_check(string $sessionid, string $runid): \stdClass {
        return $this->expect_run($this->request(
            'GET',
            '/api/v1/sessions/' . rawurlencode($sessionid) . '/checks/' . rawurlencode($runid)
        ));
    }

    /**
     * Asks the slot of a running session to make an ISO image of the directory of a source node and to put it into the
     * CD-ROM drive of the other target nodes (CONTRACTS §2.12).
     *
     * Refusals are manager_exception: session_not_running, node_not_found, iso_not_available, iso_not_supported,
     * iso_in_progress, slot_unavailable, maintenance.
     *
     * @param string $sessionid session id
     * @param string $nodeid source node id
     * @param int $requestedby id of the Moodle user who asked
     * @return \stdClass the operation, normally running
     */
    public function start_iso(string $sessionid, string $nodeid, int $requestedby): \stdClass {
        return $this->expect_iso($this->request('POST', '/api/v1/sessions/' . rawurlencode($sessionid) . '/iso', [
            'node_id' => $nodeid,
            'requested_by_user_id' => $requestedby,
        ]));
    }

    /**
     * The state of an ISO operation of a session (CONTRACTS §2.12); an unknown one is is_not_found().
     *
     * @param string $sessionid session id
     * @param string $operationid operation id from start_iso()
     * @return \stdClass
     */
    public function get_iso(string $sessionid, string $operationid): \stdClass {
        return $this->expect_iso($this->request(
            'GET',
            '/api/v1/sessions/' . rawurlencode($sessionid) . '/iso/' . rawurlencode($operationid)
        ));
    }

    /**
     * Checks the fields every ISO operation must have.
     *
     * @param mixed $data decoded JSON
     * @return \stdClass
     */
    protected function expect_iso(mixed $data): \stdClass {
        $op = $this->expect_object($data);
        if (
            !is_string($op->operation_id ?? null) || !preg_match('/^[0-9a-f-]{36}$/', $op->operation_id)
            || !in_array($op->status ?? null, ['running', 'succeeded', 'failed'], true)
        ) {
            throw new manager_exception('badresponse', 200, 'ISO operation without operation_id or status');
        }
        return $op;
    }

    /**
     * Checks the fields every check run must have.
     *
     * @param mixed $data decoded JSON
     * @return \stdClass
     */
    protected function expect_run(mixed $data): \stdClass {
        $run = $this->expect_object($data);
        if (
            !is_string($run->run_id ?? null) || !preg_match('/^[A-Za-z0-9_-]{1,64}$/', $run->run_id)
            || !is_string($run->status ?? null)
        ) {
            throw new manager_exception('badresponse', 200, 'check run without run_id or status');
        }
        return $run;
    }

    /**
     * Sends one request and decodes the JSON answer.
     *
     * @param string $method HTTP method
     * @param string $path path below the base URL, starting with /
     * @param array|null $body JSON body
     * @param array $query query parameters
     * @param bool $notmodified a 304 answer is expected (conditional GET): it is returned as null
     * @return mixed decoded JSON
     */
    protected function request(
        string $method,
        string $path,
        ?array $body = null,
        array $query = [],
        bool $notmodified = false
    ): mixed {
        global $CFG;

        if ($this->baseurl === '' || $this->secret === '') {
            throw new manager_exception('notconfigured');
        }
        $options = [
            'http_errors' => false,
            'timeout' => $this->timeout,
            'connect_timeout' => min(5, $this->timeout),
            'headers' => [
                'Authorization' => 'Bearer ' . $this->secret,
                'X-Moodle-Site' => $CFG->wwwroot,
                'Accept' => 'application/json',
            ],
        ];
        if ($query) {
            $options['query'] = $query;
        }
        if ($body !== null) {
            $options['json'] = $body;
        }
        try {
            $response = $this->client()->request($method, $this->baseurl . $path, $options);
        } catch (GuzzleException $e) {
            // The message may contain the URL but never the secret: it travels in a header.
            throw new manager_exception('unreachable', 0, $e->getMessage());
        }

        $status = $response->getStatusCode();
        if ($status === 304 && $notmodified) {
            // Not modified has no body.
            return null;
        }
        $raw = (string) $response->getBody();
        try {
            $data = $raw === '' ? null : json_decode($raw, false, 512, JSON_THROW_ON_ERROR);
        } catch (\JsonException $e) {
            throw new manager_exception('badresponse', $status, 'response is not JSON');
        }
        if ($status >= 200 && $status < 300) {
            return $data;
        }
        $code = is_object($data) && isset($data->error) && is_string($data->error) ? $data->error : 'http_' . $status;
        $message = is_object($data) && isset($data->message) && is_string($data->message) ? $data->message : '';
        if ($code === 'unsupported_field') {
            // The plugin sent something the manager does not take: a plugin bug, not a user error.
            debugging("mod_gns3lab: the lab manager refused a field of {$method} {$path}: {$message}", DEBUG_NORMAL);
        }
        throw new manager_exception($code, $status, $message, $data instanceof \stdClass ? $data : null);
    }

    /**
     * The HTTP client.
     *
     * Moodle's curl security blocks private networks and non-standard ports by default, and the manager
     * normally lives on exactly such an address. Its URL comes from the site administration only,
     * never from users, so the block list is not applied to it.
     *
     * @return http_client
     */
    protected function client(): http_client {
        if ($this->http === null) {
            $this->http = new http_client(['ignoresecurity' => true]);
        }
        return $this->http;
    }

    /**
     * Keeps the strings of a decoded JSON list.
     *
     * @param mixed $list decoded JSON
     * @return string[]
     */
    protected static function strings(mixed $list): array {
        return is_array($list) ? array_values(array_filter($list, 'is_string')) : [];
    }

    /**
     * Checks that a decoded answer is an object.
     *
     * @param mixed $data decoded JSON
     * @return \stdClass
     */
    protected function expect_object(mixed $data): \stdClass {
        if (!$data instanceof \stdClass) {
            throw new manager_exception('badresponse', 200, 'object expected');
        }
        return $data;
    }

    /**
     * Checks the fields every session object must have.
     *
     * @param mixed $data decoded JSON
     * @return \stdClass
     */
    protected function expect_session(mixed $data): \stdClass {
        $session = $this->expect_object($data);
        if (!isset($session->session_id, $session->status) || !is_string($session->session_id) || !is_string($session->status)) {
            throw new manager_exception('badresponse', 200, 'session without session_id or status');
        }
        return $session;
    }
}
