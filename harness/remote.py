"""
Terminal client for a running `forge serve` (phase 2).

    forge sessions                 list sessions on the server
    forge attach <id>              follow a session live (Ctrl+C to detach)
    forge send <id|new> "text"     send a message and follow it to the end of the turn

This is what lets a task started in the web app be watched from the terminal,
and the other way round.
"""

from __future__ import annotations

import json
import os
import time
from urllib.parse import quote

import httpx
from rich.console import Console
from rich.text import Text

console = Console()


class RemoteError(RuntimeError):
    pass


class Remote:
    def __init__(self, url: str, token: str | None = None, timeout: float = 30.0):
        self.url = url.rstrip("/")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.http = httpx.Client(base_url=self.url, headers=headers, timeout=timeout)

    @classmethod
    def from_config(cls, cfg) -> "Remote":
        url = cfg.server_url or f"http://127.0.0.1:{cfg.server_port}"
        name = (cfg.server_token_env or "").strip()
        return cls(url, token=(os.environ.get(name) or None) if name else None)

    def _call(self, method: str, path: str, **kw):
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise RemoteError(f"can't reach the Forge server at {self.url} ({exc}). Is `forge serve` running?") from exc
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise RemoteError(f"{r.status_code}: {detail}")
        return r.json()

    def sessions(self) -> list[dict]:
        return self._call("GET", "/api/sessions")["sessions"]

    def create(self, title: str = "", workspace: str = "", project: str = "") -> dict:
        return self._call("POST", "/api/sessions",
                          json={"title": title, "workspace": workspace, "project": project})

    def approve(self, sid: str, approval: str, allow: bool) -> dict:
        return self._call("POST", f"/api/sessions/{sid}/approvals/{approval}", json={"allow": allow})

    def projects(self) -> list[dict]:
        return self._call("GET", "/api/projects")["projects"]

    def scorecard(self, project: str) -> dict:
        return self._call("GET", f"/api/projects/{quote(project)}/scorecard")

    def run_scorecard(self, project: str) -> dict:
        return self._call("POST", f"/api/projects/{quote(project)}/scorecard/run")

    def jobs(self) -> dict:
        return self._call("GET", "/api/jobs")

    def run_job(self, jid: str) -> dict:
        return self._call("POST", f"/api/jobs/{jid}/run")

    def send(self, sid: str, text: str) -> dict:
        return self._call("POST", f"/api/sessions/{sid}/messages", json={"text": text})

    def stream(self, sid: str, after: int = 0, until_idle: bool = False):
        params = {"after": after, "until_idle": "true" if until_idle else "false"}
        try:
            with self.http.stream("GET", f"/api/sessions/{sid}/stream", params=params, timeout=None) as r:
                if r.status_code >= 400:
                    r.read()
                    raise RemoteError(f"{r.status_code}: {r.text}")
                data = []
                for line in r.iter_lines():
                    if line.startswith("data:"):
                        data.append(line[5:].strip())
                    elif not line and data:
                        yield json.loads("\n".join(data))
                        data = []
        except httpx.HTTPError as exc:
            raise RemoteError(f"lost the connection to {self.url} ({exc})") from exc


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

class EventPrinter:
    def __init__(self):
        self.mid_line = False

    def _newline(self):
        if self.mid_line:
            console.print()
            self.mid_line = False

    def __call__(self, e: dict) -> None:
        kind, d = e["kind"], e.get("data", {})
        indent = "  " * d.get("depth", 0)
        if kind == "text":
            console.print(d.get("chunk", ""), end="", markup=False, highlight=False)
            self.mid_line = not d.get("chunk", "").endswith("\n")
            return
        self._newline()
        if kind == "user_message":
            console.print(Text(f"› {d.get('text', '')}", style="bold"))
        elif kind == "thinking":
            if d.get("on"):
                console.print(Text("  thinking…", style="dim italic"))
        elif kind == "tool":
            console.print(Text(f"{indent}  ⚙ {d.get('name')} {d.get('input', '')[:100]}", style="dim"))
        elif kind == "agent":
            phase, role = d.get("phase"), d.get("role") or "agent"
            if phase == "start":
                console.print(Text(f"{indent}  ↳ {role}: {d.get('task', '')[:100]}", style="cyan"))
            elif phase == "end":
                console.print(Text(f"{indent}  ✓ {role} {d.get('status', '')}", style="dim cyan"))
            else:
                console.print(Text(f"{indent}  ↻ {role} {phase}", style="dim cyan"))
        elif kind == "assistant_message":
            pass   # already streamed as text; shown whole only if nothing streamed
        elif kind == "error":
            console.print(Text(f"✗ {d.get('message')}", style="bold red"))
        elif kind == "cancelled":
            console.print(Text("■ cancelled", style="yellow"))
        elif kind == "approval_needed":
            console.print(Text(f"{indent}  ? needs your OK: {d.get('tool')} {d.get('input', '')[:120]}"
                               f" ({d.get('reason')})", style="bold yellow"))
            console.print(Text(f"{indent}    answer in the web app, or: forge approve {e.get('session')} "
                               f"{d.get('id')} yes|no", style="yellow"))
        elif kind == "approval_resolved":
            how = "allowed" if d.get("allow") else ("timed out" if d.get("by") == "timeout" else "refused")
            console.print(Text(f"{indent}    {how}", style="dim yellow"))
        elif kind == "turn_end":
            console.print(Text(f"■ turn done · {d.get('tokens', 0):,} tokens", style="dim"))


def print_sessions(sessions: list[dict]) -> None:
    if not sessions:
        console.print("No sessions yet.")
        return
    for s in sessions:
        when = time.strftime("%b %d %H:%M", time.localtime(s.get("updated", 0)))
        console.print(f"{s['id']}  {s.get('status', ''):<11} {when}  {s.get('title', '')}")


def print_jobs(data: dict) -> None:
    jobs = data.get("jobs", [])
    if not jobs:
        console.print("No scheduled jobs.")
        return
    for j in jobs:
        nxt = time.strftime("%a %b %d %H:%M", time.localtime(j["next_run"])) if j.get("next_run") else "off"
        proj = f" [{j['project']}]" if j.get("project") else ""
        console.print(f"{j['id']}  {j.get('when', j['schedule']):<24} next {nxt:<16} {j['name']}{proj}")


def follow(remote: Remote, sid: str, after: int = 0, until_idle: bool = False) -> None:
    printer = EventPrinter()
    streamed = False
    for e in remote.stream(sid, after=after, until_idle=until_idle):
        if e["kind"] == "text":
            streamed = True
        if e["kind"] == "assistant_message" and not streamed:
            console.print(e["data"].get("text", ""), markup=False, highlight=False)
        if e["kind"] == "turn_end":
            streamed = False
        printer(e)
