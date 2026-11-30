"""The example lab of docs/lab-setup/examples/office-same-ip: a password of SW1 per student, kept in a file on a node
drawn per student (docs/lab-setup/README.md §13, §15).

The example is meant to be pasted into the lab editor, so this test keeps it valid for the manager as it is: the lab
with its values and steps passes `check`, and the ticket of a project carries the values where the steps want them.
"""

import json
from pathlib import Path

import pytest

from test_labdef import ALL, ROOT

from lab_manager import labsetup, labvars
from lab_manager.images import load_images
from lab_manager.labdef import check, deploy_ticket

EXAMPLE = Path(__file__).resolve().parents[2] / "docs" / "lab-setup" / "examples" / "office-same-ip"
pytestmark = pytest.mark.skipif(not EXAMPLE.is_dir(), reason="the docs are not in this tree (a release of the manager)")

IMAGES = load_images(ROOT / "examples" / "images.json")
HOSTS = ["BUH1", "BUH2", "SALE1", "SALE2", "MGR1", "MGR2"]


def load(name):
    return json.loads((EXAMPLE / name).read_text(encoding="utf-8"))


def lab():
    definition = load("lab.json")
    part = load("setup.json")
    definition.update(vars=part["vars"], setup=part["setup"])
    return definition


def project(definition, n):
    """The values and the ticket of the n-th project of the lab."""
    values = labvars.generate(definition)
    ticket = deploy_ticket(definition, IMAGES, project_id=f"5d1c7a52-3b8e-4c1f-9a0d-6e2f4b8c1a{n:02d}",
                           project_name=f"lab-{n}", values=values)
    return values, {node["name"]: node for node in ticket["nodes"]}


def test_the_lab_with_its_values_and_steps_is_valid():
    checked = check(lab(), IMAGES, ALL)
    assert checked.warnings == ()
    assert checked.definition["vars"] == {"pw": {"type": "password", "length": 8, "charset": "alnum"},
                                          "keeper": {"type": "node", "from": HOSTS}}
    assert [s["node"] for s in checked.definition["setup"]] == ["SW1", "{{var.keeper}}"]


def test_the_password_goes_to_sw1_and_to_the_file_of_one_drawn_host():
    definition = check(lab(), IMAGES, ALL).definition
    secret = next(s for s in definition["setup"] if s["id"] == "secret")
    for n in range(20):
        values, nodes = project(definition, n)
        assert values["keeper"] in HOSTS and len(values["pw"]) == 8
        console = nodes["SW1"]["provisioning"][-1]["command"]
        assert f"username cisco privilege 15 secret {values['pw']}\n" in console
        assert "{{var." not in console
        # The step lands on exactly one host: the drawn one, the password quoted for /bin/sh
        holders = [name for name in HOSTS if nodes[name].get("provisioning")]
        assert holders == [values["keeper"]]
        command = nodes[values["keeper"]]["provisioning"][-1]["command"]
        run = secret["run"].replace("{{var.pw}}", f"'{values['pw']}'")
        assert command == labsetup.wrap({"id": "secret", "run": run}, "sh")
        assert f"printf 'cisco / %s\\n' '{values['pw']}' > /root/cisco_secret.txt" in command


def test_every_project_draws_its_own_values():
    definition = check(lab(), IMAGES, ALL).definition
    drawn = [project(definition, n)[0] for n in range(30)]
    assert len({v["pw"] for v in drawn}) == 30
    assert len({v["keeper"] for v in drawn}) > 1
