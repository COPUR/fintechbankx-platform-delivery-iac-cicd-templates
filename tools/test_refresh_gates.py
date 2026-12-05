import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import detect_family_tags  # noqa: E402
import refresh_gates  # noqa: E402


class RefreshGatesTests(unittest.TestCase):
    def test_evaluate_local_coverage_from_coverage_summary_and_jacoco(self):
        with tempfile.TemporaryDirectory() as tmp:
            cov_root = Path(tmp)
            (cov_root / "opf").mkdir()
            (cov_root / "opf" / "coverage-summary.json").write_text(
                json.dumps({"coverage": {"overallPercent": 87.4}}),
                encoding="utf-8",
            )
            (cov_root / "lend").mkdir()
            (cov_root / "lend" / "jacocoTestReport.xml").write_text(
                '<report name="lend"><counter type="LINE" missed="20" covered="80"/></report>',
                encoding="utf-8",
            )

            ok_opf, note_opf = refresh_gates.evaluate_local_coverage("opf", cov_root)
            self.assertTrue(ok_opf)
            self.assertIn("87.40%", note_opf)

            ok_lend, note_lend = refresh_gates.evaluate_local_coverage("lend", cov_root)
            self.assertFalse(ok_lend)
            self.assertIn("80.00%", note_lend)

            ok_cbdc, _ = refresh_gates.evaluate_local_coverage("cbdc", cov_root)
            self.assertIsNone(ok_cbdc)

    def test_refresh_gates_github_live_fail_closed_on_errors(self):
        base = {f: {"ci_green": None, "coverage_85": None, "no_critical_dependabot": None} for f in refresh_gates.FAMS}
        fam_map = {
            "opf": {"repositories": ["COPUR/OPF_Agentive_Platform_V4"]},
            "cbdc": {"repositories": ["COPUR/mbridge-cbdc-wallet-platform"]},
        }

        def fake_get(_api_base, rel_path, _token):
            if rel_path == "repos/COPUR/OPF_Agentive_Platform_V4":
                return 200, {"default_branch": "main"}
            if rel_path.startswith("repos/COPUR/OPF_Agentive_Platform_V4/actions/runs"):
                return 200, {"workflow_runs": [{"workflow_id": 1, "conclusion": "success"}]}
            if rel_path.startswith("repos/COPUR/OPF_Agentive_Platform_V4/dependabot/alerts"):
                return 200, []
            if rel_path == "repos/COPUR/mbridge-cbdc-wallet-platform":
                return 200, {"default_branch": "main"}
            if rel_path.startswith("repos/COPUR/mbridge-cbdc-wallet-platform/actions/runs"):
                return 200, {"workflow_runs": [{"workflow_id": 2, "conclusion": "failure"}]}
            if rel_path.startswith("repos/COPUR/mbridge-cbdc-wallet-platform/dependabot/alerts"):
                return 403, None  # permission denied -> fail closed None
            return 404, None

        with mock.patch.object(refresh_gates, "_github_get_json", side_effect=fake_get):
            with tempfile.TemporaryDirectory() as tmp:
                cov_dir = Path(tmp)
                (cov_dir / "opf").mkdir()
                (cov_dir / "opf" / "coverage-summary.json").write_text(
                    json.dumps({"coverage": {"overallPercent": 90.0}}),
                    encoding="utf-8",
                )
                out = refresh_gates.refresh_gates(
                    base_gates=base,
                    family_repos=fam_map,
                    coverage_dir=cov_dir,
                    github_live=True,
                )

        self.assertTrue(out["opf"]["ci_green"])
        self.assertTrue(out["opf"]["coverage_85"])
        self.assertTrue(out["opf"]["no_critical_dependabot"])
        self.assertFalse(out["cbdc"]["ci_green"])
        self.assertIsNone(out["cbdc"]["coverage_85"])
        self.assertIsNone(out["cbdc"]["no_critical_dependabot"])
        self.assertIsNone(out["msf"]["ci_green"])


class DetectFamilyTagsTests(unittest.TestCase):
    def test_build_tag_expression_and_validation(self):
        self.assertEqual(detect_family_tags.build_tag_expression("", "", []), "@mvp and @smoke")
        self.assertEqual(
            detect_family_tags.build_tag_expression("", "opf", ["den"]),
            "(@mvp and @smoke) or (@mvp and @opf) or (@mvp and @den)",
        )
        with self.assertRaises(ValueError):
            detect_family_tags.build_tag_expression("", "unknown", [])
        with self.assertRaises(ValueError):
            detect_family_tags.build_tag_expression("@mvp; rm -rf /", "", [])


if __name__ == "__main__":
    unittest.main()
