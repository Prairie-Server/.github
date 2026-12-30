#!/usr/bin/env bash
# resign-appkey-vectors.sh <upstream commit> <v2 vectors dir>
# The app-key v2 test vectors sign and encrypt messages that contain the protocol name. Rebranding
# the name leaves upstream's signatures and derived keys behind, so the tests fail. This rebuilds
# them for Prairie's name from the vectors' own published test seeds. Running it twice changes nothing.
# Exits 125 (skip) without Go, and does nothing when upstream has no such vectors.
set -euo pipefail
export MSYS_NO_PATHCONV=1
[ $# = 2 ] || { echo "usage: resign-appkey-vectors.sh <upstream commit> <v2 vectors dir>" >&2; exit 2; }
up=$1 dir=${2%/}
tool=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/resign-appkey-vectors
[ -d "$dir" ] || exit 0
git cat-file -e "$up^{commit}" || { echo "no upstream commit $up" >&2; exit 2; }
git cat-file -e "$up:$dir" 2>/dev/null || exit 0
command -v go >/dev/null || exit 125
tmp=$(mktemp -d); trap 'rm -rf "${tmp:?}"' EXIT
for f in signed-messages.json sealed-reply.json passkey-approval.json; do
  git show "$up:$dir/$f" > "$tmp/$f"
done
abs=$(cd "$dir" && pwd)
# Go is a Windows program under Git Bash: give it Windows paths (path conversion is off above).
if command -v cygpath >/dev/null; then tool=$(cygpath -m "$tool") tmp_arg=$(cygpath -m "$tmp") abs=$(cygpath -m "$abs"); else tmp_arg=$tmp; fi
GOFLAGS='' GOWORK=off go -C "$tool" run . "$tmp_arg" "$abs"
