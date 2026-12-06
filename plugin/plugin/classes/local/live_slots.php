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

/**
 * Busy slots of the site for its administrator (slots.php): who holds which slot and with which lab.
 *
 * The manager knows Moodle ids only (CONTRACTS §2.13); login, name, course, activity and lab name come from this site.
 * Callers check moodle/site:config.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class live_slots {
    /** Feature of the manager that has GET /live-sessions. */
    public const FEATURE = 'live-sessions';

    /** Feature for the history of session launches. */
    public const HISTORY = 'slot-history';

    /** Feature for the inventory of existing CephFS student directories. */
    public const DIRECTORIES = 'student-directories';

    /** Number of records per report page. */
    public const PAGE_SIZE = 50;

    /**
     * Live sessions of the site as rows of the page, and the counts of the slots.
     *
     * @param manager_client $client
     * @return array{slots: \stdClass, rows: array[]}
     */
    public static function load(manager_client $client): array {
        $data = $client->list_live_sessions();
        return ['slots' => $data->slots, 'rows' => self::rows($data->sessions)];
    }

    /**
     * Whether a session id is one of the live sessions of this site now: the stop button names no other.
     *
     * @param manager_client $client
     * @param string $sessionid
     * @return bool
     */
    public static function is_live(manager_client $client, string $sessionid): bool {
        foreach ($client->list_live_sessions()->sessions as $session) {
            if ($session->session_id === $sessionid) {
                return true;
            }
        }
        return false;
    }

    /**
     * Rows for the template, in the order of the manager (slots first, then the queue).
     *
     * @param \stdClass[] $sessions live sessions of the manager
     * @return array[]
     */
    public static function rows(array $sessions): array {
        global $DB;

        $users = self::users(array_column($sessions, 'user_id'));
        $librarylabs = [];
        $libraryids = array_filter(array_map(fn($s) => (int) ($s->library_lab_id ?? 0), $sessions));
        if ($libraryids) {
            $librarylabs = $DB->get_records_list('gns3lab_labs', 'id', array_unique($libraryids), '', 'id, name');
        }

        $rows = [];
        $format = get_string('strftimedatetimeshort', 'core_langconfig');
        foreach ($sessions as $session) {
            $user = $users[(int) $session->user_id] ?? null;
            $row = self::user_row((int) $session->user_id, $user) + [
                'sessionid' => $session->session_id,
                'slot' => isset($session->slot_vmid) && is_int($session->slot_vmid) ? $session->slot_vmid : null,
                'status' => self::status_text($session),
                'statusclass' => match ($session->status) {
                    'running' => 'bg-success',
                    'queued', 'starting' => 'bg-info text-dark',
                    default => 'bg-secondary',
                },
                'authoring' => ($session->mode ?? null) === 'authoring',
                'started' => self::time($session->started_at ?? null, $format),
                'expires' => self::time($session->expires_at ?? null, $format),
                'created' => self::time($session->created_at ?? null, $format),
                'stoppable' => $session->status !== 'stopping',
                'course' => null,
                'courseurl' => null,
                'activity' => null,
                'activityurl' => null,
                'observeurl' => null,
                'lab' => '',
                'labdetail' => (string) ($session->lab_ref ?? ''),
            ];
            if ($row['authoring']) {
                $lab = $librarylabs[(int) ($session->library_lab_id ?? 0)] ?? null;
                $row['lab'] = $lab ? format_string($lab->name, true, ['context' => \context_system::instance()])
                    : get_string('liveslotsunknownlab', 'gns3lab');
                if ($lab) {
                    $row['activityurl'] = (new \core\url('/mod/gns3lab/editor.php', ['id' => $lab->id]))->out(false);
                }
                $row['activity'] = get_string('liveslotsauthoring', 'gns3lab');
            } else {
                self::add_activity($row, (int) ($session->instance_id ?? 0), (int) ($session->course_id ?? 0));
            }
            $rows[] = $row;
        }
        return $rows;
    }

    /**
     * Slot history with current cohort memberships of the listed Moodle users.
     *
     * @param manager_client $client the manager client
     * @param int $page zero-based page number
     * @return array the total and rows for this page
     */
    public static function history(manager_client $client, int $page): array {
        global $DB;

        $data = $client->list_slot_history(self::PAGE_SIZE, $page * self::PAGE_SIZE);
        $lastpage = (int) ceil($data->total / self::PAGE_SIZE) - 1;
        if ($data->total > 0 && $page > $lastpage) {
            $page = $lastpage;
            $data = $client->list_slot_history(self::PAGE_SIZE, $page * self::PAGE_SIZE);
        }
        $rows = self::rows($data->sessions);
        $cohorts = [];
        $userids = array_unique(array_column(array_filter($rows, fn($r) => $r['profileurl']), 'userid'));
        if ($userids) {
            [$usersql, $params] = $DB->get_in_or_equal($userids);
            $memberships = $DB->get_records_sql(
                "SELECT cm.id, cm.userid, c.name, c.idnumber
                   FROM {cohort_members} cm
                   JOIN {cohort} c ON c.id = cm.cohortid
                  WHERE cm.userid $usersql
               ORDER BY c.name, c.id",
                $params
            );
            foreach ($memberships as $membership) {
                $cohorts[$membership->userid][] = [
                    'name' => $membership->name,
                    'idnumber' => $membership->idnumber,
                ];
            }
        }
        foreach ($rows as $i => &$row) {
            $row['ip'] = $data->sessions[$i]->launch_ip ?? null;
            $row['cohorts'] = $cohorts[$row['userid']] ?? [];
            $row['hascohorts'] = (bool) $row['cohorts'];
        }
        return ['total' => $data->total, 'page' => $page, 'rows' => $rows];
    }

    /**
     * Page of the live CephFS inventory filtered by name of the directory or Moodle login.
     *
     * @param manager_client $client the manager client
     * @param int $page zero-based page number
     * @param string $query case-insensitive substring
     * @return array the total and rows for this page
     */
    public static function directories(manager_client $client, int $page, string $query): array {
        global $DB;

        $directories = $client->list_student_directories();
        if ($query !== '') {
            $like = $DB->sql_like('username', ':username', false);
            $userids = $DB->get_fieldset_select('user', 'id', "deleted = 0 AND $like", [
                'username' => '%' . $DB->sql_like_escape($query) . '%',
            ]);
            $matchedusers = array_fill_keys($userids, true);
            $keyquery = \core_text::strtolower($query);
            $directories = array_filter($directories, fn($d) =>
                isset($matchedusers[$d->user_id]) || str_contains($d->student_key, $keyquery));
        }
        $total = count($directories);
        $page = min($page, max(0, (int) ceil($total / self::PAGE_SIZE) - 1));
        $directories = array_slice($directories, $page * self::PAGE_SIZE, self::PAGE_SIZE);
        $users = self::users(array_column($directories, 'user_id'));
        $rows = array_map(fn($d) => self::user_row($d->user_id, $users[$d->user_id] ?? null)
            + ['directory' => $d->student_key], $directories);
        return ['total' => $total, 'page' => $page, 'rows' => $rows];
    }

    /**
     * Moodle users for the visible rows.
     *
     * @param int[] $userids Moodle user IDs
     * @return \stdClass[] users indexed by ID
     */
    protected static function users(array $userids): array {
        global $DB;

        if (!$userids) {
            return [];
        }
        $fields = \core_user\fields::for_name()->including('username', 'email', 'deleted')
            ->get_sql('', false, '', '', false)->selects;
        return $DB->get_records_list('user', 'id', array_unique($userids), '', 'id, ' . $fields);
    }

    /**
     * A user's current Moodle identity or the ID of an account that no longer exists.
     *
     * @param int $userid Moodle user ID
     * @param \stdClass|null $user Moodle user record
     * @return array display data
     */
    protected static function user_row(int $userid, ?\stdClass $user): array {
        if ($user && $user->deleted) {
            $user = null;
        }
        return [
            'userid' => $userid,
            'username' => $user->username ?? '',
            'fullname' => $user ? fullname($user) : get_string('liveslotsunknownuser', 'gns3lab'),
            'email' => $user->email ?? '',
            'profileurl' => $user ? (new \core\url('/user/profile.php', ['id' => $userid]))->out(false) : null,
        ];
    }

    /**
     * Course, activity, lab name and the observer link of a session of an activity.
     *
     * @param array $row row to fill
     * @param int $instanceid gns3lab instance id
     * @param int $courseid course id the manager was given, for a deleted activity
     */
    protected static function add_activity(array &$row, int $instanceid, int $courseid): void {
        global $DB;

        $cm = $instanceid ? get_coursemodule_from_instance('gns3lab', $instanceid, 0, false, IGNORE_MISSING) : false;
        $courseid = $cm ? (int) $cm->course : $courseid;
        $course = $courseid ? $DB->get_record('course', ['id' => $courseid], 'id, fullname, shortname') : false;
        if ($course) {
            $context = \context_course::instance($course->id);
            $row['course'] = format_string($course->shortname, true, ['context' => $context]);
            $row['courseurl'] = (new \core\url('/course/view.php', ['id' => $course->id]))->out(false);
        }
        if (!$cm) {
            $row['activity'] = get_string('liveslotsdeletedactivity', 'gns3lab', $instanceid);
            $row['lab'] = $row['labdetail'];
            $row['labdetail'] = '';
            return;
        }
        $context = \context_module::instance($cm->id);
        $row['activity'] = format_string($cm->name, true, ['context' => $context]);
        $row['activityurl'] = (new \core\url('/mod/gns3lab/view.php', ['id' => $cm->id]))->out(false);
        $row['observeurl'] = (new \core\url('/mod/gns3lab/lab.php', ['id' => $cm->id, 'userid' => $row['userid']]))->out(false);
        $instance = $DB->get_record('gns3lab', ['id' => $instanceid], 'id, labref, labversionid');
        $name = $instance && $instance->labversionid ? $DB->get_field_sql(
            'SELECT l.name FROM {gns3lab_lab_versions} v JOIN {gns3lab_labs} l ON l.id = v.labid WHERE v.id = ?',
            [$instance->labversionid]
        ) : false;
        if ($name !== false) {
            $row['lab'] = format_string($name, true, ['context' => \context_system::instance()]);
        } else {
            $row['lab'] = $row['labdetail'];
            $row['labdetail'] = '';
        }
    }

    /**
     * Status of a session in words: the stage when there is a string for it, else the status.
     *
     * @param \stdClass $session
     * @return string
     */
    protected static function status_text(\stdClass $session): string {
        $manager = get_string_manager();
        foreach (['stage_' . ($session->stage ?? ''), 'status_' . $session->status] as $key) {
            if ($manager->string_exists($key, 'gns3lab')) {
                return get_string($key, 'gns3lab');
            }
        }
        return $session->status;
    }

    /**
     * A time of the manager (ISO 8601) in the user's time zone, or null.
     *
     * @param mixed $value
     * @param string $format strftime format
     * @return string|null
     */
    protected static function time(mixed $value, string $format): ?string {
        if (!is_string($value) || $value === '' || ($ts = strtotime($value)) === false) {
            return null;
        }
        return userdate($ts, $format);
    }
}
