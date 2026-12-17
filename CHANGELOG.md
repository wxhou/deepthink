# Changelog

## Unreleased

- **Eval judging**: `scripts/judge_evals.py` adds an LLM-as-judge quality layer
  on top of the deterministic assertions — runs `claude -p` (same login as
  `run_evals.py`, no extra API key), scores per-type criteria
  (`assumption_check` / `coherence` / `protocol_fidelity` / `actionable` for
  deep modes, `directness` / `correctness` / `relevance` for quick),
  `--threshold` (default 0.7), `--jobs`, `--all-runs`, `--diff <iter>`,
  `--dry-run`, writes/merges `judge.json` by (id, run). Self-test
  `scripts/test_judge_evals.py` added to CI.

## 5.3.0 — 2026-10-26

- **Protocol**: effort levels now describe expansion scope (direct analysis /
  main dimensions / all dimensions with cross-validation) instead of fixed
  round counts; multi-path (ToT) comparison is no longer mandatory for high
  effort — the model judges whether to expand. Dependent wording (completeness
  check, flowchart, README, evals) updated to match.

## 5.2.0 — 2026-10-22

- **Quick mode hardened**: answers no longer wrap in the DeepThink template.
  Baseline showed even `999 × 888` got the full `Key Assumptions` / `Confidence`
  block; `Output Format` is now explicitly deep-mode only.
- **Single-source protocol**: `SKILL.md` loads `core/protocol.{en,zh}.md`
  directly; the duplicated `references/` copies were removed.
- **Eval harness**: 16 cases (README examples, English prompts, all three
  trigger forms), structural assertions, automatic grading (`grade_evals.py`),
  parallel runs (`--jobs`), iteration diffing (`--diff`), per-eval `agent.log`.
- **Evals**: substance assertions (requested dimensions, architecture
  components, B+ tree mechanics, JS `map()` semantics), regex and
  "at least N of" matching, `--repeat N` stability runs, `--all-runs`
  pass rates, machine-readable `results.json` / `grades.json`.
- **Isolation**: each eval runs in a temporary working directory.
- **Supply chain**: `wrangler` pinned via `package.json` +
  `package-lock.json` (`npm ci` in CI); Actions pinned to commit SHAs.
- **CI**: zero-cost consistency check (version/路径/JSON/残留) + grader self-test;
  deploy switched from a non-existent Pages project to Workers static assets
  and now runs against Cloudflare Pages at `deepthinking.pages.dev`.
- **Housekeeping**: MIT `LICENSE` added, python bytecode ignored.
- **Release**: repository tagged `v5.2.0`.

## 5.1.0 — 2026-09-20

- Platform-agnostic protocol extracted to `core/`, prepared for skills.sh
  publishing (`npx skills add wxhou/deepthink`).
