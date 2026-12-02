"""Register the QEMU bases before serving the catalog. Only project documents store a concrete revision."""
import asyncio
from dataclasses import dataclass, replace
import hashlib
import logging
import re

from psycopg.types.json import Jsonb

from . import labdef
from .images import Image, ImageError
from .labs import LAB_REF_RE
from .proxmox import PveError


REVISION_LOCK = 0x4C616252


async def storage_node(services):
    for node in await services.pve.online_nodes():
        if (await services.agent.capture_capabilities(node)).get("image_revisions") is True:
            return node
    return None


async def verified_catalog(services):
    configured = dict(services.settings.images or {})
    try:
        node = await storage_node(services)
    except PveError:
        node = None
    if node is None:
        logging.getLogger(__name__).warning("No revision-capable shared image storage for checksum verification")
        return configured
    digests = {}
    for family, image in configured.items():
        if image.kind != "qemu" or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.qcow2", image.file):
            continue
        if image.file not in digests:
            digests[image.file] = await services.agent.base_digest(node, image.file)
        actual = digests[image.file]
        if not re.fullmatch("sha256:[0-9a-f]{64}", actual) or image.sha256 and image.sha256 != actual:
            raise ImageError(f"SHA-256 mismatch for {image.file}")
        configured[family] = image.model_copy(update={"sha256": actual})
    return configured


async def register(conn, configured):
    if configured is None:
        return
    await conn.execute("SELECT pg_advisory_xact_lock(%s)", (REVISION_LOCK,))
    rows = await (await conn.execute("SELECT * FROM image_revisions")).fetchall()
    by_file = {(row["family"], row["file"]): row for row in rows}
    owners = {row["id"]: row["family"] for row in rows}
    hashes = {row["file"]: row["description"]["sha256"] for row in rows if row["description"].get("sha256")}
    sealed_files = {row["file"] for row in rows if row["sealed"]}
    for family, image in configured.items():
        if image.kind == "qemu" and image.file in sealed_files:
            raise ImageError(f"File {image.file} was withdrawn: publish with a new filename")
        if family in owners and (owners[family] != family or image.kind != "qemu"):
            raise ImageError(f"Image ID {family} belongs to a registered QEMU revision")
        if image.kind != "qemu":
            continue
        previous_hash = hashes.get(image.file)
        if previous_hash and image.sha256 and image.sha256 != previous_hash:
            raise ImageError(f"Checksum changed for immutable image {image.file}: use a new filename")
        description = image.model_dump(mode="json", exclude_unset=True)
        if image.sha256 or previous_hash:
            description["sha256"] = hashes[image.file] = image.sha256 or previous_hash
        previous = by_file.get((family, image.file))
        if previous:
            if previous["retired_at"] is not None:
                raise ImageError(f"Retired file {image.file}: publish a copy with a new filename")
            identity = previous["id"]
        elif family in owners:
            identity = "rev-" + hashlib.sha256((family + "\0" + image.file).encode()).hexdigest()[:24]
            if identity in configured or identity in owners:
                raise ImageError(f"Revision ID collision: {identity}")
        else:
            identity = family
            mismatch = await conn.execute("SELECT 1 FROM derived_images WHERE base=%s AND "
                                          "(base_file<>%s OR base_sha256<>%s) LIMIT 1",
                                          (family, image.file, description.get("sha256")))
            if await mismatch.fetchone():
                raise ImageError(f"Existing derived disks use a different base for {family}: register the original file first")
        await conn.execute("UPDATE image_revisions SET retired_at = now() WHERE family = %s "
                           "AND id <> %s AND retired_at IS NULL", (family, identity))
        await conn.execute("INSERT INTO image_revisions(id, family, file, description) VALUES (%s,%s,%s,%s) "
                           "ON CONFLICT (id) DO UPDATE SET description = excluded.description, retired_at = NULL",
                           (identity, family, image.file, Jsonb(description)))
        owners[identity] = family


@dataclass(frozen=True)
class Binding:
    family: str
    current: str
    original_uplink: int | None


async def catalog(conn, configured, bindings=None):
    images = dict(configured or {})
    rows = await (await conn.execute("SELECT * FROM image_revisions ORDER BY family, id")).fetchall()
    current = {row["family"]: row["id"] for row in rows if row["retired_at"] is None}
    for row in rows:
        if row["family"] in (configured or {}):
            if bindings is not None:
                bindings[row["id"]] = Binding(row["family"], current[row["family"]], row["description"].get("uplink_port"))
            if row["sealed"]:
                images.pop(row["id"], None)
                continue
            image = Image.model_validate(row["description"])
            image._family = row["family"]
            images[row["id"]] = image.model_copy(update={"id": row["id"], "retired": row["retired_at"] is not None})
    return images


def check_project(lab, images, bindings, limits, overhead, workspace=None):
    """Validate concrete devices, keeping the published hash in the namespace of the library document."""
    if not isinstance(lab.get("nodes"), list) or not all(isinstance(n, dict) for n in lab["nodes"]):
        return labdef.check(lab, images, limits, overhead_mb=overhead)
    saved = {n["name"]: n["image"] for n in workspace["definition"]["nodes"]} if workspace else {}
    nodes = []
    for node in lab["nodes"]:
        ref = node.get("image")
        binding = bindings.get(ref) if isinstance(ref, str) else None
        chosen = binding.current if binding else ref
        if workspace and binding and isinstance(node.get("name"), str):
            pinned = saved.get(node["name"])
            if pinned in bindings and bindings[pinned].family == binding.family:
                chosen = pinned
        nodes.append(dict(node, image=chosen) if binding else node)
    checked = labdef.check(dict(lab, nodes=nodes), images, limits, overhead_mb=overhead)
    logical_nodes = []
    for raw, pinned in zip(lab["nodes"], checked.definition["nodes"], strict=True):
        logical = dict(pinned, image=raw["image"])
        binding = bindings.get(raw["image"])
        if binding and "uplink_port" not in raw:
            # lab/2 includes an image's implicit uplink in the published hash.
            logical.pop("uplink_port", None)
            if binding.original_uplink is not None:
                logical["uplink_port"] = binding.original_uplink
        logical_nodes.append(logical)
    key = labdef.lab_def_of(dict(checked.definition, nodes=logical_nodes))
    return replace(checked, lab_def=key)


async def successor_files(conn, filenames):
    """Filesystem lab templates historically identify a base by filename. Shared aliases are ambiguous."""
    rows = await (await conn.execute(
        "SELECT old.file, min(active.file) AS successor FROM image_revisions old "
        "JOIN image_revisions active ON active.family=old.family AND active.retired_at IS NULL "
        "WHERE old.file=ANY(%s) GROUP BY old.file HAVING count(*)=1", (list(filenames),))).fetchall()
    return {row["file"]: row["successor"] for row in rows}


async def pin_file_ticket(conn, ticket):
    nodes = [node for node in ticket["nodes"] if node.get("kind") == "qemu" and node.get("image")]
    if nodes:
        files = await successor_files(conn, {node["image"] for node in nodes})
        for node in nodes:
            node["image"] = files.get(node["image"], node["image"])
    return ticket


async def retired(conn):
    return await (await conn.execute(
        "SELECT *, unused_since <= now() - interval '7 days' AS eligible FROM image_revisions "
        "WHERE retired_at IS NOT NULL AND NOT removed ORDER BY retired_at")).fetchall()


async def blockers(services, conn, row):
    identity, filename = row["id"], row["file"]
    reasons = {}
    if not row["description"].get("sha256"):
        reasons["checksum_missing"] = True
    for name, query, params in (
        ("other_revisions", "SELECT count(*) AS n FROM image_revisions WHERE file=%s AND retired_at IS NULL",
         (filename,)),
        ("derived_images", "SELECT count(*) AS n FROM derived_images WHERE base=%s OR base_file=%s", (identity, filename)),
        ("workspaces", "SELECT count(*) AS n FROM workspaces WHERE definition->'nodes' @> %s OR ticket->'nodes' @> %s",
         (Jsonb([{"image": identity}]), Jsonb([{"image": filename}]))),
        ("captures", "SELECT count(*) AS n FROM image_captures WHERE state='running' AND request @> %s",
         (Jsonb([{"base_file": filename}]),)),
    ):
        count = (await (await conn.execute(query, params)).fetchone())["n"]
        if count:
            reasons[name] = count
    successors = await successor_files(conn, [filename])
    if successors.get(filename, filename) == filename:
        labs = await asyncio.to_thread(labs_using_file, services.catalog, filename)
        if labs:
            reasons["catalog_labs"] = labs
    return reasons


def labs_using_file(catalog, filename):
    labs = []
    for entry in catalog.root.iterdir():
        if LAB_REF_RE.fullmatch(entry.name) and entry.is_dir():
            if any(node.get("image") == filename for node in catalog.get(entry.name).ticket["nodes"]):
                labs.append(entry.name)
    return labs


async def group_blockers(services, conn, rows):
    reasons = {}
    for row in rows:
        uses = await blockers(services, conn, row)
        if uses:
            reasons[row["id"]] = uses
    if len(rows) == 1:
        return reasons.get(rows[0]["id"], {})
    return reasons


async def file_state(services, row, remove):
    node = await storage_node(services)
    if node is None:
        raise ImageError("No online node for CephFS inventory")
    reply = await services.agent.retired_file(node, row["file"], row["description"]["sha256"], remove)
    return reply["state"]


async def collect(services, apply=False):
    """Seal before the irreversible agent request. A lost response is retried under the same tombstone."""
    async with services.pool.connection() as conn:
        queue = await retired(conn)
    files = {}
    for row in queue:
        files.setdefault(row["file"], []).append(row)
    results = []
    for filename, rows in files.items():
        ids = [row["id"] for row in rows]
        report = {"revisions": ids, "file": filename}
        results.append(report)
        try:
            async with services.pool.connection() as conn:
                reasons = await group_blockers(services, conn, rows)
            if not reasons and not all(row["sealed"] for row in rows):
                report["storage"] = await file_state(services, rows[0], False)
                if report["storage"] != "unused":
                    reasons["storage"] = report["storage"]
            if reasons:
                report["retained"] = reasons
                if apply:
                    async with services.pool.connection() as conn:
                        await conn.execute("UPDATE image_revisions SET unused_since=NULL WHERE id=ANY(%s) AND NOT sealed",
                                           (ids,))
                continue
            if not all(row["eligible"] for row in rows):
                report["grace_days"] = 7
            if not apply:
                continue
            async with services.pool.connection() as conn:
                # Match every alias again under the publication and workspace admission lock.
                await conn.execute("SELECT pg_advisory_xact_lock(%s)", (REVISION_LOCK,))
                current = [row for row in await retired(conn) if row["file"] == filename]
                if {row["id"] for row in current} != set(ids):
                    continue
                await conn.execute("LOCK TABLE derived_images, image_captures, workspaces IN SHARE MODE")
                reasons = await group_blockers(services, conn, current)
                if reasons:
                    report["retained"] = reasons
                    await conn.execute("UPDATE image_revisions SET unused_since=NULL WHERE id=ANY(%s) AND NOT sealed",
                                       (ids,))
                    continue
                if not all(row["eligible"] for row in current):
                    await conn.execute("UPDATE image_revisions SET unused_since=coalesce(unused_since, now()) WHERE id=ANY(%s)",
                                       (ids,))
                    continue
                await conn.execute("UPDATE image_revisions SET sealed=true WHERE id=ANY(%s)", (ids,))
            state = await file_state(services, current[0], True)
            report["storage"] = state
            if state == "removed":
                async with services.pool.connection() as conn:
                    await conn.execute("UPDATE image_revisions SET removed=true WHERE id=ANY(%s) AND sealed", (ids,))
        except Exception as exc:
            report["unavailable"] = str(exc)
    return results
