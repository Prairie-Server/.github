#!/usr/bin/env bash
# Finish an upstream sync started by sync.sh (people and agents).
#
#   upstream-sync/finish.sh [worktree] [--no-push] [--force] [--no-checks]
#
# 1. Refuses while files are unmerged or conflict markers remain.
# 2. Commits the merge if it isn't yet (plain `git commit`, so both parents are recorded).
# 2b. Unless --no-checks: bumps Silo-module pins sync.sh flagged (go get), runs the rules'
#    regen_cmds (go mod tidy, contracts, web API types, lockfile) and commits what changed, then
#    runs the rules' finish_checks (the CI vet/typecheck/lint steps). A check whose tools are
#    missing exits 125 and is skipped. Failing checks stop the push like compile breaks do.
# 3. Runs the audit: conflict markers, likely compile breaks (names used but declared nowhere,
#    names declared twice), lost Prairie lines, new Silo tokens. Also runs
#    scripts/check-prairie-invariants.sh where the repo has it, and flags workflows that call
#    scripts the merge deleted.
# 4. Unless --no-push: pushes the branch, opens the PR (body from the merge stats) and posts
#    the audit as a comment. If the automation's sync/upstream-auto PR is open, the merge
#    replaces that branch (--force-with-lease) and that PR is updated instead.
#
# Likely compile breaks stop the push unless --force. They're cheap to fix now and cost a CI
# round each later.
set -euo pipefail
source "$(dirname "$0")/common.sh"

wt=.; push=1; force=0; checks=1
for arg in "$@"; do
  case $arg in
    --no-push) push=0 ;;
    --force) force=1 ;;
    --no-checks) checks=0 ;;
    -*) die "unknown flag $arg" ;;
    *) wt=$arg ;;
  esac
done
cd "$wt"
gd=$(git rev-parse --absolute-git-dir)
[ -f "$gd/prairie-sync.env" ] || die "not a sync.sh worktree (no $gd/prairie-sync.env)"
source "$gd/prairie-sync.env"

# 1. resolution complete?
unmerged=$(git diff --name-only --diff-filter=U)
[ -z "$unmerged" ] || die "still unmerged (resolve, then git add):"$'\n'"$unmerged"
# Staged is not resolved: sync.sh stages the merged tree, markers included.
markers=$(git grep -lE '^(<<<<<<<|\|\|\|\|\|\|\||>>>>>>>)( |$)' -- . ':!*.md' || true)
[ -z "$markers" ] || die "conflict markers left in:"$'\n'"$markers"

# 2. commit the merge
if [ -f "$gd/MERGE_HEAD" ]; then
  sed -i 's/\r$//' "$gd/MERGE_HEAD"   # a CRLF MERGE_HEAD makes git commit fail ("Corrupt MERGE_HEAD")
  git add -u
  msgfile=$(mktemp)
  cp "$gd/MERGE_MSG" "$msgfile"
  if [ -n "${SYNC_TRAILER:-}" ] && ! grep -qF "$SYNC_TRAILER" "$msgfile"; then printf '\n%s\n' "$SYNC_TRAILER" >> "$msgfile"; fi
  git commit --quiet -F "$msgfile"; rm -f "$msgfile"
  echo "committed merge $(git rev-parse --short HEAD)"
fi
# The newest merge whose second parent isn't already in main: a later merge of main into the sync
# branch must not be mistaken for the upstream merge.
merge=
for m in $(git log --merges --first-parent -20 --format=%H); do
  if ! git merge-base --is-ancestor "$m^2" origin/main; then merge=$m; break; fi
done
[ -n "$merge" ] || merge=$(git log --merges -1 --format=%H)
up=$(git rev-parse "$merge^2")
export SYNC_TOOL_DIR="$TOOL_DIR" SYNC_UPSTREAM="$up"   # for the rules' regen commands

# 2b. pin bumps, regenerated files, CI checks
failed_checks=()
if [ "$checks" = 1 ]; then
  # pnpm via npx when it isn't installed; regen and check commands run in child shells.
  if ! command -v pnpm >/dev/null && command -v npx >/dev/null; then pnpm() { npx --yes pnpm@10 "$@"; }; export -f pnpm; fi
  # Keep Go's parallelism (and memory) down: a full vet of the server can exhaust a small host.
  export GOFLAGS="${GOFLAGS:--p=2}"
  if [ -n "${DEP_BUMPS:-}" ] && command -v go >/dev/null; then
    for b in $DEP_BUMPS; do
      if grep -qF "${b%@*} " go.mod && ! grep -qF "${b#*@}" go.mod; then
        echo "bumping $b (upstream needs a newer ${b%@*})" >&2
        go get "$b" >/dev/null || failed_checks+=("go get $b")
      fi
    done
  fi
  mapfile -t cmds < <(rules_get "$RULES" regen_cmds)
  ran=()
  for c in "${cmds[@]}"; do
    echo "regen: $c" >&2
    # Generated files taken from upstream are rebranded, not rebuilt (protobuf descriptors break),
    # so a failed regen blocks the push like a failed check; exit 125 means the tool isn't here.
    rrc=0; bash -c "$c" >/dev/null 2>"$gd/prairie-sync-regen.log" || rrc=$?
    case $rrc in
      0) ran+=("$c") ;;
      125) echo "  skipped (tools not installed; CI regenerates)" >&2 ;;
      *) echo "  FAILED (see $gd/prairie-sync-regen.log):" >&2; tail -5 "$gd/prairie-sync-regen.log" >&2; failed_checks+=("regen: $c") ;;
    esac
  done
  if [ -n "$(git status --porcelain)" ]; then
    git add -A
    msg=(-m "Regenerate generated files after the upstream sync" -m "Ran: ${ran[*]:-nothing}${DEP_BUMPS:+. Bumped: $DEP_BUMPS}")
    [ -z "${SYNC_TRAILER:-}" ] || msg+=(-m "$SYNC_TRAILER")
    git commit --quiet "${msg[@]}"
    echo "committed regenerated files $(git rev-parse --short HEAD)"
  fi
  mapfile -t cmds < <(rules_get "$RULES" finish_checks)
  for c in "${cmds[@]}"; do
    echo "check: $c" >&2
    log="$gd/prairie-sync-check.log"; crc=0
    bash -c "$c" >"$log" 2>&1 || crc=$?
    case $crc in
      0) ;;
      125) echo "  skipped (tools not installed)" >&2 ;;
      *) echo "  FAILED:" >&2; tail -30 "$log" >&2; failed_checks+=("$c") ;;
    esac
  done
fi

# 3. audit
audit="$gd/prairie-sync-audit.json"
echo "auditing (merge $(git rev-parse --short "$merge"), upstream ${up:0:10}) ..." >&2
rc=0
python3 "$SYNC_PY" --rules "$RULES" --ours origin/main --upstream "$up" audit --result HEAD > "$audit" || rc=$?
python3 - "$audit" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
print(f"markers: {len(d['markers'])}   dangling symbols: {len(d.get('dangling_symbols', {}))}   "
      f"duplicate decls: {len(d.get('duplicate_decls', {}))}   files with lost Prairie lines: "
      f"{len(d['lost_prairie_lines'])}   new Silo tokens: {len(d['silo_tokens'])}")
print(f"dropped by resolution: {len(d.get('evil_merge_lines', {}))}   coverage gaps: "
      f"{len(d.get('coverage_gaps', {}))}   Prairie files on changed upstream: "
      f"{len(d.get('prairie_files_on_changed_upstream', {}))}   env reads past the alias: "
      f"{len(d.get('env_bypasses', {}))}")
for k, title in (("dangling_symbols", "used but declared nowhere"), ("duplicate_decls", "declared twice"),
                 ("evil_merge_lines", "dropped by resolution"), ("coverage_gaps", "not in coverage-gated tests"),
                 ("env_bypasses", "reads the environment past the alias package")):
    for n, locs in list(d.get(k, {}).items())[:40]:
        print(f"  {title}: {n}  {', '.join(locs[:2])}")
PY
echo "full report: $audit"
[ $rc = 0 ] || die "audit failed (conflict markers)"
inv=0
if [ -f scripts/check-prairie-invariants.sh ]; then
  # A CRLF checkout (core.autocrlf=true) breaks the tab-separated list; restore the committed LF bytes.
  for f in scripts/check-prairie-invariants.sh scripts/prairie-invariants.txt; do
    if [ -f "$f" ] && grep -q $'\r' "$f"; then sed -i 's/\r$//' "$f"; fi
  done
  bash scripts/check-prairie-invariants.sh || inv=$?
fi
# Workflows calling scripts that existed on Prairie main but this merge deleted (upstream removed them).
gone=$(grep -hoE '[A-Za-z0-9_./-]+\.(sh|py|mjs|js|rb|ps1)\b' .github/workflows/*.y*ml 2>/dev/null | sed 's#^\./##' | sort -u |
  while read -r p; do git cat-file -e "origin/main:$p" 2>/dev/null && ! git cat-file -e "HEAD:$p" 2>/dev/null && echo "$p"; done || true)
[ -z "$gone" ] || echo "workflows still call files this merge deleted:"$'\n'"$gone"
breaks=$(python3 -c 'import json,sys;d=json.load(open(sys.argv[1]));print(len(d.get("dangling_symbols",{}))+len(d.get("duplicate_decls",{}))+len(d.get("env_bypasses",{})))' "$audit")
[ ${#failed_checks[@]} = 0 ] || { echo "failed checks:"; printf '  %s\n' "${failed_checks[@]}"; }
if [ "$push" = 1 ] && [ "$force" = 0 ] && { [ "$breaks" != 0 ] || [ "$inv" != 0 ] || [ -n "$gone" ] || [ ${#failed_checks[@]} != 0 ]; }; then
  die "fix the likely compile breaks / environment reads / invariants / deleted workflow scripts / failed checks above, commit, and rerun (or --force if they are false positives)"
fi
[ "$push" = 1 ] || { echo "not pushing (--no-push)"; exit 0; }

# 4. push + PR + audit comment
repo="$ORG/$FORK"
body=$(mktemp)
python3 "$SYNC_PY" render pr "$MERGE_JSON" --repo "$repo" --upstream-repo "$UPSTREAM_REPO" > "$body"
[ -z "${SYNC_PR_FOOTER:-}" ] || printf '\n%s\n' "$SYNC_PR_FOOTER" >> "$body"
n=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["upstream_commits"])' "$MERGE_JSON")
title="Sync upstream $UPSTREAM_REPO ($n commits)"
# The daily automation's PR (ci.sh) is open: replace its branch with this merge instead of opening
# a second PR. Force only that bot branch, leased on the head we saw.
auto=sync/upstream-auto
pr=$(gh pr list --repo "$repo" --head "$auto" --state open --json number --jq '.[0].number // empty')
if [ -n "$pr" ]; then
  lease=$(git ls-remote origin "refs/heads/$auto" | cut -f1)
  git push --quiet --force-with-lease="refs/heads/$auto:$lease" origin "HEAD:refs/heads/$auto"
  gh pr edit "$pr" --repo "$repo" --title "$title" --body-file "$body" >/dev/null
  echo "pushed to $auto, the branch of the open automation PR #$pr, instead of opening a second sync PR"
else
  git push --quiet -u origin "HEAD:$BRANCH"
  pr=$(gh pr list --repo "$repo" --head "$BRANCH" --state open --json number --jq '.[0].number // empty')
fi
if [ -z "$pr" ]; then
  # A 502 can land after the PR was created: look for it before each retry instead of opening a second one.
  url=$(GH_RETRY_CHECK="gh pr list --repo '$repo' --head '$BRANCH' --state open --json url --jq '.[0].url // empty'"         gh_retry gh pr create --repo "$repo" --base main --head "$BRANCH" --title "$title" --body-file "$body")
  pr=${url##*/}
  echo "opened $url"
fi
rm -f "$body"
comment=$(mktemp)
python3 "$SYNC_PY" render audit "$audit" > "$comment"
gh_retry upsert_audit_comment "$repo" "$pr" "$comment"; rm -f "$comment"
echo "PR #$pr updated. Land it with \"Create a merge commit\", never squash."
