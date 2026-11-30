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

namespace mod_gns3lab\external;

use core_external\external_api;
use mod_gns3lab\local\lab_definition;
use mod_gns3lab\local\session_data;
use mod_gns3lab\tests\fake_manager;

/**
 * Tests of the values of the student (`vars` of a lab, docs/lab-setup/README.md §15, plugin docs/lab-setup.md §7): the
 * definition keeps them, the values drawn for a student reach the author and observers only.
 *
 * @package    mod_gns3lab
 * @category   test
 * @copyright  2026 mod_gns3lab contributors
 * @license    https://www.gnu.org/copyleft/gpl.html GNU GPL v3 or later
 */
#[\PHPUnit\Framework\Attributes\CoversClass(\mod_gns3lab\local\lab_definition::class)]
#[\PHPUnit\Framework\Attributes\CoversClass(\mod_gns3lab\local\session_data::class)]
#[\PHPUnit\Framework\Attributes\CoversClass(\mod_gns3lab\external\get_state::class)]
final class lab_vars_test extends \advanced_testcase {
    /** @var fake_manager */
    protected fake_manager $manager;

    protected function setUp(): void {
        parent::setUp();
        $this->resetAfterTest();
        $this->manager = new fake_manager();
        $this->manager->install();
    }

    /**
     * A session of a lab with values (manager CONTRACTS §2.3 `vars`).
     *
     * @return array
     */
    protected static function session(): array {
        $session = fake_manager::session('running');
        $session['vars'] = ['pw' => 'k7RmP2xa', 'keeper' => 'MGR2'];
        return $session;
    }

    public function test_the_definition_keeps_the_values_and_becomes_lab_2(): void {
        $raw = fake_manager::lab();
        $raw['vars'] = ['pw' => ['type' => 'password', 'length' => 8], 'empty' => []];

        $def = lab_definition::from_json(json_encode($raw), 'Values');

        $this->assertSame(lab_definition::FORMAT_2, $def['format']);
        $this->assertSame([], $def['segments']);
        // An empty value goes to the lab manager as an object: it answers "required" for its type.
        $json = json_encode(lab_definition::for_manager($def));
        $this->assertStringContainsString('"vars":{"pw":{"type":"password","length":8},"empty":{}}', $json);
        $this->assertEquals($def['vars'], lab_definition::decode(lab_definition::to_json($def))['vars']);
        // The values are part of the lab: a version without the checks keeps them, and stays lab/2.
        $def['checks'] = ['format' => lab_definition::CHECKS_FORMAT];
        $this->assertSame(lab_definition::FORMAT_2, lab_definition::without_checks($def)['format']);
        // An empty object is no field: the lab stays lab/1.
        $raw['vars'] = [];
        $this->assertSame(lab_definition::FORMAT, lab_definition::from_json(json_encode($raw), 'Values')['format']);
    }

    /**
     * Values the editor never sends.
     *
     * @return array
     */
    public static function broken_vars_provider(): array {
        return [
            'a list' => [[['type' => 'password']]],
            'a string' => ['pw'],
            'a value as a string' => [['pw' => 'password']],
            'a value as a list' => [['pw' => ['password', 8]]],
            'too large' => [['pw' => ['type' => 'choice', 'from' => [str_repeat('x', lab_definition::VARS_MAX)]]]],
        ];
    }

    /**
     * Values of the wrong shape or size are refused before anything is stored or sent.
     *
     * @param mixed $vars broken values
     */
    #[\PHPUnit\Framework\Attributes\DataProvider('broken_vars_provider')]
    public function test_refuses_broken_values(mixed $vars): void {
        $raw = fake_manager::lab();
        $raw['vars'] = $vars;
        $this->expectException(\moodle_exception::class);
        lab_definition::from_json(json_encode($raw), 'Values');
    }

    public function test_the_student_never_gets_the_values(): void {
        $gen = $this->getDataGenerator();
        $course = $gen->create_course();
        $lab = $gen->create_module('gns3lab', ['course' => $course->id]);
        $student = $gen->create_and_enrol($course, 'student');
        $this->manager->on('GET', '/api/v1/sessions', 200, self::session());
        $this->setUser($student);

        $state = external_api::clean_returnvalue(get_state::execute_returns(), get_state::execute($lab->cmid));

        $this->assertSame('running', $state['session']['status']);
        $this->assertArrayNotHasKey('vars', $state['session']);
        $this->assertArrayNotHasKey('vars', session_data::export((object) json_decode(json_encode(self::session()))));
    }

    public function test_an_observer_sees_the_values_of_the_student(): void {
        $gen = $this->getDataGenerator();
        $course = $gen->create_course();
        $lab = $gen->create_module('gns3lab', ['course' => $course->id]);
        $student = $gen->create_and_enrol($course, 'student');
        $teacher = $gen->create_and_enrol($course, 'editingteacher');
        $this->manager->on('GET', '/api/v1/sessions', 200, self::session());
        $this->setUser($teacher);

        $state = external_api::clean_returnvalue(get_state::execute_returns(),
            get_state::execute($lab->cmid, (int) $student->id));

        $this->assertSame([['name' => 'keeper', 'value' => 'MGR2'], ['name' => 'pw', 'value' => 'k7RmP2xa']],
            $state['session']['vars']);
        // A lab without values: no field.
        $this->manager->on('GET', '/api/v1/sessions', 200, fake_manager::session('running'));
        $state = external_api::clean_returnvalue(get_state::execute_returns(),
            get_state::execute($lab->cmid, (int) $student->id));
        $this->assertArrayNotHasKey('vars', $state['session']);
    }
}
