# MVP Shippability Scoring & Shared Regression CI (`PLT-36`)

Every MVP acceptance scenario is scored per product family (`opf`, `cbdc`, `lend`, `evpnc`, `den`, `msf`) and per cumulative milestone (`@mvp-v0.1`, `@mvp-v0.2`, `@mvp-v0.3`, ...).

## Weights & Thresholds

| Tag | Weight | Gate Requirement |
|---|---:|---|
| `@p0` | 3 | `100%` of `@p0` scenarios pass (`p0r == 100.0`) |
| `@p1` | 2 | Contributes to unrounded weighted score (`s >= 90.0` required) |
| `@p2` | 1 | Contributes to unrounded weighted score (`s >= 90.0` required) |

A family version is marked **shippable (`YES`)** if and only if:
1. Cumulative `@p0` pass rate up to that version is `100.0%` (`100.0` when `p0 == 0`).
2. Cumulative unrounded weighted pass score across `@p0/@p1/@p2` is `>= 90.0%`.
3. All three non-test gates in `gates.json` are explicitly `true` (fail-closed: `null` counts as NOT met):
   - `ci_green`: latest default-branch workflow runs green across every repository in the family (`tools/family-repos.json`).
   - `coverage_85`: measured line/statement coverage `>= 85.0%` across **every** repository and report in the family (`all(pct >= 85.0)`, never averaged).
   - `no_critical_dependabot`: zero open `critical` Dependabot alerts across every repository in the family.

`@gap` scenarios are tracked separately in `dashboard_report.py` (`gap_scenarios` telemetry) alongside the cumulative family/version scoring output of `tools/score.py`.

## Shared Workflows

1. **Per-PR Reusable Gate (`.github/workflows/regression.yml`):**
   - Infers touched family (`opf|cbdc|lend|evpnc|den|msf`) and resolves tag expression (`@mvp and @smoke` plus touched `@<family>`) via `tools/detect_family_tags.py`.
   - Runs `gherkin-lint@4.2.4` with `.gherkin-lintrc` tag allow-list whenever `*.feature` files change.
   - Executes caller's `test-command`, uploads Cucumber/Behave JSON + JUnit XML artifacts, composes `.github/actions/coverage-summary@7835fb2ebd4f2aeeb504bab5620335520cb4c210`, invokes verbatim `tools/score.py`, evaluates ONLY the touched/configured family gate via `tools/dashboard_report.py`, writes `$GITHUB_STEP_SUMMARY`, and posts/updates the Markdown shippability table on the PR.
2. **Nightly Aggregator (`.github/workflows/mvp-nightly-score.yml`):**
   - Scheduled at `02:00 Asia/Dubai` (`22:00 UTC`, cron `0 22 * * *`).
   - Fetches latest default-branch coverage and acceptance artifacts across all 20 `COPUR` family repos (`tools/fetch_nightly_artifacts.py`), refreshes `gates.json` (`tools/refresh_gates.py`), composes `./.github/actions/coverage-summary` over fetched coverage artifacts, runs `tools/score.py` over real collected results (or emits fail-closed `no_acceptance_results` status), and publishes `mvp-nightly-shippability-dashboard` artifacts for `t89u` product dashboards.
