"""The node card of an image (CONTRACTS 2.6): its default accounts and a word about its system."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from lab_manager.images import Image, load_images
from lab_manager.labdef import reference_topology

IMAGES = load_images(Path(__file__).resolve().parents[1] / "examples" / "images.json")
BASE = {"id": "x", "title": "X", "kind": "qemu", "file": "x.qcow2",
        "ram_mb": {"default": 256, "min": 128, "max": 512}, "adapters": {"default": 1, "min": 1, "max": 4}}


def test_the_card_is_public_and_optional():
    chr7 = IMAGES["mikrotik-chr7"].public()
    assert chr7["credentials"] == [{"username": "admin", "password": "", "note": {
        "ru": "при первом входе попросит задать новый пароль", "en": "asks for a new password at the first login"}}]
    assert set(chr7["about"]) == {"ru", "en"}
    assert IMAGES["debian12"].public()["credentials"] == [{"username": "root", "password": "gns3"}]
    plain = IMAGES["cisco-iou-l2"].public()
    assert "credentials" not in plain and "about" not in plain


def test_one_text_for_every_language_and_no_note():
    image = Image(**BASE, credentials=[{"username": "u", "password": "p"}], about="Line one.\nLine two.")
    assert image.public()["credentials"] == [{"username": "u", "password": "p"}]
    assert image.public()["about"] == "Line one.\nLine two."
    assert Image(**{**BASE, "kind": "vpcs", "file": None, "ram_mb": None, "adapters": None},
                 credentials=[{"username": "u", "password": ""}]).public()["credentials"]


@pytest.mark.parametrize("extra", [
    {"credentials": [{"username": "", "password": "p"}]},
    {"credentials": [{"username": "u"}]},  # the password is explicit, "" for none
    {"credentials": [{"username": "u", "password": 123}]},
    {"credentials": [{"username": "u\n", "password": "p"}]},
    {"credentials": [{"username": "u", "password": "p", "extra": 1}]},
    {"credentials": [{"username": "u", "password": "p", "note": ""}]},
    {"credentials": [{"username": f"u{i}", "password": "p"} for i in range(5)]},
    {"about": ""},
    {"about": "x" * 2001},
    {"about": "tab\there"},
    {"about": {}},
    {"about": {"Russian": "текст"}},
    {"about": {"ru": ""}},
    {"about": ["text"]},
])
def test_bad_cards_are_refused(extra):
    with pytest.raises(ValidationError):
        Image(**BASE, **extra)


def test_the_reference_of_a_session_does_not_carry_it():
    # The plugin draws the reference of a library lab itself (lab_definition::to_topology), from GET /images; a catalog
    # lab is its lab.gns3. The reference of the manager only gives the live topology symbols and the guest by name.
    definition = {"nodes": [{"name": "R1", "image": "mikrotik-chr7"}]}
    node = reference_topology(definition, IMAGES)["topology"]["nodes"][0]
    assert "credentials" not in node and "about" not in node and "os" not in node


def test_a_derived_image_keeps_the_card_of_its_base():
    base = IMAGES["debian12"]
    derived = base.model_copy(update={"id": "d1", "title": "D1", "derived": {"base": "debian12"}})
    assert derived.public()["credentials"] == base.public()["credentials"]
    assert derived.public()["about"] == base.public()["about"]
