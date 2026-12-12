"""Slot registry, workspaces and sessions in PostgreSQL.

Every change to a session that owns a slot is fenced: it only applies while
slots.generation still equals the generation the session got at allocation time.
"""

import asyncio
from datetime import datetime, timezone
import json
import re
from contextlib import asynccontextmanager
import secrets
import uuid

import psycopg
from psycopg.types.json import Jsonb

from .facts import differs
from .labdef import ticket_busy_cpus
from .revisions import REVISION_LOCK, pin_file_ticket

LIVE = ("queued", "starting", "running", "stopping")
TERMINAL = ("stopped", "failed")
SESSION_FIELDS = {
    "status", "stage", "status_message", "error", "pve_upid", "stop_requested", "stop_reason",
    "topology", "started_at", "expires_at", "finished_at", "progress",
}


class MaintenanceActive(RuntimeError):
    pass


async def check_admission(conn, *, capture=False):
    # SHARE conflicts with maintenance INSERT/UPDATE even when no row exists.
    # Concurrent admissions remain compatible until their transactions commit.
    await conn.execute("LOCK TABLE maintenance IN SHARE MODE")
    query = "SELECT 1 FROM maintenance"
    if capture:
        query += " WHERE starts_at <= clock_timestamp()"
    if await (await conn.execute(query)).fetchone():
        raise MaintenanceActive()


class CaptureConflict(RuntimeError):
    pass


class RevisionChanged(RuntimeError):
    pass


class ImageWithdrawn(RuntimeError):
    pass


class WorkspacePurging(RuntimeError):
    """The workspace is being deleted (CONTRACTS §2.10): the start waits until it is gone."""


class Fenced(RuntimeError):
    """The slot was re-allocated or released: this worker's view is stale."""


def new_session_id() -> str:
    return "s-" + secrets.token_hex(8)


def _jsonable(fields: dict) -> dict:
    return {k: Jsonb(v) if isinstance(v, (dict, list)) else v for k, v in fields.items()}


class Store:
    def __init__(self, pool):
        self.pool = pool
        self._allocation_lock = asyncio.Lock()

    async def next_epoch(self):
        async with self.pool.connection() as conn:
            cur = await conn.execute("UPDATE command_owner SET epoch = nextval('command_epochs') RETURNING epoch")
            return (await cur.fetchone())["epoch"]

    async def current_epoch(self):
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT epoch FROM command_owner")
            epoch = (await cur.fetchone())["epoch"]
            if epoch < 1:
                raise Fenced("Start the manager once before enabling slots")
            return epoch

    @staticmethod
    async def _check_epoch(conn):
        from .ownership import current

        authority = current.get()
        if authority is not None:
            authority.headers()
            cur = await conn.execute("SELECT epoch FROM command_owner FOR SHARE")
            if (await cur.fetchone())["epoch"] != authority.epoch:
                raise Fenced("Manager leadership epoch changed")

    @asynccontextmanager
    async def allocation_guard(self):
        """Serialize snapshot + allocation across tasks/processes, before reading budgets.

        The local lock prevents waiting tasks from exhausting this process's pool.
        Other queries use pool connections while one transaction holds the cluster lock.
        """
        from .db import LOCK_KEY

        async with self._allocation_lock:
            async with self.pool.connection() as conn, conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY + 2,))
                yield

    # ------------------------------------------------------------------ slots
    async def sync_slots(self, slots):
        """Mirror the slots file. New slots start in maintenance until an operator enables them."""
        async with self.pool.connection() as conn, conn.transaction():
            # Addresses are unique among the slots in the file only: take every slot out first, so a renumbered
            # slot may reuse the address of a removed one and two slots may swap addresses.
            await conn.execute("UPDATE slots SET in_config = false WHERE in_config")
            for s in slots:
                await conn.execute(
                    "INSERT INTO slots (vmid, address, port, state, in_config)"
                    " VALUES (%s, %s, %s, 'maintenance', true)"
                    " ON CONFLICT (vmid) DO UPDATE SET address = EXCLUDED.address,"
                    " port = EXCLUDED.port, in_config = true",
                    (s.vmid, s.address, s.port),
                )

    async def slots(self):
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM slots ORDER BY vmid")
            return await cur.fetchall()

    async def slot(self, vmid):
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM slots WHERE vmid = %s", (vmid,))
            return await cur.fetchone()

    async def set_slot_admin_state(self, vmid, state, message="", *, check_epoch=False):
        """Operator action: only between maintenance/failed/free, never on a slot in use."""
        async with self.pool.connection() as conn, conn.transaction():
            if check_epoch:
                await self._check_epoch(conn)
            cur = await conn.execute(
                "UPDATE slots SET state = %s, state_message = %s, generation = generation + 1,"
                " session_id = CASE WHEN %s = 'free' THEN NULL ELSE session_id END, updated_at = now()"
                " WHERE vmid = %s AND state IN ('free', 'failed', 'maintenance')"
                " AND NOT EXISTS (SELECT 1 FROM sessions WHERE slot_vmid = %s"
                "                 AND status NOT IN ('stopped', 'failed'))"
                " RETURNING vmid",
                (state, message, state, vmid, vmid),
            )
            if not await cur.fetchone():
                raise ValueError("Slot is in use or unknown")
            if state == "free":
                # `slot-enable` confirmed the CT is stopped: no student directory is writable there.
                # The operator has looked at the slot: its record of failed labs starts again.
                await conn.execute("UPDATE slots SET student_key = NULL, lab_failures = '[]'::jsonb"
                                   " WHERE vmid = %s", (vmid,))
            await self._event(conn, None, vmid, "slot_admin_state", {"state": state})

    # ------------------------------------------------------------------ sessions
    async def create_session(self, *, site, user_id, instance_id, course_id, lab_ref, max_duration,
                             student_key, resources, lab_def=None, definition=None, ticket_factory=None, mode=None, library_lab_id=None,
                             busy_cpus=0, ticket_images=None, checks=None, checks_def=None, checks_error=None, vars_factory=None,
                             launch_ip=None):
        """Returns (session, created). Idempotent: an existing live session is returned as is.

        busy_cpus: CPUs the lab's nodes keep busy all the time (images.busy_cpus), counted from the current image
        catalog on every start. It goes into the session's resources for placement, capped by the CT's cores,
        never into the workspace's resource snapshot.

        The lab is either lab_ref (catalog) or lab_def with its normalized definition (Moodle).
        Every session of a workspace runs its one GNS3 project (same project_id, on any slot).

        ticket_factory(project_id, project_name, values) builds the ticket of a project that has none yet. vars_factory()
        draws the values of the lab (`vars`, labvars.py) for such a project, before its ticket: they stay with the
        workspace, so a resumed project (and one rebuilt before it ever ran) keeps them; a new workspace draws anew.
        """
        lab_key = lab_ref or lab_def
        label = lab_ref or "lab-" + lab_def.removeprefix("sha256:")[:8]  # Start of project names
        for _ in range(3):
            existing = await self.live_session(site, user_id, library_lab_id=library_lab_id)
            if existing:
                return existing, False  # The caller checks it is the same activity and lab
            try:
                async with self.pool.connection() as conn, conn.transaction():
                    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (student_key,))
                    await check_admission(conn)
                    active = await conn.execute("SELECT 1 FROM image_captures WHERE student_key = %s AND state = 'running'", (student_key,))
                    if await active.fetchone():
                        raise CaptureConflict("Workspace capture is running")
                    await conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (REVISION_LOCK,))
                    if library_lab_id is not None:
                        # Returning to an earlier definition must still create a fresh project.
                        previous = await conn.execute("SELECT lab_key FROM workspaces WHERE site = %s AND user_id = %s AND library_lab_id = %s ORDER BY id DESC LIMIT 1", (site, user_id, library_lab_id))
                        last = await previous.fetchone()
                        if last and last['lab_key'] != lab_key:
                            # The earlier project is detached and purged (no live session: checked above).
                            await conn.execute("UPDATE workspaces SET library_lab_id = NULL, purge_requested_at = now()"
                                               " WHERE site = %s AND user_id = %s AND library_lab_id = %s", (site, user_id, library_lab_id))
                    cur = await conn.execute(
                        "INSERT INTO workspaces (site, user_id, instance_id, lab_ref, lab_def, definition, lab_key,"
                        " project_id, project_name, library_lab_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '', %s)"
                        " ON CONFLICT DO NOTHING RETURNING id",
                        (site, user_id, instance_id, lab_ref, lab_def,
                         Jsonb(definition) if definition is not None else None, lab_key, uuid.uuid4(), library_lab_id),
                    )
                    row = await cur.fetchone()
                    if row:
                        await conn.execute(
                            "UPDATE workspaces SET project_name = %s WHERE id = %s",
                            (f"{label}-w{row['id']}"[:120], row["id"]),
                        )
                    cur = await conn.execute(
                        "SELECT * FROM workspaces WHERE site = %s AND user_id = %s"
                        " AND instance_id IS NOT DISTINCT FROM %s AND lab_key = %s AND library_lab_id IS NOT DISTINCT FROM %s FOR UPDATE",
                        (site, user_id, instance_id, lab_key, library_lab_id),
                    )
                    ws = await cur.fetchone()
                    if definition and row:
                        revisions = [n["image"] for n in definition["nodes"]]
                        stale = await conn.execute("SELECT id FROM image_revisions WHERE retired_at IS NOT NULL "
                                                   "AND id=ANY(%s) LIMIT 1", (revisions,))
                        if await stale.fetchone():
                            raise RevisionChanged("The base changed during project creation")
                    elif definition and ws["definition"]["nodes"] != definition["nodes"]:
                        raise RevisionChanged("The saved project has a different image selection")
                    if ws["purge_requested_at"] is not None:
                        raise WorkspacePurging("The student's work in this lab is being deleted; start again shortly")
                    if not ws["deployed"]:
                        ws = await self._rebuild_unprovisioned(conn, ws)
                    snapshot = ws["resource_snapshot"] or resources
                    ticket = ws["ticket"]
                    values = ws["vars"]
                    if ticket is None and values is None and vars_factory is not None:
                        values = vars_factory()
                        if values:
                            await conn.execute("UPDATE workspaces SET vars = %s WHERE id = %s",
                                               (Jsonb(values), ws["id"]))
                    if ticket is None and ticket_factory is not None:
                        ticket = ticket_factory(str(ws["project_id"]), ws["project_name"], values)
                        if lab_ref and not ws["deployed"]:
                            await pin_file_ticket(conn, ticket)
                    ids = [node["image"] for node in (definition or {}).get("nodes", [])]
                    files = [node.get("image") for node in (ticket or {}).get("nodes", [])]
                    blocked = await conn.execute("SELECT id FROM image_revisions WHERE sealed AND "
                                                 "(id = ANY(%s) OR file = ANY(%s)) LIMIT 1", (ids, files))
                    if await blocked.fetchone():
                        raise ImageWithdrawn("Image has been withdrawn")
                    await conn.execute("UPDATE workspaces SET resource_snapshot = %s, ticket = %s WHERE id = %s",
                                       (Jsonb(snapshot) if snapshot else None,
                                        Jsonb(ticket) if ticket else None, ws["id"]))
                    sid = new_session_id()
                    project_id, name = ws["project_id"], ws["project_name"]
                    session_resources = dict(snapshot) if snapshot else None
                    if ticket_images is not None and ticket is not None:
                        busy_cpus = ticket_busy_cpus(ticket["nodes"], ticket_images)
                    if busy_cpus and session_resources:
                        session_resources["busy_cpus"] = min(busy_cpus, int(session_resources.get("cores") or 0))
                    await conn.execute(
                        "INSERT INTO sessions (id, site, user_id, instance_id, course_id, lab_ref, lab_def,"
                        " workspace_id, student_key, project_id, project_name, resources,"
                        " status, stage, status_message, max_duration, mode, library_lab_id,"
                        " checks, checks_def, checks_error, launch_ip)"
                        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'queued', 'wait_slot', %s, %s, %s, %s,"
                        " %s, %s, %s, %s)",
                        (sid, site, user_id, instance_id, course_id, lab_ref, lab_def, ws["id"], student_key,
                         project_id, name, Jsonb(session_resources) if session_resources else None,
                         "Ожидание свободного слота…", max_duration, mode, library_lab_id,
                         Jsonb(checks) if checks is not None else None, checks_def,
                         Jsonb(checks_error) if checks_error is not None else None, launch_ip),
                    )
                    await self._event(conn, sid, None, "session_created", {"lab_ref": lab_ref, "lab_def": lab_def})
                return await self.session(sid), True
            except psycopg.errors.UniqueViolation:
                continue  # A concurrent POST won; return its session
        raise RuntimeError("Could not create or find the session")

    async def _rebuild_unprovisioned(self, conn, ws):
        """A project whose first deploy reached a slot but never READY gets a new project_id.

        The slot refuses to continue such a project (PROVISIONING_UNKNOWN: it may neither skip nor replay the
        provisioning commands), so every later start would fail. The student never had its consoles (deployed
        is set before the session runs), so there is no work to lose: the half-built directory goes to the
        purge queue and the next deploy creates a fresh project. Called under the workspace row lock, with no
        live session of the student.
        """
        cur = await conn.execute(
            "SELECT DISTINCT s.student_key FROM slot_calls c JOIN sessions s ON s.id = c.session_id"
            " WHERE s.workspace_id = %s AND c.action = 'deploy'", (ws["id"],))
        keys = [r["student_key"] for r in await cur.fetchall()]
        if not keys:
            return ws  # No deploy ever reached a slot: no project on disk, the same project_id is fine
        for key in keys:
            await conn.execute("INSERT INTO project_purges (project_id, student_key) VALUES (%s, %s)"
                               " ON CONFLICT DO NOTHING", (ws["project_id"], key))
        # A new name too: GNS3 lists every project of the student directory, and the half-built one stays there until
        # the agent deletes it (only once no slot holds the directory). The slot refuses a new project with a used name
        # ("Project name already exists"), so with the old name every next start would fail the same way.
        new_id = uuid.uuid4()
        base = re.sub(r"-[0-9a-f]{8}$", "", ws["project_name"])
        cur = await conn.execute(
            "UPDATE workspaces SET project_id = %s, project_name = %s, ticket = NULL WHERE id = %s RETURNING *",
            (new_id, f"{base[:111]}-{new_id.hex[:8]}", ws["id"]))
        rebuilt = await cur.fetchone()
        await self._event(conn, None, None, "workspace_rebuilt",
                          {"workspace_id": ws["id"], "old_project_id": str(ws["project_id"]),
                           "project_id": str(rebuilt["project_id"])})
        return rebuilt

    async def live_session(self, site, user_id, *, library_lab_id=None):
        """A student has at most one live lab on a site, in any activity."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM sessions WHERE site = %s AND user_id = %s"
                " AND library_lab_id IS NOT DISTINCT FROM %s AND status NOT IN ('stopped', 'failed')",
                (site, user_id, library_lab_id),
            )
            return await cur.fetchone()

    async def observe_nodes(self, session, statuses, *, observed_at=None):
        """Keep a monotone project history and the last pre-stop status by name."""
        if session.get("mode") != "authoring":
            return
        observed_at = observed_at or datetime.now(timezone.utc)
        started = sorted(name for name, status in statuses.items() if status == "started")
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("UPDATE workspaces SET started_nodes = ARRAY(SELECT DISTINCT unnest(started_nodes || %s::text[])) WHERE id = %s",
                               (started, session["workspace_id"]))
            await conn.execute("UPDATE sessions SET node_statuses = %s, node_observed_at = %s WHERE id = %s AND status IN ('starting', 'running') AND node_observed_at <= %s",
                               (Jsonb(statuses), observed_at, session["id"], observed_at))

    async def latest_session(self, site, user_id, instance_id):
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM sessions WHERE site = %s AND user_id = %s AND instance_id = %s"
                " ORDER BY (status NOT IN ('stopped', 'failed')) DESC, created_at DESC LIMIT 1",
                (site, user_id, instance_id),
            )
            return await cur.fetchone()

    async def activity_sessions(self, site, instance_id):
        """Per student of an activity: the live session, otherwise the latest finished one."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT DISTINCT ON (user_id) * FROM sessions WHERE site = %s AND instance_id = %s"
                " ORDER BY user_id, (status NOT IN ('stopped', 'failed')) DESC, created_at DESC",
                (site, instance_id),
            )
            return await cur.fetchall()

    async def site_live_sessions(self, site):
        """Every live session of a site, for the administrator's page: those holding a slot first."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM sessions WHERE site = %s AND status NOT IN ('stopped', 'failed')"
                " ORDER BY slot_vmid NULLS LAST, created_at",
                (site,),
            )
            return await cur.fetchall()

    async def slot_history(self, site, limit, offset, *, user_ids=None):
        """Sessions that reached a running slot, optionally filtered before pagination."""
        if user_ids == []:
            return [], 0
        where = " WHERE site = %s AND started_at IS NOT NULL AND slot_vmid IS NOT NULL"
        params = (site,)
        if user_ids is not None:
            where += " AND user_id = ANY(%s::bigint[])"
            params += (user_ids,)
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) AS total FROM sessions" + where, params)
            total = (await cur.fetchone())["total"]
            cur = await conn.execute(
                "SELECT id AS session_id, user_id, instance_id, course_id, library_lab_id, lab_ref, lab_def, mode,"
                " slot_vmid, status, stage, started_at, host(launch_ip) AS launch_ip FROM sessions" + where +
                " ORDER BY started_at DESC, id DESC LIMIT %s OFFSET %s",
                (*params, limit, offset),
            )
            return await cur.fetchall(), total

    async def session(self, sid, site=None):
        async with self.pool.connection() as conn:
            if site is None:
                cur = await conn.execute("SELECT * FROM sessions WHERE id = %s", (sid,))
            else:
                cur = await conn.execute("SELECT * FROM sessions WHERE id = %s AND site = %s", (sid, site))
            return await cur.fetchone()

    async def definition_workspaces(self, site, user_id, instance_id, library_lab_id):
        async with self.pool.connection() as conn:
            rows = await conn.execute(
                "SELECT definition, lab_def FROM workspaces WHERE site=%s AND user_id=%s "
                "AND instance_id IS NOT DISTINCT FROM %s AND library_lab_id IS NOT DISTINCT FROM %s "
                "AND definition IS NOT NULL ORDER BY id DESC", (site, user_id, instance_id, library_lab_id))
            return await rows.fetchall()

    async def workspace_vars(self, wid):
        """The values of the workspace's project (`vars` of its lab, labvars.py), None when it has none."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT vars FROM workspaces WHERE id = %s", (wid,))
            row = await cur.fetchone()
            return row["vars"] if row else None

    async def workspace(self, wid):
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM workspaces WHERE id = %s", (wid,))
            return await cur.fetchone()

    async def live_sessions(self):
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM sessions WHERE status NOT IN ('stopped', 'failed') ORDER BY created_at"
            )
            return await cur.fetchall()

    async def request_stop(self, sid, site, reason):
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "UPDATE sessions SET stop_requested = true, stop_reason = coalesce(stop_reason, %s),"
                " updated_at = now() WHERE id = %s AND site = %s"
                " AND status NOT IN ('stopped', 'failed') RETURNING id",
                (reason, sid, site),
            )
            if await cur.fetchone():
                await self._event(conn, sid, None, "stop_requested", {"reason": reason})

    # ------------------------------------------------------------------ allocation
    async def allocate_slot(self, session, candidates):
        """Give a free slot to a queued session. Returns the slot vmid or None.

        candidates: [(vmid, node), ...] in preference order (placement decides; any slot can run
        any lab). SKIP LOCKED lets concurrent allocations pick different slots without waiting.
        """
        if not candidates:
            return None
        vmids = [v for v, _ in candidates]
        nodes = dict(candidates)
        async with self.pool.connection() as conn, conn.transaction():
            await self._check_epoch(conn)
            cur = await conn.execute(
                "SELECT id FROM sessions WHERE id = %s AND status = 'queued' FOR UPDATE", (session["id"],)
            )
            if not await cur.fetchone():
                return None
            cur = await conn.execute(
                "SELECT vmid FROM slots WHERE vmid = ANY(%s) AND state = 'free' AND in_config"
                " ORDER BY array_position(%s, vmid) LIMIT 1 FOR UPDATE SKIP LOCKED",
                (vmids, vmids),
            )
            row = await cur.fetchone()
            if not row:
                return None
            vmid = row["vmid"]
            cur = await conn.execute(
                "UPDATE slots SET state = 'preparing', generation = generation + 1, session_id = %s,"
                " state_message = '', updated_at = now() WHERE vmid = %s RETURNING generation",
                (session["id"], vmid),
            )
            generation = (await cur.fetchone())["generation"]
            await conn.execute(
                "UPDATE sessions SET status = 'starting', stage = 'ct_prepare', slot_vmid = %s,"
                " slot_generation = %s,"
                " slot_node = %s, status_message = %s, stage_started_at = now(),"
                " updated_at = now() WHERE id = %s",
                (vmid, generation, nodes[vmid], "Подготовка слота…", session["id"]),
            )
            await self._event(conn, session["id"], vmid, "slot_allocated",
                              {"generation": generation, "node": nodes[vmid]})
            return vmid

    async def usable_slots(self):
        """Slots that can be handed out now or later without the operator (П8 of the plugin)."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT vmid FROM slots WHERE in_config AND state NOT IN ('failed', 'maintenance')"
            )
            return [r["vmid"] for r in await cur.fetchall()]

    async def slot_holding_student(self, student_key):
        """A slot whose CT may still have this student's directory mounted read-write."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT vmid FROM slots WHERE student_key = %s ORDER BY vmid LIMIT 1", (student_key,)
            )
            row = await cur.fetchone()
            return row["vmid"] if row else None

    async def set_slot_student(self, session, student_key):
        """Fenced: record (or clear, with None) the student mounted in the session's slot."""
        async with self.pool.connection() as conn, conn.transaction():
            await self._check_epoch(conn)
            cur = await conn.execute(
                "UPDATE slots SET student_key = %s, updated_at = now() WHERE vmid = %s AND generation = %s"
                " RETURNING vmid",
                (student_key, session["slot_vmid"], session["slot_generation"]),
            )
            if not await cur.fetchone():
                raise Fenced(f"Slot {session['slot_vmid']} generation changed")

    async def free_slots(self):
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT vmid FROM slots WHERE state = 'free' AND in_config ORDER BY vmid"
            )
            return [r["vmid"] for r in await cur.fetchall()]

    async def reservations(self):
        """Live sessions holding a slot: their memory may not show in node usage yet."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT s.slot_vmid, s.slot_node, s.resources FROM sessions s"
                " JOIN slots t ON t.session_id = s.id"
                " WHERE t.state <> 'free'"
            )
            return await cur.fetchall()

    async def queued_message(self, sid, message):
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE sessions SET status_message = %s, updated_at = now()"
                " WHERE id = %s AND status = 'queued' AND status_message <> %s",
                (message, sid, message),
            )

    async def update_session(self, session, *, slot_state=None, slot_message=None, event=None,
                             new_stage=False, **fields):
        """Fenced update of a session (and optionally its slot). Raises Fenced if stale."""
        unknown = set(fields) - SESSION_FIELDS
        if unknown:
            raise ValueError(f"Unknown session fields: {unknown}")
        values = _jsonable(fields)
        sets = [f"{k} = %({k})s" for k in values] + ["updated_at = now()"]
        if new_stage:
            sets.append("stage_started_at = now()")
        values.update(sid=session["id"], gen=session["slot_generation"], vmid=session["slot_vmid"])
        async with self.pool.connection() as conn, conn.transaction():
            await self._check_epoch(conn)
            if session["slot_vmid"] is not None:
                cur = await conn.execute(
                    "SELECT generation FROM slots WHERE vmid = %s FOR UPDATE", (session["slot_vmid"],)
                )
                row = await cur.fetchone()
                if not row or row["generation"] != session["slot_generation"]:
                    raise Fenced(f"Slot {session['slot_vmid']} generation changed")
            cur = await conn.execute(
                f"UPDATE sessions SET {', '.join(sets)} WHERE id = %(sid)s"
                " AND slot_generation IS NOT DISTINCT FROM %(gen)s"
                " AND status NOT IN ('stopped', 'failed') RETURNING *",
                values,
            )
            row = await cur.fetchone()
            if not row:
                raise Fenced("Session already finished or re-fenced")
            if slot_state is not None or slot_message is not None:
                await conn.execute(
                    "UPDATE slots SET state = coalesce(%s, state), state_message = coalesce(%s, state_message),"
                    " updated_at = now() WHERE vmid = %s",
                    (slot_state, slot_message, session["slot_vmid"]),
                )
            if event:
                await self._event(conn, session["id"], session["slot_vmid"], event[0], event[1])
            return row

    async def finish_session(self, session, *, status, message, error=None, slot_state="free",
                             slot_message="", lab_failures=None):
        """Terminal transition. slot_state='free' releases the slot (generation bump).

        lab_failures: the slot's new list of students whose labs failed in a row; None leaves it."""
        async with self.pool.connection() as conn, conn.transaction():
            await self._check_epoch(conn)
            vmid, gen = session["slot_vmid"], session["slot_generation"]
            if vmid is not None:
                cur = await conn.execute("SELECT generation FROM slots WHERE vmid = %s FOR UPDATE", (vmid,))
                row = await cur.fetchone()
                if not row or row["generation"] != gen:
                    raise Fenced(f"Slot {vmid} generation changed")
            cur = await conn.execute(
                "UPDATE sessions SET status = %s, status_message = %s, error = %s, stage = %s,"
                " pve_upid = NULL, finished_at = now(), updated_at = now(), stage_started_at = now()"
                " WHERE id = %s AND status NOT IN ('stopped', 'failed') RETURNING *",
                (status, message, Jsonb(error) if error else None, status, session["id"]),
            )
            row = await cur.fetchone()
            if not row:
                raise Fenced("Session already finished")
            if vmid is not None:
                failures = Jsonb(lab_failures) if lab_failures is not None else None
                if slot_state == "free":
                    await conn.execute(
                        "UPDATE slots SET state = 'free', generation = generation + 1, session_id = NULL,"
                        " state_message = '', lab_failures = coalesce(%s, lab_failures), updated_at = now()"
                        " WHERE vmid = %s",
                        (failures, vmid),
                    )
                else:
                    # failed/maintenance keep ownership visible for the operator.
                    await conn.execute(
                        "UPDATE slots SET state = %s, state_message = %s, lab_failures = coalesce(%s, lab_failures),"
                        " updated_at = now() WHERE vmid = %s",
                        (slot_state, slot_message[:500], failures, vmid),
                    )
            await self._event(conn, session["id"], vmid, "session_" + status,
                              {"message": message, "error": error} if error else {"message": message})
            return row

    async def mark_deployed(self, workspace_id, ticket):
        async with self.pool.connection() as conn, conn.transaction():
            await self._check_epoch(conn)
            await conn.execute(
                "UPDATE workspaces SET deployed = true, ticket = coalesce(ticket, %s) WHERE id = %s",
                (Jsonb(ticket) if ticket else None, workspace_id),
            )

    # ------------------------------------------------------------------ slot calls
    async def current_call(self, session, actions):
        """The latest non-abandoned call for these actions in this slot generation."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM slot_calls WHERE session_id = %s AND action = ANY(%s) AND slot_generation = %s"
                " AND status <> 'abandoned' ORDER BY id DESC LIMIT 1",
                (session["id"], list(actions), session["slot_generation"]),
            )
            return await cur.fetchone()

    async def new_call(self, session, action, body):
        key = f"lm-{session['id']}-{action}-{secrets.token_hex(6)}"
        async with self.pool.connection() as conn, conn.transaction():
            await self._check_epoch(conn)
            cur = await conn.execute(
                "INSERT INTO slot_calls (session_id, slot_vmid, slot_generation, action, idempotency_key, body)"
                " VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
                (session["id"], session["slot_vmid"], session["slot_generation"], action, key,
                 Jsonb(body) if body is not None else None),
            )
            return await cur.fetchone()

    async def update_call(self, call_id, *, status, operation_id=None, result=None):
        async with self.pool.connection() as conn, conn.transaction():
            await self._check_epoch(conn)
            await conn.execute(
                "UPDATE slot_calls SET status = %s, operation_id = coalesce(%s, operation_id),"
                " result = coalesce(%s, result), updated_at = now() WHERE id = %s",
                (status, operation_id, Jsonb(result) if result is not None else None, call_id),
            )

    # ------------------------------------------------------------------ facts (DESIGN 6.7)
    async def facts_rows(self, sid):
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM session_facts WHERE session_id = %s", (sid,))
            return await cur.fetchall()

    async def record_facts(self, sid, records):
        """Store what the slot reported. records: facts.parse_slot_facts().

        The latest result of every node and collector is always updated. A journal row is added only
        when something changed (new data or schema, a collection that started or stopped failing), and
        then the session's facts_rev grows once for the whole read. Returns the rev, None if the session
        is gone. Raises Fenced if the manager is no longer the leader.
        """
        async with self.pool.connection() as conn, conn.transaction():
            await self._check_epoch(conn)
            cur = await conn.execute("SELECT facts_rev FROM sessions WHERE id = %s FOR UPDATE", (sid,))
            session = await cur.fetchone()
            if session is None:
                return None
            cur = await conn.execute("SELECT * FROM session_facts WHERE session_id = %s", (sid,))
            known = {(r["node_id"], r["collector"]): r for r in await cur.fetchall()}
            rev, changed = session["facts_rev"], False
            for node_id, node_name, collector, record in records:
                old = known.get((node_id, collector))
                fresh = old is None or differs(old, record)
                if fresh and not changed:
                    rev, changed = rev + 1, True
                values = dict(
                    sid=sid, node_id=node_id, node_name=node_name, collector=collector, schema=record["schema"],
                    observed_at=record["observed_at"], attempted_at=record["attempted_at"], ok=record["ok"],
                    error=Jsonb(record["error"]) if record["error"] is not None else None,
                    data=Jsonb(record["data"]) if record["data"] is not None else None,
                )
                await conn.execute(
                    "INSERT INTO session_facts (session_id, node_id, node_name, collector, schema, observed_at,"
                    " attempted_at, ok, error, data) VALUES (%(sid)s, %(node_id)s, %(node_name)s, %(collector)s,"
                    " %(schema)s, %(observed_at)s, %(attempted_at)s, %(ok)s, %(error)s, %(data)s)"
                    " ON CONFLICT (session_id, node_id, collector) DO UPDATE SET node_name = excluded.node_name,"
                    " schema = excluded.schema, observed_at = excluded.observed_at,"
                    " attempted_at = excluded.attempted_at, ok = excluded.ok, error = excluded.error,"
                    " data = excluded.data",
                    values,
                )
                if fresh:
                    await conn.execute(
                        "INSERT INTO session_facts_log (session_id, rev, node_id, node_name, collector, schema,"
                        " observed_at, attempted_at, ok, error, data) VALUES (%(sid)s, %(rev)s, %(node_id)s,"
                        " %(node_name)s, %(collector)s, %(schema)s, %(observed_at)s, %(attempted_at)s, %(ok)s,"
                        " %(error)s, %(data)s)",
                        dict(values, rev=rev),
                    )
            await conn.execute(
                "UPDATE sessions SET facts_rev = %s, facts_polled_at = now() WHERE id = %s", (rev, sid)
            )
            return rev

    async def set_forecast(self, sid, basis, rev):
        """Keep the forecast basis of a session (CONTRACTS 2.9a) assessed from facts_rev `rev`.
        Raises Fenced if the manager is no longer the leader."""
        async with self.pool.connection() as conn, conn.transaction():
            await self._check_epoch(conn)
            await conn.execute("UPDATE sessions SET forecast = %s, forecast_rev = %s, forecast_at = now() WHERE id = %s",
                               (Jsonb(basis), rev, sid))

    async def forecasts(self, site, sids):
        """id, status, forecast, forecast_rev, forecast_at of the sessions of a site among sids."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT id, status, forecast, forecast_rev, forecast_at FROM sessions"
                                     " WHERE site = %s AND id = ANY(%s)", (site, list(sids)))
            return await cur.fetchall()

    async def set_checks(self, sid, *, checks, checks_def):
        """Replace the description a live session is checked by (CONTRACTS 2.9, activity checks); clears an error.

        checks: the activity's normalized document, or None for the lab's own. Returns the session, or None if it is
        no longer live. Not fenced: the orchestrator never writes these columns.
        """
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE sessions SET checks = %s, checks_def = %s, checks_error = NULL"
                " WHERE id = %s AND status = ANY(%s) RETURNING *",
                (Jsonb(checks) if checks is not None else None, checks_def, sid, list(LIVE)))
            return await cur.fetchone()

    async def request_facts_refresh(self, sid, min_gap=10):
        """The plugin asked for a collection now. A request within min_gap seconds of the last is merged."""
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE sessions SET facts_refresh_at = now() WHERE id = %s AND (facts_refresh_at IS NULL"
                " OR facts_refresh_at < now() - make_interval(secs => %s))",
                (sid, min_gap),
            )

    # ------------------------------------------------------------------ auto-checks (CONTRACTS 2.9)
    async def create_check_run(self, sid, requested_by, grading):
        """A queued run, or None if the session already has one in progress (the unique index decides)."""
        run_id = "c-" + secrets.token_hex(8)
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "INSERT INTO check_runs (id, session_id, status, requested_by_user_id, grading)"
                " VALUES (%s, %s, 'queued', %s, %s) ON CONFLICT DO NOTHING RETURNING *",
                (run_id, sid, requested_by, Jsonb(grading)))
            return await cur.fetchone()

    async def check_runs(self, sid):
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM check_runs WHERE session_id = %s ORDER BY requested_at DESC, id DESC", (sid,))
            return await cur.fetchall()

    async def check_run(self, sid, run_id):
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT * FROM check_runs WHERE session_id = %s AND id = %s", (sid, run_id))
            return await cur.fetchone()

    async def active_check_run(self, sid):
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT * FROM check_runs WHERE session_id = %s AND status IN ('queued', 'running')", (sid,))
            return await cur.fetchone()

    async def start_check_run(self, run_id):
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE check_runs SET status = 'running', started_at = now() WHERE id = %s AND status = 'queued'"
                " RETURNING *", (run_id,))
            return await cur.fetchone()

    async def finish_check_run(self, run_id, *, result=None, error=None, facts_rev=None, checks_def=None):
        """done with a result, or failed with an error. Only a run still in progress changes."""
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE check_runs SET status = %s, finished_at = now(), result = %s, error = %s, facts_rev = %s,"
                " checks_def = %s WHERE id = %s AND status IN ('queued', 'running')",
                ("failed" if error is not None else "done", Jsonb(result) if result is not None else None,
                 Jsonb(error) if error is not None else None, facts_rev, checks_def, run_id))

    async def extend_check_run(self, run_id, seconds):
        """Give a run in progress `seconds` more before it times out (the timeouts of its scripts)."""
        async with self.pool.connection() as conn:
            await conn.execute("UPDATE check_runs SET extra_seconds = %s WHERE id = %s AND status = 'running'",
                               (seconds, run_id))

    async def fail_orphan_check_runs(self, timeout_seconds):
        """Runs in progress whose session is no longer running, or that took longer than the timeout."""
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE check_runs c SET status = 'failed', finished_at = now(), error = CASE"
                " WHEN s.status = 'running' THEN %s::jsonb ELSE %s::jsonb END"
                " FROM sessions s WHERE s.id = c.session_id AND c.status IN ('queued', 'running')"
                " AND (s.status <> 'running' OR c.requested_at < now() - make_interval(secs => %s + c.extra_seconds))",
                (Jsonb({"code": "TIMEOUT", "message": "Проверка не завершилась вовремя"}),
                 Jsonb({"code": "CHECK_FAILED", "message": "Лаба остановлена до окончания проверки"}),
                 timeout_seconds))

    # ------------------------------------------------------------------ events
    async def event(self, session_id, vmid, kind, detail=None):
        async with self.pool.connection() as conn, conn.transaction():
            await self._event(conn, session_id, vmid, kind, detail or {})

    @staticmethod
    async def _event(conn, session_id, vmid, kind, detail):
        await conn.execute(
            "INSERT INTO events (session_id, slot_vmid, kind, detail) VALUES (%s, %s, %s, %s)",
            (session_id, vmid, kind, Jsonb(json.loads(json.dumps(detail, default=str)))),
        )
