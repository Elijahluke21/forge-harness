"""The NAS self-update script: fast-forward only, wait while busy, roll back on failure.

Runs the real deploy/nas/update.sh against a throwaway git remote, with fake
`docker` and `curl` on PATH, so nothing here touches Docker or the network.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "nas" / "update.sh"

pytestmark = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("git") and shutil.which("flock")),
                                reason="needs bash, git and flock")

FAKE_DOCKER = """#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_STATE/docker.log"
if [[ "$2" == "build" ]]; then
  head="$(git -C "$FAKE_REPO" rev-parse HEAD)"
  if [[ -f "$FAKE_STATE/bad_build" && "$(cat "$FAKE_STATE/bad_build")" == "$head" ]]; then exit 1; fi
  echo "$head" > "$FAKE_STATE/built"
fi
exit 0
"""

FAKE_CURL = """#!/usr/bin/env bash
url="${@: -1}"
if [[ "$url" == */info ]]; then echo "{\\"live_sessions\\":${FAKE_LIVE:-0}}"; exit 0; fi
built="$(cat "$FAKE_STATE/built" 2>/dev/null)"
if [[ -f "$FAKE_STATE/bad_health" && "$(cat "$FAKE_STATE/bad_health")" == "$built" ]]; then exit 22; fi
echo '{"ok":true,"version":"test"}'
"""


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def nas(tmp_path):
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(remote))
    seed = tmp_path / "seed"
    _git(tmp_path, "clone", "-q", str(remote), str(seed))
    _git(seed, "checkout", "-q", "-b", "dev")
    (seed / "deploy" / "nas").mkdir(parents=True)
    shutil.copy(SCRIPT, seed / "deploy" / "nas" / "update.sh")
    (seed / "deploy" / "nas" / "docker-compose.yml").write_text("services: {}\n")
    (seed / "app.txt").write_text("v1\n")
    for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "v1"],
                 ["push", "-q", "origin", "dev"]):
        _git(seed, *args)
    repo = tmp_path / "nas"
    _git(tmp_path, "clone", "-q", "-b", "dev", str(remote), str(repo))
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    bin_dir.mkdir(); state.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("curl", FAKE_CURL), ("sleep", "#!/bin/sh\nexit 0\n")):
        (bin_dir / name).write_text(body); (bin_dir / name).chmod(0o755)
    (state / "built").write_text(_git(repo, "rev-parse", "HEAD") + "\n")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_STATE": str(state),
           "FAKE_REPO": str(repo), "FORGE_HEALTH_WAIT": "6", "FORGE_SERVER_TOKEN": "tok",
           "FORGE_UPDATE_LOCK": str(tmp_path / "lock"), "FORGE_UPDATE_LOG": str(state / "update.log")}

    class Nas:
        def push(self, text):
            (seed / "app.txt").write_text(text)
            _git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", text.strip())
            _git(seed, "push", "-q", "origin", "dev")
            return _git(seed, "rev-parse", "HEAD")

        def run(self, *args, **extra_env):
            return subprocess.run(["bash", str(repo / "deploy" / "nas" / "update.sh"), *args],
                                  env={**env, **extra_env}, capture_output=True, text=True)

        head = property(lambda self: _git(repo, "rev-parse", "HEAD"))
        docker = property(lambda self: (state / "docker.log").read_text() if (state / "docker.log").exists() else "")
        built = property(lambda self: (state / "built").read_text().strip())
        log = property(lambda self: (state / "update.log").read_text() if (state / "update.log").exists() else "")

    n = Nas()
    n.repo, n.state = repo, state
    return n


def test_nothing_new_does_nothing(nas):
    r = nas.run()
    assert r.returncode == 0 and nas.docker == "" and nas.log == ""


def test_new_commit_is_built_and_started(nas):
    new = nas.push("v2\n")
    r = nas.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert nas.head == new and nas.built == new
    assert nas.docker.splitlines() == ["docker compose build", "docker compose up -d"]
    assert "done; Jarvis is running" in nas.log


def test_dry_run_changes_nothing(nas):
    before = nas.head
    nas.push("v2\n")
    r = nas.run("--dry-run")
    assert r.returncode == 0 and "would update" in r.stdout
    assert nas.head == before and nas.docker == ""


def test_waits_while_jarvis_is_busy(nas):
    before = nas.head
    nas.push("v2\n")
    r = nas.run(FAKE_LIVE="1")
    assert r.returncode == 0 and nas.head == before and nas.docker == ""
    assert "answering someone" in nas.log


def test_failed_health_check_rolls_back(nas):
    before = nas.head
    bad = nas.push("v2\n")
    (nas.state / "bad_health").write_text(bad)
    r = nas.run()
    assert r.returncode == 1
    assert nas.head == before and nas.built == before
    assert "rolled back" in nas.log


def test_failed_build_rolls_back(nas):
    before = nas.head
    bad = nas.push("v2\n")
    (nas.state / "bad_build").write_text(bad)
    r = nas.run()
    assert r.returncode == 1 and nas.head == before
    assert "didn't build" in nas.log and "rolled back" in nas.log


def test_local_edits_are_left_alone(nas):
    nas.push("v2\n")
    (nas.repo / "app.txt").write_text("edited on the NAS\n")
    r = nas.run()
    assert r.returncode == 1 and "local edits" in nas.log and nas.docker == ""
    assert (nas.repo / "app.txt").read_text() == "edited on the NAS\n"


def test_rewritten_history_is_left_alone(nas):
    before = nas.head
    _git(nas.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "nas only")
    nas.push("v2\n")
    r = nas.run()
    assert r.returncode == 1 and "doesn't build on" in nas.log and nas.docker == ""
    assert nas.head != before   # the NAS-only commit is still there
