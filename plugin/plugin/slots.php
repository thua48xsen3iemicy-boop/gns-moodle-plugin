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
 * Busy slots: who runs which lab in which slot right now, for the site administrator.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */

require('../../config.php');
require_once($CFG->libdir . '/adminlib.php');

use mod_gns3lab\local\live_slots;
use mod_gns3lab\local\manager_client;
use mod_gns3lab\local\manager_exception;

$view = optional_param('view', '', PARAM_ALPHA);
$history = $view === 'history';
$directories = $view === 'directories';
$report = $history || $directories;
$page = max(0, min(optional_param('page', 0, PARAM_INT), intdiv(2147483647, live_slots::PAGE_SIZE)));
$query = $directories ? \core_text::substr(trim(optional_param('q', '', PARAM_TEXT)), 0, 100) : '';
$cohortid = $report ? max(0, optional_param('cohort', 0, PARAM_INT)) : 0;

// The external page checks moodle/site:config for all three views.
$params = $report ? ['view' => $view] : [];
if ($query !== '') {
    $params['q'] = $query;
}
if ($cohortid) {
    $params['cohort'] = $cohortid;
}
admin_externalpage_setup('gns3labslots', '', $params);
$pageurl = new \core\url('/mod/gns3lab/slots.php');
$cohortparam = $cohortid ? ['cohort' => $cohortid] : [];
$navigation = [
    'live' => $pageurl->out(false),
    'history' => (new \core\url($pageurl, ['view' => 'history'] + $cohortparam))->out(false),
    'directories' => (new \core\url($pageurl, ['view' => 'directories'] + $cohortparam))->out(false),
    'showlive' => !$report,
    'showhistory' => $history,
    'showdirectories' => $directories,
];

if ($report) {
    $PAGE->set_cacheable(false);
    $context = [
        'showhistory' => $history,
        'showdirectories' => $directories,
        'rows' => [],
        'warning' => '',
        'paging' => '',
        'query' => $query,
        'searchurl' => $pageurl->out(false),
        'view' => $view,
        'filtered' => $query !== '' || $cohortid > 0,
        'reseturl' => (new \core\url($pageurl, ['view' => $view]))->out(false),
    ];
    if (!manager_client::is_configured()) {
        $context['warning'] = get_string('liveslotsnomanager', 'gns3lab');
    } else {
        $client = \core\di::get(manager_client::class);
        $feature = $history ? live_slots::HISTORY : live_slots::DIRECTORIES;
        try {
            $info = $client->get_info();
            if ($info->failed) {
                $context['warning'] = get_string('slotreportsmanagerunavailable', 'gns3lab');
            } else if (!in_array($feature, $info->features, true)) {
                $context['warning'] = get_string('slotreportsnofeature', 'gns3lab');
            } else if ($history && $cohortid && !in_array(live_slots::HISTORY_USERS, $info->features, true)) {
                $context['warning'] = get_string('slotcohortfilterunavailable', 'gns3lab');
            } else {
                $groupfilter = $directories || in_array(live_slots::HISTORY_USERS, $info->features, true);
                $members = live_slots::cohort_users($cohortid);
                $result = $history
                    ? live_slots::history($client, $page, $members)
                    : live_slots::directories($client, $page, $query, $members);
                $context['showfilter'] = $groupfilter;
                $context['cohortoptions'] = $groupfilter ? live_slots::cohort_options($cohortid) : [];
                $context['rows'] = $result['rows'];
                $context['hasrows'] = (bool) $result['rows'];
                $context['totalsize'] = $result['totalsize'] ?? null;
                $context['missingsizes'] = $result['missingsizes'] ?? 0;
                $context['paging'] = $OUTPUT->paging_bar(
                    $result['total'],
                    $result['page'],
                    live_slots::PAGE_SIZE,
                    new \core\url($pageurl, $params)
                );
            }
        } catch (manager_exception $e) {
            $context['warning'] = $e->remotecode === 'student_directories_unavailable'
                ? get_string('slotdirectoriesunavailable', 'gns3lab')
                : get_string('liveslotsunreachable', 'gns3lab', $e->getMessage());
        }
    }

    echo $OUTPUT->header();
    echo $OUTPUT->render_from_template('mod_gns3lab/slots_navigation', $navigation);
    echo $OUTPUT->render_from_template('mod_gns3lab/slot_reports', $context);
    echo $OUTPUT->footer();
    return;
}

$stop = optional_param('stop', '', PARAM_ALPHANUMEXT);
$confirm = optional_param('confirm', 0, PARAM_BOOL);
if ($stop !== '' && manager_client::is_configured() && !$confirm) {
    // The administrator confirms first: the student loses the running lab (the project is kept).
    echo $OUTPUT->header();
    echo $OUTPUT->confirm(
        get_string('liveslotsstopconfirm', 'gns3lab', s(optional_param('who', '', PARAM_TEXT))),
        new \core\url($pageurl, ['stop' => $stop, 'confirm' => 1, 'sesskey' => sesskey()]),
        $pageurl
    );
    echo $OUTPUT->footer();
    die;
}
if ($stop !== '' && manager_client::is_configured()) {
    require_sesskey();
    $client = \core\di::get(manager_client::class);
    try {
        // Only a session that is live on this site now: the id from the form names nothing else.
        if (!live_slots::is_live($client, $stop)) {
            redirect($pageurl, get_string('liveslotsstopgone', 'gns3lab'), null, \core\output\notification::NOTIFY_INFO);
        }
        $client->stop_session($stop, (int) $USER->id);
    } catch (manager_exception $e) {
        redirect($pageurl, $e->getMessage(), null, \core\output\notification::NOTIFY_ERROR);
    }
    redirect($pageurl, get_string('liveslotsstopped', 'gns3lab'), null, \core\output\notification::NOTIFY_SUCCESS);
}

$context = ['rows' => [], 'hasrows' => false, 'slots' => null, 'warning' => null, 'refreshurl' => $pageurl->out(false)];
if (!manager_client::is_configured()) {
    $context['warning'] = get_string('liveslotsnomanager', 'gns3lab');
} else {
    $client = \core\di::get(manager_client::class);
    try {
        if (!$client->has_feature(live_slots::FEATURE)) {
            $context['warning'] = get_string('liveslotsnofeature', 'gns3lab');
        } else {
            ['slots' => $slots, 'rows' => $rows] = live_slots::load($client);
            $context['rows'] = array_map(fn($r) => $r + ['stopurl' => (new \core\url($pageurl, [
                'stop' => $r['sessionid'],
                'who' => $r['username'] !== '' ? $r['fullname'] . ' (' . $r['username'] . ')' : $r['fullname'],
            ]))->out(false)], $rows);
            $context['hasrows'] = (bool) $rows;
            $own = count(array_filter($rows, fn($r) => $r['slot'] !== null));
            $context['slots'] = [
                'total' => $slots->total,
                'free' => $slots->free,
                'unavailable' => $slots->unavailable,
                'own' => $own,
                'other' => max(0, $slots->total - $slots->free - $slots->unavailable - $own),
                'queued' => count($rows) - $own,
            ];
        }
    } catch (manager_exception $e) {
        $context['warning'] = get_string('liveslotsunreachable', 'gns3lab', $e->getMessage());
    }
}

echo $OUTPUT->header();
echo \mod_gns3lab\local\maintenance::notification();
echo $OUTPUT->render_from_template('mod_gns3lab/slots_navigation', $navigation);
echo $OUTPUT->render_from_template('mod_gns3lab/slots', $context);
echo $OUTPUT->footer();
