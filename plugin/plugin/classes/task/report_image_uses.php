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


namespace mod_gns3lab\task;

use mod_gns3lab\local\lab_library;
use mod_gns3lab\local\manager_client;

/**
 * Inventory published labs and drafts before unused QEMU bases can be collected.
 *
 * @package mod_gns3lab
 * @copyright 2026 mod_gns3lab contributors
 * @license https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class report_image_uses extends \core\task\scheduled_task {
    /** Task name. */
    public function get_name(): string {
        return get_string('taskimageuses', 'gns3lab');
    }

    /** Withdraw unused revisions locally before acknowledging their release to the manager. */
    public function execute(): void {
        global $DB;

        if (!manager_client::is_configured()) {
            return;
        }
        $client = \core\di::get(manager_client::class);
        if (!$client->has_feature('image-revisions')) {
            return;
        }
        $uses = array_fill_keys($client->retired_image_ids(), 0);
        if (!$uses) {
            return;
        }
        $lock = lab_library::image_inventory_lock();
        try {
            $versions = $DB->get_recordset('gns3lab_lab_versions', null, '', 'id,definition');
            try {
                foreach ($versions as $version) {
                    $def = json_decode($version->definition, true, 512, JSON_THROW_ON_ERROR);
                    if (!is_array($def['nodes'] ?? null)) {
                        throw new \UnexpectedValueException('Missing lab nodes');
                    }
                    $seen = [];
                    foreach ($def['nodes'] as $node) {
                        if (!is_string($node['image'] ?? null)) {
                            throw new \UnexpectedValueException('Missing node image');
                        }
                        $seen[$node['image']] = true;
                    }
                    foreach (array_intersect_key($seen, $uses) as $id => $unused) {
                        $uses[$id]++;
                    }
                }
            } finally {
                $versions->close();
            }
            $blocked = lab_library::withdrawn_images();
            foreach ($uses as $id => $count) {
                if (!$count) {
                    $blocked[$id] = true;
                }
            }
            set_config('withdrawnimages', json_encode($blocked, JSON_THROW_ON_ERROR), 'gns3lab');
            $client->report_image_uses($uses);
        } finally {
            $lock->release();
        }
    }
}
