"""Additive unit tests for DAT-synthesized PQC gate enhancements (PLT-123)."""
import datetime, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import miniyaml  # noqa: E402
import pqc_probe as P  # noqa: E402

POLICY = miniyaml.load(os.path.join(os.path.dirname(HERE), "policy.yaml"))


def ep(eid="ep", **kw):
    d = dict(id=eid, host=eid, port=443, sni=eid, exposure="public", **{"class": "api"}, tls="required", role="ingress", terminator="nginx")
    d.update(kw)
    return d


class SynthesisPolicyAndSchemaTests(unittest.TestCase):
    def test_policy_accepted_and_has_evidence_and_exemptions_config(self):
        self.assertEqual(POLICY["status"], "accepted")
        self.assertEqual(POLICY["evidence"]["exemption_warn_days"], 14)
        self.assertTrue(POLICY["evidence"]["retain_expired_exemptions"])
        self.assertEqual(POLICY["evidence"]["kaneo_marker_prefix"], "<!-- pqc-gate:")
        p2 = next(p for p in POLICY["phases"] if p["id"] == "phase2")
        self.assertEqual(p2["exemptions"]["max_ttl_days"], 90)
        self.assertTrue(p2["exemptions"]["require_approved_by"])

    def test_inventory_optional_metadata_and_exemption_validation(self):
        inv = {
            "schema": "crypto-inventory/v1",
            "repo": "COPUR/x",
            "owner": "OPF",
            "stack": "java-spring",
            "tls_termination": "gateway",
            "endpoints": [ep("e1", data_classification="restricted", retention_class="regulated-7y", auth_binding="both", public_origin_env="PUBLIC_BASE_URL")],
            "exemptions": [{"endpoint": "e1", "reason": "partner cutover", "expires": "2027-06-01", "approved_by": "Lead"}],
        }
        self.assertEqual(P.validate_inventory(inv), [])

        bad = dict(inv, endpoints=[ep("e1", data_classification="top-secret", auth_binding="basic")],
                   exemptions=[{"endpoint": "e1", "reason": "bad date", "expires": "not-a-date"}])
        errs = P.validate_inventory(bad)
        self.assertTrue(any("data_classification" in e for e in errs))
        self.assertTrue(any("auth_binding" in e for e in errs))
        self.assertTrue(any("invalid ISO date" in e for e in errs))

    def test_exemption_warnings_and_expiry_across_phases(self):
        r = {"endpoint": ep("gw"), "id": "gw", "verdict": "CLASSICAL", "cdn": {"fronted": False}}
        p1 = datetime.date(2026, 12, 6)
        expired = [{"endpoint": "gw", "reason": "old", "expires": "2026-12-01"}]
        g1 = P.evaluate(POLICY, [r], p1, expired)
        self.assertFalse(g1["blocking"])
        self.assertEqual(g1["expired_exemptions"], ["gw"])
        self.assertIn("EXEMPT_EXPIRED", g1["endpoints"][0]["why"])

        p2 = P.phase2_start(POLICY)
        expiring = [{"endpoint": "gw", "reason": "soon", "expires": (p2 + datetime.timedelta(days=7)).isoformat()}]
        g2 = P.evaluate(POLICY, [r], p2, expiring)
        self.assertFalse(g2["blocking"])
        self.assertEqual(g2["expiring_exemptions"], ["gw"])
        self.assertEqual(g2["endpoints"][0]["status"], "EXEMPT")
        self.assertIn("EXPIRING_SOON", g2["endpoints"][0]["why"])

        g2_exp = P.evaluate(POLICY, [r], p2 + datetime.timedelta(days=8), expiring)
        self.assertTrue(g2_exp["blocking"])
        self.assertEqual(g2_exp["endpoints"][0]["status"], "FAIL")
        self.assertIn("EXEMPT_EXPIRED", g2_exp["endpoints"][0]["why"])

    def test_x509_not_after_normalized_to_iso8601(self):
        with open(os.path.join(HERE, "fixtures", "cf_leaf_x509.txt"), encoding="utf-8") as fh:
            c = P.parse_x509(fh.read())
        self.assertRegex(c["not_after"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


if __name__ == "__main__":
    unittest.main()
