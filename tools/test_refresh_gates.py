import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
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

    def test_changed_files_infer_families_and_cli_main(self):
        self.assertEqual(detect_family_tags.changed_files("", "abc"), [])
        self.assertEqual(detect_family_tags.changed_files("0" * 40, "abc"), [])

        with mock.patch.object(
            detect_family_tags.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["git"], 1, stdout="", stderr="err"),
        ):
            self.assertEqual(detect_family_tags.changed_files("aaa", "bbb"), [])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            feat_dir = root / "features"
            feat_dir.mkdir()
            (feat_dir / "custom.feature").write_text("@mvp @lend\nFeature: Lend\n", encoding="utf-8")
            touched_dir = root / "opf"
            touched_dir.mkdir()
            feat_in_cwd = touched_dir / "01_a.feature"
            feat_in_cwd.write_text("@mvp @opf\nFeature: OPF\n", encoding="utf-8")

            fams = detect_family_tags.infer_touched_families(
                ["features/custom.feature", str(feat_in_cwd), "docs/den-guide.md"],
                feat_dir,
            )
            self.assertEqual(fams, ["lend", "opf", "den"])
            self.assertEqual(detect_family_tags.build_tag_expression(" @mvp ", "opf", fams), "@mvp")

            out_list = root / "changed.txt"
            gh_out = root / "gh_output.txt"
            stdout_buf = io.StringIO()
            with mock.patch.object(
                detect_family_tags,
                "changed_files",
                return_value=[str(feat_in_cwd), "docs/readme.md"],
            ):
                with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out)}):
                    with mock.patch.object(
                        sys,
                        "argv",
                        [
                            "detect_family_tags.py",
                            "--features-dir",
                            str(feat_dir),
                            "--family",
                            "msf",
                            "--base-sha",
                            "aaa",
                            "--head-sha",
                            "bbb",
                            "--changed-features-out",
                            str(out_list),
                        ],
                    ):
                        with contextlib.redirect_stdout(stdout_buf):
                            detect_family_tags.main()

            self.assertIn("families=msf,opf", stdout_buf.getvalue())
            self.assertIn("changed_features_count=1", gh_out.read_text(encoding="utf-8"))
            self.assertEqual(out_list.read_text(encoding="utf-8").strip(), str(feat_in_cwd))


class NightlyFetchAndRefreshCliTests(unittest.TestCase):
    def test_fetch_artifacts_and_cli_with_mocked_github(self):
        with self.assertRaises(ValueError):
            fetch_nightly_artifacts._download_bytes("https://evil.example/a.zip", None)

        # Redirect handler drops Authorization off api.github.com
        handler = fetch_nightly_artifacts._NoAuthRedirectHandler()
        orig_req = fetch_nightly_artifacts.urllib.request.Request(
            "https://api.github.com/a", headers={"Authorization": "Bearer red"}
        )
        redir = handler.redirect_request(orig_req, None, 302, "Found", {}, "https://objects.githubusercontent.com/blob")
        self.assertIsNotNone(redir)
        self.assertNotIn("Authorization", redir.headers)

        # HTTP helper coverage in fetch_nightly_artifacts._download_bytes
        fake_resp = mock.MagicMock()
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.read.return_value = b"ZIPDATA"
        fake_opener = mock.MagicMock()
        fake_opener.open.return_value = fake_resp
        with mock.patch.object(fetch_nightly_artifacts.urllib.request, "build_opener", return_value=fake_opener):
            self.assertEqual(
                fetch_nightly_artifacts._download_bytes("https://api.github.com/repos/COPUR/x/actions/artifacts/1/zip", "tok"),
                b"ZIPDATA",
            )
        fake_opener.open.side_effect = urllib.error.URLError("offline")
        with mock.patch.object(fetch_nightly_artifacts.urllib.request, "build_opener", return_value=fake_opener):
            self.assertIsNone(
                fetch_nightly_artifacts._download_bytes("https://api.github.com/repos/COPUR/x/actions/artifacts/1/zip", None)
            )

        cov_buf = io.BytesIO()
        with zipfile.ZipFile(cov_buf, "w") as zf:
            zf.writestr("coverage-summary.json", json.dumps({"coverage": {"overallPercent": 91.2}}))
            zf.writestr("dir/", "")
            zi = zipfile.ZipInfo("sym.json")
            zi.external_attr = 0o120777 << 16
            zf.writestr(zi, "x")
        res_buf = io.BytesIO()
        with zipfile.ZipFile(res_buf, "w") as zf:
            zf.writestr("TESTS-opf.xml", "<testsuite/>")

        def fake_get(_base, rel_path, _tok):
            if rel_path == "repos/COPUR/opf-repo":
                return 200, {"default_branch": "main"}
            if rel_path.endswith("per_page=10"):
                return 200, {"workflow_runs": [{"id": "skip-non-int"}, {"id": 42}]}
            if rel_path.endswith("actions/runs/42/artifacts"):
                return 200, {
                    "artifacts": [
                        {"name": "expired-cov", "expired": True, "archive_download_url": "https://api.github.com/x"},
                        {"name": "other-thing", "expired": False, "archive_download_url": "https://api.github.com/y"},
                        {"name": "coverage-report", "expired": False, "archive_download_url": "https://api.github.com/cov"},
                        {"name": "coverage-report", "expired": False, "archive_download_url": "https://api.github.com/cov"},
                        {"name": "junit-results", "expired": False, "archive_download_url": "https://api.github.com/res"},
                    ]
                }
            return 404, None

        def fake_dl(url, _tok):
            return cov_buf.getvalue() if url.endswith("/cov") else res_buf.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fmap = root / "family-repos.json"
            fmap.write_text(
                json.dumps(
                    {
                        "opf": {"repositories": ["invalid-slug", "COPUR/opf-repo", "COPUR/down-repo"]},
                    }
                ),
                encoding="utf-8",
            )
            manifest = root / "out" / "manifest.json"
            buf = io.StringIO()
            with mock.patch.object(fetch_nightly_artifacts, "_github_get_json", side_effect=fake_get):
                with mock.patch.object(fetch_nightly_artifacts, "_download_bytes", side_effect=fake_dl):
                    with mock.patch.object(
                        sys,
                        "argv",
                        [
                            "fetch_nightly_artifacts.py",
                            "--family-map",
                            str(fmap),
                            "--coverage-dir",
                            str(root / "cov"),
                            "--results-dir",
                            str(root / "res"),
                            "--manifest-out",
                            str(manifest),
                        ],
                    ):
                        with contextlib.redirect_stdout(buf):
                            fetch_nightly_artifacts.main()

            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["repos_checked"], 2)
            self.assertEqual(len(data["coverage_files"]), 1)
            self.assertEqual(len(data["result_files"]), 1)
            self.assertIn("Checked 2 repo(s)", buf.getvalue())

    def test_refresh_gates_main_and_flat_or_http_helpers(self):
        with self.assertRaises(ValueError):
            refresh_gates._github_get_json("http://insecure.example", "repos/a/b", None)

        fake_http = mock.MagicMock()
        fake_http.__enter__.return_value = fake_http
        fake_http.status = 200
        fake_http.read.return_value = b'{"ok": true}'
        with mock.patch.object(refresh_gates.urllib.request, "urlopen", return_value=fake_http):
            self.assertEqual(refresh_gates._github_get_json("https://api.github.com", "repos/a/b", "t"), (200, {"ok": True}))
        with mock.patch.object(
            refresh_gates.urllib.request,
            "urlopen",
            side_effect=urllib.error.HTTPError("https://api.github.com/x", 403, "Forbidden", {}, None),
        ):
            self.assertEqual(refresh_gates._github_get_json("https://api.github.com", "repos/a/b", None), (403, None))
        with mock.patch.object(refresh_gates.urllib.request, "urlopen", side_effect=urllib.error.URLError("down")):
            self.assertEqual(refresh_gates._github_get_json("https://api.github.com", "repos/a/b", None), (0, None))

        self.assertEqual(refresh_gates.evaluate_repo_ci("https://api.github.com", "badslug", None)[0], None)
        self.assertEqual(refresh_gates.evaluate_repo_dependabot("https://api.github.com", "badslug", None)[0], None)
        self.assertIsNone(refresh_gates.evaluate_local_coverage("opf", None)[0])

        with mock.patch.object(
            refresh_gates,
            "_github_get_json",
            side_effect=[
                (200, {"default_branch": "main"}),
                (200, {"workflow_runs": []}),
                (200, {"default_branch": "main"}),
                (200, {"workflow_runs": [{"workflow_id": 9, "conclusion": "skipped"}]}),
                (200, [{"number": 1}]),
            ],
        ):
            self.assertEqual(refresh_gates.evaluate_repo_ci("https://api.github.com", "COPUR/x", None)[1], "COPUR/x:no-completed-runs")
            self.assertEqual(refresh_gates.evaluate_repo_ci("https://api.github.com", "COPUR/x", None)[1], "COPUR/x:ci-inconclusive")
            self.assertIs(refresh_gates.evaluate_repo_dependabot("https://api.github.com", "COPUR/x", None)[0], False)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cov_dir = root / "cov"
            (cov_dir / "den").mkdir(parents=True)
            (cov_dir / "den" / "coverage-summary.json").write_text('{"coverage": {"overallPercent": 88.5}}', encoding="utf-8")
            self.assertIs(refresh_gates.evaluate_local_coverage("den", cov_dir)[0], True)

            nested_cov = root / "nested" / "cbdc"
            nested_cov.mkdir(parents=True)
            (nested_cov / "coverage-summary-custom.json").write_text('{"coverage": {"overallPercent": 90.0}}', encoding="utf-8")
            self.assertIs(refresh_gates.evaluate_local_coverage("cbdc", root / "nested")[0], True)

            flat_cov = root / "flat"
            flat_cov.mkdir()
            (flat_cov / "opf-coverage-summary.json").write_text('{"coverage": {"overallPercent": 86.0}}', encoding="utf-8")
            self.assertIs(refresh_gates.evaluate_local_coverage("opf", flat_cov)[0], True)
            (flat_cov / "bad-coverage-summary.json").write_text("{bad-json", encoding="utf-8")
            self.assertIsNone(refresh_gates.evaluate_local_coverage("bad", flat_cov)[0])

            bad_xml = root / "bad.xml"
            bad_xml.write_text("<broken", encoding="utf-8")
            self.assertIsNone(refresh_gates._jacoco_line_pct(bad_xml))
            empty_xml = root / "empty.xml"
            empty_xml.write_text("<report/>", encoding="utf-8")
            self.assertIsNone(refresh_gates._jacoco_line_pct(empty_xml))

            gates_in = root / "gates.json"
            gates_in.write_text(json.dumps({"_comment": "keep", "opf": {"ci_green": None}}), encoding="utf-8")
            fam_map = root / "family-repos.json"
            fam_map.write_text(json.dumps({"opf": {"repositories": []}}), encoding="utf-8")
            out_path = root / "out" / "gates.json"
            with mock.patch.object(
                sys,
                "argv",
                [
                    "refresh_gates.py",
                    "--gates",
                    str(gates_in),
                    "--family-map",
                    str(fam_map),
                    "--coverage-dir",
                    str(flat_cov),
                    "--github-live",
                    "--out",
                    str(out_path),
                ],
            ):
                refresh_gates.main()

            res = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(res["_comment"], "keep")
            self.assertIsNone(res["opf"]["ci_green"])


if __name__ == "__main__":
    unittest.main()
