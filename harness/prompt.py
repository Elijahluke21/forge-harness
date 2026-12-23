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


MAX_PROFILE_CHARS = 4_000


def load_profile(path: str | os.PathLike) -> str:
    """What the person wrote about themselves, or "" if there's nothing."""
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    return text[:MAX_PROFILE_CHARS]


def save_profile(path: str | os.PathLike, text: str) -> str:
    """Write the profile atomically and return what was saved."""
    text = str(text).strip()
    if len(text) > MAX_PROFILE_CHARS:
        raise ValueError(f"the profile is limited to {MAX_PROFILE_CHARS} characters")
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text + ("\n" if text else ""), encoding="utf-8")
    tmp.replace(p)
    return text


def about_user(name: str = "", profile: str = "") -> str:
    """The prompt section that says who Jarvis is talking to."""
    lines = ["## Who you're talking to"]
    if name:
        lines.append(f"You're talking with {name}. Speak to them as \"you\", not in the third person, "
                     f"and don't offer to pass things on to {name}: they're the one reading.")
    else:
        lines.append("You're talking with the person who runs this Forge. Speak to them as \"you\".")
    lines.append("When they tell you something worth keeping, save it with memory_write right away "
                 "(tag lasting facts about them \"pinned\") and say in a few words what you saved. "
                 "When they ask you to forget something, use memory_delete.")
    if profile:
        lines += ["", "What they've told you about themselves:", profile]
    return "\n".join(lines)


def build_system_prompt(extra: str = "", cwd: str | None = None, instructions: str = "",
                        user: str = "") -> str:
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

    if user:
        lines += ["", user]
    if extra:
        lines += ["", extra]
    if instructions:
        lines += ["", "Follow these standing instructions from the user and the project:", "", instructions]

    return "\n".join(lines)
