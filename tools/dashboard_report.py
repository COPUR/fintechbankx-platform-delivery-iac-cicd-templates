#!/usr/bin/env python3
"""Wrap verbatim tools/score.py output with @gap telemetry, TOGAF ADM phase breakdown,
evaluated-family gating, and dashboard JSON/Markdown output for PR comments and t89u.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path

import score as mvp_score

COMMENT_MARKER = "<!-- mvp-shippability-score -->"


def parse_results(features_dir: str, result_files: list[str]) -> list[tuple[str, set[str], str]]:
    idx = mvp_score.tag_index(features_dir) if features_dir else {}
    parsed: list[tuple[str, set[str], str]] = []
    for path in result_files:
        if not path or not os.path.exists(path):
            continue
        parsed.extend(mvp_score.from_json(path) if path.endswith(".json") else mvp_score.from_junit(path, idx))
    return parsed


def compute_gap_telemetry(parsed: list[tuple[str, set[str], str]]) -> dict:
    """Count @gap scenarios separately by family so gaps are visible without skewing gates."""
    by_family: dict[str, dict[str, int]] = {}
    for _name, tags, status in parsed:
        if "@gap" not in tags:
            continue
        fam = next((f for f in mvp_score.FAMS if f"@{f}" in tags), "other")
        bucket = by_family.setdefault(fam, {"total": 0, "passed": 0, "failed": 0, "not_run": 0})
        bucket["total"] += 1
        if status == "passed":
            bucket["passed"] += 1
        elif status == "failed":
            bucket["failed"] += 1
        else:
            bucket["not_run"] += 1
    return by_family


def compute_adm_phase_telemetry(parsed: list[tuple[str, set[str], str]]) -> dict:
    """Aggregate scenarios by family x TOGAF ADM phase (@adm-<phase>, else 'mvp')."""
    raw: dict[tuple[str, str], list[int]] = {}
    for _name, tags, status in parsed:
        fam = next((f for f in mvp_score.FAMS if f"@{f}" in tags), None)
        if not fam:
            continue
        phase = next((t[5:] for t in tags if t.startswith("@adm-")), "mvp")
        weight = mvp_score.W.get(next((t for t in tags if t in mvp_score.W), "@p2"), 1)
        bucket = raw.setdefault((fam, phase), [0, 0, 0, 0])
        bucket[0] += 1
        bucket[2] += weight
        if status == "passed":
            bucket[1] += 1
            bucket[3] += weight

    out: dict[str, dict[str, dict]] = {}
    for fam in mvp_score.FAMS:
        fam_phases: dict[str, dict] = {}
        for phase in ["mvp", *mvp_score.PHASES]:
            if (fam, phase) in raw:
                total, passed, total_w, got_w = raw[(fam, phase)]
                fam_phases[phase] = {
                    "scenarios": total,
                    "passed": passed,
                    "weighted_score_pct": round(100.0 * got_w / total_w, 1) if total_w else 0.0,
                }
        if fam_phases:
            out[fam] = fam_phases
    return out


def is_evaluated_shippable(rep: dict, evaluated_families: list[str]) -> bool:
    """Return True iff evaluated_families is non-empty and every evaluated family has a shippable version."""
    fams = [f for f in evaluated_families if f in mvp_score.FAMS]
    if not fams:
        return False
    for fam in fams:
        versions = rep.get(fam) or []
        if not versions or not any(row.get("shippable") is True for row in versions):
            return False
    return True


def build_dashboard(
    score_report: dict,
    gates: dict,
    evaluated_families: list[str],
    gap_telemetry: dict,
    adm_phases: dict | None = None,
    coverage_summary: dict | None = None,
    status: str = "ok",
) -> dict:
    fams_out = {}
    shippable_fams = 0
    for fam in mvp_score.FAMS:
        versions = score_report.get(fam, [])
        fam_shippable = bool(versions) and any(row.get("shippable") is True for row in versions)
        if fam_shippable:
            shippable_fams += 1
        fams_out[fam] = {
            "versions": versions,
            "gates": gates.get(fam, {}),
            "shippable": fam_shippable,
            "gap_scenarios": gap_telemetry.get(fam, {"total": 0, "passed": 0, "failed": 0, "not_run": 0}),
            "adm_phases": (adm_phases or {}).get(fam, {}),
        }

    eval_list = [f for f in evaluated_families if f in mvp_score.FAMS]
    dashboard = {
        "schemaVersion": "1.0",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": status,
        "evaluated_families": eval_list,
        "shippable": is_evaluated_shippable(score_report, eval_list),
        "families_shippable_count": shippable_fams,
        "families": fams_out,
        "gap_scenarios": gap_telemetry,
        "adm_phases": adm_phases or {},
    }
    if coverage_summary is not None:
        dashboard["coverage_summary"] = {
            "overallPercent": coverage_summary.get("coverage", {}).get("overallPercent"),
            "minThreshold": coverage_summary.get("coverage", {}).get("minThreshold"),
            "thresholdPassed": coverage_summary.get("coverage", {}).get("thresholdPassed"),
            "tests": coverage_summary.get("tests", {}),
        }
    return dashboard


def render_comment_markdown(
    score_md: str,
    dashboard: dict,
    tag_expression: str = "",
) -> str:
    lines = [COMMENT_MARKER, "## MVP Shippability Score", ""]
    if score_md.strip():
        lines.append(score_md.strip())
    else:
        lines.append("_No Cucumber JSON or JUnit XML acceptance results were produced for this run (fail-closed: `shippable=false`)._")

    gaps = {k: v for k, v in (dashboard.get("gap_scenarios") or {}).items() if v.get("total", 0) > 0}
    if gaps:
        lines += ["", "### `@gap` Scenarios (Reported Separately)", "", "| Family | Total | Passed | Failed | Not Run |", "|---|---:|---:|---:|---:|"]
        for fam, b in sorted(gaps.items()):
            lines.append(f"| {fam.upper()} | {b['total']} | {b['passed']} | {b['failed']} | {b['not_run']} |")

    cov = dashboard.get("coverage_summary")
    if cov:
        pct = cov.get("overallPercent")
        pct_str = f"{pct:.2f}%" if isinstance(pct, (int, float)) else "N/A"
        tests = cov.get("tests", {})
        lines += [
            "",
            f"**Workspace Coverage Summary:** `{pct_str}` "
            f"(tests: `{tests.get('passed', 0)}/{tests.get('total', 0)} passed`, "
            f"`{tests.get('failed', 0)} failed`, `{tests.get('skipped', 0)} skipped`)",
        ]

    eval_fams = ", ".join(f.upper() for f in dashboard.get("evaluated_families") or []) or "none"
    lines += [
        "",
        f"**Evaluated Family Gate ({eval_fams}):** `shippable={'true' if dashboard.get('shippable') else 'false'}`",
    ]
    if tag_expression:
        lines.append(f"_Tag filter: `{tag_expression}`_")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Build dashboard JSON/Markdown from verbatim tools/score.py output.")
    ap.add_argument("--score-json", default="", help="JSON written by tools/score.py")
    ap.add_argument("--score-md", default="", help="Markdown written by tools/score.py")
    ap.add_argument("--gates", default="gates.json", help="gates.json path")
    ap.add_argument("--features", default="features", help="Features directory for @gap and ADM telemetry")
    ap.add_argument("--coverage-summary", default="", help="Optional coverage-summary.json")
    ap.add_argument("--evaluated-families", default="", help="Comma-separated families under gate")
    ap.add_argument("--tag-expression", default="", help="Tag expression used in CI run")
    ap.add_argument("--status", default="ok", help="Overall telemetry status label")
    ap.add_argument("--out-json", required=True, help="Output dashboard JSON path")
    ap.add_argument("--out-md", required=True, help="Output comment/summary Markdown path")
    ap.add_argument("results", nargs="*", help="Result files passed to score.py")
    args = ap.parse_args()

    score_rep = json.loads(Path(args.score_json).read_text(encoding="utf-8")) if args.score_json and Path(args.score_json).is_file() else {}
    score_md = Path(args.score_md).read_text(encoding="utf-8") if args.score_md and Path(args.score_md).is_file() else ""
    gates = json.loads(Path(args.gates).read_text(encoding="utf-8")) if args.gates and Path(args.gates).is_file() else {}
    cov = json.loads(Path(args.coverage_summary).read_text(encoding="utf-8")) if args.coverage_summary and Path(args.coverage_summary).is_file() else None
    eval_fams = [f.strip().lower() for f in args.evaluated_families.split(",") if f.strip()]
    parsed = parse_results(args.features, args.results)
    gaps = compute_gap_telemetry(parsed)
    adm_phases = compute_adm_phase_telemetry(parsed)

    dash = build_dashboard(
        score_report=score_rep,
        gates=gates,
        evaluated_families=eval_fams,
        gap_telemetry=gaps,
        adm_phases=adm_phases,
        coverage_summary=cov,
        status=args.status,
    )
    md = render_comment_markdown(score_md, dash, tag_expression=args.tag_expression)

    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(dash, indent=2) + "\n", encoding="utf-8")

    out_md = Path(args.out_md)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(md, encoding="utf-8")

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"shippable={'true' if dash['shippable'] else 'false'}\n")


if __name__ == "__main__":
    main()
