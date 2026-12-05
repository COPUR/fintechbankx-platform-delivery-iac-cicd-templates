#!/usr/bin/env python3
"""Compute per-family and per-version MVP shippability from Cucumber JSON or JUnit XML.

Usage:
  python3 tools/score.py --features features/ --gates gates.json --md score.md --json score.json results/*.json
  python3 tools/score.py --features features/ --gates gates.json --junit results/*.xml
"""
import argparse
import datetime
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict

W = {"@p0": 3, "@p1": 2, "@p2": 1}
FAMS = ["opf", "cbdc", "lend", "evpnc", "den", "msf"]
COMMENT_MARKER = "<!-- mvp-shippability-score -->"


def ver(tag: str) -> tuple[int, ...]:
    match = re.match(r"@mvp-v(\d+)\.(\d+)", tag)
    return (int(match.group(1)), int(match.group(2))) if match else (99, 99)


def tag_index(features_dir: str) -> dict[str, set[str]]:
    """Map scenario name -> set of inherited+own tags from .feature files."""
    idx: dict[str, set[str]] = {}
    if not features_dir or not os.path.isdir(features_dir):
        return idx
    for root, _, files in os.walk(features_dir):
        for fn in sorted(files):
            if not fn.endswith(".feature"):
                continue
            ftags: list[str] = []
            stags: list[str] = []
            in_feat = False
            with open(os.path.join(root, fn), encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.strip()
                    if line.startswith("@"):
                        (stags if in_feat else ftags).extend(line.split())
                    elif line.startswith("Feature:"):
                        in_feat = True
                    elif line.startswith(("Scenario:", "Scenario Outline:")):
                        name = line.split(":", 1)[1].strip()
                        idx[name] = set(ftags + stags)
                        stags = []
    return idx


def from_json(path: str) -> list[tuple[str, set[str], str]]:
    """Return [(name, tags, status)] from a Cucumber JSON report."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    out: list[tuple[str, set[str], str]] = []
    for feat in data:
        ftags = {t["name"] for t in feat.get("tags", [])}
        for el in feat.get("elements", []):
            if el.get("type") == "background":
                continue
            tags = ftags | {t["name"] for t in el.get("tags", [])}
            steps = el.get("steps", [])
            statuses = {s.get("result", {}).get("status", "failed") for s in steps}
            if not steps or "failed" in statuses:
                st = "failed"
            elif statuses <= {"passed"}:
                st = "passed"
            else:
                st = "skipped"
            out.append((el.get("name", ""), tags, st))
    return out


def from_junit(path: str, idx: dict[str, set[str]]) -> list[tuple[str, set[str], str]]:
    """Return [(name, tags, status)] from JUnit XML, matched to .feature tags."""
    tree = ET.parse(path)
    out: list[tuple[str, set[str], str]] = []
    for tc in tree.getroot().iter("testcase"):
        name = tc.attrib.get("name", "")
        # Cucumber JUnit appends example row numbers; strip trailing ' #1' etc.
        clean = re.sub(r"\s*#\d+$", "", name)
        tags = set(idx.get(name) or idx.get(clean) or set())
        if tc.find("failure") is not None or tc.find("error") is not None:
            st = "failed"
        elif tc.find("skipped") is not None:
            st = "skipped"
        else:
            st = "passed"
        out.append((name, tags, st))
    return out


def _empty_bucket() -> dict:
    return {
        "n": 0,
        "pass": 0,
        "fail": 0,
        "skip": 0,
        "w": 0,
        "p": 0,
        "p0_t": 0,
        "p0_p": 0,
    }


def score(results: list[tuple[str, set[str], str]], gates: dict) -> dict:
    fam: dict[str, dict] = defaultdict(_empty_bucket)
    vs: dict[str, dict] = defaultdict(lambda: {"n": 0, "pass": 0, "w": 0, "p": 0, "p0_t": 0, "p0_p": 0})
    for _name, tags, st in results:
        if "@mvp" not in tags:
            continue
        p = next((t for t in tags if t in W), "@p2")
        w = W[p]
        f = next((t[1:] for t in tags if t[1:] in FAMS), "other")
        v = next((t for t in tags if t.startswith("@mvp-v")), "@mvp-v1.0")
        for bucket in (fam[f], vs[v]):
            bucket["n"] += 1
            if st == "passed":
                bucket["pass"] += 1
                bucket["p"] += w
            elif "fail" in bucket and st == "failed":
                bucket["fail"] += 1
            elif "skip" in bucket:
                bucket["skip"] += 1
            bucket["w"] += w
            if p == "@p0":
                bucket["p0_t"] += 1
                if st == "passed":
                    bucket["p0_p"] += 1

    # Cumulative versions: v1.1 includes v1.0, etc.
    ordered_v = sorted(vs, key=ver)
    cum_v: dict[str, dict] = {}
    acc = {"n": 0, "pass": 0, "w": 0, "p": 0, "p0_t": 0, "p0_p": 0}
    for v in ordered_v:
        for k in acc:
            acc[k] += vs[v][k]
        cum_v[v] = dict(acc)

    report: dict = {"families": {}, "versions": {}}
    shippable_count = 0
    total_weighted_possible = 0
    total_weighted_earned = 0

    for f in FAMS:
        d = fam[f]
        g = gates.get(f, {})
        gates_ok = (
            g.get("ci_green") is True
            and g.get("coverage_85") is True
            and g.get("no_critical_dependabot") is True
        )
        weighted = round(d["p"] / d["w"] * 100, 1) if d["w"] else 0.0
        p0_pct = round(d["p0_p"] / d["p0_t"] * 100, 1) if d["p0_t"] else 0.0
        shippable = p0_pct == 100.0 and weighted >= 90.0 and gates_ok
        if shippable:
            shippable_count += 1
        total_weighted_possible += d["w"]
        total_weighted_earned += d["p"]
        report["families"][f] = {
            **d,
            "weighted_score_pct": weighted,
            "p0_pass_pct": p0_pct,
            "gates": g,
            "gates_ok": gates_ok,
            "shippable": shippable,
        }

    for v, d in cum_v.items():
        weighted = round(d["p"] / d["w"] * 100, 1) if d["w"] else 0.0
        p0_pct = round(d["p0_p"] / d["p0_t"] * 100, 1) if d["p0_t"] else 0.0
        report["versions"][v] = {**d, "weighted_score_pct": weighted, "p0_pass_pct": p0_pct}

    report["generated_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    report["overall"] = {
        "families_total": len(FAMS),
        "families_shippable": shippable_count,
        "weighted_score_pct": round(total_weighted_earned / total_weighted_possible * 100, 1)
        if total_weighted_possible
        else 0.0,
    }
    return report


def render_markdown(rep: dict, coverage_summary: dict | None = None) -> str:
    lines = [
        COMMENT_MARKER,
        "## MVP Shippability Score",
        "",
        "| Family | Scenarios | Pass | P0 Pass | Weighted Score | CI | Cov>=85% | Sec | Shippable |",
        "|---|---:|---:|---:|---:|:---:|:---:|:---:|:---:|",
    ]
    for f, r in rep["families"].items():
        g = r["gates"]
        yn = lambda k: "PASS" if g.get(k) is True else ("FAIL" if g.get(k) is False else "?")
        ship = "YES" if r["shippable"] else "NO"
        lines.append(
            f"| {f.upper()} | {r['n']} | {r['pass']} | {r['p0_pass_pct']}% | "
            f"{r['weighted_score_pct']}% | {yn('ci_green')} | {yn('coverage_85')} | "
            f"{yn('no_critical_dependabot')} | **{ship}** |"
        )
    if rep["versions"]:
        lines += [
            "",
            "| Cumulative Version | Scenarios | Pass | P0 Pass | Weighted Score |",
            "|---|---:|---:|---:|---:|",
        ]
        for v, r in rep["versions"].items():
            lines.append(
                f"| `{v}` | {r['n']} | {r['pass']} | {r['p0_pass_pct']}% | {r['weighted_score_pct']}% |"
            )
    if coverage_summary:
        cov = coverage_summary.get("coverage", {})
        overall_cov = cov.get("overallPercent")
        cov_str = f"{overall_cov:.2f}%" if isinstance(overall_cov, (int, float)) else "N/A"
        tests = coverage_summary.get("tests", {})
        lines += [
            "",
            f"**Workspace Coverage Summary:** `{cov_str}` "
            f"(tests: `{tests.get('passed', 0)}/{tests.get('total', 0)} passed`, "
            f"`{tests.get('failed', 0)} failed`, `{tests.get('skipped', 0)} skipped`)",
        ]
    lines.append("")
    return "\n".join(lines)


def _write_text(path: str, content: str) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)


def main() -> None:
    ap = argparse.ArgumentParser(description="Score MVP acceptance tests against shippability gates.")
    ap.add_argument("--features", default="features", help="Path to .feature files (used to map JUnit XML names to tags)")
    ap.add_argument("--gates", default="gates.json", help="Path to gates.json")
    ap.add_argument("--coverage-summary", default="", help="Optional path to coverage-summary.json")
    ap.add_argument("--md", help="Write Markdown table here")
    ap.add_argument("--json", help="Write JSON report here")
    ap.add_argument("--junit", action="store_true", help="Treat positional inputs as JUnit XML instead of Cucumber JSON")
    ap.add_argument("results", nargs="*", help="Cucumber JSON or JUnit XML files (supports empty list -> 0 scenarios)")
    a = ap.parse_args()

    idx = tag_index(a.features)
    res: list[tuple[str, set[str], str]] = []
    for p in a.results:
        if not os.path.exists(p):
            raise FileNotFoundError(f"Result file not found: {p}")
        if a.junit or p.endswith(".xml"):
            res.extend(from_junit(p, idx))
        else:
            res.extend(from_json(p))

    gates: dict = {}
    if a.gates and os.path.exists(a.gates):
        with open(a.gates, encoding="utf-8") as fh:
            gates = json.load(fh)

    coverage_summary: dict | None = None
    if a.coverage_summary and os.path.exists(a.coverage_summary):
        with open(a.coverage_summary, encoding="utf-8") as fh:
            coverage_summary = json.load(fh)

    rep = score(res, gates)
    if coverage_summary is not None:
        rep["coverage_summary"] = {
            "overallPercent": coverage_summary.get("coverage", {}).get("overallPercent"),
            "minThreshold": coverage_summary.get("coverage", {}).get("minThreshold"),
            "thresholdPassed": coverage_summary.get("coverage", {}).get("thresholdPassed"),
            "tests": coverage_summary.get("tests", {}),
        }

    md = render_markdown(rep, coverage_summary=coverage_summary)
    if a.md:
        _write_text(a.md, md)
    if a.json:
        _write_text(a.json, json.dumps(rep, indent=2) + "\n")
    sys.stdout.write(md)


if __name__ == "__main__":
    main()
