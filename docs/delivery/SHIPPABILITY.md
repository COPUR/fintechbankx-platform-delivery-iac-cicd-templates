# MVP Shippability Scoring & Shared Regression CI (`PLT-36`)

Every MVP acceptance scenario is scored per product family (`opf`, `cbdc`, `lend`, `evpnc`, `den`, `msf`) and per cumulative milestone (`@mvp-v1.0`, `@mvp-v1.1`, ...).

## Weights & Thresholds

| Tag | Weight | Gate Requirement |
|---|---:|---|
| `@p0` | 3 | `100%` of `@p0` scenarios pass (`p0_pass_pct == 100.0`) |
| `@p1` | 2 | Contributes to weighted score (`>= 90.0%` required) |
| `@p2` | 1 | Contributes to weighted score (`>= 90.0%` required) |

A family is marked **shippable (`YES`)** if and only if:
1. `@p0` pass rate is `100.0%`.
2. Weighted pass score across `@p0/@p1/@p2` is `>= 90.0%`.
3. All three non-test gates in `gates.json` are explicitly `true` (fail-closed: `null` counts as NOT met):
   - `ci_green`: latest default-branch workflow runs green.
   - `coverage_85`: measured line/statement coverage `>= 85.0%` (via `.github/actions/coverage-summary` or JaCoCo XML).
   - `no_critical_dependabot`: zero open `critical` Dependabot alerts.

## Shared Workflows

1. **Per-PR Reusable Gate (`.github/workflows/regression.yml`):**
   - Infers touched family (`opf|cbdc|lend|evpnc|den|msf`) and resolves tag expression (`@mvp and @smoke` plus touched `@<family>`).
   - Runs `gherkin-lint` with `.gherkin-lintrc` tag allow-list whenever `*.feature` files change.
   - Executes caller's `test-command`, uploads Cucumber JSON + JUnit XML artifacts, composes `.github/actions/coverage-summary`, invokes `tools/score.py`, writes `$GITHUB_STEP_SUMMARY`, and posts/updates the Markdown shippability score table on the PR.
2. **Nightly Aggregator (`.github/workflows/mvp-nightly-score.yml`):**
   - Scheduled at `02:00 Asia/Dubai` (`22:00 UTC`, cron `0 22 * * *`).
   - Refreshes `gates.json` via `tools/refresh_gates.py`, collects `.github/actions/coverage-summary`, invokes `tools/score.py`, and publishes `mvp-shippability-dashboard.json` for `t89u` product dashboards.
