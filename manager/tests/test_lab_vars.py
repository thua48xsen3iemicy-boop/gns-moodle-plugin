"""Values of each project, `vars` of gns3lab.lab/2 (docs/lab-setup/README.md §15, CONTRACTS 2.6, 2.3, 2.9)."""

import asyncio
import copy
import json
import re

import pytest

from conftest import make_env
from test_lab_definitions import start_def
from test_lab_setup import ALL_IMAGES, LAB, PID, lab_with, problems, ticket
from test_labdef import ALL

from lab_manager import labsetup, labvars
from lab_manager import scripts as scripts_mod
from lab_manager.checks import check_definition
from lab_manager.labdef import check, check_checks, deploy_ticket

PW = {"type": "password", "length": 8}
HOSTS = {"type": "node", "from": ["PC1", "PC2"]}
VARS = {"pw": PW, "keeper": HOSTS, "port": {"type": "int", "min": 2000, "max": 2999},
        "word": {"type": "choice", "from": ["alpha", "beta.lab", "10.0.0.0/24"]}}
STEPS = [
    {"id": "r1", "title": "R1", "node": "R1", "console": "configure terminal\nusername u secret {{var.pw}}\nend"},
    {"id": "keep", "title": "Файл", "node": "{{var.keeper}}",
     "run": "printf '%s\\n' {{var.pw}} {{var.word}} > /root/s"},
    {"id": "pc3", "title": "PC3", "node": "PC3", "config": "ip dns 10.0.0.{{var.port}}"},
]


PLAIN = [{"id": "pc3", "title": "PC3", "node": "PC3", "config": "ip dns 10.0.0.53"}]
# For sessions: no "Internet" node (no slot of the tests has an uplink), no node without a guest agent
SESSION_BASE = copy.deepcopy(LAB)
SESSION_BASE["nodes"] = [n for n in SESSION_BASE["nodes"] if n["name"] not in ("NET", "BB")]


def with_vars(steps=STEPS, specs=VARS, base=LAB):
    lab = lab_with(copy.deepcopy(steps), base)
    lab["vars"] = copy.deepcopy(specs)
    return lab


# ---------------------------------------------------------------- the definition

def test_values_are_normalized_and_part_of_the_lab_def():
    checked = check(with_vars(), ALL_IMAGES, ALL)
    assert checked.definition["vars"] == {
        "pw": {"type": "password", "length": 8, "charset": "alnum"}, "keeper": HOSTS,
        "port": VARS["port"], "word": VARS["word"]}
    assert checked.definition["setup"][1]["node"] == "{{var.keeper}}"
    assert check(with_vars(specs={**VARS, "pw": {"type": "password"}}), ALL_IMAGES, ALL).definition["vars"]["pw"] == {
        "type": "password", "length": 10, "charset": "alnum"}
    other = check(with_vars(specs={**VARS, "pw": {"type": "password", "length": 9}}), ALL_IMAGES, ALL)
    assert other.lab_def != checked.lab_def  # Another kind of value is another version of the lab


def test_a_lab_without_values_keeps_its_lab_def_and_ticket():
    plain = check(lab_with(copy.deepcopy(PLAIN)), ALL_IMAGES, ALL)
    empty = lab_with(copy.deepcopy(PLAIN))
    empty["vars"] = {}
    again = check(empty, ALL_IMAGES, ALL)
    assert "vars" not in again.definition and again.lab_def == plain.lab_def
    assert ticket(again.definition) == ticket(plain.definition)
    # Values nobody takes do not change the ticket either
    unused = lab_with(copy.deepcopy(PLAIN))
    unused["vars"] = {"pw": PW}
    checked = check(unused, ALL_IMAGES, ALL)
    assert checked.lab_def != plain.lab_def
    assert deploy_ticket(checked.definition, ALL_IMAGES, project_id=PID, project_name="lab-1",
                         values={"pw": "abcdefgh"}) == ticket(plain.definition)


def test_values_need_lab2():
    lab = with_vars()
    lab["format"] = "gns3lab.lab/1"
    for key in ("segments", "setup"):
        del lab[key]
    assert ("vars", "unknown_field") in problems(lab)


@pytest.mark.parametrize("specs, expected", [
    ([], [("vars", "bad_type")]),
    ({f"v{i}": PW for i in range(21)}, [("vars", "out_of_range")]),
    ({"Pw": PW}, [("vars.Pw", "bad_name")]),
    ({"1pw": PW}, [("vars.1pw", "bad_name")]),
    ({"pw": "x"}, [("vars.pw", "bad_type")]),
    ({"pw": {}}, [("vars.pw.type", "required")]),
    ({"pw": {"type": "uuid"}}, [("vars.pw.type", "out_of_range")]),
    ({"pw": {"type": "password", "length": 3}}, [("vars.pw.length", "out_of_range")]),
    ({"pw": {"type": "password", "length": 65}}, [("vars.pw.length", "out_of_range")]),
    ({"pw": {"type": "password", "length": "8"}}, [("vars.pw.length", "bad_type")]),
    ({"pw": {"type": "password", "charset": "ascii"}}, [("vars.pw.charset", "out_of_range")]),
    ({"pw": {"type": "password", "from": ["a"]}}, [("vars.pw.from", "unknown_field")]),
    ({"n": {"type": "int", "min": 1}}, [("vars.n.max", "required")]),
    ({"n": {"type": "int", "min": 5, "max": 4}}, [("vars.n.max", "out_of_range")]),
    ({"n": {"type": "int", "min": True, "max": 4}}, [("vars.n.min", "bad_type")]),
    ({"n": {"type": "int", "min": 0, "max": 10 ** 10}}, [("vars.n.max", "out_of_range")]),
    ({"c": {"type": "choice"}}, [("vars.c.from", "required")]),
    ({"c": {"type": "choice", "from": []}}, [("vars.c.from", "out_of_range")]),
    ({"c": {"type": "choice", "from": [str(i) for i in range(51)]}}, [("vars.c.from", "out_of_range")]),
    ({"c": {"type": "choice", "from": ["a", 1]}}, [("vars.c.from", "bad_type")]),
    ({"c": {"type": "choice", "from": ["a", "a"]}}, [("vars.c.from[1]", "duplicate_name")]),
    ({"c": {"type": "choice", "from": ["it's"]}}, [("vars.c.from[0]", "bad_format")]),
    ({"c": {"type": "choice", "from": ["what?"]}}, [("vars.c.from[0]", "bad_format")]),
    ({"c": {"type": "choice", "from": [" lead"]}}, [("vars.c.from[0]", "bad_format")]),
    ({"c": {"type": "choice", "from": ["пароль"]}}, [("vars.c.from[0]", "bad_format")]),
    ({"c": {"type": "choice", "from": ["x" * 65]}}, [("vars.c.from[0]", "bad_format")]),
    ({"c": {"type": "choice", "from": ["{{var.pw}}"]}}, [("vars.c.from[0]", "bad_format")]),
    ({"k": {"type": "node", "from": ["PC1", "NOPE"]}}, [("vars.k.from[1]", "unknown_node")]),
])
def test_bad_values(specs, expected):
    assert problems(with_vars(steps=[], specs=specs)) == expected


@pytest.mark.parametrize("change, expected", [
    # A value the lab does not have, or a misspelt placeholder
    ({"run": "echo {{var.nope}}"}, [("setup[1].run", "unknown_reference")]),
    ({"run": "echo {{var.PW}}"}, [("setup[1].run", "unknown_reference")]),
    ({"run": "echo {{ var.pw }}"}, [("setup[1].run", "unknown_reference")]),
    ({"node": "{{var.nope}}"}, [("setup[1].node", "unknown_reference")]),
    # A step lands on a value of type node only
    ({"node": "{{var.pw}}"}, [("setup[1].node", "bad_type")]),
])
def test_bad_placeholders(change, expected):
    steps = copy.deepcopy(STEPS)
    steps[1].update(change)
    assert problems(with_vars(steps)) == expected


def test_a_value_with_its_own_problem_is_not_reported_again():
    specs = {**VARS, "pw": {"type": "password", "length": 2}}
    assert problems(with_vars(specs=specs)) == [("vars.pw.length", "out_of_range")]
    assert problems(with_vars(specs={**VARS, "keeper": {"type": "node", "from": []}})) == [
        ("vars.keeper.from", "out_of_range")]


def test_every_node_of_a_value_must_take_the_step():
    for nodes, code in ((["PC1", "SW1"], "setup_node_unsupported"),  # A Linux switch takes no step
                        (["PC1", "R1"], "setup_node_unsupported"),  # run on one, config on the other
                        (["PC1", "MT1"], "setup_node_unsupported")):  # sh on one, RouterOS on the other
        assert problems(with_vars(specs={**VARS, "keeper": {"type": "node", "from": nodes}})) == [
            ("setup[1].node", code)], nodes
    # IOL nodes take console steps on a value too
    steps = [{"id": "c", "title": "C", "node": "{{var.ios}}", "console": "show clock"}]
    checked = check(with_vars(steps, {"ios": {"type": "node", "from": ["R1", "R2"]}}), ALL_IMAGES, ALL)
    assert checked.definition["setup"][0]["node"] == "{{var.ios}}"


def test_a_console_line_does_not_start_with_a_value():
    for text in ("{{var.word}}", " do {{var.word}} x"):
        steps = [{"id": "c", "title": "C", "node": "R1", "console": "configure terminal\n" + text}]
        assert problems(with_vars(steps)) == [("setup[0].console", "bad_format")]


def test_sizes_count_the_longest_value():
    long_pw = {**VARS, "pw": {"type": "password", "length": 64}}
    line = "username u secret {{var.pw}} " + "x" * (labsetup.MAX_CONSOLE_LINE - 18 - 64)
    steps = [{"id": "c", "title": "C", "node": "R1", "console": line}]
    check(with_vars(steps, VARS), ALL_IMAGES, ALL)  # 8 characters fit the line
    assert problems(with_vars(steps, long_pw)) == [("setup[0].console", "too_large")]
    # run: the value quoted for the shell of the step (64 + 2 quotes)
    run = "echo {{var.pw}}\n" + "#" * (labsetup.MAX_RUN_BYTES - 16 - 66 + 15)
    steps = [{"id": "r", "title": "R", "node": "PC1", "run": run}]
    check(with_vars(steps, VARS), ALL_IMAGES, ALL)
    assert problems(with_vars(steps, long_pw)) == [("setup[0].run", "too_large")]


def test_the_configuration_of_every_node_a_step_may_land_on_must_fit():
    big = "\n".join(f"interface Loopback{i}\n description {{{{var.word}}}}" for i in range(2000))
    steps = [{"id": "c", "title": "C", "node": "{{var.ios}}", "config": big[:labsetup.MAX_IOS_CONFIG - 200]}]
    specs = {"word": {"type": "choice", "from": ["x" * 64]}, "ios": {"type": "node", "from": ["R1", "R2"]}}
    assert problems(with_vars(steps, specs)) == [("setup[0]", "too_large")] * 2  # R1 and R2
    specs["word"]["from"] = ["x"]
    check(with_vars(steps, specs), ALL_IMAGES, ALL)


# ---------------------------------------------------------------- the values

def test_values_are_drawn_from_their_kind():
    specs = check(with_vars(), ALL_IMAGES, ALL).definition
    seen = {"keeper": set(), "word": set()}
    for _ in range(200):
        values = labvars.generate(specs)
        assert set(values) == set(VARS) and all(isinstance(v, str) for v in values.values())
        assert re.fullmatch(f"[{re.escape(labvars.CHARSETS['alnum'])}]{{8}}", values["pw"])
        assert 2000 <= int(values["port"]) <= 2999
        seen["keeper"].add(values["keeper"])
        seen["word"].add(values["word"])
    assert seen == {"keeper": {"PC1", "PC2"}, "word": set(VARS["word"]["from"])}
    for charset, alphabet in (("lower", "abcdefghijkmnpqrstuvwxyz"), ("digits", "0123456789")):
        value = labvars.draw({"type": "password", "length": 64, "charset": charset})
        assert len(value) == 64 and set(value) <= set(alphabet)
    assert not set("0O1lI") & set(labvars.CHARSETS["alnum"]) and not set("lo") & set(labvars.CHARSETS["lower"])
    assert labvars.generate({"vars": {}}) is None and labvars.generate(None) is None


def test_the_ticket_takes_the_values_of_the_project():
    checked = check(with_vars(), ALL_IMAGES, ALL)
    values = {"pw": "Ab3dEf7h", "keeper": "PC2", "port": "2042", "word": "10.0.0.0/24"}
    nodes = {n["name"]: n for n in deploy_ticket(checked.definition, ALL_IMAGES, project_id=PID,
                                                 project_name="lab-1", values=values)["nodes"]}
    assert nodes["R1"]["provisioning"][-1]["command"] == "configure terminal\nusername u secret Ab3dEf7h\nend"
    keep = labsetup.wrap({"id": "keep", "run": "printf '%s\\n' 'Ab3dEf7h' '10.0.0.0/24' > /root/s"}, "sh")
    assert nodes["PC2"]["provisioning"][-1]["command"] == keep
    assert all(keep != p["command"] for p in nodes["PC1"].get("provisioning", []))
    assert nodes["PC3"]["startup_script"].endswith("ip dns 10.0.0.2042\n")
    # The stored definition keeps the placeholders: only the ticket has the values
    assert "{{var.pw}}" in checked.definition["setup"][0]["console"]
    with pytest.raises(labvars.MissingValues):
        deploy_ticket(checked.definition, ALL_IMAGES, project_id=PID, project_name="lab-1", values=None)


def test_a_value_in_run_is_quoted_for_the_shell_of_the_step():
    specs = {"word": {"type": "choice", "from": ["a b"]}}
    steps = [{"id": "m", "title": "M", "node": "MT1", "shell": "routeros", "run": ":put {{var.word}}"}]
    checked = check(with_vars(steps, specs), ALL_IMAGES, ALL)
    nodes = {n["name"]: n for n in deploy_ticket(checked.definition, ALL_IMAGES, project_id=PID,
                                                 project_name="lab-1", values={"word": "a b"})["nodes"]}
    assert nodes["MT1"]["provisioning"][-1]["command"] == labsetup.wrap({"id": "m", "run": ':put "a b"'}, "routeros")


def test_a_failed_step_on_a_value_names_the_node_of_the_project():
    checked = check(with_vars(), ALL_IMAGES, ALL)
    definition = labvars.resolve_nodes(checked.definition, {"keeper": "PC2"})
    failed = labsetup.failure("Mandatory provisioning command failed (exit 1) on node PC2: gns3lab-setup keep exit 1: x",
                              definition)
    assert failed == {"step": "keep", "node": "PC2", "exit_code": 1, "message": "x"}
    assert checked.definition["setup"][1]["node"] == "{{var.keeper}}"  # Not changed in place
    with pytest.raises(labvars.MissingValues):
        labvars.resolve_nodes(checked.definition, {})


# ---------------------------------------------------------------- the check scripts

FILE = {"id": "file", "title": "Пароль в файле", "node": "PC1", "run": "grep -c -- {{var.pw}} /root/s",
        "expect": {"exit": 0, "contains": ["{{var.pw}}"], "match": "^(?P<n>1)$"}}


def checks_of(*scripts, var_names=frozenset({"pw"})):
    return check_definition({"format": "gns3lab.checks/1", "scripts": list(scripts)}, {"PC1", "PC2"},
                            script_nodes={"PC1": {"ok": True, "family": "sh"}, "PC2": {"ok": True, "family": "sh"}},
                            var_names=var_names)


def test_a_check_script_takes_the_values_of_the_lab():
    doc, found = checks_of(FILE)
    assert found == [] and "needs" not in doc["scripts"][0]
    assert scripts_mod.needs_of(doc["scripts"][0]) == []
    assert [(p["path"], p["code"]) for p in checks_of(FILE, var_names=frozenset())[1]] == [
        ("checks.scripts[0].run", "unknown_reference"), ("checks.scripts[0].expect.contains", "unknown_reference")]
    # `var` is no id of a script, and no script to wait for
    assert [(p["path"], p["code"]) for p in checks_of({**FILE, "id": "var"})[1]] == [
        ("checks.scripts[0].id", "bad_name")]
    assert [(p["path"], p["code"]) for p in checks_of({**FILE, "id": "x", "needs": ["var"]})[1]] == [
        ("checks.scripts[0].needs", "unknown_reference")]
    calls = []

    async def execute(node_id, command, timeout, shell):
        calls.append(command)
        return {"exit_code": 0, "stdout": "it's\n" if "it" in command else "1", "stderr": ""}

    results = asyncio.run(scripts_mod.run(doc["scripts"], nonce="ab" * 8, node_ids={"PC1": "n1"},
                                          statuses={"n1": "started"}, exec_shell=True, execute=execute,
                                          lab_values={"pw": "1"}))
    assert calls == ["grep -c -- '1' /root/s"] and results[0]["status"] == "pass"


def test_activity_checks_are_checked_against_the_values_of_the_lab():
    definition = check(with_vars(), ALL_IMAGES, ALL).definition
    doc = {"format": "gns3lab.checks/1", "scripts": [FILE]}
    assert check_checks(doc, definition, ALL_IMAGES)[1] == []
    plain = check(lab_with(copy.deepcopy(PLAIN)), ALL_IMAGES, ALL).definition
    assert {p["code"] for p in check_checks(doc, plain, ALL_IMAGES)[1]} == {"unknown_reference"}


# ---------------------------------------------------------------- sessions (PostgreSQL)

async def workspaces(env):
    async with env.services.store.pool.connection() as conn:
        return await (await conn.execute("SELECT id, vars, ticket FROM workspaces ORDER BY id")).fetchall()


async def test_the_feature_and_the_values_of_a_session(tmp_path, dsn):
    async with make_env(tmp_path, dsn, vmids=(201,), images=ALL_IMAGES) as env:
        assert "setup-vars" in (await env.client.get("/api/v1/info")).json()["features"]
        r = await start_def(env, lab=with_vars(base=SESSION_BASE))
        assert r.status_code == 201, r.text
        sid = r.json()["session_id"]
        values = r.json()["vars"]
        assert set(values) == set(VARS) and values["keeper"] in ("PC1", "PC2")
        await env.run()
        s = (await env.client.get(f"/api/v1/sessions/{sid}")).json()
        assert s["status"] == "running" and s["vars"] == values
        found = (await env.client.get("/api/v1/sessions", params={"user_id": 42, "instance_id": 1})).json()
        assert found["vars"] == values
        # Not in the lists of an activity or of the site
        listed = (await env.client.get("/api/v1/sessions", params={"instance_id": 1})).json()
        assert "vars" not in listed[0]
        # The ticket the slot got has the values; the keeper's command carries the password quoted
        [ws] = await workspaces(env)
        assert ws["vars"] == values
        deployed = env.slots[201].labs[next(iter(env.slots[201].labs))]["ticket"]
        nodes = {n["name"]: n for n in deployed["nodes"]}
        assert f"secret {values['pw']}\n" in nodes["R1"]["provisioning"][-1]["command"]
        assert f"'{values['pw']}'" in nodes[values["keeper"]]["provisioning"][-1]["command"]
        async with env.services.store.pool.connection() as conn:  # The journal of the manager has no values
            events = await (await conn.execute("SELECT kind, detail FROM events")).fetchall()
        assert values["pw"] not in json.dumps(events, default=str)

        # A resumed project keeps its values; a new version of the lab (a new workspace) draws new ones
        await env.client.post(f"/api/v1/sessions/{sid}/stop")
        await env.run()
        again = (await start_def(env, lab=dict(with_vars(base=SESSION_BASE), title="Другое имя"))).json()
        assert again["vars"] == values
        await env.run()
        await env.client.post(f"/api/v1/sessions/{again['session_id']}/stop")
        await env.run()
        other = with_vars(specs={**VARS, "pw": {"type": "password", "length": 40}}, base=SESSION_BASE)
        third = (await start_def(env, lab=other)).json()
        assert len(third["vars"]["pw"]) == 40 and third["vars"]["pw"] != values["pw"]
        assert len(await workspaces(env)) == 2


async def test_a_lab_without_values_has_none_in_its_session(tmp_path, dsn):
    async with make_env(tmp_path, dsn, vmids=(201,), images=ALL_IMAGES) as env:
        r = await start_def(env, lab=lab_with(copy.deepcopy(PLAIN), SESSION_BASE))
        assert r.status_code == 201 and "vars" not in r.json()
        [ws] = await workspaces(env)
        assert ws["vars"] is None


async def test_values_go_with_the_workspace_when_it_is_purged(tmp_path, dsn):
    async with make_env(tmp_path, dsn, vmids=(201,), images=ALL_IMAGES) as env:
        first = (await start_def(env, lab=with_vars(base=SESSION_BASE))).json()
        await env.run()
        await env.client.post(f"/api/v1/sessions/{first['session_id']}/stop")
        await env.run()
        r = await env.client.post("/api/v1/purges", json={"instance_id": 1, "user_id": 42})
        assert r.status_code == 200 and r.json()["pending"] == 0
        assert await workspaces(env) == []
        second = (await start_def(env, lab=with_vars(base=SESSION_BASE))).json()
        [ws] = await workspaces(env)
        assert ws["vars"] == second["vars"]


async def test_a_failed_step_on_a_value_names_the_drawn_node(tmp_path, dsn):
    async with make_env(tmp_path, dsn, vmids=(201,), images=ALL_IMAGES) as env:
        r = await start_def(env, lab=with_vars(base=SESSION_BASE))
        sid, keeper = r.json()["session_id"], r.json()["vars"]["keeper"]
        env.slots[201].fail_next = {"code": "RuntimeError", "message": (
            f"Mandatory provisioning command failed (exit 3) on node {keeper}: gns3lab-setup keep exit 3: denied")}
        await env.run()
        s = (await env.client.get(f"/api/v1/sessions/{sid}")).json()
        assert s["error"]["code"] == "SETUP_FAILED"
        assert s["setup_error"] == {"step": "keep", "node": keeper, "exit_code": 3, "message": "denied"}
