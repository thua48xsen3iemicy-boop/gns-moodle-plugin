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

namespace mod_gns3lab\privacy;

use core_privacy\local\metadata\collection;
use core_privacy\local\request\approved_contextlist;
use core_privacy\local\request\approved_userlist;
use core_privacy\local\request\contextlist;
use core_privacy\local\request\transform;
use core_privacy\local\request\userlist;
use core_privacy\local\request\writer;
use mod_gns3lab\local\check_runs;
use mod_gns3lab\local\purges;
use mod_gns3lab\local\reveal;
use mod_gns3lab\local\seat;

/**
 * Privacy provider for mod_gns3lab.
 *
 * The user id is sent to the external lab manager, which runs the student's lab and keeps the student's
 * saved project. In Moodle the plugin records who created and changed labs of the site lab library, and, for the
 * seen and fog modes of an activity, which nodes, interfaces, data groups and links the student has uncovered on the
 * scheme (names and identifiers, no values).
 * The labs are shared content: deleting a user's data hands their labs over to the main administrator.
 * The uncovered items belong to the student and activity: they are deleted with the user's data in the activity.
 * The seat (which login and page drive the lab of a student, docs/seat.md) lives a minute and a half after the last
 * sign of life; it is declared and deleted with the user's data, but not exported: it holds a hash and a random id of
 * a page that mean nothing outside the running page.
 * The auto-check runs of a student (who, which run, outcome, mark and counts; docs/autochecks.md) belong to the student
 * and activity: exported and deleted with the user's data there. The findings stay on the lab manager with the session;
 * the grade they gave lives in the gradebook, which has its own privacy provider.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class provider implements
    \core_privacy\local\metadata\provider,
    \core_privacy\local\request\core_userlist_provider,
    \core_privacy\local\request\plugin\provider {
    /**
     * Describes the data sent to the lab manager.
     *
     * @param collection $collection the collection to add to
     * @return collection
     */
    public static function get_metadata(collection $collection): collection {
        $collection->add_external_location_link('gns3labmanager', [
            'userid' => 'privacy:metadata:gns3labmanager:userid',
            'courseid' => 'privacy:metadata:gns3labmanager:courseid',
            'instanceid' => 'privacy:metadata:gns3labmanager:instanceid',
            'librarylabid' => 'privacy:metadata:gns3labmanager:librarylabid',
            'imagetitle' => 'privacy:metadata:gns3labmanager:imagetitle',
            'imagedescription' => 'privacy:metadata:gns3labmanager:imagedescription',
            'imagedisk' => 'privacy:metadata:gns3labmanager:imagedisk',
            'requestedby' => 'privacy:metadata:gns3labmanager:requestedby',
            'launchip' => 'privacy:metadata:gns3labmanager:launchip',
        ], 'privacy:metadata:gns3labmanager');
        $collection->add_database_table('gns3lab_labs', [
            'name' => 'privacy:metadata:gns3lab_labs:name',
            'usercreated' => 'privacy:metadata:gns3lab_labs:usercreated',
            'usermodified' => 'privacy:metadata:gns3lab_labs:usermodified',
            'timecreated' => 'privacy:metadata:gns3lab_labs:timecreated',
            'timemodified' => 'privacy:metadata:gns3lab_labs:timemodified',
        ], 'privacy:metadata:gns3lab_labs');
        $collection->add_database_table('gns3lab_lab_versions', [
            'version' => 'privacy:metadata:gns3lab_lab_versions:version',
            'usermodified' => 'privacy:metadata:gns3lab_lab_versions:usermodified',
            'timemodified' => 'privacy:metadata:gns3lab_lab_versions:timemodified',
        ], 'privacy:metadata:gns3lab_lab_versions');
        $collection->add_database_table('gns3lab_reveal', [
            'gns3labid' => 'privacy:metadata:gns3lab_reveal:gns3labid',
            'userid' => 'privacy:metadata:gns3lab_reveal:userid',
            'nodeid' => 'privacy:metadata:gns3lab_reveal:nodeid',
            'kind' => 'privacy:metadata:gns3lab_reveal:kind',
            'item' => 'privacy:metadata:gns3lab_reveal:item',
            'timecreated' => 'privacy:metadata:gns3lab_reveal:timecreated',
        ], 'privacy:metadata:gns3lab_reveal');
        $collection->add_database_table('gns3lab_seat', [
            'gns3labid' => 'privacy:metadata:gns3lab_seat:gns3labid',
            'userid' => 'privacy:metadata:gns3lab_seat:userid',
            'sessionkey' => 'privacy:metadata:gns3lab_seat:sessionkey',
            'tabid' => 'privacy:metadata:gns3lab_seat:tabid',
            'timeclaimed' => 'privacy:metadata:gns3lab_seat:timeclaimed',
            'timemodified' => 'privacy:metadata:gns3lab_seat:timemodified',
            'timeidlechecked' => 'privacy:metadata:gns3lab_seat:timeidlechecked',
        ], 'privacy:metadata:gns3lab_seat');
        $collection->add_database_table('gns3lab_check_runs', [
            'gns3labid' => 'privacy:metadata:gns3lab_check_runs:gns3labid',
            'userid' => 'privacy:metadata:gns3lab_check_runs:userid',
            'requestedby' => 'privacy:metadata:gns3lab_check_runs:requestedby',
            'status' => 'privacy:metadata:gns3lab_check_runs:status',
            'mark' => 'privacy:metadata:gns3lab_check_runs:mark',
            'timecreated' => 'privacy:metadata:gns3lab_check_runs:timecreated',
        ], 'privacy:metadata:gns3lab_check_runs');
        $collection->add_database_table('gns3lab_purges', [
            'instanceid' => 'privacy:metadata:gns3lab_purges:instanceid',
            'userid' => 'privacy:metadata:gns3lab_purges:userid',
            'timecreated' => 'privacy:metadata:gns3lab_purges:timecreated',
        ], 'privacy:metadata:gns3lab_purges');
        return $collection;
    }

    /**
     * The system context, if the user created or changed a lab of the library, and the activities in which the user
     * has uncovered something on the scheme or holds (or held) the seat.
     *
     * @param int $userid user id
     * @return contextlist
     */
    public static function get_contexts_for_userid(int $userid): contextlist {
        $contextlist = new contextlist();
        if (self::lab_ids($userid)) {
            $contextlist->add_system_context();
        }
        $contextlist->add_from_sql(
            'SELECT c.id
               FROM {context} c
               JOIN {course_modules} cm ON cm.id = c.instanceid AND c.contextlevel = :contextlevel
               JOIN {modules} m ON m.id = cm.module AND m.name = :modname
               JOIN {gns3lab_reveal} r ON r.gns3labid = cm.instance
              WHERE r.userid = :userid
             UNION
             SELECT c2.id
               FROM {context} c2
               JOIN {course_modules} cm2 ON cm2.id = c2.instanceid AND c2.contextlevel = :contextlevel2
               JOIN {modules} m2 ON m2.id = cm2.module AND m2.name = :modname2
               JOIN {gns3lab_seat} s ON s.gns3labid = cm2.instance
              WHERE s.userid = :userid2
             UNION
             SELECT c3.id
               FROM {context} c3
               JOIN {course_modules} cm3 ON cm3.id = c3.instanceid AND c3.contextlevel = :contextlevel3
               JOIN {modules} m3 ON m3.id = cm3.module AND m3.name = :modname3
               JOIN {gns3lab_check_runs} k ON k.gns3labid = cm3.instance
              WHERE k.userid = :userid3',
            [
                'contextlevel' => CONTEXT_MODULE, 'modname' => 'gns3lab', 'userid' => $userid,
                'contextlevel2' => CONTEXT_MODULE, 'modname2' => 'gns3lab', 'userid2' => $userid,
                'contextlevel3' => CONTEXT_MODULE, 'modname3' => 'gns3lab', 'userid3' => $userid,
            ]
        );
        return $contextlist;
    }

    /**
     * Users who created or changed labs, in the system context; users who uncovered something, in an activity.
     *
     * @param userlist $userlist the userlist to fill
     */
    public static function get_users_in_context(userlist $userlist) {
        $context = $userlist->get_context();
        if ($context->contextlevel == CONTEXT_MODULE) {
            $userlist->add_from_sql(
                'userid',
                'SELECT r.userid
                   FROM {course_modules} cm
                   JOIN {modules} m ON m.id = cm.module AND m.name = :modname
                   JOIN {gns3lab_reveal} r ON r.gns3labid = cm.instance
                  WHERE cm.id = :cmid',
                ['modname' => 'gns3lab', 'cmid' => $context->instanceid]
            );
            $userlist->add_from_sql(
                'userid',
                'SELECT s.userid
                   FROM {course_modules} cm
                   JOIN {modules} m ON m.id = cm.module AND m.name = :modname
                   JOIN {gns3lab_seat} s ON s.gns3labid = cm.instance
                  WHERE cm.id = :cmid',
                ['modname' => 'gns3lab', 'cmid' => $context->instanceid]
            );
            $userlist->add_from_sql(
                'userid',
                'SELECT k.userid
                   FROM {course_modules} cm
                   JOIN {modules} m ON m.id = cm.module AND m.name = :modname
                   JOIN {gns3lab_check_runs} k ON k.gns3labid = cm.instance
                  WHERE cm.id = :cmid',
                ['modname' => 'gns3lab', 'cmid' => $context->instanceid]
            );
            return;
        }
        if ($context->contextlevel != CONTEXT_SYSTEM) {
            return;
        }
        $userlist->add_from_sql('usercreated', 'SELECT usercreated FROM {gns3lab_labs}', []);
        $userlist->add_from_sql('usermodified', 'SELECT usermodified FROM {gns3lab_labs}', []);
        $userlist->add_from_sql('usermodified', 'SELECT usermodified FROM {gns3lab_lab_versions}', []);
    }

    /**
     * Exports the labs the user created or changed and what the user uncovered in each activity.
     *
     * @param approved_contextlist $contextlist approved contexts
     */
    public static function export_user_data(approved_contextlist $contextlist) {
        $userid = (int) $contextlist->get_user()->id;
        foreach ($contextlist->get_contexts() as $context) {
            if ($context->contextlevel == CONTEXT_SYSTEM) {
                self::export_labs($userid);
            } else if ($context->contextlevel == CONTEXT_MODULE) {
                self::export_reveal($userid, $context);
                self::export_check_runs($userid, $context);
            }
        }
    }

    /**
     * Exports what the user uncovered on the scheme of an activity.
     *
     * @param int $userid user id
     * @param \context $context module context
     */
    protected static function export_reveal(int $userid, \context $context): void {
        global $DB;

        $labid = self::instance_of($context);
        $items = [];
        foreach ($DB->get_records('gns3lab_reveal', ['gns3labid' => $labid, 'userid' => $userid], 'id') as $row) {
            $items[] = [
                'kind' => $row->kind,
                'node' => $row->nodeid,
                'item' => $row->item,
                'timecreated' => transform::datetime($row->timecreated),
            ];
        }
        if ($items) {
            writer::with_context($context)->export_data(
                [get_string('privacy:reveal', 'gns3lab')],
                (object) ['uncovered' => $items]
            );
        }
    }

    /**
     * Exports the auto-check runs of the user in an activity.
     *
     * @param int $userid user id
     * @param \context $context module context
     */
    protected static function export_check_runs(int $userid, \context $context): void {
        $runs = [];
        foreach (array_reverse(check_runs::rows(self::instance_of($context), $userid)) as $row) {
            $runs[] = [
                'run' => $row->runid,
                'status' => $row->status,
                'outcome' => $row->outcome,
                'mark' => $row->mark,
                'critical' => (int) $row->critical,
                'major' => (int) $row->major,
                'minor' => (int) $row->minor,
                'note' => (int) $row->note,
                'requestedbyyou' => transform::yesno((int) $row->requestedby === $userid),
                'timecreated' => transform::datetime($row->timecreated),
                'timefinished' => $row->timefinished ? transform::datetime($row->timefinished) : '',
            ];
        }
        if ($runs) {
            writer::with_context($context)->export_data([get_string('privacy:checkruns', 'gns3lab')], (object) ['runs' => $runs]);
        }
    }

    /**
     * Exports the labs the user created or changed.
     *
     * @param int $userid user id
     */
    protected static function export_labs(int $userid): void {
        global $DB;

        $system = \context_system::instance();
        if (!($ids = self::lab_ids($userid))) {
            return;
        }
        $labs = [];
        foreach ($DB->get_records_list('gns3lab_labs', 'id', $ids, 'name') as $lab) {
            $labs[] = [
                'name' => format_string($lab->name, true, ['context' => $system]),
                'createdbyyou' => transform::yesno($lab->usercreated == $userid),
                'timecreated' => transform::datetime($lab->timecreated),
                'timemodified' => transform::datetime($lab->timemodified),
            ];
        }
        writer::with_context($system)->export_data([get_string('library', 'gns3lab')], (object) ['labs' => $labs]);
    }

    /**
     * Hands all labs over to the main administrator (the labs are shared and stay in the library) or, in an activity,
     * deletes what everyone uncovered there.
     *
     * @param \context $context the context
     */
    public static function delete_data_for_all_users_in_context(\context $context) {
        global $DB;

        if ($context->contextlevel == CONTEXT_MODULE) {
            reveal::delete(self::instance_of($context));
            seat::delete(self::instance_of($context));
            check_runs::delete(self::instance_of($context));
            self::purge_in($context, 0);
            return;
        }
        if ($context->contextlevel != CONTEXT_SYSTEM) {
            return;
        }
        $adminid = get_admin()->id;
        $DB->set_field('gns3lab_labs', 'usercreated', $adminid);
        $DB->set_field('gns3lab_labs', 'usermodified', $adminid);
        $DB->set_field('gns3lab_lab_versions', 'usermodified', $adminid);
    }

    /**
     * Hands the user's labs over to the main administrator and deletes what the user uncovered in the activities.
     *
     * @param approved_contextlist $contextlist approved contexts
     */
    public static function delete_data_for_user(approved_contextlist $contextlist) {
        $userid = (int) $contextlist->get_user()->id;
        foreach ($contextlist->get_contexts() as $context) {
            if ($context->contextlevel == CONTEXT_SYSTEM) {
                self::hand_over([$userid]);
                // Everything of the user on the lab manager, the authoring projects included.
                purges::queue(0, $userid);
            } else if ($context->contextlevel == CONTEXT_MODULE) {
                reveal::delete(self::instance_of($context), [$userid]);
                seat::delete(self::instance_of($context), [$userid]);
                check_runs::delete(self::instance_of($context), [$userid]);
                self::purge_in($context, $userid);
            }
        }
    }

    /**
     * Hands the users' labs over to the main administrator and deletes what they uncovered in the activity.
     *
     * @param approved_userlist $userlist approved users
     */
    public static function delete_data_for_users(approved_userlist $userlist) {
        $context = $userlist->get_context();
        $userids = array_map('intval', $userlist->get_userids());
        if ($context->contextlevel == CONTEXT_SYSTEM) {
            self::hand_over($userids);
            foreach ($userids as $userid) {
                purges::queue(0, $userid);
            }
        } else if ($context->contextlevel == CONTEXT_MODULE) {
            reveal::delete(self::instance_of($context), $userids);
            seat::delete(self::instance_of($context), $userids);
            check_runs::delete(self::instance_of($context), $userids);
            foreach ($userids as $userid) {
                self::purge_in($context, $userid);
            }
        }
    }

    /**
     * Queues the deletion of work on the lab manager in one activity: of one user, or of everyone with 0.
     *
     * Nothing is queued when the course module is already gone: a request without the activity would reach all the
     * user's work on the site. Deleting the activity itself has queued its request already (gns3lab_delete_instance).
     *
     * @param \context $context module context
     * @param int $userid user id, 0 for all users of the activity
     */
    protected static function purge_in(\context $context, int $userid): void {
        $instanceid = self::instance_of($context);
        if ($instanceid > 0) {
            purges::queue($instanceid, $userid);
        }
    }

    /**
     * The activity of a module context.
     *
     * @param \context $context module context
     * @return int gns3lab id, 0 if the course module is gone
     */
    protected static function instance_of(\context $context): int {
        global $DB;

        return (int) $DB->get_field('course_modules', 'instance', ['id' => $context->instanceid]);
    }

    /**
     * Labs the user created or changed, or of which the user changed a version.
     *
     * @param int $userid user id
     * @return int[]
     */
    protected static function lab_ids(int $userid): array {
        global $DB;

        return array_map('intval', $DB->get_fieldset_sql(
            'SELECT id FROM {gns3lab_labs} WHERE usercreated = :u1 OR usermodified = :u2
             UNION
             SELECT labid FROM {gns3lab_lab_versions} WHERE usermodified = :u3',
            ['u1' => $userid, 'u2' => $userid, 'u3' => $userid]
        ));
    }

    /**
     * Replaces the users in the lab library by the main administrator.
     *
     * @param int[] $userids users
     */
    protected static function hand_over(array $userids): void {
        global $DB;

        if (!$userids) {
            return;
        }
        $adminid = get_admin()->id;
        [$insql, $params] = $DB->get_in_or_equal($userids, SQL_PARAMS_NAMED);
        $fields = ['gns3lab_labs' => ['usercreated', 'usermodified'], 'gns3lab_lab_versions' => ['usermodified']];
        foreach ($fields as $table => $tablefields) {
            foreach ($tablefields as $field) {
                $DB->set_field_select($table, $field, $adminid, "{$field} {$insql}", $params);
            }
        }
    }
}
