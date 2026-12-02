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

use core_tag_tag;

/**
 * Site lab library: labs, their versions and the lab author role.
 *
 * A lab has at most one draft, which the editor saves freely, and frozen published versions. Publishing asks
 * the lab manager to check the definition and keeps the hash it returns (lab_def). An activity points to one
 * published version, so a new version never changes a running course until the teacher picks it.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class lab_library {
    /** Short name of the lab author role. */
    public const AUTHOR_ROLE = 'gns3labauthor';

    /** Tag area item type. */
    public const TAG_ITEMTYPE = 'gns3lab_labs';

    /** Draft status of a version. */
    public const DRAFT = 'draft';

    /** Published status of a version. */
    public const PUBLISHED = 'published';

    /** Key of the library in the primary navigation. */
    public const NAV_KEY = 'gns3lablibrary';

    /**
     * Creates the lab author role (system level, may manage the lab library) unless it exists.
     *
     * Runs on install and upgrade, before core refreshes the capabilities, so it refreshes them itself.
     */
    public static function create_author_role(): void {
        global $DB;

        update_capabilities('mod_gns3lab');
        $roleid = $DB->get_field('role', 'id', ['shortname' => self::AUTHOR_ROLE]);
        if (!$roleid) {
            $roleid = create_role(
                get_string('labauthorrole', 'gns3lab'),
                self::AUTHOR_ROLE,
                get_string('labauthorrole_desc', 'gns3lab')
            );
            set_role_contextlevels($roleid, [CONTEXT_SYSTEM]);
        }
        assign_capability('mod/gns3lab:managelabs', CAP_ALLOW, $roleid, \context_system::instance()->id, true);
    }

    /**
     * Sets up a page of the library for lab authors, after require_login(): capability, context and navigation.
     *
     * @param \core\url $url page URL
     * @param string $layout page layout
     * @return \context_system
     */
    public static function setup_page(\core\url $url, string $layout = 'standard'): \context_system {
        global $PAGE;

        $context = self::context();
        require_capability('mod/gns3lab:managelabs', $context);
        $PAGE->set_context($context);
        $PAGE->set_url($url);
        $PAGE->set_pagelayout($layout);
        $PAGE->set_title(get_string('library', 'gns3lab'));
        $PAGE->set_heading(get_string('library', 'gns3lab'));
        $PAGE->set_primary_active_tab(self::NAV_KEY);
        $PAGE->navbar->add(get_string('library', 'gns3lab'), new \core\url('/mod/gns3lab/library.php'));
        return $context;
    }

    /**
     * Context of the library: labs belong to the site.
     *
     * @return \context_system
     */
    public static function context(): \context_system {
        return \context_system::instance();
    }

    /**
     * Creates a lab with an empty draft.
     *
     * @param \stdClass $data name, description, descriptionformat, tags (optional)
     * @return int lab id
     */
    public static function create_lab(\stdClass $data): int {
        global $DB, $USER;

        $now = time();
        $labid = $DB->insert_record('gns3lab_labs', (object) [
            'name' => trim($data->name),
            'description' => $data->description ?? '',
            'descriptionformat' => (int) ($data->descriptionformat ?? FORMAT_HTML),
            'usercreated' => $USER->id,
            'usermodified' => $USER->id,
            'timecreated' => $now,
            'timemodified' => $now,
        ]);
        if (isset($data->tags)) {
            core_tag_tag::set_item_tags('mod_gns3lab', self::TAG_ITEMTYPE, $labid, self::context(), $data->tags);
        }
        self::save_draft($labid, lab_definition::empty(lab_definition::title($data->name)));
        return $labid;
    }

    /**
     * Updates the name, the description and the tags of a lab.
     *
     * @param \stdClass $data id, name, description, descriptionformat, tags (optional)
     */
    public static function update_lab(\stdClass $data): void {
        global $DB, $USER;

        $lab = self::get_lab((int) $data->id);
        $DB->update_record('gns3lab_labs', (object) [
            'id' => $lab->id,
            'name' => trim($data->name),
            'description' => $data->description ?? '',
            'descriptionformat' => (int) ($data->descriptionformat ?? FORMAT_HTML),
            'usermodified' => $USER->id,
            'timemodified' => time(),
        ]);
        if (isset($data->tags)) {
            core_tag_tag::set_item_tags('mod_gns3lab', self::TAG_ITEMTYPE, $lab->id, self::context(), $data->tags);
        }
    }

    /**
     * Deletes a lab that no activity uses.
     *
     * @param int $labid lab id
     * @throws \moodle_exception labinuse
     */
    public static function delete_lab(int $labid): void {
        global $DB;

        $lab = self::get_lab($labid);
        if (self::usage([$lab->id])[$lab->id] ?? 0) {
            throw new \moodle_exception('labinuse', 'gns3lab');
        }
        $transaction = $DB->start_delegated_transaction();
        core_tag_tag::remove_all_item_tags('mod_gns3lab', self::TAG_ITEMTYPE, $lab->id);
        $DB->delete_records('gns3lab_lab_versions', ['labid' => $lab->id]);
        $DB->delete_records('gns3lab_labs', ['id' => $lab->id]);
        // The authors' projects of the lab live on the lab manager (manager CONTRACTS 2.10).
        purges::queue(0, 0, (int) $lab->id);
        $transaction->allow_commit();
    }

    /**
     * A lab.
     *
     * @param int $labid lab id
     * @return \stdClass
     */
    public static function get_lab(int $labid): \stdClass {
        global $DB;
        return $DB->get_record('gns3lab_labs', ['id' => $labid], '*', MUST_EXIST);
    }

    /**
     * A version of a lab.
     *
     * @param int $versionid version id
     * @return \stdClass
     */
    public static function get_version(int $versionid): \stdClass {
        global $DB;
        return $DB->get_record('gns3lab_lab_versions', ['id' => $versionid], '*', MUST_EXIST);
    }

    /**
     * The version the editor opens: the draft, or else the last published version.
     *
     * @param int $labid lab id
     * @return \stdClass|null
     */
    public static function latest_version(int $labid): ?\stdClass {
        global $DB;

        $versions = $DB->get_records('gns3lab_lab_versions', ['labid' => $labid], 'version DESC', '*', 0, 1);
        return $versions ? reset($versions) : null;
    }

    /**
     * The last published version of a lab.
     *
     * @param int $labid lab id
     * @return \stdClass|null
     */
    public static function last_published(int $labid): ?\stdClass {
        global $DB;

        $versions = $DB->get_records(
            'gns3lab_lab_versions',
            ['labid' => $labid, 'status' => self::PUBLISHED],
            'version DESC',
            '*',
            0,
            1
        );
        return $versions ? reset($versions) : null;
    }

    /**
     * Saves the draft of a lab, creating it after the last published version if there is none.
     *
     * @param int $labid lab id
     * @param array $def clean definition
     * @param string|null $expecteddefinition compare the current draft before applying captured images
     * @return \stdClass the draft
     */
    public static function save_draft(int $labid, array $def, ?string $expecteddefinition = null): \stdClass {
        $lock = \core\lock\lock_config::get_lock_factory('mod_gns3lab_library')->get_lock('lab-' . $labid, 10);
        if (!$lock) {
            throw new \moodle_exception('authoringdraftconflict', 'gns3lab');
        }
        try {
            if ($expecteddefinition !== null) {
                $current = self::latest_version($labid);
                if (!$current || $current->status !== self::DRAFT || $current->definition !== $expecteddefinition) {
                    throw new \moodle_exception('authoringdraftconflict', 'gns3lab');
                }
            }
            return self::write_draft($labid, $def);
        } finally {
            $lock->release();
        }
    }

    /** Writes a draft while the library lock is held. */
    private static function write_draft(int $labid, array $def): \stdClass {
        $lock = self::image_inventory_lock();
        try {
            $withdrawn = self::withdrawn_images();
            foreach ($def['nodes'] as $node) {
                if (isset($withdrawn[$node['image']])) {
                    throw new \moodle_exception('imagewithdrawn', 'gns3lab', '', $node['image']);
                }
            }
            return self::store_draft($labid, $def);
        } finally {
            $lock->release();
        }
    }

    /** Serialize draft writes and the inventory that authorizes image collection. */
    public static function image_inventory_lock(): \core\lock\lock {
        $lock = \core\lock\lock_config::get_lock_factory('mod_gns3lab_library')->get_lock('image-inventory', 30);
        if (!$lock) {
            throw new \moodle_exception('authoringdraftconflict', 'gns3lab');
        }
        return $lock;
    }

    /** Read past withdrawals under the inventory lock, bypassing request-local config caches. */
    public static function withdrawn_images(): array {
        global $DB;
        $value = $DB->get_field('config_plugins', 'value', ['plugin' => 'gns3lab', 'name' => 'withdrawnimages']);
        return json_decode($value ?: '{}', true, 512, JSON_THROW_ON_ERROR);
    }

    /** Store the definition under both the lab and image inventory locks. */
    private static function store_draft(int $labid, array $def): \stdClass {
        global $DB, $USER;

        $now = time();
        $latest = self::latest_version($labid);
        if ($latest && $latest->status === self::DRAFT) {
            $latest->definition = lab_definition::to_json($def);
            $latest->usermodified = $USER->id;
            $latest->timemodified = $now;
            $DB->update_record('gns3lab_lab_versions', $latest);
            $draft = $latest;
        } else {
            $draft = (object) [
                'labid' => $labid,
                'version' => $latest ? $latest->version + 1 : 1,
                'status' => self::DRAFT,
                'definition' => lab_definition::to_json($def),
                'labdef' => null,
                'usermodified' => $USER->id,
                'timecreated' => $now,
                'timemodified' => $now,
            ];
            $draft->id = $DB->insert_record('gns3lab_lab_versions', $draft);
        }
        $DB->set_field('gns3lab_labs', 'timemodified', $now, ['id' => $labid]);
        return $draft;
    }

    /**
     * Publishes a definition: the lab manager checks it, then the draft becomes a frozen version.
     *
     * If the lab manager finds problems, manager_exception lab_invalid carries them in details->problems and
     * the draft is saved anyway. Publishing what the last published version already has publishes nothing; a change the
     * lab manager does not see (icons, texts and boxes on the scheme) still makes a new version.
     *
     * @param int $labid lab id
     * @param array $def clean definition
     * @return \stdClass the published version
     */
    public static function publish(int $labid, array $def): \stdClass {
        $lock = \core\lock\lock_config::get_lock_factory('mod_gns3lab_library')->get_lock('lab-' . $labid, 10);
        if (!$lock) {
            throw new \moodle_exception('authoringdraftconflict', 'gns3lab');
        }
        try {
            return self::write_published($labid, $def);
        } finally {
            $lock->release();
        }
    }

    /** Publishes while holding the same lock as draft saves and capture application. */
    private static function write_published(int $labid, array $def): \stdClass {
        global $DB;

        $lab = self::get_lab($labid);
        $def['title'] = lab_definition::title($lab->name);
        $client = \core\di::get(manager_client::class);
        // The draft is saved as the author has it, also when the lab manager refuses it below.
        $draft = self::write_draft($lab->id, $def);
        if ($client->has_feature('activity-checks')) {
            // The checks belong to the course activities now (docs/autochecks.md §12): a new version goes without them.
            // Only the published copy loses them: a refused publication must not take them from the draft.
            $def = lab_definition::without_checks($def);
        }
        $result = $client->validate_lab($def);
        $draft->definition = lab_definition::to_json($def);
        // Before the version is published: a session of it must find its closed consoles even after the lab is deleted.
        closed_consoles::remember($result->lab_def, lab_definition::closed_names($def));

        $last = self::last_published($lab->id);
        if ($last && $last->labdef === $result->lab_def && $last->definition === $draft->definition) {
            $DB->delete_records('gns3lab_lab_versions', ['id' => $draft->id]);
            return $last;
        }
        $draft->status = self::PUBLISHED;
        $draft->labdef = \core_text::substr($result->lab_def, 0, 80);
        $draft->memorymb = max(0, (int) ($result->resources->memory_mb ?? 0));
        $draft->cores = max(0, (int) ($result->resources->cores ?? 0));
        $draft->timepublished = time();
        $DB->update_record('gns3lab_lab_versions', $draft);
        return $draft;
    }

    /**
     * Labs of the library with their tags, versions and course usage.
     *
     * @param string $tag only labs with this tag, empty for all
     * @return \stdClass[] labs with tags, draft, published, usage count, visible course names and a hidden courses flag
     */
    public static function list_labs(string $tag = ''): array {
        global $DB;

        $labs = $DB->get_records('gns3lab_labs', null, 'name ASC, id ASC');
        if (!$labs) {
            return [];
        }
        $tags = core_tag_tag::get_items_tags('mod_gns3lab', self::TAG_ITEMTYPE, array_keys($labs));
        $usage = self::usage_by_course(array_keys($labs));
        $courseids = [];
        foreach ($usage as $counts) {
            foreach (array_keys($counts) as $courseid) {
                $courseids[$courseid] = $courseid;
            }
        }
        $coursenames = self::visible_course_names($courseids);
        $versions = $DB->get_records(
            'gns3lab_lab_versions',
            null,
            'version ASC',
            'id, labid, version, status, timemodified, timepublished'
        );
        foreach ($labs as $lab) {
            $lab->tags = array_values(array_map(fn($t) => $t->get_display_name(false), $tags[$lab->id] ?? []));
            $lab->draft = null;
            $lab->published = null;
            $counts = $usage[$lab->id] ?? [];
            $lab->usage = array_sum($counts);
            $lab->usagecourses = [];
            foreach (array_keys(array_intersect_key($counts, $coursenames)) as $courseid) {
                $lab->usagecourses[] = $coursenames[$courseid];
            }
            $lab->usagehiddencourses = count($lab->usagecourses) < count($counts);
            \core_collator::asort($lab->usagecourses);
            $lab->usagecourses = array_values($lab->usagecourses);
        }
        foreach ($versions as $version) {
            if (isset($labs[$version->labid])) {
                $labs[$version->labid]->{$version->status === self::DRAFT ? 'draft' : 'published'} = $version;
            }
        }
        if ($tag !== '') {
            $labs = array_filter($labs, fn($lab) => in_array(\core_text::strtolower($tag), array_map(
                fn($t) => \core_text::strtolower($t),
                $lab->tags
            ), true));
        }
        return array_values($labs);
    }

    /**
     * Number of activities that use a version of each lab.
     *
     * @param int[] $labids lab ids
     * @return array<int, int> lab id => activities
     */
    public static function usage(array $labids): array {
        return array_map('array_sum', self::usage_by_course($labids));
    }

    /**
     * Counts activities per lab and course, across all versions of the same lab.
     *
     * @param int[] $labids lab ids
     * @return array<int, array<int, int>> lab id => course id => activities
     */
    private static function usage_by_course(array $labids): array {
        global $DB;

        if (!$labids) {
            return [];
        }
        [$insql, $params] = $DB->get_in_or_equal($labids);
        $records = $DB->get_recordset_sql(
            "SELECT v.labid, g.course, COUNT(g.id) AS activitycount
               FROM {gns3lab_lab_versions} v
               JOIN {gns3lab} g ON g.labversionid = v.id
              WHERE v.labid $insql
           GROUP BY v.labid, g.course",
            $params
        );
        $usage = [];
        foreach ($records as $record) {
            $usage[$record->labid][$record->course] = (int) $record->activitycount;
        }
        $records->close();
        return $usage;
    }

    /**
     * Plain-text course names that the current user can see in Moodle.
     *
     * @param int[] $courseids course ids
     * @return array<int, string> course id => name
     */
    private static function visible_course_names(array $courseids): array {
        global $DB;

        if (!$courseids) {
            return [];
        }
        [$insql, $params] = $DB->get_in_or_equal($courseids, SQL_PARAMS_NAMED);
        $contextfields = \context_helper::get_preload_record_columns_sql('ctx');
        $courses = $DB->get_records_sql(
            "SELECT c.id, c.category, c.visible, c.fullname, c.shortname, $contextfields
               FROM {course} c
          LEFT JOIN {context} ctx ON ctx.instanceid = c.id AND ctx.contextlevel = :contextlevel
              WHERE c.id $insql",
            $params + ['contextlevel' => CONTEXT_COURSE]
        );
        $names = [];
        foreach ($courses as $course) {
            \context_helper::preload_from_record($course);
            if (\core_course_category::can_view_course_info($course)) {
                $name = format_string(get_course_display_name_for_list($course), true, [
                    'context' => \context_course::instance($course->id),
                ]);
                $names[$course->id] = html_entity_decode(strip_tags($name), ENT_QUOTES | ENT_HTML5, 'UTF-8');
            }
        }
        return $names;
    }

    /**
     * What an activity runs: its published library version or its reference lab on the manager.
     *
     * @param \stdClass $instance gns3lab record
     * @return string|array|null lab_ref, lab definition, or null if the activity has no lab
     */
    public static function activity_lab(\stdClass $instance): string|array|null {
        global $DB;

        if (!empty($instance->labversionid)) {
            $json = $DB->get_field(
                'gns3lab_lab_versions',
                'definition',
                ['id' => $instance->labversionid, 'status' => self::PUBLISHED]
            );
            return $json === false ? null : lab_definition::decode($json);
        }
        $labref = trim((string) ($instance->labref ?? ''));
        return $labref === '' ? null : $labref;
    }

    /**
     * Whether a version is published: only a published version can be chosen in an activity.
     *
     * @param int $versionid version id
     * @return bool
     */
    public static function is_published(int $versionid): bool {
        global $DB;

        return $versionid > 0 && $DB->record_exists('gns3lab_lab_versions', ['id' => $versionid, 'status' => self::PUBLISHED]);
    }

    /**
     * Labs of a user: the ones they created or edited a version of.
     *
     * @param int $userid user id
     * @return array<int, int> lab id => position, for isset() lookups
     */
    public static function user_lab_ids(int $userid): array {
        global $DB;

        if ($userid <= 0) {
            return [];
        }
        return array_flip(array_map('intval', $DB->get_fieldset_sql(
            "SELECT id FROM {gns3lab_labs} WHERE usercreated = :creator
              UNION
             SELECT labid FROM {gns3lab_lab_versions} WHERE usermodified = :editor",
            ['creator' => $userid, 'editor' => $userid]
        )));
    }

    /**
     * Labs for the activity form, in groups: the user's own labs, labs already used in the course, labs of other authors.
     *
     * A lab is offered once, at its latest published version; the version the activity already runs stays in the
     * menu too, so editing the activity never changes its lab silently. A lab of the user is never repeated in the
     * course group. Within a group the most recently published lab comes first.
     *
     * @param int $userid the teacher: their labs are the ones they created or edited
     * @param int $courseid course of the activity
     * @param int $currentversionid version the activity runs now, 0 for none
     * @return array<string, array<int, string>> group => (version id => label); groups mine, course, others, empty ones left out
     */
    public static function activity_menu(int $userid, int $courseid, int $currentversionid = 0): array {
        global $DB;

        $rows = $DB->get_records_sql(
            "SELECT v.id, v.labid, v.version, v.timepublished, l.name, l.usercreated
               FROM {gns3lab_lab_versions} v
               JOIN {gns3lab_labs} l ON l.id = v.labid
              WHERE v.status = :status
           ORDER BY v.version DESC",
            ['status' => self::PUBLISHED]
        );
        $latest = [];
        $current = null;
        foreach ($rows as $row) {
            $latest[$row->labid] ??= $row;
            if ((int) $row->id === $currentversionid) {
                $current = $row;
            }
        }
        if (!$latest) {
            return [];
        }

        $mine = self::user_lab_ids($userid);
        $incourse = array_flip(array_map('intval', $DB->get_fieldset_sql(
            "SELECT DISTINCT v.labid
               FROM {gns3lab} g
               JOIN {gns3lab_lab_versions} v ON v.id = g.labversionid
              WHERE g.course = :course",
            ['course' => $courseid]
        )));

        uasort($latest, fn($a, $b) => [(int) $b->timepublished, $a->name, (int) $a->labid]
            <=> [(int) $a->timepublished, $b->name, (int) $b->labid]);
        $authorids = array_filter(array_map(fn($row) => (int) $row->usercreated, array_values($latest)));
        $authors = $authorids ? $DB->get_records_list(
            'user',
            'id',
            array_unique($authorids),
            '',
            'id, ' . implode(', ', \core_user\fields::get_name_fields())
        ) : [];

        $groups = ['mine' => [], 'course' => [], 'others' => []];
        foreach ($latest as $labid => $row) {
            $group = isset($mine[$labid]) ? 'mine' : (isset($incourse[$labid]) ? 'course' : 'others');
            $author = $group !== 'mine' && isset($authors[$row->usercreated]) ? fullname($authors[$row->usercreated]) : '';
            $groups[$group][(int) $row->id] = self::menu_label($row, $author);
            if ($current && (int) $current->labid === (int) $labid && (int) $current->id !== (int) $row->id) {
                $groups[$group][(int) $current->id] = get_string('labversioncurrent', 'gns3lab', self::menu_label($current, ''));
            }
        }
        return array_filter($groups);
    }

    /**
     * Label of a published version in the activity form: name, version, author when given, date of publication.
     *
     * @param \stdClass $row version with name and timepublished
     * @param string $author full name of the author, empty to leave it out
     * @return string
     */
    private static function menu_label(\stdClass $row, string $author): string {
        $parts = [
            format_string($row->name, true, ['context' => self::context()]),
            get_string('labversionshort', 'gns3lab', $row->version),
        ];
        if ($author !== '') {
            $parts[] = $author;
        }
        if ((int) $row->timepublished > 0) {
            $parts[] = userdate((int) $row->timepublished, get_string('strftimedatefullshort', 'langconfig'));
        }
        return implode(' · ', $parts);
    }
}
