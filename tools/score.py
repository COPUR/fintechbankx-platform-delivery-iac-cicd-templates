#!/usr/bin/env python3
"""Shippability score per family and MVP version.

Inputs (any mix, repeatable):  Cucumber JSON / behave JSON (-f json)  or  JUnit XML (Cucumber-JVM, behave, pytest-bdd).
Tags come from the result file when present (JSON) or from the .feature files (JUnit fallback, matched by scenario name).

Score(version) = sum(weight of passed scenarios) / sum(weight of all scenarios) over every scenario tagged
@mvp-vX.Y with X.Y <= version (versions are cumulative). Weights: @p0=3, @p1=2, @p2=1.
Shippable(version) = P0 pass rate 100% AND weighted score >= 90% AND gates (ci_green, coverage_85,
no_critical_dependabot) all true in gates.json. Unknown (null) gates count as not met.

Usage: python tools/score.py [--features DIR] [--gates gates.json] [--md OUT.md] [--json OUT.json] RESULT [RESULT ...]
"""
import argparse, glob, json, os, re, sys, xml.etree.ElementTree as ET
from collections import defaultdict

FAMS = ["opf", "cbdc", "lend", "evpnc", "den", "msf"]
W = {"@p0": 3, "@p1": 2, "@p2": 1}

def vkey(v): return tuple(int(x) for x in v.split("."))

def tag_index(features_dir):
    """scenario name -> tags (feature tags + scenario tags), via a light parser (no deps)."""
    idx = {}
    for f in glob.glob(os.path.join(features_dir, "*", "*.feature")):
        ftags, pend = [], []
        for line in open(f, encoding="utf-8"):
            s = line.strip()
            if s.startswith("@"): pend += s.split(); continue
            if s.startswith("Feature:"): ftags, pend = pend, []; continue
            m = re.match(r"(Scenario Outline|Scenario Template|Scenario|Example):\s*(.+)", s)
            if m: idx[m.group(2).strip()] = set(ftags + pend); pend = []; continue
            if s.startswith("Examples:"): pend = []
    return idx

def from_json(path):
    out = []
    data = json.load(open(path, encoding="utf-8"))
    for feat in data:
        ftags = [t["name"] if isinstance(t, dict) else ("@" + t if not t.startswith("@") else t) for t in feat.get("tags", [])]
        for el in feat.get("elements", []):
            if el.get("type", el.get("keyword", "")).lower().startswith("background"): continue
            stags = [t["name"] if isinstance(t, dict) else ("@" + t if not t.startswith("@") else t) for t in el.get("tags", [])]
            sts = [s.get("result", {}).get("status", "untested") for s in el.get("steps", [])]
            if el.get("status"): sts.append(el["status"]) if el["status"] in ("failed",) else None
            if sts and all(x == "passed" for x in sts): st = "passed"
            elif any(x in ("failed", "undefined", "pending", "ambiguous", "error") for x in sts): st = "failed"
            else: st = "not_run"
            out.append((el.get("name", ""), set(ftags + stags), st))
    return out

def from_junit(path, idx):
    out = []
    root = ET.parse(path).getroot()
    for tc in root.iter("testcase"):
        name = tc.get("name", "")
        base = re.sub(r"\s+--\s+@.*$", "", name).strip()
        tags = idx.get(base) or next((v for k, v in idx.items() if base.startswith(k)), set())
        if tc.find("failure") is not None or tc.find("error") is not None: st = "failed"
        elif tc.find("skipped") is not None or tc.get("status") in ("untested", "skipped"): st = "not_run"
        else: st = "passed"
        out.append((base, tags, st))
    return out

def score(results, gates):
    rows = defaultdict(list)
    for name, tags, st in results:
        fam = next((f for f in FAMS if "@" + f in tags), None)
        ver = next((t[6:] for t in tags if t.startswith("@mvp-v")), None)
        pr = next((t for t in tags if t in W), "@p2")
        if fam and ver: rows[fam].append((ver, pr, st, name))
    report = {}
    for fam in FAMS:
        vers = sorted({r[0] for r in rows[fam]}, key=vkey)
        g = gates.get(fam, {})
        gates_ok = all(g.get(k) is True for k in ("ci_green", "coverage_85", "no_critical_dependabot"))
        fam_rep = []
        for v in vers:
            sc = [r for r in rows[fam] if vkey(r[0]) <= vkey(v)]
            tot = sum(W[r[1]] for r in sc); got = sum(W[r[1]] for r in sc if r[2] == "passed")
            p0 = [r for r in sc if r[1] == "@p0"]; p0ok = sum(1 for r in p0 if r[2] == "passed")
            ran = sum(1 for r in sc if r[2] != "not_run")
            s = 100.0 * got / tot if tot else 0.0
            p0r = 100.0 * p0ok / len(p0) if p0 else 100.0
            fam_rep.append({"version": "v" + v, "scenarios": len(sc), "executed": ran, "p0": len(p0),
                            "p0_pass_pct": round(p0r, 1), "weighted_score_pct": round(s, 1), "gates_ok": gates_ok,
                            "shippable": p0r == 100.0 and s >= 90.0 and gates_ok})
        report[fam] = fam_rep
    return report

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("results", nargs="+"); ap.add_argument("--features", default=".")
    ap.add_argument("--gates", default="gates.json"); ap.add_argument("--md"); ap.add_argument("--json")
    a = ap.parse_args()
    idx = tag_index(a.features); res = []
    for p in a.results:
        for f in (glob.glob(os.path.join(p, "*.xml")) if os.path.isdir(p) else [p]):
            res += from_json(f) if f.endswith(".json") else from_junit(f, idx)
    gates = json.load(open(a.gates)) if os.path.exists(a.gates) else {}
    rep = score(res, gates)
    lines = ["| Family | Version | Scenarios (cum.) | Executed | P0 | P0 pass | Weighted score | Gates | Shippable |",
             "|---|---|---|---|---|---|---|---|---|"]
    for fam, vs in rep.items():
        for r in vs:
            lines.append(f"| {fam.upper()} | {r['version']} | {r['scenarios']} | {r['executed']} | {r['p0']} | {r['p0_pass_pct']}% | "
                         f"{r['weighted_score_pct']}% | {'ok' if r['gates_ok'] else 'NOT MET'} | {'YES' if r['shippable'] else 'no'} |")
    nxt = []
    for fam, vs in rep.items():
        first = next((r["version"] for r in vs if not r["shippable"]), None)
        nxt.append(f"- {fam.upper()}: lowest non-shippable version = {first or 'none (all shippable)'}")
    txt = "\n".join(lines) + "\n\nWork order (lowest version to shippable first):\n" + "\n".join(nxt) + "\n"
    print(txt)
    if a.md: open(a.md, "w").write(txt)
    if a.json: json.dump(rep, open(a.json, "w"), indent=2)

if __name__ == "__main__": main()
