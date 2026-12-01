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

/**
 * Site lab library: labs that teachers choose in their activities, prepared by lab authors.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */

require('../../config.php');

use mod_gns3lab\local\lab_library;
use mod_gns3lab\local\manager_client;

$tag = optional_param('tag', '', PARAM_TAG);

require_login(null, false);
$context = lab_library::setup_page(new \core\url('/mod/gns3lab/library.php', $tag === '' ? null : ['tag' => $tag]));

$alllabs = lab_library::list_labs($tag);
// The teacher sees their own labs first; labs of other authors wait folded under a summary.
$mineids = lab_library::user_lab_ids((int) $USER->id);
$authorids = array_unique(array_filter(array_map(fn($lab) => (int) $lab->usercreated, $alllabs)));
$authors = $authorids ? $DB->get_records_list(
    'user',
    'id',
    $authorids,
    '',
    'id, ' . implode(', ', \core_user\fields::get_name_fields())
) : [];

$mylabs = [];
$otherlabs = [];
foreach ($alllabs as $lab) {
    $mine = isset($mineids[(int) $lab->id]);
    $usagecourses = $lab->usagecourses;
    if ($lab->usagehiddencourses) {
        $usagecourses[] = get_string('labusagehiddencourses', 'gns3lab');
    }
    $row = [
        'name' => format_string($lab->name, true, ['context' => $context]),
        'tags' => array_map(fn($t) => [
            'name' => $t,
            'url' => (new \core\url('/mod/gns3lab/library.php', ['tag' => $t]))->out(false),
        ], $lab->tags),
        'author' => !$mine && isset($authors[$lab->usercreated]) ? fullname($authors[$lab->usercreated]) : '',
        'published' => $lab->published ? (int) $lab->published->version : 0,
        'hasdraft' => $lab->draft !== null && $lab->published !== null,
        'usage' => $lab->usage,
        'usagecourses' => implode("\n", $usagecourses),
        'modified' => userdate($lab->timemodified, get_string('strftimedatetimeshort', 'langconfig')),
        'editorurl' => (new \core\url('/mod/gns3lab/editor.php', ['id' => $lab->id]))->out(false),
        'editurl' => (new \core\url('/mod/gns3lab/labedit.php', ['id' => $lab->id]))->out(false),
        'deleteurl' => $lab->usage ? null
            : (new \core\url('/mod/gns3lab/labedit.php', ['id' => $lab->id, 'delete' => 1]))->out(false),
    ];
    if ($mine) {
        $mylabs[] = $row;
    } else {
        $otherlabs[] = $row;
    }
}

$managerwarning = null;
if (!manager_client::is_configured()) {
    $managerwarning = get_string('librarynomanager', 'gns3lab');
} else if (!\core\di::get(manager_client::class)->supports_lab_definitions()) {
    $managerwarning = get_string('librarynofeature', 'gns3lab');
}

echo $OUTPUT->header();
echo \mod_gns3lab\local\maintenance::notification();
echo $OUTPUT->render_from_template('mod_gns3lab/library', [
    'haslabs' => (bool) $alllabs,
    'mine' => ['labs' => $mylabs, 'showauthor' => false],
    'hasmine' => (bool) $mylabs,
    'others' => ['labs' => $otherlabs, 'showauthor' => true],
    'hasothers' => (bool) $otherlabs,
    'otherscount' => count($otherlabs),
    // A tag filter is a search over the whole library: its matches by other authors are not folded away.
    'othersopen' => $tag !== '',
    'tag' => $tag,
    'clearurl' => (new \core\url('/mod/gns3lab/library.php'))->out(false),
    'newurl' => (new \core\url('/mod/gns3lab/labedit.php'))->out(false),
    'managerwarning' => $managerwarning,
]);
echo $OUTPUT->footer();
