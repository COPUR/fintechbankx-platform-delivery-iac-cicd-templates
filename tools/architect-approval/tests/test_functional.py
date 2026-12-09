"""Functional tests: main() and the real HTTP client against a loopback fake GitHub (pagination, statuses, errors)."""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import approval_gate as ag  # noqa: E402
from tests.fakegh import FakeGitHub  # noqa: E402
from tests.helpers import HEAD, OLD, REPO, APPROVALS, base_env, comment, review, line  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.addCleanup(self.gh.close)
        self.gh.prs[5] = {"number": 5, "state": "open", "head": {"sha": HEAD}}
        self.gh.files[5] = ["src/a.py", "src/b.py", "README.md"]
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def event(self, name, payload, **env):
        p = os.path.join(self.tmp.name, "event.json")
        with open(p, "w") as fh:
            json.dump(payload, fh)
        out = io.StringIO()
        rc = ag.main(base_env(self.gh.url, GITHUB_EVENT_NAME=name, GITHUB_EVENT_PATH=p, **env), out=out)
        return rc, out.getvalue()

    def status(self, sha=HEAD, context=ag.STATUS_CONTEXT):
        return [s for s in self.gh.statuses.get(sha, []) if s["context"] == context]


class EvaluateMode(Base):
    def test_pull_request_without_verdicts_posts_failure(self):
        rc, out = self.event("pull_request", {"pull_request": {"number": 5}})
        self.assertEqual(rc, 0)
        st = self.status()
        self.assertEqual(st[-1]["state"], "failure")
        self.assertTrue(st[-1]["description"].startswith("waiting: missing cicd-devsecops"))
        self.assertEqual(st[-1]["target_url"], "https://github.com/COPUR/demo/actions/runs/42")
        self.assertIn("::notice title=architect-approval-on-head::", out)

    def test_comment_verdicts_across_pages_turn_status_green(self):
        self.gh.comments[5] = [comment("noise"), comment(APPROVALS[0]), comment("more noise"), comment(APPROVALS[1]), comment(APPROVALS[2])]
        rc, out = self.event("issue_comment", {"issue": {"number": 5, "pull_request": {"url": "x"}}})
        self.assertEqual(rc, 0)
        self.assertEqual(self.status()[-1]["state"], "success")
        self.assertEqual(json.loads(out.splitlines()[0])["approved_roles"], ["business", "cicd-devsecops", "data"])

    def test_review_event_uses_review_commit(self):
        self.gh.reviews[5] = [review(APPROVALS[0], commit=OLD), review(APPROVALS[1]), review(APPROVALS[2])]
        self.event("pull_request_review", {"pull_request": {"number": 5}})
        self.assertEqual(self.status()[-1]["state"], "failure")
        self.gh.reviews[5].append(review(APPROVALS[0], at="2026-12-09T11:00:00Z"))
        self.event("pull_request_review", {"pull_request": {"number": 5}})
        self.assertEqual(self.status()[-1]["state"], "success")

    def test_new_head_invalidates_earlier_approvals(self):
        self.gh.comments[5] = [comment(b) for b in APPROVALS]
        self.event("pull_request", {"pull_request": {"number": 5}})
        self.assertEqual(self.status()[-1]["state"], "success")
        new = "c" * 40
        self.gh.prs[5]["head"]["sha"] = new
        self.event("pull_request", {"pull_request": {"number": 5}})
        self.assertEqual(self.status(new)[-1]["state"], "failure")

    def test_sensitive_files_found_on_a_later_page(self):
        self.gh.files[5] = ["a.py", "b.py", "c.py", ".github/workflows/ci.yml"]
        self.gh.comments[5] = [comment(b) for b in APPROVALS]
        self.event("pull_request", {"pull_request": {"number": 5}})
        self.assertIn("sensitive change", self.status()[-1]["description"])
        self.gh.comments[5].append(comment(line("security-architect")))
        self.event("pull_request", {"pull_request": {"number": 5}})
        self.assertEqual(self.status()[-1]["state"], "success")

    def test_plain_issue_comment_is_ignored(self):
        rc, out = self.event("issue_comment", {"issue": {"number": 5}})
        self.assertEqual((rc, self.gh.posts), (0, []))
        self.assertIn("nothing to evaluate", out)

    def test_closed_pr_is_reported_but_no_status_is_posted(self):
        self.gh.prs[5]["state"] = "closed"
        rc, out = self.event("pull_request", {"pull_request": {"number": 5}})
        self.assertEqual((rc, self.gh.posts), (0, []))
        self.assertIn("not open", out)

    def test_workflow_dispatch_with_explicit_pr(self):
        rc, _ = self.event("workflow_dispatch", {}, AAG_PR="5")
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.status()), 1)

    def test_dry_run_posts_nothing(self):
        rc, out = self.event("pull_request", {"pull_request": {"number": 5}}, AAG_DRY_RUN="true")
        self.assertEqual((rc, self.gh.posts), (0, []))
        self.assertIn('"ok": false', out)

    def test_api_error_exits_1_and_never_prints_the_token(self):
        self.gh.fail["/repos/COPUR/demo/pulls/5"] = 500
        rc, out = self.event("pull_request", {"pull_request": {"number": 5}})
        self.assertEqual(rc, 1)
        self.assertIn("HTTP 500", out)
        self.assertNotIn("ghs_test_token_never_printed", out)
        self.assertEqual(self.gh.auth_headers[0], "Bearer ghs_test_token_never_printed")

    def test_status_write_refused_exits_1(self):
        self.gh.fail[f"/repos/{REPO}/statuses/{HEAD}"] = 403
        rc, out = self.event("pull_request", {"pull_request": {"number": 5}})
        self.assertEqual(rc, 1)
        self.assertIn("HTTP 403", out)

    def test_missing_event_file_means_nothing_to_do(self):
        out = io.StringIO()
        rc = ag.main(base_env(self.gh.url, GITHUB_EVENT_NAME="pull_request", GITHUB_EVENT_PATH="/nonexistent"), out=out)
        self.assertEqual(rc, 0)
        self.assertIn("nothing to evaluate", out.getvalue())


class AuditMode(Base):
    MERGE = "d" * 40

    def merged(self):
        self.gh.commit_pulls[self.MERGE] = [{"number": 5, "merge_commit_sha": self.MERGE, "merged_at": "2026-12-09T12:00:00Z", "head": {"sha": HEAD}}]

    def test_direct_push_is_flagged(self):
        rc, out = self.event("push", {"after": self.MERGE})
        self.assertEqual(rc, 0)
        st = self.status(self.MERGE, ag.AUDIT_CONTEXT)[-1]
        self.assertEqual(st["state"], "failure")
        self.assertIn("direct push", st["description"])
        self.assertIn("::warning title=merged outside the orchestrator gate::", out)

    def test_merge_without_status_or_marker_is_flagged(self):
        self.merged()
        self.event("push", {"after": self.MERGE})
        st = self.status(self.MERGE, ag.AUDIT_CONTEXT)[-1]
        self.assertEqual(st["state"], "failure")
        self.assertIn("was not success", st["description"])
        self.assertIn("MERGE-GATE", st["description"])

    def test_gate_merge_passes(self):
        self.merged()
        self.gh.statuses[HEAD] = [{"context": ag.STATUS_CONTEXT, "state": "failure"}, {"context": ag.STATUS_CONTEXT, "state": "success"}]
        self.gh.comments[5] = [comment("x"), comment(f"[chief-orchestrator] MERGE-GATE: PASS head={HEAD}")]
        rc, out = self.event("push", {"after": self.MERGE})
        self.assertEqual(rc, 0)
        self.assertEqual(self.status(self.MERGE, ag.AUDIT_CONTEXT)[-1]["state"], "success")
        self.assertNotIn("::warning", out)

    def test_marker_from_untrusted_author_or_old_head_does_not_count(self):
        self.merged()
        self.gh.statuses[HEAD] = [{"context": ag.STATUS_CONTEXT, "state": "success"}]
        self.gh.comments[5] = [comment(f"[chief-orchestrator] MERGE-GATE: PASS head={HEAD}", login="stranger"),
                               comment(f"[chief-orchestrator] MERGE-GATE: PASS head={OLD}")]
        self.event("push", {"after": self.MERGE})
        self.assertEqual(self.status(self.MERGE, ag.AUDIT_CONTEXT)[-1]["state"], "failure")

    def test_latest_status_failure_after_success_is_flagged(self):
        self.merged()
        self.gh.statuses[HEAD] = [{"context": ag.STATUS_CONTEXT, "state": "success"}, {"context": ag.STATUS_CONTEXT, "state": "failure"}]
        self.gh.comments[5] = [comment(f"[chief-orchestrator] MERGE-GATE: PASS head={HEAD}")]
        self.event("push", {"after": self.MERGE})
        self.assertEqual(self.status(self.MERGE, ag.AUDIT_CONTEXT)[-1]["state"], "failure")

    def test_audit_can_be_disabled(self):
        rc, out = self.event("push", {"after": self.MERGE}, AAG_AUDIT_MERGES="false")
        self.assertEqual((rc, self.gh.posts), (0, []))
        self.assertIn("audit disabled", out)

    def test_audit_falls_back_to_github_sha(self):
        rc, _ = self.event("push", {}, GITHUB_SHA=self.MERGE, AAG_MODE="audit")
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.status(self.MERGE, ag.AUDIT_CONTEXT)), 1)


if __name__ == "__main__":
    unittest.main()
