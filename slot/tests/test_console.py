"""Console WebSocket as used by the console gateway: console-only token, clean output."""

import asyncio
import json
import socket
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import anyio
import pytest
from api import console
from starlette.websockets import WebSocketDisconnect


@pytest.fixture
def telnet_port():
    server = socket.create_server(("127.0.0.1", 0))
    received = []

    def serve():
        conn, _ = server.accept()
        with conn:
            # WILL ECHO + DO NAWS, then a prompt containing an escaped 0xFF data byte.
            conn.sendall(b"\xff\xfb\x01\xff\xfd\x1f\r\nR1> \xff\xff")
            data = b""
            while not data.endswith(b"en\r"):
                chunk = conn.recv(1024)
                if not chunk:
                    break
                data += chunk
            received.append(data)
            conn.sendall(b"echo:en\r")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield server.getsockname()[1], received
    server.close()
    thread.join(timeout=2)


def add_node(nodes, projects, port):
    pid, nid = str(uuid4()), str(uuid4())
    projects[pid] = {"project_id": pid, "name": "console", "status": "opened"}
    nodes[pid] = [
        {
            "node_id": nid,
            "name": "R1",
            "node_type": "iou",
            "status": "started",
            "console": port,
            "console_type": "telnet",
        }
    ]
    return pid, nid


@pytest.mark.parametrize("cancel_scope", [False, True], ids=["asyncio", "anyio"])
def test_cancelled_telnet_releases_connection_and_history(monkeypatch, cancel_scope):
    monkeypatch.setenv("SLOT_API_TOKEN", "test-token")

    async def scenario():
        eof = asyncio.Event()
        scope = anyio.CancelScope()

        async def serve(reader, writer):
            await reader.read()
            writer.close()
            eof.set()

        async def receive():
            # Cancel only after both forwarding tasks have started.
            if cancel_scope:
                scope.cancel()
            else:
                task.cancel()
            await asyncio.Future()

        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            pid, nid = uuid4(), uuid4()
            node = {"status": "started", "console_type": "telnet", "console": server.sockets[0].getsockname()[1]}
            client = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(status_code=200, json=lambda: node)))
            ws = SimpleNamespace(
                headers={"sec-websocket-protocol": "lab-slot, bearer.test-token"},
                query_params={}, app=SimpleNamespace(state=SimpleNamespace(gns3_http=client)),
                accept=AsyncMock(), receive=receive, close=AsyncMock(),
            )

            if cancel_scope:
                with scope:
                    await console.console_ws(ws, pid, nid)
                assert scope.cancelled_caught
            else:
                task = asyncio.create_task(console.console_ws(ws, pid, nid))
                with pytest.raises(asyncio.CancelledError):
                    await task
            assert not console.console_history(ws.app).nodes[str(nid)].writers
            ws.close.assert_awaited_once()
            assert not any("console_ws.<locals>" in t.get_coro().__qualname__ for t in asyncio.all_tasks())
            await asyncio.wait_for(eof.wait(), 3)

    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_console_token_opens_console_only(mock_server, monkeypatch, telnet_port):
    monkeypatch.setenv("SLOT_CONSOLE_TOKEN", "console-token")
    client, projects, nodes = mock_server
    port, received = telnet_port
    pid, nid = add_node(nodes, projects, port)

    with client.websocket_connect(
        f"/v1/console/{pid}/{nid}", subprotocols=["lab-slot", "bearer.console-token"]
    ) as ws:
        assert ws.accepted_subprotocol == "lab-slot"
        out = b""
        while not out.endswith(b"\xff"):
            out += ws.receive_bytes()
        # Telnet negotiation is stripped, the data byte 0xFF survives unescaped.
        assert out == b"\r\nR1> \xff"
        ws.send_text("en\r")
        out = b""
        while not out.endswith(b"en\r"):
            out += ws.receive_bytes()
        assert out == b"echo:en\r"
    # Slot refuses the options (DONT ECHO, WONT NAWS) before forwarding keyboard input.
    assert received == [b"\xff\xfe\x01\xff\xfc\x1fen\r"]

    # The console token never authorizes the REST API (QGA, lifecycle).
    headers = {"Authorization": "Bearer console-token"}
    assert client.get("/v1/labs", headers=headers).status_code == 401
    assert (
        client.post(
            f"/v1/labs/{pid}/nodes/{nid}/qga/exec", headers=headers, json={"command": "id"}
        ).status_code
        == 401
    )


def test_console_rejects_wrong_token_and_stopped_node(mock_server, monkeypatch):
    monkeypatch.setenv("SLOT_CONSOLE_TOKEN", "console-token")
    client, projects, nodes = mock_server
    pid, nid = add_node(nodes, projects, 1)
    for protocols in (["lab-slot", "bearer.wrong"], ["bearer.console-token"]):
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(f"/v1/console/{pid}/{nid}", subprotocols=protocols):
                pass
        assert exc.value.code == 1008
    nodes[pid][0]["status"] = "stopped"
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(
            f"/v1/console/{pid}/{nid}", subprotocols=["lab-slot", "bearer.console-token"]
        ):
            pass
    assert exc.value.code == 1008


def test_console_token_unset_keeps_api_token_only(mock_server, monkeypatch):
    monkeypatch.delenv("SLOT_CONSOLE_TOKEN", raising=False)
    from api.auth import websocket_token_ok

    assert websocket_token_ok("lab-slot, bearer.test-token")
    assert not websocket_token_ok("lab-slot, bearer.")
    assert not websocket_token_ok("lab-slot, bearer.console-token")


def test_history_keeps_the_output_once_and_trims_at_a_line(monkeypatch):
    from api.console import ConsoleHistory

    monkeypatch.setenv("SLOT_CONSOLE_HISTORY", "16")
    history, first, second = ConsoleHistory(), object(), object()
    assert history.opened("p1", "n1", first) == b""
    history.record("n1", first, b"line1\r\n")
    assert history.opened("p1", "n1", second) == b"line1\r\n"
    # GNS3 sends the output to every connection: only the oldest console records it.
    history.record("n1", second, b"twice\r\n")
    history.record("n1", first, b"line2\r\nline3\r\n")
    # Over the limit the history starts at the next line, not in the middle of one.
    assert bytes(history.nodes["n1"].data) == b"line2\r\nline3\r\n"
    history.closed("n1", first)
    history.record("n1", second, b"x\n")
    history.record("n1", second, b"y\n")
    assert bytes(history.nodes["n1"].data) == b"line3\r\nx\ny\n"
    history.closed("n1", second)
    # The history outlives the consoles and goes with another lab.
    assert history.opened("p1", "n1", first) == b"line3\r\nx\ny\n"
    assert history.opened("p2", "n2", second) == b""
    assert "n1" not in history.nodes


def test_the_replay_asks_the_terminal_nothing():
    from api.console import ConsoleHistory

    history, first = ConsoleHistory(), object()
    history.opened("p1", "n1", first)
    # systemd 257 measuring a serial console (cursor far away, "where is it?", back), then a plain "where is the cursor?"
    measure = b"\x1b7\x1b[32766;32766H\x1b[6n\x1b8"
    history.record("n1", first, b"Debian GNU/Linux 13 debian13 ttyS0\r\n\r\n" + measure + b"\x1b[6n"
                   b"\x1b[c\x1b[>c\x1b[?6n\x1b[5n\x1b[18t\x1b[?2004$p\x1bP$qm\x1b\\\x1b]11;?\x07\x1b]10;?\x1b\\"
                   b"debian13 login: \x1b[1;32mok\x1b[0m\x1b[2J\x1b[H")
    replay = history.opened("p1", "n1", object())
    assert replay == (b"Debian GNU/Linux 13 debian13 ttyS0\r\n\r\n\x1b7\x1b[32766;32766H\x1b8"
                      b"debian13 login: \x1b[1;32mok\x1b[0m\x1b[2J\x1b[H")
    # What is kept is the output as it came: the next consoles get the same, the recording is untouched
    assert b"\x1b[6n" in history.nodes["n1"].data


def test_legacy_history_drops_eight_bit_queries_and_incomplete_controls():
    from api.console import ConsoleHistory

    history, first = ConsoleHistory(), object()
    history.opened("p", "n", first)
    data = b"start\xc2\x90$qm\xc2\x9c\x1bP$qinvalid\xc2\x9c\x1b[?1004h prompt\x1b[6"
    history.record("n", first, data)
    assert history.opened("p", "n", object()) == b"start prompt"
    assert history.opened("p", "n", object(), filtered=False) == data


def test_only_fresh_live_queries_get_replies_from_one_console(monkeypatch):
    from api import console

    clock = [5.0]
    monkeypatch.setattr(console, "monotonic", lambda: clock[0])
    history, first, second = console.ConsoleHistory(), object(), object()
    reply = b"\x1b[8;24R"
    settings = b"\x1bP1$r0m\x1b\\"
    history.opened("p", "n", first)
    history.opened("p", "n", second)
    assert not history.accept_reply("n", first, reply)
    history.record("n", first, b"\x1b[6")
    assert not history.accept_reply("n", first, reply)
    history.record("n", second, b"\x1b[6n")
    assert not history.accept_reply("n", first, reply)
    history.record("n", first, b"n\x1b[6n\xc2\x90$qm\xc2\x9c")
    assert history.accept_reply("n", first, reply)
    assert not history.accept_reply("n", second, reply)
    assert history.accept_reply("n", first, reply)
    assert not history.accept_reply("n", first, reply)
    assert not history.accept_reply("n", first, b"text")
    assert history.accept_reply("n", first, settings)
    history.record("n", first, b"\x1b[6n")
    clock[0] += console.REPLY_TIMEOUT
    assert not history.accept_reply("n", first, reply)
    history.record("n", first, b"\x1b[6n")
    history.closed("n", first)
    history.closed("n", second)
    history.opened("p", "n", second, filtered=False)
    assert not history.accept_reply("n", second, reply)


def test_history_off(monkeypatch):
    from api.console import ConsoleHistory

    monkeypatch.setenv("SLOT_CONSOLE_HISTORY", "0")
    history, console = ConsoleHistory(), object()
    history.opened("p1", "n1", console)
    history.record("n1", console, b"text\n")
    assert history.opened("p1", "n1", object()) == b""


@pytest.fixture
def chatty_port():
    """A telnet console: the first connection gets the boot log, every connection gets its input echoed."""
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(5)
    conns = []

    def serve():
        greeting = b"boot log\r\nR1> "
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            conns.append(conn)
            conn.sendall(greeting)
            greeting = b""  # GNS3 does not repeat old output to a new connection
            threading.Thread(target=echo, args=(conn,), daemon=True).start()

    def echo(conn):
        try:
            while data := conn.recv(1024):
                conn.sendall(data)
        except OSError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield server.getsockname()[1]
    server.close()
    for c in conns:
        c.close()
    thread.join(timeout=2)


def test_a_new_console_gets_the_history_only_when_it_asks(mock_server, monkeypatch, chatty_port):
    monkeypatch.setenv("SLOT_CONSOLE_TOKEN", "console-token")
    client, projects, nodes = mock_server
    pid, nid = add_node(nodes, projects, chatty_port)
    protocols = ["lab-slot.2", "lab-slot", "bearer.console-token"]

    with client.websocket_connect(f"/v1/console/{pid}/{nid}", subprotocols=protocols) as ws:
        out = b""
        while not out.endswith(b"R1> "):
            out += ws.receive_bytes()
        assert out == b"boot log\r\nR1> "
        with client.websocket_connect(f"/v1/console/{pid}/{nid}?history=1", subprotocols=protocols) as observer:
            assert observer.receive_bytes() == b"boot log\r\nR1> "
    # Without ?history=1 nothing old is sent: the first output is the echo of the input.
    with client.websocket_connect(f"/v1/console/{pid}/{nid}", subprotocols=protocols) as ws:
        ws.send_bytes(b"x")
        assert ws.receive_bytes() == b"x"
    # The history outlives the consoles and has the echo too.
    with client.websocket_connect(f"/v1/console/{pid}/{nid}?history=1", subprotocols=protocols) as ws:
        assert ws.receive_bytes() == b"boot log\r\nR1> x"
    assert client.app.state.console_history.nodes[nid].writers == []


def test_tagged_history_and_live_replies_on_the_console_socket(mock_server, monkeypatch, chatty_port):
    monkeypatch.setenv("SLOT_CONSOLE_TOKEN", "console-token")
    client, projects, nodes = mock_server
    pid, nid = add_node(nodes, projects, chatty_port)
    url = f"/v1/console/{pid}/{nid}?terminal=2&history=1"
    protocols = ["lab-slot.2", "lab-slot", "bearer.console-token"]
    request, reply = b"\x1b[6n", "\x1b[1;2R"
    with client.websocket_connect(url, subprotocols=protocols) as ws:
        assert ws.receive_text() == "terminal-2"
        assert ws.receive_bytes() == b"boot log\r\nR1> "
        ws.send_bytes(request)  # The fake serial backend echoes it, supplying a live query.
        assert ws.receive_bytes() == request
        ws.send_text(json.dumps({"reply": reply}))
        assert ws.receive_bytes() == reply.encode()
        ws.send_text(json.dumps({"reply": reply}))
        ws.send_bytes(b"ordinary typing")
        assert ws.receive_bytes() == b"ordinary typing"
    with client.websocket_connect(url, subprotocols=protocols) as ws:
        assert ws.receive_text() == "terminal-2"
        assert ws.receive_text() == "history"
        assert request in ws.receive_bytes()
        ws.send_text(json.dumps({"reply": reply}))
        ws.send_bytes(b"x")
        assert ws.receive_bytes() == b"x"
