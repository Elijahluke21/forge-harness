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
  files, force pushes, cron), which ask first. In the web app the question
  shows as a card with Allow and Don't run it (unanswered after 15 minutes
  means no); from a terminal attached to the server, `forge approve <session>
  <id> yes|no`. With nobody to ask (`forge exec`, scheduled jobs) those steps
  are refused and Forge says what it needed.
- **ask**: confirms every command and file change.
- **read**: read-only.

Each chat in the web app has its own mode, picked in the header.

## Project instructions

Forge reads `FORGE.md` from the project (or the nearest parent up to the git
root; `AGENTS.md` or `CLAUDE.md` if there is no `FORGE.md`) and
`~/.forge/FORGE.md` for rules that apply everywhere. `/init` creates one.

## Projects

A project is a folder in `projects_dir` (`/projects` on the NAS) with its own
`FORGE.md`. Make one from the web app's Projects panel (blank, or the budget
template), edit its instructions there, and start chats in it; those chats work
in its folder. `forge send new --project Budget "..."` does the same from a
terminal.

## Scheduled jobs

A job runs a prompt on a schedule, in a project, as a new chat you can read
later: `daily 07:30`, `weekdays 18:00`, `weekly sun 19:00`, `every 30 minutes`
or `every 2 hours`, in the config's `timezone` (America/Chicago by default).
Jobs run with nobody there, so admin steps are skipped. Manage them in the web
app's Jobs panel; `forge jobs` lists them and `forge jobs run <id>` runs one now.
Runs missed while the engine was off are skipped, not caught up.

## Web search

Jarvis has `web_search` (titles, addresses and snippets) and `web_fetch` (the
readable text of one page). Search goes to DuckDuckGo by default, with no key
or account. To keep searches on your own network, run a SearXNG instance and
set:

    web_search_backend: searxng
    searxng_url: http://<nas>:8080      # JSON output must be on in its settings

`web_search_backend: off` removes both tools. `web_fetch` reads only the public
internet: addresses on this machine, the home network or Tailscale are refused,
redirects included, so a page can't steer Jarvis into the NAS or the Orin.
Both tools change nothing, so they work in every approval mode.

## Plug-in tools

Any MCP (Model Context Protocol) server adds its tools to Jarvis without a
change to Forge: NAS files, Actual Budget, Home Assistant, Google and so on.
List them in the config; each tool shows up as `mcp__<server>__<tool>`.

    mcp_servers:
      - name: files                      # a server Forge starts itself
        command: ["npx", "-y", "@modelcontextprotocol/server-filesystem", "/projects"]
        read_only: [read_file, list_directory, search_files]
      - name: budget                     # a server already running (streamable HTTP)
        url: https://nas.example.ts.net:5008/mcp
        headers_from_env: {Authorization: FORGE_BUDGET_AUTH}
        tools: [get_month, list_categories]   # only these (default: all)
        ask: [import_transactions]            # always ask first
        workers: true                         # sub-agents get them too

Keys stay out of the config: `env_from` and `headers_from_env` name
environment variables. Plug-in tools follow the approval mode like Forge's
own: anything not in `read_only` counts as a change, and tools in `ask` wait
for your OK in every mode (in scheduled jobs they're refused). A server that
won't start is skipped; `GET /api/plugins` shows each one's status and tools.
Servers start once with `forge serve` (or the terminal command) and are
shared by every chat.

## Scorecards

A scorecard is a fixed set of real questions with the answers you trust, used
to check whether a project is ready to replace the tool you use today (the
budget chat first). Put `scorecard.yaml` in the project folder (the budget
template ships `scorecard.example.yaml`). Each question runs in a fresh
unattended chat in the project; an answer passes when it has every
`must_include` phrase, none of the `must_not_include` ones, and the grading
model (the `verifier` role) agrees it matches `expect`.

Run one from the Projects panel's Score button, from `forge score <project>`
(`--show` for past results), or on a schedule as a job of kind `scorecard`
(the Jobs panel's "Run this project's scorecard" box). Reports land in the
project's `scores/` folder, with one line per run in `scores/history.jsonl`.

## Web app

`web/` is the Jarvis web app (React): chats, tool calls with diffs, stop,
approvals, projects, scheduled jobs,
push-to-talk, hands-free listening for a wake word you choose, and answers
read aloud in a voice you pick (Kokoro's British voices first). Speech goes
through the gateway's `stt` and `tts` models on the Orin.

    cd web && npm install && npm run build   # then `forge serve` hosts it at /
    cd web && npm run dev                    # live-reload against a local forge serve

### Files and photos

The 📎 button attaches files (up to 10, 25 MB each) to a message. They're saved
in the chat's folder under `uploads/` (in a project, the project's folder) and
the message tells Jarvis where they are, so it can read text files such as CSV
exports and move them where they belong. The Orin's models read text only, so
Jarvis can't see inside a photo or a PDF yet; it's told so and asks if it needs
to know what one shows.

## Engine server

`forge serve` runs the engine that terminals and the web app connect to;
`forge sessions`, `forge attach <id>` and `forge send <id|new> "text"` talk to
it. See `deploy/nas/README.md` to run it on the NAS, and
`examples/orin/config.yaml` for the Orin settings.
