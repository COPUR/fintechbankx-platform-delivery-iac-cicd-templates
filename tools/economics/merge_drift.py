#!/usr/bin/env python3
"""Merge reports/economics_drift.json into the shippability dashboard JSON under key "economics" (no other key is touched).
Usage: merge_drift.py --drift reports/economics_drift.json --dashboard out/nightly/mvp-shippability-dashboard.json"""
import argparse, json, os
ap = argparse.ArgumentParser(); ap.add_argument("--drift", required=True); ap.add_argument("--dashboard", required=True); a = ap.parse_args()
drift = json.load(open(a.drift)); dash = json.load(open(a.dashboard)) if os.path.exists(a.dashboard) else {}
calibrated = drift.get("status") == "calibrated"
drift["display"] = ("calibrated (n=%s ACC PRs, CV rho %.2f)" % (drift.get("n_acc_prs"), drift.get("cv_rho") or 0)) if calibrated else \
    ("historical back-fit, CV rho %s (95%% CI %s); ACC PRs %s/20" % (drift.get("cv_rho"), drift.get("backfit_rho_ci95"), drift.get("n_acc_prs", 0)))
dash["economics"] = drift
json.dump(dash, open(a.dashboard, "w"), indent=1); print(drift["display"], "| remeasure_required:", drift.get("remeasure_required"))
