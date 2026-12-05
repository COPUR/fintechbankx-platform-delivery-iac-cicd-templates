#!/usr/bin/env python3
"""Determine MVP tag expression and changed .feature files for PR regression gates."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

VALID_FAMILIES = ("opf", "cbdc", "lend", "evpnc", "den", "msf")
SAFE_TAG_EXPR_RE = re.compile(r"^[A-Za-z0-9_@().\s-]+$")
FEATURE_FAMILY_TAG_RE = re.compile(r"@(opf|cbdc|lend|evpnc|den|msf)\b")


def changed_files(base_sha: str, head_sha: str) -> list[str]:
    if not base_sha or not head_sha or base_sha == "0" * 40:
        return []
    proc = subprocess.run(
        ["git", "diff", "--name-only", base_sha, head_sha],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def infer_touched_families(files: list[str], features_dir: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def _add(fam: str) -> None:
        if fam in VALID_FAMILIES and fam not in seen:
            seen.add(fam)
            found.append(fam)

    for rel in files:
        lower = rel.lower()
        for fam in VALID_FAMILIES:
            if re.search(rf"(^|[/._-]){fam}($|[/._-])", lower):
                _add(fam)
        if rel.endswith(".feature"):
            candidate = Path(rel)
            if not candidate.is_file() and features_dir.is_dir():
                candidate = features_dir / Path(rel).name
            if candidate.is_file():
                try:
                    text = candidate.read_text(encoding="utf-8")
                    for m in FEATURE_FAMILY_TAG_RE.finditer(text):
                        _add(m.group(1))
                except OSError:
                    pass
    return found


def build_tag_expression(explicit_tags: str, explicit_family: str, touched_families: list[str]) -> str:
    if explicit_tags.strip():
        expr = explicit_tags.strip()
        if not SAFE_TAG_EXPR_RE.match(expr):
            raise ValueError(f"Unsafe tag expression rejected: {expr!r}")
        return expr

    families: list[str] = []
    if explicit_family.strip():
        fam = explicit_family.strip().lower()
        if fam not in VALID_FAMILIES:
            raise ValueError(f"Unknown family {explicit_family!r}; expected one of {', '.join(VALID_FAMILIES)}")
        families.append(fam)
    for fam in touched_families:
        if fam not in families:
            families.append(fam)

    if not families:
        return "@mvp and @smoke"
    fam_clauses = " or ".join(f"(@mvp and @{fam})" for fam in families)
    return f"(@mvp and @smoke) or {fam_clauses}"


def main() -> None:
    ap = argparse.ArgumentParser(description="Compute Cucumber tag expression and changed .feature files.")
    ap.add_argument("--features-dir", default="features")
    ap.add_argument("--family", default="")
    ap.add_argument("--tags", default="")
    ap.add_argument("--base-sha", default="")
    ap.add_argument("--head-sha", default="")
    ap.add_argument("--changed-features-out", default=".fbx-changed-features.txt")
    args = ap.parse_args()

    files = changed_files(args.base_sha, args.head_sha)
    features_dir = Path(args.features_dir)
    changed_features = [f for f in files if f.endswith(".feature") and Path(f).is_file()]
    touched = infer_touched_families(files, features_dir)
    tag_expr = build_tag_expression(args.tags, args.family, touched)

    out_list = Path(args.changed_features_out)
    out_list.write_text("\n".join(changed_features) + ("\n" if changed_features else ""), encoding="utf-8")

    gh_out = os.environ.get("GITHUB_OUTPUT")
    merged_families: list[str] = []
    if args.family.strip().lower() in VALID_FAMILIES:
        merged_families.append(args.family.strip().lower())
    for fam in touched:
        if fam not in merged_families:
            merged_families.append(fam)

    lines = [
        f"tag_expression={tag_expr}",
        f"families={','.join(merged_families)}",
        f"changed_features_count={len(changed_features)}",
        f"changed_features_file={out_list}",
    ]
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    sys.stdout.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
