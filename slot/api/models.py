"""Initial ticket format. A published lab template will eventually generate this ticket."""

import re
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, Strict, model_serializer, model_validator


# The value of QEMU "-cpu": a model and its flags, "host" or "SandyBridge,+rdrand,+avx2" (CONTRACTS.md 4.2).
# No spaces and no "%": GNS3 splits the options with shlex and substitutes %...% placeholders, so the value
# can never become another QEMU option. The manager checks the catalog with the same pattern.
CPU_PATTERN = (
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
    r"(,[+-]?[A-Za-z0-9][A-Za-z0-9._-]{0,63}(=[A-Za-z0-9._-]{1,64})?){0,32}$"
)

# The QEMU machine type, the value of "-machine type=": "pc-q35-2.11", "q35", "pc-i440fx-8.2" (CONTRACTS.md 4.2).
# Only the type, no properties: no comma, no spaces, no "%". The manager checks the catalog with the same pattern.
MACHINE_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"

# QEMU network adapter models a node may have (CONTRACTS.md 4.2): GNS3 passes the value as "-device <model>". The
# manager checks the catalog against the same list.
AdapterType = Literal["e1000", "e1000e", "virtio-net-pci", "vmxnet3", "rtl8139"]
DEFAULT_ADAPTER_TYPE = "e1000"

# A provisioning command of an IOL node: lines of printable ASCII (CONTRACTS.md 4.2, `iol-console`).
IOL_COMMAND = re.compile(r"[\x20-\x7e\n]+")


class ProvisionCommand(BaseModel):
    command: str = Field(min_length=1, max_length=8192)
    timeout_seconds: int = Field(default=20, ge=1, le=120)


class DiskSpec(BaseModel):
    model_config = {"extra": "forbid"}
    size_gb: int = Field(ge=1, le=64, strict=True)


class NodeSpec(BaseModel):
    name: str = Field(
        min_length=1, max_length=80, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"
    )
    kind: Literal["qemu", "iou", "vpcs"]
    x: int = 0
    y: int = 0
    image: str | None = None  # Basename inside standard GNS3 images directory
    ram_mb: int = Field(default=1024, ge=128, le=32768)
    cpus: int = Field(default=1, ge=1, le=16)
    adapters: int = Field(default=1, ge=1, le=16)  # QEMU only
    ethernet_adapters: int = Field(default=1, ge=1, le=16)  # IOL: 4 ports per adapter
    disk_interface: Literal["virtio", "ide", "sata", "scsi"] = "virtio"
    cli_prompt: str = Field(
        default=r"(?m)^[^\r\n]+[>#]\s*$", min_length=1, max_length=256
    )
    provisioning: list[ProvisionCommand] = Field(default_factory=list)
    # QEMU only. False: the image has no guest agent (CONTRACTS.md 4.2). The node gets no QGA channel,
    # readiness is its console port, no collector asks it, shutdown and guest commands are refused at once.
    # Dumped as before (true included): the representation of existing tickets does not change.
    qga: bool = True
    l1_keepalives: bool = True
    startup_script: str = ""  # VPCS only
    # QEMU only. "telnet" is the serial console; "vnc" is the graphic screen and the node then
    # has no serial console at all (CONTRACTS.md 4.2).
    console: Literal["telnet", "vnc"] = "telnet"
    # IOL only: the text of startup-config, put into the node's NVRAM once, when the project is
    # created, before the node first starts (CONTRACTS.md 4.2). Printable ASCII and "\n".
    nvram_config: str | None = Field(default=None, max_length=65536)
    # QEMU only: the adapter that is the outer port of the "Internet" node. The slot gives it the
    # SLOT_UPLINK_MAC and links it to a cloud node on eth1 (CONTRACTS.md 4.2). At most one per ticket.
    uplink_port: int | None = Field(default=None, ge=0, le=15)
    # QEMU only: what the node is beyond its kind, from the image catalog. "switch" is the Linux switch
    # (images/linux-switch): only such a node is asked the switch.net and switch.fdb collectors
    # (CONTRACTS.md 4.2, 4.6). A guest is never asked what it is for: a student could answer anything.
    role: Literal["switch"] | None = None
    # QEMU only: additional blank disks, hdb..hdd in this order, on the disk interface of the image.
    # Clones of blank.qcow2 grown to size_gb before the first start (CONTRACTS.md 4.2, api/disks.py).
    disks: list[DiskSpec] = Field(default_factory=list, max_length=3)
    # QEMU only: "-cpu" of the node, from the image catalog. Absent: SLOT_QEMU_CPU of the slot ("host" by default).
    cpu: str | None = Field(default=None, max_length=512, pattern=CPU_PATTERN)
    # QEMU only: "-machine type=" of the node, from the image catalog. Absent: GNS3 leaves QEMU's default ("pc").
    machine: str | None = Field(default=None, pattern=MACHINE_PATTERN)
    # QEMU only: the firmware of the node, from the image catalog. "uefi": OVMF with its own variables store (GNS3's
    # "uefi" property). Absent: GNS3's default, SeaBIOS.
    firmware: Literal["uefi"] | None = None
    # QEMU only: the network adapter model of the node, from the image catalog (GNS3's "adapter_type"). Absent: "e1000".
    adapter_type: AdapterType | None = None
    # QEMU only, telnet console and a guest agent: additional serial console lines ttyS1..ttyS<n> of the node, each with its
    # own login (CONTRACTS.md 4.2, 6.4, api/lines.py).
    extra_consoles: int | None = Field(default=None, ge=1, le=3, strict=True)

    @model_serializer(mode="wrap")
    def omit_default_console(self, handler) -> dict[str, Any]:
        # The dumped ticket is the project passport (compared on every repeated deploy and
        # stored in the lab record) and part of the idempotency fingerprint. The default
        # "telnet" must not appear in it: records written before this field existed, and a
        # manifest that omits it, keep their exact representation. The same holds for an absent
        # nvram_config: only a node the Manager preconfigured carries it. The same for uplink_port, role
        # and an empty disks.
        data = handler(self)
        if isinstance(data, dict):
            if data.get("console") == "telnet":
                del data["console"]
            if data.get("nvram_config") is None:
                data.pop("nvram_config", None)
            if data.get("uplink_port") is None:
                data.pop("uplink_port", None)
            if data.get("role") is None:
                data.pop("role", None)
            if not data.get("disks"):
                data.pop("disks", None)
            if data.get("cpu") is None:
                data.pop("cpu", None)
            if data.get("machine") is None:
                data.pop("machine", None)
            if data.get("firmware") is None:
                data.pop("firmware", None)
            if data.get("adapter_type") is None:
                data.pop("adapter_type", None)
            if data.get("extra_consoles") is None:
                data.pop("extra_consoles", None)
        return data

    @model_validator(mode="after")
    def image_is_safe(self):
        if self.kind == "iou":
            try:
                pattern = re.compile(self.cli_prompt.encode())
            except re.error as exc:
                raise ValueError("Invalid CLI prompt pattern") from exc
            if pattern.search(b""):
                raise ValueError("CLI prompt must not match an empty response")
            # A command of an IOL node is typed into its console line by line (`iol-console`, api/cli.py): printable
            # ASCII and line feeds, what a teacher types at a Cisco prompt.
            if any(not IOL_COMMAND.fullmatch(c.command) for c in self.provisioning):
                raise ValueError("IOL commands must be printable ASCII lines")
        if self.kind in ("qemu", "iou") and not self.image:
            raise ValueError(f"image is required for {self.kind}")
        if self.console == "vnc" and self.kind != "qemu":
            raise ValueError("console vnc is only supported for qemu nodes")
        if self.uplink_port is not None:
            if self.kind != "qemu":
                raise ValueError("uplink_port is only supported for qemu nodes")
            if self.uplink_port >= self.adapters:
                raise ValueError("uplink_port must be less than adapters")
        if self.role is not None and self.kind != "qemu":
            raise ValueError("role is only supported for qemu nodes")
        if self.role is not None and self.uplink_port is not None:
            raise ValueError("a node with uplink_port has no role")
        if not self.qga:
            if self.kind != "qemu":
                raise ValueError("qga false is only supported for qemu nodes")
            if self.provisioning:
                raise ValueError("a node without qga has no provisioning")
            if self.role is not None or self.uplink_port is not None:
                raise ValueError("a node without qga has no role or uplink_port")
        if self.cpu is not None and self.kind != "qemu":
            raise ValueError("cpu is only supported for qemu nodes")
        if self.machine is not None and self.kind != "qemu":
            raise ValueError("machine is only supported for qemu nodes")
        if self.firmware is not None and self.kind != "qemu":
            raise ValueError("firmware is only supported for qemu nodes")
        if self.adapter_type is not None and self.kind != "qemu":
            raise ValueError("adapter_type is only supported for qemu nodes")
        if self.disks and self.kind != "qemu":
            raise ValueError("disks are only supported for qemu nodes")
        if self.extra_consoles is not None:
            if self.kind != "qemu":
                raise ValueError("extra_consoles is only supported for qemu nodes")
            if self.console != "telnet":
                raise ValueError("extra_consoles needs the telnet console")
            if not self.qga:
                raise ValueError("extra_consoles needs the guest agent")
        if self.nvram_config is not None:
            if self.kind != "iou":
                raise ValueError("nvram_config is only supported for iou nodes")
            if any(c != "\n" and not " " <= c <= "~" for c in self.nvram_config):
                raise ValueError("nvram_config must be printable ASCII and newlines")
        if self.image and (
            self.image in (".", "..") or "/" in self.image or "\\" in self.image
        ):
            raise ValueError("image must be a filename, not a path")
        return self


class Endpoint(BaseModel):
    node: str
    adapter: int = Field(default=0, ge=0)
    port: int = Field(default=0, ge=0)


class LinkSpec(BaseModel):
    a: Endpoint
    b: Endpoint


class DeployTicket(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    project_id: UUID | None = None  # Supply a stable UUID for idempotent resume
    auto_start: Literal[True] = True
    nodes: list[NodeSpec] = Field(min_length=1, max_length=100)
    links: list[LinkSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def valid_links(self):
        names = [n.name for n in self.nodes]
        if len(set(names)) != len(names):
            raise ValueError("Duplicate node names")
        if sum(n.uplink_port is not None for n in self.nodes) > 1:
            raise ValueError("At most one node may have uplink_port")
        # The uplink port is taken by the cloud link the slot adds itself.
        used = {(n.name, n.uplink_port, 0) for n in self.nodes if n.uplink_port is not None}
        by_name = {n.name: n for n in self.nodes}
        for link in self.links:
            if link.a.node not in by_name or link.b.node not in by_name:
                raise ValueError("Unknown node in link")
            if link.a == link.b:
                raise ValueError("Self-link to same port")
            for ep in (link.a, link.b):
                node = by_name[ep.node]
                if node.kind == "iou":
                    valid = ep.adapter < node.ethernet_adapters and ep.port < 4
                elif node.kind == "qemu":
                    valid = ep.adapter < node.adapters and ep.port == 0
                else:
                    valid = ep.adapter == 0 and ep.port == 0
                if not valid:
                    raise ValueError(
                        f"Invalid port: {ep.node} adapter={ep.adapter} port={ep.port}"
                    )
                port_key = (ep.node, ep.adapter, ep.port)
                if port_key in used:
                    raise ValueError(f"Port used more than once: {port_key}")
                used.add(port_key)
        return self


class ExecTicket(BaseModel):
    command: str = Field(min_length=1, max_length=8192)
    timeout_seconds: int = Field(default=20, ge=1, le=120)
    # exec-shell (CONTRACTS 4.2): the shell the caller expects; another guest family is SHELL_MISMATCH.
    shell: Literal["sh", "powershell", "routeros"] | None = None


class WipeTicket(BaseModel):
    confirm: bool = Field(strict=True)

    @model_validator(mode="after")
    def explicit_confirmation(self):
        if self.confirm is not True:
            raise ValueError("Wipe requires explicit confirm: true")
        return self


class ShutdownTicket(BaseModel):
    model_config = {"extra": "forbid", "strict": True}
    timeout: int = Field(default=120, ge=30, le=300)


# The directory of the source guest (CONTRACTS.md 4.7): an absolute POSIX path or a Windows path with a drive letter.
# It comes from the image catalog of the manager. No control characters: it is quoted into a guest shell command.
ISO_PATH_PATTERN = r"^(/|[A-Za-z]:\\)[^\x00-\x1f\x7f]{0,254}$"


class IsoTicket(BaseModel):
    """Make an ISO image of `path` in the source guest and put it into the CD-ROM drive of `targets`."""

    model_config = {"extra": "forbid", "strict": True}
    path: str = Field(pattern=ISO_PATH_PATTERN)
    targets: list[Annotated[UUID, Strict(False)]] = Field(min_length=1, max_length=32)  # UUID strings in JSON
    timeout: int = Field(default=600, ge=60, le=1800)

    @model_validator(mode="after")
    def distinct_targets(self):
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("targets must be distinct")
        return self
