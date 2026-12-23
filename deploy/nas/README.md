# Running the Forge engine on the NAS

The engine (`forge serve`) runs in a container on the NAS, which is always on
and already on Tailscale. The Orin stays the model box; the terminal and the
web app talk to the engine.

1. Copy this repo to the NAS (or `git clone` it there).
2. In `deploy/nas/`, make `data/config.yaml` from `examples/orin/config.yaml`.
   Set `base_url` to however the NAS reaches LiteLLM on the Orin, port 4000.
3. Make `deploy/nas/.env` with two lines, and keep it off GitHub:

       FORGE_API_KEY=<the LiteLLM key from the Orin>
       FORGE_SERVER_TOKEN=<any long random string, for the web app and terminals>

4. Point the projects volume in `docker-compose.yml` at the share that holds
   your projects and repos.
5. `docker compose up -d --build`, then on the NAS check
   `curl http://localhost:8787/api/health`.
6. Share it on the tailnet with Tailscale Serve:

       tailscale serve --bg --https=8443 http://localhost:8787

**Updating by hand.** To pick up new changes, run this in the repo folder on the NAS:

    git pull && cd deploy/nas && docker compose up -d --build

Then reload the Jarvis page on each device.

**Updating on its own.** `update.sh` checks GitHub and redeploys when `dev`
has something new, so anything merged into `dev` goes live within about 15
minutes. It only fast-forwards, so it never touches edits made on the NAS.
It waits while Jarvis is answering someone, builds the new image while the
old one keeps running, and if the build or the health check fails it goes
back to the version that was running. Each update is logged to
`deploy/nas/data/update.log`.

The checkout on the NAS has to be a `git clone` on the `dev` branch. Try it
once by hand first:

    bash /mnt/user/appdata/forge-harness/deploy/nas/update.sh --dry-run

Then schedule it with Unraid's User Scripts plugin (Settings > User Scripts):
add a script named `forge-update` with these two lines, and set its schedule
to Custom, `*/15 * * * *`.

    #!/bin/bash
    bash /mnt/user/appdata/forge-harness/deploy/nas/update.sh

Change the path if the repo lives somewhere else. To stop updates, set the
schedule back to Disabled. `--force` rebuilds even when nothing is new.

**Tailscale only.** The container's port is bound to 127.0.0.1, so the engine
can't be reached from the home LAN or anywhere else except through Tailscale
Serve. Open the Jarvis web app at `https://<nas>.<tailnet>.ts.net:8443` from a
device on your tailnet and enter the token.

**Budget project.** In the web app, open Projects, make a project called
Budget from the budget template, open its instructions and paste in the
instructions from your budget chat. Then add a job in Jobs, for example
"Weekly budget review", `weekly sun 19:00`, project Budget, "Do the weekly
budget review." Keep account numbers and passwords out of the project.

Tailscale Serve also gives the page https, which browsers require before
they allow the microphone for voice.

From any machine on the tailnet:

    export FORGE_SERVER_TOKEN=...          # same token as the NAS
    # in ~/.forge/config.yaml: server_url: https://<nas>.<tailnet>.ts.net:8443
    forge send new "What's in my projects folder?"
    forge sessions
    forge attach <session id>
