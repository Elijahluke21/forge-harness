"""
Files and photos attached in the web app.

An attachment is saved in the folder the chat works in, under `uploads/`,
and the message tells Jarvis where it is, so the usual file tools can read
it (text, CSV, JSON, code) or move it (a statement into the budget's inbox).
The Orin's models read text only for now, so for a photo Jarvis is told it
can't see the picture and should ask what it shows if that matters.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

MAX_BYTES = 25 * 1024 * 1024
UPLOADS_DIR = "uploads"
TEXT_TYPES = ("text/", "application/json", "application/xml", "application/yaml", "application/x-yaml")
TEXT_SUFFIXES = {".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".log", ".ini",
                 ".toml", ".py", ".js", ".ts", ".tsx", ".swift", ".cpp", ".h", ".hpp", ".c", ".sh", ".html", ".css"}


class UploadError(ValueError):
    pass


def safe_name(name: str) -> str:
    name = Path(str(name or "").replace("\\", "/")).name.strip()
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "file"
    stem, dot, ext = name.rpartition(".")
    if dot and len(ext) <= 10 and stem:
        return stem[:90] + "." + ext
    return name[:100]


def save(folder: str | Path, name: str, data: bytes, now: datetime | None = None) -> Path:
    if not data:
        raise UploadError("the file is empty")
    if len(data) > MAX_BYTES:
        raise UploadError(f"files are limited to {MAX_BYTES // (1024 * 1024)} MB")
    target = Path(folder) / UPLOADS_DIR
    target.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = safe_name(name)
    path = target / f"{stamp}-{base}"
    n = 2
    while path.exists():
        path = target / f"{stamp}-{n}-{base}"
        n += 1
    path.write_bytes(data)
    return path


def kind(name: str, content_type: str) -> str:
    ct = (content_type or "").lower()
    if ct.startswith("image/") or Path(name).suffix.lower() in {".jpg", ".jpeg", ".png", ".heic", ".gif", ".webp"}:
        return "image"
    if ct.startswith(TEXT_TYPES) or Path(name).suffix.lower() in TEXT_SUFFIXES:
        return "text"
    return "other"


def _size(n: int) -> str:
    return f"{n} bytes" if n < 1024 else f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def note(files: list[dict]) -> str:
    """The lines added to a message that has attachments."""
    lines = ["Attached files (saved in this chat's folder):"]
    for f in files:
        line = f"- `{f['path']}` ({f.get('type') or 'unknown type'}, {_size(int(f.get('size', 0)))})"
        k = kind(f["path"], f.get("type", ""))
        if k == "image":
            line += ": a photo. You can't see images yet, so ask what it shows if that matters."
        elif k == "other":
            line += ": not plain text, so read_file may not show its contents."
        lines.append(line)
    return "\n".join(lines)
