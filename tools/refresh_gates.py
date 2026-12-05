#!/usr/bin/env python3
"""Refresh gates.json from CI workflow status, per-repo coverage >= 85%, and Dependabot alerts.

Fail-closed by design:
- Every repository in a family must individually meet coverage >= 85% (all >= threshold,
  never averaged across repos or modules).
- Unverified or unreachable signals stay ``null`` (never coerced to ``true``).
- Never logs credentials or passes untrusted strings to a shell.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

FAMS = ("opf", "cbdc", "lend", "evpnc", "den", "msf")
REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GREEN_CONCLUSIONS = {"success"}
FAIL_CONCLUSIONS = {"failure", "cancelled", "timed_out", "action_required", "startup_failure"}


def _github_get_json(api_base: str, rel_path: str, token: str | None) -> tuple[int, object | None]:
    if not api_base.startswith("https://api.github.com"):
        raise ValueError(f"Unsupported GitHub API base: {api_base}")
    url = f"{api_base.rstrip('/')}/{rel_path.lstrip('/')}"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "fbx-mvp-nightly-score/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return 0, None


def _jacoco_line_pct(xml_path: Path) -> float | None:
    try:
        root = ET.parse(xml_path).getroot()
    except (ET.ParseError, OSError):
        return None
    for child in root:
        if child.tag == "counter" and child.attrib.get("type") == "LINE":
            covered = int(child.attrib.get("covered", 0))
            missed = int(child.attrib.get("missed", 0))
            total = covered + missed
            return (covered / total * 100.0) if total > 0 else None
    return None


def _evaluate_dir_coverage(target_dir: Path, threshold: float) -> tuple[bool | None, str]:
    """Evaluate all coverage reports in one repo directory; every report must be >= threshold."""
    summary = target_dir / "coverage-summary.json"
    if summary.is_file():
        try:
            data = json.loads(summary.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None, f"error({summary.name})"
        pct = data.get("coverage", {}).get("overallPercent")
        if isinstance(pct, (int, float)):
            return pct >= threshold, f"{pct:.2f}%"
        return None, f"missing-pct({summary.name})"

    pcts = [p for xml in sorted(target_dir.rglob("jacoco*.xml")) if (p := _jacoco_line_pct(xml)) is not None]
    if pcts:
        # Every report must satisfy threshold individually; never average across modules.
        return all(p >= threshold for p in pcts), f"jacoco-min={min(pcts):.2f}%"

    for cov_file in sorted(target_dir.rglob("coverage-summary*.json")):
        try:
            data = json.loads(cov_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        pct = data.get("coverage", {}).get("overallPercent")
        if isinstance(pct, (int, float)):
            return pct >= threshold, f"{pct:.2f}%"

    return None, "unverified"


def _combine_bool(values: list[bool | None]) -> bool | None:
    if not values:
        return None
    if any(v is False for v in values):
        return False
    if all(v is True for v in values):
        return True
    return None


def evaluate_local_coverage(
    family: str,
    coverage_dir: Path | None,
    threshold: float = 85.0,
    repositories: list[str] | None = None,
) -> tuple[bool | None, str]:
    """Require ALL repos in the family (or all discovered family reports) to meet >= threshold."""
    if coverage_dir is None or not coverage_dir.is_dir():
        return None, "coverage=unverified(no-dir)"

    repos = list(repositories or [])
    if repos:
        per_repo_results: list[bool | None] = []
        notes: list[str] = []
        for repo in repos:
            repo_name = repo.split("/", 1)[-1]
            repo_dir = coverage_dir / family / repo_name
            if not repo_dir.is_dir():
                repo_dir = coverage_dir / family / repo.replace("/", "__")
            if repo_dir.is_dir():
                ok, note = _evaluate_dir_coverage(repo_dir, threshold)
            else:
                ok, note = None, "missing-repo-dir"
            per_repo_results.append(ok)
            notes.append(f"{repo_name}:{note}")
        combined = _combine_bool(per_repo_results)
        return combined, f"coverage=({','.join(notes)})"

    family_dir = coverage_dir / family
    if family_dir.is_dir():
        ok, note = _evaluate_dir_coverage(family_dir, threshold)
        return ok, f"coverage={note}"

    flat_summary = coverage_dir / f"{family}-coverage-summary.json"
    if flat_summary.is_file():
        try:
            data = json.loads(flat_summary.read_text(encoding="utf-8"))
            pct = data.get("coverage", {}).get("overallPercent")
            if isinstance(pct, (int, float)):
                return pct >= threshold, f"coverage={pct:.2f}%"
        except (OSError, json.JSONDecodeError):
            return None, f"coverage=error({flat_summary.name})"

    return None, "coverage=unverified"


def evaluate_repo_ci(api_base: str, repo: str, token: str | None) -> tuple[bool | None, str]:
    if not REPO_SLUG_RE.match(repo):
        return None, f"{repo}:invalid-slug"

    status, repo_meta = _github_get_json(api_base, f"repos/{repo}", token)
    if status != 200 or not isinstance(repo_meta, dict):
        return None, f"{repo}:repo-http-{status}"
    default_branch = repo_meta.get("default_branch", "main")

    status, runs_meta = _github_get_json(
        api_base,
        f"repos/{repo}/actions/runs?branch={default_branch}&status=completed&per_page=30",
        token,
    )
    if status != 200 or not isinstance(runs_meta, dict):
        return None, f"{repo}:runs-http-{status}"

    runs = runs_meta.get("workflow_runs") or []
    if not runs:
        return None, f"{repo}:no-completed-runs"

    latest_by_workflow: dict[int, dict] = {}
    for run in runs:
        wf_id = run.get("workflow_id")
        if isinstance(wf_id, int) and wf_id not in latest_by_workflow:
            latest_by_workflow[wf_id] = run

    conclusions = {r.get("conclusion") for r in latest_by_workflow.values()}
    if conclusions & FAIL_CONCLUSIONS:
        return False, f"{repo}:ci-failed"
    if conclusions and conclusions <= GREEN_CONCLUSIONS:
        return True, f"{repo}:ci-green({len(latest_by_workflow)}wf)"
    return None, f"{repo}:ci-inconclusive"


def evaluate_repo_dependabot(api_base: str, repo: str, token: str | None) -> tuple[bool | None, str]:
    if not REPO_SLUG_RE.match(repo):
        return None, f"{repo}:invalid-slug"

    status, alerts = _github_get_json(
        api_base,
        f"repos/{repo}/dependabot/alerts?state=open&severity=critical&per_page=1",
        token,
    )
    if status == 200 and isinstance(alerts, list):
        if len(alerts) == 0:
            return True, f"{repo}:dependabot-0-critical"
        return False, f"{repo}:dependabot-critical-open"
    return None, f"{repo}:dependabot-http-{status}"


def refresh_gates(
    base_gates: dict,
    family_repos: dict,
    coverage_dir: Path | None = None,
    github_live: bool = False,
    token: str | None = None,
    api_base: str = "https://api.github.com",
    coverage_threshold: float = 85.0,
) -> dict:
    updated: dict = {}
    if "_comment" in base_gates:
        updated["_comment"] = base_gates["_comment"]
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    for fam in FAMS:
        prev = dict(base_gates.get(fam, {}))
        repos = list(family_repos.get(fam, {}).get("repositories", []))
        evidence_parts: list[str] = [f"refreshed={now}"]

        cov_bool, cov_note = evaluate_local_coverage(
            fam,
            coverage_dir,
            threshold=coverage_threshold,
            repositories=repos,
        )
        evidence_parts.append(cov_note)

        ci_bool: bool | None = prev.get("ci_green")
        sec_bool: bool | None = prev.get("no_critical_dependabot")

        if github_live and repos:
            ci_results: list[bool | None] = []
            sec_results: list[bool | None] = []
            for repo in repos:
                ci_r, ci_note = evaluate_repo_ci(api_base, repo, token)
                sec_r, sec_note = evaluate_repo_dependabot(api_base, repo, token)
                ci_results.append(ci_r)
                sec_results.append(sec_r)
                evidence_parts.append(ci_note)
                evidence_parts.append(sec_note)
            ci_bool = _combine_bool(ci_results)
            sec_bool = _combine_bool(sec_results)
        elif github_live and not repos:
            ci_bool = None
            sec_bool = None
            evidence_parts.append("repos=unconfigured")

        if cov_bool is not None:
            resolved_cov: bool | None = cov_bool
        else:
            resolved_cov = None if github_live else prev.get("coverage_85")

        updated[fam] = {
            "ci_green": ci_bool,
            "coverage_85": resolved_cov,
            "no_critical_dependabot": sec_bool,
            "evidence": "; ".join(evidence_parts),
        }
    return updated


def main() -> None:
    ap = argparse.ArgumentParser(description="Refresh MVP gates.json for nightly scoring.")
    ap.add_argument("--gates", default="gates.json", help="Input baseline gates.json")
    ap.add_argument("--family-map", default="tools/family-repos.json", help="Path to family-repos.json")
    ap.add_argument("--coverage-dir", default="", help="Optional directory containing per-family/per-repo coverage artifacts")
    ap.add_argument("--github-live", action="store_true", help="Query GitHub REST API for live CI & Dependabot status")
    ap.add_argument("--api-base", default="https://api.github.com", help="GitHub REST API base URL")
    ap.add_argument("--min-coverage", type=float, default=85.0, help="Coverage threshold percent (default: 85.0)")
    ap.add_argument("--out", default="", help="Output path (defaults to overwriting --gates)")
    args = ap.parse_args()

    base_gates = json.loads(Path(args.gates).read_text(encoding="utf-8")) if Path(args.gates).is_file() else {}
    family_repos = json.loads(Path(args.family_map).read_text(encoding="utf-8")) if Path(args.family_map).is_file() else {}
    cov_dir = Path(args.coverage_dir) if args.coverage_dir else None
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or None

    refreshed = refresh_gates(
        base_gates=base_gates,
        family_repos=family_repos,
        coverage_dir=cov_dir,
        github_live=args.github_live,
        token=token,
        api_base=args.api_base,
        coverage_threshold=args.min_coverage,
    )
    out_path = Path(args.out or args.gates)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(refreshed, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
