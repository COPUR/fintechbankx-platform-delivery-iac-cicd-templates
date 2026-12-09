#!/usr/bin/env python3
"""architect-approval-on-head: a required CI check that passes only when the pull request's CURRENT head SHA carries
the architect verdicts the family policy asks for (default, matching chief-orchestrator policy/den.yaml: cicd-devsecops
plus at least two BDAT roles; pull requests touching auth, token, RBAC, secrets or CI/gate files also need the security
or technology architect).

Verdict format (one line, strict, in a PR review or a PR comment):
    [<role>] VERDICT: <APPROVE|REQUEST_CHANGES|REJECT> head=<40-hex head SHA>
    <role> is one of business-architect, data-architect, application-architect, technology-architect,
    security-architect, cicd-devsecops.
A verdict counts only when it names the current head SHA, comes from a trusted author, and (for a review) was submitted
on that same commit. The latest verdict per role wins. A verdict on an older commit never counts.

Single-identity limitation: every agent and the owner act as the same GitHub account (COPUR), and GitHub never lets an
author approve their own pull request, so native "required approving reviews" cannot be used. This check therefore
parses verdict text. It proves that a verdict in the agreed format exists for the exact head; it cannot prove which
agent wrote it. Accountability comes from the orchestrator's merge log and the agents' own transcripts.

Modes: evaluate (pull_request, pull_request_review, issue_comment): publish commit status `architect-approval-on-head`
on the head SHA. audit (push to the default branch): flag a merge commit that did not pass through the orchestrator
merge gate, by publishing commit status `merged-via-gate` on it.

All configuration is read in one place, load_config(), from AAG_* environment variables, with defaults and validation.
The token is read from GITHUB_TOKEN and is never printed.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request

STATUS_CONTEXT = "architect-approval-on-head"
AUDIT_CONTEXT = "merged-via-gate"
ROLE_TOKENS = {"business-architect": "business", "data-architect": "data", "application-architect": "application",
               "technology-architect": "technology", "security-architect": "security", "cicd-devsecops": "cicd-devsecops"}
KNOWN_ROLES = frozenset(ROLE_TOKENS.values())
VERDICTS = ("APPROVE", "REQUEST_CHANGES", "REJECT")
_LINE = re.compile(r"^\[(?P<role>[a-z-]+)\] VERDICT: (?P<v>[A-Z_]+) head=(?P<sha>[0-9a-f]{40})$")
_MARKER = re.compile(r"^\[chief-orchestrator\] MERGE-GATE: PASS head=(?P<sha>[0-9a-f]{40})$", re.M)
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
DEFAULT_SENSITIVE = (r"(^|/)\.github/", r"(^|/)CODEOWNERS$", r"auth", r"token", r"rbac", r"secret", r"credential",
                     r"passw", r"keycloak", r"oauth", r"oidc", r"jwt", r"(^|[/_.-])iam([/_.-]|$)", r"security",
                     r"permission", r"vault", r"mtls", r"(^|/)\.env", r"gate", r"(^|/)policy/")


class ConfigError(ValueError):
    pass


def _csv(value: str) -> list:
    return [x.strip() for x in (value or "").replace(" ", ",").split(",") if x.strip()]


def load_config(env: dict) -> dict:
    """The single configuration loader: every setting, its default and its validation live here."""
    cfg = {
        "token": env.get("GITHUB_TOKEN", ""),
        "api": env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/"),
        "repo": env.get("GITHUB_REPOSITORY", ""),
        "event_name": env.get("GITHUB_EVENT_NAME", ""),
        "event_path": env.get("GITHUB_EVENT_PATH", ""),
        "sha": env.get("GITHUB_SHA", ""),
        "run_url": "",
        "mode": env.get("AAG_MODE", "auto") or "auto",
        "trusted_authors": _csv(env.get("AAG_TRUSTED_AUTHORS", "COPUR")),
        "required_roles": _csv(env.get("AAG_REQUIRED_ROLES", "cicd-devsecops")),
        "bdat_roles": _csv(env.get("AAG_BDAT_ROLES", "business,data,application,technology")),
        "sensitive_roles": _csv(env.get("AAG_SENSITIVE_ROLES", "security,technology")),
        "sensitive_patterns": list(DEFAULT_SENSITIVE) + [p for p in (env.get("AAG_EXTRA_SENSITIVE_PATTERNS", "") or "").split("\n") if p.strip()],
        "gate_authors": _csv(env.get("AAG_GATE_AUTHORS", "COPUR")),
        "audit_merges": (env.get("AAG_AUDIT_MERGES", "true") or "true").lower() == "true",
        "dry_run": (env.get("AAG_DRY_RUN", "false") or "false").lower() == "true",
    }
    try:
        cfg["min_bdat"] = int(env.get("AAG_MIN_BDAT", "2") or "2")
    except ValueError as e:
        raise ConfigError("AAG_MIN_BDAT must be an integer") from e
    server, run_id = env.get("GITHUB_SERVER_URL", "https://github.com"), env.get("GITHUB_RUN_ID", "")
    if run_id and cfg["repo"]:
        cfg["run_url"] = f"{server}/{cfg['repo']}/actions/runs/{run_id}"
    if cfg["mode"] not in ("auto", "evaluate", "audit"):
        raise ConfigError("AAG_MODE must be auto, evaluate or audit")
    for key in ("required_roles", "bdat_roles", "sensitive_roles"):
        bad = [r for r in cfg[key] if r not in KNOWN_ROLES]
        if bad:
            raise ConfigError(f"unknown role(s) in {key}: {bad}")
    if not 0 <= cfg["min_bdat"] <= len(cfg["bdat_roles"]):
        raise ConfigError("AAG_MIN_BDAT must be between 0 and the number of BDAT roles")
    if not cfg["trusted_authors"]:
        raise ConfigError("AAG_TRUSTED_AUTHORS must name at least one login")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", cfg["repo"]):
        raise ConfigError("GITHUB_REPOSITORY must be owner/name")
    for p in cfg["sensitive_patterns"]:
        try:
            re.compile(p)
        except re.error as e:
            raise ConfigError(f"bad sensitive pattern {p!r}: {e}") from e
    if not cfg["token"] and not cfg["dry_run"]:
        raise ConfigError("GITHUB_TOKEN is required")
    return cfg


def parse_verdict(body: str):
    """Return (role, verdict, sha) for exactly one strict verdict line, else None (none, malformed or ambiguous)."""
    found = []
    for line in (body or "").splitlines():
        m = _LINE.match(line.strip())
        if m:
            role, v = ROLE_TOKENS.get(m.group("role")), m.group("v")
            if role is None or v not in VERDICTS:
                return None
            found.append((role, v, m.group("sha")))
    return found[0] if len(found) == 1 else None


def sensitive_files(files: list, patterns: list) -> list:
    rx = [re.compile(p, re.I) for p in patterns]
    return [f for f in files if any(r.search(f) for r in rx)]


def evaluate(items: list, head: str, files: list, cfg: dict) -> dict:
    """items: dicts with author, association, body, kind ('review'|'comment'), commit (reviews only), at (ISO time)."""
    latest, ignored = {}, []
    for it in sorted(items, key=lambda x: x.get("at") or ""):
        parsed = parse_verdict(it.get("body", ""))
        if parsed is None:
            continue
        role, v, sha = parsed
        why = None
        if it.get("author") not in cfg["trusted_authors"] or it.get("association") not in TRUSTED_ASSOCIATIONS:
            why = "untrusted author"
        elif sha != head:
            why = "names an older or other commit"
        elif it.get("kind") == "review" and it.get("commit") != head:
            why = "review submitted on another commit"
        if why:
            ignored.append({"role": role, "reason": why})
            continue
        latest[role] = v
    approved = sorted(r for r, v in latest.items() if v == "APPROVE")
    blocking = sorted(r for r, v in latest.items() if v != "APPROVE")
    missing = [r for r in cfg["required_roles"] if r not in approved]
    bdat = [r for r in cfg["bdat_roles"] if r in approved]
    sens = sensitive_files(files, cfg["sensitive_patterns"])
    sens_ok = (not sens) or any(r in approved for r in cfg["sensitive_roles"])
    ok = not missing and len(bdat) >= cfg["min_bdat"] and sens_ok and not blocking
    reasons = []
    if missing:
        reasons.append("missing " + ",".join(missing))
    if len(bdat) < cfg["min_bdat"]:
        reasons.append(f"BDAT {len(bdat)}/{cfg['min_bdat']}")
    if not sens_ok:
        reasons.append("sensitive change needs " + " or ".join(cfg["sensitive_roles"]))
    if blocking:
        reasons.append("changes requested by " + ",".join(blocking))
    return {"ok": ok, "head": head, "approved_roles": approved, "bdat": bdat, "blocking_roles": blocking,
            "missing": missing, "sensitive_files": sens[:20], "ignored": ignored, "reasons": reasons}


def describe(res: dict) -> str:
    text = ("approved: " + ",".join(res["approved_roles"])) if res["ok"] else ("waiting: " + "; ".join(res["reasons"]))
    return text[:139]


class GitHub:
    def __init__(self, api: str, token: str, opener=urllib.request.urlopen):
        self.api, self._token, self._open = api, token, opener

    def _req(self, method, url, body=None):
        if not url.startswith("http"):
            url = self.api + url
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self._token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "architect-approval-on-head"})
        try:
            with self._open(req, timeout=30) as resp:
                raw = resp.read()
                return (json.loads(raw) if raw else None), resp.headers.get("Link", "")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GitHub API {method} {url.split('?')[0]} -> HTTP {e.code}") from None

    def get(self, path):
        return self._req("GET", path)[0]

    def get_all(self, path):
        out, url = [], path + ("&" if "?" in path else "?") + "per_page=100"
        while url:
            page, link = self._req("GET", url)
            out.extend(page or [])
            m = re.search(r'<([^>]+)>;\s*rel="next"', link or "")
            url = m.group(1) if m else None
        return out

    def post(self, path, body):
        return self._req("POST", path, body)[0]


def _pr_number(event_name: str, event: dict):
    if event_name in ("pull_request", "pull_request_target", "pull_request_review"):
        return event["pull_request"]["number"]
    if event_name == "issue_comment":
        issue = event.get("issue") or {}
        return issue["number"] if "pull_request" in issue else None
    return None


def collect(gh: GitHub, repo: str, number: int):
    pr = gh.get(f"/repos/{repo}/pulls/{number}")
    files = [f["filename"] for f in gh.get_all(f"/repos/{repo}/pulls/{number}/files")]
    items = [{"author": (r.get("user") or {}).get("login"), "association": r.get("author_association"), "body": r.get("body") or "",
              "kind": "review", "commit": r.get("commit_id"), "at": r.get("submitted_at") or ""}
             for r in gh.get_all(f"/repos/{repo}/pulls/{number}/reviews")]
    items += [{"author": (c.get("user") or {}).get("login"), "association": c.get("author_association"), "body": c.get("body") or "",
               "kind": "comment", "commit": None, "at": c.get("updated_at") or c.get("created_at") or ""}
              for c in gh.get_all(f"/repos/{repo}/issues/{number}/comments")]
    return pr, files, items


def run_evaluate(gh: GitHub, cfg: dict, number: int) -> dict:
    pr, files, items = collect(gh, cfg["repo"], number)
    head = pr["head"]["sha"]
    res = evaluate(items, head, files, cfg)
    res["pr"] = number
    if pr.get("state") != "open":
        res["skipped"] = "pull request is not open"
        return res
    if not cfg["dry_run"]:
        gh.post(f"/repos/{cfg['repo']}/statuses/{head}", {"state": "success" if res["ok"] else "failure",
                "context": STATUS_CONTEXT, "description": describe(res), "target_url": cfg["run_url"] or None})
    return res


def run_audit(gh: GitHub, cfg: dict, sha: str) -> dict:
    pulls = gh.get(f"/repos/{cfg['repo']}/commits/{sha}/pulls") or []
    pr = next((p for p in pulls if p.get("merge_commit_sha") == sha and p.get("merged_at")), None)
    res = {"sha": sha, "pr": pr["number"] if pr else None, "flags": []}
    if pr is None:
        res["flags"].append("no merged pull request for this commit (direct push or unknown merge)")
    else:
        head = pr["head"]["sha"]
        statuses = gh.get_all(f"/repos/{cfg['repo']}/commits/{head}/statuses")
        mine = [s for s in statuses if s.get("context") == STATUS_CONTEXT]
        if not mine or mine[0].get("state") != "success":   # the API lists the newest status first
            res["flags"].append(f"{STATUS_CONTEXT} was not success on head {head[:12]}")
        comments = gh.get_all(f"/repos/{cfg['repo']}/issues/{pr['number']}/comments")
        marked = any((c.get("user") or {}).get("login") in cfg["gate_authors"] and any(m.group("sha") == head for m in _MARKER.finditer(c.get("body") or ""))
                     for c in comments)
        if not marked:
            res["flags"].append("no chief-orchestrator MERGE-GATE: PASS marker for the merged head")
    res["ok"] = not res["flags"]
    if not cfg["dry_run"]:
        gh.post(f"/repos/{cfg['repo']}/statuses/{sha}", {"state": "success" if res["ok"] else "failure", "context": AUDIT_CONTEXT,
                "description": ("merged through the orchestrator gate" if res["ok"] else "; ".join(res["flags"]))[:139],
                "target_url": cfg["run_url"] or None})
    return res


def main(env=None, gh=None, out=sys.stdout) -> int:
    env = dict(os.environ if env is None else env)
    try:
        cfg = load_config(env)
    except ConfigError as e:
        print(f"::error::architect-approval-on-head config: {e}", file=out)
        return 2
    event = {}
    if cfg["event_path"] and os.path.exists(cfg["event_path"]):
        with open(cfg["event_path"], encoding="utf-8") as fh:
            event = json.load(fh)
    gh = gh or GitHub(cfg["api"], cfg["token"])
    mode = cfg["mode"]
    if mode == "auto":
        mode = "audit" if cfg["event_name"] == "push" else "evaluate"
    try:
        if mode == "audit":
            if not cfg["audit_merges"]:
                print("audit disabled (AAG_AUDIT_MERGES=false)", file=out)
                return 0
            sha = (event.get("after") or cfg["sha"])
            res = run_audit(gh, cfg, sha)
            print(json.dumps(res, sort_keys=True), file=out)
            for f in res["flags"]:
                print(f"::warning title=merged outside the orchestrator gate::{f}", file=out)
            return 0
        number = _pr_number(cfg["event_name"], event) if event else None
        if number is None and env.get("AAG_PR"):
            number = int(env["AAG_PR"])
        if number is None:
            print("not a pull request event; nothing to evaluate", file=out)
            return 0
        res = run_evaluate(gh, cfg, number)
        print(json.dumps(res, sort_keys=True), file=out)
        if not res["ok"] and "skipped" not in res:
            print(f"::notice title={STATUS_CONTEXT}::{describe(res)}", file=out)
        return 0
    except RuntimeError as e:
        print(f"::error::architect-approval-on-head: {e}", file=out)
        return 1


if __name__ == "__main__":  # run by the integration tests through runpy and as a real subprocess
    sys.exit(main())
