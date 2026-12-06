#!/usr/bin/env python3
"""PQC TLS probe: is a TLS endpoint negotiating a post-quantum hybrid key exchange (ML-KEM) and what certificate does it use?

Stack- and environment-agnostic: stdlib-only Python driving `openssl s_client` (OpenSSL >= 3.5). Run it natively, or via the
container image (see Dockerfile / pqc_probe.sh). Reads a per-repo inventory (.security/crypto-inventory.yaml) and a policy
file (policy.yaml, policy-as-code with phases). Output: JSON + Markdown verdicts. No paid scanners, no external services.

Verdicts: PQC | LEGACY_DRAFT | CLASSICAL | NO_TLS13 | UNREACHABLE | NO_TLS (port speaks plain HTTP / no TLS).
Exit: 0 ok, 1 gate FAIL in a blocking phase (or --enforce), 2 inventory incomplete, 3 probe error."""
import argparse, concurrent.futures, datetime, http.client, ipaddress, json, os, re, shlex, socket, ssl, subprocess, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import miniyaml  # noqa: E402

SCHEMA = "crypto-inventory/v1"
EXPOSURES = ("public", "partner", "internal", "local-dev")
CLASSES = ("login", "payment", "api", "admin", "gateway", "other")
TLS_MODES = ("required", "plain-http-local", "none")
ROLES = ("ingress", "internal", "outbound-dependency")
DATA_CLASSES = ("public", "internal", "confidential", "restricted")
RETENTION_CLASSES = ("ephemeral", "standard", "long-lived-pii", "regulated-7y")
AUTH_BINDINGS = ("none", "dpop", "mtls", "both")
LEGACY = "X25519Kyber768Draft00"
PQ_SIG = re.compile(r"ml[-_]?dsa|slh[-_]?dsa|dilithium|sphincs|falcon|mldsa", re.I)
CDN_IP_RANGES = {  # heuristic, small published ranges only
    "cloudflare": ["104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "162.158.0.0/15", "188.114.96.0/20", "141.101.64.0/18", "108.162.192.0/18"],
    "fastly": ["151.101.0.0/16", "199.232.0.0/16"],
}
CDN_HEADERS = [  # (header, substring or None, provider)
    ("cf-ray", None, "cloudflare"), ("server", "cloudflare", "cloudflare"), ("x-amz-cf-id", None, "cloudfront"),
    ("via", "cloudfront", "cloudfront"), ("x-azure-ref", None, "azure-front-door"), ("x-served-by", "cache-", "fastly"),
    ("x-fastly-request-id", None, "fastly"), ("server", "akamai", "akamai"), ("x-akamai-transformed", None, "akamai"),
    ("x-sucuri-id", None, "sucuri"), ("server", "gws", "google"), ("x-goog-", None, "google"),
]


def is_pq_algorithm(name):
    return bool(name and PQ_SIG.search(name))


# ---------------------------------------------------------------- parsing
def parse_s_client(text):
    r = {"kind": "other", "protocol": None, "group": None, "cipher": None, "sig_type": None, "leaf_pem": None, "error": None}
    m = re.search(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", text, re.S)
    if m:
        r["leaf_pem"] = m.group(0)
    if re.search(r"SSL_CONF_cmd\(-groups.*failed|Unknown group|invalid group|unknown curve", text, re.I):
        r["kind"] = "client_unsupported"
        r["error"] = "client cannot offer this group"
        return r
    m = re.search(r"^Protocol\s*:\s*(\S+)", text, re.M)
    if m:
        r["protocol"] = m.group(1)
    m = re.search(r"Cipher is (\S+)", text)
    if m and m.group(1) != "(NONE)":
        r["cipher"] = m.group(1)
    m = re.search(r"Peer signature type:\s*(\S+)", text)
    if m:
        r["sig_type"] = m.group(1)
    m = re.search(r"Negotiated TLS1\.3 group:\s*(\S+)", text)
    if m and m.group(1) != "<NULL>":
        r["group"] = m.group(1)
    if not r["group"]:
        m = re.search(r"(?:Peer|Server) Temp Key:\s*([^\r\n]+)", text)
        if m:
            t = m.group(1)
            if t.startswith("X25519"):
                r["group"] = "x25519"
            elif t.startswith("X448"):
                r["group"] = "x448"
            elif t.startswith("DH"):
                r["group"] = "ffdhe" + (re.search(r"(\d+) bits", t).group(1) if re.search(r"(\d+) bits", t) else "")
            else:
                c = re.search(r"ECDH,\s*([\w-]+)", t)
                curve = {"prime256v1": "secp256r1", "secp256r1": "secp256r1", "secp384r1": "secp384r1", "secp521r1": "secp521r1"}.get(c.group(1), c.group(1)) if c else None
                r["group"] = curve
    if "CONNECTED(" not in text:
        r["kind"] = "unreachable"
        r["error"] = next((ln.strip() for ln in text.splitlines() if "error" in ln.lower() or "errno" in ln or "timed out" in ln), "unreachable")[:200]
        return r
    if re.search(r"wrong version number|http request|packet length too long|record overflow|first record does not look like a TLS", text, re.I):
        r["kind"] = "no_tls"
        r["error"] = "port does not speak TLS (plain HTTP or other protocol)"
        return r
    if r["cipher"] and r["protocol"] and r["protocol"] != "(NONE)" and (r["group"] or r["protocol"] == "TLSv1.2" or "Verification" in text):
        r["kind"] = "ok"
        return r
    if re.search(r"alert|handshake failure|protocol version|no protocols available|unexpected eof|reset by peer|wrong signature|no shared", text, re.I):
        r["kind"] = "alert"
        r["error"] = next((ln.strip() for ln in text.splitlines() if "alert" in ln or "error" in ln), "handshake rejected")[:200]
        return r
    return r


def _iso_not_after(raw):
    if not raw:
        return None
    norm = " ".join(raw.split())
    for fmt in ("%b %d %H:%M:%S %Y %Z", "%b %d %H:%M:%S %Y"):
        try:
            return datetime.datetime.strptime(norm, fmt).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            pass
    return raw


def parse_x509(text):
    c = {"key_algorithm": None, "key_bits": None, "signature_algorithm": None, "issuer": None, "subject": None, "not_after": None, "pq_signature": False, "san": []}
    m = re.search(r"Subject Public Key Info:\s*\n\s*Public Key Algorithm:\s*(\S+)", text)
    pk = m.group(1) if m else None
    m = re.search(r"Public-Key:\s*\((\d+) bit\)", text)
    bits = int(m.group(1)) if m else None
    curve = re.search(r"NIST CURVE:\s*(\S+)", text) or re.search(r"ASN1 OID:\s*(\S+)", text)
    if pk == "id-ecPublicKey":
        c["key_algorithm"] = "EC-" + (curve.group(1) if curve else str(bits))
    elif pk and pk.startswith("rsa"):
        c["key_algorithm"] = "RSA-%s" % bits
    elif pk:
        c["key_algorithm"] = pk if bits is None or is_pq_algorithm(pk) or pk.lower().startswith("ed") else "%s-%s" % (pk, bits)
    c["key_bits"] = bits
    m = re.search(r"^\s{4}Signature Algorithm:\s*(\S+)", text, re.M) or re.search(r"Signature Algorithm:\s*(\S+)", text)
    c["signature_algorithm"] = m.group(1) if m else None
    for k, rx in (("issuer", r"Issuer:\s*(.+)"), ("subject", r"Subject:\s*(.+)"), ("not_after", r"Not After\s*:\s*(.+)")):
        m = re.search(rx, text)
        c[k] = m.group(1).strip() if m else None
    c["not_after"] = _iso_not_after(c["not_after"])
    c["san"] = re.findall(r"DNS:([^\s,]+)", text)[:10]
    c["pq_signature"] = is_pq_algorithm(c["signature_algorithm"]) or is_pq_algorithm(c["key_algorithm"])
    return c


# ---------------------------------------------------------------- probing
def openssl_version(binary="openssl"):
    try:
        out = subprocess.run([binary, "version"], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return None
    m = re.search(r"OpenSSL\s+(\d+)\.(\d+)\.?(\d*)", out)
    return (int(m.group(1)), int(m.group(2)), out.strip()) if m else None


def make_openssl_runner(binary="openssl", timeout=10):
    def runner(argv, stdin=None):
        argv = [binary if a == "openssl" else a for a in argv]
        try:
            p = subprocess.run(argv, input=stdin if stdin is not None else "", capture_output=True, text=True, timeout=timeout + 5)
            return p.returncode, (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired:
            return 124, "connect: timed out\n"
    return runner


def _sclient(ep, extra, timeout):
    host, port = ep["host"], int(ep["port"])
    sni = ep.get("sni") or host
    argv = ["openssl", "s_client", "-connect", "%s:%d" % (host, port), "-servername", sni, "-showcerts"] + extra
    return argv


def probe_endpoint(ep, runner, policy, head_fn=None, resolve_fn=None):
    timeout = int((policy.get("probe") or {}).get("timeout_seconds", 10))
    accepted = list(policy.get("accepted_groups") or [])
    res = {"id": ep["id"], "endpoint": ep, "target": "%s:%s" % (ep["host"], ep["port"]), "sni": ep.get("sni") or ep["host"]}
    probes = {"default": None, "pqc": {}, "legacy": None, "tls12": None}

    def sc(extra):
        rc, out = runner(_sclient(ep, extra, timeout))
        return parse_s_client(out)

    d = sc(["-tls1_3"])
    probes["default"] = d
    if d["kind"] in ("unreachable", "no_tls"):
        res.update(verdict=classify(probes, policy), pqc_groups_supported=[], preferred_group=None, legacy_draft={"status": "not_probed"}, certificate=None,
                   cdn={"fronted": False, "evidence": []}, probes=_slim(probes), error=d.get("error"))
        return res
    for g in accepted:
        probes["pqc"][g] = sc(["-tls1_3", "-groups", g])
    probes["legacy"] = sc(["-tls1_3", "-groups", LEGACY])
    if d["kind"] != "ok" and not any(p["kind"] == "ok" for p in probes["pqc"].values()):
        probes["tls12"] = sc(["-tls1_2"])
    # certificate from the first successful handshake
    pem = None
    for p in [d] + list(probes["pqc"].values()) + [probes["tls12"] or {}]:
        if p.get("kind") == "ok" and p.get("leaf_pem"):
            pem = p["leaf_pem"]
            break
    cert = None
    if pem:
        rc, out = runner(["openssl", "x509", "-noout", "-text"], stdin=pem)
        cert = parse_x509(out)
    supported = [g for g, p in probes["pqc"].items() if p["kind"] == "ok" and p["group"] == g]
    leg = probes["legacy"]
    if leg["kind"] == "client_unsupported":
        legacy = {"status": "not_probed_client_unsupported", "note": "OpenSSL has no X25519Kyber768Draft00; only a negotiated draft group seen in another client's output is reported"}
    else:
        legacy = {"status": "negotiated" if leg["group"] == LEGACY else "not_negotiated"}
    cdn = {"fronted": False, "evidence": []}
    ip = None
    try:
        ip = (resolve_fn or _resolve)(ep["host"])
    except Exception:
        pass
    headers = {}
    if ep.get("tls") != "none" and (d["kind"] == "ok" or supported):
        try:
            headers = (head_fn or _head)(ep["host"], int(ep["port"]), ep.get("sni") or ep["host"], timeout) or {}
        except Exception:
            headers = {}
    cdn = detect_cdn(headers, ip, (cert or {}).get("issuer") or "")
    res.update(verdict=classify(probes, policy), pqc_groups_supported=supported, preferred_group=d["group"], legacy_draft=legacy, certificate=cert,
               cdn=cdn, tls_protocol=(d["protocol"] if d["kind"] == "ok" else None), cipher=d.get("cipher"), probes=_slim(probes), error=None if d["kind"] == "ok" or supported else d.get("error"))
    return res


def _slim(probes):
    def s(p):
        return None if p is None else {k: p[k] for k in ("kind", "protocol", "group", "error")}
    return {"default": s(probes["default"]), "pqc": {g: s(p) for g, p in probes["pqc"].items()}, "legacy": s(probes["legacy"]), "tls12": s(probes["tls12"])}


def classify(probes, policy):
    d = probes["default"] or {}
    if d.get("kind") == "unreachable":
        return "UNREACHABLE"
    if d.get("kind") == "no_tls":
        return "NO_TLS"
    accepted = set(policy.get("accepted_groups") or [])
    rejected = set(policy.get("rejected_groups") or [LEGACY])
    if d.get("kind") == "ok" and d.get("group") in accepted:
        return "PQC"
    if any(p and p.get("kind") == "ok" and p.get("group") in accepted for p in (probes.get("pqc") or {}).values()):
        return "PQC"
    if d.get("group") in rejected or (probes.get("legacy") or {}).get("group") in rejected:
        return "LEGACY_DRAFT"
    if d.get("kind") == "ok":
        return "CLASSICAL"
    if (probes.get("tls12") or {}).get("kind") == "ok":
        return "NO_TLS13"
    return "UNREACHABLE"  # TLS endpoint answered but no handshake completed (see error)


def _resolve(host):
    return socket.getaddrinfo(host, None, socket.AF_INET)[0][4][0]


def _head(host, port, sni, timeout):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # headers only, no data is trusted or sent
    conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
    conn.sock = ctx.wrap_socket(socket.create_connection((host, port), timeout=timeout), server_hostname=sni)
    conn.request("HEAD", "/", headers={"Host": sni, "User-Agent": "pqc-probe/1"})
    resp = conn.getresponse()
    return {k.lower(): v for k, v in resp.getheaders()}


def detect_cdn(headers, ip, issuer):
    ev, prov = [], None
    h = {k.lower(): str(v).lower() for k, v in (headers or {}).items()}
    for name, sub, provider in CDN_HEADERS:
        for k, v in h.items():
            if (k == name or (name.endswith("-") and k.startswith(name))) and (sub is None or sub in v):
                ev.append("header %s" % k)
                prov = prov or provider
    if ip:
        try:
            a = ipaddress.ip_address(ip)
            for provider, nets in CDN_IP_RANGES.items():
                if any(a in ipaddress.ip_network(n) for n in nets):
                    ev.append("ip %s in %s range" % (ip, provider))
                    prov = prov or provider
        except ValueError:
            pass
    return {"fronted": bool(ev), "provider": prov, "evidence": ev, "note": "heuristic; result describes the edge, not the origin" if ev else ""}


# ---------------------------------------------------------------- inventory + policy
def validate_inventory(inv):
    errs = []
    if not isinstance(inv, dict):
        return ["inventory is not a mapping"]
    if inv.get("schema") != SCHEMA:
        errs.append("schema must be %s" % SCHEMA)
    for k in ("repo", "stack", "tls_termination"):
        if not inv.get(k):
            errs.append("missing top-level field: %s" % k)
    eps = inv.get("endpoints") or []
    if not eps and not (inv.get("no_tls_endpoints") is True and inv.get("no_tls_endpoints_reason")):
        errs.append("endpoints empty: declare no_tls_endpoints: true with no_tls_endpoints_reason")
    seen = set()
    for i, e in enumerate(eps):
        eid = e.get("id") or "#%d" % i
        for k in ("id", "host", "port", "exposure", "class", "tls", "role", "terminator"):
            if e.get(k) in (None, ""):
                errs.append("endpoint %s: missing %s" % (eid, k))
        for k, allowed in (("exposure", EXPOSURES), ("class", CLASSES), ("tls", TLS_MODES), ("role", ROLES),
                           ("data_classification", DATA_CLASSES), ("retention_class", RETENTION_CLASSES), ("auth_binding", AUTH_BINDINGS)):
            if e.get(k) not in (None, "") and e.get(k) not in allowed:
                errs.append("endpoint %s: %s must be one of %s" % (eid, k, "/".join(allowed)))
        if e.get("id") in seen:
            errs.append("endpoint %s: duplicate id" % eid)
        seen.add(e.get("id"))
    for i, exm in enumerate(inv.get("exemptions") or []):
        if not isinstance(exm, dict):
            errs.append("exemption #%d: must be mapping" % i)
            continue
        for k in ("endpoint", "reason", "expires"):
            if not exm.get(k):
                errs.append("exemption #%d: missing %s" % (i, k))
        if exm.get("expires"):
            try:
                _date(exm["expires"])
            except ValueError:
                errs.append("exemption #%d: invalid ISO date expires=%r" % (i, exm.get("expires")))
    return errs


def _date(v):
    return v if isinstance(v, datetime.date) else datetime.date.fromisoformat(str(v))


def current_phase(policy, today):
    cur = None
    for ph in policy["phases"]:
        if _date(ph["from"]) <= today:
            cur = ph
    return cur or policy["phases"][0]


def phase2_start(policy):
    return _date(next(p for p in policy["phases"] if p.get("blocking"))["from"])


def evaluate(policy, results, today, exemptions=None):
    ph = current_phase(policy, today)
    scope = ph.get("scope") or {}
    warn_days = int((policy.get("evidence") or {}).get("exemption_warn_days", 14))
    ex = {e["endpoint"]: e for e in (exemptions or []) if e.get("endpoint")}
    out, blocking, expired_ids, expiring_ids = [], False, [], []
    for r in results:
        e = r["endpoint"]
        v = r["verdict"]
        status, why = "REPORT", ""
        in_scope = e.get("exposure") in (scope.get("exposure") or []) and (not scope.get("role") or e.get("role") in scope["role"])
        exm = ex.get(e["id"])
        exm_days = (_date(exm["expires"]) - today).days if exm and exm.get("expires") else None
        if exm_days is not None and exm_days < 0:
            expired_ids.append(e["id"])
        elif exm_days is not None and 0 <= exm_days <= warn_days:
            expiring_ids.append(e["id"])
        if e.get("tls") == "plain-http-local" and e.get("exposure") in ("local-dev", "internal"):
            status, why = "NOTE", "plain HTTP, internal-only local dev: noted, not blocked"
        elif v == "PQC":
            status = "PASS_EDGE_ONLY" if (r.get("cdn") or {}).get("fronted") else "PASS"
            why = "hybrid ML-KEM negotiated" + (" (CDN edge; origin unverified)" if status == "PASS_EDGE_ONLY" else "")
        elif ph.get("blocking") and in_scope:
            if exm and exm_days is not None and exm_days >= 0:
                status, why = "EXEMPT", "exempt until %s: %s" % (exm["expires"], exm.get("reason", ""))
                if exm_days <= warn_days:
                    why += " (EXPIRING_SOON in %dd)" % exm_days
            else:
                status = "FAIL"
                prefix = "EXEMPT_EXPIRED (%s): " % exm["expires"] if (exm and exm_days is not None and exm_days < 0) else ""
                why = prefix + ("TLS required on ingress (got %s)" % v if v == "NO_TLS" else "needs hybrid ML-KEM group (got %s)" % v)
                blocking = True
        elif exm_days is not None and exm_days < 0:
            why = "EXEMPT_EXPIRED (%s): non-blocking in %s" % (exm["expires"], ph["id"])
        out.append({"id": e["id"], "status": status, "why": why, "verdict": v})
    return {"phase": {"id": ph["id"], "name": ph["name"], "blocking": bool(ph.get("blocking")), "from": str(ph["from"])},
            "blocking": blocking, "expired_exemptions": expired_ids, "expiring_exemptions": expiring_ids, "endpoints": out}


# ---------------------------------------------------------------- report
def build_report(name, results, policy, today, inv_errors, exemptions=None, tool=None):
    gate = evaluate(policy, results, today, exemptions)
    counts = {}
    for r in results:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    return {"schema": "pqc-probe-report/v1", "name": name, "date": str(today), "policy_id": policy.get("policy_id"), "policy_status": policy.get("status"),
            "tool": tool or {}, "gate": gate, "inventory_errors": inv_errors, "counts": counts,
            "results": [{k: v for k, v in r.items() if k != "endpoint"} | {"exposure": r["endpoint"].get("exposure"), "class": r["endpoint"].get("class"), "tls": r["endpoint"].get("tls"), "terminator": r["endpoint"].get("terminator")} for r in results]}


def render_markdown(rep):
    g = rep["gate"]
    st = {e["id"]: e for e in g["endpoints"]}
    lines = ["# PQC TLS probe: %s" % rep["name"], "",
             "Date %s. Policy `%s` (%s). Phase **%s** (%s, %s)." % (rep["date"], rep.get("policy_id"), rep.get("policy_status"), g["phase"]["id"], g["phase"]["name"], "BLOCKING" if g["phase"]["blocking"] else "report-only"),
             "Verdict counts: " + ", ".join("%s=%d" % kv for kv in sorted(rep["counts"].items())), ""]
    if rep["inventory_errors"]:
        lines += ["**Inventory incomplete:**"] + ["- " + e for e in rep["inventory_errors"]] + [""]
    lines += ["| endpoint | target | exposure | verdict | preferred group | PQC groups | certificate | CDN | gate |", "|---|---|---|---|---|---|---|---|---|"]
    for r in rep["results"]:
        c = r.get("certificate") or {}
        cert = "%s / %s" % (c.get("key_algorithm"), c.get("signature_algorithm")) if c else "-"
        cdn = (r.get("cdn") or {}).get("provider") or ("yes" if (r.get("cdn") or {}).get("fronted") else "-")
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (r["id"], r["target"], r.get("exposure"), r["verdict"], r.get("preferred_group") or "-",
                     ",".join(r.get("pqc_groups_supported") or []) or "-", cert, cdn, st[r["id"]]["status"]))
    lines += ["", "Notes:", "- A PQC key exchange does not make the certificate quantum-safe: the certificate is classical (RSA/ECDSA) unless the algorithm shows ML-DSA/SLH-DSA.",
              "- Behind a CDN the verdict describes the CDN edge, not the origin (`PASS_EDGE_ONLY`).",
              "- A classical preferred group does not prove PQC is unsupported: every accepted hybrid group is probed explicitly.",
              "- X25519Kyber768Draft00 cannot be offered by OpenSSL; LEGACY_DRAFT is only reported when a draft group is actually seen.", ""]
    why = [(i, e) for i, e in st.items() if e["status"] in ("FAIL", "NOTE", "EXEMPT") or e.get("why")]
    if why:
        lines += ["Gate details:"] + ["- `%s` %s: %s" % (i, e["status"], e["why"]) for i, e in why] + [""]
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI
def load_endpoints(args, inv):
    eps = []
    for h in args.host or []:
        host, _, port = h.partition(":")
        eps.append({"id": h, "host": host, "port": int(port or 443), "sni": host, "exposure": "public", "class": "other", "tls": "required", "role": "ingress", "terminator": "unknown"})
    for e in (inv or {}).get("endpoints") or []:
        e = dict(e)
        if args.rewrite_localhost and e.get("host") in ("127.0.0.1", "localhost"):
            e["host"] = args.rewrite_localhost
        if e.get("role") == "outbound-dependency" and not args.include_outbound:
            continue
        eps.append(e)
    return eps


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--inventory", help="crypto inventory YAML (default .security/crypto-inventory.yaml or endpoints.yaml)")
    ap.add_argument("--policy", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "policy.yaml"))
    ap.add_argument("--host", action="append", help="ad-hoc host[:port] (repeatable)")
    ap.add_argument("--out-dir", default="pqc-out")
    ap.add_argument("--openssl", default="openssl")
    ap.add_argument("--today", help="override date YYYY-MM-DD (testing the phase switch)")
    ap.add_argument("--enforce", action="store_true", help="exit 1 on FAIL even in a report-only phase")
    ap.add_argument("--check-inventory", action="store_true", help="only validate the inventory")
    ap.add_argument("--include-outbound", action="store_true", help="also probe outbound-dependency entries (informational)")
    ap.add_argument("--rewrite-localhost", help="probe 127.0.0.1/localhost entries at this host (e.g. host.docker.internal)")
    ap.add_argument("--only", help="comma-separated endpoint ids")
    a = ap.parse_args(argv)
    policy = miniyaml.load(a.policy)
    inv_path = a.inventory or (None if a.host else next((p for p in (".security/crypto-inventory.yaml", os.path.join(os.path.dirname(os.path.abspath(__file__)), "endpoints.yaml")) if os.path.exists(p)), None))
    inv = miniyaml.load(inv_path) if inv_path else None
    inv_errors = validate_inventory(inv) if inv_path else []
    if not inv_path and not a.host:
        inv_errors = ["no inventory found (.security/crypto-inventory.yaml)"]
    os.makedirs(a.out_dir, exist_ok=True)
    today = datetime.date.fromisoformat(a.today) if a.today else datetime.date.today()
    if a.check_inventory:
        print("\n".join(inv_errors) or "inventory complete")
        return 2 if inv_errors else 0
    ver = openssl_version(a.openssl)
    need_str = str((policy.get("probe") or {}).get("min_openssl", "3.5"))
    need_parts = tuple(int(x) for x in need_str.split(".")[:2])
    if not ver or (ver[0], ver[1]) < need_parts:
        print("ERROR: OpenSSL >= %s required (found %s). Use the container image (pqc_probe.sh)." % (need_str, ver and ver[2]), file=sys.stderr)
        return 3
    eps = load_endpoints(a, inv)
    if a.only:
        keep = set(a.only.split(","))
        eps = [e for e in eps if e["id"] in keep]
    runner = make_openssl_runner(a.openssl, int((policy.get("probe") or {}).get("timeout_seconds", 10)))
    par = int((policy.get("probe") or {}).get("parallelism", 3))
    with concurrent.futures.ThreadPoolExecutor(par) as ex:
        results = list(ex.map(lambda e: probe_endpoint(e, runner, policy), eps))
    rep = build_report((inv or {}).get("repo", "adhoc"), results, policy, today, inv_errors, (inv or {}).get("exemptions"), {"openssl": ver[2], "python": sys.version.split()[0]})
    rep["generated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    with open(os.path.join(a.out_dir, "pqc-report.json"), "w", encoding="utf-8") as fh:
        json.dump(rep, fh, indent=2, default=str)
    md = render_markdown(rep)
    with open(os.path.join(a.out_dir, "pqc-report.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    print(md)
    if inv_errors:
        return 2
    if rep["gate"]["blocking"] and (rep["gate"]["phase"]["blocking"] or a.enforce):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
