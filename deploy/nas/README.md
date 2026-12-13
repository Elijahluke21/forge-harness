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
5. `docker compose up -d --build`, then check `http://<nas>:8787/api/health`.

Open the Jarvis web app at `http://<nas>:8787` and enter the token.

**Budget project.** In the web app, open Projects, make a project called
Budget from the budget template, open its instructions and paste in the
instructions from your budget chat. Then add a job in Jobs, for example
"Weekly budget review", `weekly sun 19:00`, project Budget, "Do the weekly
budget review." Keep account numbers and passwords out of the project.

**Voice needs https.** Browsers only allow the microphone on secure pages, so
put the engine behind Tailscale Serve on the NAS (the same way Open WebUI is
served from the Orin), for example `tailscale serve --bg --https=8443 http://localhost:8787`,
then open `https://<nas>.<tailnet>.ts.net:8443`. Typing works over plain http.

From any machine on the tailnet:

    export FORGE_SERVER_TOKEN=...          # same token as the NAS
    # in ~/.forge/config.yaml: server_url: http://<nas>:8787
    forge send new "What's in my projects folder?"
    forge sessions
    forge attach <session id>
