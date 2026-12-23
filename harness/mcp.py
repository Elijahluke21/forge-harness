"""
Plug-in tools: Model Context Protocol (MCP) servers.

Each server in the config's `mcp_servers` list adds its tools to Jarvis
without any change to Forge itself, so NAS files, Actual Budget, Home
Assistant or Google can plug in later as servers. Two kinds:

    mcp_servers:
      - name: files                    # tools show up as mcp__files__<tool>
        command: ["npx", "-y", "@modelcontextprotocol/server-filesystem", "/projects"]
        env_from: {SOME_KEY: FORGE_FILES_KEY}   # server env var <- Forge's env var
        read_only: [read_file, list_directory]  # tools that change nothing
      - name: budget
        url: https://budget.example.ts.net/mcp  # streamable HTTP
        headers_from_env: {Authorization: FORGE_BUDGET_AUTH}
        tools: [get_month, list_categories]     # only these (default: all)
        ask: [import_transactions]              # always need the user's OK
        workers: true                           # sub-agents get them too

Keys and tokens never go in the config: `env_from` and `headers_from_env`
name environment variables, as `api_key_env` does.

Approval modes treat plug-in tools like Forge's own: anything not listed in
`read_only` counts as a change (refused in read mode, asked in ask mode), and
tools in `ask` need an OK in every mode. A server that fails to start is
skipped and reported; the rest keep working.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Any

import httpx

from harness.tools.registry import Tool, ToolRegistry

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "forge", "version": "0.4"}
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
TOOL_NAME_MAX = 64
RESULT_MAX_CHARS = 100_000
START_TIMEOUT = 30.0
CALL_TIMEOUT = 300.0


class MCPError(RuntimeError):
    pass


@dataclass
class ServerSpec:
    name: str
    command: list[str] = field(default_factory=list)
    url: str = ""
    env: dict[str, str] = field(default_factory=dict)        # resolved values
    headers: dict[str, str] = field(default_factory=dict)    # resolved values
    tools: list[str] | None = None
    read_only: list[str] = field(default_factory=list)
    ask: list[str] = field(default_factory=list)
    workers: bool = False
    cwd: str = ""


def _str_list(raw, where: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw]
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise MCPError(f"{where} must be a list of names")
    return list(raw)


def _from_env(raw, where: str) -> dict[str, str]:
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise MCPError(f"{where} maps names to environment variable names")
    out = {}
    for key, var in raw.items():
        value = os.environ.get(str(var), "")
        if not value:
            raise MCPError(f"{where}: environment variable {var!r} is not set")
        out[str(key)] = value
    return out


def parse_specs(raw) -> list[ServerSpec]:
    """Read `mcp_servers` from the config. Raises MCPError on a bad entry."""
    if not raw:
        return []
    if not isinstance(raw, list):
        raise MCPError("mcp_servers must be a list")
    specs, seen = [], set()
    for i, s in enumerate(raw, 1):
        if not isinstance(s, dict):
            raise MCPError(f"mcp_servers entry {i} must be a mapping")
        name = str(s.get("name") or "")
        if not NAME_RE.match(name):
            raise MCPError(f"mcp_servers entry {i}: name {name!r} may use letters, numbers, - and _ (32 at most)")
        if name in seen:
            raise MCPError(f"mcp_servers: {name!r} is listed twice")
        seen.add(name)
        command = s.get("command") or []
        if isinstance(command, str):
            command = command.split()
        command = [str(c) for c in command] + [str(a) for a in (s.get("args") or [])]
        url = str(s.get("url") or "")
        if bool(command) == bool(url):
            raise MCPError(f"mcp server {name!r}: give either command or url")
        if url and not url.startswith(("http://", "https://")):
            raise MCPError(f"mcp server {name!r}: url must start with http:// or https://")
        if "env" in s or "headers" in s:
            raise MCPError(f"mcp server {name!r}: put keys in environment variables and use "
                           "env_from / headers_from_env, so they stay out of the config")
        tools = s.get("tools")
        specs.append(ServerSpec(
            name=name, command=command, url=url,
            env=_from_env(s.get("env_from"), f"mcp server {name!r} env_from"),
            headers=_from_env(s.get("headers_from_env"), f"mcp server {name!r} headers_from_env"),
            tools=None if tools is None else _str_list(tools, f"mcp server {name!r} tools"),
            read_only=_str_list(s.get("read_only"), f"mcp server {name!r} read_only"),
            ask=_str_list(s.get("ask"), f"mcp server {name!r} ask"),
            workers=bool(s.get("workers", False)),
            cwd=str(s.get("cwd") or ""),
        ))
    return specs


# ---------------------------------------------------------------------------
# Transports: one JSON-RPC request in, one response out
# ---------------------------------------------------------------------------

class StdioTransport:
    """A server started as a subprocess, speaking newline-delimited JSON-RPC."""

    def __init__(self, spec: ServerSpec):
        self.spec = spec
        self.proc: asyncio.subprocess.Process | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self._stderr_tail: list[str] = []

    async def open(self) -> None:
        env = {**os.environ, **self.spec.env}
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.spec.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, env=env, cwd=self.spec.cwd or None, limit=16 * 1024 * 1024)
        except (OSError, ValueError) as exc:
            raise MCPError(f"couldn't start {self.spec.command[0]!r}: {exc}") from None
        self._reader = asyncio.create_task(self._read())
        asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        while line := await self.proc.stderr.readline():
            self._stderr_tail = (self._stderr_tail + [line.decode(errors="replace").rstrip()])[-5:]

    async def _read(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            while line := await self.proc.stdout.readline():
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue   # servers sometimes print banners on stdout
                await self._dispatch(msg)
        finally:
            why = "the server stopped"
            if self._stderr_tail:
                why += ": " + self._stderr_tail[-1][:200]
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(MCPError(why))
            self._pending.clear()

    async def _dispatch(self, msg: dict) -> None:
        if not isinstance(msg, dict):
            return
        if "method" in msg and "id" in msg:      # a request from the server
            reply = {"jsonrpc": "2.0", "id": msg["id"]}
            if msg["method"] == "ping":
                reply["result"] = {}
            else:
                reply["error"] = {"code": -32601, "message": "Forge doesn't support that request"}
            await self._write(reply)
            return
        fut = self._pending.pop(msg.get("id"), None) if "id" in msg else None
        if fut and not fut.done():
            fut.set_result(msg)

    async def _write(self, msg: dict) -> None:
        if not self.proc or not self.proc.stdin or self.proc.returncode is not None:
            raise MCPError("the server isn't running")
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        await self.proc.stdin.drain()

    async def request(self, msg: dict, timeout: float) -> dict:
        fut = asyncio.get_running_loop().create_future()
        self._pending[msg["id"]] = fut
        try:
            await self._write(msg)
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(msg["id"], None)

    async def notify(self, msg: dict) -> None:
        await self._write(msg)

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.stdin.close()  # type: ignore[union-attr]
                await asyncio.wait_for(self.proc.wait(), 3)
            except (asyncio.TimeoutError, OSError, AttributeError):
                self.proc.kill()
                await self.proc.wait()
        if self._reader:
            self._reader.cancel()


def _sse_messages(body: str) -> list[dict]:
    out, data = [], []
    for line in body.splitlines() + [""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line.strip() and data:
            try:
                out.append(json.loads("\n".join(data)))
            except json.JSONDecodeError:
                pass
            data = []
    return out


class HttpTransport:
    """A server reached over streamable HTTP (one POST per message)."""

    def __init__(self, spec: ServerSpec, client: httpx.AsyncClient | None = None):
        self.spec = spec
        self.session_id = ""
        self._client = client
        self._own = client is None

    async def open(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=CALL_TIMEOUT)

    def _headers(self) -> dict:
        h = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
             "MCP-Protocol-Version": PROTOCOL_VERSION, **self.spec.headers}
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    async def _post(self, msg: dict, timeout: float) -> httpx.Response:
        assert self._client is not None
        try:
            r = await self._client.post(self.spec.url, json=msg, headers=self._headers(), timeout=timeout)
        except httpx.HTTPError as exc:
            raise MCPError(f"couldn't reach {self.spec.url}: {type(exc).__name__}") from None
        if r.status_code in (401, 403):
            raise MCPError(f"{self.spec.url} refused the request ({r.status_code}); check its token")
        if r.status_code >= 400:
            raise MCPError(f"{self.spec.url} answered {r.status_code}")
        if r.headers.get("mcp-session-id"):
            self.session_id = r.headers["mcp-session-id"]
        return r

    async def request(self, msg: dict, timeout: float) -> dict:
        r = await self._post(msg, timeout)
        if "text/event-stream" in r.headers.get("content-type", ""):
            for m in _sse_messages(r.text):
                if m.get("id") == msg["id"] and ("result" in m or "error" in m):
                    return m
            raise MCPError("the server's stream ended without an answer")
        try:
            data = r.json()
        except ValueError:
            raise MCPError("the server's answer wasn't JSON") from None
        if isinstance(data, list):   # a batch
            data = next((m for m in data if m.get("id") == msg["id"]), {})
        return data

    async def notify(self, msg: dict) -> None:
        await self._post(msg, START_TIMEOUT)

    async def close(self) -> None:
        if self._client is not None and self._own:
            await self._client.aclose()


# ---------------------------------------------------------------------------
# One server
# ---------------------------------------------------------------------------

def _tool_name(server: str, tool: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", tool)
    return f"mcp__{server}__{safe}"[:TOOL_NAME_MAX]


def format_result(result: dict) -> str:
    parts = []
    for item in result.get("content") or []:
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind == "resource":
            res = item.get("resource") or {}
            parts.append(str(res.get("text") or f"[resource {res.get('uri', '')}]"))
        elif kind == "resource_link":
            parts.append(f"[link {item.get('name') or ''} {item.get('uri', '')}]".strip())
        elif kind in ("image", "audio"):
            parts.append(f"[{kind}: {item.get('mimeType', 'unknown type')}]")
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], indent=2))
    text = "\n".join(parts).strip() or "(no output)"
    if len(text) > RESULT_MAX_CHARS:
        text = text[:RESULT_MAX_CHARS] + f"\n[... cut at {RESULT_MAX_CHARS} characters]"
    return ("[error] " + text) if result.get("isError") else text


class MCPServer:
    def __init__(self, spec: ServerSpec, transport=None):
        self.spec = spec
        self.transport = transport or (HttpTransport(spec) if spec.url else StdioTransport(spec))
        self.tools: list[dict] = []
        self.status = "not started"
        self.error = ""
        self._next_id = 0
        self._lock = asyncio.Lock()

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    async def _call(self, method: str, params: dict | None = None, timeout: float = CALL_TIMEOUT) -> Any:
        msg = {"jsonrpc": "2.0", "id": self._id(), "method": method}
        if params is not None:
            msg["params"] = params
        try:
            reply = await self.transport.request(msg, timeout)
        except asyncio.TimeoutError:
            raise MCPError(f"{method} got no answer in {int(timeout)} seconds") from None
        if "error" in reply:
            err = reply["error"] or {}
            raise MCPError(f"{method} failed: {err.get('message', err)}")
        return reply.get("result") or {}

    async def start(self) -> None:
        try:
            await self.transport.open()
            await self._call("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                            "clientInfo": CLIENT_INFO}, START_TIMEOUT)
            await self.transport.notify({"jsonrpc": "2.0", "method": "notifications/initialized"})
            tools, cursor = [], None
            for _ in range(20):
                page = await self._call("tools/list", {"cursor": cursor} if cursor else {}, START_TIMEOUT)
                tools += [t for t in page.get("tools") or [] if isinstance(t, dict) and t.get("name")]
                cursor = page.get("nextCursor")
                if not cursor:
                    break
            if self.spec.tools is not None:
                tools = [t for t in tools if t["name"] in self.spec.tools]
            self.tools = tools
            self.status, self.error = "ready", ""
        except (MCPError, OSError) as exc:
            self.status, self.error = "failed", str(exc)
            await self.transport.close()

    async def call_tool(self, tool: str, arguments: dict) -> str:
        if self.status != "ready":
            return f"[error] plug-in {self.spec.name!r} isn't running ({self.error or self.status})"
        try:
            result = await self._call("tools/call", {"name": tool, "arguments": arguments})
        except MCPError as exc:
            return f"[error] {self.spec.name}: {exc}"
        return format_result(result)

    def as_tools(self) -> list[Tool]:
        out = []
        for t in self.tools:
            original = t["name"]

            async def run(_original=original, **kwargs) -> str:
                return await self.call_tool(_original, kwargs)

            schema = t.get("inputSchema") or {"type": "object", "properties": {}}
            desc = (t.get("description") or t.get("title") or original).strip()
            out.append(Tool(name=_tool_name(self.spec.name, original),
                            description=f"[{self.spec.name} plug-in] {desc}"[:2000],
                            input_schema=schema, executor=run))
        return out

    def info(self) -> dict:
        return {"name": self.spec.name, "kind": "http" if self.spec.url else "command",
                "status": self.status, "error": self.error,
                "tools": [_tool_name(self.spec.name, t["name"]) for t in self.tools]}

    async def close(self) -> None:
        await self.transport.close()
        if self.status == "ready":
            self.status = "stopped"


class PluginManager:
    """Every configured server, started once and shared by all sessions."""

    def __init__(self, raw_specs=None, servers: list[MCPServer] | None = None):
        self.config_error = ""
        if servers is None:
            try:
                servers = [MCPServer(s) for s in parse_specs(raw_specs)]
            except MCPError as exc:
                self.config_error, servers = str(exc), []
                print(f"[forge] plug-ins off: {exc}", file=sys.stderr)
        self.servers = servers
        self.started = False

    async def start(self) -> None:
        if self.started:
            return
        self.started = True
        await asyncio.gather(*(s.start() for s in self.servers))
        for s in self.servers:
            if s.status == "failed":
                print(f"[forge] plug-in {s.spec.name!r} didn't start: {s.error}", file=sys.stderr)

    def register(self, registry: ToolRegistry, workers: bool = False) -> None:
        for s in self.servers:
            if s.status == "ready" and (not workers or s.spec.workers):
                for tool in s.as_tools():
                    registry.add(tool)

    def read_only_names(self) -> set[str]:
        return {_tool_name(s.spec.name, t) for s in self.servers for t in s.spec.read_only}

    def ask_names(self) -> set[str]:
        return {_tool_name(s.spec.name, t) for s in self.servers for t in s.spec.ask}

    def info(self) -> dict:
        return {"error": self.config_error, "servers": [s.info() for s in self.servers]}

    async def close(self) -> None:
        await asyncio.gather(*(s.close() for s in self.servers), return_exceptions=True)
