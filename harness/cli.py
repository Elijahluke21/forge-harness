"""
Forge command line.

  forge [-c] [--mode full|ask|read]       interactive REPL; -c continues the last
                                          conversation in this folder
  forge resume [id]                       continue a saved conversation
  forge exec "task" [--json]              one task, no questions, answer on stdout
  forge run "goal" --checks checks.yaml   unattended autopilot: works until every
                                          check passes, the run stalls, or the
                                          budget is spent
  forge doctor                            check the model server: settings, key,
                                          model list and one short reply
  forge serve                             run the engine for the web app and other
                                          terminals (needs the server extra)
  forge sessions | attach <id> | send <id|new> "text"
  forge approve <session> <approval> yes|no | projects | score <project> [--show] | jobs [run <id>]
                                          use a running `forge serve`
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

from rich.console import Console
from rich.text import Text

from harness.app import build_forge
from harness.autopilot import Autopilot, AutopilotConfig
from harness.checks import load_checks
from harness.client import OpenAICompatClient, make_client
from harness.config import ConfigError, load_config, resolve_api_key
from harness.modes import MODES

console = Console()


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="forge", description="Forge agent harness")
    p.add_argument("-c", "--continue", dest="cont", action="store_true",
                   help="continue the last conversation in this folder")
    p.add_argument("--mode", choices=MODES, help="approval mode (default: config, full)")
    p.add_argument("--workspace", dest="top_workspace", help="folder Forge works in (default: cwd)")
    sub = p.add_subparsers(dest="command")

    res = sub.add_parser("resume", help="continue a saved conversation")
    res.add_argument("session", nargs="?", help="session id (default: the last one in this folder)")

    ex = sub.add_parser("exec", help="run one task without questions and print the answer")
    ex.add_argument("prompt", help="the task, @path to read it from a file, or - for stdin")
    ex.add_argument("--mode", dest="exec_mode", choices=MODES,
                    help="approval mode; security and admin steps are refused, never asked")
    ex.add_argument("--workspace", help="folder Forge works in (default: cwd)")
    ex.add_argument("--resume", help="continue this session id, or 'last'")
    ex.add_argument("--json", action="store_true", help="print a JSON result instead of plain text")

    run = sub.add_parser("run", help="run a goal unattended until its acceptance checks pass")
    run.add_argument("goal", help="what to build or fix (or @path to read it from a file)")
    run.add_argument("--checks", required=True, help="YAML file of acceptance checks")
    run.add_argument("--workspace", help="directory the agents work in (default: config or cwd)")
    run.add_argument("--max-rounds", type=int, help="plan→execute rounds before giving up")
    run.add_argument("--stall-rounds", type=int, help="rounds without progress before stopping")
    run.add_argument("--max-minutes", type=float, help="wall-clock budget for the whole run")
    run.add_argument("--max-tokens", type=int, help="token budget for the whole run")

    doc = sub.add_parser("doctor", help="check that Forge can reach its model server")
    doc.add_argument("--model", help="model to test (default: the configured model)")

    srv = sub.add_parser("serve", help="run the engine server")
    srv.add_argument("--host", help="address to listen on (default: config server_host, 127.0.0.1)")
    srv.add_argument("--port", type=int, help="port (default: config server_port, 8787)")

    sub.add_parser("sessions", help="list sessions on the running server")

    att = sub.add_parser("attach", help="follow a session on the running server")
    att.add_argument("session")
    att.add_argument("--all", action="store_true", help="replay the whole session first")

    snd = sub.add_parser("send", help="send a message to a session and follow the turn")
    snd.add_argument("session", help="session id, or 'new'")
    snd.add_argument("text")
    snd.add_argument("--project", default="", help="start a new session in this project")

    apr = sub.add_parser("approve", help="answer a step waiting for approval on the server")
    apr.add_argument("session")
    apr.add_argument("approval")
    apr.add_argument("answer", choices=["yes", "no"])

    sub.add_parser("projects", help="list projects on the running server")
    sc = sub.add_parser("score", help="run a project's scorecard, or show its last results")
    sc.add_argument("project")
    sc.add_argument("--show", action="store_true", help="show the last results instead of running it")
    jb = sub.add_parser("jobs", help="list scheduled jobs, or run one now")
    jb.add_argument("action", nargs="?", choices=["run"])
    jb.add_argument("job", nargs="?")
    return p


def _run_remote(args) -> int:
    from harness.remote import Remote, RemoteError, follow, print_jobs, print_sessions

    remote = Remote.from_config(load_config())
    try:
        if args.command == "sessions":
            print_sessions(remote.sessions())
        elif args.command == "attach":
            after = 0 if args.all else max(0, _last_seq(remote, args.session) - 50)
            console.print(Text(f"attached to {args.session} · Ctrl+C to detach", style="dim"))
            follow(remote, args.session, after=after)
        elif args.command == "send":
            sid = args.session
            if sid == "new":
                sid = remote.create(project=args.project)["id"]
                console.print(Text(f"session {sid}", style="dim"))
            accepted = remote.send(sid, args.text)
            follow(remote, sid, after=accepted["after"] - 2, until_idle=True)
        elif args.command == "approve":
            remote.approve(args.session, args.approval, args.answer == "yes")
            console.print(Text("answered", style="dim"))
        elif args.command == "projects":
            for proj in remote.projects() or []:
                console.print(proj["name"])
        elif args.command == "score":
            if args.show:
                st = remote.scorecard(args.project)
                if not st.get("exists"):
                    console.print(Text(f"{args.project} has no {st.get('file', 'scorecard.yaml')} yet", style="dim"))
                elif st.get("error"):
                    console.print(Text(f"[forge] {st['error']}", style="red"))
                elif not st.get("latest"):
                    console.print(Text(f"{st['questions']} questions, never run", style="dim"))
                else:
                    for row in st["history"]:
                        console.print(f"{row.get('stamp', '')}  {row.get('passed')}/{row.get('total')}")
            else:
                r = remote.run_scorecard(args.project)
                console.print(Text(f"scoring {r.get('questions')} questions in {args.project}; "
                                   f"results land in its scores/ folder · forge score {args.project} --show",
                                   style="dim"))
        elif args.command == "jobs":
            if args.action == "run":
                if not args.job:
                    console.print(Text("[forge] say which job: forge jobs run <id>", style="red"))
                    return 2
                r = remote.run_job(args.job)
                console.print(Text(f"started · session {r.get('session') or '(starting)'}", style="dim"))
            else:
                print_jobs(remote.jobs())
    except RemoteError as exc:
        console.print(Text(f"[forge] {exc}", style="red"))
        return 1
    except KeyboardInterrupt:
        console.print(Text("\ndetached", style="dim"))
    return 0


def _last_seq(remote, sid: str) -> int:
    events = remote._call("GET", f"/api/sessions/{sid}/events")["events"]
    return events[-1]["seq"] if events else 0


async def _run_doctor(args) -> int:
    """
    Answers "can Forge talk to the model?" before a long run finds out the hard
    way. Prints settings, never the key.
    """
    cfg = load_config()
    model = args.model or cfg.model
    console.print(Text("Forge doctor", style="bold cyan"))
    console.print(f"  backend      {cfg.backend}")
    console.print(f"  base_url     {cfg.base_url or '(backend default)'}")
    console.print(f"  model        {model}")
    console.print(f"  context      {cfg.context_window:,} tokens")

    try:
        api_key = resolve_api_key(cfg)
    except ConfigError as exc:
        console.print(Text(f"  key          {exc}", style="red"))
        return 1
    if cfg.api_key_env:
        console.print(f"  key          read from ${cfg.api_key_env}")
    else:
        console.print("  key          none configured (fine for Ollama)")

    try:
        client = make_client(backend=cfg.backend, model=model, base_url=cfg.base_url, api_key=api_key)
    except (ValueError, KeyError) as exc:
        console.print(Text(f"  client       {exc}", style="red"))
        return 1

    if isinstance(client, OpenAICompatClient):
        console.print(f"  endpoint     {client.base_url}")
        try:
            names = await client.list_models()
        except Exception as exc:  # network, 401, wrong URL: report and stop
            console.print(Text(f"  models       could not list models: {exc}", style="red"))
            return 1
        console.print(f"  models       {', '.join(names) or '(none)'}")
        if model not in names:
            console.print(Text(f"  warning      {model!r} is not in that list", style="yellow"))

    started = time.monotonic()
    try:
        resp = await client.send(
            messages=[{"role": "user", "content": "Reply with the single word: ready"}],
            max_tokens=512,
        )
    except Exception as exc:
        console.print(Text(f"  reply        failed: {exc}", style="red"))
        return 1
    from harness.text import strip_think
    answer = strip_think(resp.text).strip()[:80] or "(empty)"
    console.print(f"  reply        {answer!r} in {time.monotonic() - started:.1f}s "
                  f"({resp.input_tokens} in, {resp.output_tokens} out)")
    console.print(Text("  ok", style="bold green"))
    return 0


def _on_event(kind: str, data: dict) -> None:
    if kind == "checks":
        style = "green" if not data["failed"] else "yellow"
        console.print(Text(f"◆ round {data['round']} checks {data['score']}"
                           + (f" — failing: {', '.join(data['failed'])}" if data["failed"] else ""), style=style))
    elif kind == "plan":
        console.print(Text(f"  plan: {len(data['steps'])} steps", style="cyan"))
        for s in data["steps"]:
            console.print(Text(f"    {s['id']} [{s['role']}] {s['task'][:90]}", style="dim"))
    elif kind == "step_end":
        style = "dim green" if data["status"] == "ok" else "red"
        console.print(Text(f"    ✓ step {data['id']}: {data['status']}", style=style))
    elif kind == "step_skipped":
        console.print(Text(f"    ↷ step {data['id']} skipped (dependency {data['because']} failed)", style="dim red"))
    elif kind in ("plan_failed", "escalate"):
        console.print(Text(f"  {kind}: {data}", style="bold yellow"))
    elif kind == "run_end":
        style = "bold green" if data["status"] == "done" else "bold red"
        console.print(Text(f"■ {data['status']}: {data['reason']}", style=style))


async def _run_autopilot(args) -> int:
    cfg = load_config()
    if args.max_rounds:
        cfg.max_rounds = args.max_rounds
    if args.stall_rounds:
        cfg.stall_rounds = args.stall_rounds
    if args.max_minutes:
        cfg.budget_max_minutes = args.max_minutes
    if args.max_tokens:
        cfg.budget_max_tokens = args.max_tokens

    goal = args.goal
    if goal.startswith("@"):
        goal = Path(goal[1:]).read_text(encoding="utf-8")

    checks = load_checks(args.checks)
    plugins = await _plugins(cfg)
    try:
        return await _autopilot_with(cfg, args, goal, checks, plugins)
    finally:
        await plugins.close()


async def _autopilot_with(cfg, args, goal, checks, plugins) -> int:
    forge = build_forge(cfg, workspace=args.workspace, plugins=plugins)
    workdir = forge.workspace.cwd

    pilot = Autopilot(
        forge.orchestrator, forge.worker_registry, checks, workdir,
        config=AutopilotConfig(cfg.max_rounds, cfg.stall_rounds, cfg.max_parallel, cfg.on_finish),
        escalation_client=forge.escalation_client,
        on_event=_on_event,
    )
    console.print(Text(f"Forge autopilot · {cfg.model} · {workdir}", style="bold cyan"))
    result = await pilot.run(goal)
    console.print(Text(f"Run log: {result.run_dir}", style="dim"))
    if forge.orchestrator.session_stats:
        console.print(Text(forge.orchestrator.session_stats.summary(), style="dim"))
    return 0 if result.status == "done" else 1


async def _plugins(cfg):
    """Start the configured plug-in servers for a terminal run."""
    from harness.mcp import PluginManager
    plugins = PluginManager(cfg.mcp_servers)
    await plugins.start()
    return plugins


async def _run_repl(args) -> int:
    from harness.local import LocalSession
    from harness.ui.commands import ReplContext, ask_approval
    from harness.ui.repl import confirm_tool, on_spawn, on_tool, repl

    cfg = load_config()
    plugins = await _plugins(cfg)
    try:
        return await _repl_with(cfg, args, plugins, repl, on_tool, on_spawn, confirm_tool,
                                ask_approval, LocalSession, ReplContext)
    finally:
        await plugins.close()


async def _repl_with(cfg, args, plugins, repl, on_tool, on_spawn, confirm_tool, ask_approval,
                     LocalSession, ReplContext) -> int:
    forge = build_forge(cfg, workspace=args.top_workspace, on_tool_call=on_tool, on_spawn=on_spawn,
                        confirm_fn=confirm_tool, ask_fn=ask_approval, approval_mode=args.mode,
                        plugins=plugins)
    workspace = str(forge.workspace.cwd)
    resume = None
    if args.command == "resume":
        resume = args.session or "last"
    elif args.cont:
        resume = "last"
    try:
        session = LocalSession.open(cfg.sessions_dir, workspace, resume=resume)
    except KeyError as exc:
        console.print(Text(f"[forge] {exc.args[0]}", style="red"))
        return 1
    forge.orchestrator.messages.extend(session.load())
    ctx = ReplContext(policy=forge.policy, workspace=workspace, session=session)
    await repl(forge.orchestrator, stream=cfg.stream, ctx=ctx)
    return 0


async def _run_exec(args) -> int:
    """
    One task, start to finish, nobody to ask: security and admin steps are
    refused and the model says what it needed. Progress goes to stderr, the
    answer to stdout, so `forge exec ... > answer.md` works.
    """
    err = Console(stderr=True)
    prompt = args.prompt
    if prompt == "-":
        prompt = sys.stdin.read()
    elif prompt.startswith("@"):
        prompt = Path(prompt[1:]).read_text(encoding="utf-8")
    if not prompt.strip():
        err.print(Text("[forge] the task is empty", style="red"))
        return 2

    def on_tool(name, inputs, result, depth=0):
        first = (result or "").strip().splitlines()[0][:100] if (result or "").strip() else ""
        err.print(Text(f"{'  ' * depth}⚙ {name} → {first}", style="dim"), highlight=False)

    def on_spawn(ev):
        if ev.kind == "start":
            err.print(Text(f"{'  ' * ev.depth}⬡ {ev.role or 'agent'}: {ev.task[:80]}", style="dim"),
                      highlight=False)

    cfg = load_config()
    plugins = await _plugins(cfg)
    try:
        return await _exec_with(cfg, args, prompt, err, on_tool, on_spawn, plugins)
    finally:
        await plugins.close()


async def _exec_with(cfg, args, prompt, err, on_tool, on_spawn, plugins) -> int:
    import json

    from harness.budget import HarnessAbort
    from harness.local import LocalSession
    from harness.service import _drop_unfinished_turn
    from harness.text import strip_think

    forge = build_forge(cfg, workspace=args.workspace or args.top_workspace, on_tool_call=on_tool,
                        on_spawn=on_spawn, approval_mode=args.exec_mode or args.mode, plugins=plugins)
    agent = forge.orchestrator
    try:
        session = LocalSession.open(cfg.sessions_dir, str(forge.workspace.cwd), resume=args.resume)
    except KeyError as exc:
        err.print(Text(f"[forge] {exc.args[0]}", style="red"))
        return 1
    agent.messages.extend(session.load())

    status, answer = "done", ""
    try:
        answer = strip_think(await agent.run(prompt)).strip()
    except HarnessAbort as exc:
        status, answer = "stopped", str(exc)
        _drop_unfinished_turn(agent)
    session.save(agent.messages)

    stats = agent.session_stats
    tokens = stats.total_tokens if stats else 0
    if args.json:
        print(json.dumps({"status": status, "answer": answer, "session": session.sid,
                          "tokens": tokens, "tool_calls": stats.tool_calls if stats else 0}))
    elif status == "done":
        print(answer)
    else:
        err.print(Text(f"stopped: {answer}", style="red"))
    err.print(Text(f"session {session.sid} · {tokens:,} tokens · forge resume {session.sid}", style="dim"))
    return 0 if status == "done" else 1


def cli(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            sys.exit(asyncio.run(_run_autopilot(args)))
        if args.command == "doctor":
            sys.exit(asyncio.run(_run_doctor(args)))
        if args.command == "serve":
            from harness.server import serve
            serve(load_config(), host=args.host, port=args.port)
            return
        if args.command in ("sessions", "attach", "send", "approve", "projects", "score", "jobs"):
            sys.exit(_run_remote(args))
        if args.command == "exec":
            sys.exit(asyncio.run(_run_exec(args)))
        sys.exit(asyncio.run(_run_repl(args)))
    except ConfigError as exc:
        console.print(Text(f"[forge] {exc}", style="red"))
        sys.exit(2)


if __name__ == "__main__":
    cli()
