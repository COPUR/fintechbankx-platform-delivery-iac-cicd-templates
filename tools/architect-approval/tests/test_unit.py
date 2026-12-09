"""Unit tests: verdict parsing, the policy evaluation, sensitivity and the single config loader."""
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import approval_gate as ag  # noqa: E402
from tests.helpers import HEAD, OLD, line, base_env  # noqa: E402


def cfg(**over):
    c = ag.load_config(base_env())
    c.update(over)
    return c


def item(body, kind="comment", commit=None, author="COPUR", assoc="OWNER", at="2026-12-09T10:00:00Z"):
    return {"author": author, "association": assoc, "body": body, "kind": kind, "commit": commit, "at": at}


BASE = [item(line("cicd-devsecops")), item(line("business-architect")), item(line("data-architect"))]


class ParseVerdict(unittest.TestCase):
    def test_strict_line_parses_every_role(self):
        for token, role in ag.ROLE_TOKENS.items():
            self.assertEqual(ag.parse_verdict(line(token)), (role, "APPROVE", HEAD))

    def test_line_may_sit_inside_a_longer_body(self):
        self.assertEqual(ag.parse_verdict("Checked tests.\n" + line("data-architect", "REJECT") + "\nnotes"), ("data", "REJECT", HEAD))

    def test_request_changes_parses(self):
        self.assertEqual(ag.parse_verdict(line("cicd-devsecops", "REQUEST_CHANGES"))[1], "REQUEST_CHANGES")

    def test_rejects_loose_or_old_formats(self):
        for body in ["APPROVE (technology-architect, head cb79b333)", "[technology-architect] VERDICT: APPROVE",
                     "[technology-architect] Verdict: APPROVE head=" + HEAD, f"[technology-architect] VERDICT: APPROVE head={HEAD[:12]}",
                     f"**[technology-architect] VERDICT: APPROVE head={HEAD}**", "", None]:
            self.assertIsNone(ag.parse_verdict(body), body)

    def test_unknown_role_or_verdict_is_rejected(self):
        self.assertIsNone(ag.parse_verdict(line("chief-architect")))
        self.assertIsNone(ag.parse_verdict(line("data-architect", "LGTM")))

    def test_two_verdict_lines_in_one_body_are_ambiguous(self):
        self.assertIsNone(ag.parse_verdict(line("data-architect") + "\n" + line("business-architect")))


class Evaluate(unittest.TestCase):
    def test_policy_met_with_devsecops_and_two_bdat(self):
        r = ag.evaluate(BASE, HEAD, ["src/app.py"], cfg())
        self.assertTrue(r["ok"])
        self.assertEqual(r["approved_roles"], ["business", "cicd-devsecops", "data"])
        self.assertEqual(r["reasons"], [])

    def test_missing_devsecops_fails(self):
        r = ag.evaluate(BASE[1:], HEAD, [], cfg())
        self.assertFalse(r["ok"])
        self.assertIn("missing cicd-devsecops", r["reasons"])

    def test_one_bdat_is_not_enough(self):
        r = ag.evaluate(BASE[:2], HEAD, [], cfg())
        self.assertFalse(r["ok"])
        self.assertIn("BDAT 1/2", r["reasons"])

    def test_verdict_on_an_older_commit_never_counts(self):
        stale = [item(line("cicd-devsecops", sha=OLD)), BASE[1], BASE[2]]
        r = ag.evaluate(stale, HEAD, [], cfg())
        self.assertFalse(r["ok"])
        self.assertEqual(r["ignored"], [{"role": "cicd-devsecops", "reason": "names an older or other commit"}])

    def test_review_must_be_submitted_on_the_head(self):
        r = ag.evaluate([item(line("cicd-devsecops"), kind="review", commit=OLD), BASE[1], BASE[2]], HEAD, [], cfg())
        self.assertFalse(r["ok"])
        self.assertEqual(r["ignored"][0]["reason"], "review submitted on another commit")
        ok = ag.evaluate([item(line("cicd-devsecops"), kind="review", commit=HEAD), BASE[1], BASE[2]], HEAD, [], cfg())
        self.assertTrue(ok["ok"])

    def test_untrusted_author_or_association_is_ignored(self):
        for kw in ({"author": "stranger"}, {"assoc": "NONE"}, {"assoc": "CONTRIBUTOR"}):
            r = ag.evaluate([item(line("cicd-devsecops"), **kw), BASE[1], BASE[2]], HEAD, [], cfg())
            self.assertFalse(r["ok"], kw)
            self.assertEqual(r["ignored"][0]["reason"], "untrusted author")

    def test_latest_verdict_per_role_wins(self):
        later_reject = BASE + [item(line("data-architect", "REJECT"), at="2026-12-09T11:00:00Z")]
        r = ag.evaluate(later_reject, HEAD, [], cfg())
        self.assertFalse(r["ok"])
        self.assertEqual(r["blocking_roles"], ["data"])
        self.assertIn("changes requested by data", r["reasons"])
        re_approved = later_reject + [item(line("data-architect"), at="2026-12-09T12:00:00Z")]
        self.assertTrue(ag.evaluate(re_approved, HEAD, [], cfg())["ok"])

    def test_change_request_blocks_even_when_quorum_is_met(self):
        extra = BASE + [item(line("application-architect", "REQUEST_CHANGES"))]
        self.assertFalse(ag.evaluate(extra, HEAD, [], cfg())["ok"])

    def test_sensitive_change_needs_security_or_technology(self):
        files = ["src/orchestrator/auth.py", "README.md"]
        r = ag.evaluate(BASE, HEAD, files, cfg())
        self.assertFalse(r["ok"])
        self.assertEqual(r["sensitive_files"], ["src/orchestrator/auth.py"])
        self.assertIn("sensitive change needs security or technology", r["reasons"])
        for token in ("security-architect", "technology-architect"):
            self.assertTrue(ag.evaluate(BASE + [item(line(token))], HEAD, files, cfg())["ok"], token)

    def test_non_verdict_comments_are_skipped(self):
        r = ag.evaluate(BASE + [item("looks good to me")], HEAD, [], cfg())
        self.assertTrue(r["ok"])
        self.assertEqual(r["ignored"], [])

    def test_describe_is_short_and_states_the_outcome(self):
        ok = ag.evaluate(BASE, HEAD, [], cfg())
        self.assertEqual(ag.describe(ok), "approved: business,cicd-devsecops,data")
        bad = ag.evaluate([], HEAD, ["x/" * 200 + "auth.py"], cfg())
        self.assertTrue(ag.describe(bad).startswith("waiting: missing cicd-devsecops; BDAT 0/2"))
        self.assertLessEqual(len(ag.describe(bad)), 139)


class Sensitivity(unittest.TestCase):
    def test_default_patterns_cover_auth_token_rbac_secrets_ci_and_gates(self):
        hits = ["src/auth/Login.java", "lib/tokens.py", "rbac.yaml", "k8s/secret.yaml", ".github/workflows/ci.yml",
                "CODEOWNERS", "docs/CODEOWNERS", "src/orchestrator/mergegates.py", "policy/den.yaml", "infra/iam/main.tf",
                "Fapi2AuthenticationFilter.java", "config/.env.example", "keycloak/realm.json", "mtls/peer.yaml"]
        self.assertEqual(ag.sensitive_files(hits, ag.DEFAULT_SENSITIVE), hits)

    def test_plain_code_and_docs_are_not_sensitive(self):
        miss = ["src/app/Main.java", "README.md", "docs/guide.md", "src/miami/route.py", "tests/test_math.py"]
        self.assertEqual(ag.sensitive_files(miss, ag.DEFAULT_SENSITIVE), [])


class LoadConfig(unittest.TestCase):
    def test_defaults_match_the_den_policy(self):
        c = ag.load_config(base_env())
        self.assertEqual(c["required_roles"], ["cicd-devsecops"])
        self.assertEqual(c["bdat_roles"], ["business", "data", "application", "technology"])
        self.assertEqual(c["min_bdat"], 2)
        self.assertEqual(c["sensitive_roles"], ["security", "technology"])
        self.assertEqual(c["trusted_authors"], ["COPUR"])
        self.assertEqual(c["mode"], "auto")
        self.assertTrue(c["audit_merges"])
        self.assertFalse(c["dry_run"])
        self.assertEqual(c["run_url"], "https://github.com/COPUR/demo/actions/runs/42")

    def test_overrides_are_parsed(self):
        c = ag.load_config(base_env(AAG_MIN_BDAT="3", AAG_TRUSTED_AUTHORS="COPUR, other", AAG_AUDIT_MERGES="false",
                                    AAG_EXTRA_SENSITIVE_PATTERNS="^payments/\n\n", AAG_MODE="audit", AAG_REQUIRED_ROLES="cicd-devsecops,security"))
        self.assertEqual((c["min_bdat"], c["trusted_authors"], c["audit_merges"], c["mode"]), (3, ["COPUR", "other"], False, "audit"))
        self.assertEqual(c["sensitive_patterns"][-1], "^payments/")
        self.assertEqual(c["required_roles"], ["cicd-devsecops", "security"])

    def test_no_run_url_without_run_id(self):
        env = base_env()
        del env["GITHUB_RUN_ID"]
        self.assertEqual(ag.load_config(env)["run_url"], "")

    def test_validation_rejects_bad_values(self):
        bad = [{"AAG_MIN_BDAT": "two"}, {"AAG_MIN_BDAT": "5"}, {"AAG_MIN_BDAT": "-1"}, {"AAG_MODE": "merge"},
               {"AAG_BDAT_ROLES": "business,chief"}, {"AAG_TRUSTED_AUTHORS": " , "}, {"GITHUB_REPOSITORY": "nope"},
               {"AAG_EXTRA_SENSITIVE_PATTERNS": "("}, {"GITHUB_TOKEN": ""}]
        for over in bad:
            with self.assertRaises(ag.ConfigError, msg=over):
                ag.load_config(base_env(**over))

    def test_dry_run_needs_no_token(self):
        self.assertTrue(ag.load_config(base_env(GITHUB_TOKEN="", AAG_DRY_RUN="true"))["dry_run"])


class PrNumber(unittest.TestCase):
    def test_pull_request_review_and_comment_events(self):
        self.assertEqual(ag._pr_number("pull_request", {"pull_request": {"number": 7}}), 7)
        self.assertEqual(ag._pr_number("pull_request_review", {"pull_request": {"number": 8}}), 8)
        self.assertEqual(ag._pr_number("issue_comment", {"issue": {"number": 9, "pull_request": {}}}), 9)

    def test_plain_issue_comment_and_other_events_have_no_pr(self):
        self.assertIsNone(ag._pr_number("issue_comment", {"issue": {"number": 9}}))
        self.assertIsNone(ag._pr_number("workflow_dispatch", {}))


class MainConfigError(unittest.TestCase):
    def test_bad_config_exits_2_without_printing_the_token(self):
        out = io.StringIO()
        rc = ag.main(base_env(AAG_MODE="x"), out=out)
        self.assertEqual(rc, 2)
        self.assertIn("config: AAG_MODE", out.getvalue())
        self.assertNotIn("ghs_test_token_never_printed", out.getvalue())


if __name__ == "__main__":
    unittest.main()
