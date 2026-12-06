"""Unit tests for pqc_probe using recorded openssl s_client fixtures (no network)."""
import datetime, json, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import miniyaml  # noqa: E402
import pqc_probe as P  # noqa: E402


def fx(name):
    with open(os.path.join(HERE, "fixtures", name + ".txt"), encoding="utf-8") as fh:
        return fh.read()


POLICY = miniyaml.load(os.path.join(os.path.dirname(HERE), "policy.yaml"))


def make_runner(table):
    """table: {(host, mode): fixture}; mode = group name | 'default' | 'tls12' | 'x509'."""
    def runner(argv, stdin=None):
        if "x509" in argv:
            return 0, fx("cf_leaf_x509")
        host = argv[argv.index("-connect") + 1].rsplit(":", 1)[0]
        if "-tls1_2" in argv:
            mode = "tls12"
        elif "-groups" in argv:
            mode = argv[argv.index("-groups") + 1]
        else:
            mode = "default"
        return 0, fx(table[(host, mode)])
    return runner


CF = {("cf", "default"): "cf_default", ("cf", "X25519MLKEM768"): "cf_mlkem768",
      ("cf", "SecP256r1MLKEM768"): "cf_secp256_mlkem", ("cf", "SecP384r1MLKEM1024"): "cf_secp384_mlkem",
      ("cf", "X25519Kyber768Draft00"): "cf_legacy"}
GH = {("gh", "default"): "gh_default", ("gh", "X25519MLKEM768"): "gh_mlkem768",
      ("gh", "SecP256r1MLKEM768"): "gh_mlkem768", ("gh", "SecP384r1MLKEM1024"): "gh_mlkem768",
      ("gh", "X25519Kyber768Draft00"): "cf_legacy"}
T12 = {("t12", "default"): "tls12_only_probe", ("t12", "X25519MLKEM768"): "tls12_only_probe",
       ("t12", "SecP256r1MLKEM768"): "tls12_only_probe", ("t12", "SecP384r1MLKEM1024"): "tls12_only_probe",
       ("t12", "X25519Kyber768Draft00"): "cf_legacy", ("t12", "tls12"): "tls12_ok"}
PLAIN = {("plain", "default"): "plain_http"}
DOWN = {("down", "default"): "refused"}
NODNS = {("nodns", "default"): "dns_fail"}


def ep(host, **kw):
    d = dict(id=host, host=host, port=443, sni=host, exposure="public", **{"class": "api"}, tls="required", role="ingress", terminator="cdn")
    d.update(kw)
    return d


def run(host, table):
    return P.probe_endpoint(ep(host), make_runner(table), POLICY, head_fn=lambda *_: {}, resolve_fn=lambda h: None)


class ParseTests(unittest.TestCase):
    def test_pqc_group_parsed(self):
        r = P.parse_s_client(fx("cf_mlkem768"))
        self.assertEqual((r["kind"], r["group"], r["protocol"]), ("ok", "X25519MLKEM768", "TLSv1.3"))
        self.assertTrue(r["leaf_pem"].startswith("-----BEGIN CERTIFICATE-----"))

    def test_classical_group_from_peer_temp_key(self):
        r = P.parse_s_client(fx("gh_default"))
        self.assertEqual((r["kind"], r["group"]), ("ok", "x25519"))

    def test_alert_means_rejected_group(self):
        r = P.parse_s_client(fx("cf_secp256_mlkem"))
        self.assertEqual((r["kind"], r["group"]), ("alert", None))

    def test_plain_http_is_no_tls(self):
        self.assertEqual(P.parse_s_client(fx("plain_http"))["kind"], "no_tls")

    def test_refused_and_dns_are_unreachable(self):
        self.assertEqual(P.parse_s_client(fx("refused"))["kind"], "unreachable")
        self.assertEqual(P.parse_s_client(fx("dns_fail"))["kind"], "unreachable")

    def test_unknown_group_is_client_unsupported(self):
        self.assertEqual(P.parse_s_client(fx("cf_legacy"))["kind"], "client_unsupported")

    def test_tls12_parse(self):
        r = P.parse_s_client(fx("tls12_ok"))
        self.assertEqual((r["kind"], r["protocol"]), ("ok", "TLSv1.2"))

    def test_x509_fields(self):
        c = P.parse_x509(fx("cf_leaf_x509"))
        self.assertEqual(c["key_algorithm"], "EC-P-256")
        self.assertEqual(c["key_bits"], 256)
        self.assertEqual(c["signature_algorithm"], "ecdsa-with-SHA256")
        self.assertFalse(c["pq_signature"])

    def test_pq_signature_detected(self):
        self.assertTrue(P.is_pq_algorithm("ML-DSA-65"))
        self.assertTrue(P.is_pq_algorithm("id-ml-dsa-44"))
        self.assertFalse(P.is_pq_algorithm("rsaEncryption"))


class VerdictTests(unittest.TestCase):
    def test_pqc(self):
        r = run("cf", CF)
        self.assertEqual(r["verdict"], "PQC")
        self.assertEqual(r["preferred_group"], "X25519MLKEM768")
        self.assertEqual(r["pqc_groups_supported"], ["X25519MLKEM768"])
        self.assertEqual(r["legacy_draft"]["status"], "not_probed_client_unsupported")
        self.assertEqual(r["certificate"]["key_algorithm"], "EC-P-256")

    def test_classical_does_not_claim_no_pqc_from_default_alone(self):
        r = run("gh", GH)
        self.assertEqual(r["verdict"], "CLASSICAL")
        self.assertEqual(r["preferred_group"], "x25519")
        self.assertEqual(r["pqc_groups_supported"], [])

    def test_pqc_found_even_when_default_is_classical(self):
        t = dict(CF)
        t[("cf", "default")] = "gh_default"  # server prefers classical but accepts PQC when forced
        r = run("cf", t)
        self.assertEqual(r["verdict"], "PQC")
        self.assertEqual(r["preferred_group"], "x25519")

    def test_no_tls13(self):
        r = run("t12", T12)
        self.assertEqual(r["verdict"], "NO_TLS13")

    def test_plain_http_short_circuits(self):
        calls = []
        base = make_runner(PLAIN)
        def counting(argv, stdin=None):
            calls.append(argv)
            return base(argv, stdin)
        r = P.probe_endpoint(ep("plain", port=18085, tls="plain-http-local", exposure="local-dev"), counting, POLICY,
                             head_fn=lambda *_: {}, resolve_fn=lambda h: None)
        self.assertEqual(r["verdict"], "NO_TLS")
        self.assertEqual(len(calls), 1)

    def test_unreachable(self):
        self.assertEqual(run("down", DOWN)["verdict"], "UNREACHABLE")
        self.assertEqual(run("nodns", NODNS)["verdict"], "UNREACHABLE")

    def test_legacy_draft_only_via_explicit_evidence(self):
        self.assertEqual(P.classify({"default": {"kind": "ok", "group": "X25519Kyber768Draft00", "protocol": "TLSv1.3"},
                                     "pqc": {}, "tls12": None}, POLICY), "LEGACY_DRAFT")


class CdnTests(unittest.TestCase):
    def test_header_detection(self):
        r = P.detect_cdn({"server": "cloudflare", "cf-ray": "abc"}, None, "")
        self.assertTrue(r["fronted"])
        self.assertEqual(r["provider"], "cloudflare")

    def test_ip_detection(self):
        r = P.detect_cdn({}, "104.16.132.229", "")
        self.assertTrue(r["fronted"])

    def test_not_fronted(self):
        self.assertFalse(P.detect_cdn({"server": "nginx"}, "10.0.0.5", "")["fronted"])


class InventoryTests(unittest.TestCase):
    base = {"schema": "crypto-inventory/v1", "repo": "COPUR/x", "stack": "java-spring", "tls_termination": "gateway",
            "endpoints": [ep("a.example.test")]}

    def test_valid(self):
        self.assertEqual(P.validate_inventory(self.base), [])

    def test_missing_fields_reported(self):
        bad = json.loads(json.dumps(self.base))
        del bad["endpoints"][0]["exposure"]
        bad["endpoints"][0]["tls"] = "maybe"
        errs = P.validate_inventory(bad)
        self.assertTrue(any("exposure" in e for e in errs))
        self.assertTrue(any("tls" in e for e in errs))

    def test_empty_endpoints_need_explicit_declaration(self):
        inv = dict(self.base, endpoints=[])
        self.assertTrue(P.validate_inventory(inv))
        inv["no_tls_endpoints"] = True
        inv["no_tls_endpoints_reason"] = "library only"
        self.assertEqual(P.validate_inventory(inv), [])

    def test_duplicate_ids(self):
        inv = dict(self.base, endpoints=[ep("a"), ep("a")])
        self.assertTrue(any("duplicate" in e for e in P.validate_inventory(inv)))


class GateTests(unittest.TestCase):
    P1 = datetime.date(2026, 12, 6)

    def res(self, verdict, **kw):
        e = ep("h", **kw)
        return {"endpoint": e, "id": e["id"], "verdict": verdict, "cdn": {"fronted": False}}

    def test_phase1_is_report_only(self):
        g = P.evaluate(POLICY, [self.res("CLASSICAL")], self.P1)
        self.assertFalse(g["blocking"])
        self.assertEqual(g["endpoints"][0]["status"], "REPORT")
        self.assertEqual(g["phase"]["id"], "phase1")

    def test_phase2_blocks_public_classical(self):
        d = P.phase2_start(POLICY)
        g = P.evaluate(POLICY, [self.res("CLASSICAL")], d)
        self.assertTrue(g["blocking"])
        self.assertEqual(g["endpoints"][0]["status"], "FAIL")

    def test_phase2_passes_pqc_and_ignores_internal(self):
        d = P.phase2_start(POLICY)
        g = P.evaluate(POLICY, [self.res("PQC"), self.res("CLASSICAL", exposure="internal", id="i")], d)
        self.assertFalse(g["blocking"])
        self.assertEqual([x["status"] for x in g["endpoints"]], ["PASS", "REPORT"])

    def test_local_dev_plain_http_is_noted_never_blocked(self):
        d = P.phase2_start(POLICY)
        g = P.evaluate(POLICY, [self.res("NO_TLS", exposure="local-dev", tls="plain-http-local")], d)
        self.assertFalse(g["blocking"])
        self.assertEqual(g["endpoints"][0]["status"], "NOTE")

    def test_public_plain_http_fails_tls_required_in_phase2(self):
        d = P.phase2_start(POLICY)
        g = P.evaluate(POLICY, [self.res("NO_TLS", tls="required")], d)
        self.assertTrue(g["blocking"])

    def test_exemption_with_expiry(self):
        d = P.phase2_start(POLICY)
        r = self.res("CLASSICAL")
        ex = [{"endpoint": "h", "reason": "vendor", "expires": (d + datetime.timedelta(days=5)).isoformat()}]
        self.assertFalse(P.evaluate(POLICY, [r], d, ex)["blocking"])
        self.assertTrue(P.evaluate(POLICY, [r], d + datetime.timedelta(days=6), ex)["blocking"])

    def test_cdn_pass_is_edge_only(self):
        d = P.phase2_start(POLICY)
        r = self.res("PQC")
        r["cdn"] = {"fronted": True, "provider": "cloudflare"}
        self.assertEqual(P.evaluate(POLICY, [r], d)["endpoints"][0]["status"], "PASS_EDGE_ONLY")


class MarkdownTests(unittest.TestCase):
    def test_table_has_verdict_and_cert(self):
        rep = P.build_report("t", [run("cf", CF)], POLICY, datetime.date(2026, 12, 6), [])
        md = P.render_markdown(rep)
        self.assertIn("| cf |", md)
        self.assertIn("PQC", md)
        self.assertIn("EC-P-256", md)
        self.assertIn("certificate is classical", md.lower())


class MiniYamlTests(unittest.TestCase):
    def test_policy_and_inventory_load(self):
        self.assertEqual(POLICY["version"], 1)
        inv = miniyaml.load(os.path.join(os.path.dirname(HERE), "endpoints.yaml"))
        self.assertEqual(P.validate_inventory(inv), [])

    def test_mini_matches_pyyaml_when_present(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        for f in ("policy.yaml", "endpoints.yaml"):
            txt = open(os.path.join(os.path.dirname(HERE), f), encoding="utf-8").read()
            self.assertEqual(miniyaml.loads_mini(txt), yaml.safe_load(txt))


if __name__ == "__main__":
    unittest.main()
