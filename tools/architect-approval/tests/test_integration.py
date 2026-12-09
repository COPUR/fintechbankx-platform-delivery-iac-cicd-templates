"""Integration tests: the script as shipped (runpy __main__ and a real subprocess, as the reusable workflow runs it)
against the loopback fake, end to end across a PR's life: open -> verdicts -> new head -> re-approval -> gate merge audit."""
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "approval_gate.py")
sys.path.insert(0, HERE)
import approval_gate as ag  # noqa: E402
from tests.fakegh import FakeGitHub  # noqa: E402
from tests.helpers import HEAD, APPROVALS, base_env, comment, review, line  # noqa: E402


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.addCleanup(self.gh.close)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.gh.prs[9] = {"number": 9, "state": "open", "head": {"sha": HEAD}}
        self.gh.files[9] = ["src/orchestrator/mergegates.py", "tests/test_x.py"]

    def env(self, name, payload, **extra):
        p = os.path.join(self.tmp.name, f"{name}.json")
        with open(p, "w") as fh:
            json.dump(payload, fh)
        return base_env(self.gh.url, GITHUB_EVENT_NAME=name, GITHUB_EVENT_PATH=p, **extra)

    def subprocess_run(self, env):
        full = {"PATH": os.environ.get("PATH", ""), **env}
        return subprocess.run([sys.executable, SCRIPT], env=full, capture_output=True, text=True, timeout=60)

    def runpy_run(self, env):
        with mock.patch.dict(os.environ, env, clear=True), self.assertRaises(SystemExit) as cm:
            runpy.run_path(SCRIPT, run_name="__main__")
        return cm.exception.code

    def last(self, sha=HEAD, ctx=ag.STATUS_CONTEXT):
        return [s for s in self.gh.statuses.get(sha, []) if s["context"] == ctx][-1]

    def test_full_pr_lifecycle_through_the_real_cli(self):
        r = self.subprocess_run(self.env("pull_request", {"pull_request": {"number": 9}}))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.last()["state"], "failure")
        self.assertNotIn("ghs_test_token_never_printed", r.stdout + r.stderr)

        self.gh.comments[9] = [comment(b) for b in APPROVALS]
        self.subprocess_run(self.env("issue_comment", {"issue": {"number": 9, "pull_request": {}}}))
        self.assertIn("sensitive change", self.last()["description"])   # mergegates.py is a gate file

        self.gh.reviews[9] = [review(line("technology-architect"))]
        self.subprocess_run(self.env("pull_request_review", {"pull_request": {"number": 9}}))
        self.assertEqual(self.last()["state"], "success")

        new = "e" * 40
        self.gh.prs[9]["head"]["sha"] = new
        self.subprocess_run(self.env("pull_request", {"pull_request": {"number": 9}}))
        self.assertEqual(self.last(new)["state"], "failure")              # every old verdict names the old head

        self.gh.comments[9] += [comment(line(t, sha=new), at="2026-12-09T13:00:00Z")
                                for t in ("cicd-devsecops", "business-architect", "technology-architect")]
        self.subprocess_run(self.env("issue_comment", {"issue": {"number": 9, "pull_request": {}}}))
        self.assertEqual(self.last(new)["state"], "success")

        merge = "f" * 40
        self.gh.commit_pulls[merge] = [{"number": 9, "merge_commit_sha": merge, "merged_at": "x", "head": {"sha": new}}]
        self.gh.comments[9].append(comment(f"[chief-orchestrator] MERGE-GATE: PASS head={new}"))
        r = self.subprocess_run(self.env("push", {"after": merge}))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.last(merge, ag.AUDIT_CONTEXT)["state"], "success")

    def test_runpy_main_entry_point_exit_codes(self):
        self.assertEqual(self.runpy_run(self.env("pull_request", {"pull_request": {"number": 9}})), 0)
        self.assertEqual(self.last()["state"], "failure")
        self.assertEqual(self.runpy_run(self.env("pull_request", {"pull_request": {"number": 9}}, AAG_MODE="bogus")), 2)

    def test_unreachable_api_is_a_clear_error(self):
        env = self.env("pull_request", {"pull_request": {"number": 9}})
        env["GITHUB_API_URL"] = self.gh.url + "/missing-prefix"
        r = self.subprocess_run(env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("HTTP 404", r.stdout)


if __name__ == "__main__":
    unittest.main()
