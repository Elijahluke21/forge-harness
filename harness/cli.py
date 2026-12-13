"""
Forge command line.

  forge                                   interactive REPL (as before)
  forge run "goal" --checks checks.yaml   unattended autopilot: works until every
                                          check passes, the run stalls, or the
                                          budget is spent
  forge doctor                            check the model server: settings, key,
                                          model list and one short reply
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

console = Console()


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="forge", description="Forge agent harness")
    sub = p.add_subparsers(dest="command")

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
    return p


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
    forge = build_forge(cfg, workspace=args.workspace)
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


async def _run_repl() -> None:
    from harness.ui.repl import confirm_tool, on_spawn, on_tool, repl

    cfg = load_config()
    forge = build_forge(cfg, on_tool_call=on_tool, on_spawn=on_spawn, confirm_fn=confirm_tool)
    await repl(forge.orchestrator, stream=cfg.stream)


def cli(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            sys.exit(asyncio.run(_run_autopilot(args)))
        if args.command == "doctor":
            sys.exit(asyncio.run(_run_doctor(args)))
        asyncio.run(_run_repl())
    except ConfigError as exc:
        console.print(Text(f"[forge] {exc}", style="red"))
        sys.exit(2)


if __name__ == "__main__":
    cli()
