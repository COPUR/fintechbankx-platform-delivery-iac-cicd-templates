import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
ECON_SRC = TOOLS_DIR / "economics"


class EconomicsRecalibrationTests(unittest.TestCase):
    def test_recalibrate_acc_only_backfit_and_merge_drift_preserves_dashboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            econ_root = root / "econ"
            calib_dir = root / "calib"
            reports_dir = root / "reports"
            shutil.copytree(ECON_SRC, econ_root)
            calib_dir.mkdir(parents=True, exist_ok=True)
            reports_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ECON_SRC / "reports" / "metered_costs.csv", reports_dir / "metered_costs.csv")
            shutil.copy2(ECON_SRC / "reports" / "complexity_scenarios.csv", reports_dir / "complexity_scenarios.csv")
            (calib_dir / "prs_detail.json").write_text("{}", encoding="utf-8")
            (calib_dir / "ci_runs.json").write_text("{}", encoding="utf-8")

            env = {
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "ECON_ROOT": str(econ_root),
                "ECON_CALIB": str(calib_dir),
                "ECON_REPORTS": str(reports_dir),
            }
            recal = subprocess.run(
                [sys.executable, str(econ_root / "recalibrate.py"), "--acc-only"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("historical back-fit", recal.stdout)

            drift_path = reports_dir / "economics_drift.json"
            self.assertTrue(drift_path.is_file())
            drift = json.loads(drift_path.read_text(encoding="utf-8"))
            self.assertEqual(drift["status"], "historical back-fit (not calibrated)")
            self.assertEqual(drift["n_acc_prs"], 0)
            self.assertEqual(drift["cv_rho"], 0.632)
            self.assertEqual(drift["backfit_rho_ci95"], [0.54, 0.77])
            self.assertIn("remeasure_required", drift)

            dashboard_path = root / "mvp-shippability-dashboard.json"
            dashboard_path.write_text(
                json.dumps({"schema_version": 1, "status": "ok", "families": {"msf": {"shippable": False}}}),
                encoding="utf-8",
            )
            subprocess.run(
                [
                    sys.executable,
                    str(econ_root / "merge_drift.py"),
                    "--drift",
                    str(drift_path),
                    "--dashboard",
                    str(dashboard_path),
                ],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            merged = json.loads(dashboard_path.read_text(encoding="utf-8"))
            self.assertEqual(merged["schema_version"], 1)
            self.assertEqual(merged["status"], "ok")
            self.assertEqual(merged["families"], {"msf": {"shippable": False}})
            self.assertEqual(merged["economics"]["n_acc_prs"], 0)
            self.assertEqual(merged["economics"]["cv_rho"], 0.632)
            self.assertEqual(merged["economics"]["backfit_rho_ci95"], [0.54, 0.77])
            self.assertIn("display", merged["economics"])

    def test_collect_github_and_merge_drift_help_flags(self):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        for script in ("collect_github.py", "merge_drift.py"):
            res = subprocess.run(
                [sys.executable, str(ECON_SRC / script), "--help"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("usage:", res.stdout.lower())


if __name__ == "__main__":
    unittest.main()
