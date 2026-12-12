"""Session state machine: placement, CT preparation, start via the node agent, deploy, stop.

Slots are interchangeable executors. A session gets any free slot whose Proxmox node has
room for the lab (memory and CPU limits of the node; labs spread over the nodes, the least loaded
node for its size first); the next session of the same student may run on another slot and another node.

Every stage is re-entrant: it first reads the real state (node agent, Proxmox config, Lab
Slot) and only then acts, so after a manager restart the loop continues from the stage
stored in the database. Nothing is deleted or recreated "just in case".

    plugin status  stage            what happens
    queued         wait_slot        placement over free slots and node memory/CPU, allocation
    starting       ct_prepare       CT stopped (agent), sized to the lab (Proxmox config)
    starting       student_dir      agent: PUT /students/<key> (idempotent, mapped gns3 owner)
    starting       ct_start         agent: mounts (code mp0, student mp1) + pct start + guest actions;
                                    both mounts then verified exactly from the Proxmox config
    starting       slot_ready       /healthz and /v1/readyz of Lab Slot
    starting       lab_submit       deploy with Idempotency-Key (same project_id when resuming)
    starting       lab_wait         operation polling: DEPLOYING/STARTING/PROVISIONING
    running        ready            slot READY; maxduration and slot health watched
    stopping       lab_stop         slot stop with Idempotency-Key
    stopping       lab_stop_wait    operation polling: STOPPING -> STOPPED
    stopping       ct_stop          agent: pct shutdown (pct stop only as last resort)
    stopping       ct_reset         agent: the stopped CT is rolled back to its clean snapshot, so the
                                    next session gets the guest as this one did; a failed rollback sends
                                    the slot to maintenance. Skipped when the slot stays failed or in
                                    maintenance for the operator: the rollback would wipe what he needs
                                    (the slot's journal, GNS3 logs, the guest's journald); slot-enable
                                    rolls it back after he has looked
    stopping       ct_park          agent: placeholder mounted read-only instead of the student dir;
                                    verified, otherwise the slot goes to maintenance (never free)
    stopped/failed                  terminal; the slot is free again, except after a failure of the slot
                                    itself (see Failure): then it stays 'failed' for the operator

A failure while the CT may hold the student's directory (ct_start .. lab_stop_wait) does not
end the session at once: the lab is stopped if it may exist, the CT is stopped and parked,
and only then the session is failed (the slot is free again if the lab was to blame, 'failed' for the
operator if the slot was, in both cases rolled back and with the placeholder mounted). Until the CT is
confirmed stopped, slots.student_key names the student, and a new session of that student fails with
STUDENT_DIR_BUSY instead of mounting the same directory read-write in a second slot.
"""

import asyncio
import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import psycopg

from .agent_client import (AgentBusy, AgentCommandFailed, AgentError, AgentNotStopped, AgentQuarantined,
                           AgentRejected, AgentSourceMissing, AgentUncertain, AgentWrongNode)
from . import checks as checks_mod
from . import labdef
from . import labsetup
from . import labvars
from . import scripts as scripts_mod
from .facts import build_state, parse_slot_facts
from .labs import LabError, deploy_ticket
from .proxmox import PveApiError, PveError
from .slot_client import SlotError, SlotOwnerLost, SlotUnavailable
from .revisions import pin_file_ticket
from .store import Fenced
from . import maintenance as maint
from .ownership import command_scope, current

log = logging.getLogger("lab_manager.orchestrator")
MIB = 1024 * 1024

NODE_KEYS = ("node_id", "name", "node_type", "x", "y", "z", "width", "height", "symbol",
             "label", "console_type", "status", "ports", "locked")
LINK_KEYS = ("link_id", "nodes", "suspend", "filters", "link_type", "link_style")
CONSOLE_TYPES = {"telnet", "vnc"}
NODE_STATUSES = {"started", "stopped", "suspended"}
# Collectors a check run does not wait for: iol.l1 is the slot's own L1 cycle, not refreshed on request.
UNREFRESHED_COLLECTORS = frozenset({"iol.l1"})
# A collector this far behind the newest one of its node is no longer published by the slot (CONTRACTS 4.6).
ABANDONED_COLLECTOR = timedelta(minutes=5)
CHECK_FAILED = {"code": "CHECK_FAILED", "message": "Проверка не выполнена из-за ошибки"}
CHECK_REASK = 6  # Seconds between the requests of a check run to collect now: over the slot's 5 s rate limit
FORECAST_INTERVAL = 30  # Seconds between two forecasts of a session (CONTRACTS 2.9a); the last one before a stop is due

# The CT may be running with the student's directory mounted read-write.
# live_nodes() for the pages: the plugin waits for the manager about as long as SLOT_TIMEOUT (10 s by default), so a page
# read must not wait for a slot that does not answer longer than this; the snapshot of the start answers instead
# (nodes_stale, plugin request П6). After such a failure the slot is asked again only after LIVE_STALE_CACHE seconds:
# polls of many pages would otherwise each wait LIVE_TIMEOUT again.
LIVE_CACHE = 3.0
LIVE_TIMEOUT = 3.0
LIVE_STALE_CACHE = 10.0
MOUNTED_STAGES = ("ct_start", "slot_ready", "lab_submit", "lab_wait", "ready", "setup_debug", "lab_stop",
                  "lab_stop_wait")
# The lab may exist in the slot: stop it before the CT.
LAB_STAGES = ("lab_submit", "lab_wait", "ready", "setup_debug")
# A slot is rolled back to its clean snapshot whenever a session releases it, so what a student's lab
# did in the guest cannot reach the next session. These failures are about the lab and its project, not
# about the slot: the slot is freed once it is stopped, rolled back and parked. Any other failure (the CT
# does not start, the agent or Proxmox refuse, a mount is wrong) would repeat on a clean guest: the
# operator looks at the slot first.
LAB_FAILURES = frozenset({"SLOT_LAB_FAILED", "SLOT_OPERATION_FAILED", "SLOT_PROJECT_UNKNOWN",
                          "SLOT_STOP_FAILED", "LAB_UNAVAILABLE", "SETUP_FAILED"})
# A stage that runs only when the slot is already known to work: a timeout there is the lab's.
LAB_STAGE_TIMEOUTS = ("lab_submit", "lab_wait", "lab_stop", "lab_stop_wait")
LAB_TIMEOUT_STAGES = ("student_dir",) + LAB_STAGE_TIMEOUTS
# The lab failures that say something about the slot when different students meet them one after
# another (settings.slot_lab_failure_limit). Not the ones about the lab definition or one project:
# LAB_UNAVAILABLE and SLOT_PROJECT_UNKNOWN would hold every slot for a single broken lab.
SLOT_SUSPECT_FAILURES = frozenset({"SLOT_LAB_FAILED", "SLOT_OPERATION_FAILED", "SLOT_STOP_FAILED"})
# Stages of the release chain: their commands carry the odd (cleanup) generation.
RELEASE_STAGES = ("lab_stop", "lab_stop_wait", "ct_stop", "ct_reset", "ct_park")

# SETUP_FAILED (docs/lab-setup/README.md §6): the student is told nothing of the step; `setup_error` has it.
SETUP_MESSAGE = "Лаба не подготовилась: ошибка в преднастрое лабы. Сообщите преподавателю"
SETUP_DEBUG_MESSAGE = "Преднастрой не прошёл: лаба оставлена для отладки"
QUARANTINE_MESSAGE = ("Слот требует проверки администратором. Повторный запуск станет возможен "
                      "после проверки — сообщите преподавателю")
# Starts the state_message of a slot held by _quarantine; the check of STUDENT_DIR_BUSY and the admin check read it.
QUARANTINE_MARK = "SLOT_QUARANTINED"

SLOT_STAGE_MESSAGES = {
    "DEPLOYING": "Создание или открытие проекта…",
    "STARTING": "Запуск устройств…",
    "PROVISIONING": "Проверка устройств…",
    "READY": "Лаба запущена",
    "STOPPING": "Остановка устройств…",
    "STOPPED": "Лаба остановлена",
}


def slot_failure_message(session_id, codes, error) -> str:
    """state_message of a slot held for the operator: session, codes, stage and the error text itself.

    The text is kept on the slot because the session row may not outlive the investigation: a purge of the
    student's workspace deletes it (purge.py), and `lab-manager-admin slots` then still shows why."""
    error = error or {}
    head = f"session {session_id}: {codes}" + (f" at {error['stage']}" if error.get("stage") else "")
    text = " ".join(str(error.get("message") or "").split())
    return f"{head}: {text}" if text else head


class Failure(Exception):
    """Unrecoverable for this session: it goes to failed. The slot goes to failed too (after the CT is
    stopped, rolled back and parked when the failure happens in a MOUNTED_STAGES stage), unless
    slot_state says otherwise or the code is one of LAB_FAILURES: then the slot is freed."""

    def __init__(self, message, code="FAILED", slot_state=None, source=None, details=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.slot_state = slot_state or ("free" if code in LAB_FAILURES else "failed")
        self.source = source
        self.details = details or {}  # More fields of the session's error record, e.g. setup_error


class Wait(Exception):
    """Nothing to do right now; try again on the next tick (optional message and progress)."""

    def __init__(self, message=None, progress=None):
        super().__init__(message or "")
        self.message = message
        self.progress = progress


def now():
    return datetime.now(timezone.utc)


def session_topology(name: str, raw: dict, reference=None) -> dict:
    """Live topology for the plugin; reference is the lab's own topology (lab.gns3 or alike)."""
    ref = (reference or {}).get("topology") or {}
    # The slot creates nodes without a symbol and GNS3 2.2 draws them all as computers
    # (slot ALIGNMENT §3.4): the symbol of the reference node with the same name wins.
    symbols = {n.get("name"): n["symbol"] for n in ref.get("nodes", []) if n.get("symbol")}
    # The guest OS the image catalog names (`guest`, CONTRACTS 2.6) goes the same way: GNS3 does not know it.
    guests = {n.get("name"): n["guest"] for n in ref.get("nodes", []) if isinstance(n.get("guest"), str)}
    nodes = []
    for n in raw.get("nodes", []):
        node = {k: n[k] for k in NODE_KEYS if k in n}
        if node.get("name") in symbols:
            node["symbol"] = symbols[node["name"]]
        if node.get("name") in guests:
            node["guest"] = guests[node["name"]]
        node["properties"] = {}  # QEMU options, paths and sockets are internal to the slot
        nodes.append(node)
    links = [{k: link[k] for k in LINK_KEYS if k in link} for link in raw.get("links", [])]
    # Lab Slot does not return drawings; they reference no node_id, so the reference ones fit.
    return {"name": name, "topology": {"nodes": nodes, "links": links,
                                       "drawings": list(ref.get("drawings") or [])}}


def node_states(topology: dict) -> dict:
    result = {}
    for n in (topology or {}).get("topology", {}).get("nodes", []):
        status = n.get("status")
        console = n.get("console_type")
        result[n["node_id"]] = {
            "status": status if status in NODE_STATUSES else "stopped",
            "console_type": console if console in CONSOLE_TYPES else "none",
        }
    return result


def stale_nodes(rows, statuses: dict, since) -> set:
    """node_ids of the started nodes whose facts a check run cannot use yet: a collector of theirs has not been
    attempted since `since` (CONTRACTS 2.9, "Свежесть").

    Every collector counts, not only the newest: a fresh linux.net next to a linux.config read before the student
    fixed the file would grade the old file. Two kinds of rows are left out. iol.l1 follows its own L1 cycle, not
    the refresh a run asks for. A row far behind the other collectors of its node is one the slot no longer
    publishes (the manager never deletes rows): it would keep the node stale for good.
    """
    by_node = defaultdict(list)
    for row in rows:
        if row["collector"] not in UNREFRESHED_COLLECTORS and statuses.get(row["node_id"]) == "started":
            by_node[row["node_id"]].append(row["attempted_at"])
    stale = set()
    for nid, stamps in by_node.items():
        live = [at for at in stamps if at >= max(stamps) - ABANDONED_COLLECTOR]
        if min(live) < since:
            stale.add(nid)
    return stale


def guest_fact_names(ticket: dict) -> set:
    """Names of the nodes whose facts come from the guest agent: QEMU nodes without `qga: false` (CONTRACTS 4.2).

    The slot gives every such node a collector of its family, and publishes the outcome once the guest answers or
    SLOT_FACTS_BOOT_GRACE is over (CONTRACTS 4.6). So a started one with no stored result yet is still booting: its
    facts are not "missing for want of a collector" but not there yet.
    """
    return {n["name"] for n in ticket.get("nodes", [])
            if isinstance(n, dict) and n.get("kind") == "qemu" and n.get("qga", True) is not False}


def extra_console_counts(ticket: dict) -> dict:
    """{name: number of additional console lines} of the nodes of a ticket that have them (CONTRACTS 2.3, 6.4)."""
    return {n["name"]: n["extra_consoles"] for n in ticket.get("nodes") or []
            if isinstance(n, dict) and type(n.get("extra_consoles")) is int and n["extra_consoles"] > 0}


def consoleless_names(ticket: dict, images: dict) -> set:
    """Names of the nodes whose image the catalog declares without a console (`console_type: none`).

    The slot keeps a console on every node for its own readiness checks; this only decides for whom the
    manager may issue a ticket. The image is matched by its file, so reference labs (ticket.json) and labs
    defined in Moodle are treated alike.
    """
    files = {image.file for image in images.values() if image.console_type == "none" and image.file}
    return {n["name"] for n in ticket.get("nodes") or [] if n.get("image") in files}


def iso_names(ticket: dict, images: dict) -> tuple[dict, set]:
    """Names of the nodes whose image may give an ISO image of a guest directory ({name: directory}) and names of the
    nodes whose image takes one (CONTRACTS 2.12). Matched by the image file, like consoleless_names."""
    sources = {image.file: image.iso_source for image in images.values() if image.iso_source and image.file}
    targets = {image.file for image in images.values() if image.iso_target and image.file}
    nodes = ticket.get("nodes") or []
    return ({n["name"]: sources[n.get("image")] for n in nodes if n.get("image") in sources},
            {n["name"] for n in nodes if n.get("image") in targets})


class Orchestrator:
    def __init__(self, settings, store, pve, agent, slot_clients, catalog, *, sleep=asyncio.sleep):
        self.settings = settings
        self.store = store
        self.pve = pve
        self.agent = agent
        self.slot_clients = slot_clients  # vmid -> SlotClient
        self.catalog = catalog
        self.sleep = sleep
        self._wake = asyncio.Event()
        self._tasks: dict[str, asyncio.Task] = {}
        self._health_checked: dict[str, float] = {}
        self._facts_next: dict[str, float] = {}  # session id -> monotonic time of the next read
        self._facts_refreshed: dict[str, object] = {}  # session id -> facts_refresh_at already served
        self._check_asked: dict[str, float] = {}  # session id -> monotonic time a check run last asked the slot
        self._forecast_next: dict[str, float] = {}  # session id -> monotonic time the next forecast may be made
        self._scripted: dict[str, str] = {}  # session id -> the check run whose scripts were started (run once)
        self._live_cache: dict[str, tuple[float, dict]] = {}
        self._consoleless: dict[str, set] = {}  # session id -> node_ids nobody gets a console ticket for
        self._iso: dict[str, dict] = {}  # session id -> iso_nodes()
        self._guest_facts: dict[str, set] = {}  # session id -> node_ids whose facts come from the guest agent
        self._lines: dict[str, dict] = {}  # session id -> {node_id: number of additional console lines}
        self.leader = False
        self.epoch = None
        self._claims = set()
        self.last_tick = None
        self.derived = None
        self.purges = None  # purge.Purges, set by Services
        self.maintenance = None  # maintenance.Maintenance, set by Services

    # ------------------------------------------------------------------ loop
    def wake(self):
        self._wake.set()

    async def run_forever(self, leader_conn_factory):
        """Only one manager process drives sessions (PostgreSQL advisory lock)."""
        from .db import LOCK_KEY

        while True:
            try:
                async with await leader_conn_factory() as conn:
                    while not self.leader:
                        cur = await conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LOCK_KEY,))
                        self.leader = (await cur.fetchone())["ok"]
                        if not self.leader:
                            await self.sleep(5)
                    log.info("Orchestrator leader lock acquired")
                    self.epoch = await self.store.next_epoch()
                    self._claims.clear()
                    while True:
                        await conn.execute("SELECT 1")  # Lock lives as long as this connection
                        await self.tick()
                        try:
                            await asyncio.wait_for(self._wake.wait(), self.settings.worker_interval)
                        except asyncio.TimeoutError:
                            pass
                        self._wake.clear()
            except asyncio.CancelledError:
                raise
            except (psycopg.Error, OSError) as exc:
                log.error("Database unavailable for the orchestrator: %s", type(exc).__name__)
            except Exception:  # noqa: BLE001 - a bug must not stop the loop for good while the API keeps answering
                log.exception("Orchestrator loop failed; leadership is given up and taken again")
            finally:
                self.leader = False
                self.epoch = None
                tasks = list(self._tasks.values())
                for task in tasks:
                    task.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                self._tasks.clear()
                self._claims.clear()
                # The cancelled tasks included the teacher's scripts of check runs: a new leadership runs them again.
                self._scripted.clear()
            await self.sleep(5)

    async def tick(self):
        if not self.leader or self.epoch is None:
            return
        self.last_tick = time.monotonic()
        for task in self._tasks.values():
            if task.done() and not task.cancelled() and task.exception() is not None:
                exc = task.exception()
                log.error("Session task failed", exc_info=(type(exc), exc, exc.__traceback__))
        try:
            await self.store.fail_orphan_check_runs(self.settings.check_timeout)
        except psycopg.Error as exc:
            log.warning("Check runs were not swept: %s", type(exc).__name__)
        maintenance_started = await self._maintenance_step()
        sessions = await self.store.live_sessions()
        live_slots = {(s["slot_vmid"], s["slot_generation"]) for s in sessions}
        self._claims = {entry for entry in self._claims if (entry[1][0], entry[1][3] // 2) in live_slots}
        for session in sessions:
            task = self._tasks.get(session["id"])
            if task is None or task.done():
                self._tasks[session["id"]] = asyncio.create_task(self.drive(session["id"]))
        if self.derived:
            for row in await self.derived.pending():
                key = "capture:" + row["session_id"]
                task = self._tasks.get(key)
                if task is None or task.done():
                    self._tasks[key] = asyncio.create_task(self.derived.step(row["session_id"]))
        if self.purges and not maintenance_started:  # The node agents may be updated during maintenance
            task = self._tasks.get("purge")
            if task is None or task.done():
                self._tasks["purge"] = asyncio.create_task(self.purges.step())
        self._tasks = {k: t for k, t in self._tasks.items() if not t.done()}

    async def _maintenance_step(self) -> bool:
        """Maintenance mode (CONTRACTS 2.11): stop the sessions it concerns. True once starts_at passed.

        While announced only sessions still waiting for a slot are cancelled (their lab would be stopped
        minutes later anyway); from starts_at on every live session is asked to stop with reason maintenance.
        """
        if self.maintenance is None:
            return False
        try:
            row = await self.maintenance.row()
            if row is None:
                return False
            started = maint.now() >= row["starts_at"]
            stopped = await self.maintenance.stop_sessions(queued_only=not started)
            if stopped:
                log.warning("Maintenance: stop requested for %d session(s): %s", len(stopped), ", ".join(stopped))
            return started
        except psycopg.Error as exc:
            log.warning("Maintenance state not read: %s", type(exc).__name__)
            return False

    async def drain(self):
        """Tests: wait for the per-session tasks started by the last tick."""
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    async def drive(self, sid, max_steps=50):
        leader_epoch = self.epoch
        for _ in range(max_steps):
            if not self.leader or self.epoch != leader_epoch or leader_epoch is None:
                return
            session = await self.store.session(sid)
            if session is None or session["status"] in ("stopped", "failed"):
                return
            epoch = leader_epoch
            # Odd tokens revoke all starting/running commands before cleanup.
            generation = 2 * (session["slot_generation"] or 0)
            if session["stage"] in RELEASE_STAGES:
                generation += 1
            with command_scope(epoch, max(1, generation),
                               lambda: self.leader and self.epoch == leader_epoch):
                try:
                    if session["slot_vmid"] is not None:
                        await self._claim(session, epoch, generation)
                    progressed = await self.step(session)
                except SlotOwnerLost as exc:
                    # A restarted Slot rejects the previously accepted token even while
                    # this manager is still leader. Revoke the work token by entering
                    # cleanup; keep the slot in maintenance after it is parked.
                    if not self.leader or self.epoch != leader_epoch:
                        return
                    await self._fail(session, Failure(
                        "Слот отверг текущего владельца; работа остановлена, слот требует проверки оператором",
                        "SLOT_OWNER_LOST", slot_state="maintenance",
                        source={"receiver": "slot", "code": exc.code},
                    ))
                    return
                except Fenced as exc:
                    log.warning("Session %s: stale worker stopped (%s)", sid, exc)
                    return
                except AgentWrongNode:
                    self.pve.forget_ct_node(session["slot_vmid"])
                    return
                except AgentRejected as exc:
                    await self._fail(session, Failure(f"Агент узла отклонил запрос: {exc.message}", "AGENT_REJECTED"))
                    return
                except AgentQuarantined as exc:
                    # Raised by the claim before a stage runs; the stages' own calls are caught in step().
                    await self._quarantine(session, exc)
                    return
                except (AgentError, SlotError, PveError) as exc:
                    if session["stage"] in ("ready", "setup_debug") and (
                        session["stop_requested"] or (session["expires_at"] and now() >= session["expires_at"])
                    ):
                        # Record the stop without issuing any unfenced command. The
                        # next tick must claim the cleanup generation before I/O.
                        if session.get("mode") == "authoring":
                            await self.store.observe_nodes(session, {
                                n["name"]: "unknown" for n in session["topology"]["topology"]["nodes"]
                            })
                        reason = (session["stop_reason"] or "user") if session["stop_requested"] else "maxduration"
                        await self._goto(session, "lab_stop", "Остановка лабы…", status="stopping",
                                         slot_state="releasing", stop_requested=True, stop_reason=reason)
                        return
                    message = f"Нет подтверждения владения слотом; слот удерживается: {exc}"[:500]
                    if session["status_message"] != message:
                        await self.store.update_session(session, status_message=message,
                                                        event=("ownership_wait", {"message": message}))
                    await self._check_stage_timeout(session)
                    return
                except Failure as exc:
                    await self._fail(session, exc)
                    return
            if not progressed:
                return

    async def _claim(self, s, epoch, generation):
        node = await self._node(s)
        key = (s["slot_vmid"], node, epoch, generation)
        if ("agent", key) not in self._claims:
            await self.agent.claim(node, s["slot_vmid"])
            self._claims.add(("agent", key))
        if ("slot", key) not in self._claims and await self.agent.status(node, s["slot_vmid"]) == "running":
            client = self._slot(s)
            if await client.healthz():
                await client.claim()
                self._claims.add(("slot", key))

    # ------------------------------------------------------------------ one step
    async def step(self, s) -> bool:
        handler = getattr(self, "_stage_" + s["stage"], None)
        if handler is None:
            await self._fail(s, Failure(f"Unknown stage {s['stage']}", "INTERNAL"))
            return False
        try:
            return await handler(s)
        except (Fenced, SlotOwnerLost):
            raise
        except AgentQuarantined as exc:
            await self._quarantine(s, exc)
            return False
        except Failure as exc:
            await self._fail(s, exc)
            return False
        except Wait as exc:
            if await self._check_stage_timeout(s):
                return False
            changes = {}
            if exc.message and exc.message != s["status_message"] and s["status"] != "queued":
                changes["status_message"] = exc.message
            if exc.progress is not None and exc.progress != s["progress"]:
                changes["progress"] = max(0, min(100, int(exc.progress)))
            if changes:
                await self.store.update_session(s, **changes)
            return False
        except PveApiError as exc:
            if 400 <= exc.status < 500:
                await self._fail(s, Failure(f"Proxmox отклонил запрос: {exc}", "PVE_REJECTED"))
                return False
            log.warning("Session %s stage %s: %s", s["id"], s["stage"], exc)
            await self._check_stage_timeout(s)
            return False
        except AgentRejected as exc:
            await self._fail(s, Failure(f"Агент узла отклонил запрос: {exc.message}", "AGENT_REJECTED"))
            return False
        except AgentWrongNode:
            self.pve.forget_ct_node(s["slot_vmid"])  # CT migrated: look the node up again
            return False
        except (PveError, SlotUnavailable, AgentError) as exc:
            log.warning("Session %s stage %s: %s", s["id"], s["stage"], exc)
            await self._check_stage_timeout(s)
            return False
        except LabError as exc:
            await self._fail(s, Failure(f"Лаба недоступна: {exc}", "LAB_UNAVAILABLE"))
            return False
        except OSError as exc:
            await self._fail(s, Failure(f"Ошибка файловой системы: {type(exc).__name__}", "FILESYSTEM"))
            return False
        except Exception as exc:  # noqa: BLE001 - a bug must not kill the loop; stage timeout bounds it
            log.exception("Session %s stage %s: unexpected %s", s["id"], s["stage"], type(exc).__name__)
            await self._check_stage_timeout(s)
            return False

    def _stage_limit(self, stage):
        st = self.settings
        return {
            "wait_slot": None,
            "ready": None,
            "setup_debug": None,  # Ends at its expires_at (settings.setup_debug_minutes)
            "ct_prepare": st.agent_stop_timeout * 3,
            "student_dir": 120,
            "ct_start": st.agent_start_timeout * 2,
            "ct_stop": st.agent_stop_timeout * 3,
            "slot_ready": st.slot_ready_timeout,
            "lab_wait": st.lab_op_timeout,
            "lab_stop_wait": st.lab_op_timeout,
        }.get(stage, 600)

    async def _check_stage_timeout(self, s) -> bool:
        limit = self._stage_limit(s["stage"])
        if limit is not None and s["stage"] == "lab_wait" and s["lab_def"] \
                and (now() - s["stage_started_at"]).total_seconds() > limit:
            # The first start of a lab runs the teacher's setup steps: they may take their timeouts on top. Looked up
            # only once the usual limit is over, so a normal start costs no query.
            limit += labsetup.total_timeout((await self.store.workspace(s["workspace_id"]))["definition"] or {})
        if limit is not None and (now() - s["stage_started_at"]).total_seconds() > limit:
            # Before ct_start the CT was not touched for this session; after slot_ready the slot is known
            # to work and the lab is what did not finish: the slot stays usable in both cases.
            slot_state = "free" if s["stage"] in LAB_TIMEOUT_STAGES else "failed"
            await self._fail(s, Failure(f"Этап {s['stage']} не завершился за {int(limit)} с", "TIMEOUT",
                                        slot_state=slot_state))
            return True
        return False

    async def _fail(self, s, failure: Failure):
        log.error("Session %s failed at %s: %s", s["id"], s["stage"], failure.code)
        if s["slot_vmid"] is not None and s["stage"] in MOUNTED_STAGES:
            # Release the student's directory before giving up: stop the lab if it may exist,
            # then the CT, then park. The first error is kept and reported at the end.
            error = s["error"] or {"code": failure.code, "stage": s["stage"], "message": failure.message[:500],
                                   "slot_state": failure.slot_state}
            if not s["error"] and failure.source:
                error["source"] = failure.source
            if not s["error"]:
                error.update(failure.details)
            lab = s["stage"] in LAB_STAGES and await self.store.current_call(s, ("deploy",)) is not None
            stage, message = ("lab_stop", "Сбой, остановка лабы…") if lab else ("ct_stop", "Сбой, остановка слота…")
            await self.store.update_session(
                s, stage=stage, status="stopping", status_message=message, error=error, new_stage=True,
                progress=None, slot_state="releasing", event=("failure_cleanup", {"code": failure.code}),
            )
            return
        # A failure of the cleanup itself: the student still sees the first error.
        error = s["error"] or {"code": failure.code, "stage": s["stage"], "message": failure.message[:500]}
        if not s["error"] and failure.source:
            error["source"] = failure.source
        if not s["error"]:
            error.update(failure.details)
        if s["error"]:
            await self.store.event(s["id"], s["slot_vmid"], "cleanup_failed",
                                   {"code": failure.code, "stage": s["stage"], "message": failure.message[:500]})
        codes = failure.code if error["code"] == failure.code else f"{error['code']}, then {failure.code}"
        slot_state = failure.slot_state if s["slot_vmid"] is not None else "free"
        if s["slot_vmid"] is not None and s["error"]:
            error = self._recorded_slot_state(error, slot_state)  # The cleanup did not end as promised
        await self.store.finish_session(
            s, status="failed", message=error["message"], error=error,
            slot_state=slot_state,
            slot_message=slot_failure_message(s["id"], codes, error),
        )

    async def _quarantine(self, s, exc):
        """The agent holds an `uncertain` mark for the slot (COMMAND_UNCERTAIN, or PCT_TIMEOUT of a mutating
        command): it refuses every change and claim until an operator reconciles it, so neither waiting nor
        the cleanup chain (ct_stop, ct_reset, ct_park all go through the agent) can end well. The session
        fails now. The slot goes to maintenance and stays held for the student: the CT may be running with
        the directory mounted read-write, so slots.student_key is not cleared and a new session of the same
        student fails with STUDENT_DIR_BUSY until the operator has reconciled and enabled the slot."""
        vmid = s["slot_vmid"]
        node, command = None, exc.command
        try:
            node = await self._node(s)
            if command is None:  # COMMAND_UNCERTAIN names nothing; the agent's status shows the mark
                command = (await self.agent.slot_status(node, vmid)).get("ownership", {}).get("command")
        except (PveError, AgentError, Failure):
            pass
        command = command if isinstance(command, str) else None
        log.error("Session %s: slot %s on %s is quarantined at %s (agent %s, command %s)",
                  s["id"], vmid, node, s["stage"], exc.code, command)
        await self.store.event(s["id"], vmid, "slot_quarantined",
                               {"vmid": vmid, "node": node, "command": command, "stage": s["stage"],
                                "code": exc.code})
        # A session that was already failing keeps its first error (the student sees it); the slot state
        # of the record is what really happens to the slot.
        error = s["error"] or {"code": "SLOT_QUARANTINED", "stage": s["stage"], "message": QUARANTINE_MESSAGE,
                               "source": {"receiver": "agent", "code": exc.code, "command": command}}
        error = dict(error, slot_state="maintenance")
        await self.store.finish_session(
            s, status="failed", message=error["message"], error=error, slot_state="maintenance",
            slot_message=f"{QUARANTINE_MARK}, session {s['id']}, agent command {command or 'unknown'}")
        self._forget(s)

    def _forget(self, s):
        self._health_checked.pop(s["id"], None)
        self._facts_next.pop(s["id"], None)
        self._facts_refreshed.pop(s["id"], None)
        self._check_asked.pop(s["id"], None)
        self._forecast_next.pop(s["id"], None)
        self._scripted.pop(s["id"], None)
        self._consoleless.pop(s["id"], None)
        self._guest_facts.pop(s["id"], None)
        self._lines.pop(s["id"], None)
        self._iso.pop(s["id"], None)
        self._live_cache.pop(s["id"], None)

    @staticmethod
    def _recorded_slot_state(error, slot_state):
        """The error record names the state the slot really ends in, not the one it was promised at the
        first failure (a lab-side failure promises `free` once the cleanup has finished)."""
        if error and error.get("slot_state", "free") != slot_state:
            return dict(error, slot_state=slot_state)
        return error

    async def _goto(self, s, stage, message, *, status=None, slot_state=None, **fields):
        await self.store.update_session(
            s, stage=stage, status_message=message, new_stage=True, progress=None,
            **({"status": status} if status else {}), slot_state=slot_state,
            event=("stage", {"stage": stage}), **fields,
        )
        return True

    async def _goto_stop(self, s, *, lab_may_exist=False):
        """Stop requested while starting: stop the lab properly if it may have reached the slot."""
        if lab_may_exist:
            return await self._goto(s, "lab_stop", "Остановка лабы…", status="stopping", slot_state="releasing")
        return await self._goto(s, "ct_stop", "Остановка…", status="stopping", slot_state="releasing")

    # ------------------------------------------------------------------ helpers
    def _slot(self, s):
        client = self.slot_clients.get(s["slot_vmid"])
        if client is None:
            raise Failure("Слот отсутствует в конфигурации менеджера", "SLOT_NOT_CONFIGURED")
        return client

    async def _node(self, s) -> str:
        """Current Proxmox node of the slot CT (it may have migrated since allocation)."""
        node = await self.pve.find_ct_node(s["slot_vmid"])
        if (s.get("slot_node") and node != s["slot_node"]
                and s["stage"] not in RELEASE_STAGES):
            raise Failure("Слот перемещён на другой узел без переноса резерва", "SLOT_NODE_CHANGED",
                          slot_state="maintenance")
        return node

    async def _reference(self, s):
        """Reference topology of the session's lab: lab.gns3, or symbols from the image catalog."""
        if s["lab_def"]:
            ws = await self.store.workspace(s["workspace_id"])
            return labdef.reference_topology(ws["definition"], await self.derived.catalog(s["site"]) if self.derived else (self.settings.images or {}))
        try:
            return self.catalog.get(s["lab_ref"]).topology
        except LabError:
            return None

    @staticmethod
    def _need_mb(resources):
        return int((resources or {}).get("memory_mb") or 0)

    @staticmethod
    def _need_cores(resources):
        return int((resources or {}).get("cores") or 0)

    @staticmethod
    def _need_busy(resources, cores):
        return min(int((resources or {}).get("busy_cpus") or 0), cores)

    # ------------------------------------------------------------------ placement
    async def placement(self, s) -> list[tuple[int, str]]:
        """Free slots that fit the lab, the least loaded node (by its share of its own capacity) first.

        A node takes the lab only if all of its limits hold (from one /cluster/resources call):
          * live memory: maxmem - mem - NODE_MEMORY_RESERVE_MB, minus the memory promised to the
            slots already handed out that their CTs do not use yet (a starting GNS3 grows to its
            limit later, so two labs never take the same room);
          * NODE_GUEST_MEMORY_MB: memory limits of the running guests (any CT or VM, but not free
            slots: whoever takes one stops and resizes it first) plus the labs promised to
            handed-out slots. On a hyperconverged node the rest belongs to the host and Ceph,
            whatever the guests do;
          * CPU. The node's capacity for guests is its CPUs minus NODE_HOST_CPUS (the host and Ceph).
            Busy CPUs of the labs (images.busy_cpus: Cisco and other images that spin on their CPU all
            the time) are real CPUs and are never overcommitted: their sum stays within the capacity.
            Every other vCPU of the same guests and labs counts as 1/NODE_CPU_OVERCOMMIT of a CPU, and
            busy + other / ratio stays within the capacity too (without a ratio other vCPUs are not limited).
        Order: the smallest share the node would have with the lab, max(CPU load / CPU capacity, guest
        memory / memory budget), so a node with three times the CPUs takes about three times the labs;
        then fewest handed-out slots, least promised memory, VMID. Equal nodes take labs in turn: with a
        VMID block per node, lab 1 goes to the first slot of node 1, lab 2 to the first slot of node 2,
        and so on round the nodes; a lab that does not fit its turn goes to the next node.
        """
        free = await self.store.free_slots()
        if free and await self._needs_uplink(s):
            # A free slot is a stopped CT: what it can do comes from slots.json (SlotConfig.features).
            free = [v for v in free if v in self.settings.slots and "uplink" in self.settings.slots[v].features]
        if not free:
            return []
        resources = await self.pve.cluster_resources()
        nodes = {r["node"]: r for r in resources if r.get("type") == "node" and r.get("status") == "online"}
        cts = {r["vmid"]: r for r in resources if r.get("type") == "lxc"}
        unused = defaultdict(int)  # Promised to handed-out slots, not in use yet
        mem = defaultdict(int)  # Memory limits of running guests and promised labs
        cpu = defaultdict(int)  # The same in vCPUs
        busy = defaultdict(int)  # The busy CPUs among them (labs only: other guests are not known)
        labs = defaultdict(int)
        skip = set(free)  # Free slots and the handed-out ones counted below: not running guests
        for r in await self.store.reservations():
            ct = cts.get(r["slot_vmid"])
            if ct:
                promised = self._need_mb(r["resources"]) * MIB or int(ct.get("maxmem") or 0)
                unused[ct["node"]] += max(0, promised - int(ct.get("mem") or 0))
                mem[ct["node"]] += promised
                vcpus = self._need_cores(r["resources"]) or int(ct.get("maxcpu") or 0)
                cpu[ct["node"]] += vcpus
                busy[ct["node"]] += self._need_busy(r["resources"], vcpus)
                labs[ct["node"]] += 1
                skip.add(r["slot_vmid"])
        for r in resources:
            if r.get("type") in ("lxc", "qemu") and r.get("status") == "running" and r.get("vmid") not in skip:
                mem[r["node"]] += int(r.get("maxmem") or 0)
                cpu[r["node"]] += int(r.get("maxcpu") or 0)
        need = self._need_mb(s["resources"]) * MIB
        cores = self._need_cores(s["resources"])
        reserve = self.settings.node_memory_reserve_mb * MIB
        budget = self.settings.node_guest_memory_mb * MIB
        ratio = self.settings.node_cpu_overcommit
        host_cpus = self.settings.node_host_cpus
        fitting = []
        for vmid in free:
            ct = cts.get(vmid)
            node = nodes.get(ct["node"]) if ct else None
            if node is None:
                continue  # CT unknown to the cluster or its node is offline
            name = ct["node"]
            if s.get("mode") == "authoring" and self.derived and not await self.derived.capabilities(name):
                continue
            want = need or int(ct.get("maxmem") or 0)
            want_cpu = cores or int(ct.get("maxcpu") or 0)
            want_busy = self._need_busy(s["resources"], want_cpu)
            room = int(node.get("maxmem", 0)) - int(node.get("mem", 0)) - unused[name] - reserve
            if room < want:
                continue
            if budget and mem[name] + want > budget:
                continue
            capacity = int(node.get("maxcpu") or 0) - host_cpus
            hot = busy[name] + want_busy
            other = cpu[name] + want_cpu - hot
            if hot > capacity:
                continue  # Also every node whose CPUs NODE_HOST_CPUS keeps whole
            if ratio and other > (capacity - hot) * ratio + 1e-9:
                continue
            # Node CPUs unknown (0) with no ratio and no host CPUs: not limited, as before; memory decides.
            cpu_share = (hot + other / (ratio or 1)) / capacity if capacity > 0 else 0
            share = max(cpu_share, (mem[name] + want) / (budget or int(node.get("maxmem") or 1)))
            fitting.append((share, labs[name], mem[name], vmid, name))
        fitting.sort()
        return [(vmid, name) for *_, vmid, name in fitting]

    # ------------------------------------------------------------------ queued
    async def _stage_wait_slot(self, s):
        if s["stop_requested"]:
            message = maint.CANCEL_MESSAGE if s["stop_reason"] == "maintenance" else "Остановлено до запуска"
            await self.store.finish_session(s, status="stopped", message=message)
            return False
        if s["lab_ref"]:
            self.catalog.get(s["lab_ref"])  # Lab removed from the catalog -> failed
        else:
            ws = await self.store.workspace(s["workspace_id"])
            missing = sorted({n["image"] for n in ws["definition"]["nodes"]} - set(await self.derived.catalog(s["site"]) if self.derived else (self.settings.images or {})))
            if missing:  # Removed by the administrator since the definition was checked
                raise LabError(f"Образы убраны из каталога: {', '.join(missing)}")
        held = await self.store.slot_holding_student(s["student_key"])
        if held is not None:
            # An earlier session failed and its CT could not be confirmed stopped: the student's
            # directory may still be writable there. Never mount it in a second slot.
            slot = await self.store.slot(held)
            if slot and slot["state"] == "maintenance" and (slot["state_message"] or "").startswith(QUARANTINE_MARK):
                raise Failure(QUARANTINE_MESSAGE, "STUDENT_DIR_BUSY")
            raise Failure(f"Каталог студента ещё подключён к слоту {held}; нужен оператор", "STUDENT_DIR_BUSY")
        if not await self.store.usable_slots():
            raise Failure("Нет ни одного рабочего слота", "NO_SLOTS")
        waiting = await self._try_allocate(s)
        if waiting is None:
            return True
        limit = self.settings.queue_timeout
        if limit and (now() - s["stage_started_at"]).total_seconds() > limit:
            raise Failure(f"Слот не освободился за {int(limit)} с", "QUEUE_TIMEOUT")
        await self.store.queued_message(s["id"], waiting)
        return False

    async def _try_allocate(self, s):
        async with self.store.allocation_guard():
            return await self._allocate_guarded(s)

    async def _allocate_guarded(self, s):
        """Allocate a slot. Returns None on success, otherwise the message to show while waiting."""
        if not await self.store.free_slots():
            return "Ожидание свободного слота…"
        try:
            candidates = await self.placement(s)
        except PveError:
            return "Proxmox недоступен, ожидание…"
        if await self.store.allocate_slot(s, candidates) is None:
            return "Недостаточно ресурсов на узлах, ожидание…" if not candidates else "Ожидание свободного слота…"
        return None

    # ------------------------------------------------------------------ starting
    async def _stage_ct_prepare(self, s):
        if s["stop_requested"]:
            return await self._goto_stop(s)
        vmid, node = s["slot_vmid"], await self._node(s)
        try:
            state = await self.agent.status(node, vmid)
        except AgentBusy:
            raise Wait() from None
        if state == "running":
            # A free slot should be stopped; mounts change only on a stopped CT.
            await self.agent.stop(node, vmid, force=False)
            raise Wait("Остановка слота перед запуском…")
        # Establish the free-slot invariant even for an older installation or a
        # failed pre-start attempt; no early failure may leave a student's mp1.
        key = self.settings.placeholder_student_key
        if not self.mounts_ok(await self.pve.ct_config(vmid), key, read_only=True):
            try:
                await self.agent.set_mounts(node, vmid, student_key=key, data_mode="ro",
                                            code_revision=self.settings.slot_code_revision)
            except AgentBusy:
                raise Wait() from None  # Another slot of the node holds the placeholder lock for a moment
            if not self.mounts_ok(await self.pve.ct_config(vmid), key, read_only=True):
                raise Failure("Парковка перед подготовкой не подтверждена", "PARK_FAILED",
                              slot_state="maintenance")
        # A definition was sized when it was checked; a catalog lab follows its current meta.json.
        resources = s["resources"]
        if resources:
            await self._size_ct(s, resources)
        return await self._goto(s, "student_dir", "Подготовка каталога студента…")

    async def _stage_student_dir(self, s):
        if s["stop_requested"]:
            return await self._goto_stop(s)
        try:
            body = await self.agent.ensure_student(await self._node(s), s["student_key"])
        except AgentCommandFailed:
            # 409: another owner, or a concurrent creation not finished yet. Retried until the
            # stage timeout; a wrong owner then fails the session (the agent never repairs it).
            raise Wait("Ожидание каталога студента…") from None
        except AgentRejected as exc:
            raise Failure(f"Агент не создал каталог студента: {exc.message}", "STUDENT_DIR_REJECTED",
                          slot_state="free") from exc
        await self.store.event(s["id"], s["slot_vmid"], "student_dir_ready", {"ready": body["ready"]})
        return await self._goto(s, "ct_start", "Запуск контейнера слота…")

    async def _size_ct(self, s, resources):
        vmid = s["slot_vmid"]
        wanted = {}
        if "cores" in resources:
            wanted["cores"] = str(resources["cores"])
        if "memory_mb" in resources:
            wanted["memory"] = str(resources["memory_mb"])
        config = await self.pve.ct_config(vmid)
        if all(str(config.get(k)) == v for k, v in wanted.items()):
            return
        await self.agent.size(await self._node(s), vmid,
                              {"cores": int(wanted["cores"]), "memory_mb": int(wanted["memory"])})
        config = await self.pve.ct_config(vmid)
        if not all(str(config.get(k)) == v for k, v in wanted.items()):
            raise Failure("Proxmox не применил ресурсы слота", "CT_SIZE_NOT_APPLIED")
        await self.store.event(s["id"], vmid, "ct_sized", wanted)

    @staticmethod
    def _mount(config, key):
        source, _, options = str(config.get(key, "")).partition(",")
        opts = dict(o.split("=", 1) for o in options.split(",") if "=" in o)
        return source.rstrip("/"), opts

    def mounts_ok(self, config, student_key, *, read_only):
        """Exact agent mount contract: code at /srv/gns3-ro/slot RO, student dir at
        /opt/gns3/projects. A matching suffix under another root is not accepted."""
        root = self.settings.agent_ceph_root
        code_root = f"{root}/{self.settings.agent_code_dir}"
        rev = self.settings.slot_code_revision
        code_src, code = self._mount(config, "mp0")
        data_src, data = self._mount(config, "mp1")
        ro = "1" if read_only else "0"
        return (code_src == (f"{code_root}/{rev}" if rev else code_root)
                and code.get("mp") == "/srv/gns3-ro/slot" and code.get("ro") == "1"
                and data_src == f"{root}/{self.settings.agent_students_dir}/{student_key}"
                and data.get("mp") == "/opt/gns3/projects" and data.get("ro", "0") == ro)

    async def _stage_ct_start(self, s):
        if s["stop_requested"]:
            return await self._goto_stop(s)
        vmid, node, key = s["slot_vmid"], await self._node(s), s["student_key"]
        try:
            state = await self.agent.status(node, vmid)
        except AgentBusy:
            raise Wait() from None
        if state == "stopped":
            await self.store.set_slot_student(s, key)  # Before the mount can exist
            try:
                result = await self.agent.start(
                    node, vmid, student_key=key, code_revision=self.settings.slot_code_revision,
                    actions=self.settings.agent_start_actions)
            except AgentQuarantined:
                raise  # The agent will refuse everything for this slot: no waiting, see _quarantine
            except (AgentBusy, AgentNotStopped, AgentUncertain):
                raise Wait() from None  # Re-read the real state on the next tick
            except AgentSourceMissing as exc:
                # The agent re-checks sources after `pct set`: mounts may already be changed, so
                # the slot is released only through stop + verified park, never directly.
                error = {"code": "STUDENT_DIR_MISSING", "stage": "ct_start",
                         "message": "Каталог студента на CephFS не найден; обратитесь к администратору"}
                await self.store.update_session(s, error=error, event=("start_source_missing",
                                                                        {"detail": exc.message[:200]}))
                return await self._goto(s, "ct_stop", "Остановка…", status="stopping", slot_state="releasing")
            except AgentCommandFailed as exc:
                raise Failure(f"Агент не смог запустить слот: {exc.message}", "SLOT_START_FAILED") from exc
            await self.store.event(s["id"], vmid, "ct_started",
                                   {"node": node, "actions": result.get("completed_actions")})
        # Running: our own start (the slot is ours since allocation) or one interrupted by a
        # restart. Either way confirm the student mount from the Proxmox config first.
        if not self.mounts_ok(await self.pve.ct_config(vmid), key, read_only=False):
            raise Failure("У запущенного слота точки монтирования не совпадают с ожидаемыми",
                          "WRONG_STUDENT_MOUNT")
        return await self._goto(s, "slot_ready", "Ожидание готовности слота…")

    async def _stage_slot_ready(self, s):
        if s["stop_requested"]:
            return await self._goto_stop(s)
        client = self._slot(s)
        if not await client.healthz():
            raise Wait("Ожидание запуска службы слота…")
        authority = current.get()
        key = (s["slot_vmid"], await self._node(s), authority.epoch, authority.generation)
        if ("slot", key) not in self._claims:
            await client.claim()
            self._claims.add(("slot", key))
        ready, body = await client.readyz()
        if not ready:
            failed = sorted(k for k, v in (body.get("checks") or {}).items() if not v.get("ok"))
            raise Wait("Слот не готов: " + (", ".join(failed) or "ожидание"))
        return await self._goto(s, "lab_submit", "Запуск лабы…", slot_state="ready")

    async def _submit(self, s, action, body_factory):
        """Mutating slot call with a stored Idempotency-Key. Returns the operation id."""
        client = self._slot(s)
        call = await self.store.current_call(s, (action,))
        if call is None or call["status"] == "failed":
            call = await self.store.new_call(s, action, body_factory() if body_factory else None)
        if call["status"] == "accepted" and call["operation_id"]:
            return str(call["operation_id"])
        try:
            if action == "deploy":
                resp = await client.deploy(call["body"], call["idempotency_key"])
            else:
                resp = await client.stop(str(s["project_id"]), call["idempotency_key"])
        except SlotOwnerLost:
            raise
        except SlotUnavailable:
            raise Wait("Слот недоступен, повтор…") from None
        except SlotError as exc:
            await self._handle_submit_conflict(s, call, action, exc)
            raise Wait() from None
        await self.store.update_call(call["id"], status="accepted", operation_id=resp["operation_id"],
                                     result={"replayed": resp.get("replayed"), "status": resp.get("status")})
        return resp["operation_id"]

    async def _handle_submit_conflict(self, s, call, action, exc: SlotError):
        """409 handling per slot/README.md. Raises Failure, or returns to retry later."""
        lab_state = (exc.detail.get("laboratory") or {}).get("state")
        if exc.code == "STALE_IDEMPOTENCY_KEY":
            # An earlier success no longer holds. A FAILED lab needs the operator; otherwise
            # the intent is still valid and a new key starts a new intentional operation.
            if lab_state == "FAILED":
                raise Failure("Лаба в слоте в состоянии FAILED, нужен оператор", "SLOT_LAB_FAILED")
            await self.store.update_call(call["id"], status="abandoned", result={"stale": lab_state})
            return
        if exc.code == "OPERATION_IN_PROGRESS":
            return  # Slot busy with another operation: wait
        if exc.code == "INVALID_TRANSITION":
            status = await self._slot(s).lab_status(str(s["project_id"]))
            state = (status or {}).get("state")
            goal = "STOPPED" if action == "stop" else "READY"
            if state == goal:
                await self.store.update_call(call["id"], status="succeeded", result={"already": state})
                return
            if state == "FAILED":
                raise Failure("Лаба в слоте в состоянии FAILED, нужен оператор", "SLOT_LAB_FAILED")
            return  # Transitional state: wait for it
        if exc.status == 404 and action == "stop":
            raise Failure("Слот не знает проект студента; нужен оператор", "SLOT_PROJECT_UNKNOWN")
        # The slot's own code goes to the message; the session code stays from the fixed list.
        raise Failure(f"Слот отклонил {action}: {exc.code or exc.status}: {exc.message}"[:500], "SLOT_REJECTED")

    async def _needs_uplink(self, s) -> bool:
        """Does the ticket of the session have the "Internet" node (NodeSpec.uplink_port)?"""
        try:
            ticket, _ = await self._ticket(s)
        except (LabError, KeyError):
            return False  # The stage that builds the ticket reports it
        return any(isinstance(n, dict) and n.get("uplink_port") is not None for n in ticket.get("nodes", []))

    async def _ticket(self, s):
        """DeployTicket of this session: the exact ticket of the workspace's first deploy (the slot
        refuses another manifest for an existing project), otherwise built from the lab."""
        ws = await self.store.workspace(s["workspace_id"])
        if ws["ticket"]:
            return ws["ticket"], ws
        if s["lab_def"]:
            try:
                return labdef.deploy_ticket(ws["definition"], await self.derived.catalog(s["site"]) if self.derived else (self.settings.images or {}),
                                            project_id=str(s["project_id"]), project_name=s["project_name"],
                                            values=ws["vars"]), ws
            except labvars.MissingValues as exc:  # The name of the value only: never the values
                raise LabError(f"У рабочей копии нет значения студента {exc}") from exc
            except KeyError as exc:
                raise LabError(f"Образ {exc} убран из каталога образов") from exc
        lab = self.catalog.get(s["lab_ref"])
        ticket = deploy_ticket(lab, project_id=str(s["project_id"]), project_name=s["project_name"])
        if not ws["deployed"]:
            async with self.store.pool.connection() as conn:
                await pin_file_ticket(conn, ticket)
        return ticket, ws

    async def _stage_lab_submit(self, s):
        call = await self.store.current_call(s, ("deploy",))
        if s["stop_requested"]:
            return await self._goto_stop(s, lab_may_exist=call is not None)
        if call is None or call["status"] != "succeeded":
            ticket, ws = await self._ticket(s)
            if (call is None or call["status"] == "failed") and not ws["deployed"] \
                    and labsetup.has_console(ws["definition"]):
                await self._require_iol_console(s)
            await self._submit(s, "deploy", lambda: ticket)
        return await self._goto(s, "lab_wait", "Запуск лабы…")

    async def _require_iol_console(self, s):
        """A lab with console steps (`setup`, CONTRACTS 2.6) is created only by a slot with `iol-console` (4.2): an older
        one would type the steps without answering IOS, saving or naming the failed line. Asked of the running slot
        before the first deploy of the project (a resumed project types nothing)."""
        try:
            features = (await self._slot(s).capabilities()).get("features") or []
        except SlotOwnerLost:
            raise
        except SlotUnavailable:
            raise Wait("Слот недоступен, повтор…") from None
        except SlotError:
            features = []  # A slot without /v1/capabilities
        if "iol-console" not in features:
            raise Failure("Слот не умеет вводить команды преднастроя в консоль IOL (нужен слот 0.33.0 с iol-console)",
                          "SLOT_REJECTED", slot_state="free")

    async def _stage_lab_wait(self, s):
        call = await self.store.current_call(s, ("deploy",))
        if call is None or (call["status"] != "succeeded" and not call["operation_id"]):
            return await self._goto(s, "lab_submit", "Запуск лабы…")
        if call["status"] != "succeeded":
            op = await self._operation(s, call)
            if op["status"] == "RUNNING":
                lab = op.get("laboratory") or {}
                msg = SLOT_STAGE_MESSAGES.get(lab.get("state"), "Запуск лабы…")
                progress = op.get("progress")
                if progress:
                    msg = f"{msg} {progress}%"
                raise Wait(msg, progress=progress if isinstance(progress, int) else None)
            if op["status"] != "SUCCEEDED":
                await self.store.update_call(call["id"], status="failed", result={"error": op.get("error")})
                err = op.get("error") or {}
                text = str(err.get("message", ""))
                # Stable codes of slot 0.4.1; the text is matched only for older slots. Both are about
                # the student's project, not the slot: the slot is released as usual.
                if err.get("code") == "PROVISIONING_UNKNOWN" or "Provisioning completion is unknown" in text:
                    raise Failure("Проект создан старым слотом или его первая подготовка оборвалась: "
                                  "продолжить его нельзя", "SLOT_COLD_RESUME_UNSUPPORTED", slot_state="free")
                if err.get("code") == "PROJECT_MISSING":
                    raise Failure("Проекта лабы нет в каталоге студента", "PROJECT_MISSING", slot_state="free")
                if labsetup.may_be_setup(text) and s["lab_def"]:
                    # A step of the teacher's setup failed (its wrapper put the marker last in stderr, or the slot named
                    # the console command of an IOL node): the same lab fails the same way again, so not
                    # SLOT_OPERATION_FAILED, which invites a retry.
                    ws = await self.store.workspace(s["workspace_id"])
                    try:  # A step on a value of type node ran on the node drawn for this project
                        definition = labvars.resolve_nodes(ws["definition"], ws["vars"])
                    except labvars.MissingValues:
                        definition = None
                    failed = labsetup.failure(text, definition, err.get("output"), call["body"])
                    if failed is not None:
                        source = {"error": err, "operation_id": str(call["operation_id"])}
                        if s.get("mode") == "authoring" and self.settings.setup_debug_minutes and not s["stop_requested"]:
                            return await self._hold_for_debug(s, failed, source)
                        raise Failure(SETUP_MESSAGE, "SETUP_FAILED", slot_state="free", source=source,
                                      details={"setup_error": failed})
                raise Failure(f"Слот: {err.get('code', op['status'])}: {text}"[:500], "SLOT_OPERATION_FAILED",
                              source={"error": err, "operation_id": str(call["operation_id"])})
            await self.store.update_call(call["id"], status="succeeded")
        await self.store.mark_deployed(s["workspace_id"], call["body"])
        raw = await self._slot(s).topology(str(s["project_id"]))
        topology = session_topology(s["project_name"], raw, await self._reference(s))
        if s["stop_requested"]:
            return await self._goto(s, "lab_stop", "Остановка лабы…", status="stopping",
                                    slot_state="releasing", topology=topology)
        await self.store.observe_nodes(s, {n["name"]: n.get("status", "unknown") for n in topology["topology"]["nodes"]})
        started = now()
        return await self._goto(
            s, "ready", "Лаба запущена", status="running", slot_state="busy", topology=topology,
            started_at=started, expires_at=started + timedelta(minutes=s["max_duration"]),
        )

    async def _hold_for_debug(self, s, failed, source):
        """An authoring run whose setup step failed stays up for its author (docs/lab-setup/README.md §6b).

        The slot leaves the nodes of a failed deploy running (its lab is FAILED): the session becomes `running` in stage
        setup_debug with the consoles, its error already recorded, so that the stop (by the author or at expires_at)
        ends it `failed` with SETUP_FAILED and setup_error like any other. The workspace is not marked deployed: the
        next start builds a fresh project, as after any first deploy that did not reach READY. No facts, checks or image
        capture: the lab is not what the definition describes.
        """
        try:
            raw = await self._slot(s).topology(str(s["project_id"]))
        except SlotUnavailable:
            raise Wait("Слот недоступен, повтор…") from None
        except SlotError as exc:  # The lab is gone: nothing to look into, the failure as usual
            raise Failure(SETUP_MESSAGE, "SETUP_FAILED", slot_state="free", source=source,
                          details={"setup_error": failed}) from exc
        topology = session_topology(s["project_name"], raw, await self._reference(s))
        await self.store.observe_nodes(s, {n["name"]: n.get("status", "unknown") for n in topology["topology"]["nodes"]})
        error = {"code": "SETUP_FAILED", "stage": s["stage"], "message": SETUP_MESSAGE, "slot_state": "free",
                 "source": source, "setup_error": failed}
        started = now()
        await self.store.event(s["id"], s["slot_vmid"], "setup_debug",
                               {"step": failed["step"], "minutes": self.settings.setup_debug_minutes})
        return await self._goto(
            s, "setup_debug", SETUP_DEBUG_MESSAGE, status="running", slot_state="busy", topology=topology, error=error,
            started_at=started, expires_at=started + timedelta(minutes=self.settings.setup_debug_minutes),
        )

    async def _stage_setup_debug(self, s):
        """The author looks into the lab of a failed setup step until the stop or expires_at (_hold_for_debug)."""
        if s["stop_requested"] or (s["expires_at"] and now() >= s["expires_at"]):
            reason = "maxduration" if not s["stop_requested"] else (s["stop_reason"] or "user")
            return await self._goto(s, "lab_stop", "Остановка лабы…", status="stopping", slot_state="releasing",
                                    stop_requested=True, stop_reason=reason)
        return False

    async def _operation(self, s, call):
        try:
            return await self._slot(s).operation(str(call["operation_id"]))
        except SlotUnavailable:
            raise Wait("Слот недоступен, повтор…") from None
        except SlotError as exc:
            if exc.status == 404:
                raise Failure("Слот не знает операцию (состояние слота потеряно?)", "SLOT_OPERATION_UNKNOWN") from exc
            raise

    # ------------------------------------------------------------------ running
    async def _stage_ready(self, s):
        if s.get("mode") == "authoring":
            stopping = bool(s["stop_requested"] or (s["expires_at"] and now() >= s["expires_at"]))
            _, stale = await self.live_nodes(s, fresh=stopping)
            if stopping and stale:
                # A stale stopped snapshot cannot prove a clean disk at power cut.
                await self.store.observe_nodes(s, {n["name"]: "unknown" for n in s["topology"]["topology"]["nodes"]})
        if s["stop_requested"] or (s["expires_at"] and now() >= s["expires_at"]):
            reason = "maxduration" if not s["stop_requested"] else (s["stop_reason"] or "user")
            msg = {"maxduration": "Время лабы истекло, остановка…",
                   "maintenance": maint.STOPPING_MESSAGE}.get(reason, "Остановка лабы…")
            await self._poll_facts(s, final=True)  # How the lab looked at the end stays in the history
            await self._forecast_step(s, final=True)  # ...and so does the forecast the teacher sees
            return await self._goto(s, "lab_stop", msg, status="stopping", slot_state="releasing",
                                    stop_requested=True, stop_reason=reason)
        await self._poll_facts(s)
        await self._forecast_step(s)
        await self._check_step(s)
        last = self._health_checked.get(s["id"], 0)
        if time.monotonic() - last < 30:
            return False
        self._health_checked[s["id"]] = time.monotonic()
        try:
            status = await self._slot(s).lab_status(str(s["project_id"]))
        except SlotUnavailable:
            return False  # Transient; the plugin still sees the last topology
        if status is None or status.get("state") == "FAILED":
            err = (status or {}).get("error") or {}
            raise Failure(f"Лаба в слоте перешла в FAILED: {err.get('code', 'UNKNOWN')}: "
                          f"{err.get('message', '')}"[:500], "SLOT_LAB_FAILED", source={"error": err})
        return False

    async def _poll_facts(self, s, *, final=False):
        """Read the lab's facts from its slot and store the changes (DESIGN 6.7). Never fails the session.

        Paced by settings.facts_poll_interval; a plugin request for a collection now (facts_refresh_at)
        is passed to the slot first and read a few seconds later. A slot without the route (older than
        0.6.0) is asked again only every five minutes.
        """
        sid, mono = s["id"], time.monotonic()
        client = self._slot(s)
        project_id = str(s["project_id"])
        try:
            asked = s.get("facts_refresh_at")
            if asked is not None and self._facts_refreshed.get(sid) != asked and not final:
                self._facts_refreshed[sid] = asked
                await client.refresh_facts(project_id)
                self._facts_next[sid] = mono + 3  # Time for the slot to collect
                return
            if not final and mono < self._facts_next.get(sid, 0):
                return
            self._facts_next[sid] = mono + self.settings.facts_poll_interval
            records = parse_slot_facts(await client.facts(project_id))
            if any(collector == "iol.l1" for _, _, collector, _ in records):
                self._facts_next[sid] = mono + min(self.settings.facts_poll_interval, 3)
            await self.store.record_facts(sid, records)
        except SlotOwnerLost:
            raise  # The slot no longer accepts our token: the same handling as for any other command
        except SlotError as exc:
            if exc.status == 404:
                self._facts_next[sid] = mono + 300
            elif exc.status is not None or final:
                log.warning("Facts of session %s: %s", sid, exc)
        except psycopg.Error as exc:
            log.warning("Facts of session %s were not stored: %s", sid, type(exc).__name__)

    async def _check_step(self, s):
        """Advance the session's auto-check run, if it has one (CONTRACTS 2.9). Never fails the session.

        queued: ask the slot to collect now. running: wait (up to check_facts_wait) until every started node has a
        collection attempted after the start, reading the slot every few seconds; then grade the snapshot.
        """
        sid, mono = s["id"], time.monotonic()
        try:
            run = await self.store.active_check_run(sid)
            if run is None:
                return
            if run["status"] == "queued":
                if await self.store.start_check_run(run["id"]) is None:
                    return
                await self._ask_collect(s, run)
                return
            rows = await self.store.facts_rows(sid)
            nodes, _ = await self.live_nodes(s)
            statuses = {node_id: n["status"] for node_id, n in nodes.items()}
            # The slot stamps its attempts in whole seconds: one made in the second the run started is fresh.
            stale = stale_nodes(rows, statuses, run["started_at"].replace(microsecond=0))
            # A guest that has not reported once since the lab started is still booting: wait for it like for a
            # stale one, and if it stays silent the run is incomplete ("check again"), not graded on an empty lab.
            reported = {row["node_id"] for row in rows}
            stale |= {nid for nid in await self.guest_fact_nodes(s)
                      if nid not in reported and statuses.get(nid) == "started"}
            if stale and (now() - run["started_at"]).total_seconds() < self.settings.check_facts_wait:
                if mono - self._check_asked.get(sid, float("-inf")) >= CHECK_REASK:
                    # The slot drops a refresh that comes within SLOT_FACTS_MIN_REFRESH of the previous one (a
                    # plugin's "refresh now", say), and a collector read before the run is due again only in 30 s.
                    await self._ask_collect(s, run)
                self._facts_next[sid] = min(self._facts_next.get(sid, mono + 3), mono + 3)
                return
            self._check_asked.pop(sid, None)
            if self._scripted.get(sid) == run["id"]:
                return  # The teacher's scripts of this run are running, or ran and the run is being finished
            try:
                lab = await self._checks_of(s)
            except Exception:  # noqa: BLE001 - a broken run must not break the session
                log.exception("Check %s of session %s failed", run["id"], sid)
                await self.store.finish_check_run(run["id"], error=CHECK_FAILED)
                return
            if (lab[2] or {}).get("scripts"):
                # Scripts take up to minutes: they run beside the session, which keeps answering stop and the rest.
                self._scripted[sid] = run["id"]
                self._tasks["check:" + sid] = asyncio.create_task(
                    self._scripted_check(s, run, rows, statuses, stale, nodes, lab))
                return
            await self._finish_check(s, run, rows, statuses, stale, nodes, lab)
        except SlotOwnerLost:
            raise
        except psycopg.Error as exc:
            log.warning("Check run of session %s: %s", sid, type(exc).__name__)

    async def _forecast_step(self, s, *, final=False):
        """Assess the latest facts snapshot of a running session for the teacher's forecast (CONTRACTS 2.9a).

        Only when the snapshot changed since the last forecast, at most every FORECAST_INTERVAL seconds unless the lab
        is stopping. Nothing is collected and no script is run. Never fails the session.
        """
        sid, mono = s["id"], time.monotonic()
        if not s["topology"] or (not final and mono < self._forecast_next.get(sid, 0)):
            return
        try:
            fresh = await self.store.session(sid)
            if fresh is None or fresh["facts_rev"] == 0 or fresh["checks_error"]:
                return  # No facts yet, or the activity's checks do not fit the lab: nothing to assess by
            if fresh["forecast_rev"] == fresh["facts_rev"] and (
                    (fresh["forecast"] or {}).get("checks_def") == fresh["checks_def"]):
                return  # Assessed already: the same snapshot by the same description (an edit reassesses it)
            self._forecast_next[sid] = mono + FORECAST_INTERVAL
            definition, images, checks = await self._checks_of(s, fresh)
            rows = await self.store.facts_rows(sid)
            nodes, _ = await self.live_nodes(s)
            statuses = {node_id: n["status"] for node_id, n in nodes.items()}
            # A guest that has not reported once is still booting: its objects are not checked yet, as in a run.
            reported = {row["node_id"] for row in rows}
            stale = {nid for nid in await self.guest_fact_nodes(s)
                     if nid not in reported and statuses.get(nid) == "started"}
            state = build_state(0, rows, statuses, self.settings.facts_ttl)
            rules, findings = await asyncio.to_thread(
                checks_mod.assess, topology=s["topology"], state=state, statuses=statuses, definition=definition,
                images=images, checks=checks, stale=stale, now=now(),
                consoles={node_id: n.get("console_type") for node_id, n in nodes.items()})
            await self.store.set_forecast(sid, checks_mod.forecast_basis(rules, findings, checks, fresh["checks_def"]),
                                          fresh["facts_rev"])
        except (SlotOwnerLost, Fenced):
            raise
        except Exception:  # noqa: BLE001 - a forecast must never break the session
            log.exception("Forecast of session %s failed", sid)

    async def _ask_collect(self, s, run):
        """Ask the slot to collect the facts of every node now, and read them a few seconds later."""
        self._check_asked[s["id"]] = time.monotonic()
        try:
            await self._slot(s).refresh_facts(str(s["project_id"]))
        except SlotOwnerLost:
            raise
        except SlotError as exc:
            log.warning("Check %s: facts refresh failed: %s", run["id"], exc)
        self._facts_next[s["id"]] = time.monotonic() + 3  # Time for the slot to collect

    async def _checks_of(self, s, fresh=None):
        """(definition, images, checks) of the lab of a session: what its runs are graded by.

        checks: the document the activity sent (CONTRACTS 2.9, activity checks), else the lab's own. `fresh` is the
        session row just read; without it the row is read again, so an edit sent a moment ago is not missed.
        """
        fresh = fresh or await self.store.session(s["id"]) or s
        definition, images, checks = None, {}, None
        if s["lab_def"]:
            ws = await self.store.workspace(s["workspace_id"])
            definition = ws["definition"]
            images = await self.derived.catalog(s["site"]) if self.derived else dict(self.settings.images or {})
            checks = definition.get("checks")
        elif fresh.get("checks") is None:
            checks = (await asyncio.to_thread(self.catalog.get, s["lab_ref"])).checks
        if fresh.get("checks") is not None:
            checks = fresh["checks"]
        return definition, images, checks

    async def _finish_check(self, s, run, rows, statuses, stale, nodes, lab, scripts=None, nonce=None):
        fresh = await self.store.session(s["id"])
        try:
            result, checks_def = await self._grade_checks(s, run, rows, statuses, stale, nodes, lab, scripts, nonce)
        except Exception:  # noqa: BLE001 - a broken run must not break the session
            log.exception("Check %s of session %s failed", run["id"], s["id"])
            await self.store.finish_check_run(run["id"], error=CHECK_FAILED)
            return
        await self.store.finish_check_run(run["id"], result=result, facts_rev=fresh["facts_rev"],
                                          checks_def=checks_def)

    async def _scripted_check(self, s, run, rows, statuses, stale, nodes, lab):
        """Run the teacher's scripts of a run in the guests (CONTRACTS 2.9 `scripts`), then grade it."""
        scripts = lab[2]["scripts"]
        try:
            await self.store.extend_check_run(run["id"], sum(x["timeout"] for x in scripts))
            client = self._slot(s)
            project_id = str(s["project_id"])
            try:
                exec_shell = "exec-shell" in ((await client.capabilities()).get("features") or [])
            except SlotOwnerLost:
                raise
            except SlotError:
                exec_shell = False

            async def execute(node_id, command, timeout, shell):
                try:
                    return await client.qga_exec(project_id, node_id, command, timeout, shell)
                except SlotOwnerLost:
                    raise
                except SlotError as exc:
                    if exc.status == 504 and exc.code == "EXEC_TIMEOUT":
                        raise scripts_mod.ScriptError("timeout") from exc
                    if exc.status == 409 and exc.code == "SHELL_MISMATCH":
                        raise scripts_mod.ScriptError("shell_mismatch") from exc
                    log.warning("Check %s: script in node %s: %s", run["id"], node_id, exc)
                    raise scripts_mod.ScriptError("unavailable") from exc

            nonce = scripts_mod.new_nonce()
            node_ids = {n["name"]: n["node_id"] for n in s["topology"]["topology"]["nodes"]}
            # {{var.<name>}}: the values of the session's project (labvars.py)
            lab_values = await self.store.workspace_vars(s["workspace_id"]) if s["lab_def"] else None
            results = await scripts_mod.run(scripts, nonce=nonce, node_ids=node_ids, statuses=statuses,
                                            exec_shell=exec_shell, execute=execute, lab_values=lab_values)
        except SlotOwnerLost:
            await self.store.finish_check_run(run["id"], error={
                "code": "SLOT_UNAVAILABLE", "message": "Слот не принял команду: проверка не выполнена"})
            return
        except Exception:  # noqa: BLE001 - a broken run must not break the session
            log.exception("Scripts of check %s of session %s failed", run["id"], s["id"])
            await self.store.finish_check_run(run["id"], error=CHECK_FAILED)
            return
        await self._finish_check(s, run, rows, statuses, stale, nodes, lab, results, nonce)

    async def _grade_checks(self, s, run, rows, statuses, stale, nodes, lab, scripts=None, nonce=None):
        """(result, checks_def) of a run over the stored facts of the session."""
        definition, images, checks = lab
        state = build_state(0, rows, statuses, self.settings.facts_ttl)
        result = await asyncio.to_thread(
            checks_mod.run_checks, topology=s["topology"], state=state, statuses=statuses, definition=definition,
            images=images, checks=checks, grading=run["grading"], stale=stale, now=now(),
            consoles={node_id: n.get("console_type") for node_id, n in nodes.items()}, scripts=scripts, nonce=nonce)
        return result, checks_mod.digest(checks)

    # ------------------------------------------------------------------ stopping
    async def _stage_lab_stop(self, s):
        call = await self.store.current_call(s, ("stop",))
        if call is None or call["status"] not in ("accepted", "succeeded"):
            try:
                status = await self._slot(s).lab_status(str(s["project_id"]))
            except SlotUnavailable:
                raise Wait("Слот недоступен, повтор остановки…") from None
            if status is None or status.get("state") == "STOPPED":
                return await self._goto(s, "ct_stop", "Остановка контейнера слота…")
        if call is None or call["status"] != "succeeded":
            await self._submit(s, "stop", None)
        return await self._goto(s, "lab_stop_wait", "Остановка устройств…")

    async def _stage_lab_stop_wait(self, s):
        call = await self.store.current_call(s, ("stop",))
        if call is None or (call["status"] != "succeeded" and not call["operation_id"]):
            return await self._goto(s, "lab_stop", "Остановка лабы…")
        if call["status"] != "succeeded":
            op = await self._operation(s, call)
            if op["status"] == "RUNNING":
                raise Wait("Остановка устройств…")
            if op["status"] != "SUCCEEDED":
                await self.store.update_call(call["id"], status="failed", result={"error": op.get("error")})
                err = op.get("error") or {}
                raise Failure(f"Слот не смог остановить лабу: {err.get('code', op['status'])}",
                              "SLOT_STOP_FAILED")
            await self.store.update_call(call["id"], status="succeeded")
        return await self._goto(s, "ct_stop", "Остановка контейнера слота…")

    async def _stage_ct_stop(self, s):
        vmid, node = s["slot_vmid"], await self._node(s)
        try:
            if await self.agent.status(node, vmid) == "running":
                try:
                    result = await self.agent.stop(node, vmid, force=False)
                except AgentCommandFailed:
                    # Re-read before escalating: the shutdown may have completed anyway.
                    result = {"state": await self.agent.status(node, vmid)}
                if result.get("state") != "stopped":
                    # Shutdown did not finish: pct stop is the last resort.
                    await self.store.event(s["id"], vmid, "ct_hard_stop", {"node": node})
                    log.warning("Session %s: CT %s did not shut down; hard stop", s["id"], vmid)
                    await self.agent.stop(node, vmid, force=True)
        except AgentQuarantined:
            raise
        except (AgentBusy, AgentUncertain):
            raise Wait("Остановка контейнера слота…") from None
        if await self.agent.status(node, vmid) != "stopped":
            raise Wait("Остановка контейнера слота…")
        if self._slot_kept(s):
            return await self._goto(s, "ct_park", "Освобождение слота…")
        return await self._goto(s, "ct_reset", "Очистка слота…")

    @staticmethod
    def _counts_against_slot(error) -> bool:
        return error["code"] in SLOT_SUSPECT_FAILURES or (
            error["code"] == "TIMEOUT" and error.get("stage") in LAB_STAGE_TIMEOUTS)

    @staticmethod
    def _slot_kept(s) -> bool:
        """The first error of the session leaves the slot failed or in maintenance, not free."""
        return bool(s["error"]) and s["error"].get("slot_state", "free") != "free"

    async def _stage_ct_reset(self, s):
        """Roll the stopped CT back to its clean snapshot. Whatever the student did in the guest ends
        here; the next session starts from the same guest as this one did. The rollback also restores the
        CT config of the snapshot, so ct_park mounts the placeholder afterwards."""
        vmid, node = s["slot_vmid"], await self._node(s)
        try:
            await self.agent.reset(node, vmid)
        except AgentQuarantined:
            raise
        except (AgentBusy, AgentUncertain, AgentNotStopped):
            raise Wait("Очистка слота…") from None
        except (AgentRejected, AgentCommandFailed) as exc:
            # The guest may still hold the last session and the CT config is not what we expect. Park it
            # all the same (the student's directory must not stay mounted), but never hand the slot out.
            code = exc.code or "PCT_FAILED"
            log.error("Session %s: slot %s not reset: %s %s", s["id"], vmid, code, exc.message)
            await self.store.event(s["id"], vmid, "reset_failed", {"code": code, "error": exc.message[:200]})
            return await self._goto(s, "ct_park", "Освобождение слота…", slot_state="maintenance",
                                    slot_message=f"session {s['id']}: reset failed: {code}")
        await self.store.event(s["id"], vmid, "slot_reset", {})
        return await self._goto(s, "ct_park", "Освобождение слота…")

    async def _stage_ct_park(self, s):
        """Replace the student mount, then release. The slot becomes free only when the
        placeholder is confirmed in the Proxmox config; otherwise it goes to maintenance."""
        key = self.settings.placeholder_student_key
        if not key:
            raise Failure("Не настроен обязательный каталог-заглушка", "PARK_REQUIRED",
                          slot_state="maintenance")
        slot_state, slot_message = "free", ""
        held = await self.store.slot(s["slot_vmid"])
        if held and held["state"] == "maintenance":  # ct_reset failed: parked, but not handed out again
            slot_state, slot_message = "maintenance", held["state_message"]
        if key:
            vmid, node = s["slot_vmid"], await self._node(s)
            try:
                await self.agent.set_mounts(node, vmid, student_key=key, data_mode="ro",
                                            code_revision=self.settings.slot_code_revision)
            except AgentQuarantined:
                raise
            except (AgentBusy, AgentUncertain, AgentNotStopped):
                # AgentBusy includes STUDENT_DIR_BUSY: slots of one node released together all mount the
                # same placeholder, and the agent does not wait for its lock. Retried until the stage timeout.
                raise Wait() from None
            except (AgentRejected, AgentCommandFailed) as exc:
                await self.store.event(s["id"], vmid, "park_failed", {"error": exc.message[:200]})
            if not self.mounts_ok(await self.pve.ct_config(vmid), key, read_only=True):
                # Last student's directory may still be configured: no automatic reuse.
                slot_state, slot_message = "maintenance", f"session {s['id']}: placeholder not confirmed"
                log.error("Session %s: slot %s not parked; maintenance", s["id"], vmid)
            else:
                await self.store.set_slot_student(s, None)
        if s["error"]:
            if slot_state == "free" and s["error"].get("slot_state", "free") != "free":
                # A slot-level failure: parked, but kept for the operator.
                slot_state = s["error"]["slot_state"]
                slot_message = slot_failure_message(s["id"], s["error"]["code"], s["error"])
            lab_failures = None
            if slot_state == "free" and self._counts_against_slot(s["error"]):
                lab_failures = list((held or {}).get("lab_failures") or [])
                if s["student_key"] not in lab_failures:
                    lab_failures.append(s["student_key"])
                limit = self.settings.slot_lab_failure_limit
                if limit and len(lab_failures) >= limit:
                    # Different students, one failed lab after another: the slot is the likelier culprit.
                    slot_state = "maintenance"
                    slot_message = (f"{len(lab_failures)} labs of different students failed in a row "
                                    f"(last: session {s['id']}, {s['error']['code']}); look at the slot")
                    log.error("Slot %s held: %s", s["slot_vmid"], slot_message)
            await self.store.finish_session(s, status="failed", message=s["error"]["message"],
                                            error=self._recorded_slot_state(s["error"], slot_state),
                                            slot_state=slot_state, slot_message=slot_message,
                                            lab_failures=lab_failures)
        else:
            reason = s["stop_reason"] or "user"
            message = {"maxduration": "Время лабы истекло",
                       "teacher": "Лаба остановлена преподавателем",
                       "purge": "Лаба удалена",
                       "maintenance": maint.STOP_MESSAGE}.get(reason, "Лаба остановлена")
            # A lab that ran and stopped cleanly shows the slot works: the record of failures starts again.
            clean = [] if slot_state == "free" and s.get("started_at") else None
            await self.store.finish_session(s, status="stopped", message=message,
                                            slot_state=slot_state, slot_message=slot_message,
                                            lab_failures=clean)
        self._forget(s)
        return False

    # ------------------------------------------------------------------ reads for the API
    async def live_nodes(self, s, *, fresh=False) -> tuple[dict, bool]:
        """Node statuses of a running session, cached a few seconds.

        Returns (nodes, stale): stale is True when the slot did not answer and the snapshot from
        the start of the session is returned instead (plugin request П6). Without `fresh` the slot gets LIVE_TIMEOUT
        to answer and a stale answer is kept LIVE_STALE_CACHE seconds; `fresh` (a decision about a stopping lab)
        asks the slot now and waits the whole SLOT_TIMEOUT.
        """
        cached = self._live_cache.get(s["id"])
        if not fresh and cached and time.monotonic() - cached[0] < (LIVE_STALE_CACHE if cached[2] else LIVE_CACHE):
            return cached[1], cached[2]
        nodes, stale = node_states(s["topology"]), True
        observed_at = now()
        try:
            timeout = None if fresh else min(self.settings.slot_timeout, LIVE_TIMEOUT)
            raw = await self._slot(s).topology(str(s["project_id"]), timeout=timeout)
            live = node_states(session_topology(s["project_name"], raw))
            nodes, stale = {k: live.get(k, v) for k, v in nodes.items()}, False
            await self.store.observe_nodes(s, {n["name"]: n.get("status", "unknown") for n in raw.get("nodes", [])}, observed_at=observed_at)
        except (SlotError, Failure):
            pass
        try:
            hidden = await self.consoleless(s)
        except (LabError, KeyError):
            hidden = set()  # Only what the plugin draws: console_ticket asks again and refuses
        nodes = {k: ({**v, "console_type": "none"} if k in hidden else v) for k, v in nodes.items()}
        # Additional console lines (CONTRACTS 2.3, 6.4): only a node with a text console shows them.
        lines = await self.line_counts(s)
        nodes = {k: ({**v, "extra_consoles": lines[k]} if k in lines and v["console_type"] == "telnet" else v)
                 for k, v in nodes.items()}
        self._live_cache[s["id"]] = (time.monotonic(), nodes, stale)
        return nodes, stale

    async def guest_fact_nodes(self, s) -> set:
        """node_ids of a session whose facts come from the guest agent (guest_fact_names); empty if the lab of
        the session can no longer be resolved, as before this was known."""
        known = self._guest_facts.get(s["id"])
        if known is None:
            try:
                ticket, _ = await self._ticket(s)
            except (LabError, KeyError):
                return set()
            names = guest_fact_names(ticket)
            known = {n["node_id"] for n in s["topology"]["topology"]["nodes"] if n["name"] in names}
            self._guest_facts[s["id"]] = known
        return known

    async def line_counts(self, s) -> dict:
        """{node_id: number of additional console lines} of a running session (extra_console_counts); empty if the
        lab of the session can no longer be resolved: the plugin then opens no line."""
        known = self._lines.get(s["id"])
        if known is None:
            try:
                ticket, _ = await self._ticket(s)
            except (LabError, KeyError):
                return {}
            counts = extra_console_counts(ticket)
            known = {n["node_id"]: counts[n["name"]] for n in s["topology"]["topology"]["nodes"] if n["name"] in counts}
            self._lines[s["id"]] = known
        return known

    async def consoleless(self, s) -> set:
        """node_ids of a running session that get no console for anybody, observers included (an image of
        the catalog with `console_type: none`, e.g. the Linux switch). Raises LabError or KeyError if
        the lab of the session can no longer be resolved: the caller must not issue a ticket then."""
        known = self._consoleless.get(s["id"])
        if known is None:
            ticket, _ = await self._ticket(s)
            names = consoleless_names(ticket, await self.derived.catalog(s["site"]) if self.derived else (self.settings.images or {}))
            known = {n["node_id"] for n in s["topology"]["topology"]["nodes"] if n["name"] in names}
            self._consoleless[s["id"]] = known
        return known

    async def iso_nodes(self, s) -> dict:
        """{"sources": {node_id: guest directory}, "targets": [node_id]} of a running session (CONTRACTS 2.12); empty
        when the lab cannot be resolved. A source never gets its own image."""
        known = self._iso.get(s["id"])
        if known is None:
            try:
                ticket, _ = await self._ticket(s)
                images = await self.derived.catalog(s["site"]) if self.derived else (self.settings.images or {})
            except (LabError, KeyError):
                return {"sources": {}, "targets": []}
            sources, targets = iso_names(ticket, images)
            ids = {n["name"]: n["node_id"] for n in s["topology"]["topology"]["nodes"]}
            known = {"sources": {ids[name]: path for name, path in sources.items() if name in ids},
                     "targets": [ids[name] for name in sorted(targets) if name in ids]}
            self._iso[s["id"]] = known
        return known
