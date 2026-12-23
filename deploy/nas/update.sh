#!/usr/bin/env bash
# Keep the Forge engine on the NAS up to date with GitHub, with no one at the keyboard.
#
# Run it on a schedule (Unraid's User Scripts plugin, "Custom" schedule
# */15 * * * *). Each run:
#   1. fetches the branch (dev by default) and stops if nothing is new;
#   2. waits for a later run if Jarvis is in the middle of answering someone;
#   3. fast-forwards the checkout (it never merges, rebases or discards edits);
#   4. builds the new image while the old container keeps running;
#   5. restarts the container and checks /api/health;
#   6. if the build or the health check fails, goes back to the commit that
#      was running and brings that back up.
#
# Options:  --dry-run  say what would happen and change nothing
#           --force    rebuild even if nothing is new (still waits while Jarvis is busy)
# Settings (environment): FORGE_BRANCH (dev), FORGE_REMOTE (origin),
#   FORGE_HEALTH_URL (http://localhost:8787/api/health), FORGE_HEALTH_WAIT (90 seconds),
#   FORGE_UPDATE_LOG (deploy/nas/data/update.log).
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
BRANCH="${FORGE_BRANCH:-dev}"
REMOTE="${FORGE_REMOTE:-origin}"
HEALTH_URL="${FORGE_HEALTH_URL:-http://localhost:8787/api/health}"
INFO_URL="${HEALTH_URL%/health}/info"
HEALTH_WAIT="${FORGE_HEALTH_WAIT:-90}"
LOG="${FORGE_UPDATE_LOG:-$HERE/data/update.log}"
LOCK="${FORGE_UPDATE_LOCK:-/tmp/forge-update.lock}"

DRY=0; FORCE=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --force)   FORCE=1 ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

mkdir -p "$(dirname "$LOG")"
log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" | tee -a "$LOG"; }

# One run at a time.
exec 9>"$LOCK"
if ! flock -n 9; then
  log "another update is already running; skipping"
  exit 0
fi

cd "$REPO" || { log "can't open $REPO"; exit 1; }

compose() { (cd "$HERE" && docker compose "$@"); }

healthy() {
  local waited=0
  while (( waited < HEALTH_WAIT )); do
    if curl -fsS --max-time 5 "$HEALTH_URL" 2>/dev/null | grep -q '"ok": *true'; then
      return 0
    fi
    sleep 3; waited=$((waited + 3))
  done
  return 1
}

# True when Jarvis is answering someone right now. Needs the server token
# from .env; without it the check is skipped and the update goes ahead.
busy() {
  local token="${FORGE_SERVER_TOKEN:-}"
  if [[ -z "$token" && -f "$HERE/.env" ]]; then
    token="$(sed -n 's/^FORGE_SERVER_TOKEN=//p' "$HERE/.env" | tail -n1 | tr -d '\r"'"'")"
  fi
  [[ -n "$token" ]] || return 1
  local info
  info="$(curl -fsS --max-time 5 -H "Authorization: Bearer $token" "$INFO_URL" 2>/dev/null)" || return 1
  local live
  live="$(printf '%s' "$info" | sed -n 's/.*"live_sessions": *\([0-9][0-9]*\).*/\1/p')"
  [[ -n "$live" && "$live" -gt 0 ]]
}

current="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$current" != "$BRANCH" ]]; then
  log "the NAS checkout is on '$current', not '$BRANCH'; leaving it alone"
  exit 1
fi
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  log "the NAS checkout has local edits; leaving it alone (git status to see them)"
  exit 1
fi

if ! git fetch --quiet "$REMOTE" "$BRANCH"; then
  log "couldn't reach GitHub; will try next time"
  exit 1
fi

before="$(git rev-parse HEAD)"
target="$(git rev-parse FETCH_HEAD)"

if [[ "$before" == "$target" && $FORCE -eq 0 ]]; then
  exit 0   # nothing new; stay quiet so the log only shows real updates
fi
if ! git merge-base --is-ancestor "$before" "$target"; then
  log "$BRANCH on GitHub doesn't build on what's running ($(git rev-parse --short "$before")); leaving it alone"
  exit 1
fi

if busy; then
  log "Jarvis is answering someone; will update next time"
  exit 0
fi

changes="$(git log --oneline "$before..$target" | head -n 20)"
if (( DRY )); then
  log "dry run: would update $(git rev-parse --short "$before") -> $(git rev-parse --short "$target")"
  [[ -n "$changes" ]] && printf '%s\n' "$changes"
  exit 0
fi

log "updating $(git rev-parse --short "$before") -> $(git rev-parse --short "$target")"
[[ -n "$changes" ]] && printf '%s\n' "$changes" | sed 's/^/    /' | tee -a "$LOG"

rollback() {
  log "$1; going back to $(git rev-parse --short "$before")"
  git reset --quiet --keep "$before"
  if compose build >>"$LOG" 2>&1 && compose up -d >>"$LOG" 2>&1 && healthy; then
    log "rolled back; Jarvis is running $(git rev-parse --short "$before") again"
  else
    log "ROLLBACK FAILED: Jarvis may be down. On the NAS: cd $HERE && docker compose up -d --build"
  fi
  exit 1
}

git merge --quiet --ff-only "$target" || { log "fast-forward failed; nothing changed"; exit 1; }

# Build first, so the old container keeps serving while this runs.
compose build >>"$LOG" 2>&1 || rollback "the new version didn't build"
compose up -d >>"$LOG" 2>&1 || rollback "the new container didn't start"
healthy || rollback "the new version didn't pass its health check within ${HEALTH_WAIT}s"

log "done; Jarvis is running $(git rev-parse --short HEAD)"
