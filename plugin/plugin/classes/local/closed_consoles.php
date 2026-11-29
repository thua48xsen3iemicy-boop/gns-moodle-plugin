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
 * Nodes closed to students (lab_definition::NOCONSOLE) by the hash of the lab manager (lab_def).
 *
 * A session runs the definition it was started with, and get_console_ticket finds its closed nodes by its lab_def. The
 * versions of the library may be gone by then: the activity turned to another lab and the old one was deleted. So every
 * publication adds its closed nodes here, and nothing deletes them: names of nodes, no user data. A hash that is not here
 * has never been published by this site.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class closed_consoles {
    /** Table. */
    private const TABLE = 'gns3lab_closed_consoles';

    /**
     * Adds the closed nodes of a published definition to those of its hash.
     *
     * @param string $labdef lab_def of the definition
     * @param string[] $names names of its closed nodes, maybe none
     * @throws \moodle_exception publishbusy when another publication of the hash holds it too long
     */
    public static function remember(string $labdef, array $names): void {
        $labdef = self::key($labdef);
        // Labs that differ for the plugin may have the same hash: their publications hold different locks of the library,
        // and without this one the later write would lose the nodes the earlier one added (or both would insert the row).
        $lock = \core\lock\lock_config::get_lock_factory('mod_gns3lab_closed_consoles')->get_lock('labdef-' . sha1($labdef), 10);
        if (!$lock) {
            throw new \moodle_exception('publishbusy', 'gns3lab');
        }
        try {
            self::merge($labdef, $names);
        } finally {
            $lock->release();
        }
    }

    /**
     * Adds names to the row of the hash while the lock of the hash is held.
     *
     * @param string $labdef hash as the table keeps it
     * @param string[] $names names of closed nodes
     */
    private static function merge(string $labdef, array $names): void {
        global $DB;

        $record = $DB->get_record(self::TABLE, ['labdef' => $labdef]);
        if ($record) {
            $known = self::decode($record->nodes);
            $merged = array_values(array_unique(array_merge($known, $names)));
            if ($merged !== $known) {
                $DB->update_record(self::TABLE, (object) [
                    'id' => $record->id, 'nodes' => json_encode($merged), 'timemodified' => time(),
                ]);
            }
            return;
        }
        $DB->insert_record(self::TABLE, (object) [
            'labdef' => $labdef, 'nodes' => json_encode(array_values(array_unique($names))), 'timemodified' => time(),
        ]);
    }

    /**
     * Names of the nodes closed in any definition published with this hash.
     *
     * @param string $labdef lab_def of a session
     * @return string[]|null null when the hash is unknown: what is closed cannot be told
     */
    public static function names(string $labdef): ?array {
        global $DB;

        $nodes = $DB->get_field(self::TABLE, 'nodes', ['labdef' => self::key($labdef)]);
        return $nodes === false ? null : self::decode($nodes);
    }

    /**
     * The hash as gns3lab_lab_versions.labdef keeps it.
     *
     * @param string $labdef lab_def
     * @return string
     */
    private static function key(string $labdef): string {
        return \core_text::substr($labdef, 0, 80);
    }

    /**
     * Names from the stored JSON.
     *
     * @param mixed $json stored list
     * @return string[]
     */
    private static function decode(mixed $json): array {
        $names = is_string($json) ? json_decode($json, true) : null;
        return is_array($names) ? array_values(array_filter($names, 'is_string')) : [];
    }
}
