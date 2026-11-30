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
 * The lab an activity's auto-checks are written for (docs/autochecks.md §12): its devices for the checks block of the
 * activity form and the prompt, and the lab manager's check of a document against it.
 *
 * The checks of an activity name the nodes of its lab (scripts, groups, nodes): a document is always checked against
 * the published version (or the reference lab) chosen in the form, never stored with it.
 *
 * @package    mod_gns3lab
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
class checks_lab {
    /**
     * What an activity with these settings runs: a published library version or a reference lab.
     *
     * @param int $versionid published version, 0 for none
     * @param string $labref reference lab on the lab manager
     * @return string|array|null lab_ref, lab definition, or null
     */
    public static function lab_of(int $versionid, string $labref): string|array|null {
        return lab_library::activity_lab((object) ['labversionid' => $versionid, 'labref' => $labref]);
    }

    /**
     * The devices of a lab as the checks block and the prompt know them.
     *
     * A node takes scripts when it is QEMU and not the external connection of the lab (the lab manager checks it
     * again). A reference lab is read from the lab manager; the checks it carries itself (meta.json) stay there.
     *
     * @param string|array|null $lab what lab_of() gives
     * @return array found (bool), catalog (bool: a reference lab), nodes [{name, image, kind, category, scripts, os
     *     {family, name}, guest, netconfig, uplink (adapter or null), randomifnames, ports [{adapter, port, name}]}],
     *     links [{a, b}] (ends {node, adapter, port}), segments (list), labchecks (gns3lab.checks/1 of the lab or null),
     *     setup [{id, title, node}] (the setup steps of the lab without their code: what the student is given,
     *     docs/lab-setup/README.md §9), vars (the values of the student the lab draws, name => {type, …}, without any
     *     value drawn: what a script may take as {{var.<name>}}, §15)
     */
    public static function context(string|array|null $lab): array {
        $out = ['found' => false, 'catalog' => is_string($lab), 'nodes' => [], 'links' => [], 'segments' => [],
            'labchecks' => checks::lab_document($lab), 'setup' => [], 'vars' => []];
        if (is_array($lab)) {
            $images = [];
            try {
                foreach (\core\di::get(manager_client::class)->get_images() as $image) {
                    $images[$image->id] = $image;
                }
            } catch (manager_exception $e) {
                // Without the catalog the devices are still known by name; the manager checks the rest.
                $images = [];
            }
            foreach ($lab['nodes'] ?? [] as $node) {
                $image = $images[$node['image'] ?? ''] ?? null;
                $uplink = $node['uplink_port'] ?? $image->uplink_port ?? null;
                $ports = [];
                $adapters = (int) ($node['adapters'] ?? $image->adapters->default ?? 1);
                $perport = max(1, (int) ($image->ports_per_adapter ?? 1));
                for ($a = 0; $a < min($adapters, 64); $a++) {
                    for ($p = 0; $a !== $uplink && $p < min($perport, 64); $p++) {
                        $ports[] = ['adapter' => $a, 'port' => $p, 'name' => lab_definition::port_name($image, $a, $p)];
                    }
                }
                $out['nodes'][] = [
                    'name' => (string) $node['name'],
                    'image' => (string) ($image->title ?? ($node['image'] ?? '')),
                    'kind' => (string) ($image->kind ?? ''),
                    'category' => (string) ($image->category ?? ''),
                    'scripts' => $image !== null && ($image->kind ?? '') === 'qemu' && !isset($image->uplink_port),
                    // What the prompts tell of the device (labprompt.js): its system, its ports and the external one.
                    'os' => self::os($image->os ?? null),
                    'guest' => (string) ($image->guest ?? ''),
                    'netconfig' => self::netconfig($image->net_config ?? null),
                    'uplink' => is_int($uplink) ? $uplink : null,
                    'randomifnames' => !empty($node['random_ifnames']),
                    'ports' => $ports,
                ];
            }
            foreach ($lab['links'] ?? [] as $link) {
                $out['links'][] = ['a' => self::end($link['a']), 'b' => self::end($link['b'])];
            }
            $out['segments'] = array_values($lab['segments'] ?? []);
            foreach (is_array($lab['setup'] ?? null) ? $lab['setup'] : [] as $step) {
                if (is_array($step)) {
                    $out['setup'][] = ['id' => (string) ($step['id'] ?? ''), 'title' => (string) ($step['title'] ?? ''),
                        'node' => (string) ($step['node'] ?? '')];
                }
            }
            foreach (is_array($lab['vars'] ?? null) ? $lab['vars'] : [] as $name => $spec) {
                if (is_array($spec)) {
                    $out['vars'][(string) $name] = $spec;
                }
            }
            $out['found'] = true;
        } else if (is_string($lab)) {
            try {
                $doc = \core\di::get(manager_client::class)->get_lab_topology($lab);
            } catch (manager_exception $e) {
                return $out;
            }
            $names = [];
            foreach ($doc->topology->nodes ?? [] as $node) {
                if (!is_object($node) || !is_string($node->name ?? null)) {
                    continue;
                }
                $type = (string) ($node->node_type ?? '');
                $names[(string) ($node->node_id ?? '')] = $node->name;
                $ports = [];
                foreach (is_array($node->ports ?? null) ? $node->ports : [] as $port) {
                    if (is_object($port) && is_int($port->adapter_number ?? null) && is_int($port->port_number ?? null)) {
                        $ports[] = ['adapter' => $port->adapter_number, 'port' => $port->port_number,
                            'name' => (string) ($port->name ?? ($port->adapter_number . '/' . $port->port_number))];
                    }
                }
                // A project of GNS3 does not know the image catalog: MikroTik is told by its disk image (model.js guestOf).
                $disk = (string) ($node->properties->hda_disk_image ?? '');
                $routeros = $type === 'qemu' && preg_match('/(^|[^a-z])(chr|mikrotik|routeros)([^a-z]|$)/i', $disk);
                $out['nodes'][] = ['name' => $node->name, 'image' => $type, 'kind' => $type, 'category' => '',
                    'scripts' => $type === 'qemu', 'os' => self::os(null), 'guest' => $routeros ? 'routeros' : '',
                    'netconfig' => '', 'uplink' => null, 'randomifnames' => false, 'ports' => $ports];
            }
            foreach ($doc->topology->links ?? [] as $link) {
                $ends = [];
                foreach (is_object($link) && is_array($link->nodes ?? null) ? $link->nodes : [] as $e) {
                    $ends[] = ['node' => (string) ($names[(string) ($e->node_id ?? '')] ?? '?'),
                        'adapter' => (int) ($e->adapter_number ?? 0), 'port' => (int) ($e->port_number ?? 0)];
                }
                if (count($ends) === 2) {
                    $out['links'][] = ['a' => $ends[0], 'b' => $ends[1]];
                }
            }
            $out['found'] = true;
        }
        return $out;
    }

    /**
     * The network mechanism of an image as the prompts know it (manager CONTRACTS 2.6 `net_config`, manager 0.45.0).
     *
     * @param mixed $netconfig `net_config` of the image catalog
     * @return string one of the mechanisms the lab manager knows, empty when the catalog does not tell
     */
    protected static function netconfig(mixed $netconfig): string {
        return in_array($netconfig, ['ifupdown', 'networkmanager', 'netplan', 'networkd', 'routeros'], true) ? $netconfig : '';
    }

    /**
     * The system of an image as the prompts know it (manager CONTRACTS 2.6 `os`).
     *
     * @param mixed $os `os` of the image catalog
     * @return array{family: string, name: string} empty strings when the catalog does not tell
     */
    protected static function os(mixed $os): array {
        $family = is_object($os) && is_string($os->family ?? null) ? $os->family : '';
        return ['family' => preg_match('/^[a-z]{1,16}$/', $family) ? $family : '',
            'name' => is_object($os) && is_string($os->name ?? null) ? $os->name : ''];
    }

    /**
     * An end of a link of a lab definition.
     *
     * @param array $e {node, adapter, port}
     * @return array{node: string, adapter: int, port: int}
     */
    protected static function end(array $e): array {
        return ['node' => (string) $e['node'], 'adapter' => (int) $e['adapter'], 'port' => (int) $e['port']];
    }

    /** Problem codes of the lab manager the checks block names in words (ed_problem_<code>). */
    public const PROBLEM_CODES = [
        'required', 'unknown_field', 'bad_type', 'bad_name', 'duplicate_name', 'out_of_range', 'unknown_node',
        'too_large', 'unknown_rule', 'group_overlap', 'bad_range', 'script_node_unsupported', 'shell_mismatch',
        'bad_regex', 'unknown_reference', 'lab_not_found',
    ];

    /**
     * The texts of the checks block (checksform.js), all at once.
     *
     * @return array<string, string>
     */
    public static function strings(): array {
        $keys = ['ed_checks', 'ed_checks_help', 'ed_checkskept', 'ed_checksinvalid', 'ed_network', 'ed_network_auto',
            'ed_network_off', 'ed_network_help', 'chk_class_critical', 'chk_class_major', 'chk_class_minor', 'chk_class_note'];
        foreach (array_keys(get_string_manager()->load_component_strings('gns3lab', current_language())) as $key) {
            if (str_starts_with($key, 'ed_script') || str_starts_with($key, 'checksdef_')) {
                $keys[] = $key;
            }
        }
        $strings = [];
        foreach ($keys as $key) {
            $strings[$key] = get_string($key, 'gns3lab');
        }
        foreach (self::PROBLEM_CODES as $code) {
            $strings['problem_' . $code] = get_string('ed_problem_' . $code, 'gns3lab');
        }
        return $strings;
    }

    /**
     * Asks the lab manager whether a document fits a lab.
     *
     * @param string|array $lab what lab_of() gives
     * @param array $doc gns3lab.checks/1
     * @return array valid (bool), checksdef (hash, '' unless valid), problems [{path, code, message}], error (why the
     *     manager could not be asked, '' otherwise)
     */
    public static function validate(string|array $lab, array $doc): array {
        $out = ['valid' => false, 'checksdef' => '', 'problems' => [], 'error' => ''];
        try {
            $result = \core\di::get(manager_client::class)->validate_checks($lab, $doc);
        } catch (manager_exception $e) {
            if (in_array($e->remotecode, ['checks_invalid', 'lab_invalid'], true) && $e->httpstatus === 422) {
                $out['problems'] = \mod_gns3lab\external\lab_problems::from_exception($e);
            } else if ($e->remotecode === 'lab_not_found') {
                $out['problems'] = [['path' => '', 'code' => 'lab_not_found', 'message' => '']];
            } else {
                $out['error'] = $e->getMessage();
            }
            return $out;
        }
        return ['valid' => true, 'checksdef' => \core_text::substr((string) $result->checks_def, 0, 80), 'problems' => [],
            'error' => ''];
    }
}
