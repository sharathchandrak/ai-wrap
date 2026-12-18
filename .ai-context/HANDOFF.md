# Handoff — ai-wrap

> Updated 2026-12-18 19:11 UTC · Branch `fix/decisions-archive-integrity` · HEAD `6d26ebb` · Provider: local
> Maintained by ai-wrap. `(auto)` sections refresh via `ai-wrap handoff update`; other sections are human-owned.

## Project Identity & Stack
- **Project:** ai-wrap
- **Stack:** python
- **Machine mirror:** `.ai-context/SESSION_STATE.json` (schema v1)

## Architectural Guardrails
- Keep the 4-dependency pure-Python core (typer, httpx, pydantic, rich); optional proxy stays in [proxy].
- Enforce D5 module isolation: state/, compress/, cache/, telemetry/, system/, hooks.py, and mcp/ never import proxy/ or router/.
- Honor D-0007: passive zero-token observability only; never scrape private IDE databases; offline tests only.
- Keep src/aiorch/hooks.py 100% pure-stdlib, fail-open (exit 0), and zero-SQLite-write.
- Keep main clean; develop all feature work in a separate git worktree, open a GitHub PR, and merge only after CI checks and review pass (never force-merge or push feature work directly to main).
- Every PR must update relevant docs, architecture/design diagrams, and .ai-context/HANDOFF.md + SESSION_STATE.json alongside code changes.
- Tests run host-isolated: conftest scrubs GIT_*/AI_WRAP_*/*_API_KEY, private HOME and git config, chdir to tmp_path; use user_home to write under ~.

Full records: `.ai-context/ARCHITECTURE.md`, `.ai-context/DECISIONS.md`.

## Current Objective
Maintain ai-wrap v1.4.3 (all Cycles 1-9 + v1.4.3 polish shipped).

## Completed Steps
- [x] fix(cycle-1): force warm refresh in save_state, re-check inside lock, and fail-open on ValueError paths (`ef0cb09`)
- [x] docs: add v1.1 Cycle 2 shell-offload and benchmark plan (`fee4a59`)
- [x] feat(compress): add pure-stdlib shell_runner and decouple captures (`17c655b`)
- [x] feat(compress): add volatile-only template failure folding in skeleton (`f55fdec`)
- [x] feat(hooks): add split allow/ask PreToolUse shell guard (`e3731c5`)
- [x] fix(hooks): harden PreToolUse against comments, ruff clusters, and flag quoting (`4850023`)
- [x] feat(setup): add persistent opt-in --shell-guard PreToolUse wiring (`a619bef`)
- [x] feat(bench): add Cycle 1/2 live benchmark script and update v1.1 docs (`109c0fb`)
- [x] chore: release v1.1.0 — zero-click warm resume, <50ms ai-wrap run, and opt-in PreToolUse shell guard (`b8c45f8`)
- [x] fix(hooks): emit decision=allow passthrough on Antigravity PreToolUse bailout and error (`8930997`)
- [x] chore: release v1.1.1 — fix Antigravity PreToolUse bailout passthrough (`53b7586`)
- [x] feat(state): share telemetry.db and semantic_cache.db across linked git worktrees (`ea355a8`)
- [x] feat(cycle4): durable file-scoped Q&A cache, anti-starvation repomap, and clean-HEAD warm context (`9c64b8b`)
- [x] chore: release v1.2.0 — worktree-shared telemetry/cache, durable Q&A cache, repomap & warm-context fixes (`d0d93f3`)
- [x] feat(cycle5): add observability status projections and 3-surface UI polish (`3094d3c`)
- [x] fix(cli,setup): add setup --refresh-ide, non-destructive --add-guardrail/--add-issue, and restore 6 guardrails (#9) (`c8fbc57`)
- [x] fix(tier0,hooks,shell): resolve Windows .cmd shims and add npx/watch/Cargo pass support (#10) (`2a8c125`)
- [x] fix(skeleton,warm-context): fold intra-cluster volatile errors and preserve D9 warm freshness (#11) (`b23cf76`)
- [x] feat(tier0,repomap,ide-sync,compress): add polyglot Tier 0 detection, repomap priority, exclude ordering, and tiny-log skip (#12) (`2ec4644`)
- [x] chore: release v1.4.1 — Cycle 8 non-Python polyglot dogfooding fixes (#13) (`5e5a1d2`)
- [x] fix(monorepo,hooks,shell): support depth-2 monorepo detection, workspace PreToolUse flags, and unittest pass summaries (#14) (`2f3670a`)
- [x] fix(warm-context,proxy): track clean-tree watched_files staleness and enable @cloud failover (#15) (`3f8b3bb`)
- [x] feat(cli,usage): clarify disabled-embeddings cache output and add usage --include-local (#16) (`83cb02a`)
- [x] chore: release v1.4.2 — Cycle 9 monorepo, warm-context & proxy failover fixes (#17) (`9a1663c`)
- [x] fix(tier0,cli): credit compress_on_fail telemetry under tier0 and add init stack aliases (#18) (`6dc9be2`)
- [x] chore: release v1.4.3 — tier0 telemetry attribution, init stack aliases & handoff refresh (#19) (`05000f6`)
- [x] test: check that the suite is isolated from the host environment (`317f77c`)
- [x] test: isolate git config, home and working directory in conftest (`7f44d0e`)
- [x] docs: describe test-suite isolation (`e3a626d`)
- [x] test: isolate the suite from the host git config, home and working directory (#20) (`54b859d`)
- [x] test(state): cover concurrent handoff writers and commit recording (`ac23290`)
- [x] fix(state): add update_state and refresh follow-ups after the lock (`6fe533b`)
- [x] fix(handoff): route handoff writers through update_state (`84b188a`)
- [x] docs: document update_state and commit recording (D-0020) (`01307de`)
- [x] test(state): cover the write check, the save marker and commit recording after init (`49490bc`)
- [x] fix(state): redo handoff updates when the file changed meanwhile and record commits made after init (`3de168d`)
- [x] docs: describe the handoff write check, save marker and commit list cap (D-0020) (`8cf0e78`)
- [x] test(context): cover decision entries that share an ID, concurrent records and non-UTF-8 logs (`9c68057`)
- [x] fix(context): keep every decision entry when archiving and recording decisions (`c893947`)
- [x] docs: describe how decision entries are archived and recorded (D-0022) (`6d26ebb`)

## Active Working Set
_None recorded._

### Working tree changes (auto)
_Clean working tree._

## Known Issues & Open Decisions
_None recorded._

## Immediate Next Action
Plan v1.5.0 (Cycle 10) or monitor v1.4.3 release feedback.

<sub>Generated by ai-wrap · state updated 2026-12-18T19:11:53.209771+00:00 · HEAD 6d26ebbb3a6317bc8127b195fe3117ef2288bbc4</sub>
