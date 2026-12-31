# Upstream syncs (Silo → Prairie): agent guide

Every `prairie-*` fork tracks a `Silo-Server/silo-*` upstream. Use this guide for any
"sync with upstream" or "get X up to date with Silo" task. **Do not hand-merge.**

## Why hand-merging fails

Prairie renamed Silo → Prairie across code, paths, packages and wire names, so a plain
`git merge upstream/main` conflicts on nearly every file. Past agent attempts failed in
four ways:

1. **Merging a rebranded *copy* of upstream** (commit "Rebrand upstream silo tree…", then
   merge that). The real upstream commit never becomes a parent, so git doesn't know
   upstream was merged. The next sync starts from the old merge-base and re-conflicts
   everything. prairie-server #222 did this: 913 commits, 3,700 files.
2. **Resolving whole files to one side** ("upstream-preferred on overlaps", "union"). This
   silently deletes Prairie features while their tests survive. It has happened to Live TV
   wiring, stream-token auth, the quality ladder, the Tizen HLS fix and others.
3. **Then patching the fallout commit by commit** ("Restore X dropped by the re-merge",
   25–30 commits per PR). Each fix finds the next breakage. CI stays red and tokens burn.
4. **Squash-merging the sync PR.** Upstream ancestry is lost, with the same effect as (1).

## The procedure

Don't improvise the merge. Three scripts in this repo do the mechanical work; your job is only
the real conflicts they leave.

```sh
git clone --depth 1 https://github.com/Prairie-Server/.github prairie-dotgithub
T=prairie-dotgithub/upstream-sync
export SYNC_TRAILER="Co-Authored-By: <your model attribution>"   # optional

$T/sync.sh prairie-<repo>          # clone/fetch, rebrand-aware merge, worktree, brief, batches
# ... resolve the files listed in the batches (see below) ...
$T/finish.sh ~/prairie-sync/prairie-<repo>-sync   # commit, audit, invariants, push, PR, audit comment
```

**Before you start, check for automation output.** `upstream-sync-all.yml` runs every day for
every fork. A clean merge already arrives as a PR (`sync/upstream-auto`). Conflicts arrive as an
issue, **"Upstream sync needs conflict resolution"**, listing the files. Start from that issue,
and don't open a second sync PR while one is open. If the `sync/upstream-auto` PR is open,
`finish.sh` pushes your merge to that branch (`--force-with-lease`) and updates that PR instead of
opening another.

### What `sync.sh` gives you

- `~/prairie-sync/prairie-<repo>-sync`: a worktree with an in-progress merge. `MERGE_HEAD` is the
  **real** upstream commit, so `finish.sh` (a plain `git commit`) records both parents.
- `~/prairie-sync/prairie-<repo>-merge.json`: stats, the conflict list,
  `upstream_deleted_prairie_modified`, and the generated files taken from upstream.
- `~/prairie-sync/prairie-<repo>-RESOLVE-BRIEF.md` and `prairie-<repo>-batches/NN.txt`: a
  self-contained brief and file batches of about 50. Hand one batch plus the brief to each
  sub-agent; they edit and `git add` only their files.

The tool rebrands the merge-base and upstream with the repo's rules, merges against Prairie
`main`, and auto-resolves every hunk where one side only changed brand words, whitespace,
formatting or imports, and keeps the higher version where both sides only bumped a version
field (plugin `manifest.json`, `"version"`/`versionName` lines; dependency pins are left to you).
It also takes "edge inserts": one side kept the base block intact and only added lines above or
below it while the other rewrote it, so the result is the additions wrapped around the rewrite
(the AGENTS.md paragraph upstream adds above a section Prairie rewrote). A deletion next to an
addition, or an addition the rewrite already has, still goes to you.
What's left is real overlap, usually 5–10% of the naive conflict count.

`sync.sh` also does these before and during the merge:

- **Stale worktree.** If `~/prairie-sync/prairie-<repo>-sync` exists from an earlier run, it is
  removed when its sync already landed (no `MERGE_HEAD`, clean, HEAD on `origin/main`), and moved
  aside to `…-sync.stale-<time>` when it landed but holds only untracked files, or is no longer a
  git worktree. A worktree with an unfinished merge stops the run:
  finish or remove it yourself.
- **Silo module deps.** For each `github.com/Silo-Server/silo-*` module upstream's `go.mod`
  requires (e.g. the plugin SDK), it checks that the matching `prairie-*` fork's `main` already
  contains that upstream commit. If not, it stops: sync that fork first (`--skip-dep-check`
  overrides). If the fork has it but Prairie's pin is older, it prints the `go get` line and
  `finish.sh` bumps the pin.
- **Prairie's moves.** When Prairie split or renamed a file (`budget.go` → `decode_budget.go`), the
  merge-base and upstream are moved the same way first, so upstream's edits land in Prairie's file
  instead of resurrecting the old one. Detection uses git's rename/copy detection; add moves it
  misses to the rules' `renames` (`{"old/path": "new/path"}`). The summary lists the moves.
- **Prairie tests upstream deleted.** Upstream often prunes tests Prairie still relies on (and
  Prairie's coverage gate needs). A test file matching the rules' `keep_deleted_tests` globs that
  Prairie has and upstream deleted is kept (`kept_prairie_tests` in the summary). Test files the
  merge still removes next to code that stays are listed as `tests_removed`: check coverage for
  those packages before pushing. If a kept test calls a helper or an `export` upstream deleted, the
  audit's "used but declared nowhere" points at it; re-home the helper in the test package.

### Resolve the remaining hunks

Hunks are diff3 style: `<<<<<<< origin/main` (Prairie) / `||||||| refs/prairie-sync/base`
(rebranded merge-base) / `=======` / `>>>>>>> refs/prairie-sync/upstream` (rebranded upstream).

- See what each side meant: `git diff refs/prairie-sync/base origin/main -- <f>` (Prairie) and
  `git diff refs/prairie-sync/base refs/prairie-sync/upstream -- <f>` (upstream). The merge is
  staged, so plain `git diff` shows nothing; use `git diff HEAD -- <f>` (or `--cached`) to see
  what the merge changes against Prairie main.
- **Keep both intents.** Take upstream's new structure and re-apply Prairie's change on top. If
  upstream renamed or removed an API Prairie code calls, port the Prairie code.
- If both sides added the same field, function or constant, keep **one**.
- Never resolve a whole file to one side unless the other side's hunk is cosmetic.
- Generated files (`regen` in the rules) were taken from upstream. The automation regenerates
  them on the PR branch (rules' `regen_cmds`). Don't hand-merge them.
- `upstream_deleted_prairie_modified`: upstream removed or moved these files and the delete was
  applied. Check Prairie's diff; if it was a feature, re-home it in upstream's replacement.
- Don't rebase, cherry-pick or squash the merge.
- **Staged is not resolved.** `sync.sh` stages the merged tree with its markers, so
  `git ls-files -u` can be empty while files still conflict. Verify with
  `git grep -lE '^(<<<<<<<|\|\|\|\|\|\|\||>>>>>>>)( |$)'` (`finish.sh` runs the same check).

### Verify, then push: `finish.sh`

`finish.sh` refuses to continue while files are unmerged or markers remain. It then commits the
merge. Unless `--no-checks`, it bumps the module pins `sync.sh` flagged, runs the rules'
`regen_cmds` (go.sum, contracts, web API types, lockfile) and commits what changed, then runs the
rules' `finish_checks` (CI's vet, typecheck, lint and format steps; `GOFLAGS=-p=2` keeps Go's
memory down). A check whose tools aren't installed is skipped; a failing one stops the push like a
compile break. After that it runs `audit` and the repo's `scripts/check-prairie-invariants.sh`.
The audit reports:

| check | meaning |
|---|---|
| conflict markers | must be zero |
| **used but declared nowhere** | a type/function that existed at Prairie main or upstream is gone, but the result still calls it. Almost always a compile error: port the caller to upstream's replacement. |
| **declared twice** | both sides added the same Go top-level name or Swift/Kotlin stored property. Keep one. |
| lost Prairie lines | Prairie customizations no longer present. Each is intended (upstream rewrote that code) or a lost feature; check them. |
| new Silo tokens | rebrand them, or add them to `protect_tokens` if deliberate |
| **dropped by resolution** | lines both Prairie and upstream had (modulo brand words) that the result lost. A clean merge keeps them, so a resolution deleted code neither side removed. Restore them. |
| **coverage gaps** | new upstream files inside the rules' `coverage_gate` scope (apple `Networking/`, android `commonMain`) that no gated test names. Add the test to the gated list (apple: `unit-tests.yml`) or exclude the file in the coverage script before CI's coverage gate fails. |
| **environment reads past the alias** | server code reading a `PRAIRIE_`/`SILO_` setting with `os.Getenv` or `os.LookupEnv` instead of `internal/envutil`. The rebrand renames upstream's setting, so an existing `SILO_` spelling in someone's `.env` silently stops working. Use `envutil`; also when passing the reader on (`tuning.Parse(envutil.Getenv)`). |
| Prairie files on changed upstream | Prairie-only files (tests, hosts) that use types declared in files upstream changed. No conflict, but they can break or test stale behaviour. Review, not an error. |

The two compile-break checks and the environment check stop the push unless `--force`. They're
grep-level, with no compiler. They catch what took several CI rounds in past syncs (duplicate fields from both sides,
removed design-system types, helpers renamed on one side only), but they won't catch everything.
Then `finish.sh` pushes, opens the PR and posts the audit as a sticky comment.

After that, CI is the build gate. **Rebrand fallout** goes in follow-up commits on the same
branch: new upstream tests asserting "Silo", `Silo/` user agents, `X-Silo-*` headers. Land with
**"Create a merge commit"**. A failing test after a sync usually means Prairie code was lost, not
that the test is stale. Don't edit `scripts/prairie-invariants.txt` to make it pass.

Fallout no script fixes, check it before the first CI round:

- **Renames inside data.** Rebranding changes strings that feed hashes and fixtures: HKDF
  info/salt strings, test DB names, golden vectors, snapshot text. Tests with hard-coded expected
  values then fail. Recompute the vectors from the rebranded inputs (don't revert the rebrand), and
  regenerate contracts on Linux (`make apiv2-openapi apiv2-fixtures`) when the generated bytes
  differ by platform.
- **Field renames in Prairie-only files.** When upstream renames a struct field or type that only
  Prairie-only files (tests, Prairie features) use, nothing conflicts, so the merge keeps the old
  name. `go vet` in `finish_checks` catches it.
- **New upstream lint rules** apply to Prairie-only files too (e.g. rem font sizes in the web
  app). Fix the Prairie files to the new rule.
- **Upstream code failing Prairie's Go lint.** Prairie's CI lints changes since the merge-base, so
  new upstream code can trip a linter Silo doesn't run (e.g. `nestif`). Don't restructure
  byte-identical upstream code: add a `//nolint:<linter> // upstream code, kept identical for
  syncs` on the flagged line so the next sync still merges cleanly.

### Budget

- Don't build the big projects locally. prairie-server's Go compile has OOM-crashed a 7 GB host,
  and the Android and Apple builds need their own toolchains. Let CI build. Locally, run only
  targeted checks: gofmt, invariants, `finish.sh --no-push`, single-package tests.
- Fix all audit findings in one pass before pushing. Each CI round on prairie-apple costs about
  12 minutes.
- **Windows hosts (Git Bash):** `sync.sh` sets `core.autocrlf=false` and `core.eol=lf` on the sync
  clone, because CRLF checkouts break `MERGE_HEAD`, the invariants list and gofmt. Without `python3`
  the scripts use the `py` launcher; with neither, install Python 3. Rules with a gofmt formatter
  (all Go repos) need `gofmt` on PATH (`winget install GoLang.Go`, or run the sync in WSL). Don't
  drop the formatter from the rules to get past it: unformatted rebrands turn into noise conflicts.
- For CI failures, run `upstream-sync/ci-errors.sh prairie-<repo> <pr>`. It prints only the error
  lines of the failing jobs on the PR's current head. Don't read whole logs.

### Repo-specific hand-resolution notes

- Always pass `--repo Prairie-Server/<repo>` to `gh`; otherwise it can resolve to the Silo upstream.
- **Workflow YAML, Fastfile, project.yml:** never union. When upstream refactored the structure
  (e.g. a `ci:` job delegating to a shared workflow, helpers, directory inclusion), adopt upstream's
  form and re-add Prairie-only jobs/entries (ffmpeg-aar, prairie-invariants, release-readiness). Watch
  for mangled control characters (em-dash → 0x14) that YAML parsers and xcodebuild reject.
- **prairie-apple `project.yml`** lists sources explicitly. New upstream Swift files need a `- path:`
  entry next to their siblings, or the build fails with "cannot find X in scope".
- **prairie-apple `Package.resolved`:** take upstream's raw bytes; its pins must match the merged
  `project.yml` package config.
- **prairie-apple `PrairieNetworkingHost`** (a Prairie-only CI target in `iosApp/project.yml`) lists
  its sources by hand. Each sync, add any new upstream file that the Networking code now depends on
  (the audit's "Prairie files on changed upstream" and "coverage gaps" point at them).
- **Go plugin repos (`prairie-plugins`, `prairie-plugin-*`) `go.mod`:** the rules' `pin_lines` keep
  Prairie's `github.com/prairie-server/prairie-plugin-sdk` require line on both rebranded sides, so
  upstream's SDK version (which doesn't exist in prairie-plugin-sdk) never reaches the merge.
  `go.sum` is regenerated (`go mod tidy`); don't hand-merge it.
- **Scripts upstream deleted that Prairie's workflows still call** (e.g. `scripts/ci/resolve-platform.sh`):
  workflows are `ours`, so they survive while the script goes. `finish.sh` lists workflow references
  to files present on Prairie `main` but gone after the merge and stops the push. Restore the script
  or port the workflow.
- Some brand strings intentionally stay Silo on both sides (Android release titles, "Releasing Silo …"
  messages) — match what main and upstream actually have.

## Rules hygiene

When `audit` reports Silo tokens the rules should have caught, or noise conflicts the tool
should have resolved, fix `upstream-sync/rules/<repo>.json` in this repo. Don't fix each sync
by hand. To check a rules change:

```sh
python3 prairie_sync.py --rules rules/<repo>.json calibrate   # files where rebrand(base) != Prairie main
python3 prairie_sync.py --rules rules/<repo>.json learn       # per-token kept/renamed stats → protect_tokens
```

Rules files also carry `regen_cmds`, the shell commands the automation runs on a sync PR branch
to rebuild generated files. Keep them in step with the repo's Makefile. `finish.sh` runs them too,
and a failing one blocks the push: generated files merged from upstream are only rebranded, and a
rebranded `.pb.go` panics at init because its raw descriptor's lengths no longer match. A regen
command that needs a tool the host may lack (`make`) starts with a check that exits 125, which
skips it and leaves the rebuild to CI. The SDK's protobuf regen uses `buf generate`, which needs
neither `make` nor `protoc`. `finish_checks` are the
commands `finish.sh` runs before pushing; mirror the repo's CI lint/typecheck jobs, and start each
with a tool check that exits 125 (skip) when the tool isn't installed.

Regen commands get `SYNC_TOOL_DIR` (this directory) and `SYNC_UPSTREAM` (the merged upstream
commit). The server uses both to run `resign-appkey-vectors.sh`: the app-key test vectors sign the
protocol name, so rebranding it breaks every signature, and the script signs them again with the
published test seeds. If it stops on a value it can't explain, upstream added a new kind of vector:
teach `resign-appkey-vectors/main.go` about it. Don't edit signatures or loosen the tests.

`env_alias` drives the environment check: `prefixes` (the brands' setting prefixes), `exclude`
(globs not checked) and `allow` (`[[path glob, regex], ...]`, matched against the line, for reads
that are right as they are). A name the check can't resolve, such as a struct field or parameter,
is reported; allow it only after checking that no branded name reaches it.

`renames` (`{"old/path": "new/path"}`) adds Prairie moves that git's rename detection misses.
`keep_deleted_tests` (globs) names the test files Prairie keeps when upstream deletes them; the
default covers Go, TS, Kotlin, Swift and Python test names.

Images are never taken from upstream, in any repo, with no rule needed: they are Silo's artwork, and
the rebrand would only put a Prairie name on it. `IMAGE_RE` in `prairie_sync.py` covers image files,
whole Xcode asset sets, Android vector marks, logos and launcher icons, and startup splash files.
Prairie's version stays, even when upstream renames or deletes it, and an image Prairie doesn't
have is not added. The audit lists the new
ones: when merged code uses one, look at it, then add a Prairie image at that path. Never copy one
that shows Silo's mark, name or colours. `take_images` (globs, matched on the rebranded path) lets
through images that carry no branding.

`pin_lines` (`{"glob": ["regex", ...]}`) keeps single lines at Prairie's version: when building
both rebranded sides, a line matching a regex is replaced by Prairie main's matching line, so the
merge never touches it (e.g. the SDK require line in Go `go.mod`). Use it instead of `ours` when
the rest of the file should still follow upstream.

`coverage_gate` tells `audit` which new upstream files a coverage gate will measure: `scope`
(globs), `tests` (globs of test files), optional `test_list` (`file`, `regex`, `path`: when the
gated CI job runs only a listed subset of tests) and optional `excludes_file` (the coverage
script's exclude list).

`protect_tokens` holds Silo names Prairie deliberately kept: DB columns, persisted keys,
the `x-silo-*` OpenAPI extensions Prairie kept, local identifiers the fork never renamed. A token in this list
stays `silo` in new upstream code too, so new code still references the same symbol. The
`x-silo-*` extensions are listed by name in `protect`; any other `x-silo-*` name (HTTP headers
such as `x-silo-user-id`, new extensions) is rebranded like the rest, because Prairie code reads
`X-Prairie-*` headers. Add a new extension to that list only if Prairie must keep its Silo name.
