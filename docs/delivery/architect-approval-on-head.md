# Required check: `architect-approval-on-head`

Ali's rule (9 Dec 2026): nothing merges into a family repository's default branch unless the pull request's
**current head SHA** carries the architect verdicts the policy asks for. This check makes that rule a required
status, so it no longer depends on whoever runs the merge remembering it.

## What passes

The commit status `architect-approval-on-head` on the head SHA is `success` only when, counting the latest verdict
per role that names that exact SHA:

| Rule | Default (matches chief-orchestrator `policy/den.yaml`) |
|---|---|
| Always required | `cicd-devsecops` |
| BDAT quorum | at least 2 of business, data, application, technology |
| Sensitive change (auth, token, RBAC, secrets, `.env`, IAM/Keycloak/OAuth/OIDC/JWT, mTLS, vault, permissions, `policy/`, gate files, `.github/`, `CODEOWNERS`) | also security **or** technology (may overlap with the quorum) |
| Any `REQUEST_CHANGES` / `REJECT` as a role's latest verdict | blocks |

A verdict on an older commit never counts; every push therefore needs fresh verdicts. A PR review counts only if it was
also submitted on the head commit. Only trusted authors (default `COPUR`, association OWNER/MEMBER/COLLABORATOR) count.

## Verdict format (strict, one line, in a PR review or PR comment)

```
[<role>] VERDICT: <APPROVE|REQUEST_CHANGES|REJECT> head=<full 40-character head SHA>
```

`<role>` is one of `business-architect`, `data-architect`, `application-architect`, `technology-architect`,
`security-architect`, `cicd-devsecops`. Exactly one verdict line per review or comment; anything else in the body is free
text. Short SHAs, bold markup, "Verdict:" in mixed case and the older free-form "APPROVE (technology-architect, head …)"
style do **not** count. The format is also accepted by chief-orchestrator's `reviews.verdict()`.

## Single-identity limitation

All agents and the owner act as the same GitHub account (`COPUR`). GitHub never lets an author approve their own pull
request, so native "required approving reviews" and CODEOWNERS approval cannot work here, and the rulesets require a pull
request with **0** approvals. This check reads verdict text instead. It proves that a verdict in the agreed format exists
for the exact head; it **cannot** prove which agent wrote it, because any process holding the COPUR token could write one.
Accountability therefore also relies on the orchestrator's merge log (`merge-decisions.jsonl`), the agents' transcripts
and the `merged-via-gate` audit below. Separate bot identities (GitHub Apps per architect role) would remove this gap and
are the recommended follow-up.

## Events

* `pull_request`, `pull_request_review`: evaluate and publish the status on the head.
* `issue_comment` on a pull request: same. GitHub only runs `issue_comment` workflows from the default branch, so until the
  caller is merged in a repository, verdicts given as comments are picked up on the next push or review (or by re-running
  the job).
* `push` to the default branch: audit. Publishes `merged-via-gate` on the merge commit: `failure` (plus a warning
  annotation) when the commit has no merged PR (direct push), when the PR head did not have a successful
  `architect-approval-on-head`, or when chief-orchestrator did not post `[chief-orchestrator] MERGE-GATE: PASS head=<sha>`
  before merging. It flags; it cannot undo a merge. Prevention is the ruleset's required status.

The job itself exits 0 whenever it published a status (the status is the gate), and non-zero only on configuration or API
errors, so a waiting PR is not shown as a red build.

## Rollout

1. Callers copy `templates/github/workflows/architect-approval.yml`, pin `uses:` and `templates-ref` to the same SHA,
   and set `runner` to the self-hosted label in private repositories.
2. After the caller is on the default branch, the branch ruleset adds `architect-approval-on-head` to its required
   status checks (with block force-push, block deletion, pull request required with 0 approvals, empty bypass list).

## Tests

`tools/architect-approval/run-tests.sh`: unit, functional (loopback fake GitHub, pagination, errors) and integration
(the shipped script as a subprocess across a PR's whole life) suites, branch coverage gate strictly above 85 % with no omits.
