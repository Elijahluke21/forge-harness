"""
REPL commands added in phase 3: /mode, /plan, /diff, /sessions, /resume, /init.

`handle()` returns:
  None   not one of these commands (the REPL handles it as before)
  True   handled, nothing more to do
  str    text to send to the agent as the next turn (e.g. an approved plan)
"""

from __future__ import annotations

import asyncio
import subprocess

from rich.console import Console
from rich.markup import escape
from rich.rule import Rule
from rich.text import Text

from harness.executor import PlanError, plan_to_json
from harness.modes import MODES
from harness.planning import generate_plan

console = Console()

HELP = {
    "/mode [full|ask|read]": "Show or change what Forge may do without asking.",
    "/plan <goal>":          "Plan a task first; run it only if you approve.",
    "/diff":                 "Show uncommitted changes in the workspace (git).",
    "/sessions":             "List saved conversations.",
    "/resume <id>":          "Switch to a saved conversation.",
    "/init":                 "Create a FORGE.md for this project.",
}

MODE_HELP = {
    "full": "runs everything; asks only for security and admin steps",
    "ask":  "asks before every command and file change",
    "read": "read-only: no commands or file changes",
}

FORGE_MD_TEMPLATE = """# Project instructions for Forge

Forge reads this file at the start of every session in this folder.

## What this project is

## How to build and test

## Rules
- 
"""


async def _ask(prompt: str) -> str:
    try:
        return await asyncio.get_running_loop().run_in_executor(None, lambda: input(prompt))
    except (EOFError, KeyboardInterrupt):
        return ""


def _git(args: list[str], cwd) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"[git failed: {exc}]"
    return out.stdout if out.returncode == 0 else (out.stderr.strip() or "[not a git repository]")


def print_diff(text: str) -> None:
    for line in text.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            style = "green"
        elif line.startswith("-") and not line.startswith("---"):
            style = "red"
        elif line.startswith("@@"):
            style = "cyan"
        else:
            style = "dim"
        console.print(Text(line, style=style), highlight=False)


async def handle(raw: str, agent, ctx) -> bool | str | None:
    """`ctx` carries the REPL's policy, workspace and local session."""
    parts = raw.strip().split(None, 1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "/mode":
        policy = ctx.policy
        if policy is None:
            console.print("[dim]No approval mode in this session.[/dim]")
        elif not arg:
            console.print(f"[dim]mode: [bold]{policy.mode}[/bold] ({MODE_HELP[policy.mode]})[/dim]")
            for m in MODES:
                console.print(f"[dim]  {m:<5} {MODE_HELP[m]}[/dim]")
        elif arg not in MODES:
            console.print(f"[red]Unknown mode:[/red] {escape(arg)}. Use {', '.join(MODES)}.")
        else:
            policy.mode = arg
            console.print(f"[dim]mode: [bold]{arg}[/bold] ({MODE_HELP[arg]})[/dim]")
        return True

    if cmd == "/plan":
        if not arg:
            console.print("[red]Usage:[/red] /plan <what you want done>")
            return True
        client = agent.router.for_role("planner") if agent.router else agent.client
        console.print("[dim]Planning...[/dim]")
        try:
            steps = await generate_plan(client, arg, session_stats=agent.session_stats)
        except PlanError as exc:
            console.print(f"[red]Could not make a plan:[/red] {escape(str(exc))}")
            return True
        console.print(Rule("Plan", style="dim"))
        for s in steps:
            after = f" (after {', '.join(s.depends_on)})" if s.depends_on else ""
            console.print(f"  [bold cyan]{s.id}[/bold cyan] [{s.role}] {escape(s.task)}[dim]{after}[/dim]")
        console.print(Rule(style="dim"))
        answer = (await _ask("Run this plan? [Y/n/e=edit goal] ")).strip().lower()
        if answer in ("", "y", "yes"):
            return (f"Carry out this plan for: {arg}\n\n"
                    f"Plan (JSON, already approved; spawn agents per step, in parallel where "
                    f"depends_on allows):\n{plan_to_json(steps)}")
        if answer in ("e", "edit"):
            console.print("[dim]Type /plan again with the changed goal.[/dim]")
        else:
            console.print("[dim]Plan dropped.[/dim]")
        return True

    if cmd == "/diff":
        cwd = ctx.workspace
        stat = _git(["diff", "--stat", "HEAD"], cwd)
        untracked = _git(["ls-files", "--others", "--exclude-standard"], cwd).strip()
        if not stat.strip() and not untracked:
            console.print("[dim]No uncommitted changes.[/dim]")
            return True
        if stat.strip():
            print_diff(_git(["diff", "HEAD"], cwd))
            console.print(Text(stat.rstrip(), style="dim"))
        if untracked:
            console.print(Text("new files:\n  " + untracked.replace("\n", "\n  "), style="green"))
        return True

    if cmd == "/sessions":
        if ctx.session is None:
            console.print("[dim]Saved sessions are off.[/dim]")
            return True
        rows = ctx.session.recent()
        if not rows:
            console.print("[dim]No saved sessions yet.[/dim]")
        for m in rows:
            here = " ←" if m["id"] == ctx.session.sid else ""
            console.print(f"  [bold cyan]{m['id']}[/bold cyan] {escape(m.get('title', ''))}[dim]{here}[/dim]")
        return True

    if cmd == "/resume":
        if ctx.session is None or not arg:
            console.print("[red]Usage:[/red] /resume <session id>  (see /sessions)")
            return True
        if not ctx.session.store.exists(arg):
            console.print(f"[red]No session:[/red] {escape(arg)}")
            return True
        ctx.session.save(agent.messages)
        ctx.session.sid = arg
        agent.messages.clear()
        agent.messages.extend(ctx.session.load())
        if agent.context_manager:
            agent.context_manager.last_input_tokens = 0
        console.print(f"[dim]Resumed {arg} ({len(agent.messages)} messages).[/dim]")
        return True

    if cmd == "/init":
        from pathlib import Path
        path = Path(ctx.workspace) / "FORGE.md"
        if path.exists():
            console.print(f"[dim]{path} already exists.[/dim]")
        else:
            path.write_text(FORGE_MD_TEMPLATE, encoding="utf-8")
            console.print(f"[dim]Created {path}. Fill it in; Forge reads it from the next session.[/dim]")
        return True

    return None


class ReplContext:
    """What the phase 3 commands need from the REPL."""

    def __init__(self, policy=None, workspace=".", session=None):
        self.policy = policy
        self.workspace = workspace
        self.session = session


async def ask_approval(name: str, inputs: dict, reason: str) -> bool:
    """The approval mode's question, asked in the terminal."""
    preview = ", ".join(f"{k}={str(v)[:120]!r}" for k, v in inputs.items())
    console.print(f"\n[yellow]⚠  Needs your OK:[/yellow] [bold]{escape(name)}[/bold]({escape(preview)})")
    console.print(f"   [dim]because it {escape(reason)}[/dim]")
    answer = await _ask("  Allow? [y/N] ")
    return answer.strip().lower() in ("y", "yes")
