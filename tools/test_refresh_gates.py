import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import detect_family_tags  # noqa: E402
import fetch_nightly_artifacts  # noqa: E402
import refresh_gates  # noqa: E402


class RefreshGatesTests(unittest.TestCase):
    def test_per_repo_coverage_requires_all_repos_at_least_85_never_averaged(self):
        with tempfile.TemporaryDirectory() as tmp:
            cov_root = Path(tmp)
            # Two repos in lend: 95% and 80% (average 87.5% MUST STILL FAIL CLOSED AS False!)
            (cov_root / "lend" / "enhanced-loan-management").mkdir(parents=True)
            (cov_root / "lend" / "enhanced-loan-management" / "coverage-summary.json").write_text(
                json.dumps({"coverage": {"overallPercent": 80.0}}),
                encoding="utf-8",
            )
            (cov_root / "lend" / "fintechbankx-lendingpayments-loan-lifecycle-core").mkdir(parents=True)
            (cov_root / "lend" / "fintechbankx-lendingpayments-loan-lifecycle-core" / "coverage-summary.json").write_text(
                json.dumps({"coverage": {"overallPercent": 95.0}}),
                encoding="utf-8",
            )

            ok_lend, note_lend = refresh_gates.evaluate_local_coverage(
                "lend",
                cov_root,
                repositories=[
                    "COPUR/enhanced-loan-management",
                    "COPUR/fintechbankx-lendingpayments-loan-lifecycle-core",
                ],
            )
            self.assertIs(ok_lend, False)
            self.assertIn("80.00%", note_lend)

            # One repo passes >=85%, second repo missing -> fail-closed None!
            (cov_root / "opf" / "fintechbankx-openfinance-consent-auth-service").mkdir(parents=True)
            (cov_root / "opf" / "fintechbankx-openfinance-consent-auth-service" / "coverage-summary.json").write_text(
                json.dumps({"coverage": {"overallPercent": 92.0}}),
                encoding="utf-8",
            )
            ok_opf, _ = refresh_gates.evaluate_local_coverage(
                "opf",
                cov_root,
                repositories=[
                    "COPUR/fintechbankx-openfinance-consent-auth-service",
                    "COPUR/fintechbankx-openfinance-retail-data-personal-financial",
                ],
            )
            self.assertIsNone(ok_opf)

            # Multiple JaCoCo XMLs in one repo: 96% and 82% -> False, not averaged!
            (cov_root / "msf" / "MasruFi_Framework" / "mod-a").mkdir(parents=True)
            (cov_root / "msf" / "MasruFi_Framework" / "mod-b").mkdir(parents=True)
            (cov_root / "msf" / "MasruFi_Framework" / "mod-a" / "jacocoTestReport.xml").write_text(
                '<report name="a"><counter type="LINE" missed="4" covered="96"/></report>',
                encoding="utf-8",
            )
            (cov_root / "msf" / "MasruFi_Framework" / "mod-b" / "jacocoTestReport.xml").write_text(
                '<report name="b"><counter type="LINE" missed="18" covered="82"/></report>',
                encoding="utf-8",
            )
            ok_msf, _ = refresh_gates.evaluate_local_coverage(
                "msf",
                cov_root,
                repositories=["COPUR/MasruFi_Framework"],
            )
            self.assertIs(ok_msf, False)

    def test_refresh_gates_github_live_fail_closed_on_errors(self):
        base = {f: {"ci_green": None, "coverage_85": None, "no_critical_dependabot": None} for f in refresh_gates.FAMS}
        fam_map = {
            "opf": {"repositories": ["COPUR/fintechbankx-openfinance-consent-auth-service"]},
            "cbdc": {"repositories": ["COPUR/enterprise-loan-management-system"]},
        }

        def fake_get(_api_base, rel_path, _token):
            if rel_path == "repos/COPUR/fintechbankx-openfinance-consent-auth-service":
                return 200, {"default_branch": "main"}
            if rel_path.startswith("repos/COPUR/fintechbankx-openfinance-consent-auth-service/actions/runs"):
                return 200, {"workflow_runs": [{"workflow_id": 1, "conclusion": "success"}]}
            if rel_path.startswith("repos/COPUR/fintechbankx-openfinance-consent-auth-service/dependabot/alerts"):
                return 200, []
            if rel_path == "repos/COPUR/enterprise-loan-management-system":
                return 200, {"default_branch": "main"}
            if rel_path.startswith("repos/COPUR/enterprise-loan-management-system/actions/runs"):
                return 200, {"workflow_runs": [{"workflow_id": 2, "conclusion": "failure"}]}
            if rel_path.startswith("repos/COPUR/enterprise-loan-management-system/dependabot/alerts"):
                return 403, None
            return 404, None

        with mock.patch.object(refresh_gates, "_github_get_json", side_effect=fake_get):
            with tempfile.TemporaryDirectory() as tmp:
                cov_dir = Path(tmp)
                repo_dir = cov_dir / "opf" / "fintechbankx-openfinance-consent-auth-service"
                repo_dir.mkdir(parents=True)
                (repo_dir / "coverage-summary.json").write_text(
                    json.dumps({"coverage": {"overallPercent": 90.0}}),
                    encoding="utf-8",
                )
                out = refresh_gates.refresh_gates(
                    base_gates=base,
                    family_repos=fam_map,
                    coverage_dir=cov_dir,
                    github_live=True,
                )

        self.assertIs(out["opf"]["ci_green"], True)
        self.assertIs(out["opf"]["coverage_85"], True)
        self.assertIs(out["opf"]["no_critical_dependabot"], True)
        self.assertIs(out["cbdc"]["ci_green"], False)
        self.assertIsNone(out["cbdc"]["coverage_85"])
        self.assertIsNone(out["cbdc"]["no_critical_dependabot"])

    def test_family_repos_manifest_uses_valid_copur_slugs(self):
        manifest = json.loads((Path(__file__).resolve().parent / "family-repos.json").read_text(encoding="utf-8"))
        for fam in refresh_gates.FAMS:
            repos = manifest[fam]["repositories"]
            self.assertGreaterEqual(len(repos), 1)
            for slug in repos:
                self.assertRegex(slug, refresh_gates.REPO_SLUG_RE)
                self.assertTrue(slug.startswith("COPUR/"))

    def test_safe_extract_zip_blocks_zip_slip_and_disallowed_extensions(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../escape.json", '{"bad": true}')
            zf.writestr("run.sh", "echo nope")
            zf.writestr("nested/cucumber.json", "[]")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "art"
            paths = fetch_nightly_artifacts._safe_extract_zip(buf.getvalue(), dest)
            self.assertEqual(len(paths), 1)
            self.assertEqual(paths[0].name, "cucumber.json")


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
