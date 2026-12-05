# TOGAF ADM v1.1 Gherkin Tooling (`PLT-36`)

Each MVP increment pairs core end-to-end journeys with TOGAF ADM executable acceptance scenarios stored under `<family>/adm/*.feature`.

## ADM Phase Tags & Lint Allow-List (`.gherkin-lintrc`)

| Phase | Tag | Focus |
|---|---|---|
| Preliminary | `@adm-prelim` | Family boundary invariants, fail-closed consent/signature/publish gates, kill switch, local-first models |
| A — Vision | `@adm-a` | Stakeholder value-stream & governance outcome visibility |
| B — Business | `@adm-b` | Domain rules, roles, limits, approvals, fixed-price/repayment invariants |
| C — Info Systems | `@adm-c` | Data ownership, PII masking, auditability, CloudEvents & API contract conformance |
| D — Technology | `@adm-d` | Latency SLOs, mTLS, outbox broker resilience, W3C/mandate tracing, zero secret leaks |
| E — Build vs Buy | `@adm-e` | Local-first build/runtime triggers |
| G — Governance | `@adm-g` | OpenAPI/AsyncAPI conformance, hexagonal architecture guardrails, release gates |
| H — Change Mgmt | `@adm-h` | Backward compatibility (`oasdiff`), feature toggles, deprecation policy |

`.gherkin-lintrc` enforces `^@adm-(prelim|a|b|c|d|e|f|g|h)$` in `allowed-tags`, and `tools/score.py` scans `**/*.feature` recursively so `<family>/adm/*.feature` scenarios are matched automatically for both Cucumber/Behave JSON and JUnit XML runs.

## Bundled v1.1 Tooling (`tools/`)

- **`tools/score.py --by-phase`:** Computes cumulative `@mvp-vX.Y` shippability tables plus the `Score by TOGAF ADM phase (all versions)` breakdown without altering shippability threshold rules.
- **`tools/steplib.py`:** Typed v1.1 step library generator (`steps/common_steps.py` + `steps/<family>_steps.py`) with deterministic typed slots (`Money`, `Outcome`, `Entity`, `Role`, `Energy`, `Percent`, `Q`, `d`, `Decimal`) and optional `--legacy` v1.0 alias support.
- **`tools/analyze.py`:** Recursive Gherkin quality analyzer (`<family>/*.feature` + `<family>/adm/*.feature`) checking tag hygiene, scenario step limits, negative/compensation coverage, and step-template reuse ratio.
