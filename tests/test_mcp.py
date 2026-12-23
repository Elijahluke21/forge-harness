"""Plug-in tools: MCP servers over stdio and HTTP, wired into sessions and approval modes."""

import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import FakeClient, call, text, tool_results
from harness import mcp
from harness.app import build_forge
from harness.config import ForgeConfig
from harness.modes import ApprovalPolicy
from harness.server import create_app
from harness.service import SessionManager

FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


def _spec(**kw):
    return {"name": "fake", "command": [sys.executable, FAKE], **kw}


def _cfg(tmp_path, **kw):
    base = dict(sessions_dir=str(tmp_path / "s"), memory_path=str(tmp_path / "m.json"),
                workspace=str(tmp_path / "ws"), projects_dir=str(tmp_path / "projects"),
                jobs_path=str(tmp_path / "jobs.json"), stream=False, scheduler_enabled=False)
    base.update(kw)
    (tmp_path / "ws").mkdir(exist_ok=True)
    return ForgeConfig(**base)


# -- config -----------------------------------------------------------------

@pytest.mark.parametrize("raw, words", [
    ([{"name": "a b", "command": "x"}], "may use letters"),
    ([{"name": "a"}], "either command or url"),
    ([{"name": "a", "command": "x", "url": "https://h"}], "either command or url"),
    ([{"name": "a", "url": "ftp://h"}], "http"),
    ([{"name": "a", "command": "x", "env": {"K": "secret"}}], "environment variables"),
    ([{"name": "a", "url": "https://h", "headers": {"Authorization": "x"}}], "environment variables"),
    ([{"name": "a", "command": "x"}, {"name": "a", "command": "y"}], "twice"),
    ([{"name": "a", "command": "x", "env_from": {"K": "FORGE_TEST_UNSET_VAR"}}], "not set"),
])
def test_bad_server_entries_are_refused(raw, words, monkeypatch):
    monkeypatch.delenv("FORGE_TEST_UNSET_VAR", raising=False)
    with pytest.raises(mcp.MCPError, match=words):
        mcp.parse_specs(raw)


def test_keys_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("FORGE_TEST_TOKEN", "Bearer abc")
    (spec,) = mcp.parse_specs([{"name": "b", "url": "https://h/mcp",
                                "headers_from_env": {"Authorization": "FORGE_TEST_TOKEN"}}])
    assert spec.headers == {"Authorization": "Bearer abc"}


def test_a_bad_config_turns_plugins_off_instead_of_crashing():
    pm = mcp.PluginManager([{"name": "a"}])
    assert pm.servers == [] and "either command or url" in pm.info()["error"]


# -- stdio --------------------------------------------------------------------

async def test_stdio_server_lists_pages_of_tools_and_calls_them():
    pm = mcp.PluginManager([_spec()])
    await pm.start()
    try:
        (server,) = pm.servers
        assert server.status == "ready"
        assert server.info()["tools"] == ["mcp__fake__echo", "mcp__fake__add", "mcp__fake__fail", "mcp__fake__crash"]
        tools = {t.name: t for t in server.as_tools()}
        assert tools["mcp__fake__echo"].description.startswith("[fake plug-in] Say it back")
        assert await tools["mcp__fake__echo"].executor(text="hi") == "echo: hi"
        assert json.loads(await tools["mcp__fake__add"].executor(a=2, b=3)) == {"sum": 5}
        assert await tools["mcp__fake__fail"].executor() == "[error] nope"
        out = await tools["mcp__fake__crash"].executor()
        assert out.startswith("[error] fake:") and "stopped" in out
    finally:
        await pm.close()


async def test_tool_allowlist_and_a_server_that_wont_start():
    pm = mcp.PluginManager([_spec(tools=["echo"]),
                            {"name": "broken", "command": ["/no/such/program"]}])
    await pm.start()
    try:
        info = {s["name"]: s for s in pm.info()["servers"]}
        assert info["fake"]["tools"] == ["mcp__fake__echo"]
        assert info["broken"]["status"] == "failed" and "couldn't start" in info["broken"]["error"]
    finally:
        await pm.close()


# -- HTTP ---------------------------------------------------------------------

def _http_server(sse: bool):
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        seen.append((msg.get("method"), request.headers.get("mcp-session-id"), request.headers.get("authorization")))
        if "id" not in msg:
            return httpx.Response(202)
        if msg["method"] == "initialize":
            result = {"protocolVersion": mcp.PROTOCOL_VERSION, "capabilities": {}}
        elif msg["method"] == "tools/list":
            result = {"tools": [{"name": "month", "description": "This month", "inputSchema": {"type": "object"}}]}
        else:
            result = {"content": [{"type": "text", "text": "month: " + json.dumps(msg["params"]["arguments"])}]}
        body = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        headers = {"mcp-session-id": "sess-1"}
        if sse:
            note = {"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}
            return httpx.Response(200, headers={**headers, "content-type": "text/event-stream"},
                                  text=f"event: message\ndata: {json.dumps(note)}\n\ndata: {json.dumps(body)}\n\n")
        return httpx.Response(200, headers=headers, json=body)

    return handle, seen


@pytest.mark.parametrize("sse", [False, True])
async def test_http_server_json_and_event_stream(sse, monkeypatch):
    monkeypatch.setenv("FORGE_TEST_TOKEN", "Bearer t")
    handle, seen = _http_server(sse)
    (spec,) = mcp.parse_specs([{"name": "budget", "url": "https://nas/mcp",
                                "headers_from_env": {"Authorization": "FORGE_TEST_TOKEN"}}])
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    server = mcp.MCPServer(spec, transport=mcp.HttpTransport(spec, client=client))
    await server.start()
    assert server.status == "ready"
    (tool,) = server.as_tools()
    assert tool.name == "mcp__budget__month"
    assert await tool.executor(file="Household") == 'month: {"file": "Household"}'
    assert seen[0] == ("initialize", None, "Bearer t")
    assert all(sid == "sess-1" for _, sid, _ in seen[1:])
    await client.aclose()


async def test_http_auth_failure_is_reported():
    spec = mcp.ServerSpec(name="b", url="https://nas/mcp")
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    server = mcp.MCPServer(spec, transport=mcp.HttpTransport(spec, client=client))
    await server.start()
    assert server.status == "failed" and "token" in server.error
    await client.aclose()


# -- approval modes and wiring ----------------------------------------------

def test_policy_treats_plugin_tools_like_forge_tools():
    p = ApprovalPolicy(mode="read", extra_read_only=frozenset({"mcp__b__month"}),
                       always_ask=frozenset({"mcp__b__import"}))
    assert p.decide("mcp__b__month", {}).action == "allow"
    assert p.decide("mcp__b__other", {}).action == "deny"
    full = ApprovalPolicy(mode="full", always_ask=frozenset({"mcp__b__import"}))
    assert full.decide("mcp__b__other", {}).action == "allow"
    d = full.decide("mcp__b__import", {})
    assert d.action == "ask" and "plug-in" in d.reason


async def test_build_forge_gives_plugin_tools_to_workers_only_when_asked(tmp_path):
    cfg = _cfg(tmp_path)
    pm = mcp.PluginManager([_spec(name="orch"), _spec(name="shared", workers=True, read_only=["echo"])])
    await pm.start()
    try:
        forge = build_forge(cfg, client=FakeClient(lambda m, s, t: text("ok")), plugins=pm)
        orch = forge.orchestrator.registry.names()
        workers = forge.worker_registry.names()
        assert "mcp__orch__echo" in orch and "mcp__shared__echo" in orch
        assert "mcp__orch__echo" not in workers and "mcp__shared__echo" in workers
        assert "mcp__shared__echo" in forge.policy.extra_read_only
    finally:
        await pm.close()


def _use_echo(m, s, t):
    done = tool_results(m)
    if not done:
        return call("mcp__fake__echo", text="from jarvis")
    return text("got " + done[-1])


async def test_a_session_uses_a_plugin_tool(tmp_path):
    cfg = _cfg(tmp_path, mcp_servers=[_spec()])
    mgr = SessionManager(cfg, client=FakeClient(_use_echo))
    await mgr.start()
    try:
        sid = mgr.create()["id"]
        await mgr.send(sid, "say something")
        await mgr.wait_idle(sid)
        answers = [e.data["text"] for e in mgr.store.read(sid) if e.kind == "assistant_message"]
        assert answers == ["got echo: from jarvis"]
    finally:
        await mgr.shutdown()


def test_server_lists_plugins(tmp_path):
    cfg = _cfg(tmp_path, mcp_servers=[_spec(), {"name": "gone", "command": ["/no/such/program"]}])
    mgr = SessionManager(cfg, client=FakeClient(lambda m, s, t: text("ok")))
    with TestClient(create_app(mgr, token="t")) as c:
        r = c.get("/api/plugins", headers={"Authorization": "Bearer t"})
        servers = {s["name"]: s for s in r.json()["servers"]}
        assert servers["fake"]["status"] == "ready" and "mcp__fake__add" in servers["fake"]["tools"]
        assert servers["gone"]["status"] == "failed"
        assert c.get("/api/plugins").status_code == 401
