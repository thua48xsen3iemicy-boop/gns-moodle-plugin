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
 * Lab editor: the topology of a library lab, drawn from the image catalog of the lab manager.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */

require('../../config.php');

use mod_gns3lab\local\lab_definition;
use mod_gns3lab\local\lab_library;
use mod_gns3lab\local\manager_client;
use mod_gns3lab\local\manager_exception;

$id = required_param('id', PARAM_INT);

require_login(null, false);
$context = lab_library::setup_page(new \core\url('/mod/gns3lab/editor.php', ['id' => $id]), 'embedded');

$lab = lab_library::get_lab($id);
$version = lab_library::latest_version($lab->id);
$def = $version ? lab_definition::decode($version->definition) : lab_definition::empty($lab->name);

$images = [];
$limits = null;
$canpublish = false;
$constructor = false;
$labchecks = false;
$labscripts = false;
$labscriptneeds = false;
$activitychecks = false;
$labsetup = false;
$labsetupconsole = false;
$labsetupvars = false;
$imagecapture = false;
$catalogerror = '';
if (!manager_client::is_configured()) {
    $catalogerror = get_string('librarynomanager', 'gns3lab');
} else {
    $client = \core\di::get(manager_client::class);
    try {
        $images = $client->get_images(true);
        $limits = $client->get_info()->limits;
        $canpublish = $client->supports_lab_definitions();
        $constructor = $client->supports_lab_constructor();
        $labchecks = $constructor && $client->has_feature('checks');
        $labscripts = $labchecks && $client->has_feature('check-scripts');
        $labscriptneeds = $labscripts && $client->has_feature('check-script-needs');
        // The checks are a setting of the course activity (docs/autochecks.md §12): the editor no longer edits them.
        $activitychecks = $labchecks && $client->has_feature('activity-checks');
        $imagecapture = $client->has_feature('image_capture');
        // The teacher's own setup steps of the lab (docs/lab-setup/README.md §6a).
        $labsetup = $client->supports_lab_setup();
        // Console steps of IOL nodes (`console`, CONTRACTS §2.6, `setup-iol-console`).
        $labsetupconsole = $labsetup && $client->has_feature('setup-iol-console');
        // Values drawn for each project (`vars`, CONTRACTS §2.6, `setup-vars`, docs/lab-setup/README.md §15).
        $labsetupvars = $client->supports_setup_vars();
        if (!$client->has_feature('images')) {
            $catalogerror = get_string('librarynofeature', 'gns3lab');
        }
    } catch (manager_exception $e) {
        $catalogerror = $e->getMessage();
    }
}

// The editor texts go with the data: the editor needs all of them at once.
$strings = [];
$keys = [
    'ed_adapters', 'ed_adaptersinuse', 'ed_catalog', 'ed_checking', 'ed_deletelink',
    'ed_deletenode', 'ed_draft', 'ed_empty', 'ed_free', 'ed_hint', 'ed_hintlink', 'ed_hintlinkto',
    'ed_invalid', 'ed_lab', 'ed_link', 'ed_linkends', 'ed_maxnodes', 'ed_name', 'ed_nameinvalid',
    'ed_nametaken', 'ed_noport', 'ed_oneuplink', 'ed_ports',
    'ed_icon', 'ed_iconauto', 'ui_cat_router', 'ui_cat_switch', 'ui_cat_pc', 'ui_cat_server', 'ui_cat_firewall', 'ui_cat_cloud',
    'ui_cat_hypervisor', 'ed_problem', 'ed_problems', 'ed_published', 'ed_publishing',
    'ed_ram', 'ed_range', 'ed_cpus', 'ed_saved', 'ed_saving', 'ed_summary', 'ed_unknownimage', 'ed_unsaved', 'ed_valid',
    'ed_version', 'ed_cannotpublish', 'ed_segments', 'ed_segment', 'ed_addsegment', 'ed_nosegments', 'ed_segname',
    'ed_segvlan', 'ed_segvlan_help', 'ed_segsubnet', 'ed_seggateway', 'ed_nogateway', 'ed_members', 'ed_nomembers',
    'ed_addmembers', 'ed_addmembers_done', 'ed_removemember', 'ed_hostnumber', 'ed_nopreconfig', 'ed_nopreconfig_router',
    'ed_nopreconfig_switch', 'ed_nogateway_norouter', 'ed_pickport', 'ed_addport',
    'ed_managed', 'ed_hintmembers', 'ed_preview', 'ed_previewempty', 'ed_previewok', 'ed_warnings', 'ed_subnetinvalid',
    'ed_vlaninvalid', 'ed_hostinvalid', 'ed_segnameinvalid', 'ed_segnametaken', 'ed_segkept', 'ed_deletesegment',
    'ed_segconfigure', 'ed_segconfigure_help', 'ed_randomifnames', 'ed_randomifnames_help',
    'ed_nopaste', 'ed_nopaste_help', 'ed_noconsole', 'ed_noconsole_help', 'ed_flag_nopaste', 'ed_flag_noconsole',
    'ed_extraconsoles', 'ed_extraconsoles_help',
    'ed_extraconsoles_none', 'ed_disks', 'ed_disks_help', 'ed_disk', 'ed_adddisk', 'ed_removedisk', 'ed_diskgb', 'ed_checks', 'ed_checks_help', 'ed_checkskept', 'ed_checksinvalid', 'ed_checksmoved',
    'ed_network', 'ed_network_auto', 'ed_network_off', 'ed_network_help',
    'chk_class_critical', 'chk_class_major', 'chk_class_minor', 'chk_class_note',
];
$keys = array_merge($keys, ['stoplab', 'ed_save']);
foreach (array_keys(get_string_manager()->load_component_strings('gns3lab', current_language())) as $key) {
    if (str_starts_with($key, 'authoring') || str_starts_with($key, 'ed_script') || str_starts_with($key, 'ed_ann')
            || str_starts_with($key, 'ed_fold') || str_starts_with($key, 'ed_setup')
            || str_starts_with($key, 'ed_vars')) {
        $keys[] = $key;
    }
}
$codes = [
    'required', 'unknown_field', 'bad_type', 'bad_format', 'bad_name', 'duplicate_name', 'unknown_image',
    'image_not_allowed', 'out_of_range', 'unknown_node', 'bad_port', 'port_in_use', 'self_link', 'too_many_nodes',
    'limit_exceeded', 'too_large', 'segment_not_connected', 'segment_overlap', 'member_in_two_segments',
    'gateway_not_router', 'unsupported_image', 'subnet_too_small', 'bad_subnet', 'vlan_out_of_range',
    'host_out_of_range', 'host_in_use', 'multiple_gateways', 'duplicate_segment', 'gateway_port_conflict',
    'unknown_rule', 'group_overlap', 'bad_range', 'script_node_unsupported', 'shell_mismatch', 'bad_regex',
    'unknown_reference', 'setup_node_unsupported',
];
$warningcodes = ['gateway_not_configured', 'switch_not_configured', 'hostname_not_set', 'shell_assumed'];
foreach ($keys as $key) {
    $strings[$key] = get_string($key, 'gns3lab');
}
foreach ($codes as $code) {
    $strings['problem_' . $code] = get_string('ed_problem_' . $code, 'gns3lab');
}
foreach ($warningcodes as $code) {
    $strings['warning_' . $code] = get_string('ed_warning_' . $code, 'gns3lab');
}

$data = [
    'labid' => (int) $lab->id,
    'labname' => $lab->name,
    'userid' => (int) $USER->id,
    'manageimages' => has_capability('mod/gns3lab:manageimages', $context),
    'imagecapture' => $imagecapture,
    'authoringurl' => (new \core\url('/mod/gns3lab/authoring.php', ['id' => $lab->id]))->out(false),
    'definition' => $def,
    'version' => $version ? (int) $version->version : 1,
    'status' => $version ? $version->status : lab_library::DRAFT,
    'images' => \mod_gns3lab\local\image_data::export($images),
    'limits' => $limits,
    'canpublish' => $canpublish,
    'labconstructor' => $constructor,
    'labchecks' => $labchecks,
    'labscripts' => $labscripts,
    'labscriptneeds' => $labscriptneeds,
    'activitychecks' => $activitychecks,
    'checksprompt' => $labscripts && !$activitychecks ? \mod_gns3lab\local\checks_prompt::text(current_language()) : '',
    'labsetup' => $labsetup,
    'labsetupconsole' => $labsetupconsole,
    'labsetupvars' => $labsetupvars,
    'setupprompt' => $labsetup ? \mod_gns3lab\local\setup_prompt::text(current_language()) : '',
    'catalogerror' => $catalogerror,
    'strings' => $strings,
];

$name = format_string($lab->name, true, ['context' => $context]);
$PAGE->set_title(get_string('labeditortitle', 'gns3lab', $name));
$PAGE->add_body_class('gns3lab-fullscreen');

echo $OUTPUT->header();
echo \mod_gns3lab\local\maintenance::notification();
echo $OUTPUT->render_from_template('mod_gns3lab/editor', [
    'labname' => $name,
    'libraryurl' => (new \core\url('/mod/gns3lab/library.php'))->out(false),
    'canpublish' => $canpublish,
    'labconstructor' => $constructor,
    'datajson' => json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR),
]);
echo $OUTPUT->footer();
