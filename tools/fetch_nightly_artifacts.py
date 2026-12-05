#!/usr/bin/env python3
"""Fetch latest default-branch coverage and Cucumber/JUnit artifacts across family repos.

Safe extraction guards against Zip Slip and unbounded payloads; unreachable repos or
missing tokens fail closed without aborting remaining families.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from refresh_gates import FAMS, REPO_SLUG_RE, _github_get_json

COVERAGE_ARTIFACT_RE = re.compile(r"(coverage|jacoco)", re.I)
RESULTS_ARTIFACT_RE = re.compile(r"(cucumber|junit|regression|test-results|behave)", re.I)
ALLOWED_EXTS = {".json", ".xml"}
MAX_ENTRY_BYTES = 25 * 1024 * 1024


class _NoAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip Authorization header on cross-origin artifact blob redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and not newurl.startswith("https://api.github.com/"):
            new_req.remove_header("Authorization")
        return new_req


def _download_bytes(url: str, token: str | None) -> bytes | None:
    if not url.startswith("https://api.github.com/"):
        raise ValueError(f"Unsupported artifact URL: {url}")
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "fbx-mvp-nightly-score/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        },
    )
    opener = urllib.request.build_opener(_NoAuthRedirectHandler)
    try:
        with opener.open(req, timeout=30) as resp:
            return resp.read()
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError):
        return None


def _safe_extract_zip(raw_zip: bytes, dest_dir: Path) -> list[Path]:
    extracted: list[Path] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        for info in zf.infolist():
            if info.is_dir() or info.file_size > MAX_ENTRY_BYTES:
                continue
            # Reject symlinks
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                continue
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            if rel.suffix.lower() not in ALLOWED_EXTS:
                continue
            target = (dest_dir / rel).resolve()
            if dest_resolved not in target.parents:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                dst.write(src.read(MAX_ENTRY_BYTES + 1))
            extracted.append(target)
    return extracted


def fetch_artifacts(
    family_repos: dict,
    coverage_dir: Path,
    results_dir: Path,
    token: str | None,
    api_base: str = "https://api.github.com",
) -> dict:
    summary = {"coverage_files": [], "result_files": [], "repos_checked": 0}
    for fam in FAMS:
        for repo in family_repos.get(fam, {}).get("repositories", []):
            if not REPO_SLUG_RE.match(repo):
                continue
            summary["repos_checked"] += 1
            repo_name = repo.split("/", 1)[-1]
            status, meta = _github_get_json(api_base, f"repos/{repo}", token)
            if status != 200 or not isinstance(meta, dict):
                continue
            branch = meta.get("default_branch", "main")
            status, runs_meta = _github_get_json(
                api_base,
                f"repos/{repo}/actions/runs?branch={branch}&status=completed&per_page=10",
                token,
            )
            if status != 200 or not isinstance(runs_meta, dict):
                continue
            runs = runs_meta.get("workflow_runs") or []
            seen_artifacts: set[str] = set()
            for run in runs[:3]:
                run_id = run.get("id")
                if not isinstance(run_id, int):
                    continue
                astatus, art_meta = _github_get_json(
                    api_base, f"repos/{repo}/actions/runs/{run_id}/artifacts", token
                )
                if astatus != 200 or not isinstance(art_meta, dict):
                    continue
                for art in art_meta.get("artifacts", []):
                    name = str(art.get("name", ""))
                    dl_url = str(art.get("archive_download_url", ""))
                    if art.get("expired") or not dl_url.startswith("https://api.github.com/"):
                        continue
                    if name in seen_artifacts:
                        continue
                    is_cov = bool(COVERAGE_ARTIFACT_RE.search(name))
                    is_res = bool(RESULTS_ARTIFACT_RE.search(name))
                    if not is_cov and not is_res:
                        continue
                    raw = _download_bytes(dl_url, token)
                    if not raw:
                        continue
                    seen_artifacts.add(name)
                    if is_cov:
                        paths = _safe_extract_zip(raw, coverage_dir / fam / repo_name / name)
                        summary["coverage_files"].extend(str(p) for p in paths)
                    if is_res:
                        paths = _safe_extract_zip(raw, results_dir / fam / repo_name / name)
                        summary["result_files"].extend(str(p) for p in paths)
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="Fetch latest nightly coverage & test result artifacts from COPUR repos.")
    ap.add_argument("--family-map", default="tools/family-repos.json")
    ap.add_argument("--coverage-dir", default="out/nightly/coverage")
    ap.add_argument("--results-dir", default="out/nightly/results")
    ap.add_argument("--api-base", default="https://api.github.com")
    ap.add_argument("--manifest-out", default="out/nightly/fetched-manifest.json")
    args = ap.parse_args()

    family_repos = json.loads(Path(args.family_map).read_text(encoding="utf-8"))
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or None
    summary = fetch_artifacts(
        family_repos=family_repos,
        coverage_dir=Path(args.coverage_dir),
        results_dir=Path(args.results_dir),
        token=token,
        api_base=args.api_base,
    )
    out = Path(args.manifest_out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Checked {summary['repos_checked']} repo(s): {len(summary['coverage_files'])} coverage file(s), {len(summary['result_files'])} result file(s).")


if __name__ == "__main__":
    main()
