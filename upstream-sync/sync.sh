#!/usr/bin/env bash
# Start an upstream sync locally (people and agents).
#
#   upstream-sync/sync.sh <fork> [--workdir DIR] [--batch N] [--skip-dep-check]
#     fork     e.g. prairie-server, prairie-android, prairie-plugin-metadata-tmdb
#     workdir  where clones and worktrees live (default $PRAIRIE_SYNC_DIR or ~/prairie-sync)
#     batch    conflicted files per agent batch file (default 50)
#     --skip-dep-check  merge even if upstream needs a Silo Go module (e.g. the plugin SDK)
#                       version that Prairie's fork of it hasn't synced yet
#
# Clones (or fetches) the fork with an `upstream` remote, runs the rebrand-aware merge, and:
#   up to date -> says so
#   clean      -> leaves the merge on branch sync/upstream-<date> in a worktree; run finish.sh there
#   conflicts  -> leaves an in-progress merge (MERGE_HEAD = real upstream) in the worktree, plus
#                 <workdir>/<fork>-RESOLVE-BRIEF.md and <workdir>/<fork>-batches/NN.txt for agents
#
# Env: SYNC_TRAILER  extra trailer for the merge commit (e.g. "Co-Authored-By: ...")
set -euo pipefail
source "$(dirname "$0")/common.sh"

fork=${1:-}; [ -n "$fork" ] || die "usage: sync.sh <fork> [--workdir DIR] [--batch N]"; shift
workdir=${PRAIRIE_SYNC_DIR:-$HOME/prairie-sync}; batch=50; dep_check=1
while [ $# -gt 0 ]; do
  case $1 in
    --workdir) workdir=$2; shift 2 ;;
    --batch) batch=$2; shift 2 ;;
    --skip-dep-check) dep_check=0; shift ;;
    *) die "unknown argument $1" ;;
  esac
done
mkdir -p "$workdir"; workdir=$(cd "$workdir" && pwd)
clone="$workdir/$fork"; wt="$workdir/$fork-sync"; branch="sync/upstream-$(date +%F)"
upstream=$(upstream_for "$fork"); rules=$(rules_for "$fork")
need_go_if_formatting "$rules"

# A worktree folder left from an earlier sync: clear it when nothing in it can be lost.
if [ -e "$wt" ]; then
  [ ! -d "$clone/.git" ] || git -C "$clone" worktree prune
  if [ -f "$wt/.git" ] && git -C "$wt" rev-parse --git-dir >/dev/null 2>&1; then
    # A registered worktree: remove it only if its merge is finished, clean and on origin/main.
    git -C "$clone" fetch --quiet origin
    if [ ! -f "$(git -C "$wt" rev-parse --absolute-git-dir)/MERGE_HEAD" ] &&
       [ -z "$(git -C "$wt" status --porcelain --untracked-files=no)" ] &&
       git -C "$clone" merge-base --is-ancestor "$(git -C "$wt" rev-parse HEAD)" origin/main; then
      if [ -z "$(git -C "$wt" status --porcelain)" ]; then
        echo "removing $wt: its sync is already merged into origin/main" >&2
        git -C "$clone" worktree remove --force "$wt"
      else
        # Merged, but stray untracked files (e.g. a half-done CI install): keep them aside, drop the worktree.
        stale="$wt.stale-$(date +%Y%m%d-%H%M%S)"
        echo "moving $wt to $stale: its sync is merged but it holds untracked files (check them, then delete)" >&2
        mv "$wt" "$stale" && git -C "$clone" worktree prune
      fi
    fi
  elif [ -z "$(find "$wt" -type f -print -quit)" ]; then
    echo "removing $wt: not a git worktree and holds no files (left by worktree remove)" >&2
    rm -rf "$wt"
  else
    stale="$wt.stale-$(date +%Y%m%d-%H%M%S)"
    echo "moving $wt to $stale: it is not a git worktree any more (check it for work to keep)" >&2
    mv "$wt" "$stale"
  fi
fi
[ -e "$wt" ] && die "$wt holds an unfinished sync. Finish it (finish.sh) or remove it: git -C $clone worktree remove --force $wt"
if [ ! -d "$clone/.git" ]; then
  git clone --quiet -c core.autocrlf=false -c core.eol=lf "https://github.com/$ORG/$fork" "$clone"
fi
cd "$clone"
git worktree prune   # drop worktrees whose folders were deleted, or their branches stay locked
# LF checkouts on Windows too (worktrees share this config): CRLF breaks MERGE_HEAD, the
# invariants list and gofmt.
git config core.autocrlf false
git config core.eol lf
git remote get-url upstream >/dev/null 2>&1 || git remote add upstream "https://github.com/$upstream"
# Prairie-only: gh resolves to origin (not the Silo parent) and pushes to upstream are impossible.
git config remote.origin.gh-resolved base
git remote set-url --push upstream DISABLED-prairie-only-no-push-to-silo
git fetch --quiet origin
git fetch --quiet upstream
up_head=$(upstream_head)

# Upstream can require a newer version of a Silo Go module that Prairie forks (the plugin SDK).
# Prairie's fork must have merged that version (its sync keeps upstream's commits), or the merged
# server won't build; and Prairie's pin must be bumped to a fork commit that has it.
dep_bumps=()
check_silo_deps() {
  local uorg=${upstream%%/*} umod req fork pin cache target fmain pinc
  git show "origin/main:go.mod" >/dev/null 2>&1 || return 0
  while read -r umod req; do
    [ -n "$umod" ] || continue
    fork=$(echo "prairie-${umod##*/silo-}" | tr 'A-Z' 'a-z')
    pin=$(git show origin/main:go.mod | grep -ioE "github\.com/$ORG/$fork v[^ ]+" | head -1 | awk '{print $2}')
    [ -n "$pin" ] || continue
    cache="$workdir/.dep-cache/$fork.git"
    [ -d "$cache" ] || git init --quiet --bare "$cache"
    git -C "$cache" fetch --quiet "https://github.com/$ORG/$fork" "+refs/heads/main:refs/prairie/main" || { echo "warning: can't fetch $ORG/$fork; skipping the $umod check" >&2; continue; }
    git -C "$cache" fetch --quiet "https://github.com/${umod#*/}" "+refs/heads/*:refs/silo/heads/*" "+refs/tags/*:refs/silo/tags/*" || { echo "warning: can't fetch $umod; skipping its check" >&2; continue; }
    if [[ $req =~ -[0-9]{14}-([0-9a-f]{12})$ ]]; then target=${BASH_REMATCH[1]}; else target="refs/silo/tags/${req%+incompatible}"; fi
    target=$(git -C "$cache" rev-parse --verify --quiet "$target^{commit}") || { echo "warning: $umod $req not found upstream; skipping its check" >&2; continue; }
    fmain=$(git -C "$cache" rev-parse refs/prairie/main)
    if ! git -C "$cache" merge-base --is-ancestor "$target" "$fmain"; then
      echo "upstream requires $umod $req, which $ORG/$fork main hasn't merged yet. Sync it first: $TOOL_DIR/sync.sh $fork" >&2
      [ "$dep_check" = 0 ] || die "dependency check failed (rerun with --skip-dep-check to merge anyway)"
      continue
    fi
    if [[ $pin =~ -[0-9]{14}-([0-9a-f]{12})$ ]]; then pinc=${BASH_REMATCH[1]}; else pinc="refs/prairie/main"; git -C "$cache" fetch --quiet "https://github.com/$ORG/$fork" "+refs/tags/$pin:refs/prairie/tags/$pin" 2>/dev/null && pinc="refs/prairie/tags/$pin"; fi
    if ! git -C "$cache" merge-base --is-ancestor "$target" "$pinc" 2>/dev/null; then
      local mod; mod=$(git show origin/main:go.mod | grep -ioE "github\.com/$ORG/$fork" | head -1)
      echo "Prairie pins $mod $pin, which predates upstream's $umod $req. Bump it in the worktree after resolving: go get $mod@${fmain:0:12} && go mod tidy" >&2
      dep_bumps+=("$mod@${fmain:0:12}")
    fi
  done < <(git show "$up_head:go.mod" 2>/dev/null | grep -ioE "github\.com/${uorg}/silo-[A-Za-z0-9_.-]+ v[^ ]+" | sort -u)
}
check_silo_deps

echo "merging $upstream ($up_head) into $ORG/$fork main with $(basename "$rules") ..." >&2
result="$workdir/$fork-merge.json"
trailer=(); [ -n "${SYNC_TRAILER:-}" ] && trailer=(--trailer "$SYNC_TRAILER")
python3 "$SYNC_PY" --rules "$rules" --ours origin/main --upstream "$up_head" \
  merge --branch "$branch" --worktree "$wt" --upstream-name "$upstream" "${trailer[@]}" > "$result"
status=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["status"])' "$result")

if [ "$status" = up-to-date ]; then
  echo "$ORG/$fork is up to date with $upstream."; exit 0
fi
[ "$status" = clean ] && git worktree add --quiet "$wt" "$branch"

gd=$(git -C "$wt" rev-parse --absolute-git-dir)
cat > "$gd/prairie-sync.env" <<ENV
FORK=$fork
UPSTREAM_REPO=$upstream
RULES=$rules
MERGE_JSON=$result
BRANCH=$branch
DEP_BUMPS="${dep_bumps[*]:-}"
ENV

DEP_BUMPS="${dep_bumps[*]:-}" python3 - "$result" "$workdir" "$fork" "$batch" "$wt" "$upstream" "$TOOL_DIR" <<'PY'
import json, os, sys
res, workdir, fork, batch, wt, upstream, tool = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6], sys.argv[7]
d = json.load(open(res))
au = d.get("autoresolved", {})
print(f"\n{d['upstream_commits']} upstream commits; {au.get('files_fully_resolved', 0)} files auto-resolved; "
      f"{len(d['conflicts'])} files left with real conflicts.")
if au.get("upstream_deleted_prairie_modified"):
    print(f"{len(au['upstream_deleted_prairie_modified'])} files upstream deleted that Prairie had modified (see {res}).")
for src, dst in d.get("followed_renames", {}).items():
    print(f"followed Prairie's move: {src} -> {dst} (upstream's edits land in {dst})")
if au.get("kept_prairie_tests"):
    print(f"kept {len(au['kept_prairie_tests'])} Prairie test files upstream deleted: {', '.join(au['kept_prairie_tests'][:10])}")
if d.get("skipped_images", {}).get("new"):
    new = d["skipped_images"]["new"]
    print(f"{len(new)} new upstream images not taken; add Prairie's own if merged code uses them: {', '.join(new[:10])}")
if d.get("tests_removed"):
    print(f"{len(d['tests_removed'])} test files removed beside code that stays (coverage gate risk): "
          f"{', '.join(d['tests_removed'][:10])}")
if os.environ.get("DEP_BUMPS"):
    print(f"finish.sh will bump: {os.environ['DEP_BUMPS']}")
if not d["conflicts"]:
    print(f"\nClean. Review, then run: {tool}/finish.sh {wt}")
    sys.exit()
bd = os.path.join(workdir, f"{fork}-batches")
os.makedirs(bd, exist_ok=True)
for f in os.listdir(bd):
    os.remove(os.path.join(bd, f))
cs = d["conflicts"]
n = 0
for i in range(0, len(cs), batch):
    n += 1
    open(os.path.join(bd, f"{n:02d}.txt"), "w", newline="\n").write("\n".join(cs[i:i + batch]) + "\n")
brief = open(os.path.join(tool, "RESOLVE-BRIEF.md")).read()
for k, v in {"FORK": fork, "UPSTREAM_REPO": upstream, "WORKTREE": wt, "BASE": d["rebranded_base"],
             "OURS": d["ours"], "THEIRS": d["rebranded_upstream"], "RAW_BASE": d["base"],
             "RAW_UPSTREAM": d["upstream"], "N": str(d["upstream_commits"]), "BATCH_DIR": bd}.items():
    brief = brief.replace("{{" + k + "}}", v)
bp = os.path.join(workdir, f"{fork}-RESOLVE-BRIEF.md")
open(bp, "w", encoding="utf-8", newline="\n").write(brief)
print(f"\nWorktree with the in-progress merge: {wt}")
print(f"Agent brief: {bp}")
print(f"Batches ({n}): {bd}/NN.txt  (one agent per batch; they only edit + git add their files)")
print(f"When every file is resolved: {tool}/finish.sh {wt}")
PY
