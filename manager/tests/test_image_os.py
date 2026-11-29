"""The system of an image (CONTRACTS 2.6): `os` of the catalog and the family the image tells without it."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from lab_manager.images import Image, load_images

IMAGES = load_images(Path(__file__).resolve().parents[1] / "examples" / "images.json")
QEMU = {"id": "x", "title": "X", "kind": "qemu", "file": "x.qcow2",
        "ram_mb": {"default": 256, "min": 128, "max": 512}, "adapters": {"default": 1, "min": 1, "max": 4}}


def test_the_catalog_os_is_public():
    assert IMAGES["debian12"].public()["os"] == {"family": "linux", "name": "Debian 12 (bookworm)"}
    assert IMAGES["mikrotik-chr7"].public()["os"] == {"family": "routeros", "name": "MikroTik RouterOS 7"}


def test_without_the_field_the_image_tells_the_family():
    assert IMAGES["cisco-iou-l2"].public()["os"] == {"family": "ios"}
    assert IMAGES["vpcs"].public()["os"] == {"family": "vpcs"}
    assert Image(**QEMU, net_config="netplan").public()["os"] == {"family": "linux"}
    # A qemu image without net_config tells nothing: Linux, Windows or an appliance.
    assert "os" not in Image(**QEMU).public()
    assert "os" not in IMAGES["lab-uplink"].public()


def test_a_windows_image_and_one_without_a_name():
    assert Image(**QEMU, os={"family": "windows", "name": "Windows Server 2022"}).public()["os"] == {
        "family": "windows", "name": "Windows Server 2022"}
    assert Image(**QEMU, os={"family": "other"}).public()["os"] == {"family": "other"}


@pytest.mark.parametrize("extra", [
    {"os": {"family": "windows", "name": "W"}, "net_config": "ifupdown"},  # the mechanism says linux
    {"os": {"family": "linux"}, "net_config": "routeros"},
    {"os": {"family": "routeros"}},  # RouterOS images have net_config routeros
    {"os": {"family": "ios"}},
    {"os": {"family": "vpcs"}},
    {"os": {"family": "bsd"}},
    {"os": {"family": "linux", "name": ""}},
    {"os": {"family": "linux", "name": "x\ny"}},
    {"os": {"family": "linux", "name": "x" * 81}},
    {"os": {"family": "linux", "version": "12"}},
    {"os": "linux"},
])
def test_bad_os_is_refused(extra):
    with pytest.raises(ValidationError):
        Image(**{**QEMU, **extra})


def test_an_iou_image_is_ios():
    iou = {**QEMU, "kind": "iou", "file": "i86bi.bin"}
    assert Image(**iou, os={"family": "ios", "name": "IOS 15.7"}).public()["os"]["name"] == "IOS 15.7"
    with pytest.raises(ValidationError):
        Image(**iou, os={"family": "linux"})


def test_a_derived_image_keeps_the_os_of_its_base():
    derived = IMAGES["debian12"].model_copy(update={"id": "d1", "title": "D1", "derived": {"base": "debian12"}})
    assert derived.public()["os"] == IMAGES["debian12"].public()["os"]


def test_the_network_mechanism_is_public():
    """The prompts of the plugin tell how the network of a guest is configured (CONTRACTS 2.6, manager 0.45.0)."""
    assert IMAGES["debian12"].public()["net_config"] == "ifupdown"
    assert IMAGES["mikrotik-chr7"].public()["net_config"] == "routeros"
    assert Image(**QEMU, net_config="networkmanager").public()["net_config"] == "networkmanager"
    for image in (Image(**QEMU), IMAGES["lab-uplink"], IMAGES["cisco-iou-l2"], IMAGES["vpcs"]):
        assert "net_config" not in image.public()
    derived = IMAGES["debian12"].model_copy(update={"id": "d1", "title": "D1", "derived": {"base": "debian12"}})
    assert derived.public()["net_config"] == "ifupdown"
    # The public view still carries no file and no slot options
    assert {"file", "slot"}.isdisjoint(IMAGES["debian12"].public())
