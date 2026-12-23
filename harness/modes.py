"""
Approval modes: how much Forge may do before it asks.

  full  default. Everything runs, except security and admin steps (sudo,
        firewall, users, disks, SSH keys, secrets files, force pushes ...),
        which ask first. With nobody to ask (server, `forge exec`) they are
        refused with a message the model passes on.
  ask   asks before every command and every file change.
  read  read-only: commands and file changes are refused.

The checks are a safety net for honest mistakes, not a sandbox: a determined
command can always be written so a pattern misses it.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

MODES = ("full", "ask", "read")

# Tools that change nothing. Everything else counts as a change.
READ_ONLY_TOOLS = {
    "read_file", "memory_read", "memory_search", "memory_list",
    "plan_task", "spawn_agent", "web_search", "web_fetch",
}

_ADMIN_COMMANDS: list[tuple[str, str]] = [
    (r"\b(sudo|doas)\b|(^|[;&|]\s*)su(\s|$)", "runs as another user (sudo)"),
    (r"\b(systemctl|service|launchctl)\s+(\S+\s+)?(stop|start|restart|disable|enable|mask|unload|load)\b",
     "starts or stops a system service"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", "shuts down or restarts the machine"),
    (r"\b(mkfs(\.\w+)?|fdisk|parted|wipefs|diskutil)\b|\bdd\b[^|;&]*\bof=/dev/", "changes a disk"),
    (r"\b(iptables|ip6tables|nft|ufw|firewall-cmd|pfctl)\b", "changes the firewall"),
    (r"\btailscale\s+(up|down|logout|set|serve|funnel|login)\b", "changes Tailscale"),
    (r"\b(useradd|userdel|usermod|groupadd|groupdel|passwd|chpasswd|visudo|adduser|deluser)\b",
     "changes user accounts"),
    (r"\bchmod\b[^;&|]*\b[0-7]?777\b", "makes files writable by everyone"),
    (r"\bchown\b[^;&|]*\s/(etc|usr|bin|boot|var|root)\b", "changes ownership of system files"),
    (r"\brm\s+(-[a-zA-Z]*\s+)*(/|~|\$HOME|/\*|~/\*|/home|/etc|/usr|/var|/boot|/mnt)(\s|$)",
     "deletes a system or home folder"),
    (r"\b(curl|wget)\b[^|;&]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", "runs a script straight from the internet"),
    (r"\bgit\s+push\b[^;&|]*(--force\b|--force-with-lease\b|\s-f\b|\s\+\S)", "force-pushes git history"),
    (r"\bdocker\s+(system\s+prune|volume\s+(rm|prune)|image\s+prune\s+-a)", "deletes Docker data"),
    (r"\bcrontab\b", "changes scheduled jobs (cron)"),
    (r"(>|\btee\b[^|;&]*)\s*/etc/", "writes to system settings in /etc"),
    (r"\b(security|keychain|secret-tool|pass)\s+(find|show|dump|delete|add)", "reads or changes a password store"),
]

# Paths that hold keys and passwords. Reading them counts too: once a key is
# in the conversation it can end up anywhere.
_SECRET_PATH = re.compile(
    r"(^|[\s/'\"=])("
    r"\.env(\.[\w-]+)?|\.netrc|\.pgpass|\.npmrc|\.pypirc|credentials(\.json)?|"
    r"id_(rsa|ed25519|ecdsa|dsa)(\.pub)?|[\w-]+\.pem|[\w-]+\.key|authorized_keys|known_hosts|"
    r"\.ssh(/|$)|\.gnupg(/|$)|\.aws/|\.kube/config|shadow|sudoers"
    r")(\s|$|['\"/;&|])"
)
_SYSTEM_PATH = re.compile(r"^(/etc|/boot|/usr|/bin|/sbin|/lib|/var/lib|/root|/System)(/|$)")

_ADMIN_RE = [(re.compile(p, re.IGNORECASE), why) for p, why in _ADMIN_COMMANDS]


def admin_reason(name: str, inputs: dict) -> str | None:
    """Why this tool call is a security or admin step, or None if it isn't."""
    if name == "bash":
        cmd = str(inputs.get("command", ""))
        for rx, why in _ADMIN_RE:
            if rx.search(cmd):
                return why
        if _SECRET_PATH.search(cmd):
            return "touches a keys or passwords file"
        return None
    if name in ("read_file", "write_file", "edit_file"):
        path = str(inputs.get("path", ""))
        if _SECRET_PATH.search(" " + path + " "):
            return "touches a keys or passwords file"
        if name != "read_file" and _SYSTEM_PATH.search(path):
            return "changes a system file"
    return None


# (name, inputs, reason) -> allow?
AskFn = Callable[[str, dict, str], Awaitable[bool]]


@dataclass
class Decision:
    action: str          # "allow" | "ask" | "deny"
    reason: str = ""


@dataclass
class ApprovalPolicy:
    mode: str = "full"
    ask_fn: AskFn | None = None
    # Plug-in tools (harness.mcp): ones the config marks as changing nothing,
    # and ones that always need the user's OK.
    extra_read_only: frozenset[str] = frozenset()
    always_ask: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"approval mode must be one of {', '.join(MODES)}, not {self.mode!r}")

    def decide(self, name: str, inputs: dict) -> Decision:
        changes = name not in READ_ONLY_TOOLS and name not in self.extra_read_only
        admin = admin_reason(name, inputs)
        if name in self.always_ask and not admin:
            admin = "is a plug-in step the config says always needs your OK"
        if self.mode == "read" and changes:
            return Decision("deny", "Forge is in read-only mode (/mode full to allow changes)")
        if admin:
            return Decision("ask", admin)
        if self.mode == "ask" and changes:
            return Decision("ask", "makes a change, and this chat is in ask mode")
        return Decision("allow")

    async def check(self, name: str, inputs: dict) -> str | None:
        """None to run the tool, or the message to return instead of running it."""
        d = self.decide(name, inputs)
        if d.action == "allow":
            return None
        if d.action == "ask" and self.ask_fn is not None:
            if await self.ask_fn(name, inputs, d.reason):
                return None
            return f"[cancelled] the user said no to {name} ({d.reason})"
        if d.action == "ask":
            return (f"[needs approval] {name} was not run: it {d.reason}, and security or admin "
                    "steps need the user's OK. Tell the user exactly what you wanted to run and why, "
                    "so they can run it themselves or approve it in an interactive session.")
        return f"[denied] {d.reason}"
