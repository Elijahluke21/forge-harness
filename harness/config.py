"""
Forge configuration.

Load order (later overrides earlier):
  1. ~/.forge/config.yaml   — user global config
  2. .forge.yaml            — project-level config (current directory)
  3. env var FORGE_CONFIG   — explicit path override

All fields have sensible defaults so a missing config file works fine.
Unknown keys are reported instead of silently ignored, so a typo like
`max_iteration:` doesn't quietly leave the default in place.
"""

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

GLOBAL_CONFIG = Path.home() / ".forge" / "config.yaml"
LOCAL_CONFIG  = Path(".forge.yaml")


@dataclass
class ForgeConfig:
    # Model / backend
    backend:          str   = "ollama"
    model:            str   = "qwen3.6:27b"
    base_url:         str   = ""          # Ollama/OpenAI-compatible endpoint override
    # Name of the environment variable that holds the gateway's key, e.g.
    # FORGE_API_KEY. The key itself never goes in a config file.
    api_key_env:      str   = ""
    max_tokens:       int   = 8096
    context_window:   int   = 32_768
    compact_at:       float = 0.80
    budget_fraction:  float = 0.90
    stream:           bool  = True

    # Model per job (phase 2): orchestrator, planner, worker, verifier, small,
    # or a sub-agent role name. Missing jobs fall back to `model`.
    models:           dict  = field(default_factory=dict)
    # Model requests in flight at once across every session. The Orin's
    # llama.cpp runs --parallel 1, so the default queues the rest. 0 = no limit.
    max_concurrent_requests: int = 1

    # Engine server (`forge serve`) and its clients (`forge sessions/attach/send`)
    server_host:      str   = "127.0.0.1"
    server_port:      int   = 8787
    server_url:       str   = ""          # where clients find the server; default http://127.0.0.1:<port>
    # Name of the env var holding the server's access token. Unset = no token
    # required (only safe on 127.0.0.1 or inside Tailscale).
    server_token_env: str   = "FORGE_SERVER_TOKEN"
    sessions_dir:     str   = str(Path.home() / ".forge" / "sessions")
    # Built web app to serve at / (default: the copy packaged with Forge)
    web_dir:          str   = ""

    # Voice (web app), through the gateway's speech aliases
    voice_stt_model:  str   = "stt"
    voice_tts_model:  str   = "tts"
    voice_name:       str   = "bm_george"   # British male Kokoro voice
    wake_word:        str   = "jarvis"      # each person can change it in the app

    # Projects (phase 5): one folder each, with its own FORGE.md instructions.
    # In the NAS container this is /projects, the mounted share.
    projects_dir:     str   = str(Path.home() / "forge-projects")
    # How long a step waiting for approval in the app waits before it is refused.
    approval_timeout_seconds: int = 900

    # Scheduled jobs (phase 5). Times in jobs are read in this time zone.
    jobs_path:        str   = str(Path.home() / ".forge" / "jobs.json")
    timezone:         str   = "America/Chicago"
    # Jobs run inside `forge serve`; false turns the scheduler off.
    scheduler_enabled: bool = True

    # Optional stronger model the autopilot escalates planning to when stuck
    escalation_backend: str = ""
    escalation_model:   str = ""

    # Agent behaviour
    max_depth:        int   = 4
    max_iterations:   int   = 20

    # Workspace confinement for file tools (and bash working directory).
    # Empty = current directory, unconfined.
    workspace:        str   = ""

    # Run budget — shared by the whole agent tree. 0 = unlimited.
    budget_max_tokens:     int   = 0
    budget_max_spawns:     int   = 0
    budget_max_tool_calls: int   = 0
    budget_max_minutes:    float = 0

    # Autopilot
    max_rounds:       int   = 8
    stall_rounds:     int   = 3
    max_parallel:     int   = 3
    on_finish:        str   = ""    # shell command; gets FORGE_STATUS, FORGE_RUN_DIR, FORGE_SUMMARY

    # Paths
    memory_path:      str   = str(Path.home() / ".forge" / "memory.json")

    # Approval mode (harness.modes): full (default; asks only for security and
    # admin steps), ask (confirms every change) or read (read-only).
    approval_mode:    str   = "full"

    # Who Jarvis is talking to. The profile is what they've written about
    # themselves (the web app's Settings > About you), kept on this machine.
    user_name:        str   = "Eli"
    profile_path:     str   = str(Path.home() / ".forge" / "profile.md")

    # Project instructions file read from the workspace (like CLAUDE.md or
    # AGENTS.md); also ~/.forge/FORGE.md for instructions that apply everywhere.
    instructions_file: str  = "FORGE.md"

    # Permissions — tools that always need a y/N, whatever the mode
    require_confirm:  list[str] = field(default_factory=list)

    # Web search and page reading (harness/tools/web.py): duckduckgo (no key),
    # searxng (your own instance at searxng_url) or off.
    web_search_backend: str = "duckduckgo"
    searxng_url:      str   = ""
    web_fetch_max_chars: int = 20_000

    # Plug-in tools: MCP servers whose tools Jarvis can use (see harness/mcp.py).
    # Keys go in environment variables named by env_from / headers_from_env.
    mcp_servers:      list[dict] = field(default_factory=list)

    # Hooks — shell commands run before/after every tool call
    # Each entry: {"on": "pre"|"post", "tool": "*"|"<name>", "cmd": "..."}
    hooks:            list[dict] = field(default_factory=list)


class ConfigError(ValueError):
    pass


def resolve_api_key(cfg: "ForgeConfig") -> str | None:
    """
    Read the gateway key from the environment variable named by `api_key_env`.
    Returns None when no variable is configured (Ollama, or a gateway without
    a key). Raises ConfigError when one is named but not set, so a missing key
    shows up as a clear message instead of a 401 from the server.
    """
    name = (cfg.api_key_env or "").strip()
    if not name:
        return None
    if name.startswith(("sk-", "Bearer ")) or len(name) > 64:
        raise ConfigError(
            "api_key_env should be the NAME of an environment variable "
            "(e.g. FORGE_API_KEY), not the key itself. Remove the key from the config."
        )
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(
            f"api_key_env is {name!r}, but that environment variable is not set. "
            f"Set it to the gateway's key before starting Forge."
        )
    return value


def load_config() -> ForgeConfig:
    cfg: dict = {}

    def _merge(path: Path) -> None:
        if path.exists():
            with open(path) as f:
                data = yaml.safe_load(f) or {}
            if not isinstance(data, dict):
                raise ValueError(f"{path}: config must be a YAML mapping")
            cfg.update(data)

    _merge(GLOBAL_CONFIG)
    _merge(LOCAL_CONFIG)

    env_path = os.environ.get("FORGE_CONFIG")
    if env_path:
        _merge(Path(env_path))

    # Flatten nested sections (e.g. permissions.require_confirm → require_confirm)
    if "permissions" in cfg:
        perm = cfg.pop("permissions") or {}
        cfg.setdefault("require_confirm", perm.get("require_confirm", []))
    if "budget" in cfg:
        budget = cfg.pop("budget") or {}
        for key in ("max_tokens", "max_spawns", "max_tool_calls", "max_minutes"):
            if key in budget:
                cfg.setdefault(f"budget_{key}", budget[key])
    if "autopilot" in cfg:
        ap = cfg.pop("autopilot") or {}
        for key in ("max_rounds", "stall_rounds", "max_parallel", "on_finish"):
            if key in ap:
                cfg.setdefault(key, ap[key])
    if "escalation" in cfg:
        esc = cfg.pop("escalation") or {}
        cfg.setdefault("escalation_backend", esc.get("backend", ""))
        cfg.setdefault("escalation_model", esc.get("model", ""))

    valid = set(ForgeConfig.__dataclass_fields__)
    unknown = sorted(set(cfg) - valid)
    if unknown:
        print(f"[forge] ignoring unknown config keys: {', '.join(unknown)}", file=sys.stderr)
    return ForgeConfig(**{k: v for k, v in cfg.items() if k in valid})
