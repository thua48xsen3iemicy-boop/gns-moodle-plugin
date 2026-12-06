"""Contract of plugin/docs/SPEC.md §3 (plugin -> manager)."""

import json

import httpx
from conftest import SITE_URL, make_env


def anon(env, **headers):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://manager",
                             headers=headers)


async def test_auth_required_with_error_shape(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        cases = [
            {},
            {"Authorization": "Bearer " + "s" * 40},  # No X-Moodle-Site
            {"Authorization": "Bearer wrong", "X-Moodle-Site": SITE_URL},
            {"Authorization": "Bearer " + "s" * 40, "X-Moodle-Site": "https://evil.example"},
            {"Authorization": "Bearer " + "o" * 40, "X-Moodle-Site": SITE_URL},  # Other site's secret
            {"Authorization": "Basic " + "s" * 40, "X-Moodle-Site": SITE_URL},
        ]
        for headers in cases:
            async with anon(env, **headers) as c:
                r = await c.get("/api/v1/labs")
                assert r.status_code == 401, headers
                assert set(r.json()) == {"error", "message"}
        async with anon(env, **{"Authorization": "Bearer " + "s" * 40, "X-Moodle-Site": SITE_URL + "/"}) as c:
            assert (await c.get("/api/v1/labs")).status_code == 200  # wwwroot with trailing slash


async def test_labs_and_topology(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        r = await env.client.get("/api/v1/labs")
        assert r.status_code == 200
        assert r.json() == [{"lab_ref": "cisco-3x2", "title": "Три Cisco в кольце и шесть Debian",
                             "description": "Пример лабы из slot/examples/cisco-3x2.json"}]
        r = await env.client.get("/api/v1/labs/cisco-3x2/topology")
        expected = json.loads((env.settings.labs_dir / "cisco-3x2" / "lab.gns3").read_text())
        assert r.json() == expected
        r = await env.client.get("/api/v1/labs/nope/topology")
        assert r.status_code == 404 and r.json()["error"] == "lab_not_found"
        r = await env.client.get("/api/v1/labs/..%2Fetc/topology")
        assert r.status_code == 404


async def test_session_lifecycle_contract(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        r = await env.client.get("/api/v1/sessions", params={"user_id": 42, "instance_id": 1})
        assert r.status_code == 404 and set(r.json()) == {"error", "message"}

        body = {"user_id": 42, "instance_id": 1, "lab_ref": "cisco-3x2", "course_id": 3}
        r = await env.client.post("/api/v1/sessions", json=body)
        assert r.status_code == 201
        s = r.json()
        assert s["session_id"].startswith("s-")
        assert s["status"] == "queued"
        assert s["status_message"] == "Ожидание свободного слота…"
        assert s["started_at"] is None and s["expires_at"] is None
        assert "topology" not in s and "nodes" not in s

        r = await env.client.post("/api/v1/sessions", json=body)
        assert r.status_code == 200 and r.json()["session_id"] == s["session_id"]  # Idempotent

        await env.run()
        r = await env.client.get(f"/api/v1/sessions/{s['session_id']}")
        running = r.json()
        assert running["status"] == "running"
        assert running["started_at"].endswith("Z") and running["expires_at"].endswith("Z")
        assert running["topology"]["name"] == "cisco-3x2-w1"  # The workspace's project, kept between sessions
        assert set(running["topology"]["topology"]) == {"nodes", "links", "drawings"}
        node_ids = {n["node_id"] for n in running["topology"]["topology"]["nodes"]}
        assert set(running["nodes"]) == node_ids
        assert all(v == {"status": "started", "console_type": "telnet"} for v in running["nodes"].values())

        r = await env.client.get("/api/v1/sessions", params={"user_id": 42, "instance_id": 1})
        assert r.json()["session_id"] == s["session_id"]

        r = await env.client.post(f"/api/v1/sessions/{s['session_id']}/stop")
        assert r.status_code == 200 and r.json()["status"] == "stopping"
        await env.run()
        r = await env.client.get(f"/api/v1/sessions/{s['session_id']}")
        assert r.json()["status"] == "stopped" and "topology" not in r.json()
        r = await env.client.post(f"/api/v1/sessions/{s['session_id']}/stop")
        assert r.json()["status"] == "stopped"

        # After a stop, POST creates a new session (201) for the same lab.
        r = await env.client.post("/api/v1/sessions", json=body)
        assert r.status_code == 201 and r.json()["session_id"] != s["session_id"]


async def test_sessions_are_isolated_by_site(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        r = await env.client.post("/api/v1/sessions", json={"user_id": 42, "instance_id": 1, "lab_ref": "cisco-3x2"})
        sid = r.json()["session_id"]
        async with anon(env, **{"Authorization": "Bearer " + "o" * 40,
                                "X-Moodle-Site": "https://other.example.edu"}) as other:
            assert (await other.get(f"/api/v1/sessions/{sid}")).status_code == 404
            assert (await other.post(f"/api/v1/sessions/{sid}/stop")).status_code == 404
            r = await other.get("/api/v1/sessions", params={"user_id": 42, "instance_id": 1})
            assert r.status_code == 404
            r = await other.post("/api/v1/sessions", json={"user_id": 42, "instance_id": 1, "lab_ref": "cisco-3x2"})
            assert r.status_code == 201 and r.json()["session_id"] != sid


async def test_validation_errors(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        for body in ({}, {"user_id": "x", "instance_id": 1, "lab_ref": "a"},
                     {"user_id": 0, "instance_id": 1, "lab_ref": "a"}):
            r = await env.client.post("/api/v1/sessions", json=body)
            assert r.status_code == 400 and r.json()["error"] == "invalid_request"
        r = await env.client.post("/api/v1/sessions", json={"user_id": 1, "instance_id": 1, "lab_ref": "missing"})
        assert r.status_code == 404 and r.json()["error"] == "lab_not_found"
        r = await env.client.get("/api/v1/sessions/s-unknown")
        assert r.status_code == 404 and r.json()["error"] == "session_not_found"


async def test_console_tickets(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        r = await env.client.post("/api/v1/sessions", json={"user_id": 42, "instance_id": 1, "lab_ref": "cisco-3x2"})
        sid = r.json()["session_id"]
        r = await env.client.post(f"/api/v1/sessions/{sid}/console-tickets",
                                  json={"node_id": "x", "readonly": False, "issued_for_user_id": 42})
        assert r.status_code == 409 and r.json()["error"] == "session_not_running"
        await env.run()
        s = (await env.client.get(f"/api/v1/sessions/{sid}")).json()
        node_id = next(iter(s["nodes"]))

        r = await env.client.post(f"/api/v1/sessions/{sid}/console-tickets",
                                  json={"node_id": "6b1f3c2e-4a7d-4e5b-9c10-000000000001", "readonly": False,
                                        "issued_for_user_id": 42})
        assert r.status_code == 404 and r.json()["error"] == "node_not_found"  # Reference node_id, not live
        assert env.gateway.requests == []

        r = await env.client.post(f"/api/v1/sessions/{sid}/console-tickets",
                                  json={"node_id": node_id, "readonly": True, "issued_for_user_id": 9})
        assert r.status_code == 200
        assert r.json() == {"ticket": "t-1", "gateway_url": "wss://gateway.example.edu", "expires_in": 30}
        pid = (await env.services.store.session(sid))["project_id"]
        assert env.gateway.requests == [{"slot": "10.0.0.1", "project_id": str(pid),
                                         "nodes": [node_id], "readonly": True, "who": f"{sid}:observer"}]


async def test_activity_tickets(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        r = await env.client.post("/api/v1/sessions", json={"user_id": 42, "instance_id": 1, "lab_ref": "cisco-3x2"})
        sid = r.json()["session_id"]
        r = await env.client.post(f"/api/v1/sessions/{sid}/activity-tickets", json={"issued_for_user_id": 9})
        assert r.status_code == 409 and r.json()["error"] == "session_not_running"
        await env.run()
        r = await env.client.post(f"/api/v1/sessions/{sid}/activity-tickets", json={"node_id": "x"})
        assert r.status_code == 400 and r.json()["error"] == "unsupported_field"  # No node: the whole lab
        assert env.gateway.requests == []
        r = await env.client.post(f"/api/v1/sessions/{sid}/activity-tickets", json={"issued_for_user_id": 9})
        assert r.status_code == 200
        assert r.json() == {"ticket": "t-1", "gateway_url": "wss://gateway.example.edu", "expires_in": 30}
        pid = (await env.services.store.session(sid))["project_id"]
        assert env.gateway.requests == [{"slot": "10.0.0.1", "project_id": str(pid), "activity": True,
                                         "who": f"{sid}:observer"}]
        r = await env.client.post("/api/v1/sessions/s-unknown/activity-tickets", json={})
        assert r.status_code == 404 and r.json()["error"] == "session_not_found"


async def test_health_endpoints(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        async with anon(env) as c:
            assert (await c.get("/healthz")).json()["status"] == "ok"
            r = await c.get("/readyz")
            # Orchestrator is not running in this test app: not ready, and says why.
            assert r.status_code == 503
            assert r.json()["checks"]["database"]["ok"] is True
            assert r.json()["checks"]["orchestrator"]["ok"] is False


async def test_one_live_lab_per_student(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        first = {"user_id": 42, "instance_id": 1, "lab_ref": "cisco-3x2"}
        r = await env.client.post("/api/v1/sessions", json=first)
        assert r.status_code == 201
        sid = r.json()["session_id"]
        # Another activity of the same student while the first lab is live: refused.
        r = await env.client.post("/api/v1/sessions", json={**first, "instance_id": 2})
        assert r.status_code == 409 and r.json()["error"] == "session_conflict"
        r = await env.client.get("/api/v1/sessions", params={"user_id": 42, "instance_id": 2})
        assert r.status_code == 404  # Lookups stay per activity
        # Another student is not affected.
        r = await env.client.post("/api/v1/sessions", json={**first, "user_id": 7, "instance_id": 2})
        assert r.status_code == 201
        # After the first lab stops, the other activity can start.
        await env.client.post(f"/api/v1/sessions/{sid}/stop")
        await env.run()
        r = await env.client.post("/api/v1/sessions", json={**first, "instance_id": 2})
        assert r.status_code == 201


async def test_concurrent_starts_in_two_activities_give_one_lab(tmp_path, dsn):
    import asyncio

    async with make_env(tmp_path, dsn) as env:
        bodies = [{"user_id": 42, "instance_id": i % 2 + 1, "lab_ref": "cisco-3x2"} for i in range(6)]
        results = await asyncio.gather(*(env.client.post("/api/v1/sessions", json=b) for b in bodies))
        codes = sorted(r.status_code for r in results)
        assert codes.count(201) == 1 and set(codes) <= {200, 201, 409}
        ids = {r.json()["session_id"] for r in results if r.status_code in (200, 201)}
        assert len(ids) == 1


# ---------------------------------------------------------------- plugin requests (PLUGIN_REQUESTS.md)

async def start(env, **extra):
    body = {"user_id": 42, "instance_id": 1, "lab_ref": "cisco-3x2", **extra}
    r = await env.client.post("/api/v1/sessions", json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()


async def test_info(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        r = await env.client.get("/api/v1/info")
        assert r.json() == {"schema": "gns3lab.info/1", "version": r.json()["version"],
                            "session_schemas": ["gns3lab.session/1"], "options": ["max_duration"],
                            "features": ["consoles", "observer", "resume", "facts", "checks", "check-scripts", "check-script-needs", "forecast", "activity-checks", "purge", "maintenance", "iso", "live-sessions", "console-activity", "slot-history", "student-directories", "slot-history-users"]}
        async with anon(env) as c:
            assert (await c.get("/api/v1/info")).status_code == 401


async def test_unknown_fields_are_refused(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        base = {"user_id": 42, "instance_id": 1, "lab_ref": "cisco-3x2"}
        for body in ({**base, "maxduration": 5}, {**base, "options": {"future_option": True}},
                     {**base, "client": {"browser": "x"}}):
            r = await env.client.post("/api/v1/sessions", json=body)
            assert r.status_code == 400 and r.json()["error"] == "unsupported_field", body
        s = await start(env, client={"plugin_version": "2026101700", "moodle_release": "5.1"})
        r = await env.client.post(f"/api/v1/sessions/{s['session_id']}/stop", json={"by": 1})
        assert r.status_code == 400 and r.json()["error"] == "unsupported_field"


async def test_max_duration_option(tmp_path, dsn):
    async with make_env(tmp_path, dsn, max_duration_limit=120) as env:
        for requested, expected in ((90, 90), (0, 180), (600, 120)):
            s = await start(env, options={"max_duration": requested})
            assert (await env.services.store.session(s["session_id"]))["max_duration"] == expected
            await env.client.post(f"/api/v1/sessions/{s['session_id']}/stop")
            await env.run()


async def test_session_fields_stage_progress_features(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        s = await start(env)
        assert s["schema"] == "gns3lab.session/1" and s["lab_ref"] == "cisco-3x2"
        assert s["stage"] == "wait_slot" and s["error"] is None and s["features"] == []
        assert "progress" not in s and "slot_vmid" not in s  # No slot yet
        env.slots[201].op_polls = 10**6
        await env.run(6)
        s = (await env.client.get(f"/api/v1/sessions/{s['session_id']}")).json()
        assert s["stage"] == "lab_wait" and s["progress"] == 50 and s["slot_vmid"] == 201
        for op in env.slots[201].ops.values():
            op["remaining"] = 0
        await env.run()
        s = (await env.client.get(f"/api/v1/sessions/{s['session_id']}")).json()
        assert s["status"] == "running" and s["stage"] == "ready" and "progress" not in s
        assert s["features"] == ["consoles"] and "nodes_stale" not in s and s["slot_vmid"] == 201
        listed = (await env.client.get("/api/v1/sessions", params={"instance_id": 1})).json()
        assert listed[0]["slot_vmid"] == 201  # The observer list names the slot too
        ports = s["topology"]["topology"]["nodes"][0]["ports"]
        assert ports[0]["short_name"] == "e0"  # Port names kept for the console port links (П7)


async def test_stop_while_devices_boot_reads_as_stopping(tmp_path, dsn):
    """A stop during lab_wait waits for the step; every read must already say stopping, or the button comes back."""
    async with make_env(tmp_path, dsn) as env:
        s = await start(env)
        sid = s["session_id"]
        env.slots[201].op_polls = 10**6
        await env.run(6)
        assert (await env.client.get(f"/api/v1/sessions/{sid}")).json()["stage"] == "lab_wait"
        for _ in range(3):  # A student clicks stop, refreshes and clicks again
            r = await env.client.post(f"/api/v1/sessions/{sid}/stop")
            assert r.status_code == 200 and r.json()["status"] == "stopping"
            await env.run(2)
            got = (await env.client.get(f"/api/v1/sessions/{sid}")).json()
            assert got["status"] == "stopping" and got["stage"] == "stop_pending" and "progress" not in got
            assert got["features"] == [] and "topology" not in got
            listed = (await env.client.get("/api/v1/sessions", params={"instance_id": 1})).json()
            assert listed[0]["status"] == "stopping"
        assert (await env.services.store.session(sid))["status"] == "starting"  # The step is still running
        env.slots[201].op_polls = 0
        for op in env.slots[201].ops.values():
            op["remaining"] = 0
        await env.run()
        got = (await env.client.get(f"/api/v1/sessions/{sid}")).json()
        assert got["status"] == "stopped"


async def test_failed_session_error_codes(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        env.slots[201].fail_next = {"code": "RuntimeError", "message": "Missing QEMU image"}
        s = await start(env)
        await env.run()
        s = (await env.client.get(f"/api/v1/sessions/{s['session_id']}")).json()
        assert s["status"] == "failed"
        assert s["error"] == {"code": "SLOT_OPERATION_FAILED", "retryable": True}
        # The lab disappears from the catalog: not retryable.
        import shutil

        shutil.rmtree(env.settings.labs_dir / "cisco-3x2")
        async with env.services.pool.connection() as conn, conn.transaction():
            await conn.execute("INSERT INTO sessions (id, site, user_id, instance_id, lab_ref, workspace_id,"
                               " student_key, project_id, project_name, status, stage, max_duration)"
                               " SELECT 's-0000000000000001', site, 7, 1, lab_ref, workspace_id, 'main-7',"
                               " gen_random_uuid(), 'x', 'queued', 'wait_slot', 60 FROM sessions LIMIT 1")
        await env.run(2)
        async with anon(env, **{"Authorization": "Bearer " + "s" * 40, "X-Moodle-Site": SITE_URL}) as c:
            r = await c.get("/api/v1/sessions/s-0000000000000001")
        assert r.json()["error"] == {"code": "LAB_UNAVAILABLE", "retryable": False}


async def test_activity_session_list(tmp_path, dsn):
    async with make_env(tmp_path, dsn, vmids=(201, 202, 203)) as env:
        a = await start(env)
        await env.run()
        await env.client.post(f"/api/v1/sessions/{a['session_id']}/stop")
        await env.run()
        b = await start(env)  # Student 42 again: the live one wins over the stopped one
        c = await start(env, user_id=7)
        await start(env, user_id=8, instance_id=2)  # Another activity: not listed
        r = await env.client.get("/api/v1/sessions", params={"instance_id": 1})
        rows = sorted(r.json(), key=lambda x: x["user_id"])
        assert [(x["user_id"], x["session_id"]) for x in rows] == [(7, c["session_id"]), (42, b["session_id"])]
        assert all("topology" not in x and "nodes" not in x for x in rows)
        assert (await env.client.get("/api/v1/sessions", params={"instance_id": 99})).json() == []
        async with anon(env, **{"Authorization": "Bearer " + "o" * 40,
                                "X-Moodle-Site": "https://other.example.edu"}) as other:
            assert (await other.get("/api/v1/sessions", params={"instance_id": 1})).json() == []


async def test_conflict_details(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        await start(env, course_id=3)
        r = await env.client.post("/api/v1/sessions",
                                  json={"user_id": 42, "instance_id": 2, "lab_ref": "cisco-3x2"})
        assert r.status_code == 409
        assert r.json()["conflict"] == {"instance_id": 1, "course_id": 3, "lab_ref": "cisco-3x2",
                                        "lab_def": None, "status": "queued"}


async def test_ticket_to_stopped_node_and_stale_nodes(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        s = await start(env)
        await env.run()
        s = (await env.client.get(f"/api/v1/sessions/{s['session_id']}")).json()
        by_name = {n["name"]: n["node_id"] for n in s["topology"]["topology"]["nodes"]}
        env.slots[201].stopped_nodes = {"SW1"}
        env.orch._live_cache.clear()
        r = await env.client.post(f"/api/v1/sessions/{s['session_id']}/console-tickets",
                                  json={"node_id": by_name["SW1"], "readonly": False})
        assert r.status_code == 409 and r.json()["error"] == "node_not_running"
        r = await env.client.post(f"/api/v1/sessions/{s['session_id']}/console-tickets",
                                  json={"node_id": by_name["SW2"], "readonly": False})
        assert r.status_code == 200
        # Slot unreachable: the snapshot is marked stale and tickets are not refused on it.
        env.slots[201].reachable = False
        env.orch._live_cache.clear()
        s2 = (await env.client.get(f"/api/v1/sessions/{s['session_id']}")).json()
        assert s2["nodes_stale"] is True
        r = await env.client.post(f"/api/v1/sessions/{s['session_id']}/console-tickets",
                                  json={"node_id": by_name["SW1"], "readonly": False})
        assert r.status_code == 200


async def test_page_reads_do_not_wait_for_a_hung_slot(tmp_path, dsn):
    from lab_manager.orchestrator import LIVE_TIMEOUT
    async with make_env(tmp_path, dsn) as env:
        s = await start(env)
        await env.run()
        sid = s["session_id"]
        env.orch._live_cache.clear()
        await env.client.get(f"/api/v1/sessions/{sid}")
        reads = [t for p, t in env.slots[201].timeouts if p.endswith("/topology")]
        assert reads[-1] == LIVE_TIMEOUT  # Shorter than the plugin's wait for the manager (SLOT_TIMEOUT, 10 s)
        # A slot that did not answer is not asked again by every poll: the stale snapshot answers for a while.
        env.slots[201].reachable = False
        env.orch._live_cache.clear()
        for _ in range(3):
            assert (await env.client.get(f"/api/v1/sessions/{sid}")).json()["nodes_stale"] is True
        asked = [p for _, p, _ in env.slots[201].requests if p.endswith("/topology")]
        assert len(asked) == len(reads) + 1
        # A decision about a stopping lab asks the slot at once, with the whole SLOT_TIMEOUT.
        env.slots[201].reachable = True
        nodes, stale = await env.orch.live_nodes(await env.services.store.session(sid), fresh=True)
        assert not stale and env.slots[201].timeouts[-1][1] == env.settings.slot_timeout


async def test_finished_session_leaves_no_cached_nodes(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        s = await start(env)
        await env.run()
        sid = s["session_id"]
        await env.client.get(f"/api/v1/sessions/{sid}")
        assert sid in env.orch._live_cache
        await env.client.post(f"/api/v1/sessions/{sid}/stop")
        await env.run()
        assert (await env.client.get(f"/api/v1/sessions/{sid}")).json()["status"] == "stopped"
        assert sid not in env.orch._live_cache


async def test_stop_by_teacher(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        s = await start(env)
        await env.run()
        r = await env.client.post(f"/api/v1/sessions/{s['session_id']}/stop", json={"requested_by_user_id": 17})
        assert r.json()["status"] == "stopping"
        await env.run()
        s = (await env.client.get(f"/api/v1/sessions/{s['session_id']}")).json()
        assert s["status"] == "stopped" and s["status_message"] == "Лаба остановлена преподавателем"
        assert "slot_vmid" not in s  # The slot went back to the pool
        async with env.services.pool.connection() as conn:
            cur = await conn.execute("SELECT detail FROM events WHERE kind = 'stop_requested_by'")
            assert (await cur.fetchone())["detail"] == {"user_id": 17}


async def test_live_sessions_of_the_site(tmp_path, dsn):
    async with make_env(tmp_path, dsn, vmids=(201, 202, 203)) as env:
        assert "live-sessions" in (await env.client.get("/api/v1/info")).json()["features"]
        a = await start(env, course_id=3)
        await env.run()
        b = await start(env, user_id=7, instance_id=2)
        await env.run()
        done = await start(env, user_id=8, instance_id=3)
        await env.run()
        await env.client.post(f"/api/v1/sessions/{done['session_id']}/stop")
        await env.run()
        body = (await env.client.get("/api/v1/live-sessions")).json()
        assert body["schema"] == "gns3lab.live_sessions/1"
        assert body["slots"] == {"total": 3, "free": 1, "unavailable": 0}
        rows = body["sessions"]
        assert [(x["session_id"], x["user_id"], x["instance_id"]) for x in rows] == [
            (a["session_id"], 42, 1), (b["session_id"], 7, 2)]
        assert rows[0]["course_id"] == 3 and rows[0]["library_lab_id"] is None and rows[0]["created_at"]
        assert rows[0]["slot_vmid"] < rows[1]["slot_vmid"]
        assert all("topology" not in x and "nodes" not in x for x in rows)
        async with anon(env, **{"Authorization": "Bearer " + "o" * 40,
                                "X-Moodle-Site": "https://other.example.edu"}) as other:
            assert (await other.get("/api/v1/live-sessions")).json()["sessions"] == []


async def test_slot_history_keeps_original_ip_and_stopped_slot(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        body = {"user_id": 42, "instance_id": 1, "lab_ref": "cisco-3x2"}
        invalid = await env.client.post("/api/v1/sessions", json={**body, "launch_ip": "fe80::1%eth0"})
        assert invalid.status_code == 400
        initial = await start(env, launch_ip="2001:0db8::42")
        assert (await env.client.get("/api/v1/slot-history")).json() == {"total": 0, "sessions": []}
        repeated = await start(env, launch_ip="192.0.2.10")
        assert repeated["session_id"] == initial["session_id"]
        await env.run()
        sid = initial["session_id"]
        running = (await env.client.get(f"/api/v1/sessions/{sid}")).json()
        assert "launch_ip" not in running
        assert "launch_ip" not in (await env.client.get("/api/v1/live-sessions")).json()["sessions"][0]
        await env.client.post(f"/api/v1/sessions/{sid}/stop")
        await env.run()
        legacy = await start(env, user_id=43)
        await env.run()

        response = await env.client.get("/api/v1/slot-history", params={"limit": 1})
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 2
        assert response.json()["sessions"][0]["session_id"] == legacy["session_id"]
        assert response.json()["sessions"][0]["launch_ip"] is None
        response = await env.client.get("/api/v1/slot-history", params={"limit": 1, "offset": 1})
        row, = response.json()["sessions"]
        assert row["session_id"] == sid and row["user_id"] == 42
        assert row["status"] == "stopped" and row["slot_vmid"] == running["slot_vmid"]
        assert row["started_at"] == running["started_at"] and row["launch_ip"] == "2001:db8::42"

        path = "/api/v1/slot-history?limit=1"
        filtered = await env.client.post(path, json={"user_ids": [42]})
        assert filtered.json() == {"total": 1, "sessions": [row]}
        no_users = await env.client.post(path, json={"user_ids": []})
        assert no_users.json() == {"total": 0, "sessions": []}
        invalid = await env.client.post(path, json={"user_ids": ["42"]})
        assert invalid.status_code == 400
        async with anon(env, **{"Authorization": "Bearer " + "o" * 40,
                                "X-Moodle-Site": "https://other.example.edu"}) as other:
            assert (await other.get("/api/v1/slot-history")).json() == {"total": 0, "sessions": []}
            assert (await other.post(path, json={"user_ids": [42]})).json() == {"total": 0, "sessions": []}


async def test_student_directories_from_shared_storage_not_session_records(tmp_path, dsn):
    async with make_env(tmp_path, dsn) as env:
        env.agent.students.update({"main-42", "main-2-8", "other-7", "a-1234"})
        env.agent.student_directory_nodes = {"pve2"}
        response = await env.client.get("/api/v1/student-directories", params={"site": "other"})
        assert response.status_code == 200, response.text
        assert response.json() == {"directories": [{"student_key": "main-42", "user_id": 42, "logical_bytes": None}]}
        assert ("pve1", "GET", "/student-directories/main", None) not in env.agent.requests
        assert ("pve2", "GET", "/student-directories/main", None) in env.agent.requests
        async with anon(env, **{"Authorization": "Bearer " + "o" * 40,
                                "X-Moodle-Site": "https://other.example.edu"}) as other:
            assert (await other.get("/api/v1/student-directories")).json() == {
                "directories": [{"student_key": "other-7", "user_id": 7, "logical_bytes": None}]}
        async with anon(env) as client:
            assert (await client.get("/api/v1/student-directories")).status_code == 401

        env.agent.student_directory_nodes.add("pve3")
        env.agent.student_size_nodes.add("pve3")
        env.agent.student_directory_sizes["main-42"] = 0
        response = await env.client.get("/api/v1/student-directories")
        assert response.json() == {"directories": [{"student_key": "main-42", "user_id": 42, "logical_bytes": 0}]}

        env.agent.student_directory_nodes.clear()
        response = await env.client.get("/api/v1/student-directories")
        assert response.status_code == 503 and response.json()["error"] == "student_directories_unavailable"
