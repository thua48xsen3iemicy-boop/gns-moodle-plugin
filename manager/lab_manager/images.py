"""Image catalog (plugin request П10): what labs defined in Moodle may run, from IMAGES_FILE.

The administrator describes every image installed on the slots: an id for the plugin, the file
on the slots and the node parameters that are never taken from Moodle (disk interface, CLI
prompt, provisioning...). The plugin gets only what its lab editor needs (public()).

console_type: telnet (default), vnc (QEMU screen instead of a serial console; qemu images only) or none
(no console for anybody). A vnc image makes the manager put `console: "vnc"` into the node of the
slot's ticket (labdef.deploy_ticket); nodes of other images get no such field.

net_config (qemu only): which mechanism configures the network inside the guest - ifupdown, networkmanager, netplan,
networkd, or routeros (MikroTik CHR: a RouterOS script instead of /bin/sh). It is what lets the lab constructor
preconfigure addresses (netconfig.py, lab constructor README §4.1); an image without it (and not vpcs) cannot be a
member of a segment. `preconfig` in public() says whether it can. public() also gives the mechanism itself, so that the
prompts of the plugin tell a neural network how the network of the guest is configured (CONTRACTS 2.6).

random_ifnames (qemu with a /bin/sh net_config only): the guest can take random interface names (ifnames.py), so the
lab editor offers the teacher a checkbox for nodes of the image. public() carries `random_ifnames: true` then.

extra_disks (qemu only): the teacher may give a node of the image additional blank disks (node field `disks`,
CONTRACTS 2.6 and 4.2). public() then carries how many and how large; the numbers are the manager's, not the catalog's.

extra_consoles (qemu, telnet console, guest agent, Linux guest): the teacher may give a node of the image additional serial
console lines ttyS1..ttyS3 with their own login (node field `extra_consoles`, CONTRACTS 2.6, 4.2, 6.4). The slot starts
serial-getty on them through the agent, so RouterOS, the ISP and images without an agent cannot have them. public() then
carries `{"max": 3}`; the number is the manager's: the kernel makes four 8250 ports and ttyS0 is the node's console.

qga (qemu only): false for an image without a QEMU guest agent. Nodes of the image get `qga: false` in the slot's ticket
(labdef.deploy_ticket): the slot never asks them anything (no facts, no guest shutdown). Absent means true, and nodes of
other images get no such field. Everything that works through the agent - net_config, random_ifnames, role, uplink_port,
slot.provisioning - is refused with it. Not in public().

slot.cpu (qemu only): the QEMU CPU model and its flags, the value of "-cpu" (CONTRACTS 2.6, 4.2). It reaches the ticket
as NodeSpec.cpu through the slot options. Without it the slot uses its own default, "host".

slot.machine (qemu only): the QEMU machine type, e.g. "pc-q35-2.11" (NodeSpec.machine, "-machine type="). Without it
QEMU's default "pc" (i440fx). The type must exist in the QEMU of the slots: `qemu-system-x86_64 -machine help`.

slot.firmware (qemu only): "uefi" for images that boot only under UEFI (NodeSpec.firmware; the slot boots OVMF). Without
it SeaBIOS. No Secure Boot; the image must boot with empty UEFI variables (\\EFI\\BOOT\\BOOTX64.EFI).

slot.adapter_type (qemu only): the network adapter model, e.g. "virtio-net-pci" (NodeSpec.adapter_type). Without it
"e1000". The guest needs a driver for it.

iso_source (qemu with a guest agent only): the directory of the guest, an absolute POSIX path ("/root/to-iso") or a Windows
path ("C:\\ToISO"), whose files a student may turn into an ISO image (CONTRACTS 2.12, 4.7). iso_target (qemu only): nodes of the
image take that image into their CD-ROM drive. Only the administrator names the directory; public() carries just
`iso_source: true` and `iso_target: true`.

credentials (any kind): the default accounts of the image, up to four {username, password, note}, so a student finds the
login in the node card instead of asking for it. The password is shown to everybody who sees the lab: put only the
well-known defaults of a lab image here. An empty password means none; `note` is a short hint ("asks for a new password").
about (any kind): a few paragraphs about the system of the image (what it is, who makes it, since when, a fact or two) for
the node card. Plain text, a newline starts a paragraph. Both texts - `about` and `note` - are one string or one per
Moodle language, {"ru": "...", "en": "..."}. public() carries both as they are; a derived image keeps those of its base.

os (any kind): the system of the image for the prompts for a neural network (CONTRACTS 2.6): {"family": "linux" | "windows" |
"routeros" | "ios" | "vpcs" | "other", "name": "Debian 12 (bookworm)"}. The family must fit the image (iou is ios, vpcs is
vpcs, net_config routeros is routeros and the other mechanisms linux); without the field public() gives the family these
tell, and nothing for a qemu image without net_config. A derived image keeps the os of its base.

busy_cpus (iou and qemu): how many CPUs a node of the image keeps busy all the time, idle or not (Cisco IOSv/IOL,
some proprietary images spin on their CPU). Placement counts them as real CPUs of the Proxmox node, never
overcommitted (orchestrator.placement); other vCPUs share the node's CPUs by NODE_CPU_OVERCOMMIT. An iou node takes
at most 1, a qemu node at most its cpus.max (1 without cpus); a node never counts more than its own vCPUs. Default 0.
Never told to the plugin.

Port names follow GNS3 2.2.61 without port_name_format (slot ALIGNMENT §4, В8):
iou Ethernet{adapter}/{port} (4 ports per adapter), qemu Ethernet{adapter}, vpcs Ethernet0.
"""

import json
import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

IMAGE_ID_RE = r"^[a-z0-9][a-z0-9._-]{0,63}$"
PORT_NAMES = {"iou": "Ethernet{adapter}/{port}", "qemu": "Ethernet{adapter}", "vpcs": "Ethernet{adapter}"}
PORTS_PER_ADAPTER = {"iou": 4, "qemu": 1, "vpcs": 1}
DEFAULT_SYMBOLS = {"iou": ":/symbols/router.svg", "qemu": ":/symbols/computer.svg",
                   "vpcs": ":/symbols/vpcs_guest.svg"}
MECHANISMS = ("ifupdown", "networkmanager", "netplan", "networkd")  # netconfig.MECHANISMS: /bin/sh guests
MAX_EXTRA_DISKS = 3  # GNS3 2.2.61 has hda..hdd, hda is the image
MAX_EXTRA_CONSOLES = 3  # ttyS1..ttyS3: the kernel makes four 8250 ports by default, ttyS0 is the node's console
EXTRA_DISK_GB = {"default": 1, "min": 1, "max": 20}
# slot.cpu: the value of QEMU "-cpu" (NodeSpec.cpu). The same pattern as slot/api/models.py CPU_PATTERN: no spaces
# and no "%", so the value never becomes another QEMU option.
CPU_PATTERN = (
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
    r"(,[+-]?[A-Za-z0-9][A-Za-z0-9._-]{0,63}(=[A-Za-z0-9._-]{1,64})?){0,32}$"
)
# slot.machine: the QEMU machine type, "-machine type=" (NodeSpec.machine). slot/api/models.py MACHINE_PATTERN.
MACHINE_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"
# slot.adapter_type: the QEMU network adapter models (NodeSpec.adapter_type). slot/api/models.py AdapterType.
AdapterType = Literal["e1000", "e1000e", "virtio-net-pci", "vmxnet3", "rtl8139"]
# iso_source: slot/api/models.py ISO_PATH_PATTERN. No control characters: the slot quotes it into a guest shell command.
ISO_PATH_PATTERN = r"^(/|[A-Za-z]:\\)[^\x00-\x1f\x7f]{0,254}$"
# Texts for people (credentials, about): no control characters; about keeps its newlines (paragraphs).
LINE_PATTERN = r"^[^\x00-\x1f\x7f]*$"
TEXT_PATTERN = r"^[^\x00-\x09\x0b-\x1f\x7f]*$"
LANG_PATTERN = r"^[a-z]{2,3}(_[a-z0-9]{1,8})*$"  # Moodle language codes: "ru", "en", "pt_br"
Lang = Annotated[str, StringConstraints(pattern=LANG_PATTERN)]
NoteText = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=LINE_PATTERN)]
AboutText = Annotated[str, StringConstraints(min_length=1, max_length=2000, pattern=TEXT_PATTERN)]
# One string for every language, or one per Moodle language; the plugin picks the language of the page.
Note = NoteText | Annotated[dict[Lang, NoteText], Field(min_length=1, max_length=16)]
About = AboutText | Annotated[dict[Lang, AboutText], Field(min_length=1, max_length=16)]
VPCS_MEMORY_MB = 32  # Counted for the CT size; VPCS has no memory setting


class ImageError(RuntimeError):
    pass


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Range(Strict):
    default: int
    min: int
    max: int

    @model_validator(mode="after")
    def ordered(self):
        if not self.min <= self.default <= self.max:
            raise ValueError("needs min <= default <= max")
        return self


class ProvisionCommand(Strict):
    command: str = Field(min_length=1, max_length=8192)
    timeout_seconds: int = Field(default=20, ge=1, le=120)


class Credential(Strict):
    """A default account of an image, shown in the node card (CONTRACTS 2.6)."""

    username: str = Field(min_length=1, max_length=64, pattern=LINE_PATTERN)
    password: str = Field(max_length=128, pattern=LINE_PATTERN)  # "": no password
    note: Note | None = None


OsFamily = Literal["linux", "windows", "routeros", "ios", "vpcs", "other"]


class OsInfo(Strict):
    """The system of an image (CONTRACTS 2.6): its family and, optionally, its name and version."""

    family: OsFamily
    name: str | None = Field(default=None, min_length=1, max_length=80, pattern=LINE_PATTERN)


class SlotOptions(Strict):
    """NodeSpec fields of the slot that belong to the image, never to a lab from Moodle."""

    disk_interface: Literal["virtio", "ide", "sata", "scsi"] | None = None
    cli_prompt: str | None = Field(default=None, min_length=1, max_length=256)
    l1_keepalives: bool | None = None
    provisioning: list[ProvisionCommand] = Field(default_factory=list, max_length=32)
    startup_script: str | None = Field(default=None, max_length=8192)  # VPCS only
    # QEMU only: "-cpu" of the nodes, e.g. "host" or "SandyBridge,+rdrand,+avx2". Absent: the slot's default ("host").
    cpu: str | None = Field(default=None, max_length=512, pattern=CPU_PATTERN)
    # QEMU only: the machine type of the nodes, e.g. "pc-q35-2.11" or "q35". Absent: QEMU's default ("pc").
    machine: str | None = Field(default=None, pattern=MACHINE_PATTERN)
    # QEMU only: the firmware of the nodes; "uefi" boots OVMF. Absent: SeaBIOS.
    firmware: Literal["uefi"] | None = None
    # QEMU only: the network adapter model of the nodes, e.g. "virtio-net-pci". Absent: the slot's "e1000".
    adapter_type: AdapterType | None = None


class Image(Strict):
    _family: str | None = None

    @property
    def limit_id(self):
        return self._family or (self.derived["base"] if self.derived else self.id)

    id: str = Field(pattern=IMAGE_ID_RE)
    title: str = Field(min_length=1, max_length=120)
    kind: Literal["iou", "qemu", "vpcs"]
    category: str = Field(default="other", pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    symbol: str | None = Field(default=None, max_length=200)
    console_type: Literal["telnet", "vnc", "none"] = "telnet"
    net_config: Literal["ifupdown", "networkmanager", "netplan", "networkd", "routeros"] | None = None
    file: str | None = Field(default=None, max_length=255)  # Basename in /opt/gns3/images/{QEMU,IOU}
    ram_mb: Range | None = None
    cpus: Range | None = None
    adapters: Range | None = None
    capture: bool | None = None
    random_ifnames: bool = False
    extra_disks: bool = False
    extra_consoles: bool = Field(default=False, strict=True)
    uplink_port: int | None = Field(default=None, strict=True, ge=0, le=15)
    # What a node of the image is beyond its kind (NodeSpec.role, CONTRACTS 4.2): "switch" is the Linux switch,
    # the only node the slot asks switch.net and switch.fdb. Never told by the guest.
    role: Literal["switch"] | None = None
    qga: bool = Field(default=True, strict=True)  # False: no guest agent in the image (CONTRACTS 2.6, 4.2)
    busy_cpus: int = Field(default=0, strict=True, ge=0, le=16)  # CPUs a node keeps busy all the time (placement)
    iso_source: str | None = Field(default=None, pattern=ISO_PATH_PATTERN)  # CONTRACTS 2.12
    iso_target: bool = Field(default=False, strict=True)
    os: OsInfo | None = None  # CONTRACTS 2.6, the prompts for a neural network
    credentials: list[Credential] = Field(default_factory=list, max_length=4)  # CONTRACTS 2.6, node card
    about: About | None = None  # CONTRACTS 2.6, node card
    sha256: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    derived: dict | None = None
    featured: bool = False
    retired: bool = False
    slot: SlotOptions = Field(default_factory=SlotOptions)

    @model_validator(mode="after")
    def fits_the_slot(self):
        # Bounds of slot/api/models.py NodeSpec, so a valid lab never fails in the slot.
        if self.kind == "vpcs":
            if self.file or self.ram_mb or self.cpus or self.adapters:
                raise ValueError("vpcs takes no file, ram_mb, cpus or adapters")
        else:
            if not self.file or self.file in (".", "..") or "/" in self.file or "\\" in self.file:
                raise ValueError(f"{self.kind} needs a file name (no path)")
            if not self.ram_mb or not self.adapters:
                raise ValueError(f"{self.kind} needs ram_mb and adapters")
            if not (128 <= self.ram_mb.min and self.ram_mb.max <= 32768):
                raise ValueError("ram_mb must stay within 128..32768")
            if not (1 <= self.adapters.min and self.adapters.max <= 16):
                raise ValueError("adapters must stay within 1..16")
        if self.cpus and (self.kind != "qemu" or not (1 <= self.cpus.min and self.cpus.max <= 16)):
            raise ValueError("cpus is for qemu only, within 1..16")
        if self.net_config is not None and self.kind != "qemu":
            raise ValueError("net_config is for qemu only")
        if self.random_ifnames and (self.kind != "qemu" or self.net_config not in MECHANISMS):
            raise ValueError("random_ifnames needs qemu and net_config ifupdown, networkmanager, netplan or networkd")
        if self.extra_disks and (self.kind != "qemu" or self.uplink_port is not None):
            raise ValueError("extra_disks is for qemu images without uplink_port")
        if self.extra_consoles and (self.kind != "qemu" or self.console_type != "telnet" or not self.qga
                                    or self.uplink_port is not None or self.net_config == "routeros"):
            raise ValueError("extra_consoles is for qemu images with a telnet console and a guest agent, "
                             "without uplink_port and not RouterOS")
        if self.busy_cpus and self.kind == "vpcs":
            raise ValueError("busy_cpus is for iou and qemu only")
        if self.kind == "iou" and self.busy_cpus > 1:
            raise ValueError("busy_cpus of an iou image is 0 or 1")
        if self.kind == "qemu" and self.busy_cpus > (self.cpus.max if self.cpus else 1):
            raise ValueError("busy_cpus of a qemu image cannot exceed its cpus.max (1 without cpus)")
        if self.console_type == "vnc" and self.kind != "qemu":
            raise ValueError("console_type vnc is for qemu only")  # CONTRACTS 2.6
        if self.uplink_port is not None:
            if self.kind != "qemu" or self.uplink_port != 0 or self.adapters.min < 2:
                raise ValueError("ISP images need qemu, uplink_port 0 and at least two adapters")
            if self.console_type != "none" or self.net_config is not None or self.capture is True:
                raise ValueError("ISP images have no console, network preconfiguration or capture")
            self.capture = False
        if self.role is not None and (self.kind != "qemu" or self.uplink_port is not None):
            raise ValueError("role is for qemu images without uplink_port")
        if not self.qga:
            if self.kind != "qemu":
                raise ValueError("qga false is for qemu only")
            if (self.net_config is not None or self.random_ifnames or self.role is not None
                    or self.uplink_port is not None or self.slot.provisioning):
                raise ValueError("qga false excludes net_config, random_ifnames, role, uplink_port and slot.provisioning")
        if self.iso_source is not None and (self.kind != "qemu" or not self.qga or self.uplink_port is not None):
            raise ValueError("iso_source is for qemu images with a guest agent and without uplink_port")
        if self.iso_target and (self.kind != "qemu" or self.uplink_port is not None):
            raise ValueError("iso_target is for qemu images without uplink_port")
        if self.os is not None and self.os.family != (self.os_family or self.os.family):
            raise ValueError(f"os.family of this image is {self.os_family}")
        if self.os is not None and self.kind == "qemu" and self.os.family in ("ios", "vpcs"):
            raise ValueError("os.family ios is for iou and vpcs for vpcs images")
        if self.os is not None and self.os.family == "routeros" and self.net_config != "routeros":
            raise ValueError("os.family routeros needs net_config routeros")
        if self.slot.cli_prompt is not None:
            try:
                pattern = re.compile(self.slot.cli_prompt.encode())
            except re.error as exc:
                raise ValueError("slot.cli_prompt is not a valid regular expression") from exc
            if pattern.search(b""):
                raise ValueError("slot.cli_prompt must not match an empty response")
        if self.slot.cpu is not None and self.kind != "qemu":
            raise ValueError("slot.cpu is for qemu only")
        if self.slot.machine is not None and self.kind != "qemu":
            raise ValueError("slot.machine is for qemu only")
        if self.slot.firmware is not None and self.kind != "qemu":
            raise ValueError("slot.firmware is for qemu only")
        if self.slot.adapter_type is not None and self.kind != "qemu":
            raise ValueError("slot.adapter_type is for qemu only")
        if self.slot.startup_script is not None and self.kind != "vpcs":
            raise ValueError("slot.startup_script is for vpcs only")
        if self.kind == "iou" and any("\n" in c.command or "\r" in c.command for c in self.slot.provisioning):
            raise ValueError("IOL provisioning commands must be single lines")
        return self

    @property
    def preconfig(self) -> bool:
        """Whether the lab constructor can set the network of a node with this image."""
        return self.kind == "vpcs" or self.net_config is not None

    @property
    def os_family(self) -> str | None:
        """The family of the system that the image itself tells: by its kind and its network mechanism."""
        if self.kind == "iou":
            return "ios"
        if self.kind == "vpcs":
            return "vpcs"
        if self.net_config == "routeros":
            return "routeros"
        if self.net_config in MECHANISMS:
            return "linux"
        return None

    def os_public(self) -> dict | None:
        """The system as the plugin gets it: the catalog's own, else the family the image tells, else nothing."""
        if self.os is not None:
            return self.os.model_dump(exclude_none=True)
        return {"family": self.os_family} if self.os_family else None

    def card(self) -> dict:
        """What the node card shows about the image: its default accounts and a word about its system."""
        return {
            **({"credentials": [c.model_dump(exclude_none=True) for c in self.credentials]} if self.credentials else {}),
            **({"about": self.about} if self.about is not None else {}),
        }

    def public(self) -> dict:
        """What the plugin's editor gets: no file names, no slot options."""
        return {
            "id": self.id, "title": self.title, "kind": self.kind, "category": self.category,
            "symbol": self.symbol or DEFAULT_SYMBOLS[self.kind], "console_type": self.console_type,
            "ram_mb": self.ram_mb.model_dump() if self.ram_mb else None,
            "cpus": self.cpus.model_dump() if self.cpus else None,
            "adapters": self.adapters.model_dump() if self.adapters else None,
            "port_name": PORT_NAMES[self.kind], "ports_per_adapter": PORTS_PER_ADAPTER[self.kind],
            "preconfig": self.preconfig,
            "capture": self.kind == "qemu" if self.capture is None else self.capture,
            **({"uplink_port": self.uplink_port} if self.uplink_port is not None else {}),
            # The plugin picks console snippets by it; only RouterOS images carry the field (CONTRACTS 2.6).
            **({"guest": "routeros"} if self.net_config == "routeros" else {}),
            **({"net_config": self.net_config} if self.net_config is not None else {}),
            **({"random_ifnames": True} if self.random_ifnames else {}),
            **({"iso_source": True} if self.iso_source is not None else {}),
            **({"iso_target": True} if self.iso_target else {}),
            **({"extra_disks": {"max": MAX_EXTRA_DISKS, "size_gb": dict(EXTRA_DISK_GB)}} if self.extra_disks else {}),
            **({"extra_consoles": {"max": MAX_EXTRA_CONSOLES}} if self.extra_consoles else {}),
            **({"os": self.os_public()} if self.os_public() else {}),
            **self.card(),
            **({"retired": self.retired} if self.retired or self.derived else {}),
            **({"derived": self.derived, "featured": self.featured} if self.derived else {}),
        }


def load_images(path: Path) -> dict[str, Image]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ImageError(f"Cannot read {path}: {type(exc).__name__}") from exc
    items = raw.get("images") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise ImageError(f"{path} must be {{\"images\": [...]}}")
    images = {}
    for i, item in enumerate(items):
        try:
            image = Image.model_validate(item)
        except ValidationError as exc:
            where = "; ".join(".".join(map(str, e["loc"])) + ": " + e["msg"]
                              for e in exc.errors(include_input=False, include_url=False))
            raise ImageError(f"{path}: images[{i}]: {where}") from exc
        if image.id in images:
            raise ImageError(f"{path}: duplicate image id {image.id}")
        images[image.id] = image
    return images
