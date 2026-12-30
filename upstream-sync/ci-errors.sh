#!/usr/bin/env bash
# Failing CI jobs on a PR's current head, with only their error lines. Saves reading whole logs.
#
#   upstream-sync/ci-errors.sh <fork> <pr> [max-lines-per-job]
#     fork  e.g. prairie-server (Prairie-Server/ is implied) or owner/repo
set -euo pipefail
source "$(dirname "$0")/common.sh"
repo=${1:?usage: ci-errors.sh <fork> <pr> [max-lines]}; pr=${2:?pr number}; max=${3:-25}
[[ $repo == */* ]] || repo="$ORG/$repo"
sha=$(gh pr view "$pr" --repo "$repo" --json headRefOid --jq .headRefOid)
echo "PR #$pr head ${sha:0:10}"
runs=$(gh api "repos/$repo/actions/runs?head_sha=$sha&per_page=50" --jq '.workflow_runs[].id')
pending=0
for run in $runs; do
  while IFS=$'\t' read -r id name status concl; do
    [ "$status" = completed ] || { pending=$((pending + 1)); continue; }
    # gh pr checks shows cancelled/timed-out jobs as "fail" too (e.g. no macOS runner picked the
    # job up); skipping them printed nothing for a red PR.
    case $concl in failure|cancelled|timed_out|startup_failure) ;; *) continue ;; esac
    echo; echo "=== $name (job $id, $concl)"
    # Newer gh refuses (silently, with 2>/dev/null) to print logs that carry
    # terminal escapes; allow them and strip the colour codes here.
    gh api --allow-escape-sequences "repos/$repo/actions/jobs/$id/logs" 2>/dev/null \
      | sed -E 's/\x1b\[[0-9;]*m//g; s/^[0-9T:.-]+Z //' \
      | grep -E "error:|##\[error\]|FAILED|^e: |undefined: |panic:|^--- FAIL|^FAIL\b|ERR_PNPM|AssertionError|Expected|Rule violated|What went wrong|BUILD FAILED|Testing failed|\*\* (BUILD|TEST) FAILED|Fatal error|fatal:|✗|×|not enough arguments|cannot use|Unresolved reference" \
      | grep -vE "^(SwiftCompile|SwiftDriver|\s+builtin-|\s+/Applications/)|^\S*\[36;1m| WARN |Problems API|lint-baseline|Process completed with exit code|if-no-files-found|google-cloud-errors" \
      | awk '!seen[$0]++' | head -n "$max" | cut -c1-300
    # Annotations carry failures that never reach the log: no runner picked the job up, the job was
    # cancelled for capacity, a step's `uses:` failed to resolve.
    gh api "repos/$repo/check-runs/$id/annotations"       --jq '.[] | select(.annotation_level == "failure") | "annotation: " + .message' 2>/dev/null       | awk '!seen[$0]++' | head -n 5 | cut -c1-300 || true
  done < <(gh api "repos/$repo/actions/runs/$run/jobs?per_page=100" --jq '.jobs[] | [.id, .name, .status, (.conclusion // "")] | @tsv')
done
[ $pending = 0 ] || echo; [ $pending = 0 ] || echo "($pending job(s) still running on this head)"
