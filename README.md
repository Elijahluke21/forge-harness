# Forge

Forge is the harness; Jarvis is the AI. Forge runs agents on the models the
Orin serves through LiteLLM, from a terminal today and a web app next.

## Terminal

    forge                       chat in this folder
    forge -c                    continue the last chat in this folder
    forge resume [id]           continue a saved chat
    forge --mode ask            start in another approval mode
    forge exec "task" [--json]  one task, no questions; answer on stdout
    forge run "goal" --checks checks.yaml   work until the checks pass
    forge doctor                check the connection to the model server

In the chat: `/mode`, `/plan <goal>`, `/diff`, `/sessions`, `/resume <id>`,
`/init`, and `/help` for the rest.

## Approval modes

- **full** (default): runs everything except security and admin steps
  (sudo, services, firewall, Tailscale, users, disks, SSH keys and `.env`
  files, force pushes, cron), which ask first. With nobody to ask
  (`forge exec`, the server) those steps are refused and Forge says what it
  needed.
- **ask**: confirms every command and file change.
- **read**: read-only.

## Project instructions

Forge reads `FORGE.md` from the project (or the nearest parent up to the git
root; `AGENTS.md` or `CLAUDE.md` if there is no `FORGE.md`) and
`~/.forge/FORGE.md` for rules that apply everywhere. `/init` creates one.

## Engine server

`forge serve` runs the engine that terminals and the web app connect to;
`forge sessions`, `forge attach <id>` and `forge send <id|new> "text"` talk to
it. See `deploy/nas/README.md` to run it on the NAS, and
`examples/orin/config.yaml` for the Orin settings.
