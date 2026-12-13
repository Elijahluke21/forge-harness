"""
Projects (phase 5).

A project is a folder under `projects_dir` with its own FORGE.md
instructions. A session started in a project works in that folder and reads
its FORGE.md (see harness.prompt.load_project_instructions).

Templates live in harness/templates/<name>/; a template is copied into the
new folder, with `{name}` in its files replaced by the project's name.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

TEMPLATES_DIR = Path(__file__).parent / "templates"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$")
MAX_INSTRUCTIONS = 64_000


class ProjectError(ValueError):
    pass


def templates() -> list[str]:
    return sorted(p.name for p in TEMPLATES_DIR.iterdir() if p.is_dir()) if TEMPLATES_DIR.is_dir() else []


def _root(projects_dir: str | Path) -> Path:
    return Path(projects_dir).expanduser()


def check_name(name: str) -> str:
    name = " ".join(str(name).split())
    if not NAME_RE.match(name) or name.endswith(".") or ".." in name:
        raise ProjectError("a project name is 1 to 64 letters, numbers, spaces, dots, dashes or underscores")
    return name


def project_path(projects_dir: str | Path, name: str) -> Path:
    """The folder for `name`, refusing anything that would leave projects_dir."""
    root = _root(projects_dir).resolve()
    path = (root / check_name(name)).resolve()
    if path.parent != root:
        raise ProjectError("a project must be a folder directly inside the projects folder")
    return path


def _describe(path: Path, instructions_file: str) -> dict:
    instr = path / instructions_file
    return {
        "name": path.name,
        "path": str(path),
        "has_instructions": instr.is_file(),
        "updated": path.stat().st_mtime,
    }


def list_projects(projects_dir: str | Path, instructions_file: str = "FORGE.md") -> list[dict]:
    root = _root(projects_dir)
    if not root.is_dir():
        return []
    out = [_describe(p, instructions_file) for p in root.iterdir()
           if p.is_dir() and not p.name.startswith(".") and NAME_RE.match(p.name)]
    return sorted(out, key=lambda p: p["name"].lower())


def get_project(projects_dir: str | Path, name: str, instructions_file: str = "FORGE.md") -> dict:
    path = project_path(projects_dir, name)
    if not path.is_dir():
        raise KeyError(name)
    return _describe(path, instructions_file)


def create_project(projects_dir: str | Path, name: str, template: str = "blank",
                   instructions_file: str = "FORGE.md") -> dict:
    name = check_name(name)
    if template not in templates():
        raise ProjectError(f"no template {template!r}; choose one of {', '.join(templates())}")
    root = _root(projects_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = project_path(root, name)
    if path.exists():
        raise ProjectError(f"a project called {name!r} already exists")
    src = TEMPLATES_DIR / template
    shutil.copytree(src, path)
    for f in path.rglob("*"):
        if f.is_file() and f.suffix in (".md", ".txt"):
            f.write_text(f.read_text(encoding="utf-8").replace("{name}", name), encoding="utf-8")
    if (path / "FORGE.md").exists() and instructions_file != "FORGE.md":
        (path / "FORGE.md").rename(path / instructions_file)
    if template == "budget":
        for sub in ("inbox", "budget", "reports"):
            (path / sub).mkdir(exist_ok=True)
    return _describe(path, instructions_file)


def read_instructions(projects_dir: str | Path, name: str, instructions_file: str = "FORGE.md") -> str:
    path = project_path(projects_dir, name)
    if not path.is_dir():
        raise KeyError(name)
    f = path / instructions_file
    return f.read_text(encoding="utf-8") if f.is_file() else ""


def write_instructions(projects_dir: str | Path, name: str, text: str,
                       instructions_file: str = "FORGE.md") -> dict:
    path = project_path(projects_dir, name)
    if not path.is_dir():
        raise KeyError(name)
    if len(text) > MAX_INSTRUCTIONS:
        raise ProjectError(f"instructions are limited to {MAX_INSTRUCTIONS} characters")
    (path / instructions_file).write_text(text, encoding="utf-8")
    return _describe(path, instructions_file)
