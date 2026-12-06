# PQC TLS gate policy

Status: **accepted** (Engineering Lead acceptance 2026-12-06 following DAT synthesis `orders/answers/pqc-gate-synthesis.md`; ADRs 015–020 accepted). Machine-readable source of truth: `policy.yaml` (version 1). ADRs: ADR-015 to ADR-020 in the architecture decisions repository (accepted).

## What the gate checks
For each endpoint in a repo's `.security/crypto-inventory.yaml` the probe (OpenSSL >= 3.5, pinned container) records:
- the default TLS 1.3 group the server selects, and an explicit probe of each accepted hybrid group (`X25519MLKEM768`, `SecP256r1MLKEM768`, `SecP384r1MLKEM1024`);
- the legacy draft `X25519Kyber768Draft00` (not accepted; OpenSSL cannot offer it, so it is reported only when seen);
- the leaf certificate: public-key algorithm and size, signature algorithm, issuer, expiry;
- CDN fronting from response headers and a small IP-range table (heuristic).

Verdict per endpoint: `PQC`, `LEGACY_DRAFT`, `CLASSICAL`, `NO_TLS13` (TLS 1.2 only), `UNREACHABLE`, plus `NO_TLS` (the port speaks plain HTTP; an extension to the five requested verdicts so local plain-HTTP is not mislabelled unreachable).

## Phases (dates in `policy.yaml`)
| Phase | From | Mode | Scope | Required checks |
|---|---|---|---|---|
| 1 report-only | 2026-12-06 | non-blocking | all inventoried endpoints | probe runs; inventory complete |
| 2 block ingress | **2027-03-31** | **blocking** | exposure public or partner, role ingress | hybrid ML-KEM group negotiated; TLS required on ingress |
| 3 certificates and internal | 2027-09-30 | non-blocking | internal endpoints; ML-DSA readiness | tracking only |

Rules:
- Local-dev plain HTTP (`tls: plain-http-local`, exposure `local-dev` or `internal`) is **noted, never blocked**. A public or partner ingress on plain HTTP fails "TLS required" in phase 2.
- CDN-fronted passes are `PASS_EDGE_ONLY`: the result describes the edge, not the origin.
- Exemptions live in the inventory (`exemptions[]`), need `reason`, `expires`, and `approved_by` (max TTL 90 days; warned 14 days ahead), are retained for audit rather than deleted on expiry, and surface `EXEMPT_EXPIRED` / `EXEMPT_EXPIRING_SOON` warnings even in Phase 1.
- Outbound dependencies (third-party APIs we call) are informational and never gated.
- Certificates: RSA/ECDSA are allowed now; ML-DSA/SLH-DSA are tracked on the roadmap and never block (ADR-019).
- Kaneo gate comments use the distinct marker `<!-- pqc-gate:PR <owner>/<repo>#<n> -->` (`REPO` on `main`).

### Why 2027-03-31
Kong 3.9.5 (the gateway image we run) is built with OpenSSL 3.2.3 and negotiated only classical groups (CLASSICAL) in our test on 2026-12-06. nginx 1.29.8 built with OpenSSL 3.5.5 negotiated X25519MLKEM768 with default settings (PQC). So the smallest path is an OpenSSL 3.5+ terminator in front of Kong and Keycloak. About 16 weeks covers design, one PR per gateway repo, and a probe-green run. The date moves only by a PR to `policy.yaml`.

## Java and Spring (Java 21 services)
Findings, with sources (fetched 2026-12-06):
- **Java 21 cannot do hybrid ML-KEM TLS itself.** JEP 496 added ML-KEM to the JDK in 24 ([JEP 496](https://openjdk.org/jeps/496)); the JEP says TLS support would come once standards exist. Hybrid TLS 1.3 key exchange (`X25519MLKEM768`, `SecP256r1MLKEM768`, `SecP384r1MLKEM1024`) is JEP 527, status Closed/Delivered, release **27**, default group order puts `X25519MLKEM768` first ([JEP 527](https://openjdk.org/jeps/527)). Cloudflare's tracker agrees: "Default in Java 27+" ([Cloudflare PQC support](https://developers.cloudflare.com/ssl/post-quantum-cryptography/pqc-support/)). JDK 27 is a feature release; the LTS cadence (21, 25, ...) is from general knowledge and should be confirmed by the technology-architect.
- **BouncyCastle JSSE (bctls/BCJSSE) can, on older Java.** bc-java documents ML-KEM hybrid groups (X25519MLKEM768, SecP256r1MLKEM768, SecP384r1MLKEM1024) for TLS 1.3 key exchange and says BCJSSE offers `X25519MLKEM768` first by default ([specifications.md](https://github.com/bcgit/bc-java/blob/main/docs/specifications.md)); the 1.87 release notes say BCJSSE "now lists X25519MLKEM768 first among its default named groups" ([releasenotes.md](https://github.com/bcgit/bc-java/blob/main/docs/releasenotes.md)). Using it means registering BCJSSE as the JSSE provider in each Spring/Tomcat/Netty service and testing the stack; we did not run it.
- **Gateway termination works today.** nginx documents `ssl_ecdh_curve`; Cloudflare lists NGINX as default-on "when compiled with OpenSSL 3.5+"; we verified nginx 1.29.8 (OpenSSL 3.5.5) returns PQC. Kong's changelog shows OpenSSL 3.5.x bumps in the 3.10+ lines ([Kong changelog](https://docs.konghq.com/gateway/changelog/)); whether the OSS image reaches 3.5 is **not verified**; Kong OSS 3.9.5 is on 3.2.3 (we ran it).
- Go 1.24+ and Node 24.5+/22.20+ negotiate X25519MLKEM768 by default per Cloudflare's tracker.

**Recommendation (smallest path):** terminate public and partner TLS at an OpenSSL 3.5+ nginx or Envoy in front of Kong/Keycloak; Spring services stay plain HTTP on a private network (ADR-018). BCJSSE is the documented fallback where a service must terminate TLS itself. Do not upgrade services to JDK 27 for this.

## Application Crypto-Agility and Gateway Contract
- **No hardcoded TLS algorithms (Twelve-Factor III):** Apps that terminate or initiate TLS read named groups from env only (`TLS_NAMED_GROUPS` in Java, `TLS_ECDH_CURVE` in Node 22.20+/24.5+, `TLS_CURVE_PREFERENCES` in Go 1.24+, `TLS_GROUPS` in Python on OpenSSL 3.5+) and leave defaults unset unless overriding.
- **Outbound partner mTLS (`EV_PNC_hub-gateway`, OPF LFI/CBUAE):** Where JDK 21 apps originate mTLS to partners requiring PQC, wire BCJSSE 1.87+ (`bctls-jdk18on`, forcing `SslProvider.JDK` on Netty; non-FIPS) on the outbound `SSLContext` or route through an OpenSSL 3.5+/BoringSSL egress proxy.
- **Gateway TLS-termination header & DPoP contract:**
  1. The OpenSSL 3.5+ gateway MUST strip client-supplied `Forwarded`, `X-Forwarded-*`, and `X-SSL-Client-*` headers and re-emit them only over an authenticated private/mesh hop (`proxy_ssl_verify on` in [nginx-pqc-edge.conf](examples/nginx-pqc-edge.conf)).
  2. Services checking DPoP `htu` or HTTPS (`CBDC`, `MSF`, `LEND`, `OPF`, `DEN`) MUST either derive canonical origin from `PUBLIC_BASE_URL` / `OAUTH2_PUBLIC_ORIGIN` or gate `forward-headers-strategy` behind `TRUST_FORWARDED_HEADERS` + trusted proxy CIDRs, preserving path prefixes (`X-Forwarded-Prefix` or zero-rewrite routing).
  3. Keycloak / FAPI 2.0 partner mTLS endpoints (`OPF`, `CON`) MUST either use proxy termination (`nginx:1.29` `REQUIRE_AND_VERIFY` + Keycloak `X509ClientCertificateLookup` header SPI over an authenticated internal hop) or TCP/SNI passthrough to BCJSSE 1.87+.

## Out of scope
No paid scanners. Public testers (Cloudflare Radar, wiz.io/pqc-tester, pqc.naiv.no, scan.qsenselab.com) are reference only; the gate never calls them.
