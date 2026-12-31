#!/usr/bin/env bash
# autodeploy.sh: deploy what has landed on swf-epicprod main since the last
# deployed commit (docs/AUTODEPLOY.md). Run on swf-testbed by the host-side
# main poller; safe to run by hand on the trusted main checkout.
#
# Pulls the dev tree, takes the changed paths since the recorded deployed
# commit, asks autodeploy-choose.sh which deploy they need, refuses when a
# tree the deploy ships from is dirty or unpushed, deploys, checks every
# changed package file against the deployed copy, and records the commit.
# Any refusal or failure exits nonzero; the poller reports it on GitHub.
set -euo pipefail

GH=/data/wenauseic/github
REPO=$GH/swf-epicprod
MONITOR=$GH/swf-monitor
SHARED=/opt/swf-monitor/shared
STATE=$SHARED/epicprod-deployed-commit
LOG=$SHARED/logs/epicprod-autodeploy.log
REASON=$SHARED/epicprod-autodeploy-reason   # the poller puts it in the commit status
# Trees the deploys ship from: lightweight syncs swf-monitor, swf-epicprod and
# snapper-ai from the dev trees; the full deploy freezes swf-epicprod,
# snapper-ai, site-canary and swf-common-lib into the release.
TREES=(swf-epicprod swf-monitor snapper-ai site-canary swf-common-lib)

log() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }
summary() { [[ -n "${GITHUB_STEP_SUMMARY:-}" ]] && echo "$*" >> "$GITHUB_STEP_SUMMARY" || true; }
# Whether the pcs models in the dev tree differ from its migrations: exits 0
# when they agree, nonzero with Django's list of the missing changes.
schema_check() (
    set +eu
    source "$GH/swf-testbed/.venv/bin/activate"
    source "$HOME/.env"
    cd "$MONITOR/src" || exit 1
    PYTHONPATH="$REPO" "$VIRTUAL_ENV/bin/python" manage.py makemigrations pcs --check --dry-run 2>&1
)
fail() { log "REFUSED: $*"; summary "**Not deployed:** $*"; echo "$*" > "$REASON"; exit 1; }

# Reuse the host poller's inherited lock; a manual invocation opens its own.
if [[ ! /proc/$$/fd/9 -ef "$SHARED/epicprod-autodeploy.lock" ]]; then
    exec 9>"$SHARED/epicprod-autodeploy.lock"
fi
flock 9

[[ -s "$STATE" ]] || fail "no deployed-commit record at $STATE"
last=$(<"$STATE")

[[ -z "$(git -C "$REPO" status --porcelain)" ]] || \
    fail "swf-epicprod dev tree has uncommitted changes; a session is mid-edit"
git -C "$REPO" pull -q --ff-only || fail "swf-epicprod pull --ff-only failed"
head=$(git -C "$REPO" rev-parse HEAD)

if [[ "$head" == "$last" ]]; then
    log "nothing to deploy: $head already deployed"
    summary "Nothing to deploy: \`${head:0:7}\` is already live."
    exit 0
fi

py=/opt/swf-monitor/current/.venv/bin/python
pcs_dir=$(cd / && $py -c "import pcs, os; print(os.path.dirname(pcs.__file__))")

# A model or migration file whose deployed copy equals main has been deployed
# by hand; it does not hold what was merged after it.
changed=
while IFS= read -r p; do
    case "$p" in
        pcs/migrations/*|pcs/models.py)
            if cmp -s "$REPO/$p" "$pcs_dir/${p#pcs/}"; then
                log "already deployed by hand: $p"
                continue
            fi ;;
    esac
    changed+="$p"$'\n'
done < <(git -C "$REPO" diff --name-only "$last" "$head")
changed=${changed%$'\n'}
verdict=$(echo "$changed" | bash "$REPO/scripts/autodeploy-choose.sh")
kind=${verdict%% *}
log "range ${last:0:7}..${head:0:7}: $verdict ($(echo "$changed" | wc -l) paths)"

if [[ "$kind" == stop ]]; then
    fail "a pcs migration deploys only by hand, on explicit approval: $(echo "$changed" | grep '^pcs/migrations/' | xargs)"
fi
if grep -qx 'pcs/models.py' <<< "$changed"; then
    if report=$(schema_check); then
        log "pcs/models.py: database schema unchanged"
    elif grep -q "^Migrations for 'pcs'" <<< "$report"; then
        fail "pcs/models.py changes the database schema and has no migration: $(grep -E '^ +[-+~] ' <<< "$report" | xargs -d '\n' | tr -s ' ')"
    else
        log "schema check: $(tail -1 <<< "$report")"
        fail "the schema check of pcs/models.py did not run; see the autodeploy log"
    fi
fi
if [[ "$kind" == none ]]; then
    echo "$head" > "$STATE"
    log "no deploy needed; recorded ${head:0:7}"
    summary "No deploy needed for \`${last:0:7}..${head:0:7}\` (docs, tests or files not shipped by the deploy)."
    exit 0
fi

for t in "${TREES[@]}"; do
    [[ -z "$(git -C "$GH/$t" status --porcelain)" ]] || fail "$t has uncommitted changes"
    ahead=$(git -C "$GH/$t" rev-list --count '@{u}..HEAD' 2>/dev/null || echo 0)
    [[ "$ahead" == 0 ]] || fail "$t has $ahead unpushed commit(s)"
done

case "$kind" in
    ui|mcp)
        flags=(--ui)
        [[ "$kind" == mcp ]] && flags+=(--mcp)
        [[ "$verdict" == *static* ]] && flags+=(--static)
        log "lightweight deploy ${flags[*]}"
        sudo -n "$MONITOR/deploy-lightweight-ui-mcp.sh" "${flags[@]}" 2>&1 | tee -a "$LOG" \
            || fail "lightweight deploy exited nonzero"
        ;;
    full)
        branch=$(git -C "$MONITOR" branch --show-current)
        # The production agent restarts when its work in flight is done, unless
        # a commit in the range carries the line "Deploy: urgent".
        wait=(--wait)
        if grep -qix 'Deploy: urgent' <<< "$(git -C "$REPO" log --format=%B "$last..$head")"; then wait=(); fi
        log "full deploy${wait[*]:+ ${wait[*]}}, swf-monitor branch $branch"
        sudo -n bash "$MONITOR/deploy-swf-monitor.sh" "${wait[@]}" branch "$branch" 2>&1 | tee -a "$LOG" \
            || fail "full deploy exited nonzero"
        ;;
esac

# The deployed copy of every changed package file must match the deployed
# commit; the dev tree may have moved on while the deploy waited.
pcs_dir=$($py -c "import pcs, os; print(os.path.dirname(pcs.__file__))")
ep_dir=$($py -c "import swf_epicprod, os; print(os.path.dirname(swf_epicprod.__file__))")
mismatch=()
while IFS= read -r p; do
    case "$p" in
        pcs/*/tests/*|swf_epicprod/*/tests/*|pcs/migrations/*) continue ;;
        pcs/*) target=$pcs_dir/${p#pcs/} ;;
        swf_epicprod/*) target=$ep_dir/${p#swf_epicprod/} ;;
        *) continue ;;
    esac
    git -C "$REPO" show "$head:$p" | cmp -s - "$target" || mismatch+=("$p")
done < <(git -C "$REPO" diff --name-only --diff-filter=d "$last" "$head")
(( ${#mismatch[@]} == 0 )) || fail "deployed copy differs from main for: ${mismatch[*]}"

status=$(curl -k -s -o /dev/null -w '%{http_code}' https://pandaserver02.sdcc.bnl.gov/swf-monitor/api/ || echo 000)
[[ "$status" == 200 ]] || fail "monitor health check answered HTTP $status after the deploy"

echo "$head" > "$STATE"
log "deployed ${last:0:7}..${head:0:7} ($kind); files verified; health 200"
summary "**Deployed** \`${last:0:7}..${head:0:7}\` by a **$kind** deploy; changed files verified in the live release."
