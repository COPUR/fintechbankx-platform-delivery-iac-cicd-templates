import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import score as mvp_score  # noqa: E402


class ScoreTests(unittest.TestCase):
    def test_cumulative_versions_weights_and_fail_closed_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            features = root / "features"
            features.mkdir()
            (features / "opf.feature").write_text(
                "@mvp @opf\n"
                "Feature: Open Finance Consent\n"
                "  @p0 @smoke @mvp-v1.0\n"
                "  Scenario: Create bank consent\n"
                "    Given a valid TPP\n"
                "  @p1 @regression @mvp-v1.1\n"
                "  Scenario: Revoke bank consent\n"
                "    Given an active consent\n",
                encoding="utf-8",
            )
            junit = root / "TEST-opf.xml"
            junit.write_text(
                '<testsuite tests="2">'
                '<testcase name="Create bank consent"/>'
                '<testcase name="Revoke bank consent"><failure message="boom"/></testcase>'
                "</testsuite>",
                encoding="utf-8",
            )

            idx = mvp_score.tag_index(str(features))
            results = mvp_score.from_junit(str(junit), idx)
            gates = {
                "opf": {
                    "ci_green": True,
                    "coverage_85": True,
                    "no_critical_dependabot": None,  # fail closed on null
                }
            }
            rep = mvp_score.score(results, gates)
            opf = rep["families"]["opf"]
            self.assertEqual(opf["n"], 2)
            self.assertEqual(opf["pass"], 1)
            self.assertEqual(opf["fail"], 1)
            self.assertEqual(opf["p0_pass_pct"], 100.0)
            # p0=3 passed, p1=2 failed -> 3/5 = 60.0%
            self.assertEqual(opf["weighted_score_pct"], 60.0)
            self.assertFalse(opf["gates_ok"])
            self.assertFalse(opf["shippable"])

            # Cumulative versions: v1.0 has 1/1 (100%), v1.1 accumulates v1.0 + v1.1 (3/5 = 60%)
            self.assertEqual(rep["versions"]["@mvp-v1.0"]["weighted_score_pct"], 100.0)
            self.assertEqual(rep["versions"]["@mvp-v1.1"]["n"], 2)
            self.assertEqual(rep["versions"]["@mvp-v1.1"]["weighted_score_pct"], 60.0)

    def test_shippable_requires_p0_100_weighted_90_and_all_gates_true(self):
        # 10 P0/P1 points: 9 passed (90.0%) + all P0 passed + all gates True -> shippable
        results = [
            ("s1", {"@mvp", "@cbdc", "@p0", "@mvp-v1.0"}, "passed"),  # w=3
            ("s2", {"@mvp", "@cbdc", "@p0", "@mvp-v1.0"}, "passed"),  # w=3
            ("s3", {"@mvp", "@cbdc", "@p1", "@mvp-v1.0"}, "passed"),  # w=2
            ("s4", {"@mvp", "@cbdc", "@p2", "@mvp-v1.0"}, "passed"),  # w=1
            ("s5", {"@mvp", "@cbdc", "@p2", "@mvp-v1.0"}, "failed"),  # w=1 -> 9/10 = 90.0%
        ]
        gates_ok = {
            "cbdc": {
                "ci_green": True,
                "coverage_85": True,
                "no_critical_dependabot": True,
            }
        }
        rep = mvp_score.score(results, gates_ok)
        self.assertTrue(rep["families"]["cbdc"]["shippable"])
        self.assertEqual(rep["overall"]["families_shippable"], 1)

        # Any gate False flips shippable -> False
        gates_bad = {
            "cbdc": {
                "ci_green": True,
                "coverage_85": False,
                "no_critical_dependabot": True,
            }
        }
        rep_bad = mvp_score.score(results, gates_bad)
        self.assertFalse(rep_bad["families"]["cbdc"]["shippable"])

    def test_cucumber_json_parsing_and_cli_outputs_with_coverage_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cuke_path = root / "cucumber.json"
            cuke_path.write_text(
                json.dumps(
                    [
                        {
                            "name": "Loan Origination",
                            "tags": [{"name": "@mvp"}, {"name": "@lend"}],
                            "elements": [
                                {"type": "background", "steps": [{"result": {"status": "passed"}}]},
                                {
                                    "type": "scenario",
                                    "name": "Approve loan",
                                    "tags": [{"name": "@p0"}, {"name": "@mvp-v1.0"}],
                                    "steps": [{"result": {"status": "passed"}}],
                                },
                            ],
                        }
                    ]
                ),
                encoding="utf-8",
            )
            gates_path = root / "gates.json"
            gates_path.write_text(
                json.dumps({"lend": {"ci_green": True, "coverage_85": True, "no_critical_dependabot": True}}),
                encoding="utf-8",
            )
            cov_path = root / "coverage-summary.json"
            cov_path.write_text(
                json.dumps(
                    {
                        "coverage": {"overallPercent": 91.25, "minThreshold": 85, "thresholdPassed": True},
                        "tests": {"total": 12, "passed": 12, "failed": 0, "skipped": 0},
                    }
                ),
                encoding="utf-8",
            )
            md_out = root / "nested" / "score.md"
            json_out = root / "nested" / "score.json"

            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            proc = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve().parent / "score.py"),
                    "--features",
                    str(root / "missing-features"),
                    "--gates",
                    str(gates_path),
                    "--coverage-summary",
                    str(cov_path),
                    "--md",
                    str(md_out),
                    "--json",
                    str(json_out),
                    str(cuke_path),
                ],
                check=True,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertIn("<!-- mvp-shippability-score -->", proc.stdout)
            self.assertIn("| LEND | 1 | 1 | 100.0% | 100.0% | PASS | PASS | PASS | **YES** |", md_out.read_text(encoding="utf-8"))
            self.assertIn("91.25%", md_out.read_text(encoding="utf-8"))
            parsed = json.loads(json_out.read_text(encoding="utf-8"))
            self.assertTrue(parsed["families"]["lend"]["shippable"])
            self.assertEqual(parsed["coverage_summary"]["overallPercent"], 91.25)


if __name__ == "__main__":
    unittest.main()
