"""HTTP API for the Moodle plugin (plugin/docs/SPEC.md §3) plus health endpoints."""

import asyncio
import logging
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from ipaddress import ip_address
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import VERSION, checks as checks_mod, labdef, labs as labs_mod, labvars
from . import revisions
from .derived import DerivedImages, register_routes
from .agent_client import AgentClient, AgentError, start_budget_warnings
from .db import latest_version, make_pool, schema_version
from .errors import public_error
from .facts import build_state
from .labs import Catalog, LabError, LabNotFound, deploy_ticket
from .orchestrator import Failure, Orchestrator
from .ownership import command_scope
from .proxmox import PveClient, PveError
from .slot_client import GatewayClient, SlotClient, SlotError
from .storage import StorageError, student_key, authoring_key
from .store import MaintenanceActive, LIVE, Store, RevisionChanged, ImageWithdrawn, CaptureConflict, Fenced, WorkspacePurging
from .purge import Purges
from .maintenance import Maintenance

log = logging.getLogger("lab_manager.api")


class ApiError(Exception):
    def __init__(self, status: int, error: str, message: str, **extra):
        self.status, self.error, self.message, self.extra = status, error, message, extra


class Strict(BaseModel):
    # Unknown fields are refused (CONTRACTS §1.2): the plugin learns it was not understood.
    model_config = ConfigDict(extra="forbid")


class SessionOptions(Strict):
    mode: str | None = None
    max_duration: int | None = Field(default=None, ge=0, le=7 * 24 * 60)  # Minutes; 0 = default


class ClientInfo(Strict):
    plugin_version: str | None = Field(default=None, max_length=64)
    moodle_release: str | None = Field(default=None, max_length=64)


class SessionCreate(Strict):
    user_id: int = Field(gt=0)
    instance_id: int | None = Field(default=None, gt=0)
    library_lab_id: int | None = Field(default=None, gt=0)
    lab_ref: str | None = Field(default=None, min_length=1, max_length=64)
    lab: dict | None = None  # gns3lab.lab/1 or /2 from Moodle, checked by labdef.check (exactly one of the two)
    course_id: int | None = Field(default=None, ge=0)
    options: SessionOptions | None = None
    client: ClientInfo | None = None
    launch_ip: str | None = Field(default=None, max_length=45)
    checks: dict | None = None  # gns3lab.checks/1 of the activity (CONTRACTS 2.9), not part of lab_def

    @field_validator("launch_ip")
    @classmethod
    def valid_launch_ip(cls, value):
        if value is None:
            return None
        if "%" in value:
            raise ValueError("IP addresses cannot include scope IDs")
        return str(ip_address(value))


class SlotHistoryFilter(Strict):
    user_ids: list[Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]] = Field(max_length=100000)


class LabValidate(Strict):
    lab: dict


class ChecksValidate(Strict):
    """CONTRACTS 2.9, POST /checks/validate: an activity's document against a lab (exactly one of lab and lab_ref)."""
    lab: dict | None = None
    lab_ref: str | None = Field(default=None, min_length=1, max_length=64)
    checks: dict


class ChecksDefinition(Strict):
    """CONTRACTS 2.9, PUT /sessions/{id}/checks-definition: the activity's document, null for the lab's own."""
    checks: dict | None


class TicketRequest(Strict):
    node_id: str = Field(min_length=1, max_length=64)
    readonly: bool = False
    issued_for_user_id: int | None = Field(default=None, gt=0)


class ActivityTicketRequest(Strict):
    issued_for_user_id: int | None = Field(default=None, gt=0)


class Threshold(Strict):
    mark: int = Field(ge=0, le=100, strict=True)
    critical: int | None = Field(default=None, ge=0, strict=True)
    major: int | None = Field(default=None, ge=0, strict=True)
    minor: int | None = Field(default=None, ge=0, strict=True)


class Grading(Strict):
    profile: str | None = None
    overrides: dict[str, str] | None = None
    thresholds: list[Threshold] | None = None
    fail_mark: int | None = Field(default=None, ge=0, le=100, strict=True)


class CheckRequest(Strict):
    requested_by_user_id: int = Field(gt=0)
    grading: Grading | None = None


class ForecastRequest(Strict):
    session_ids: list[str] = Field(min_length=1, max_length=200)
    grading: Grading | None = None
    details: bool = False


UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class IsoRequest(Strict):
    node_id: str = Field(min_length=1, max_length=64)  # the source node
    requested_by_user_id: int | None = Field(default=None, gt=0)  # Journal only (events)


class StopRequest(Strict):
    requested_by_user_id: int | None = Field(default=None, gt=0)  # Journal only (events)


class PurgeRequest(Strict):
    """CONTRACTS §2.10: whose work to delete. At least one id; an activity and a library lab exclude each other."""
    instance_id: int | None = Field(default=None, gt=0)
    user_id: int | None = Field(default=None, gt=0)
    library_lab_id: int | None = Field(default=None, gt=0)


class ReconcileRequest(Strict):
    instance_ids: list[int] = Field(min_length=1, max_length=100000)


OPTIONS = ["max_duration"]
CHECKS_MAX_BYTES = 64 * 1024  # An activity's gns3lab.checks/1, canonical JSON (CONTRACTS 2.9, activity checks)


def iso_or_none(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if value is not None else None


class Services:
    """Everything a request or the orchestrator needs; built once at startup."""

    def __init__(self, settings, *, pve_transport=None, agent_transport=None, slot_transport=None,
                 gateway_transport=None, pool=None):
        self.settings = settings
        self.pool = pool or make_pool(settings.database_url)
        self.store = Store(self.pool)
        self.catalog = Catalog(settings.labs_dir)
        self.pve = PveClient(
            settings.pve_nodes, settings.pve_token_id, settings.pve_token_secret,
            ca_file=settings.pve_ca_file, timeout=settings.pve_timeout,
            retry_after=settings.pve_retry_after, transport=pve_transport,
        )
        self.agent = AgentClient(
            settings.agent_url_template, ca_file=settings.agent_ca_file, cert_file=settings.agent_cert_file,
            key_file=settings.agent_key_file, timeout=settings.agent_timeout,
            start_timeout=settings.agent_start_timeout, mounts_timeout=settings.agent_mounts_timeout,
            stop_timeout=settings.agent_stop_timeout,
            transport=agent_transport,
        )
        self.slots = {
            vmid: SlotClient(s.address, s.port, s.api_token, timeout=settings.slot_timeout,
                             scheme=settings.slot_scheme, ca_file=settings.slot_ca_file,
                             transport=slot_transport)
            for vmid, s in settings.slots.items()
        }
        self.gateway = GatewayClient(settings.gateway_internal_url, settings.gateway_internal_key,
                                     settings.gateway_public_url, transport=gateway_transport)
        self.derived = DerivedImages(self)
        self.orchestrator = Orchestrator(settings, self.store, self.pve, self.agent, self.slots,
                                         self.catalog)
        self.orchestrator.derived = self.derived
        self.purges = Purges(self)
        self.orchestrator.purges = self.purges
        self.maintenance = Maintenance(self.pool)
        self.orchestrator.maintenance = self.maintenance

    async def leader_connection(self):
        from psycopg.rows import dict_row

        return await psycopg.AsyncConnection.connect(self.settings.database_url, autocommit=True,
                                                     row_factory=dict_row)

    async def close(self):
        await self.pve.close()
        await self.agent.close()
        await self.gateway.close()
        for client in self.slots.values():
            await client.close()
        await self.pool.close()


def create_app(services: Services, *, run_orchestrator=True) -> FastAPI:
    async def warn_start_budget():
        """The agents report how long a start may take (1.2.1); a shorter AGENT_START_TIMEOUT loses starts."""
        try:
            for line in await start_budget_warnings(services.agent, await services.pve.online_nodes(),
                                                    services.settings.agent_start_timeout):
                log.warning(line)
        except Exception as exc:  # noqa: BLE001 - a diagnostic must never stop the service
            log.warning("Start budget of the agents not checked: %s", type(exc).__name__)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await services.pool.open(wait=True, timeout=10)
        async with services.pool.connection() as conn:
            version = await schema_version(conn)
        if version != latest_version():
            raise RuntimeError(f"DB schema version {version}, expected {latest_version()}: run admin migrate")
        if settings.images is not None:
            configured = await revisions.verified_catalog(services)
            async with services.pool.connection() as conn:
                await revisions.register(conn, configured)
        await services.store.sync_slots(list(services.settings.slots.values()))

        async def collect_images():
            while True:
                try:
                    for report in await revisions.collect(services, apply=True):
                        if "unavailable" in report:
                            log.warning("Image collection deferred: %s", report)
                except Exception:
                    log.exception("Image inventory unavailable")
                await asyncio.sleep(3600)

        gc_task = asyncio.create_task(collect_images()) if run_orchestrator and settings.images is not None else None
        budget_task = None
        if run_orchestrator:
            budget_task = asyncio.create_task(warn_start_budget())
        task = None
        if run_orchestrator:
            task = asyncio.create_task(services.orchestrator.run_forever(services.leader_connection))
        app.state.orchestrator_task = task
        try:
            yield
        finally:
            for t in (task, budget_task, gc_task):
                if t:
                    t.cancel()
                    await asyncio.gather(t, return_exceptions=True)
            await services.close()

    app = FastAPI(title="Lab Manager", version=VERSION, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    settings = services.settings
    store = services.store

    @app.exception_handler(ApiError)
    async def api_error(request, exc: ApiError):
        return JSONResponse(status_code=exc.status,
                            content={"error": exc.error, "message": exc.message, **exc.extra})

    @app.exception_handler(MaintenanceActive)
    async def admission_closed(request, exc):
        return JSONResponse(status_code=503, content={
            "error": "maintenance", "message": "Идёт техническое обслуживание",
            "maintenance": await services.maintenance.public_state(),
        })

    @app.exception_handler(ImageWithdrawn)
    async def withdrawn_handler(request, exc):
        return JSONResponse(status_code=409, content={"error": "lab_invalid", "message": str(exc)})

    @app.exception_handler(WorkspacePurging)
    async def workspace_purging(request, exc):
        return JSONResponse(status_code=409, content={"error": "workspace_purging", "message": str(exc)})

    @app.exception_handler(CaptureConflict)
    async def capture_conflict(request, exc):
        return JSONResponse(status_code=409, content={"error": "capture_in_progress", "message": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        errors = exc.errors()
        unknown = [".".join(map(str, e["loc"][1:])) for e in errors if e.get("type") == "extra_forbidden"]
        if unknown:
            return JSONResponse(status_code=400, content={"error": "unsupported_field",
                                                          "message": f"Unsupported fields: {', '.join(unknown)}"})
        fields = ", ".join(".".join(map(str, e["loc"][1:])) for e in errors) or "body"
        return JSONResponse(status_code=400, content={"error": "invalid_request",
                                                      "message": f"Invalid fields: {fields}"})

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        return JSONResponse(status_code=exc.status_code,
                            content={"error": "not_found" if exc.status_code == 404 else "http_error",
                                     "message": str(exc.detail)})

    @app.exception_handler(psycopg.Error)
    async def db_error(request, exc):
        log.error("Database error: %s", type(exc).__name__)
        return JSONResponse(status_code=503, content={"error": "storage_unavailable",
                                                      "message": "Database unavailable"})

    def site_of(request: Request):
        """Bearer secret of the site named in X-Moodle-Site; constant-time comparison."""
        site = settings.site(request.headers.get("X-Moodle-Site"))
        auth = request.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        expected = site.secret if site else "x" * 64
        if not (secrets.compare_digest(token.encode(), expected.encode()) and site):
            raise ApiError(401, "unauthorized", "Invalid credentials or unknown X-Moodle-Site")
        return site

    def stopping(s):
        return s["stop_requested"] or (s["expires_at"] is not None and datetime.now(timezone.utc) >= s["expires_at"])

    def shown(s):
        """The session as the plugin sees it: a stop the orchestrator has not reached yet is already stopping.

        The orchestrator honours a stop only between its steps, and a step such as lab_wait lasts while the
        devices boot. Until then the row keeps queued/starting/running; reporting that would bring back the
        stop button after every poll and invite more clicks (CONTRACTS 2.3, stage stop_pending).
        """
        if stopping(s) and s["status"] in ("queued", "starting", "running"):
            return {**s, "status": "stopping", "stage": "stop_pending", "progress": None,
                    "status_message": "Остановка: завершается текущий шаг…"}
        return s

    def summary(s, maintenance=None):
        s = shown(s)
        body = {
            "schema": "gns3lab.session/1",
            "session_id": s["id"],
            "lab_ref": s["lab_ref"],
            "lab_def": s["lab_def"],
            "status": s["status"],
            "stage": s["stage"],
            "status_message": s["status_message"],
            "error": public_error(s["error"]) if s["status"] == "failed" else None,
            "started_at": iso_or_none(s["started_at"]),
            "expires_at": iso_or_none(s["expires_at"]),
        }
        if s["progress"] is not None:
            body["progress"] = s["progress"]
        if (s["status"] == "failed" or s["stage"] == "setup_debug") and (s["error"] or {}).get("setup_error"):
            # CONTRACTS 2.3: the step of the lab's setup that failed; also while an authoring run is kept for debugging
            body["setup_error"] = s["error"]["setup_error"]
        if s.get("slot_vmid") is not None and s["status"] in ("starting", "running", "stopping"):
            body["slot_vmid"] = s["slot_vmid"]  # CONTRACTS 2.3: Proxmox VMID of the slot CT, for the student
        if s.get("mode"):
            body["mode"] = s["mode"]
        if maintenance and maintenance["state"] != "off":
            body["maintenance"] = maintenance  # CONTRACTS 2.11
        if "checks_def" in s:  # CONTRACTS 2.3: which description the session is checked by (2.9)
            body["checks_def"] = s["checks_def"]
            body["checks_source"] = "activity" if s["checks"] is not None or s["checks_error"] else "lab"
            if s["checks_error"]:
                body["checks_error"] = s["checks_error"]
        return body

    async def present(s):
        s = shown(s)
        body = summary(s, await services.maintenance.public_state())
        body["features"] = ["consoles"] if s["status"] == "running" else []
        if s["status"] == "running" and s["facts_polled_at"] is not None:
            body["features"] += ["facts"]  # The slot of this session serves facts (CONTRACTS 2.7)
            if not s["checks_error"]:
                body["features"] += ["checks"]  # CONTRACTS 2.9: not with a document of the activity that does not fit
        if s["status"] == "running" and s["topology"]:
            body["topology"] = s["topology"]
            body["nodes"], stale = await services.orchestrator.live_nodes(s)
            if stale:
                body["nodes_stale"] = True
        if s["status"] == "running" and s["topology"] and s["stage"] != "setup_debug":  # The slot's lab is FAILED
            iso = await services.orchestrator.iso_nodes(s)
            if iso["sources"] and iso["targets"]:  # CONTRACTS 2.12
                body["features"] += ["iso"]
                body["iso"] = {"sources": sorted(iso["sources"]), "targets": iso["targets"]}
        if s.get("mode") == "authoring":
            body["capture_nodes"] = await services.derived.candidates(s)
        if s["lab_def"]:
            values = await store.workspace_vars(s["workspace_id"])
            if values:
                # CONTRACTS 2.3: the values of the project (`vars` of the lab), only in the answers about one session;
                # the plugin shows them to the author and to observers, never to the student
                body["vars"] = values
        return body

    async def own_session(session_id, site):
        s = await store.session(session_id, site.slug)
        if not s:
            raise ApiError(404, "session_not_found", "Unknown session")
        return s

    # ------------------------------------------------------------------ health
    @app.get("/healthz")
    async def healthz():
        return {"status": "ok", "version": VERSION}

    @app.get("/readyz")
    async def readyz():
        checks = {}
        try:
            async with services.pool.connection() as conn:
                ok = await asyncio.wait_for(schema_version(conn), 3) == latest_version()
            checks["database"] = {"ok": ok}
        except Exception:  # noqa: BLE001 - readiness reports, never raises
            checks["database"] = {"ok": False, "code": "DATABASE_UNAVAILABLE"}
        orch = services.orchestrator
        task = getattr(app.state, "orchestrator_task", None)
        alive = task is not None and not task.done()
        fresh = orch.last_tick is not None and time.monotonic() - orch.last_tick < 60
        checks["orchestrator"] = {"ok": alive and orch.leader and fresh,
                                   "leader": orch.leader, "fresh": fresh}
        try:
            checks["labs"] = {"ok": settings.labs_dir.is_dir()}
        except OSError:
            checks["labs"] = {"ok": False}
        ready = all(c["ok"] for c in checks.values())
        return JSONResponse(status_code=200 if ready else 503,
                            content={"status": "ready" if ready else "not_ready", "version": VERSION,
                                     "checks": checks})

    # ------------------------------------------------------------------ SPEC §3
    async def check_lab(lab, site, *, session=None):
        if settings.images is None:
            raise ApiError(400, "unsupported_field", "Lab definitions are not enabled (no image catalog)")
        bindings = {}
        images = await services.derived.catalog(site.slug, bindings)
        args = (lab, images, bindings, site.limits, settings.lab_memory_overhead_mb)
        if session and any(ref != binding.current for ref, binding in bindings.items()):
            workspaces = await store.definition_workspaces(site.slug, session.user_id, session.instance_id,
                                                          session.library_lab_id)
            for ws in workspaces:
                try:
                    saved = revisions.check_project(*args, workspace=ws)
                except labdef.LabInvalid:
                    continue
                if saved.lab_def == ws["lab_def"] and saved.definition["nodes"] == ws["definition"]["nodes"]:
                    return saved, images
        try:
            return revisions.check_project(*args), images
        except labdef.LabInvalid as exc:
            raise ApiError(422, "lab_invalid", "The lab definition is invalid", problems=exc.problems) from exc

    async def fit_checks(raw, *, checked=None, definition=None, lab=None, site_slug):
        """(normalized, problems) of an activity's gns3lab.checks/1 against a lab: a definition of Moodle (checked or
        stored) or a catalog lab. The images are the site's catalog, as when the lab itself is checked."""
        if len(checks_mod.canonical(raw).encode()) > CHECKS_MAX_BYTES:
            return None, [{"path": "checks", "code": "too_large", "message": f"{CHECKS_MAX_BYTES} bytes at most"}]
        if lab is not None:
            return labs_mod.check_checks(raw, lab)
        return labdef.check_checks(raw, checked.definition if checked else definition,
                                   await services.derived.catalog(site_slug))

    async def lab_of(s):
        """(stored definition, catalog lab) of a session: one of the two is None."""
        if s["lab_def"]:
            return (await store.workspace(s["workspace_id"]))["definition"], None
        try:
            return None, await asyncio.to_thread(services.catalog.get, s["lab_ref"])
        except LabNotFound as exc:
            raise ApiError(404, "lab_not_found", "Unknown lab_ref") from exc
        except LabError as exc:
            raise ApiError(409, "lab_invalid", str(exc)) from exc

    def checks_invalid(problems):
        return ApiError(422, "checks_invalid", "The checks do not fit the lab", problems=problems)

    @app.get("/api/v1/info")
    async def info(site=Depends(site_of)):
        # resume: the next session continues the project; checks: CONTRACTS 2.9
        # iso: POST /sessions/{id}/iso (CONTRACTS 2.12); a session says whether its lab has a source and a target
        # check-scripts: the teacher's scripts in `checks` and `result.scripts` of a run (CONTRACTS 2.9)
        # check-script-needs: a script waits for earlier ones and takes their values: `needs`, {{id.group}} (2.9)
        # forecast: POST /forecasts, the teacher's mark from the facts alone (CONTRACTS 2.9a)
        # live-sessions: GET /live-sessions, every live session of the site for its administrator (CONTRACTS 2.13)
        # console-activity: POST /sessions/{id}/activity-tickets, the owner's consoles for an observer (CONTRACTS 6.3)
        # activity-checks: the activity's own gns3lab.checks/1 outside the lab: POST /checks/validate, `checks` of
        # POST /sessions, PUT /sessions/{id}/checks-definition (CONTRACTS 2.9)
        features = ["consoles", "observer", "resume", "facts", "checks", "check-scripts", "check-script-needs", "forecast",
                    "activity-checks",
                    "purge",
                    "maintenance", "iso", "live-sessions", "console-activity", "slot-history", "student-directories", "slot-history-users"]
        body = {"schema": "gns3lab.info/1", "version": VERSION, "session_schemas": ["gns3lab.session/1"],
                "options": list(OPTIONS), "features": features}
        if settings.images is not None:
            # lab-setup: the teacher's setup steps `setup` of gns3lab.lab/2 (CONTRACTS 2.6), SETUP_FAILED (2.5);
            # setup-iol-console: their field `console` (lines typed into the console of an IOL node; slot `iol-console`)
            # setup-vars: `vars` of gns3lab.lab/2, values drawn for each project that the setup steps and the check
            # scripts take as {{var.<name>}} (CONTRACTS 2.6, 2.9); `vars` of the session object (2.3)
            features += ["images", "project-image-revisions", "lab_definitions", "lab_constructor", "lab-setup", "setup-iol-console", "setup-vars",
                         "random_ifnames", "extra_disks", "extra_consoles"]
            body["lab_formats"] = list(labdef.FORMATS)
            body["limits"] = site.limits.public()
        if await services.derived.enabled():
            features.append("image_capture")
            body["options"].append("mode")
        return body

    @app.get("/api/v1/maintenance")
    async def maintenance_state(site=Depends(site_of)):
        """CONTRACTS 2.11: the plugin reads it on pages without a live session."""
        return {"schema": "gns3lab.maintenance/1", **await services.maintenance.public_state()}

    async def refuse_in_maintenance(*, started_only=False):
        state = await services.maintenance.public_state()
        if state["state"] != "off" and not (started_only and state["state"] == "announced"):
            raise ApiError(503, "maintenance", "Идёт техническое обслуживание: запуск лаб временно недоступен",
                           maintenance=state)

    @app.get("/api/v1/images")
    async def images(site=Depends(site_of)):
        if settings.images is None:
            raise ApiError(404, "not_found", "No image catalog")
        bindings = {}
        images = await services.derived.catalog(site.slug, bindings)
        # Legacy rev-* references remain readable when an old draft is opened.
        physical = images.copy()
        for ref, binding in bindings.items():
            image = physical[binding.current]
            images[ref] = image.model_copy(update={"id": ref, "retired": ref != binding.family})
        return {"images": [image.public() for image in images.values() if site.limits.allows(image.limit_id)]}

    @app.post("/api/v1/labs/validate")
    async def validate_lab(body: LabValidate, site=Depends(site_of)):
        checked, _ = await check_lab(body.lab, site)
        return {"lab_def": checked.lab_def, "resources": checked.resources, "warnings": list(checked.warnings)}

    @app.post("/api/v1/checks/validate")
    async def validate_checks(body: ChecksValidate, site=Depends(site_of)):
        """CONTRACTS 2.9: an activity's document against the lab it is meant for; nothing is stored."""
        if (body.lab is None) == (body.lab_ref is None):
            raise ApiError(400, "invalid_request", "Exactly one of lab_ref and lab is required")
        checked, lab = None, None
        if body.lab is not None:
            checked, _ = await check_lab(body.lab, site)
        else:
            try:
                lab = await asyncio.to_thread(services.catalog.get, body.lab_ref)
            except LabNotFound as exc:
                raise ApiError(404, "lab_not_found", "Unknown lab_ref") from exc
            except LabError as exc:
                raise ApiError(409, "lab_invalid", str(exc)) from exc
        normalized, problems = await fit_checks(body.checks, checked=checked, lab=lab, site_slug=site.slug)
        if problems:
            raise checks_invalid(problems)
        return {"checks_def": checks_mod.digest(normalized), "warnings": []}

    @app.get("/api/v1/labs")
    async def list_labs(site=Depends(site_of)):
        try:
            return await asyncio.to_thread(services.catalog.list)
        except LabError as exc:
            raise ApiError(503, "catalog_unavailable", str(exc)) from exc

    @app.get("/api/v1/labs/{lab_ref}/topology")
    async def lab_topology(lab_ref: str, site=Depends(site_of)):
        try:
            lab = await asyncio.to_thread(services.catalog.get, lab_ref)
        except LabNotFound as exc:
            raise ApiError(404, "lab_not_found", "Unknown lab_ref") from exc
        except LabError as exc:
            raise ApiError(409, "lab_invalid", str(exc)) from exc
        return lab.topology

    @app.get("/api/v1/sessions")
    async def find_session(instance_id: int | None = None, user_id: int | None = None, library_lab_id: int | None = None, site=Depends(site_of)):
        if library_lab_id is not None:
            if instance_id is not None or user_id is None or library_lab_id <= 0:
                raise ApiError(400, "invalid_request", "Invalid authoring lookup")
            async with store.pool.connection() as conn:
                cur = await conn.execute("SELECT * FROM sessions WHERE site = %s AND user_id = %s AND library_lab_id = %s ORDER BY created_at DESC LIMIT 1", (site.slug, user_id, library_lab_id))
                session = await cur.fetchone()
            if session is None:
                raise ApiError(404, "session_not_found", "No authoring session")
            return await present(session)
        if instance_id is None:
            raise ApiError(400, "invalid_request", "instance_id is required")
        if user_id is None:
            # Observer page: one entry per student of the activity, without topology (П1).
            rows = await store.activity_sessions(site.slug, instance_id)
            maintenance = await services.maintenance.public_state() if rows else None
            return [dict(summary(s, maintenance), user_id=s["user_id"]) for s in rows]
        s = await store.latest_session(site.slug, user_id, instance_id)
        if not s:
            raise ApiError(404, "session_not_found", "No session for this user and instance")
        return await present(s)

    @app.get("/api/v1/live-sessions")
    async def live_sessions(site=Depends(site_of)):
        """CONTRACTS 2.13: the site administrator's page of busy slots. Slots are shared by the sites, so only
        counts of them are given; sessions are this site's alone."""
        rows = await store.site_live_sessions(site.slug)
        slots = [r for r in await store.slots() if r["in_config"]]
        maintenance = await services.maintenance.public_state() if rows else None
        return {
            "schema": "gns3lab.live_sessions/1",
            "slots": {"total": len(slots),
                      "free": sum(r["state"] == "free" for r in slots),
                      "unavailable": sum(r["state"] in ("failed", "maintenance") for r in slots)},
            "sessions": [dict(summary(s, maintenance), user_id=s["user_id"], instance_id=s["instance_id"],
                              course_id=s["course_id"], library_lab_id=s["library_lab_id"],
                              created_at=iso_or_none(s["created_at"])) for s in rows],
        }

    async def slot_history_page(site, limit, offset, user_ids=None):
        rows, total = await store.slot_history(site.slug, limit, offset, user_ids=user_ids)
        return {"total": total, "sessions": [
            dict(row, started_at=iso_or_none(row["started_at"])) for row in rows
        ]}

    @app.get("/api/v1/slot-history")
    async def slot_history(site=Depends(site_of), limit: int = Query(50, ge=1, le=100),
                           offset: int = Query(0, ge=0, le=2**31 - 1)):
        return await slot_history_page(site, limit, offset)

    @app.post("/api/v1/slot-history")
    async def filtered_slot_history(body: SlotHistoryFilter, site=Depends(site_of),
                                    limit: int = Query(50, ge=1, le=100),
                                    offset: int = Query(0, ge=0, le=2**31 - 1)):
        return await slot_history_page(site, limit, offset, body.user_ids)

    @app.get("/api/v1/student-directories")
    async def student_directories(site=Depends(site_of)):
        # One node can read the shared inventory. Prefer a node that also reports sizes.
        fallback = None
        try:
            async with asyncio.timeout(8):
                for node in await services.pve.online_nodes():
                    try:
                        inventory = await services.agent.student_directories(node, site.slug)
                    except AgentError:
                        continue
                    if inventory is None:
                        continue
                    rows, has_sizes = inventory
                    if has_sizes:
                        return {"directories": rows}
                    fallback = rows
        except (PveError, TimeoutError):
            pass
        if fallback is not None:
            return {"directories": fallback}
        raise ApiError(503, "student_directories_unavailable",
                       "No online node agent could list student directories on CephFS")

    @app.post("/api/v1/sessions")
    async def create_session(body: SessionCreate, site=Depends(site_of)):
        for _ in range(2):
            try:
                return await start_session(body, site)
            except RevisionChanged:
                continue
        raise ApiError(409, "lab_invalid", "The saved project or image catalog changed during validation")

    async def start_session(body, site):
        mode = body.options.mode if body.options else None
        authoring = mode == "authoring"
        if (mode not in (None, "authoring") or
                (authoring and (body.instance_id is not None or body.library_lab_id is None or body.lab is None or body.lab_ref is not None)) or
                (not authoring and (body.instance_id is None or body.library_lab_id is not None))):
            raise ApiError(400, "invalid_request", "Invalid authoring identity or mode")
        if authoring and not await services.derived.enabled():
            raise ApiError(400, "unsupported_field", "Authoring is unavailable")
        if (body.lab_ref is None) == (body.lab is None):
            raise ApiError(400, "invalid_request", "Exactly one of lab_ref and lab is required")
        if authoring and body.checks is not None:
            raise ApiError(400, "invalid_request", "An authoring session has no activity and no checks of one")
        # A definition is checked (and hashed) even for a repeated POST: lab_def identifies the lab.
        checked, image_map = await check_lab(body.lab, site, session=body) if body.lab is not None else (None, {})
        lab_def = checked.lab_def if checked else None

        def same(s):
            return s["instance_id"] == body.instance_id and s.get("library_lab_id") == body.library_lab_id and s["lab_ref"] == body.lab_ref and s["lab_def"] == lab_def

        def conflict(s):
            # The student's own other lab, so the plugin can link to it (П3).
            return ApiError(409, "session_conflict", "У студента уже запущена другая лаба; сначала остановите её",
                            conflict={"instance_id": s["instance_id"], "course_id": s["course_id"],
                                      "lab_ref": s["lab_ref"], "lab_def": s["lab_def"], "status": s["status"]})

        existing = await store.live_session(site.slug, body.user_id, library_lab_id=body.library_lab_id)
        if existing:
            if not same(existing):
                raise conflict(existing)
            if body.checks is not None:
                # The activity's checks follow it to the live lab; a document that does not fit is not applied,
                # and neither is one whose catalog lab broke meanwhile: the student gets the live lab regardless.
                try:
                    definition, catalog_lab = (None, None) if checked else await lab_of(existing)
                    normalized, problems = await fit_checks(body.checks, checked=checked, definition=definition,
                                                            lab=catalog_lab, site_slug=site.slug)
                except ApiError:
                    normalized, problems = None, [None]
                if not problems and checks_mod.digest(normalized) != existing["checks_def"]:
                    existing = await store.set_checks(existing["id"], checks=normalized,
                                                      checks_def=checks_mod.digest(normalized)) or existing
            return JSONResponse(status_code=200, content=await present(existing))  # options not re-applied
        await refuse_in_maintenance()  # CONTRACTS 2.11: no new lab once maintenance is announced
        try:
            lab = None if checked else await asyncio.to_thread(services.catalog.get, body.lab_ref)
            resources = checked.resources if checked else lab.resources
            if not resources or not all(resources.get(k, 0) > 0 for k in ("cores", "memory_mb")):
                raise LabError("Explicit cores and memory_mb are required for resource reservations")
            key = authoring_key(site.slug, body.user_id, body.library_lab_id) if authoring else student_key(site.slug, body.user_id)
        except LabNotFound as exc:
            raise ApiError(404, "lab_not_found", "Unknown lab_ref") from exc
        except LabError as exc:
            raise ApiError(409, "lab_invalid", str(exc)) from exc
        except StorageError as exc:
            raise ApiError(400, "invalid_request", str(exc)) from exc
        nodes = (checked.definition["nodes"] if checked else lab.ticket["nodes"])
        if any(n.get("uplink_port") is not None for n in nodes) and not any(
                "uplink" in slot.features for slot in settings.slots.values()):
            raise ApiError(409, "unsupported_lab", "The lab has a node with an internet uplink, no slot offers it")
        requested = body.options.max_duration if body.options else None
        max_duration = min(requested, settings.max_duration_limit) if requested else settings.default_max_duration
        if authoring:
            max_duration = min(requested or settings.authoring_max_duration, settings.authoring_max_duration)
        busy = labdef.busy_cpus(checked.definition["nodes"], image_map) if checked else 0
        ticket_images = await services.derived.catalog(site.slug) if not checked and settings.images is not None else None
        # Which description the session is checked by (CONTRACTS 2.9): the activity's, else the lab's own. A document
        # of the activity that does not fit the lab does not stop the lab: the session has no checks then.
        checks, checks_error = None, None
        checks_def = checks_mod.digest(checked.definition.get("checks") if checked else lab.checks)
        if body.checks is not None:
            normalized, problems = await fit_checks(body.checks, checked=checked, lab=lab, site_slug=site.slug)
            if problems:
                checks_def, checks_error = None, {"code": "checks_invalid", "problems": problems}
            else:
                checks, checks_def = normalized, checks_mod.digest(normalized)
        s, created = await store.create_session(
            site=site.slug, user_id=body.user_id, instance_id=body.instance_id,
            course_id=body.course_id, lab_ref=body.lab_ref, max_duration=max_duration,
            student_key=key, resources=resources, mode=mode, library_lab_id=body.library_lab_id,
            lab_def=lab_def, definition=checked.definition if checked else None, busy_cpus=busy, ticket_images=ticket_images,
            checks=checks, checks_def=checks_def, checks_error=checks_error, launch_ip=body.launch_ip,
            # The values of a new project are drawn before its ticket is built (labvars.py): the steps take them
            vars_factory=(lambda: labvars.generate(checked.definition)) if checked else None,
            ticket_factory=lambda pid, name, values: (
                labdef.deploy_ticket(checked.definition, image_map, project_id=pid, project_name=name, values=values)
                if checked else deploy_ticket(lab, project_id=pid, project_name=name)),
        )
        if not created and not same(s):
            raise conflict(s)  # A concurrent POST for another activity won
        if created and body.client:
            await store.event(s["id"], None, "plugin_client", body.client.model_dump(exclude_none=True))
        services.orchestrator.wake()
        return JSONResponse(status_code=201 if created else 200, content=await present(s))

    @app.post("/api/v1/purges")
    async def purge(body: PurgeRequest, site=Depends(site_of)):
        if (body.instance_id is None and body.user_id is None and body.library_lab_id is None) or (
                body.instance_id is not None and body.library_lab_id is not None):
            raise ApiError(400, "invalid_request", "Name instance_id, user_id or library_lab_id; not an activity and a library lab")
        return await services.purges.request(site.slug, instance_id=body.instance_id, user_id=body.user_id,
                                             library_lab_id=body.library_lab_id)

    @app.post("/api/v1/purges/reconcile")
    async def reconcile(body: ReconcileRequest, site=Depends(site_of)):
        if any(type(i) is not int or i <= 0 for i in body.instance_ids):
            raise ApiError(400, "invalid_request", "instance_ids are positive integers")
        return await services.purges.reconcile(site.slug, body.instance_ids)

    @app.get("/api/v1/sessions/{session_id}")
    async def get_session(session_id: str, site=Depends(site_of)):
        return await present(await own_session(session_id, site))

    @app.post("/api/v1/sessions/{session_id}/stop")
    async def stop_session(session_id: str, body: StopRequest | None = None, site=Depends(site_of)):
        s = await own_session(session_id, site)
        if s["status"] not in ("stopped", "failed"):
            by = body.requested_by_user_id if body else None
            reason = "user" if by is None or by == s["user_id"] else "teacher"
            await store.request_stop(s["id"], site.slug, reason)
            if by is not None:
                await store.event(s["id"], s["slot_vmid"], "stop_requested_by", {"user_id": by})
            services.orchestrator.wake()
            s = await own_session(session_id, site)
        return await present(s)  # A requested stop already reads as stopping (shown)

    @app.get("/api/v1/sessions/{session_id}/state")
    async def session_state(session_id: str, since_rev: int | None = Query(default=None, ge=0),
                            site=Depends(site_of)):
        """Facts of the lab (CONTRACTS 2.7): the last stored state, also for a finished session."""
        s = await own_session(session_id, site)
        if since_rev is not None and since_rev == s["facts_rev"]:
            return Response(status_code=304)
        statuses = {}
        if s["status"] == "running" and s["topology"]:
            nodes, _stale = await services.orchestrator.live_nodes(s)
            statuses = {node_id: n["status"] for node_id, n in nodes.items()}
        return build_state(s["facts_rev"], await store.facts_rows(s["id"]), statuses, settings.facts_ttl)

    @app.post("/api/v1/sessions/{session_id}/state/refresh", status_code=202)
    async def refresh_state(session_id: str, site=Depends(site_of)):
        s = await own_session(session_id, site)
        if s["status"] != "running" or stopping(s):
            raise ApiError(409, "session_not_running", "Session is not running")
        await store.request_facts_refresh(s["id"])
        services.orchestrator.wake()
        return Response(status_code=202)

    # ------------------------------------------------------------------ auto-checks (CONTRACTS 2.9)
    def present_run(r, full=True):
        body = {"schema": "gns3lab.check-run/1", "run_id": r["id"], "session_id": r["session_id"],
                "status": r["status"], "requested_by_user_id": r["requested_by_user_id"],
                "requested_at": iso_or_none(r["requested_at"]), "started_at": iso_or_none(r["started_at"]),
                "finished_at": iso_or_none(r["finished_at"]), "facts_rev": r["facts_rev"],
                "checks_def": r["checks_def"], "grading": r["grading"], "result": r["result"], "error": r["error"]}
        if not full and body["result"] is not None:
            body["result"] = {k: v for k, v in body["result"].items() if k not in ("findings", "rules", "scripts")}
        return body

    @app.post("/api/v1/sessions/{session_id}/checks", status_code=202)
    async def start_check(session_id: str, body: CheckRequest, site=Depends(site_of)):
        s = await own_session(session_id, site)
        if s["status"] != "running" or stopping(s):
            raise ApiError(409, "session_not_running", "Session is not running")
        if s["stage"] == "setup_debug":
            raise ApiError(409, "setup_failed", "The setup of the lab failed: the lab is kept for debugging only")
        if s["checks_error"]:
            raise ApiError(409, "checks_invalid", "The checks of the activity do not fit the lab",
                           problems=s["checks_error"].get("problems", []))
        try:
            grading = checks_mod.normalize_grading(body.grading.model_dump(exclude_none=True) if body.grading else None)
        except ValueError as exc:
            raise ApiError(400, "invalid_request", str(exc)) from exc
        run = await store.create_check_run(s["id"], body.requested_by_user_id, grading)
        if run is None:
            active = await store.active_check_run(s["id"])
            raise ApiError(409, "check_in_progress", "Проверка уже идёт", run_id=active["id"] if active else None)
        await store.event(s["id"], s["slot_vmid"], "check_requested",
                          {"run_id": run["id"], "user_id": body.requested_by_user_id})
        services.orchestrator.wake()
        return JSONResponse(status_code=202, content=present_run(run))

    @app.put("/api/v1/sessions/{session_id}/checks-definition")
    async def put_checks_definition(session_id: str, body: ChecksDefinition, site=Depends(site_of)):
        """CONTRACTS 2.9: an edit of the activity's checks reaches a live lab. Checked against the lab of this session,
        which may be an earlier version than the activity's: a document that does not fit leaves it as it was."""
        s = await own_session(session_id, site)
        if s["status"] not in LIVE:
            raise ApiError(409, "session_not_running", "Session is not running")
        if s.get("mode") == "authoring":
            raise ApiError(400, "invalid_request", "An authoring session has no activity and no checks of one")
        definition, catalog_lab = await lab_of(s)
        if body.checks is None:
            normalized = None
            checks_def = checks_mod.digest(definition.get("checks") if definition is not None else catalog_lab.checks)
        else:
            normalized, problems = await fit_checks(body.checks, definition=definition, lab=catalog_lab,
                                                    site_slug=site.slug)
            if problems:
                raise checks_invalid(problems)
            checks_def = checks_mod.digest(normalized)
        updated = await store.set_checks(s["id"], checks=normalized, checks_def=checks_def)
        if updated is None:
            raise ApiError(409, "session_not_running", "Session is not running")
        await store.event(s["id"], s["slot_vmid"], "checks_replaced",
                          {"checks_def": checks_def, "source": "activity" if normalized is not None else "lab"})
        return {"checks_def": checks_def, "checks_source": "activity" if normalized is not None else "lab"}

    @app.get("/api/v1/sessions/{session_id}/checks")
    async def list_checks(session_id: str, site=Depends(site_of)):
        s = await own_session(session_id, site)
        return {"runs": [present_run(r, full=False) for r in await store.check_runs(s["id"])]}

    @app.get("/api/v1/sessions/{session_id}/checks/{run_id}")
    async def get_check(session_id: str, run_id: str, site=Depends(site_of)):
        s = await own_session(session_id, site)
        run = await store.check_run(s["id"], run_id)
        if run is None:
            raise ApiError(404, "check_not_found", "Unknown check run")
        return present_run(run)

    # ------------------------------------------------------------------ forecast (CONTRACTS 2.9a)
    @app.post("/api/v1/forecasts")
    async def forecasts(body: ForecastRequest, site=Depends(site_of)):
        """The teacher's forecast of each session: its last facts snapshot graded without scripts, never stored."""
        try:
            grading = checks_mod.normalize_grading(body.grading.model_dump(exclude_none=True) if body.grading else None)
        except ValueError as exc:
            raise ApiError(400, "invalid_request", str(exc)) from exc
        rows = {r["id"]: r for r in await store.forecasts(site.slug, set(body.session_ids))}
        out = []
        for sid in dict.fromkeys(body.session_ids):
            r = rows.get(sid)
            if r is None:
                out.append({"session_id": sid, "found": False, "forecast": None})
                continue
            forecast = None
            if r["forecast"] is not None:
                forecast = {"schema": "gns3lab.forecast/1", "facts_rev": r["forecast_rev"],
                            "assessed_at": iso_or_none(r["forecast_at"]),
                            **checks_mod.forecast(r["forecast"], grading, details=body.details)}
            out.append({"session_id": sid, "found": True, "forecast": forecast})
        return {"grading": grading, "forecasts": out}

    # ------------------------------------------------------------------ ISO of a guest directory (CONTRACTS 2.12)
    ISO_STATUS = {"RUNNING": "running", "SUCCEEDED": "succeeded"}

    def present_iso(op):
        body = {"schema": "gns3lab.iso/1", "operation_id": op.get("operation_id"),
                "status": ISO_STATUS.get(op.get("status"), "failed")}
        if body["status"] == "running":
            body["stage"] = op.get("stage")
            body["progress"] = op.get("progress", 0)
        result = op.get("result")
        if isinstance(result, dict):
            body["result"] = {k: result.get(k) for k in ("files", "bytes")}
            body["result"]["targets"] = [{k: t.get(k) for k in ("node_id", "status", "error") if t.get(k) is not None}
                                         for t in result.get("targets") or [] if isinstance(t, dict)]
        error = op.get("error")
        if body["status"] == "failed":
            code = error.get("code") if isinstance(error, dict) else None
            body["error"] = {"code": code or "ISO_FAILED",
                             "message": (error or {}).get("message") or "ISO image failed"}
        return body

    async def iso_session(session_id, site, node_id=None):
        s = await own_session(session_id, site)
        if s["status"] != "running" or stopping(s) or not s["topology"]:
            raise ApiError(409, "session_not_running", "Session is not running")
        iso = await services.orchestrator.iso_nodes(s)
        if node_id is not None:
            if node_id not in {n["node_id"] for n in s["topology"]["topology"]["nodes"]}:
                raise ApiError(404, "node_not_found", "Node does not belong to this session")
            if node_id not in iso["sources"]:
                raise ApiError(409, "iso_not_available", "The image of this node gives no ISO")
            if not [t for t in iso["targets"] if t != node_id]:
                raise ApiError(409, "iso_not_available", "No node of this lab takes an ISO")
        return s, iso

    @app.post("/api/v1/sessions/{session_id}/iso", status_code=202)
    async def make_iso(session_id: str, body: IsoRequest, site=Depends(site_of)):
        s, iso = await iso_session(session_id, site, body.node_id)
        await refuse_in_maintenance(started_only=True)
        orch = services.orchestrator
        epoch, generation = orch.epoch, max(1, 2 * s["slot_generation"])
        targets = [t for t in iso["targets"] if t != body.node_id]
        try:
            client = orch._slot(s)
            with command_scope(epoch, generation, lambda: orch.leader and orch.epoch == epoch):
                await orch._claim(s, epoch, generation)
                if "iso-mount" not in (await client.capabilities()).get("features", []):
                    raise ApiError(409, "iso_not_supported", "The slot of this session cannot make ISO images")
                reply = await client.iso(str(s["project_id"]), body.node_id, iso["sources"][body.node_id], targets,
                                         "iso-" + secrets.token_hex(16))
        except SlotError as exc:
            if exc.code == "OPERATION_IN_PROGRESS":
                raise ApiError(409, "iso_in_progress", "Другая операция слота ещё идёт, повторите позже") from exc
            raise ApiError(502, "slot_unavailable", "The slot did not accept the ISO request") from exc
        except (Failure, Fenced, AgentError, PveError) as exc:
            raise ApiError(503, "slot_unavailable", "The slot of this session cannot be commanded now") from exc
        await store.event(s["id"], s["slot_vmid"], "iso_requested",
                          {"node_id": body.node_id, "targets": targets, "operation_id": reply.get("operation_id"),
                           "user_id": body.requested_by_user_id})
        return JSONResponse(status_code=202, content=present_iso(reply))

    @app.get("/api/v1/sessions/{session_id}/iso/{operation_id}")
    async def get_iso(session_id: str, operation_id: str, site=Depends(site_of)):
        s, _ = await iso_session(session_id, site)
        if not UUID_RE.fullmatch(operation_id):  # it goes into the URL of the slot
            raise ApiError(404, "iso_not_found", "Unknown ISO operation")
        try:
            op = await services.orchestrator._slot(s).operation(operation_id)
        except SlotError as exc:
            if exc.status == 404:
                raise ApiError(404, "iso_not_found", "Unknown ISO operation") from exc
            raise ApiError(502, "slot_unavailable", "The slot did not answer") from exc
        except Failure as exc:
            raise ApiError(503, "slot_unavailable", "The slot of this session is not configured") from exc
        if op.get("action") != "iso" or op.get("project_id") != str(s["project_id"]):
            raise ApiError(404, "iso_not_found", "Unknown ISO operation")
        return present_iso(op)

    @app.post("/api/v1/sessions/{session_id}/console-tickets")
    async def console_ticket(session_id: str, body: TicketRequest, site=Depends(site_of)):
        s = await own_session(session_id, site)
        if s["status"] != "running" or stopping(s) or not s["topology"]:
            raise ApiError(409, "session_not_running", "Session is not running")
        node_ids = {n["node_id"] for n in s["topology"]["topology"]["nodes"]}
        if body.node_id not in node_ids:
            raise ApiError(404, "node_not_found", "Node does not belong to this session")
        await refuse_in_maintenance(started_only=True)  # The labs are being stopped (CONTRACTS 2.11)
        try:
            no_console = await services.orchestrator.consoleless(s)
        except (LabError, KeyError) as exc:  # Fail closed: not knowing is not a reason to hand out a console
            raise ApiError(503, "console_unavailable", "Cannot tell whether this node has a console") from exc
        if body.node_id in no_console:  # For everybody, a read-only observer too
            raise ApiError(403, "console_disabled", "The image of this node has no console for users")
        nodes, stale = await services.orchestrator.live_nodes(s)
        node = nodes.get(body.node_id, {})
        console = node.get("console_type")
        if not stale and node.get("status") != "started":
            # Saves the plugin a closed WebSocket and a session re-read (П5).
            raise ApiError(409, "node_not_running", "Node is not started")
        slot = settings.slots.get(s["slot_vmid"])
        if slot is None:
            raise ApiError(503, "slot_unavailable", "Slot is not configured")
        # Topology lookup may have raced a stop request.
        current = await own_session(session_id, site)
        if current["status"] != "running" or stopping(current):
            raise ApiError(409, "session_not_running", "Session is not running")
        who = f"{s['id']}:{'observer' if body.readonly else 'owner'}"
        try:
            ticket = await services.gateway.issue(slot=slot.address, project_id=str(s["project_id"]),
                                                  node_id=body.node_id, readonly=body.readonly, who=who,
                                                  console="vnc" if console == "vnc" else "telnet")
        except SlotError as exc:
            raise ApiError(502, "gateway_unavailable", "Console gateway did not issue a ticket") from exc
        await store.event(s["id"], s["slot_vmid"], "console_ticket",
                          {"node_id": body.node_id, "readonly": body.readonly,
                           "issued_for_user_id": body.issued_for_user_id})
        return ticket

    @app.post("/api/v1/sessions/{session_id}/activity-tickets")
    async def activity_ticket(session_id: str, body: ActivityTicketRequest, site=Depends(site_of)):
        """Which consoles the owner has open and where they type, for an observer (CONTRACTS 6.3). Read only."""
        s = await own_session(session_id, site)
        if s["status"] != "running" or stopping(s) or not s["topology"]:
            raise ApiError(409, "session_not_running", "Session is not running")
        slot = settings.slots.get(s["slot_vmid"])
        if slot is None:
            raise ApiError(503, "slot_unavailable", "Slot is not configured")
        try:
            ticket = await services.gateway.issue_activity(slot=slot.address, project_id=str(s["project_id"]),
                                                           who=f"{s['id']}:observer")
        except SlotError as exc:
            raise ApiError(502, "gateway_unavailable", "Console gateway did not issue a ticket") from exc
        await store.event(s["id"], s["slot_vmid"], "activity_ticket", {"issued_for_user_id": body.issued_for_user_id})
        return ticket

    if not hasattr(services, "derived"):
        services.derived = DerivedImages(services)
    register_routes(app, services, site_of, own_session, ApiError)
    return app
