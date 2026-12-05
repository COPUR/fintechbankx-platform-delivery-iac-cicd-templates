#!/usr/bin/env python3
"""Collect merged-PR signals for recalibration (read-only GitHub API via `gh`; token from GH_TOKEN, never printed).
Writes $ECON_CALIB/prs_detail.json and ci_runs.json.  Usage: collect_github.py [--days 60] [--owner COPUR] [--acc-only]"""
import argparse, datetime as dt, json, os, subprocess, urllib.parse
ap = argparse.ArgumentParser(); ap.add_argument("--days", type=int, default=60); ap.add_argument("--owner", default="COPUR")
ap.add_argument("--acc-only", action="store_true"); a = ap.parse_args()
OUT = os.environ.get("ECON_CALIB") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "calib"); os.makedirs(OUT, exist_ok=True)
since = (dt.date.today() - dt.timedelta(days=a.days)).isoformat()
q = ["gh", "search", "prs", "--owner", a.owner, "--merged", "--merged-at", f">={since}", "--limit", "1000", "--json", "repository,number,title"]
if a.acc_only: q += ["--", "ACC in:title"]
found = json.loads(subprocess.run(q, capture_output=True, text=True, check=True).stdout or "[]")
FR = '''additions deletions changedFiles isDraft createdAt mergedAt title body headRefName headRefOid baseRefName author{login}
 commits(first:100){totalCount} reviews(first:50){nodes{state submittedAt}} comments(first:100){totalCount nodes{body createdAt}}
 files(first:100){nodes{path additions deletions changeType}}'''
prs = {}
for i in range(0, len(found), 15):
    chunk = found[i:i + 15]
    body = "query{" + " ".join(f'p{j}: repository(owner:"{a.owner}", name:"{x["repository"]["name"]}"){{pullRequest(number:{x["number"]}){{{FR}}}}}' for j, x in enumerate(chunk)) + "}"
    r = subprocess.run(["gh", "api", "graphql", "-f", f"query={body}"], capture_output=True, text=True)
    data = (json.loads(r.stdout).get("data") or {}) if r.stdout else {}
    for j, x in enumerate(chunk):
        pr = (data.get(f"p{j}") or {}).get("pullRequest")
        if pr: pr["repo"] = x["repository"]["name"]; pr["number"] = x["number"]; prs[f'{pr["repo"]}#{x["number"]}'] = pr
runs = {}
for k, pr in prs.items():
    br = urllib.parse.quote(pr["headRefName"], safe="")
    r = subprocess.run(["gh", "api", f"repos/{a.owner}/{pr['repo']}/actions/runs?branch={br}&per_page=100", "--jq",
                        "[.workflow_runs[] | {name, event, conclusion, run_attempt, head_sha, created_at}]"], capture_output=True, text=True)
    try: runs[k] = json.loads(r.stdout)
    except Exception: runs[k] = []
json.dump(prs, open(os.path.join(OUT, "prs_detail.json"), "w")); json.dump(runs, open(os.path.join(OUT, "ci_runs.json"), "w"))
print(json.dumps({"since": since, "prs": len(prs), "runs": sum(len(v) for v in runs.values())}))
