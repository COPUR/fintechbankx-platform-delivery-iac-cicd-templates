import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_inprocess_score_by_phase_main_and_dashboard_report_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            res_dir = root / "junit"
            res_dir.mkdir()
            (root / "opf" / "adm").mkdir(parents=True)
            (root / "opf" / "01_ais.feature").write_text(
                "@mvp @opf\n"
                "Feature: AIS\n"
                "  @p0 @smoke @mvp-v0.1\n"
                "  Scenario: AIS read\n"
                "    Given a consent\n",
                encoding="utf-8",
            )
            (root / "opf" / "adm" / "02_adm_g.feature").write_text(
                "@mvp @opf @adm-g @gap\n"
                "Feature: ADM Gap\n"
                "  @p1 @regression @mvp-v0.1\n"
                "  Scenario: ADM check\n"
                "    Given a rule\n"
                "  @p2 @regression @mvp-v0.1\n"
                "  Scenario: ADM skipped\n"
                "    Given a skipped rule\n",
                encoding="utf-8",
            )
            (res_dir / "TESTS-opf.xml").write_text(
                '<testsuite tests="3">'
                '<testcase name="AIS read" status="passed"/>'
                '<testcase name="ADM check"><failure message="boom"/></testcase>'
                '<testcase name="ADM skipped"><skipped/></testcase>'
                "</testsuite>",
                encoding="utf-8",
            )
            (root / "missing_ok.json").write_text(
                json.dumps([{"tags": ["other"], "elements": [{"tags": [], "steps": [{"result": {"status": "passed"}}]}]}]),
                encoding="utf-8",
            )
            gates_json = root / "gates.json"
            gates_json.write_text(
                json.dumps({"opf": {"ci_green": True, "coverage_85": True, "no_critical_dependabot": True}}),
                encoding="utf-8",
            )
            score_md = root / "score.md"
            score_json = root / "score.json"
            buf = io.StringIO()
            with mock.patch.object(
                sys,
                "argv",
                [
                    "score.py",
                    "--features",
                    str(root),
                    "--gates",
                    str(gates_json),
                    "--by-phase",
                    "--md",
                    str(score_md),
                    "--json",
                    str(score_json),
                    str(res_dir),
                ],
            ):
                with contextlib.redirect_stdout(buf):
                    mvp_score.main()

            out_txt = buf.getvalue()
            self.assertIn("| OPF | v0.1 |", out_txt)
            self.assertIn("| OPF | g | 2 | 0 | 0.0% |", out_txt)

            cov_summary = root / "coverage-summary.json"
            cov_summary.write_text(
                json.dumps(
                    {
                        "coverage": {"overallPercent": 92.5, "minThreshold": 85, "thresholdPassed": True},
                        "tests": {"passed": 10, "total": 10, "failed": 0, "skipped": 0},
                    }
                ),
                encoding="utf-8",
            )
            dash_json = root / "out" / "dashboard.json"
            dash_md = root / "out" / "dashboard.md"
            gh_out = root / "gh_output.txt"
            with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out)}):
                with mock.patch.object(
                    sys,
                    "argv",
                    [
                        "dashboard_report.py",
                        "--score-json",
                        str(score_json),
                        "--score-md",
                        str(score_md),
                        "--gates",
                        str(gates_json),
                        "--features",
                        str(root),
                        "--coverage-summary",
                        str(cov_summary),
                        "--evaluated-families",
                        "opf",
                        "--tag-expression",
                        "@mvp and @opf",
                        "--out-json",
                        str(dash_json),
                        "--out-md",
                        str(dash_md),
                        str(res_dir / "TESTS-opf.xml"),
                        str(root / "missing_ok.json"),
                        str(root / "does-not-exist.xml"),
                    ],
                ):
                    dashboard_report.main()

            dash = json.loads(dash_json.read_text(encoding="utf-8"))
            self.assertFalse(dash["shippable"])
            self.assertIn("`92.50%`", dash_md.read_text(encoding="utf-8"))
            self.assertIn("### `@gap` Scenarios", dash_md.read_text(encoding="utf-8"))
            self.assertIn("shippable=false", gh_out.read_text(encoding="utf-8"))

            empty_md = dashboard_report.render_comment_markdown(
                "", {"evaluated_families": ["opf"], "shippable": True, "coverage_summary": {"overallPercent": None, "tests": {}}}
            )
            self.assertIn("fail-closed: `shippable=false`", empty_md)
            self.assertIn("`N/A`", empty_md)


if __name__ == "__main__":
    unittest.main()
