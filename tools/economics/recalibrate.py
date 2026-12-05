#!/usr/bin/env python3
"""Rubric v1.1 recalibration + metered cost units (pure Python, stdlib only, read-only on all sources).

Inputs (calib/):  prs_detail.json (gh GraphQL), ci_runs.json (Actions runs per PR branch), kaneo_cards.tsv
                  (read-only SQL export), steps.csv.gz (tools/parse_transcripts.py), review_runs.json
Outputs:          rubric_weights.json (v1.1, only replaces v1.0 weights if out-of-sample fit improves)
                  reports/calibration_v1_1.json + .md, reports/pr_dataset.csv, reports/metered_costs.csv,
                  reports/economics_drift.json (+ copy to ~/grok-handover/gherkin/reports/economics-drift.json)
Modes:            --acc-only   use only merged [<FAM>-ACC] PRs (nightly CI); calibrated flag needs n>=20 and CV rho>=0.5
"""
import csv, gzip, json, math, os, random, re, statistics, sys, collections, datetime as dt
ROOT = os.environ.get("ECON_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
C = os.environ.get("ECON_CALIB") or os.path.join(ROOT, "calib"); R = os.environ.get("ECON_REPORTS") or os.path.join(ROOT, "reports")
os.makedirs(R, exist_ok=True)
PREV_W = json.load(open(os.path.join(ROOT, "rubric_weights.json"))) if os.path.exists(os.path.join(ROOT, "rubric_weights.json")) else None
PREV_MC = {r["model"]: r for r in csv.DictReader(open(os.path.join(R, "metered_costs.csv")))} if os.path.exists(os.path.join(R, "metered_costs.csv")) else {}
DIMS = ["size", "repos", "async", "saga", "idem", "reg", "gap", "infra", "novelty"]
W10 = {"size": 1, "repos": 2, "async": 2, "saga": 3, "idem": 2, "reg": 2, "gap": 3, "infra": 1, "novelty": 2}
ACC_ONLY = "--acc-only" in sys.argv
random.seed(42)

# ---------- helpers ----------
def ts(s):
    if not s: return None
    s = s.replace("Z", "+00:00").replace(" ", "T")
    try: d = dt.datetime.fromisoformat(s)
    except ValueError: return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone(dt.timedelta(hours=4)))  # Kaneo stores box-local naive time
def clamp(x): return max(0, min(3, int(x)))
def rank(v):
    o = sorted(range(len(v)), key=lambda i: v[i]); r = [0.0] * len(v); i = 0
    while i < len(v):
        j = i
        while j + 1 < len(v) and v[o[j + 1]] == v[o[i]]: j += 1
        for k in range(i, j + 1): r[o[k]] = (i + j) / 2 + 1
        i = j + 1
    return r
def pearson(a, b):
    if len(a) < 3: return float("nan")
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    sa = math.sqrt(sum((x - ma) ** 2 for x in a)); sb = math.sqrt(sum((y - mb) ** 2 for y in b))
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb) if sa and sb else float("nan")
def spearman(a, b): return pearson(rank(a), rank(b))
def boot_ci(a, b, f=spearman, n=1000):
    vals = []
    for _ in range(n):
        idx = [random.randrange(len(a)) for _ in a]; v = f([a[i] for i in idx], [b[i] for i in idx])
        if not math.isnan(v): vals.append(v)
    vals.sort(); return (round(vals[int(.025 * len(vals))], 2), round(vals[int(.975 * len(vals)) - 1], 2)) if vals else (None, None)
def nnls(X, y, iters=4000, lr=None):
    """Projected gradient NNLS with intercept (intercept unconstrained)."""
    n, p = len(X), len(X[0]); w = [0.5] * p; b = statistics.fmean(y)
    L = max(1e-9, sum(sum(v * v for v in row) for row in X) / n)  # crude Lipschitz bound
    lr = lr or 1.0 / L
    for _ in range(iters):
        g = [0.0] * p; gb = 0.0
        for row, t in zip(X, y):
            e = sum(wi * xi for wi, xi in zip(w, row)) + b - t; gb += e
            for k in range(p): g[k] += e * row[k]
        w = [max(0.0, wi - lr * gi / n) for wi, gi in zip(w, g)]; b -= lr * gb / n
    return w, b
def score(d, W): return 100 * sum(W[k] * d[k] for k in DIMS) / (3 * sum(W.values()))

# ---------- PR dataset ----------
prs = json.load(open(os.path.join(C, "prs_detail.json")))
runs = json.load(open(os.path.join(C, "ci_runs.json")))
CARD = re.compile(r"\b([A-Z]{2,5})-(\d{1,4})\b")
SETUP = re.compile(r"(scaffold|bootstrap|initial (commit|import|structure)|\binit\b|set ?up|re-?pin|\bpin\b|bump|dependabot|chore\(deps|lockfile|rename repo|archive|mirror)", re.I)
ASYNC = re.compile(r"(kafka|topic|outbox|event|consumer|producer|webhook|async|queue|stream)", re.I)
SAGA = re.compile(r"(compensat|saga|rollback|revers|retry|dead-?letter|\bdlq\b|\bdlt\b|refund|release|cancel)", re.I)
IDEM = re.compile(r"(idempoten|dedup|duplicate|exactly[- ]once|replay)", re.I)
REG = re.compile(r"(consent|kyc|aml|sanction|sharia|murabaha|bsmv|kkdf|disclosure|fapi|kvkk|gdpr|afir|mandate|cbuae|al tareq|aaoifi|pci|psd2|audit trail|regulat)", re.I)
GAP = re.compile(r"(@gap|\bgap\b|stub|not yet implemented|placeholder|todo)", re.I)
INFRA = re.compile(r"(testcontainers|e2e|end-to-end|integration test|mock (hub|psp|lfi)|docker-compose|helm|terraform|ephemeral|pact|conformance)", re.I)
card_repos = collections.defaultdict(set)
for k, p in prs.items():
    for m in CARD.finditer(p["title"] + " " + p["headRefName"]): card_repos[m.group(0)].add(p["repo"])
REVIEW_WORD = re.compile(r"(APPROVE|REQUEST[_ ]CHANGES|rework[- ]needed|LGTM|verdict)", re.I)
RC_WORD = re.compile(r"(REQUEST[_ ]CHANGES|rework[- ]needed|changes requested)", re.I)
ds, excluded = [], collections.Counter()
for k, p in prs.items():
    files = p["files"]["nodes"]; paths = [f["path"] for f in files]
    added = sum(1 for f in files if f["changeType"] == "ADDED")
    text = f'{p["title"]}\n{(p["body"] or "")[:6000]}\n' + "\n".join(paths)
    title_cards = sorted({m.group(0) for m in CARD.finditer(p["title"] + " " + p["headRefName"])})
    is_acc = any(c.endswith("-ACC") for c in title_cards) or "-ACC]" in p["title"] or "[ACC" in p["title"].upper()
    if ACC_ONLY and not is_acc: excluded["not ACC"] += 1; continue
    if p.get("author", {}) and "dependabot" in json.dumps(p.get("author", "")): excluded["dependabot"] += 1; continue
    if SETUP.search(p["title"]) or SETUP.search(p["headRefName"]): excluded["setup/re-pin title"] += 1; continue
    if paths and all(x.startswith(".github/") for x in paths): excluded["CI-only (.github)"] += 1; continue
    if len(files) >= 15 and added / max(1, len(files)) > 0.85 and p["deletions"] < 50: excluded["new-repo scaffold (>85% added files)"] += 1; continue
    body = p["body"] or ""
    bullets = sum(1 for l in body.splitlines() if re.match(r"\s*([-*]|\d+\.)\s+\S", l))
    d = {"size": clamp((bullets >= 5) + (bullets >= 10) + (bullets >= 20)),
         "repos": clamp(max((len(card_repos[c]) for c in title_cards), default=1) - 1),
         "async": clamp((lambda n: 0 if n == 0 else 1 if n == 1 else 2 if n <= 3 else 3)(len({m.group(0).lower()[:5] for m in ASYNC.finditer(text)}))),
         "saga": clamp(len({m.group(0).lower()[:5] for m in SAGA.finditer(text)})),
         "idem": clamp(len({m.group(0).lower()[:5] for m in IDEM.finditer(text)}) * 2),
         "reg": clamp(len({m.group(0).lower() for m in REG.finditer(text)})),
         "gap": 3 if GAP.search(p["title"] + " " + body[:3000]) else 0,
         "infra": clamp(1 + len({m.group(0).lower()[:6] for m in INFRA.finditer(text)})),
         "novelty": clamp(int(4 * added / max(1, len(files))))}
    rr = runs.get(k, [])
    revs = p["reviews"]["nodes"]; coms = p["comments"]["nodes"]
    o = {"lines": p["additions"] + p["deletions"], "files": p["changedFiles"], "commits": p["commits"]["totalCount"],
         "review_rounds": len(revs) + sum(1 for c in coms if REVIEW_WORD.search(c["body"] or "")),
         "request_changes": sum(1 for r in revs if r["state"] == "CHANGES_REQUESTED") + sum(1 for c in coms if RC_WORD.search(c["body"] or "")),
         "ci_failures": sum(1 for r in rr if r["conclusion"] == "failure"), "ci_reruns": sum(1 for r in rr if (r["run_attempt"] or 1) > 1),
         "open_to_merge_h": round((ts(p["mergedAt"]) - ts(p["createdAt"])).total_seconds() / 3600, 2)}
    ds.append({"key": k, "repo": p["repo"], "number": p["number"], "title": p["title"][:90], "cards": title_cards, "is_acc": is_acc,
               "createdAt": p["createdAt"], "mergedAt": p["mergedAt"], "d": d, "o": o})

# ---------- Kaneo cycle time ----------
kan = {}
_kp = os.path.join(C, "kaneo_cards.tsv")
with (open(_kp) if os.path.exists(_kp) else open(os.devnull)) as fh:
    for row in csv.DictReader(fh, delimiter="\t"):
        if not row.get("card") or row["card"].startswith("("): continue
        s, e = ts(row["started"] or row["created_at"]), ts(row["done"])
        kan[row["card"]] = round((e - s).total_seconds() / 3600, 2) if (s and e and e > s) else None
for x in ds:
    v = [kan.get(c) for c in x["cards"] if kan.get(c)]
    x["o"]["kaneo_cycle_h"] = max(v) if v else None

# ---------- agent effort from transcripts (sticky attribution per agent) ----------
alias = collections.defaultdict(set)
for x in ds:
    parts = x["repo"].lower().split("-")
    for i in range(len(parts)): alias["-".join(parts[i:])].add(x["repo"])
    alias[x["repo"].lower()].add(x["repo"])
by_ref = {}
for x in ds:
    by_ref[(x["repo"], str(x["number"]))] = x["key"]
card_to_keys = collections.defaultdict(set)
for x in ds:
    for c in x["cards"]: card_to_keys[c].add(x["key"])
def resolve(ref):
    if "#" in ref:
        r, n = ref.rsplit("#", 1); cands = alias.get(r.lower(), set())
        if len(cands) == 1: k = by_ref.get((next(iter(cands)), n)); return {k} if k else set()
        return set()
    return card_to_keys.get(ref, set())
PRICE = {"flash": (0.75, 0.075, 3.75), "hydrogen": (1.5, 0.075, 7.5), "neon": (3.0, 0.15, 15.0), "carbon": (4.0, 0.20, 20.0), "argon": (4.0, 0.20, 20.0)}
def fam(m):
    m = m or ""
    return "flash" if "flash" in m else "neon" if "neon" in m else "carbon" if "carbon" in m else "argon" if "orchestrator" in m else "hydrogen" if "hydrogen" in m else None
def step_cost(row):
    f = fam(row["model"])
    if not f or not row["in_tok"]: return 0.0
    pi, pc, po = PRICE[f]
    return (int(row["in_tok"] or 0) * pi + int(row["cache_tok"] or 0) * pc + (int(row["out_tok"] or 0) + int(row["think_chars"] or 0) / 4) * po) / 1e6
eff = collections.defaultdict(lambda: {"model_steps": 0.0, "tool_steps": 0.0, "cost": 0.0, "first": None, "last": None, "models": collections.Counter()})
per_model = collections.defaultdict(lambda: {"steps": 0, "in": 0, "cache": 0, "out": 0, "think_chars": 0, "cost": 0.0, "content_chars": 0})
WIN_START = dt.datetime(2026, 12, 5, 4, 25, tzinfo=dt.timezone.utc); WIN_END = dt.datetime(2026, 12, 5, 7, 56, tzinfo=dt.timezone.utc)
win = collections.defaultdict(lambda: {"steps": 0, "cost": 0.0, "tok_out": 0, "tok_in": 0})
hourly = collections.Counter()
state = {}
HAVE_STEPS = os.path.exists(os.path.join(C, "steps.csv.gz"))
with (gzip.open(os.path.join(C, "steps.csv.gz"), "rt") if HAVE_STEPS else open(os.devnull)) as fh:
    for row in csv.DictReader(fh):
        t = ts(row["ts"]); a = row["agent"]
        refs = set()
        for ref in filter(None, row["refs"].split("|")): refs |= resolve(ref)
        prev = state.get(a)
        if refs: state[a] = (refs, t)
        elif prev and t and prev[1] and (t - prev[1]).total_seconds() < 1200: refs = prev[0]; state[a] = (refs, t)
        c = step_cost(row); is_model = bool(row["model"])
        if is_model:
            pm = per_model[row["model"]]; pm["steps"] += 1; pm["in"] += int(row["in_tok"] or 0); pm["cache"] += int(row["cache_tok"] or 0)
            pm["out"] += int(row["out_tok"] or 0); pm["think_chars"] += int(row["think_chars"] or 0); pm["cost"] += c; pm["content_chars"] += int(row["content_chars"] or 0)
            if t and WIN_START <= t <= WIN_END:
                w = win[row["model"]]; w["steps"] += 1; w["cost"] += c; w["tok_out"] += int(row["out_tok"] or 0); w["tok_in"] += int(row["in_tok"] or 0)
            if t and t.date() == dt.date(2026, 12, 5): hourly[(t + dt.timedelta(hours=4)).hour] += 1
        for k in refs:
            e = eff[k]; share = 1 / len(refs)
            if is_model: e["model_steps"] += share; e["cost"] += c * share; e["models"][row["model"]] += share
            elif row["source"] == "MODEL": e["tool_steps"] += share
            if t: e["first"] = min(e["first"] or t, t); e["last"] = max(e["last"] or t, t)
for x in ds:
    e = eff.get(x["key"])
    x["o"]["agent_steps"] = round(e["model_steps"], 1) if e else 0
    x["o"]["agent_tool_steps"] = round(e["tool_steps"], 1) if e else 0
    x["o"]["agent_cost"] = round(e["cost"], 4) if e else 0
    x["o"]["agent_wall_h"] = round((e["last"] - e["first"]).total_seconds() / 3600, 2) if e and e["first"] else 0
    x["o"]["agent_models"] = dict(e["models"].most_common(3)) if e else {}

# ---------- targets ----------
def z(v):
    m, s = statistics.fmean(v), statistics.pstdev(v) or 1; return [(a - m) / s for a in v]
TARGET_PARTS = (["agent_steps"] if HAVE_STEPS else []) + ["open_to_merge_h", "review_rounds", "request_changes", "ci_failures", "commits"]
MIN_N = 8
if len(ds) < MIN_N:
    fit = (PREV_W or {}).get("fit", {})
    cut = dt.date.today() >= dt.date(2026, 12, 15) and (PREV_W or {}).get("metered_on", "2026-12-05") < "2026-12-15"
    d0 = {"generated": dt.datetime.now(dt.timezone.utc).isoformat(), "rubric_version": (PREV_W or {}).get("version", "v1.1"),
          "status": "historical back-fit (not calibrated)", "n_acc_prs": len(ds), "cv_rho": fit.get("cv_rho_v1_1"), "cv_rho_v1_0": fit.get("cv_rho_v1_0"),
          "backfit_rho_ci95": fit.get("v1_1_rho_ci95"), "backfit_n": fit.get("n"), "weights": (PREV_W or {}).get("weights"),
          "remeasure_required": cut, "remeasure_triggers": ["orchestrator model change (Argon -> Carbon on 2026-12-15)"],
          "note": "fewer than %d ACC PRs: showing the historical back-fit and its CI; calibrated needs n>=20 and CV rho>=0.5" % MIN_N}
    json.dump(d0, open(os.path.join(R, "economics_drift.json"), "w"), indent=1); print(json.dumps({"status": d0["status"], "n_acc": len(ds), "excluded": dict(excluded)})); sys.exit(0)
cols = {t: z([math.log1p(max(0, x["o"][t] or 0)) for x in ds]) for t in TARGET_PARTS}
for i, x in enumerate(ds): x["o"]["effort_index"] = round(statistics.fmean(cols[t][i] for t in TARGET_PARTS), 3)
X = [[x["d"][k] for k in DIMS] for x in ds]

def evaluate(target):
    y = [x["o"][target] for x in ds]; idx = [i for i, v in enumerate(y) if v is not None]
    Xs = [X[i] for i in idx]; ys = [y[i] for i in idx]; n = len(idx)
    hand = [score(dict(zip(DIMS, r)), W10) for r in Xs]
    res = {"n": n, "hand_rho": round(spearman(hand, ys), 3), "hand_rho_ci95": boot_ci(hand, ys)}
    yr = [v / n for v in rank(ys)]
    w_all, _ = nnls(Xs, yr)
    fit_all = [sum(a * b for a, b in zip(w_all, r)) for r in Xs]
    res["fit_in_sample_rho"] = round(spearman(fit_all, ys), 3)
    cv_fit, cv_hand, cv_blend = [], [], []
    w10n = [W10[k] / sum(W10.values()) for k in DIMS]
    for rep in range(20):
        order = list(range(n)); random.shuffle(order); folds = [order[f::5] for f in range(5)]
        pf, ph, pt, pb = [], [], [], []
        for f in folds:
            tr = [i for i in order if i not in set(f)]
            w, _ = nnls([Xs[i] for i in tr], [v / len(tr) for v in rank([ys[i] for i in tr])], iters=1500)
            wn = [v / (sum(w) or 1) for v in w]; wb = [0.5 * a + 0.5 * b for a, b in zip(wn, w10n)]
            pf += [sum(a * b for a, b in zip(w, Xs[i])) for i in f]; ph += [hand[i] for i in f]; pt += [ys[i] for i in f]
            pb += [sum(a * b for a, b in zip(wb, Xs[i])) for i in f]
        cv_fit.append(spearman(pf, pt)); cv_hand.append(spearman(ph, pt)); cv_blend.append(spearman(pb, pt))
    cv_fit = [v for v in cv_fit if not math.isnan(v)]; cv_hand = [v for v in cv_hand if not math.isnan(v)]
    res["cv_fit_rho"] = round(statistics.fmean(cv_fit), 3); res["cv_fit_rho_range"] = (round(min(cv_fit), 2), round(max(cv_fit), 2))
    res["cv_hand_rho"] = round(statistics.fmean(cv_hand), 3)
    cv_blend = [v for v in cv_blend if not math.isnan(v)]
    res["cv_blend_rho"] = round(statistics.fmean(cv_blend), 3); res["cv_blend_rho_range"] = (round(min(cv_blend), 2), round(max(cv_blend), 2))
    res["weights_fit"] = {k: round(v, 3) for k, v in zip(DIMS, w_all)}
    return res, w_all
results = {}; wfits = {}
TARGETS = ["effort_index"] if ACC_ONLY else ["effort_index", "agent_steps", "open_to_merge_h", "review_rounds", "ci_failures", "lines", "kaneo_cycle_h"]
for t in TARGETS:
    try: results[t], wfits[t] = evaluate(t)
    except Exception as ex: results[t] = {"error": str(ex)}
PRIMARY = "effort_index"
r0 = results[PRIMARY]
# Bootstrap CI of the out-of-sample fit: refit per bootstrap is expensive; use CI of in-sample rho of CV predictions instead
best_cv = max(r0["cv_fit_rho"], r0["cv_blend_rho"])
adopt = best_cv > r0["cv_hand_rho"] + 0.05
use_blend = r0["cv_blend_rho"] >= r0["cv_fit_rho"] - 0.03   # shrink toward v1.0: PR-level proxies are not identical to scenario dimensions
w_raw = wfits[PRIMARY]; tot = sum(w_raw) or 1
wn = {k: v / tot for k, v in zip(DIMS, w_raw)}
if use_blend: wn = {k: 0.5 * wn[k] + 0.5 * W10[k] / sum(W10.values()) for k in DIMS}
W11 = {k: round(2 * 18 * wn[k]) / 2 for k in DIMS} if adopt else dict(W10)
r0["chosen"] = ("blend 50/50 fit+v1.0" if use_blend else "pure NNLS fit") if adopt else "kept v1.0"
r0["cv_rho_chosen"] = (r0["cv_blend_rho"] if use_blend else r0["cv_fit_rho"]) if adopt else r0["cv_hand_rho"]
if ACC_ONLY and PREV_W and not (len(ds) >= 20 and r0["cv_fit_rho"] >= 0.5 and adopt):
    W11 = dict(PREV_W["weights"]); r0["chosen"] = "kept historical back-fit (ACC n<20 or CV rho<0.5)"
# floor: keep every dimension at >= 0.5 so the rubric still reads each signal (avoids zeroing a dimension on n<60)
if adopt: W11 = {k: max(0.5, v) for k, v in W11.items()}
yv = [x["o"][PRIMARY] for x in ds]
s11 = [score(x["d"], W11) for x in ds]
results["v1_1_on_history"] = {"rho": round(spearman(s11, yv), 3), "rho_ci95": boot_ci(s11, yv)}

# ---------- band thresholds from the 90 scenarios under W11 ----------
_sp = os.path.join(R, "complexity_scenarios.csv")
sc = list(csv.DictReader(open(_sp))) if os.path.exists(_sp) else []
if not sc and PREV_W: sc = None
dmap = {"size": "d_size", "repos": "d_repos", "async": "d_async", "saga": "d_saga", "idem": "d_idem", "reg": "d_reg", "gap": "d_gap", "infra": "d_infra", "novelty": "d_novelty"}
ssc = sorted(score({k: int(r[dmap[k]]) for k in DIMS}, W11) for r in sc) if sc else [0.0]
q = lambda p: round(ssc[min(len(ssc) - 1, int(p * len(ssc)))], 1)
bands = {"S1": q(.42), "S2": q(.72), "S3": q(.94)} if sc else PREV_W["bands"]  # same shares as v1.0 bands (42/30/22/6 %)
pts = [q(.15), q(.42), q(.58), q(.72), q(.94)] if sc else PREV_W["points"]
def band(s): return "S1" if s < bands["S1"] else "S2" if s < bands["S2"] else "S3" if s < bands["S3"] else "S4"
def points(s): return 1 if s < pts[0] else 2 if s < pts[1] else 3 if s < pts[2] else 5 if s < pts[3] else 8 if s < pts[4] else 13
# historical PR scores are on a different raw scale (PR proxies): band them by their own quantiles at the same shares
hs = sorted(s11); hq = lambda p: hs[min(len(hs) - 1, int(p * len(hs)))]
hb = [hq(.42), hq(.72), hq(.94)]; hp = [hq(.15), hq(.42), hq(.58), hq(.72), hq(.94)]
for x, s in zip(ds, s11):
    x["score_v11"] = round(s, 1)
    x["band"] = "S1" if s < hb[0] else "S2" if s < hb[1] else "S3" if s < hb[2] else "S4"
    x["points"] = 1 if s < hp[0] else 2 if s < hp[1] else 3 if s < hp[2] else 5 if s < hp[3] else 8 if s < hp[4] else 13

# ---------- metered cost units ----------
win_steps = sum(v["steps"] for v in win.values()); win_cost = sum(v["cost"] for v in win.values())
flash_cps = (per_model["gemini-flash-worker-agy"]["cost"] / max(1, per_model["gemini-flash-worker-agy"]["steps"])) or 1.0
mc = []
for m, v in sorted(per_model.items(), key=lambda kv: -kv[1]["steps"]):
    if not v["steps"]: continue
    cps = v["cost"] / v["steps"]
    mc.append({"model": m, "thinking": m.rsplit("-", 1)[-1] if m.split("-")[-1] in ("high", "medium", "low", "xhigh") else "default(medium)",
               "steps_all_time": v["steps"], "mean_in_tok": round(v["in"] / v["steps"]), "mean_cache_tok": round(v["cache"] / v["steps"]),
               "mean_out_tok": round(v["out"] / v["steps"]), "mean_think_tok_est": round(v["think_chars"] / 4 / v["steps"]),
               "units_per_step": round(cps / flash_cps, 2), "quota_pct_per_1000_steps": round(100 * 1000 * cps / win_cost, 2) if win_cost else None,
               "window_steps_0825_1156": win[m]["steps"]})
if mc:
    with open(os.path.join(R, "metered_costs.csv"), "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(mc[0])); wr.writeheader(); wr.writerows(mc)
else:
    mc = [dict(v, model=k) for k, v in PREV_MC.items()]   # CI has no transcripts: carry the last local measurement
# re-measure triggers
new_models = sorted(set(per_model) - set(PREV_MC)) if PREV_MC else []
unit_drift = {m["model"]: round(float(m["units_per_step"]) / float(PREV_MC[m["model"]]["units_per_step"]) - 1, 2)
              for m in mc if m["model"] in PREV_MC and float(PREV_MC[m["model"]]["units_per_step"] or 0)}
ARGON_CUTOVER = dt.date(2026, 12, 15)   # public API: gemini-4-argon routes to gemini-4-carbon from this date (Orchestrator model)
measured_on = dt.date.fromisoformat((PREV_W or {}).get("metered_on", "2026-12-05"))
argon_trigger = dt.date.today() >= ARGON_CUTOVER and measured_on < ARGON_CUTOVER
remeasure = bool(new_models) or any(abs(v) > 0.25 for v in unit_drift.values()) or argon_trigger
# steps per point per band and quota share per band (historical PRs with attributed effort)
spp = {}; band_cost = collections.Counter(); band_steps = collections.Counter()
for b in ["S1", "S2", "S3", "S4"]:
    g = [x for x in ds if x["band"] == b and x["o"]["agent_steps"] > 0]
    if g:
        spp[b] = {"n_prs": len(g), "steps_per_point": round(sum(x["o"]["agent_steps"] for x in g) / sum(x["points"] for x in g), 1),
                  "median_steps_per_pr": round(statistics.median(x["o"]["agent_steps"] for x in g), 1),
                  "median_units_per_pr": round(statistics.median(x["o"]["agent_cost"] / flash_cps for x in g), 1)}
    for x in ds:
        if x["band"] == b: band_cost[b] += x["o"]["agent_cost"]; band_steps[b] += x["o"]["agent_steps"]
tc = sum(band_cost.values()) or 1
quota_share = {b: round(100 * band_cost[b] / tc, 1) for b in band_cost}

# ---------- outputs ----------
n_acc = sum(1 for x in ds if x["is_acc"])
calibrated = n_acc >= 20 and ACC_ONLY and r0["cv_rho_chosen"] >= 0.5
weights = {"version": "v1.1", "date": dt.date.today().isoformat(), "metered_on": dt.date.today().isoformat() if HAVE_STEPS else (PREV_W or {}).get("metered_on", "2026-12-05"), "adopted_fit": adopt, "weights": W11, "weights_v1_0": W10,
           "bands": bands, "points": pts, "status": "calibrated" if calibrated else "historical back-fit (not calibrated)",
           "fit": {"n": r0["n"], "target": PRIMARY, "cv_rho_v1_1": r0["cv_rho_chosen"], "chosen": r0["chosen"], "cv_rho_pure_fit": r0["cv_fit_rho"], "cv_rho_blend": r0["cv_blend_rho"], "cv_rho_v1_0": r0["cv_hand_rho"],
                   "cv_rho_range": r0["cv_fit_rho_range"], "v1_0_rho_ci95": r0["hand_rho_ci95"], "v1_1_rho_ci95": results["v1_1_on_history"]["rho_ci95"]},
           "n_acc_prs": n_acc}
json.dump(weights, open(os.path.join(ROOT, "rubric_weights.json"), "w"), indent=1)
summary = {"dataset": {"merged_prs": len(prs), "kept": len(ds), "excluded": dict(excluded),
                       "with_agent_steps": sum(1 for x in ds if x["o"]["agent_steps"] > 0), "with_kaneo_cycle": sum(1 for x in ds if x["o"]["kaneo_cycle_h"])},
           "fits": results, "weights": weights, "steps_per_point": spp, "quota_share_by_band_pct": quota_share,
           "window": {"start_gst": "08:25", "end_gst": "11:56", "model_steps": win_steps, "by_model": {m: v["steps"] for m, v in win.items()}},
           "hourly_model_steps_5dec_gst": dict(sorted(hourly.items())), "metered": mc}
json.dump(summary, open(os.path.join(R, "calibration_v1_1.json"), "w"), indent=1, default=str)
with open(os.path.join(R, "pr_dataset.csv"), "w", newline="") as f:
    keys = ["key", "title", "cards", "band", "points", "score_v11"] + DIMS + list(ds[0]["o"].keys())
    wr = csv.writer(f); wr.writerow(keys)
    for x in ds: wr.writerow([x["key"], x["title"], "|".join(x["cards"]), x["band"], x["points"], x["score_v11"]] + [x["d"][k] for k in DIMS] + [x["o"][k] for k in x["o"]])
drift = {"generated": dt.datetime.now(dt.timezone.utc).isoformat(), "rubric_version": "v1.1", "status": weights["status"],
         "n_acc_prs": n_acc, "cv_rho": r0["cv_rho_chosen"], "cv_rho_v1_0": r0["cv_hand_rho"], "backfit_rho_ci95": results["v1_1_on_history"]["rho_ci95"],
         "weights": W11, "weight_drift_vs_v1_0": {k: round(W11[k] - W10[k], 2) for k in DIMS},
         "units_per_step": {m["model"]: m["units_per_step"] for m in mc}, "steps_per_point": {b: v["steps_per_point"] for b, v in spp.items()},
         "remeasure_required": remeasure, "new_model_ids": new_models, "units_per_step_drift": unit_drift,
         "remeasure_triggers": ["orchestrator model change (Argon -> Carbon on 2026-12-15)", "any model id not in units_per_step", "units_per_step drift > 25% week over week"]}
json.dump(drift, open(os.path.join(R, "economics_drift.json"), "w"), indent=1)
gd = os.path.expanduser("~/grok-handover/gherkin/reports")
if os.path.isdir(gd): json.dump(drift, open(os.path.join(gd, "economics-drift.json"), "w"), indent=1)
print(json.dumps({"dataset": summary["dataset"], "primary": r0, "adopt": adopt, "W11": W11, "bands": bands, "points": pts,
                  "v11_hist": results["v1_1_on_history"], "spp": spp, "quota_share": quota_share, "window": summary["window"]}, indent=1, default=str))
for t, v in results.items(): print(t, {k: v.get(k) for k in ("n", "hand_rho", "hand_rho_ci95", "cv_hand_rho", "cv_fit_rho", "cv_blend_rho")} if isinstance(v, dict) else v)
