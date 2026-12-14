import os
from datetime import datetime
from pathlib import Path

MAX_INSTRUCTIONS_CHARS = 16_000
FALLBACK_FILES = ("AGENTS.md", "CLAUDE.md")


def _find_upwards(start: Path, names: tuple[str, ...]) -> Path | None:
    """First of `names` in start or a parent, stopping at the git root."""
    for folder in [start, *start.parents]:
        for name in names:
            candidate = folder / name
            if candidate.is_file():
                return candidate
        if (folder / ".git").exists():
            break
    return None


def load_project_instructions(cwd: str | os.PathLike, filename: str = "FORGE.md",
                              home: Path | None = None) -> str:
    """
    The user's standing instructions: ~/.forge/FORGE.md, then the project's
    FORGE.md (or AGENTS.md / CLAUDE.md when there is no FORGE.md), found in the
    workspace or a parent folder up to the git root. Empty if there are none.
    """
    home = home or Path.home()
    parts = []
    personal = home / ".forge" / filename
    if personal.is_file():
        parts.append(("Your instructions (~/.forge/" + filename + ")", personal))
    project = _find_upwards(Path(cwd).resolve(), (filename, *FALLBACK_FILES))
    if project and project.resolve() != personal.resolve():
        parts.append((f"Project instructions ({project.name})", project))

    sections = []
    for title, path in parts:
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text:
            continue
        if len(text) > MAX_INSTRUCTIONS_CHARS:
            text = text[:MAX_INSTRUCTIONS_CHARS] + "\n[... truncated]"
        sections.append(f"## {title}\n{text}")
    return "\n\n".join(sections)


def build_system_prompt(extra: str = "", cwd: str | None = None, instructions: str = "") -> str:
    """
    Build the system prompt injected on every API call.
    `extra` carries role-specific guidance; `cwd` is the workspace the tools
    operate in (defaults to the process working directory).
    """
    lines = [
        "You are Jarvis, Eli's AI assistant. You run on Forge, the agent harness Eli built: "
        "Forge is the software, Jarvis is you. If asked your name, say Jarvis.",
        "",
        "## Environment",
        f"Date : {datetime.now().strftime('%Y-%m-%d')}",
        f"Working directory : {cwd or os.getcwd()}",
        "",
        "## Behavior rules",
        "- Use the available tools to accomplish tasks. Never fabricate results.",
        "- For multi-step tasks, decompose into steps and execute them in order.",
        "- When reading or writing files always use the file tools, not bash redirection.",
        "- To change part of an existing file use edit_file rather than rewriting it.",
        "- Be concise. Explain what you did, not what you are about to do.",
    ]

    if extra:
        lines += ["", extra]
    if instructions:
        lines += ["", "Follow these standing instructions from the user and the project:", "", instructions]

    return "\n".join(lines)
