import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard_report  # noqa: E402
import score as mvp_score  # noqa: E402


class ScoreTests(unittest.TestCase):
    def test_behave_json_string_tags_and_statuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            behave_json = root / "behave.json"
            behave_json.write_text(
                json.dumps(
                    [
                        {
                            "name": "MSF Murabaha",
                            "tags": ["mvp", "msf"],
                            "elements": [
                                {"type": "background", "steps": [{"result": {"status": "passed"}}]},
                                {
                                    "type": "scenario",
                                    "name": "Happy path",
                                    "tags": ["p0", "mvp-v0.1"],
                                    "steps": [{"result": {"status": "passed"}}],
                                },
                                {
                                    "type": "scenario",
                                    "name": "Undefined step counts failed",
                                    "tags": ["p1", "mvp-v0.2"],
                                    "steps": [{"result": {"status": "undefined"}}],
                                },
                                {
                                    "type": "scenario",
                                    "name": "Untested step counts not_run",
                                    "tags": ["p1", "mvp-v0.3"],
                                    "steps": [{"result": {"status": "untested"}}],
                                },
                            ],
                        }
                    ]
                ),
                encoding="utf-8",
            )
            gates = {
                "msf": {"ci_green": True, "coverage_85": True, "no_critical_dependabot": True}
            }
            parsed = mvp_score.from_json(str(behave_json))
            self.assertEqual(parsed[0][2], "passed")
            self.assertEqual(parsed[1][2], "failed")
            self.assertEqual(parsed[2][2], "not_run")

            rep = mvp_score.score(parsed, gates)
            msf = rep["msf"]
            self.assertEqual(len(msf), 3)
            self.assertEqual(msf[0]["version"], "v0.1")
            self.assertEqual(msf[0]["p0_pass_pct"], 100.0)
            self.assertTrue(msf[0]["shippable"])
            # v0.2 adds p1=2 failed over p0=3 passed -> 3/5 = 60.0%
            self.assertEqual(msf[1]["version"], "v0.2")
            self.assertEqual(msf[1]["weighted_score_pct"], 60.0)
            self.assertFalse(msf[1]["shippable"])

    def test_behave_junit_scenario_outline_and_template_expansion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fam_dir = root / "opf"
            fam_dir.mkdir()
            (fam_dir / "01_consent.feature").write_text(
                "@mvp @opf\n"
                "Feature: Consent\n"
                "  @p0 @smoke @mvp-v0.1\n"
                "  Scenario Outline: Consent status\n"
                "    Given status \"<s>\"\n"
                "    Examples:\n"
                "      | s       |\n"
                "      | valid   |\n"
                "      | revoked |\n"
                "  @p1 @regression @mvp-v0.2\n"
                "  Scenario Template: Scope refusal\n"
                "    Given scope \"<sc>\"\n"
                "    Examples:\n"
                "      | sc   |\n"
                "      | read |\n",
                encoding="utf-8",
            )
            junit = root / "TESTS-opf.xml"
            junit.write_text(
                '<testsuite tests="3">'
                '<testcase name="Consent status -- @1.1 " status="passed"/>'
                '<testcase name="Consent status -- @1.2 " status="passed"/>'
                '<testcase name="Scope refusal -- @1.1 " status="passed"/>'
                "</testsuite>",
                encoding="utf-8",
            )
            idx = mvp_score.tag_index(str(root))
            results = mvp_score.from_junit(str(junit), idx)
            self.assertEqual(len(results), 3)
            gates = {"opf": {"ci_green": True, "coverage_85": True, "no_critical_dependabot": None}}
            rep = mvp_score.score(results, gates)
            self.assertEqual(rep["opf"][0]["scenarios"], 2)
            self.assertEqual(rep["opf"][1]["scenarios"], 3)
            self.assertFalse(rep["opf"][1]["gates_ok"])
            self.assertFalse(rep["opf"][1]["shippable"])

    def test_unrounded_90_threshold_and_zero_p0_rule(self):
        # Total weight 2000 (1000 @p1): if 899 pass and 101 fail -> 89.9%
        # Wait: exact 89.95%: 1799/2000 = 89.95% -> rounds to 90.0%, must NOT be shippable!
        results = [("ok", {"@mvp", "@cbdc", "@p1", "@mvp-v0.1"}, "passed")] * 1799 + [
            ("fail", {"@mvp", "@cbdc", "@p1", "@mvp-v0.1"}, "failed")
        ] * 201
        gates = {"cbdc": {"ci_green": True, "coverage_85": True, "no_critical_dependabot": True}}
        rep = mvp_score.score(results, gates)
        row = rep["cbdc"][0]
        self.assertEqual(row["p0"], 0)
        self.assertEqual(row["p0_pass_pct"], 100.0)
        self.assertEqual(row["weighted_score_pct"], 90.0)
        self.assertFalse(row["shippable"])

    def test_dashboard_evaluated_family_gate_and_gap_separation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fam_dir = root / "cbdc"
            fam_dir.mkdir()
            (fam_dir / "01_gap.feature").write_text(
                "@mvp @cbdc @gap\n"
                "Feature: CBDC Gap\n"
                "  @p0 @e2e @mvp-v0.2\n"
                "  Scenario: Fund from deposit\n"
                "    Given a deposit account\n",
                encoding="utf-8",
            )
            cuke = root / "cuke.json"
            cuke.write_text(
                json.dumps(
                    [
                        {
                            "name": "MSF",
                            "tags": ["@mvp", "@msf"],
                            "elements": [
                                {
                                    "type": "scenario",
                                    "name": "MSF pass",
                                    "tags": ["@p0", "@mvp-v0.1"],
                                    "steps": [{"result": {"status": "passed"}}],
                                }
                            ],
                        },
                        {
                            "name": "CBDC Gap",
                            "tags": ["@mvp", "@cbdc", "@gap"],
                            "elements": [
                                {
                                    "type": "scenario",
                                    "name": "Fund from deposit",
                                    "tags": ["@p0", "@mvp-v0.2"],
                                    "steps": [{"result": {"status": "failed"}}],
                                }
                            ],
                        },
                    ]
                ),
                encoding="utf-8",
            )
            score_json = root / "score.json"
            score_md = root / "score.md"
            gates_json = root / "gates.json"
            gates_json.write_text(
                json.dumps(
                    {
                        "msf": {"ci_green": True, "coverage_85": True, "no_critical_dependabot": True},
                        "cbdc": {"ci_green": True, "coverage_85": False, "no_critical_dependabot": True},
                    }
                ),
                encoding="utf-8",
            )
            subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve().parent / "score.py"),
                    "--features",
                    str(root),
                    "--gates",
                    str(gates_json),
                    "--md",
                    str(score_md),
                    "--json",
                    str(score_json),
                    str(cuke),
                ],
                check=True,
                capture_output=True,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )
            rep = json.loads(score_json.read_text(encoding="utf-8"))
            self.assertTrue(dashboard_report.is_evaluated_shippable(rep, ["msf"]))
            # Must NOT pass when evaluating cbdc (or opf) even though msf is shippable!
            self.assertFalse(dashboard_report.is_evaluated_shippable(rep, ["cbdc"]))
            self.assertFalse(dashboard_report.is_evaluated_shippable(rep, ["opf"]))
            self.assertFalse(dashboard_report.is_evaluated_shippable(rep, []))

            parsed = dashboard_report.parse_results(str(root), [str(cuke)])
            gaps = dashboard_report.compute_gap_telemetry(parsed)
            self.assertEqual(gaps["cbdc"], {"total": 1, "passed": 0, "failed": 1, "not_run": 0})

    def test_recursive_adm_feature_by_phase_scoring_and_dashboard_telemetry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            adm_dir = root / "opf" / "adm"
            adm_dir.mkdir(parents=True)
            (root / "opf" / "01_ais.feature").write_text(
                "@mvp @opf\n"
                "Feature: OPF AIS\n"
                "  @p0 @smoke @mvp-v0.1\n"
                "  Scenario: AIS balance read\n"
                "    Given an authorised consent\n",
                encoding="utf-8",
            )
            (adm_dir / "02_adm_g.feature").write_text(
                "@mvp @opf @adm-g\n"
                "Feature: OPF ADM Governance\n"
                "  @p1 @regression @mvp-v0.1\n"
                "  Scenario Outline: OpenAPI provider check\n"
                "    Given repo \"<repo>\" conforms to OpenAPI\n"
                "    Examples:\n"
                "      | repo    |\n"
                "      | consent |\n",
                encoding="utf-8",
            )
            junit = root / "TESTS-opf-adm.xml"
            junit.write_text(
                '<testsuite tests="2">'
                '<testcase name="AIS balance read" status="passed"/>'
                '<testcase name="OpenAPI provider check -- @1.1 " status="passed"/>'
                "</testsuite>",
                encoding="utf-8",
            )
            gates_json = root / "gates.json"
            gates_json.write_text(
                json.dumps({"opf": {"ci_green": True, "coverage_85": True, "no_critical_dependabot": True}}),
                encoding="utf-8",
            )
            md_out = root / "score.md"
            json_out = root / "score.json"

            proc = subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).resolve().parent / "score.py"),
                    "--features",
                    str(root),
                    "--gates",
                    str(gates_json),
                    "--by-phase",
                    "--md",
                    str(md_out),
                    "--json",
                    str(json_out),
                    str(junit),
                ],
                check=True,
                capture_output=True,
                text=True,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self.assertIn("Score by TOGAF ADM phase (all versions):", proc.stdout)
            self.assertIn("| OPF | mvp | 1 | 1 | 100.0% |", proc.stdout)
            self.assertIn("| OPF | g | 1 | 1 | 100.0% |", proc.stdout)

            parsed = dashboard_report.parse_results(str(root), [str(junit)])
            adm_phases = dashboard_report.compute_adm_phase_telemetry(parsed)
            self.assertEqual(adm_phases["opf"]["mvp"]["scenarios"], 1)
            self.assertEqual(adm_phases["opf"]["g"]["scenarios"], 1)
            self.assertEqual(adm_phases["opf"]["g"]["weighted_score_pct"], 100.0)


if __name__ == "__main__":
    unittest.main()
