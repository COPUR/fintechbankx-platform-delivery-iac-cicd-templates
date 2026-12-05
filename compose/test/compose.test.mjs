// Tests for the shared local/ephemeral runtime under compose/ and for the
// ephemeral-env reusable workflow. Docker-dependent and PostgreSQL-dependent
// cases skip (with a reason) when the tool is not available.
import { test, after } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import YAML from "yaml";

// Every temporary directory this file makes lives under tmpRoot, removed when its tests end.
const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "fbx-test-"));
after(() => fs.rmSync(tmpRoot, { recursive: true, force: true }));

const here = path.dirname(fileURLToPath(import.meta.url));
const composeDir = path.resolve(here, "..");
const repo = path.resolve(composeDir, "..");
const fixtures = path.join(here, "fixtures");
const initEnv = path.join(composeDir, "scripts", "init-env.sh");
const fetchAssets = path.join(composeDir, "scripts", "fetch-platform-assets.sh");
const composeFile = path.join(composeDir, "docker-compose.yml");
const servicesTsv = path.join(composeDir, "services.tsv");
const pgInit = path.join(composeDir, "postgres", "init", "10-service-databases.sh");
const sqlFixtures = path.join(composeDir, "scripts", "apply-sql-fixtures.sh");

const tmp = () => fs.mkdtempSync(path.join(tmpRoot, "fbx-compose-"));
const run = (cmd, args, opts = {}) => spawnSync(cmd, args, { encoding: "utf8", ...opts });
const parseEnv = (file) => Object.fromEntries(
  fs.readFileSync(file, "utf8").split("\n").filter((l) => l && !l.startsWith("#"))
    .map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1)]));
const parseServices = (text) => text.split("\n")
  .filter((l) => l && !l.startsWith("#"))
  .map((l) => {
    const cols = l.split("\t");
    const [key, serviceId, profiles, database, schema, role, credVar, imageVar, hostPort, store] = cols;
    return { key, serviceId, profiles: profiles.split(","), database, schema, role, credVar, imageVar, hostPort, store, columns: cols.length };
  });
const services = () => parseServices(fs.readFileSync(servicesTsv, "utf8"));
const composeDoc = () => YAML.parse(fs.readFileSync(composeFile, "utf8"));
const postgresRows = () => services().filter((s) => s.store === "postgresql");
const mongoRows = () => services().filter((s) => s.store === "mongodb");
// A services.tsv with the real rows plus two more MongoDB rows, for the
// scripts that must tell the two stores apart (and keep the registry order).
const MONGO_FIXTURE_ROWS = [
  ["fixture-docs-service", "svc-of-fixture-docs", "openfinance,services", "db_of_fixture_docs_local", "-",
    "fixture_docs_app", "FBX_DB_CRED_OF_FIXTURE_DOCS", "FBX_IMAGE_OF_FIXTURE_DOCS", "18990", "mongodb"],
  ["fixture-ledger-service", "svc-of-fixture-ledger", "openfinance,services", "db_of_fixture_ledger_local", "-",
    "fixture_ledger_app", "FBX_DB_CRED_OF_FIXTURE_LEDGER", "FBX_IMAGE_OF_FIXTURE_LEDGER", "18991", "mongodb"]
];
// Every mongodb row of servicesWithMongo(): the registry's own, then the fixtures.
const allMongoRows = () => [...mongoRows().map((r) => [r.key, r.serviceId, r.profiles.join(","), r.database, r.schema,
  r.role, r.credVar, r.imageVar, r.hostPort, r.store]), ...MONGO_FIXTURE_ROWS];
function servicesWithMongo() {
  const file = path.join(fs.mkdtempSync(path.join(tmpRoot, "fbx-services-")), "services.tsv");
  fs.writeFileSync(file, fs.readFileSync(servicesTsv, "utf8") + MONGO_FIXTURE_ROWS.map((r) => r.join("\t")).join("\n") + "\n");
  return file;
}
// A stand-in for psql / mongosh on PATH that records each call (arguments and
// the named environment variables) as one JSON line, so the init scripts can
// be tested without a database server.
function recordingStub(name, envNames = []) {
  const dir = fs.mkdtempSync(path.join(tmpRoot, `fbx-stub-${name}-`));
  const log = path.join(dir, "calls.jsonl");
  fs.writeFileSync(path.join(dir, name), [
    "#!/usr/bin/env node",
    "const fs = require('fs');",
    `const env = Object.fromEntries(${JSON.stringify(envNames)}.map((n) => [n, process.env[n] ?? null]));`,
    `fs.appendFileSync(${JSON.stringify(log)}, JSON.stringify({ args: process.argv.slice(2), env }) + "\\n");`,
    ""
  ].join("\n"), { mode: 0o755 });
  const calls = () => (fs.existsSync(log) ? fs.readFileSync(log, "utf8").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l)) : []);
  return { dir, calls };
}
// The five services of part A and the ten that joined in part B (round 8).
const SERVICE_KEYS = ["loan-lifecycle-service", "payment-initiation-settlement-service", "customer-profile-kyc-service",
  "risk-decisioning-service", "compliance-evidence-service"];
const PAYMENT_KEYS = ["payment-recurring-mandates-service", "payment-bulk-orchestration-service", "payment-request-to-pay-service"];
const OPENFINANCE_KEYS = ["consent-authorization-service", "payee-verification-service", "personal-financial-data-service",
  "business-financial-data-service", "banking-metadata-service", "open-products-catalog-service", "atm-directory-service"];
const NEW_KEYS = [...PAYMENT_KEYS, ...OPENFINANCE_KEYS];
const ALL_KEYS = [...SERVICE_KEYS, ...NEW_KEYS];
const MONGO_KEYS = ["personal-financial-data-service", "business-financial-data-service", "banking-metadata-service"];
// No resource server and no Kafka client: public read APIs on PostgreSQL only.
const PUBLIC_KEYS = ["open-products-catalog-service", "atm-directory-service"];
const MEM_LIMIT = "${FBX_SERVICE_MEM_LIMIT:-768m}";
const ISSUER = "http://localhost:8180/realms/fintechbankx";
const JWKS = "http://keycloak:8080/realms/fintechbankx/protocol/openid-connect/certs";
const TOKEN_URI = "http://keycloak:8080/realms/fintechbankx/protocol/openid-connect/token";
const COLLECTOR_TRACES = "http://otel-collector:4318/v1/traces";
const required = (name) => `\${${name}:?run compose/fbx-local.sh init}`;
const oidcSecretVar = (serviceId) => `FBX_OIDC_SECRET_${serviceId.toUpperCase().replaceAll("-", "_")}`;
const placeholders = (realmFile) => [...new Set(
  [...fs.readFileSync(realmFile, "utf8").matchAll(/\$\(env:([A-Z0-9_]+)\)/g)].map((m) => m[1]))];
const dockerCompose = run("docker", ["compose", "version"]).status === 0;

function generate(realm = path.join(fixtures, "realm-minimal.json")) {
  const out = tmp();
  const res = run("bash", [initEnv, "--out-dir", out, "--realm", realm]);
  return { out, res };
}

// --- secrets generation ---------------------------------------------------

test("init-env generates every credential, all random, mode 600", () => {
  const { out, res } = generate();
  assert.equal(res.status, 0, res.stderr);
  const env = parseEnv(path.join(out, ".env"));
  for (const key of ["POSTGRES_SUPERUSER_CRED", "KC_ADMIN_USER", "KC_ADMIN_CRED", "REDIS_CRED", "MONGO_ROOT_CRED",
    "FBX_OF_CONSENT_INTERNAL_USER", "FBX_OF_CONSENT_INTERNAL_CRED", "FBX_OF_CONSENT_INTERNAL_HMAC_SECRET"]) {
    assert.ok(env[key], `${key} missing`);
  }
  for (const s of services()) assert.ok(env[s.credVar], `${s.credVar} missing for ${s.key}`);
  // One OIDC client credential per service id, whether or not the realm in use defines the client.
  for (const s of services().filter((x) => x.serviceId.startsWith("svc-"))) {
    assert.match(env[oidcSecretVar(s.serviceId)] ?? "", /^[A-Za-z0-9]{32,}$/, `OIDC client credential of ${s.serviceId}`);
  }
  const secrets = Object.entries(env).filter(([k]) => /CRED|SECRET/.test(k)).map(([, v]) => v);
  for (const v of secrets) assert.match(v, /^[A-Za-z0-9]{32,}$/);
  assert.equal(new Set(secrets).size, secrets.length, "secret values must be unique");
  for (const f of [".env", "realm.env"]) {
    assert.equal(fs.statSync(path.join(out, f)).mode & 0o777, 0o600, `${f} must be mode 600`);
  }
});

test("init-env supplies every realm placeholder with dev-only values", () => {
  const realm = path.join(fixtures, "realm-minimal.json");
  const { out, res } = generate(realm);
  assert.equal(res.status, 0, res.stderr);
  const env = parseEnv(path.join(out, "realm.env"));
  for (const name of placeholders(realm)) assert.ok(name in env, `${name} not supplied`);
  assert.match(env.FBX_OIDC_SECRET_SVC_LN_LOAN_LIFECYCLE, /^[A-Za-z0-9]{32,}$/);
  assert.match(env.FBX_WEB_REDIRECT_URI, /^http:\/\/localhost/);
  // Staff channel (identity client fintechbankx-staff-web): its own localhost origin.
  assert.equal(env.FBX_STAFF_WEB_REDIRECT_URI, "http://localhost:3002/auth/callback");
  assert.equal(env.FBX_STAFF_WEB_ORIGIN, "http://localhost:3002");
  assert.equal(env.FBX_STAFF_WEB_POST_LOGOUT_REDIRECT_URI, "http://localhost:3002/");
  assert.notEqual(env.FBX_STAFF_WEB_ORIGIN, env.FBX_WEB_ORIGIN, "staff and customer web apps are separate origins");
  assert.equal(env.LDAP_START_TLS, "false");
  assert.equal(env.KEYCLOAK_URL, "http://keycloak:8080");
  assert.equal(env.IMPORT_VARSUBSTITUTION_ENABLED, "true");
});

test("init-env keeps existing values and a fresh run differs", () => {
  const { out } = generate();
  const before = fs.readFileSync(path.join(out, ".env"), "utf8");
  const again = run("bash", [initEnv, "--out-dir", out, "--realm", path.join(fixtures, "realm-minimal.json")]);
  assert.equal(again.status, 0, again.stderr);
  assert.equal(fs.readFileSync(path.join(out, ".env"), "utf8"), before);
  const other = generate().out;
  assert.notEqual(parseEnv(path.join(other, ".env")).KC_ADMIN_CRED, parseEnv(path.join(out, ".env")).KC_ADMIN_CRED);
});

test("init-env generates a credential for the rows of either store and one Mongo root credential", () => {
  const out = tmp();
  const res = run("bash", [initEnv, "--out-dir", out, "--realm", path.join(fixtures, "realm-minimal.json"), "--services", servicesWithMongo()]);
  assert.equal(res.status, 0, res.stderr);
  const env = parseEnv(path.join(out, ".env"));
  for (const row of MONGO_FIXTURE_ROWS) {
    assert.match(env[row[6]], /^[A-Za-z0-9]{32,}$/, `${row[6]} for the mongodb row ${row[0]}`);
    assert.match(env[oidcSecretVar(row[1])], /^[A-Za-z0-9]{32,}$/, `OIDC client credential of ${row[1]}`);
  }
  assert.match(env.MONGO_ROOT_CRED, /^[A-Za-z0-9]{32,}$/);
});

test("init-env generates consent's internal token issuer credentials (decision D7): no shipped placeholder survives", () => {
  // consent-authorization-service ships RUNTIME_MANAGED_* defaults for
  // openfinance.internal.security (jwt-hmac-secret, internal-username,
  // internal-password); NimbusHmacJwtAdapter needs at least 32 bytes of HMAC key.
  const { out, res } = generate();
  assert.equal(res.status, 0, res.stderr);
  const env = parseEnv(path.join(out, ".env"));
  assert.match(env.FBX_OF_CONSENT_INTERNAL_HMAC_SECRET, /^[A-Za-z0-9]{32,}$/);
  assert.match(env.FBX_OF_CONSENT_INTERNAL_CRED, /^[A-Za-z0-9]{32,}$/);
  assert.match(env.FBX_OF_CONSENT_INTERNAL_USER, /^[a-z][a-z0-9-]+$/);
  for (const v of Object.values(env)) assert.doesNotMatch(v, /RUNTIME_MANAGED/);
  const consent = composeDoc().services["consent-authorization-service"].environment;
  assert.equal(consent.OPENFINANCE_INTERNAL_JWT_HMAC_SECRET, required("FBX_OF_CONSENT_INTERNAL_HMAC_SECRET"));
  assert.equal(consent.OPENFINANCE_INTERNAL_USERNAME, required("FBX_OF_CONSENT_INTERNAL_USER"));
  assert.equal(consent.OPENFINANCE_INTERNAL_PASSWORD, required("FBX_OF_CONSENT_INTERNAL_CRED"));
});

test("init-env refuses a realm placeholder it does not know", () => {
  const { res } = generate(path.join(fixtures, "realm-unknown-placeholder.json"));
  assert.notEqual(res.status, 0);
  assert.match(res.stderr, /FBX_UNKNOWN_PLACEHOLDER/);
});

// --- platform assets --------------------------------------------------------

function fakeRepos(realmFixture = "realm-minimal.json", { adminPermissions = true } = {}) {
  const root = tmp();
  fs.mkdirSync(path.join(root, "identity", "realm"), { recursive: true });
  fs.copyFileSync(path.join(fixtures, realmFixture), path.join(root, "identity", "realm", "fintechbankx-realm.json"));
  if (adminPermissions) {
    fs.copyFileSync(path.join(fixtures, "admin-permissions.json"), path.join(root, "identity", "realm", "admin-permissions.json"));
    fs.mkdirSync(path.join(root, "identity", "scripts", "realm"), { recursive: true });
    fs.writeFileSync(path.join(root, "identity", "scripts", "realm", "apply-admin-permissions.mjs"), "#!/usr/bin/env node\nconsole.log('ok');\n");
  }
  fs.mkdirSync(path.join(root, "kafka", "topics", "generated"), { recursive: true });
  fs.mkdirSync(path.join(root, "kafka", "scripts", "kafka"), { recursive: true });
  fs.copyFileSync(path.join(fixtures, "topics.tsv"), path.join(root, "kafka", "topics", "generated", "topics.tsv"));
  fs.writeFileSync(path.join(root, "kafka", "scripts", "kafka", "create-topics.sh"), "#!/usr/bin/env bash\necho ok\n");
  return root;
}

test("fetch-platform-assets copies realm and topic catalog from local checkouts", () => {
  const root = fakeRepos();
  const cache = tmp();
  const res = run("bash", [fetchAssets, "--cache-dir", cache], {
    env: { ...process.env, FBX_IDENTITY_SOURCE: path.join(root, "identity"), FBX_KAFKA_SOURCE: path.join(root, "kafka") }
  });
  assert.equal(res.status, 0, res.stderr);
  assert.equal(JSON.parse(fs.readFileSync(path.join(cache, "identity", "fintechbankx-realm.json"), "utf8")).realm, "fintechbankx");
  assert.match(fs.readFileSync(path.join(cache, "kafka", "topics", "generated", "topics.tsv"), "utf8"), /^evt\./m);
  assert.ok(fs.existsSync(path.join(cache, "kafka", "scripts", "kafka", "create-topics.sh")));
});

const fetchFrom = (root, cache) => run("bash", [fetchAssets, "--cache-dir", cache], {
  env: { ...process.env, FBX_IDENTITY_SOURCE: path.join(root, "identity"), FBX_KAFKA_SOURCE: path.join(root, "kafka") }
});

test("fetch-platform-assets copies the admin-permissions step outside the config-cli import glob", () => {
  const cache = tmp();
  const res = fetchFrom(fakeRepos(), cache);
  assert.equal(res.status, 0, res.stderr);
  const admin = path.join(cache, "identity-admin");
  assert.equal(JSON.parse(fs.readFileSync(path.join(admin, "admin-permissions.json"), "utf8")).realm, "fintechbankx");
  assert.ok(fs.existsSync(path.join(admin, "apply-admin-permissions.mjs")));
  // realm-import reads file:/config/*.json from .cache/identity: only the realm may be there.
  assert.deepEqual(fs.readdirSync(path.join(cache, "identity")).filter((f) => f.endsWith(".json")), ["fintechbankx-realm.json"]);
});

test("fetch-platform-assets fails when the realm enables admin permissions but the step is missing", () => {
  const res = fetchFrom(fakeRepos("realm-minimal.json", { adminPermissions: false }), tmp());
  assert.notEqual(res.status, 0);
  assert.match(res.stderr, /admin-permissions/);
});

test("fetch-platform-assets skips the admin-permissions step for a realm without adminPermissionsEnabled", () => {
  const root = fakeRepos("realm-minimal.json", { adminPermissions: false });
  const realmFile = path.join(root, "identity", "realm", "fintechbankx-realm.json");
  const realm = JSON.parse(fs.readFileSync(realmFile, "utf8"));
  delete realm.adminPermissionsEnabled;
  fs.writeFileSync(realmFile, JSON.stringify(realm));
  const cache = tmp();
  fs.mkdirSync(path.join(cache, "identity-admin"), { recursive: true });
  fs.writeFileSync(path.join(cache, "identity-admin", "admin-permissions.json"), "{}");
  const res = fetchFrom(root, cache);
  assert.equal(res.status, 0, res.stderr);
  assert.ok(!fs.existsSync(path.join(cache, "identity-admin", "admin-permissions.json")), "a stale spec from an earlier ref is removed");
});

test("fetch-platform-assets rejects a realm that is not fintechbankx", () => {
  const root = fakeRepos("realm-wrong-name.json");
  const res = run("bash", [fetchAssets, "--cache-dir", tmp()], {
    env: { ...process.env, FBX_IDENTITY_SOURCE: path.join(root, "identity"), FBX_KAFKA_SOURCE: path.join(root, "kafka") }
  });
  assert.notEqual(res.status, 0);
  assert.match(res.stderr, /expected realm "fintechbankx"/);
});

// Remote fetch (no local checkouts): a stand-in curl on PATH serves the fakeRepos files by URL,
// records each call's arguments and standard input, and answers STUB_STATUS (default 200;
// 000 = no answer, as curl reports a DNS, TLS or connection failure).
const IDENTITY_REPO = "COPUR/fintechbankx-platform-identity-iam-keycloak-ldap";
const KAFKA_REPO = "COPUR/fintechbankx-platform-event-streaming-kafka";
const TOKEN = "ghs_" + "T0kenValue1234567890abcdefXYZ";
// A current GitHub App installation token (Actions GITHUB_TOKEN included): ghs_<app id>_<JWT>,
// about 520 characters, with the JWT's two dots and base64url '-' and '_'.
const b64url = (value) => Buffer.from(value).toString("base64url");
const JWT_TOKEN = "ghs_" + "123456_" + [
  b64url(JSON.stringify({ alg: "RS256", typ: "JWT" })),
  b64url(JSON.stringify({ iss: "github", app: 123456, inst: 987654, perm: "contents:read", pad: "~".repeat(195) })),
  "Q2xh-ZGVf_c2ln-bmF0dXJl_" + "x".repeat(84) + "-Yz_0",
].join(".");
const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
function curlStub(remoteRoot) {
  const bin = tmp();
  const log = tmp();
  fs.writeFileSync(path.join(bin, "curl"), `#!/usr/bin/env bash
n=$(( $(ls "${log}" | grep -c '^argv' || true) + 1 ))
printf '%s\\n' "$@" > "${log}/argv.$n"
cat > "${log}/stdin.$n"
url=""; out=""; wout=""; prev=""
for a in "$@"; do
  case "$prev" in -o) out="$a" ;; -w) wout="$a" ;; esac
  case "$a" in https://*) url="$a" ;; esac
  prev="$a"
done
case "$url" in
  *identity-iam-keycloak-ldap*) repo=identity ;;
  *event-streaming-kafka*) repo=kafka ;;
  *) echo "stub: unexpected url $url" >&2; exit 2 ;;
esac
case "$url" in
  https://api.github.com/repos/*/contents/*) file="\${url#*/contents/}"; file="\${file%%\\?*}" ;;
  https://raw.githubusercontent.com/*) file="\${url#https://raw.githubusercontent.com/*/*/*/}" ;;
esac
status="\${STUB_STATUS:-200}"
case "$url" in https://raw.githubusercontent.com/*) [ -n "\${STUB_RAW_FAIL:-}" ] && { echo "curl: (22) The requested URL returned error: 404" >&2; exit 22; } ;; esac
if [ "$status" = 000 ]; then
  echo "curl: (7) Failed to connect to api.github.com port 443" >&2
  [ -n "$wout" ] && printf '000'
  exit 7
fi
if [ "$status" = 200 ] && [ -f "${remoteRoot}/$repo/$file" ]; then cp "${remoteRoot}/$repo/$file" "$out"
else printf '{"message":"Not Found"}' > "$out"; [ "$status" = 200 ] && status=404; fi
[ -n "$wout" ] && printf '%s' "$status"
exit 0
`, { mode: 0o755 });
  // gh with no login unless the test gives one: STUB_GH_GITHUB_COM is the github.com login
  // (`gh auth token --hostname github.com`), STUB_GH_DEFAULT the login of gh's default host
  // (plain `gh auth token`, e.g. a GitHub Enterprise Server host in GH_HOST).
  fs.writeFileSync(path.join(bin, "gh"), `#!/usr/bin/env bash
printf '%s\\n' "$*" >> "${log}/gh-args"
if [ "$*" = "auth token --hostname github.com" ] && [ -n "\${STUB_GH_GITHUB_COM:-}" ]; then printf '%s\\n' "$STUB_GH_GITHUB_COM"; exit 0; fi
if [ "$*" = "auth token" ] && [ -n "\${STUB_GH_DEFAULT:-}" ]; then printf '%s\\n' "$STUB_GH_DEFAULT"; exit 0; fi
echo 'not logged in' >&2
exit 1
`, { mode: 0o755 });
  const calls = () => fs.readdirSync(log).filter((f) => f.startsWith("argv.")).sort((a, b) => Number(a.slice(5)) - Number(b.slice(5)))
    .map((f) => ({ argv: fs.readFileSync(path.join(log, f), "utf8").split("\n").slice(0, -1), stdin: fs.readFileSync(path.join(log, "stdin." + f.slice(5)), "utf8") }));
  const ghCalls = () => (fs.existsSync(path.join(log, "gh-args")) ? fs.readFileSync(path.join(log, "gh-args"), "utf8").split("\n").filter(Boolean) : []);
  return { bin, calls, ghCalls };
}
const noTokenEnv = () => Object.fromEntries(Object.entries(process.env).filter(([k]) => !["FBX_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "FBX_IDENTITY_SOURCE", "FBX_KAFKA_SOURCE"].includes(k)));
const fetchRemote = (stub, env = {}) => run("bash", [fetchAssets, "--cache-dir", tmp()], {
  env: { ...noTokenEnv(), PATH: `${stub.bin}:${process.env.PATH}`, ...env }
});

test("fetch-platform-assets reads the private identity repo through the GitHub API with a token kept out of argv and output", () => {
  const stub = curlStub(fakeRepos());
  const res = fetchRemote(stub, { FBX_GITHUB_TOKEN: TOKEN, FBX_IDENTITY_REF: "claude/platform-deployable-tkl0z7" });
  assert.equal(res.status, 0, res.stderr);
  const calls = stub.calls();
  assert.equal(calls.length, 5, "realm, admin-permissions spec and script, topics, create-topics");
  for (const c of calls) {
    assert.ok(!c.argv.some((a) => a.includes(TOKEN)), `token in curl arguments: ${c.argv.join(" ")}`);
    assert.equal(c.stdin, `header = "Authorization: Bearer ${TOKEN}"\n`, "the token reaches curl as a config line on stdin");
    assert.ok(c.argv.includes("-K") && c.argv[c.argv.indexOf("-K") + 1] === "-", "curl reads its config from stdin");
    assert.ok(c.argv.includes("Accept: application/vnd.github.raw"), "raw file content");
    assert.ok(c.argv.includes("--proto") && c.argv[c.argv.indexOf("--proto") + 1] === "=https", "https only");
    assert.ok(!c.argv.includes("-L") && !c.argv.includes("--location") && !c.argv.some((a) => /^-[a-zA-Z]*L/.test(a)), "never follows a redirect with the token");
  }
  assert.equal(calls[0].argv.at(-1), `https://api.github.com/repos/${IDENTITY_REPO}/contents/realm/fintechbankx-realm.json?ref=claude/platform-deployable-tkl0z7`);
  assert.ok(calls.some((c) => c.argv.at(-1) === `https://api.github.com/repos/${KAFKA_REPO}/contents/topics/generated/topics.tsv?ref=main`));
  assert.doesNotMatch(res.stdout + res.stderr, new RegExp(TOKEN));
});

test("fetch-platform-assets takes FBX_GITHUB_TOKEN, then GH_TOKEN, then GITHUB_TOKEN, then gh's github.com login", () => {
  // Every source holds a different token at once; each step removes the one that should win.
  const sources = {
    FBX_GITHUB_TOKEN: "ghp_" + "FbxGithubToken000000000000000000000001",
    GH_TOKEN: "ghp_" + "GhToken00000000000000000000000000000002",
    GITHUB_TOKEN: "ghs_" + "GithubToken000000000000000000000000003",
    STUB_GH_GITHUB_COM: "gho_" + "GhCliGithubCom000000000000000000000004",
    // gh's default host when it is a GitHub Enterprise Server: never sent to api.github.com.
    STUB_GH_DEFAULT: "gho_" + "GhCliEnterprise00000000000000000000005",
  };
  const sent = (env) => {
    const stub = curlStub(fakeRepos());
    const res = fetchRemote(stub, env);
    assert.equal(res.status, 0, res.stderr);
    const stdins = [...new Set(stub.calls().map((c) => c.stdin))];
    assert.equal(stdins.length, 1, "every request carries the same token");
    for (const value of Object.values(sources)) assert.ok(!(res.stdout + res.stderr).includes(value), "no token in the output");
    return { stdin: stdins[0], url: stub.calls()[0].argv.at(-1), gh: stub.ghCalls() };
  };
  const header = (t) => `header = "Authorization: Bearer ${t}"\n`;
  const env = { ...sources };
  for (const [name, next] of [["FBX_GITHUB_TOKEN", "GH_TOKEN"], ["GH_TOKEN", "GITHUB_TOKEN"], ["GITHUB_TOKEN", "STUB_GH_GITHUB_COM"]]) {
    const first = sent(env);
    assert.equal(first.stdin, header(env[name]), `${name} wins over the sources after it`);
    assert.deepEqual(first.gh, [], "gh is not asked while the environment has a token");
    // An empty variable counts as unset: the next source wins, never an empty Bearer value.
    assert.equal(sent({ ...env, [name]: "" }).stdin, header(env[next]), `empty ${name}`);
    delete env[name];
  }
  const gh = sent(env);
  assert.equal(gh.stdin, header(sources.STUB_GH_GITHUB_COM), "gh's github.com login, not its default host's");
  assert.deepEqual(gh.gh, ["auth token --hostname github.com"]);
  delete env.STUB_GH_GITHUB_COM;
  // Logged in to another host only: no token, so the public raw URL, and the other host's token is not sent.
  const none = sent(env);
  assert.equal(none.stdin, "", "no token sent");
  assert.ok(none.url.startsWith(`https://raw.githubusercontent.com/${IDENTITY_REPO}/main/`), none.url);
});

test("fetch-platform-assets sends a current GitHub App installation token (ghs_<id>_<JWT>) unchanged", () => {
  assert.ok(JWT_TOKEN.length >= 500 && JWT_TOKEN.length <= 560, `about 520 characters: ${JWT_TOKEN.length}`);
  assert.equal(JWT_TOKEN.split(".").length, 3, "a JWT has two dots");
  assert.match(JWT_TOKEN, /-/);
  assert.match(JWT_TOKEN, /_/);
  // Base64 padding and the other URL-safe token characters pass as well.
  for (const [name, token] of [["FBX_GITHUB_TOKEN", JWT_TOKEN], ["GITHUB_TOKEN", JWT_TOKEN], ["FBX_GITHUB_TOKEN", "tok_" + "Ab+c/d~e=="]]) {
    const stub = curlStub(fakeRepos());
    const res = fetchRemote(stub, { [name]: token });
    assert.equal(res.status, 0, `${name}: ${res.stderr}`);
    const calls = stub.calls();
    assert.equal(calls.length, 5);
    for (const c of calls) {
      assert.equal(c.stdin, `header = "Authorization: Bearer ${token}"\n`, name);
      assert.ok(!c.argv.some((a) => a.includes(token)), "not in curl arguments");
    }
    assert.ok(!(res.stdout + res.stderr).includes(token), "not in the output");
  }
});

test("fetch-platform-assets fails on a refused or redirected API answer without printing the token or keeping the body", () => {
  for (const status of ["404", "302"]) {
    const stub = curlStub(fakeRepos());
    const cache = tmp();
    const res = run("bash", [fetchAssets, "--cache-dir", cache], { env: { ...noTokenEnv(), PATH: `${stub.bin}:${process.env.PATH}`, FBX_GITHUB_TOKEN: TOKEN, STUB_STATUS: status } });
    assert.notEqual(res.status, 0, status);
    assert.match(res.stderr, new RegExp(`realm/fintechbankx-realm.json from ${IDENTITY_REPO}@main \\(HTTP ${status}\\)`));
    assert.doesNotMatch(res.stdout + res.stderr, new RegExp(TOKEN));
    assert.ok(!fs.existsSync(path.join(cache, "identity", "fintechbankx-realm.json")), "no error body left as the realm");
  }
});

test("fetch-platform-assets names the likely cause of a failed API answer, with the repo, path and ref", () => {
  const ref = "release/2026.10";
  const prefix = (status) => new RegExp(`cannot download realm/fintechbankx-realm\\.json from ${escapeRe(IDENTITY_REPO)}@${escapeRe(ref)} \\(HTTP ${status}\\)`);
  const refused = new RegExp(`token was refused: it is wrong or expired, lacks contents: read on ${escapeRe(IDENTITY_REPO)}, or is not SSO-authorised`);
  const missing = new RegExp(`the token has no access to ${escapeRe(IDENTITY_REPO)}, or realm/fintechbankx-realm\\.json does not exist at ${escapeRe(ref)}`);
  const unreachable = /GitHub was not reached or answered with a server error/;
  // A renamed repository answers 301; the token is not the problem there.
  const redirected = /GitHub answered with a redirect \(the repository may have moved\); the token is never sent to a redirect/;
  const unexpected = /unexpected answer from GitHub/;
  for (const [status, cause] of [
    ["401", refused], ["403", refused], ["404", missing], ["000", unreachable], ["500", unreachable], ["503", unreachable],
    ["301", redirected], ["302", redirected], ["429", unexpected], ["418", unexpected],
  ]) {
    const stub = curlStub(fakeRepos());
    const cache = tmp();
    const res = run("bash", [fetchAssets, "--cache-dir", cache], {
      env: { ...noTokenEnv(), PATH: `${stub.bin}:${process.env.PATH}`, FBX_GITHUB_TOKEN: TOKEN, FBX_IDENTITY_REF: ref, STUB_STATUS: status },
    });
    assert.notEqual(res.status, 0, status);
    assert.match(res.stderr, prefix(status), status);
    assert.match(res.stderr, cause, status);
    // Only the refusal points at the token's permission; nothing else sends the operator to fix a scope.
    if (cause !== refused) assert.doesNotMatch(res.stderr, /contents: read|SSO/, status);
    if (cause === unreachable) assert.doesNotMatch(res.stderr, /no access|does not exist/, status);
    assert.ok(!(res.stdout + res.stderr).includes(TOKEN), "token not printed");
    assert.ok(!fs.existsSync(path.join(cache, "identity", "fintechbankx-realm.json")), "no error body left as the realm");
  }
});

test("fetch-platform-assets without a token says how to reach the private identity repo", () => {
  const stub = curlStub(fakeRepos());
  const res = fetchRemote(stub, { STUB_RAW_FAIL: "1" });
  assert.notEqual(res.status, 0);
  assert.match(res.stderr, /FBX_GITHUB_TOKEN/);
  assert.match(res.stderr, /FBX_IDENTITY_SOURCE/);
  assert.ok(stub.calls()[0].argv.at(-1).startsWith(`https://raw.githubusercontent.com/${IDENTITY_REPO}/main/`), "public raw URL without a token");
  assert.equal(stub.calls()[0].stdin, "", "nothing on stdin without a token");
});

test("fetch-platform-assets refuses a ref or token that could change the request, before any download", () => {
  for (const [env, re] of [
    [{ FBX_GITHUB_TOKEN: TOKEN, FBX_IDENTITY_REF: "main&ref=evil" }, /FBX_IDENTITY_REF/],
    [{ FBX_GITHUB_TOKEN: TOKEN, FBX_IDENTITY_REF: "../../evil" }, /FBX_IDENTITY_REF/],
    [{ FBX_GITHUB_TOKEN: TOKEN, FBX_KAFKA_REF: "main#x" }, /FBX_KAFKA_REF/],
    // A leading "-" would be an option to git show for a local checkout.
    [{ FBX_GITHUB_TOKEN: TOKEN, FBX_KAFKA_REF: "--output=x" }, /FBX_KAFKA_REF/],
    [{ FBX_GITHUB_TOKEN: TOKEN, FBX_IDENTITY_REF: ".hidden" }, /FBX_IDENTITY_REF/],
    [{ FBX_GITHUB_TOKEN: 'abc"\nurl = "https://evil.example/' }, /token/],
    // A quote, backslash, whitespace or control character could change curl's config line or the
    // header; such a token is refused, from whichever source it comes, before any request.
    ...[
      `${JWT_TOKEN}"`, `abc\\"url = "https://evil.example/`, `${JWT_TOKEN} x`, `${JWT_TOKEN}\nx`, `${JWT_TOKEN}\tx`,
      `${JWT_TOKEN}\r`, "x\u0007y", "ghs_1_a.b.c\u007f",
    ].map((token) => [{ FBX_GITHUB_TOKEN: token }, /token contains a quote, backslash, whitespace or control character/]),
    [{ GITHUB_TOKEN: `${JWT_TOKEN}\\` }, /token contains a quote, backslash, whitespace or control character/],
    [{ STUB_GH_GITHUB_COM: "gho_a b" }, /token contains a quote, backslash, whitespace or control character/],
  ]) {
    const stub = curlStub(fakeRepos());
    const res = fetchRemote(stub, env);
    assert.notEqual(res.status, 0, JSON.stringify(env));
    assert.match(res.stderr, re);
    assert.equal(stub.calls().length, 0, "no request made");
    assert.doesNotMatch(res.stdout + res.stderr, /evil\.example/);
  }
});

// --- compose definition -----------------------------------------------------

test("services.tsv follows the database-per-service conventions of the service repos", () => {
  // PostgreSQL: each service repo's application.yml (datasource url and username
  // defaults, spring.flyway.schemas) at its r8 head. MongoDB: the database of
  // the application.yml MONGODB_URI default and the user of the service's
  // RUNBOOK-EXTRACT (readWrite on db_of_<capability>_<env>); metadata's yml
  // default says banking_metadata_local, its runbook db_of_banking_metadata_<env>
  // (decision D9: the runbook name).
  const expected = {
    "loan-lifecycle-service": ["svc-ln-loan-lifecycle", "db_ln_loan_lifecycle_local", "sc_ln_loan_lifecycle", "loan_lifecycle_app", "postgresql", "18010"],
    "payment-initiation-settlement-service": ["svc-pay-initiation-settlement", "db_pay_initiation_settlement_local", "sc_pay_initiation_settlement", "payment_initiation_app", "postgresql", "18020"],
    "customer-profile-kyc-service": ["svc-cus-profile-kyc", "db_cus_profile_kyc_local", "sc_cus_profile_kyc", "customer_profile_app", "postgresql", "18030"],
    "risk-decisioning-service": ["svc-rsk-decisioning", "db_rsk_decisioning_local", "sc_rsk_decisioning", "risk_decisioning_app", "postgresql", "18040"],
    "compliance-evidence-service": ["svc-cmp-evidence", "db_cmp_evidence_local", "sc_cmp_evidence", "compliance_evidence_app", "postgresql", "18050"],
    "payment-recurring-mandates-service": ["svc-pay-recurring-mandates", "db_pay_recurring_mandates_local", "sc_pay_recurring_mandates", "pay_recurring_mandates_app", "postgresql", "18060"],
    "payment-bulk-orchestration-service": ["svc-pay-bulk-orchestration", "db_pay_bulk_orchestration_local", "sc_pay_bulk_orchestration", "payment_bulk_app", "postgresql", "18070"],
    "payment-request-to-pay-service": ["svc-pay-request-to-pay", "db_pay_request_to_pay_local", "sc_pay_request_to_pay", "payment_request_to_pay_app", "postgresql", "18080"],
    "consent-authorization-service": ["svc-of-consent-authorization", "db_of_consent_authorization_local", "sc_of_consent_authorization", "consent_authorization_app", "postgresql", "18090"],
    "payee-verification-service": ["svc-of-payee-verification", "db_of_payee_verification_local", "sc_of_payee_verification", "payee_verification_app", "postgresql", "18100"],
    "personal-financial-data-service": ["svc-of-personal-financial-data", "db_of_personal_financial_data_local", "-", "personal_financial_data_app", "mongodb", "18110"],
    "business-financial-data-service": ["svc-of-business-financial-data", "db_of_business_financial_data_local", "-", "business_financial_data_app", "mongodb", "18120"],
    "banking-metadata-service": ["svc-of-banking-metadata", "db_of_banking_metadata_local", "-", "metadata_app", "mongodb", "18130"],
    "open-products-catalog-service": ["svc-of-open-products-catalog", "db_of_open_products_catalog_local", "sc_of_open_products_catalog", "open_products_catalog_app", "postgresql", "18140"],
    "atm-directory-service": ["svc-of-atm-directory", "db_of_atm_directory_local", "sc_of_atm_directory", "atm_directory_app", "postgresql", "18150"],
    monolith: ["elms-monolith", "db_elms_monolith_local", "public", "elms_monolith_app", "postgresql", "18000"]
  };
  const rows = Object.fromEntries(services().map((s) => [s.key, s]));
  assert.deepEqual(Object.keys(rows).sort(), Object.keys(expected).sort(), "the 15 services and the monolith, nothing else");
  for (const [key, want] of Object.entries(expected)) {
    const r = rows[key];
    assert.deepEqual([r.serviceId, r.database, r.schema, r.role, r.store, r.hostPort], want, key);
  }
  const dbs = services().map((s) => s.database);
  assert.equal(new Set(dbs).size, dbs.length, "one database per service");
  const roles = services().map((s) => s.role);
  assert.equal(new Set(roles).size, roles.length, "one role or MongoDB user per service");
});

test("services.tsv: the 15 service ids are the identity realm's 15 service clients, each keyed by its service slug", () => {
  // fixtures/identity-service-clients.json: the identity repo's realm/service-clients.json clients.
  const clients = JSON.parse(fs.readFileSync(path.join(fixtures, "identity-service-clients.json"), "utf8")).clients;
  assert.equal(clients.length, 15);
  const rows = services().filter((s) => s.key !== "monolith");
  assert.deepEqual(rows.map((s) => s.serviceId).sort(), clients.map((c) => c.clientId).sort());
  for (const c of clients) assert.equal(rows.find((s) => s.serviceId === c.clientId).key, c.serviceSlug, c.clientId);
  assert.deepEqual(rows.map((s) => s.key).sort(), [...ALL_KEYS].sort());
});

test("services.tsv: ten columns, a store per row (postgresql or mongodb) and a unique host port", () => {
  const header = fs.readFileSync(servicesTsv, "utf8").split("\n").find((l) => l.startsWith("# key\t"));
  assert.ok(header, "column header line missing");
  assert.deepEqual(header.slice(2).split("\t"),
    ["key", "service_id", "profiles", "database", "schema", "app_role", "credential_var", "image_var", "host_port", "store"]);
  for (const s of services()) {
    assert.equal(s.columns, 10, `${s.key}: ${s.columns} columns`);
    assert.ok(["postgresql", "mongodb"].includes(s.store), `${s.key}: store ${s.store}`);
    if (s.store === "mongodb") assert.equal(s.schema, "-", `${s.key}: a MongoDB row has no schema`);
    assert.match(s.hostPort, /^\d{4,5}$/, `${s.key}: host port ${s.hostPort}`);
  }
  // The three open-finance data services keep their read models in MongoDB; every other row is PostgreSQL.
  assert.deepEqual(mongoRows().map((s) => s.key).sort(), [...MONGO_KEYS].sort());
  const ports = services().map((s) => s.hostPort);
  assert.equal(new Set(ports).size, ports.length, `host ports must be unique: ${ports}`);
  // 180x0 scheme: the monolith on 18000, the services from 18010 in steps of 10.
  assert.deepEqual(services().filter((s) => s.key !== "monolith").map((s) => Number(s.hostPort)).sort((a, b) => a - b),
    Array.from({ length: 15 }, (_, i) => 18010 + 10 * i));
});

test("every service in services.tsv is wired in compose with its own database, role, credential, image, profiles and port", () => {
  const doc = composeDoc();
  for (const s of services()) {
    const svc = doc.services[s.key];
    assert.ok(svc, `compose service ${s.key} missing`);
    assert.deepEqual([...svc.profiles].sort(), [...s.profiles].sort(), `${s.key} profiles`);
    const env = svc.environment;
    if (s.store === "postgresql") {
      const url = env.DB_URL ?? env.SPRING_DATASOURCE_URL;
      assert.equal(url, `jdbc:postgresql://postgres:5432/${s.database}`, `${s.key} database`);
      assert.equal(env.DB_USERNAME ?? env.SPRING_DATASOURCE_USERNAME, s.role, `${s.key} role`);
      assert.equal(env.SPRING_DATASOURCE_PASSWORD, required(s.credVar), `${s.key} credential`);
      assert.equal(env.MONGODB_URI, undefined, `${s.key} is not a MongoDB service`);
    } else {
      assert.equal(env.MONGODB_URI, `mongodb://${s.role}:${required(s.credVar)}@mongo:27017/${s.database}`, `${s.key} MongoDB`);
      for (const k of ["DB_URL", "SPRING_DATASOURCE_URL", "SPRING_DATASOURCE_PASSWORD"]) assert.equal(env[k], undefined, `${s.key}.${k}`);
    }
    assert.match(svc.image, new RegExp(`^\\$\\{${s.imageVar}:-[^}]+\\}$`));
    assert.deepEqual(svc.ports, [`127.0.0.1:${s.hostPort}:8080`], `${s.key} port`);
  }
});

test("every service waits for its own store, runs on 8080/8081 and is healthy only when its readiness group is UP", () => {
  const s = composeDoc().services;
  const loan = s["loan-lifecycle-service"];
  for (const r of services().filter((x) => x.key !== "monolith")) {
    const svc = s[r.key];
    const env = svc.environment;
    // The platform chart sets FINTECHBANKX_SERVICE_ID, but no service reads it
    // (no application*.yml or class at the r8 heads); the id lives in services.tsv.
    assert.equal(env.FINTECHBANKX_SERVICE_ID, undefined, `${r.key}: no service reads FINTECHBANKX_SERVICE_ID`);
    assert.equal(env.SERVER_PORT, "8080", r.key);
    assert.equal(env.MANAGEMENT_SERVER_PORT, "8081", r.key);
    assert.equal(svc.image, `\${${r.imageVar}:-fintechbankx/${r.key}:local}`, `${r.key} image default`);
    // Readiness on the management port (every application.yml enables the probes).
    assert.deepEqual(svc.healthcheck, loan.healthcheck, `${r.key} healthcheck`);
    if (r.store === "postgresql") {
      assert.deepEqual(svc.depends_on.postgres, { condition: "service_healthy" }, `${r.key} waits for PostgreSQL`);
      assert.equal(svc.depends_on["mongo-init"], undefined, r.key);
    } else {
      assert.deepEqual(svc.depends_on["mongo-init"], { condition: "service_completed_successfully" }, `${r.key} waits for its MongoDB user`);
      assert.equal(svc.depends_on.postgres, undefined, `${r.key} has no PostgreSQL database`);
    }
  }
  // The ten that joined in part B migrate in-process (Flyway at start-up as the
  // app role, or MongoDB indexes from the service): no one-shot of their own.
  for (const key of NEW_KEYS) assert.equal(s[`${key}-migrate`], undefined, key);
});

test("every service in services.tsv runs only the local profile and sets neither a TLS off switch nor DB_SSL_ROOT_CERT", () => {
  // The stack runs Kafka on PLAINTEXT and PostgreSQL without sslmode=verify-full.
  // The service-side TLS assertion (Kafka repo SERVICE_CLIENT_CONFIGURATION.md,
  // chart README "Service-side TLS assertion") refuses both unless the Spring
  // profile local is active. Loan and payment initiation-settlement switch it
  // off in application-local.yml (fintechbankx.tls.enforce: false); customer,
  // risk and compliance ship no local profile file and turn their guards off
  // by the profile name (StartupAssertions), compliance its runtime role guard
  // too. Never through an environment variable. DB_SSL_ROOT_CERT is what those
  // guards require while they are on; the stack never sets it.
  const doc = composeDoc();
  for (const s of services().filter((x) => x.key !== "monolith")) {
    const env = doc.services[s.key].environment;
    assert.equal(env.SPRING_PROFILES_ACTIVE, "local", `${s.key} must set SPRING_PROFILES_ACTIVE=local and no other profile`);
    for (const k of Object.keys(env)) {
      assert.doesNotMatch(k, /^FINTECHBANKX[._-]?TLS/i, `${s.key}.${k}: the off switch comes from the local profile only`);
      assert.doesNotMatch(
        k,
        /^DB[._-]?SSL[._-]?ROOT[._-]?CERT$/i,
        `${s.key}.${k}: the stack has no database CA bundle to point DB_SSL_ROOT_CERT at`,
      );
    }
  }
});

test("postgres gets the credential of every postgresql row and mongo-init that of every mongodb row, nothing else", () => {
  const s = composeDoc().services;
  const credKeys = (env) => Object.keys(env ?? {}).filter((k) => k.startsWith("FBX_DB_CRED_")).sort();
  const pg = services().filter((r) => r.store === "postgresql");
  const mongo = services().filter((r) => r.store === "mongodb");
  assert.deepEqual(credKeys(s.postgres.environment), pg.map((r) => r.credVar).sort());
  for (const r of pg) assert.equal(s.postgres.environment[r.credVar], required(r.credVar));
  assert.ok(s["mongo-init"], "mongo-init service missing");
  assert.deepEqual(credKeys(s["mongo-init"].environment), mongo.map((r) => r.credVar).sort());
  for (const r of mongo) assert.equal(s["mongo-init"].environment[r.credVar], required(r.credVar));
});

test("mongo: MongoDB 8.0 pinned by full version tag and digest, root credential from init-env, users from the re-runnable mongo-init one-shot", () => {
  const s = composeDoc().services;
  const m = s.mongo;
  assert.ok(m, "mongo service missing");
  assert.match(m.image, /^mongo:8\.0\.\d+@sha256:[a-f0-9]{64}$/, "MongoDB 8.0 pinned by version tag and sha256 digest");
  assert.deepEqual([...m.profiles].sort(), ["openfinance", "services"]);
  assert.equal(m.environment.MONGO_INITDB_ROOT_PASSWORD, required("MONGO_ROOT_CRED"));
  assert.match(String(m.environment.MONGO_INITDB_ROOT_USERNAME), /^[a-z][a-z0-9-]+$/);
  for (const p of m.ports ?? []) assert.match(String(p), /^127\.0\.0\.1:\d+:27017$/);
  // Healthy only once mongod listens on the network: the image's first-start
  // init runs a temporary mongod on 127.0.0.1 only, which must not count.
  const hc = [].concat(m.healthcheck.test).join(" ");
  assert.match(hc, /mongosh/);
  assert.match(hc, /--host mongo\b/);
  assert.match(hc, /ping/);
  const init = s["mongo-init"];
  assert.equal(init.image, m.image);
  assert.deepEqual([...init.profiles].sort(), ["openfinance", "services"]);
  assert.deepEqual(init.depends_on, { mongo: { condition: "service_healthy" } });
  assert.equal(init.restart, "no");
  assert.equal(init.ports, undefined);
  assert.equal(init.environment.MONGO_ROOT_USER, m.environment.MONGO_INITDB_ROOT_USERNAME);
  assert.equal(init.environment.MONGO_ROOT_CRED, required("MONGO_ROOT_CRED"));
  assert.equal(init.environment.FBX_SERVICES_TSV, "/fbx/services.tsv");
  assert.ok(init.volumes.includes("./services.tsv:/fbx/services.tsv:ro"));
  assert.ok(init.volumes.includes("./mongo/init:/fbx/mongo-init:ro"));
  assert.match([].concat(init.entrypoint ?? [], init.command ?? []).join(" "), /^bash \/fbx\/mongo-init\/10-service-databases\.sh$/);
  // No PostgreSQL service waits for MongoDB.
  for (const key of SERVICE_KEYS) assert.equal(s[key].depends_on.mongo, undefined, key);
});

// --- the five services: what they read at the r8 heads ------------------------

test("customer, risk and compliance migrate in a one-shot of their own image before they start; loan and initiation migrate in-process", () => {
  // At the r8 heads customer, risk and compliance only validate the Flyway
  // history (<context>.database.flyway=validate) and refuse an empty database;
  // the image migrates when its first argument is "migrate" (DatabaseMigration,
  // which adds the db-migrate profile to the active local one).
  const s = composeDoc().services;
  const migrating = Object.keys(s).filter((k) => k.endsWith("-migrate")).sort();
  assert.deepEqual(migrating, ["compliance-evidence-service-migrate", "customer-profile-kyc-service-migrate",
    "risk-decisioning-service-migrate"]);
  for (const key of ["customer-profile-kyc-service", "risk-decisioning-service", "compliance-evidence-service"]) {
    const svc = s[key];
    const job = s[`${key}-migrate`];
    assert.equal(job.image, svc.image, `${key}-migrate runs the service image`);
    assert.deepEqual(job.command, ["migrate"], `${key}-migrate`);
    assert.equal(job.entrypoint, undefined, `${key}-migrate keeps the image entrypoint`);
    assert.deepEqual([...job.profiles].sort(), [...svc.profiles].sort(), `${key}-migrate profiles`);
    assert.equal(job.restart, "no");
    assert.equal(job.ports, undefined);
    assert.equal(job.healthcheck, undefined);
    assert.deepEqual(job.depends_on, { postgres: { condition: "service_healthy" } });
    for (const k of ["SPRING_PROFILES_ACTIVE", "DB_URL", "DB_USERNAME", "SPRING_DATASOURCE_PASSWORD"]) {
      assert.equal(job.environment[k], svc.environment[k], `${key}-migrate ${k}`);
    }
    assert.equal(job.mem_limit, MEM_LIMIT, `${key}-migrate memory limit`);
    assert.deepEqual(svc.depends_on[`${key}-migrate`], { condition: "service_completed_successfully" }, `${key} waits for its migration`);
  }
});

test("loan, initiation, mandates and bulk get outbound client-credentials tokens from keycloak:8080; no service gets names it does not read", () => {
  const s = composeDoc().services;
  const callers = ["loan-lifecycle-service", "payment-initiation-settlement-service",
    "payment-recurring-mandates-service", "payment-bulk-orchestration-service"];
  const serviceId = Object.fromEntries(services().map((r) => [r.key, r.serviceId]));
  for (const key of ALL_KEYS) {
    const env = s[key].environment;
    if (callers.includes(key)) {
      // The secret realm-import gives the client of the service id (SERVICE_CLIENT_ID keeps that default).
      assert.equal(env.SERVICE_CLIENT_SECRET, required(oidcSecretVar(serviceId[key])), `${key} SERVICE_CLIENT_SECRET`);
      assert.equal(env.OIDC_TOKEN_URI, TOKEN_URI, `${key} OIDC_TOKEN_URI (the default is localhost:8180)`);
      assert.equal(env.SERVICE_CLIENT_ID, undefined, `${key}: the client id defaults to the service id`);
    } else {
      for (const k of ["SERVICE_CLIENT_SECRET", "OIDC_TOKEN_URI"]) assert.equal(env[k], undefined, `${key}.${k}: makes no outbound call`);
    }
    for (const k of Object.keys(env)) {
      assert.ok(!["OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET"].includes(k), `${key}.${k}: no service reads it (SERVICE_CLIENT_* is the client-credentials input)`);
    }
    if (SERVICE_KEYS.includes(key)) {
      for (const k of Object.keys(env)) assert.doesNotMatch(k, /^OTEL_/, `${key}.${k}: Spring Boot 3.3.6 reads no OTEL_* variable and none of the five maps one`);
    }
    if (PUBLIC_KEYS.includes(key)) {
      for (const k of Object.keys(env)) assert.doesNotMatch(k, /^OIDC_/, `${key}.${k}: no resource server`);
      assert.equal(s[key].depends_on["realm-import"], undefined, `${key} does not need Keycloak`);
      continue;
    }
    assert.equal(env.OIDC_ISSUER_URI, ISSUER, key);
    assert.equal(env.OIDC_JWK_SET_URI, JWKS, key);
    assert.deepEqual(s[key].depends_on["realm-import"], { condition: "service_completed_successfully" }, key);
  }
});

test("loan starts with the http customer-credit adapter and a ledger currency", () => {
  // application.yml: loan.customer-credit.adapter has an empty default, which
  // matches neither adapter bean, and ledger-currency has none (required by http).
  const env = composeDoc().services["loan-lifecycle-service"].environment;
  assert.equal(env.CUSTOMER_CREDIT_ADAPTER, "http");
  assert.equal(env.CUSTOMER_CREDIT_LEDGER_CURRENCY, "USD", "the currency of the customer service's parity seed");
  assert.equal(env.CUSTOMER_SERVICE_BASE_URL, "http://customer-profile-kyc-service:8080");
});

test("initiation starts with a default currency, in-memory accounts and its callees on the compose network", () => {
  const s = composeDoc().services;
  const env = s["payment-initiation-settlement-service"].environment;
  assert.equal(env.PAYMENT_DEFAULT_CURRENCY, s["loan-lifecycle-service"].environment.CUSTOMER_CREDIT_LEDGER_CURRENCY,
    "one currency for the stack");
  assert.equal(env.ACCOUNTS_ADAPTER, "in-memory", "no accounts service exists (decision D3)");
  assert.equal(env.RISK_SERVICE_BASE_URL, "http://risk-decisioning-service:8080");
  assert.equal(env.COMPLIANCE_SERVICE_BASE_URL, "http://compliance-evidence-service:8080");
  assert.equal(env.CUSTOMER_SERVICE_BASE_URL, "http://customer-profile-kyc-service:8080");
});

test("every compose-network URL a service gets names a service that each of the caller's profiles also starts", () => {
  const s = composeDoc().services;
  // The identity realm gives each caller's client an audience mapper per callee it may call.
  const clients = JSON.parse(fs.readFileSync(path.join(fixtures, "identity-service-clients.json"), "utf8")).clients;
  const idOf = Object.fromEntries(services().map((r) => [r.key, r.serviceId]));
  let edges = 0;
  for (const key of ALL_KEYS) {
    for (const [k, v] of Object.entries(s[key].environment)) {
      const m = /^https?:\/\/([a-z0-9-]+):8080(\/|$)/.exec(String(v));
      if (!m || m[1] === "keycloak") continue;
      const callee = s[m[1]];
      assert.ok(callee, `${key}.${k}: ${m[1]} is not a compose service`);
      for (const p of s[key].profiles) {
        assert.ok(callee.profiles.includes(p), `${key}.${k}: profile ${p} starts ${key} but not ${m[1]}`);
      }
      const audiences = clients.find((c) => c.clientId === idOf[key]).audiences;
      assert.ok(audiences.includes(idOf[m[1]]), `${key}.${k}: the realm client ${idOf[key]} has no audience ${idOf[m[1]]}`);
      edges++;
    }
  }
  assert.equal(edges, 6, "loan -> customer, initiation -> risk, compliance, customer, mandates and bulk -> consent");
});

test("customer links identities through the Keycloak admin API as its own realm client", () => {
  const env = composeDoc().services["customer-profile-kyc-service"].environment;
  assert.equal(env.IDENTITY_ADMIN_ENABLED, "true");
  assert.equal(env.KEYCLOAK_BASE_URL, "http://keycloak:8080");
  // The client id and realm keep their defaults (svc-cus-profile-kyc, fintechbankx);
  // its FGAP permission on /customers comes from admin-permissions, which customer waits for.
  for (const k of ["IDENTITY_ADMIN_CLIENT_ID", "KEYCLOAK_REALM"]) assert.equal(env[k], undefined, k);
  assert.deepEqual(composeDoc().services["customer-profile-kyc-service"].depends_on["admin-permissions"],
    { condition: "service_completed_successfully" });
});

test("every service with a Kafka client uses the stack's Kafka and waits for the catalog topics; products and atm have none", () => {
  // Topics are never auto-created (admin auto-create false, broker auto-create
  // off): topic-init creates them from the Kafka repo's catalog, including what
  // the ten part-B services use: evt.pay.mandate.v1, evt.pay.bulk.v1,
  // evt.pay.rtp.v1, evt.of.consent.v1, evt.of.payee.v1 (outbox relays), and the
  // consent projections' groups cg.<service id>.consent-projection.v1 with
  // their DLQs evt.of.account.dlq.v1 (retail), evt.of.corporate.dlq.v1
  // (corporate), evt.of.metadata.dlq.v1 (metadata), fixed in each application.yml.
  const s = composeDoc().services;
  for (const key of ALL_KEYS) {
    const env = s[key].environment;
    if (PUBLIC_KEYS.includes(key)) {
      for (const k of Object.keys(env)) assert.doesNotMatch(k, /^(SPRING_)?KAFKA_/, `${key}.${k}: no Kafka client`);
      assert.equal(s[key].depends_on["topic-init"], undefined, key);
      continue;
    }
    assert.equal(env.KAFKA_BOOTSTRAP_SERVERS, "kafka:9092", key);
    assert.equal(env.KAFKA_SECURITY_PROTOCOL, "PLAINTEXT", key);
    assert.deepEqual(s[key].depends_on["topic-init"], { condition: "service_completed_successfully" }, key);
  }
});

// --- the ten services of part B: what they read at the r8 heads -----------------

// The ${NAME} placeholders of each service's application.yml at its r8 head
// (mandates, bulk and rtp: open-finance-bootstrap/src/main/resources/application.yml;
// the others: src/main/resources/application.yml). application-local.yml adds
// none (it only sets fintechbankx.tls.enforce: false).
const YML_READS = {
  "payment-recurring-mandates-service":
    "ACCOUNTS_ADAPTER ACCOUNTS_SERVICE_BASE_URL ACCOUNTS_SERVICE_PATH CONSENT_ADAPTER " +
    "CONSENT_SERVICE_BASE_URL DB_MIGRATION_PASSWORD DB_MIGRATION_USERNAME DB_POOL_MAX DB_POOL_MIN_IDLE " +
    "DB_URL DB_USERNAME DPOP_REQUIRED KAFKA_BOOTSTRAP_SERVERS KAFKA_SECURITY_PROTOCOL " +
    "MANDATES_LIMIT_PERIOD_ZONE METRICS_TAG_APP METRICS_TAG_SQUAD OIDC_AUDIENCE OIDC_ISSUER_URI " +
    "OIDC_JWK_SET_URI OIDC_TOKEN_URI OTEL_EXPORTER_OTLP_TRACES_ENDPOINT OUTBOX_RELAY_ENABLED " +
    "SERVICE_CLIENT_ID SERVICE_CLIENT_SECRET TRACING_SAMPLING_PROBABILITY",
  "payment-bulk-orchestration-service":
    "BULK_PROCESSING_BATCH_SIZE BULK_PROCESSING_ENABLED CONSENT_ADAPTER CONSENT_SERVICE_BASE_URL " +
    "DB_POOL_MAX DB_POOL_MIN_IDLE DB_URL DB_USERNAME DPOP_REQUIRED KAFKA_BOOTSTRAP_SERVERS " +
    "KAFKA_SECURITY_PROTOCOL METRICS_TAG_APP METRICS_TAG_SQUAD OIDC_AUDIENCE OIDC_ISSUER_URI " +
    "OIDC_JWK_SET_URI OIDC_TOKEN_URI OTEL_EXPORTER_OTLP_TRACES_ENDPOINT OUTBOX_RELAY_ENABLED " +
    "SERVICE_CLIENT_ID SERVICE_CLIENT_SECRET TRACING_SAMPLING_PROBABILITY",
  "payment-request-to-pay-service":
    "DB_MIGRATION_PASSWORD DB_MIGRATION_USERNAME DB_POOL_MAX DB_POOL_MIN_IDLE DB_URL DB_USERNAME " +
    "KAFKA_BOOTSTRAP_SERVERS KAFKA_SECURITY_PROTOCOL METRICS_TAG_APP METRICS_TAG_SQUAD OIDC_AUDIENCE " +
    "OIDC_ISSUER_URI OIDC_JWK_SET_URI OTEL_EXPORTER_OTLP_TRACES_ENDPOINT OUTBOX_RELAY_ENABLED " +
    "PAY_REQUEST_CACHE_TTL TPP_REQUIRED_SCOPE TRACING_SAMPLING_PROBABILITY",
  "consent-authorization-service":
    "DATABASE_CA_BUNDLE DB_POOL_MAX DB_POOL_MIN_IDLE DB_RUNTIME_ROLE DB_URL DB_USERNAME " +
    "DPOP_PUBLIC_BASE_URL DPOP_REPLAY_STORE FLYWAY_PASSWORD FLYWAY_USER KAFKA_BOOTSTRAP_SERVERS " +
    "KAFKA_SECURITY_PROTOCOL METRICS_APP_TAG METRICS_SQUAD_TAG OIDC_AUDIENCE OIDC_ISSUER_URI " +
    "OIDC_JWK_SET_URI OIDC_PSU_ID_CLAIM OPENFINANCE_CA_ACCESS_TOKEN_TTL OPENFINANCE_CA_AUTH_CODE_TTL " +
    "OPENFINANCE_CA_REFRESH_TOKEN_TTL OPENFINANCE_CA_SOFTHSM_ENABLED " +
    "OPENFINANCE_CA_SOFTHSM_FALLBACK_TO_JDK OPENFINANCE_CA_SOFTHSM_LIBRARY_PATH " +
    "OPENFINANCE_CA_SOFTHSM_SLOT_LIST_INDEX OPENFINANCE_CA_SOFTHSM_TOKEN_LABEL " +
    "OPENFINANCE_CONSENT_ACCOUNT_DIRECTORY_URL OPENFINANCE_CONSENT_ACCOUNT_OWNERSHIP_MODE " +
    "OPENFINANCE_CONSENT_EXPIRY_SWEEP_ENABLED OPENFINANCE_CONSENT_EXPIRY_SWEEP_INTERVAL " +
    "OPENFINANCE_INTERNAL_ACCESS_TOKEN_TTL OPENFINANCE_INTERNAL_ALLOWED_CLOCK_SKEW " +
    "OPENFINANCE_INTERNAL_AUDIENCE OPENFINANCE_INTERNAL_FAILED_ATTEMPT_WINDOW OPENFINANCE_INTERNAL_ISSUER " +
    "OPENFINANCE_INTERNAL_JWT_HMAC_SECRET OPENFINANCE_INTERNAL_LOCK_DURATION " +
    "OPENFINANCE_INTERNAL_MAX_FAILED_ATTEMPTS OPENFINANCE_INTERNAL_PASSWORD OPENFINANCE_INTERNAL_USERNAME " +
    "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT OUTBOX_RELAY_ENABLED SPRING_FLYWAY_ENABLED " +
    "TRACING_SAMPLING_PROBABILITY",
  "payee-verification-service":
    "COP_CLOSE_MATCH_THRESHOLD COP_DIRECTORY_CACHE_TTL DATABASE_CA_BUNDLE DB_POOL_MAX DB_POOL_MIN_IDLE " +
    "DB_URL DB_USERNAME DPOP_PUBLIC_BASE_URL FLYWAY_PASSWORD FLYWAY_USER KAFKA_BOOTSTRAP_SERVERS " +
    "KAFKA_SECURITY_PROTOCOL METRICS_APP_TAG METRICS_SQUAD_TAG OIDC_AUDIENCE OIDC_ISSUER_URI " +
    "OIDC_JWK_SET_URI OTEL_EXPORTER_OTLP_TRACES_ENDPOINT OUTBOX_RELAY_ENABLED " +
    "PAYEE_DIRECTORY_SEED_ENABLED TRACING_ENABLED TRACING_SAMPLING_PROBABILITY",
  "personal-financial-data-service":
    "CONSENT_PROJECTION_CONCURRENCY CONSENT_PROJECTION_ENABLED DPOP_PUBLIC_BASE_URL " +
    "KAFKA_BOOTSTRAP_SERVERS KAFKA_SECURITY_PROTOCOL MONGODB_URI OIDC_AUDIENCE OIDC_ISSUER_URI " +
    "OIDC_JWK_SET_URI OPENFINANCE_PFD_CACHE_KEY_PREFIX OPENFINANCE_PFD_CACHE_MODE " +
    "OPENFINANCE_PFD_CACHE_TTL OPENFINANCE_PFD_DPOP_CLOCK_SKEW OPENFINANCE_PFD_DPOP_MAX_PROOF_AGE " +
    "OPENFINANCE_PFD_JWT_SECRET OPENFINANCE_PFD_PERSISTENCE_MODE OTEL_EXPORTER_OTLP_TRACES_ENDPOINT " +
    "REDIS_URL",
  "business-financial-data-service":
    "CONSENT_PROJECTION_ENABLED DPOP_PUBLIC_BASE_URL KAFKA_BOOTSTRAP_SERVERS KAFKA_LISTENER_CONCURRENCY " +
    "KAFKA_SECURITY_PROTOCOL MONGODB_URI OIDC_AUDIENCE OIDC_ISSUER_URI OIDC_JWK_SET_URI " +
    "OPENFINANCE_BFD_CACHE_KEY_PREFIX OPENFINANCE_BFD_CACHE_MODE OPENFINANCE_BFD_CACHE_TTL " +
    "OPENFINANCE_BFD_ETAG_CACHE_TTL OPENFINANCE_BFD_PERSISTENCE_MODE OTEL_EXPORTER_OTLP_TRACES_ENDPOINT " +
    "REDIS_URL",
  "banking-metadata-service":
    "CONSENT_PROJECTION_ENABLED DPOP_PUBLIC_BASE_URL KAFKA_BOOTSTRAP_SERVERS KAFKA_SECURITY_PROTOCOL " +
    "MONGODB_URI OIDC_AUDIENCE OIDC_ISSUER_URI OIDC_JWK_SET_URI OIDC_PSU_CLAIM " +
    "OPENFINANCE_BM_CACHE_KEY_PREFIX OPENFINANCE_BM_CACHE_MODE OPENFINANCE_BM_CACHE_TTL " +
    "OPENFINANCE_BM_DPOP_CLOCK_SKEW OPENFINANCE_BM_DPOP_MAX_PROOF_AGE OPENFINANCE_BM_MONGO_ENSURE_INDEXES " +
    "OPENFINANCE_BM_PERSISTENCE_MODE OTEL_EXPORTER_OTLP_ENDPOINT REDIS_URL",
  "open-products-catalog-service":
    "DB_POOL_MAX DB_POOL_MIN_IDLE DB_URL DB_USERNAME FLYWAY_PASSWORD FLYWAY_USER " +
    "OPEN_PRODUCTS_HISTORY_GUARD_CHECK OPEN_PRODUCTS_MIGRATE_ONLY OPEN_PRODUCTS_SEED_ENABLED " +
    "OPEN_PRODUCTS_SNAPSHOT_REFRESH OTEL_EXPORTER_OTLP_TRACES_ENDPOINT TRACING_ENABLED " +
    "TRACING_SAMPLING_PROBABILITY",
  "atm-directory-service":
    "ATM_DIRECTORY_SEED_ENABLED ATM_DIRECTORY_SNAPSHOT_MAX_AGE ATM_DIRECTORY_SNAPSHOT_REFRESH " +
    "DATABASE_CA_BUNDLE DB_POOL_MAX DB_POOL_MIN_IDLE DB_URL DB_USERNAME FLYWAY_PASSWORD FLYWAY_URL " +
    "FLYWAY_USER"
};
// Names Spring Boot 3.3.6 binds by relaxed binding: the profile, the two
// ports, the datasource credential and management.tracing.enabled (which only
// does something with a tracing bridge; the tracing test below checks where).
const BOOT_NAMES = ["SPRING_PROFILES_ACTIVE", "SERVER_PORT", "MANAGEMENT_SERVER_PORT", "SPRING_DATASOURCE_PASSWORD",
  "MANAGEMENT_TRACING_ENABLED"];

test("the ten part-B services get only names their application.yml or Spring Boot reads", () => {
  const s = composeDoc().services;
  assert.deepEqual(Object.keys(YML_READS).sort(), [...NEW_KEYS].sort());
  for (const key of NEW_KEYS) {
    const reads = new Set([...YML_READS[key].split(" "), ...BOOT_NAMES]);
    for (const k of Object.keys(s[key].environment)) assert.ok(reads.has(k), `${key}.${k}: not read by the service`);
    assert.equal(s[key].environment.SPRING_PROFILES_ACTIVE, "local", key);
  }
});

// The short names the README uses for the 15 services.
const SHORT = {
  loan: "loan-lifecycle-service", initiation: "payment-initiation-settlement-service",
  customer: "customer-profile-kyc-service", risk: "risk-decisioning-service", compliance: "compliance-evidence-service",
  mandates: "payment-recurring-mandates-service", bulk: "payment-bulk-orchestration-service",
  "request-to-pay": "payment-request-to-pay-service", consent: "consent-authorization-service",
  payee: "payee-verification-service", retail: "personal-financial-data-service",
  corporate: "business-financial-data-service", metadata: "banking-metadata-service",
  products: "open-products-catalog-service", atm: "atm-directory-service"
};
const shortList = (text) => text.trim().split(/,\s*(?:and\s+)?|\s+and\s+/).map((n) => {
  const key = SHORT[n.trim().toLowerCase()];
  assert.ok(key, `README names an unknown service: ${n}`);
  return key;
}).sort();

test("README: of the ten part-B services, the PostgreSQL ones run Flyway and five have an outbox relay", () => {
  // Retail, corporate and metadata keep their data in MongoDB: no Flyway (they
  // create their indexes at start-up). Only the five whose application.yml
  // reads OUTBOX_RELAY_ENABLED have a relay; retail, corporate, metadata,
  // products and atm publish nothing.
  const readme = fs.readFileSync(path.join(composeDir, "README.md"), "utf8").replace(/\s+/g, " ");
  const store = Object.fromEntries(services().map((r) => [r.key, r.store]));
  const flyway = NEW_KEYS.filter((k) => store[k] === "postgresql").sort();
  const relay = NEW_KEYS.filter((k) => YML_READS[k].split(" ").includes("OUTBOX_RELAY_ENABLED")).sort();
  assert.doesNotMatch(readme, /All ten above run Flyway/, "the MongoDB services have no Flyway");
  const pg = /The seven PostgreSQL ones \(([^)]+)\) run Flyway in-process/.exec(readme);
  assert.ok(pg, "README names the part-B services that run Flyway");
  assert.deepEqual(shortList(pg[1]), flyway);
  const mongo = /([A-Za-z, -]+?) use MongoDB, have no Flyway/.exec(readme);
  assert.ok(mongo, "README names the part-B services without Flyway");
  assert.deepEqual(shortList(mongo[1]), [...MONGO_KEYS].sort());
  const withRelay = /Outbox relays \(`OUTBOX_RELAY_ENABLED`, default false\) exist in ([^;.]+)[;.]/.exec(readme);
  assert.ok(withRelay, "README names the part-B services with an outbox relay");
  assert.deepEqual(shortList(withRelay[1]), relay);
  const without = /([A-Za-z, -]+?) have no outbox relay/.exec(readme);
  assert.ok(without, "README names the part-B services without a relay");
  assert.deepEqual(shortList(without[1]), NEW_KEYS.filter((k) => !relay.includes(k)).sort());
});

test("profiles: openfinance starts the seven open-finance services and MongoDB, payments adds mandates, bulk, rtp and consent (D2), services all 15", () => {
  const s = composeDoc().services;
  const members = (p) => Object.keys(s).filter((k) => (s[k].profiles ?? []).includes(p)).sort();
  const svc = (p) => members(p).filter((k) => ALL_KEYS.includes(k));
  assert.deepEqual(svc("openfinance"), [...OPENFINANCE_KEYS].sort());
  assert.deepEqual(members("openfinance").filter((k) => !ALL_KEYS.includes(k)), ["mongo", "mongo-init"]);
  assert.deepEqual(svc("payments"), ["payment-initiation-settlement-service", "customer-profile-kyc-service",
    "risk-decisioning-service", "compliance-evidence-service", ...PAYMENT_KEYS, "consent-authorization-service"].sort());
  assert.deepEqual(svc("services"), [...ALL_KEYS].sort());
  assert.deepEqual(members("services").filter((k) => !ALL_KEYS.includes(k) && !k.endsWith("-migrate")), ["mongo", "mongo-init"]);
  // unchanged by part B
  assert.deepEqual(svc("lending"), ["customer-profile-kyc-service", "loan-lifecycle-service"]);
  assert.deepEqual(svc("customer"), ["customer-profile-kyc-service"]);
  assert.deepEqual(svc("riskcompliance"), ["compliance-evidence-service", "risk-decisioning-service"]);
  // MongoDB only where a mongodb row runs; no Redis outside the monolith (D8).
  for (const p of ["lending", "payments", "customer", "riskcompliance"]) assert.ok(!members(p).includes("mongo"), p);
  assert.deepEqual(s.redis.profiles, ["monolith"]);
  // Every dependency a service has is started by each of its profiles, or optional.
  for (const key of ALL_KEYS) {
    for (const [dep, cond] of Object.entries(s[key].depends_on ?? {})) {
      if (cond.required === false || !s[dep].profiles) continue;
      for (const p of s[key].profiles) assert.ok(s[dep].profiles.includes(p), `${key}: profile ${p} does not start ${dep}`);
    }
  }
});

test("mandates and bulk read consents from consent-authorization-service; mandates uses in-memory accounts (D3)", () => {
  const s = composeDoc().services;
  for (const key of ["payment-recurring-mandates-service", "payment-bulk-orchestration-service"]) {
    const env = s[key].environment;
    // CONSENT_ADAPTER keeps its default (http); the default URL is a cluster DNS name.
    assert.equal(env.CONSENT_SERVICE_BASE_URL, "http://consent-authorization-service:8080", key);
    assert.equal(env.CONSENT_ADAPTER, undefined, key);
  }
  const mandates = s["payment-recurring-mandates-service"].environment;
  assert.equal(mandates.ACCOUNTS_ADAPTER, "in-memory", "no accounts service exists (decision D3)");
  assert.equal(mandates.ACCOUNTS_SERVICE_BASE_URL, undefined);
  // consent's caller allow-list keeps its default (bulk and mandates).
  assert.equal(s["consent-authorization-service"].environment.OPENFINANCE_CONSENT_SERVICE_CALLERS, undefined);
});

test("outbox relays: consent publishes evt.of.consent.v1 for the three projections (D4); the others keep the default off", () => {
  const s = composeDoc().services;
  assert.equal(s["consent-authorization-service"].environment.OUTBOX_RELAY_ENABLED, "true");
  for (const key of ALL_KEYS.filter((k) => k !== "consent-authorization-service")) {
    assert.equal(s[key].environment.OUTBOX_RELAY_ENABLED, undefined, `${key}: relay default (false) unless service-env turns it on`);
  }
});

test("DPoP: consent, payee and the three data services check htu against http://127.0.0.1:<host port> (D5)", () => {
  // They build htu from DPOP_PUBLIC_BASE_URL + request path (forward-headers
  // strategy none); payee refuses to start without it, the others default to
  // localhost:8080. Mandates, bulk and rtp take htu from the request URL.
  const s = composeDoc().services;
  const dpop = ["consent-authorization-service", "payee-verification-service", ...MONGO_KEYS];
  assert.equal(services().filter((r) => dpop.includes(r.key)).length, dpop.length, "all five are in services.tsv");
  for (const r of services().filter((x) => x.key !== "monolith")) {
    const v = s[r.key].environment.DPOP_PUBLIC_BASE_URL;
    if (dpop.includes(r.key)) assert.equal(v, `http://127.0.0.1:${r.hostPort}`, r.key);
    else assert.equal(v, undefined, r.key);
  }
});

test("sample data seeding is off for payee, products and atm (D6) and only these names switch it", () => {
  const s = composeDoc().services;
  assert.equal(s["payee-verification-service"].environment.PAYEE_DIRECTORY_SEED_ENABLED, "false");
  assert.equal(s["open-products-catalog-service"].environment.OPEN_PRODUCTS_SEED_ENABLED, "false");
  assert.equal(s["atm-directory-service"].environment.ATM_DIRECTORY_SEED_ENABLED, "false");
});

test("MongoDB services: MongoDB persistence, in-memory cache and DPoP replay store, no Redis (D8)", () => {
  const s = composeDoc().services;
  const mode = { "personal-financial-data-service": "PFD", "business-financial-data-service": "BFD", "banking-metadata-service": "BM" };
  for (const key of MONGO_KEYS) {
    const env = s[key].environment;
    assert.equal(env[`OPENFINANCE_${mode[key]}_CACHE_MODE`], "inmemory", key);
    // persistence keeps its default (mongodb): the in-memory adapters are test code only
    assert.equal(env[`OPENFINANCE_${mode[key]}_PERSISTENCE_MODE`], undefined, key);
    assert.equal(env.REDIS_URL, undefined, key);
    assert.equal(s[key].depends_on.redis, undefined, key);
    // the consent projection consumer stays on (default true)
    assert.equal(env.CONSENT_PROJECTION_ENABLED, undefined, key);
  }
  // D9: metadata's database is the runbook name, not the application.yml default banking_metadata_local.
  assert.match(s["banking-metadata-service"].environment.MONGODB_URI, /@mongo:27017\/db_of_banking_metadata_local$/);
});

test("tracing: off unless FBX_TRACING_ENABLED, switched only where a tracing bridge exists; OTLP exporters send to the collector", () => {
  // management.tracing.enabled only gates Spring Boot 3.3.6's tracing
  // auto-configurations, and each of those needs micrometer-tracing (or a
  // bridge) on the classpath. At the r8 heads micrometer-tracing-bridge-otel
  // ships in loan (no OTLP exporter) and in the eight below, which also ship
  // the OTLP exporter and map OTEL_EXPORTER_OTLP_TRACES_ENDPOINT (defaults:
  // cluster DNS or localhost). Initiation, customer, risk, compliance,
  // metadata and atm have no bridge (spring-boot-starter-actuator alone brings
  // micrometer-observation, not micrometer-tracing), so they get no tracing
  // setting at all. Metadata maps OTEL_EXPORTER_OTLP_ENDPOINT but has nothing
  // that exports.
  const s = composeDoc().services;
  const exporting = [...PAYMENT_KEYS, "consent-authorization-service", "payee-verification-service",
    "personal-financial-data-service", "business-financial-data-service", "open-products-catalog-service"];
  const bridged = ["loan-lifecycle-service", ...exporting];
  for (const key of ALL_KEYS) {
    const env = s[key].environment;
    if (bridged.includes(key)) {
      assert.equal(env.MANAGEMENT_TRACING_ENABLED, "${FBX_TRACING_ENABLED:-false}", key);
    } else {
      for (const k of Object.keys(env)) assert.doesNotMatch(k, /^(MANAGEMENT_TRACING|TRACING_)/, `${key}.${k}: no tracing bridge, the setting does nothing`);
    }
    if (exporting.includes(key)) {
      assert.equal(env.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT, COLLECTOR_TRACES, key);
    } else {
      for (const k of Object.keys(env)) assert.doesNotMatch(k, /^OTEL_/, `${key}.${k}: no OTLP exporter`);
    }
  }
});

test("fbx-local.sh down and reset cover every compose profile", () => {
  const script = fs.readFileSync(path.join(composeDir, "fbx-local.sh"), "utf8");
  const listed = /^all_profiles="([^"]*)"$/m.exec(script)?.[1].split(/\s+/).filter(Boolean).sort();
  const used = [...new Set(Object.values(composeDoc().services).flatMap((x) => x.profiles ?? []))].sort();
  assert.deepEqual(listed, used);
});

test("every service container has a memory limit (decision D11)", () => {
  const s = composeDoc().services;
  for (const r of services().filter((x) => x.key !== "monolith")) assert.equal(s[r.key].mem_limit, MEM_LIMIT, r.key);
});

test("compose commits no credentials and pins every image", () => {
  const doc = composeDoc();
  let urlCredentials = 0;
  for (const [name, svc] of Object.entries(doc.services)) {
    const image = svc.image.replace(/^\$\{[A-Z0-9_]+:-([^}]+)\}$/, "$1");
    assert.match(image, /(:[\w.-]+|@sha256:[a-f0-9]{64})$/, `${name} image must be pinned: ${svc.image}`);
    assert.doesNotMatch(image, /:latest$/, `${name} uses latest`);
    for (const [k, v] of Object.entries(svc.environment ?? {})) {
      // CRED but not CREDIT (loan's CUSTOMER_CREDIT_* settings are not credentials).
      if (/PASSWORD|SECRET|CRED(?!IT)/i.test(k)) {
        assert.match(String(v), /^\$\{[A-Z0-9_]+:\?[^}]*\}$/, `${name}.${k} must come from the generated .env without a default`);
      }
      // A credential inside a URL (MONGODB_URI) also comes only from the generated .env.
      // (the ${VAR:?message} form has spaces in its message, so the credential may too)
      const userinfo = /:\/\/[^/@\s:]+:([^@]+)@/.exec(String(v));
      if (userinfo) {
        assert.match(userinfo[1], /^\$\{[A-Z0-9_]+:\?[^}]*\}$/, `${name}.${k}: URL credential must come from the generated .env`);
        urlCredentials++;
      }
    }
    for (const p of svc.ports ?? []) assert.match(String(p), /^127\.0\.0\.1:/, `${name} port ${p} must bind to localhost`);
  }
  assert.equal(urlCredentials, mongoRows().length, "every MONGODB_URI credential was checked");
  const ignored = fs.readFileSync(path.join(repo, ".gitignore"), "utf8");
  for (const p of ["compose/.env", "compose/realm.env", "compose/.cache/"]) assert.ok(ignored.includes(p), `${p} not git-ignored`);
  const tracked = execFileSync("git", ["ls-files", "compose"], { cwd: repo, encoding: "utf8" });
  assert.doesNotMatch(tracked, /(^|\/)(\.env|realm\.env)$/m);
});

test("core stack: postgres 16, single-broker KRaft kafka with catalog topics, keycloak + realm import", () => {
  const s = composeDoc().services;
  assert.match(s.postgres.image, /^postgres:16\./);
  assert.equal(s.kafka.environment.KAFKA_PROCESS_ROLES, "broker,controller");
  assert.equal(s.kafka.environment.KAFKA_AUTO_CREATE_TOPICS_ENABLE, "false");
  assert.ok(!("zookeeper" in s), "no ZooKeeper");
  assert.equal(s["topic-init"].environment.REPLICATION_FACTOR, "1");
  assert.ok(s["topic-init"].volumes.some((v) => v.includes(".cache/kafka")));
  assert.match(s.keycloak.image, /^quay\.io\/keycloak\/keycloak:26\./);
  assert.match(s["realm-import"].image, /keycloak-config-cli:.+@sha256:/);
  assert.ok(s["realm-import"].env_file.includes("realm.env"));
  assert.ok(s["realm-import"].volumes.some((v) => v.includes(".cache/identity")));
  for (const o of ["otel-collector", "jaeger"]) assert.deepEqual(s[o].profiles, ["observability"]);
  assert.ok(s.monolith.profiles.includes("monolith"));
});

test("admin-permissions runs the identity repo's FGAP step after realm-import; the customer service waits for it", () => {
  const s = composeDoc().services;
  const ap = s["admin-permissions"];
  assert.ok(ap, "admin-permissions service missing");
  assert.equal(ap.profiles, undefined, "core stack, every profile");
  assert.match(ap.image, /^docker\.io\/library\/node:22\.[\w.-]+@sha256:[a-f0-9]{64}$/);
  assert.deepEqual(ap.depends_on, { "realm-import": { condition: "service_completed_successfully" } });
  assert.equal(ap.restart, "no");
  const env = ap.environment;
  assert.equal(env.KEYCLOAK_URL, "http://keycloak:8080");
  assert.equal(env.KEYCLOAK_LOGINREALM, "master");
  assert.equal(env.KEYCLOAK_GRANTTYPE, "password");
  assert.equal(env.KEYCLOAK_USER, "${KC_ADMIN_USER:?run compose/fbx-local.sh init}");
  assert.equal(env.KEYCLOAK_PASSWORD, "${KC_ADMIN_CRED:?run compose/fbx-local.sh init}");
  assert.equal(ap.env_file, undefined, "only the admin login, not every realm secret");
  assert.ok(ap.volumes.includes("./.cache/identity:/config:ro"));
  assert.ok(ap.volumes.includes("./.cache/identity-admin:/opt/fbx:ro"));
  const cmd = [].concat(ap.command ?? [], ap.entrypoint ?? []).join(" ");
  assert.match(cmd, /node \/opt\/fbx\/apply-admin-permissions\.mjs --spec \/opt\/fbx\/admin-permissions\.json --realm \/config\/fintechbankx-realm\.json/);
  assert.deepEqual(s["customer-profile-kyc-service"].depends_on["admin-permissions"], { condition: "service_completed_successfully" });
});

test("docker compose config validates every profile with a generated env", { skip: !dockerCompose && "docker compose not available" }, () => {
  const { out } = generate();
  const used = [...new Set(Object.values(composeDoc().services).flatMap((x) => x.profiles ?? []))].filter((p) => p !== "parity-fixtures");
  assert.ok(used.includes("openfinance"), "openfinance profile");
  for (const profile of ["", ...used]) {
    const args = ["compose", "--project-directory", composeDir, "--env-file", path.join(out, ".env"), "-f", composeFile];
    if (profile) args.push("--profile", profile);
    const res = run("docker", [...args, "config", "-q"], { env: { ...process.env, FBX_REALM_ENV_FILE: path.join(out, "realm.env") } });
    assert.equal(res.status, 0, `profile ${profile || "core"}: ${res.stderr}`);
  }
});

test("docker compose resolves the openfinance and services profiles to the expected containers", { skip: !dockerCompose && "docker compose not available" }, () => {
  const { out } = generate();
  const core = ["admin-permissions", "kafka", "keycloak", "postgres", "realm-import", "topic-init"];
  const migrate = ["compliance-evidence-service-migrate", "customer-profile-kyc-service-migrate", "risk-decisioning-service-migrate"];
  const expected = {
    openfinance: [...core, "mongo", "mongo-init", ...OPENFINANCE_KEYS],
    services: [...core, "mongo", "mongo-init", ...ALL_KEYS, ...migrate]
  };
  for (const [profile, want] of Object.entries(expected)) {
    const res = run("docker", ["compose", "--project-directory", composeDir, "--env-file", path.join(out, ".env"), "-f", composeFile,
      "--profile", profile, "config", "--services"], { env: { ...process.env, FBX_REALM_ENV_FILE: path.join(out, "realm.env") } });
    assert.equal(res.status, 0, res.stderr);
    assert.deepEqual(res.stdout.trim().split("\n").sort(), [...want].sort(), profile);
  }
});

test("fbx-local.sh help names every profile it brings down", () => {
  const script = path.join(composeDir, "fbx-local.sh");
  const res = run("bash", [script, "help"]);
  assert.equal(res.status, 0, res.stderr);
  const listed = /^all_profiles="([^"]*)"$/m.exec(fs.readFileSync(script, "utf8"))[1].split(/\s+/).filter(Boolean);
  for (const p of listed) assert.match(res.stdout, new RegExp(`\\b${p}\\b`), p);
  assert.match(res.stdout.replace(/\n# ?/g, " "), /openfinance starts the seven open-finance services/);
  assert.match(res.stdout.replace(/\n# ?/g, " "), /services starts all 15 services/);
});

test("docker compose config fails without the generated env", { skip: !dockerCompose && "docker compose not available" }, () => {
  const empty = path.join(tmp(), "empty.env");
  fs.writeFileSync(empty, "");
  const res = run("docker", ["compose", "--project-directory", composeDir, "--env-file", empty, "-f", composeFile, "config", "-q"]);
  assert.notEqual(res.status, 0);
  assert.match(res.stderr, /fbx-local\.sh init/);
});

// --- postgres init ------------------------------------------------------------

function localPostgres() {
  // Uses FBX_TEST_PGHOST/PGPORT/PGUSER/PGPASSWORD (CI service container) or
  // local PostgreSQL 16 binaries run as the postgres OS user.
  if (process.env.FBX_TEST_PGHOST) {
    return { host: process.env.FBX_TEST_PGHOST, port: process.env.FBX_TEST_PGPORT ?? "5432",
      user: process.env.FBX_TEST_PGUSER ?? "postgres", cred: process.env.FBX_TEST_PGPASSWORD ?? "", stop() {} };
  }
  const bin = "/usr/lib/postgresql/16/bin";
  if (!fs.existsSync(`${bin}/initdb`)) return null;
  const asUser = process.getuid && process.getuid() === 0 ? ["runuser", "-u", "postgres", "--"] : [];
  if (asUser.length && run("id", ["postgres"]).status !== 0) return null;
  // Directly in the temp directory, not under tmpRoot: the postgres user has to reach it.
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "fbx-pg-"));
  const remove = () => fs.rmSync(dir, { recursive: true, force: true });
  fs.chmodSync(dir, 0o777);
  const data = path.join(dir, "data");
  const port = String(20000 + Math.floor(Math.random() * 20000));
  const sh = (args) => run(asUser[0] ?? args[0], asUser.length ? [...asUser.slice(1), ...args] : args.slice(1));
  if (sh([`${bin}/initdb`, "-D", data, "-U", "postgres", "-A", "trust"]).status !== 0) return remove(), null;
  if (sh([`${bin}/pg_ctl`, "-D", data, "-l", path.join(dir, "server.log"), "-o", `-p ${port} -k ${dir} -c listen_addresses=''`, "-w", "start"]).status !== 0) return remove(), null;
  return {
    host: dir, port, user: "postgres", cred: "",
    stop: () => {
      sh([`${bin}/pg_ctl`, "-D", data, "-m", "immediate", "stop"]);
      remove();
    }
  };
}

const pg = localPostgres();
after(() => pg?.stop());

test("postgres init skips mongodb rows and fails on a row of unknown store (no server needed)", () => {
  const psql = recordingStub("psql");
  const file = servicesWithMongo();
  const creds = Object.fromEntries(postgresRows().map((r) => [r.credVar, "x"]));
  // The MongoDB rows' credentials are deliberately not set: postgres never gets them.
  let res = run("bash", [pgInit], { env: { ...process.env, ...creds, FBX_SERVICES_TSV: file, PATH: `${psql.dir}:${process.env.PATH}` } });
  assert.equal(res.status, 0, res.stderr);
  const touched = psql.calls().map((c) => c.args.join(" "));
  assert.ok(allMongoRows().length >= 5, "the registry's MongoDB rows and the fixtures");
  for (const r of allMongoRows()) assert.ok(!touched.some((a) => a.includes(r[3]) || a.includes(r[5])), `${r[0]} reached psql`);
  for (const r of postgresRows()) assert.ok(touched.some((a) => a.includes(`db=${r.database}`)), `${r.key} not created`);
  const bad = path.join(tmp(), "services.tsv");
  fs.writeFileSync(bad, fs.readFileSync(file, "utf8").replace(/\tmongodb$/m, "\tcassandra"));
  res = run("bash", [pgInit], { env: { ...process.env, ...creds, FBX_SERVICES_TSV: bad, PATH: `${psql.dir}:${process.env.PATH}` } });
  assert.notEqual(res.status, 0);
  assert.match(res.stderr, /unknown store 'cassandra'/);
});

test("postgres init creates one database and schema per service and isolates the roles", { skip: !pg && "no PostgreSQL available" }, () => {
  {
    const { out } = generate();
    const env = parseEnv(path.join(out, ".env"));
    // The registry plus MongoDB rows: those get no database here and need no credential.
    const pgEnv = { ...process.env, ...env, FBX_SERVICES_TSV: servicesWithMongo(),
      PGHOST: pg.host, PGPORT: pg.port, PGUSER: pg.user, PGPASSWORD: pg.cred, PGDATABASE: "postgres" };
    let res = run("bash", [pgInit], { env: pgEnv });
    assert.equal(res.status, 0, res.stderr);
    res = run("bash", [pgInit], { env: pgEnv });
    assert.equal(res.status, 0, `init must be re-runnable: ${res.stderr}`);
    const q = (sql, extra = {}) => run("psql", ["-X", "-At", "-v", "ON_ERROR_STOP=1", "-c", sql], { env: { ...pgEnv, ...extra } });
    const rows = postgresRows();
    for (const s of rows) {
      const asSvc = { PGUSER: s.role, PGPASSWORD: env[s.credVar], PGDATABASE: s.database };
      // A service owns its schema; the monolith keeps public, owned by pg_database_owner (= its role).
      const sql = s.schema === "public"
        ? "select current_database() || ':' || has_schema_privilege(current_user, 'public', 'CREATE')::int"
        : `select current_database() || ':' || count(*) from information_schema.schemata where schema_name = '${s.schema}' and schema_owner = '${s.role}'`;
      res = q(sql, asSvc);
      assert.equal(res.stdout.trim(), `${s.database}:1`, `${s.key}: ${res.stderr}`);
      const other = rows.find((r) => r.database !== s.database && r.schema !== "public");
      res = q("select 1", { ...asSvc, PGDATABASE: other.database });
      assert.notEqual(res.status, 0, `${s.role} must not connect to ${other.database}`);
    }
    for (const r of allMongoRows()) {
      res = q(`select count(*) from pg_database where datname = '${r[3]}'`);
      assert.equal(res.stdout.trim(), "0", `${r[0]}: no PostgreSQL database for a mongodb row`);
    }
  }
});

// --- SQL fixtures (post-boot seed per service) ----------------------------------

function sqlFixtureRun(lines, { env, baseDir, check = false, servicesFile = servicesTsv }) {
  const list = path.join(tmp(), "sql-fixtures.txt");
  fs.writeFileSync(list, lines.join("\n") + "\n");
  const args = [sqlFixtures, "--env-file", env, "--services", servicesFile, "--base-dir", baseDir, "--fixtures", list];
  if (check) args.push("--check");
  return run("bash", args, { env: { ...process.env, FBX_PG_HOST: pg?.host ?? "", FBX_PG_PORT: pg?.port ?? "" } });
}

test("sql fixtures: unknown service, escaping paths and missing files are rejected before running", () => {
  const { out } = generate();
  const base = tmp();
  fs.mkdirSync(path.join(base, "db", "fixtures"), { recursive: true });
  fs.writeFileSync(path.join(base, "db", "fixtures", "ok.sql"), "select 1;\n");
  for (const [line, why] of [
    ["svc-unknown=db/fixtures/ok.sql", /not in services\.tsv/],
    ["customer-profile-kyc-service=../outside.sql", /inside the caller workspace/],
    ["customer-profile-kyc-service=/etc/passwd", /relative/],
    ["customer-profile-kyc-service=db/fixtures/missing.sql", /not found/],
    ["customer-profile-kyc-service db/fixtures/ok.sql", /<service>=<path>/]
  ]) {
    const res = sqlFixtureRun([line], { env: path.join(out, ".env"), baseDir: base, check: true });
    assert.notEqual(res.status, 0, line);
    assert.match(res.stderr, why, line);
  }
  const ok = sqlFixtureRun(["# seed", "svc-cus-profile-kyc=db/fixtures/ok.sql", "customer-profile-kyc-service=db/fixtures/ok.sql"],
    { env: path.join(out, ".env"), baseDir: base, check: true });
  assert.equal(ok.status, 0, ok.stderr);
});

test("sql fixtures refuse a MongoDB service", () => {
  const { out } = generate();
  const base = tmp();
  fs.mkdirSync(path.join(base, "db"), { recursive: true });
  fs.writeFileSync(path.join(base, "db", "ok.sql"), "select 1;\n");
  const servicesFile = servicesWithMongo();
  for (const name of [MONGO_FIXTURE_ROWS[0][0], MONGO_FIXTURE_ROWS[0][1], ...MONGO_KEYS]) {
    const res = sqlFixtureRun([`${name}=db/ok.sql`], { env: path.join(out, ".env"), baseDir: base, check: true, servicesFile });
    assert.notEqual(res.status, 0, name);
    assert.match(res.stderr, /MongoDB/, name);
  }
  const ok = sqlFixtureRun(["customer-profile-kyc-service=db/ok.sql"], { env: path.join(out, ".env"), baseDir: base, check: true, servicesFile });
  assert.equal(ok.status, 0, ok.stderr);
});

// --- mongo init (one user per mongodb row) ------------------------------------------

const mongoInit = path.join(composeDir, "mongo", "init", "10-service-databases.sh");
const mongoUserScript = path.join(composeDir, "mongo", "init", "service-user.js");

test("mongo init: one mongosh call per mongodb row with its database and user, credentials only in the environment", () => {
  const mongosh = recordingStub("mongosh", ["FBX_DB", "FBX_USER", "FBX_CRED", "MONGO_ROOT_USER", "MONGO_ROOT_CRED"]);
  const creds = Object.fromEntries(allMongoRows().map((r, i) => [r[6], `fixture-cred-${i}-abcdefghijklmnop`]));
  const env = { ...process.env, ...creds, FBX_SERVICES_TSV: servicesWithMongo(), MONGO_ROOT_USER: "fbx-root",
    MONGO_ROOT_CRED: "fixture-root-abcdefghijklmnop", PATH: `${mongosh.dir}:${process.env.PATH}` };
  let res = run("bash", [mongoInit], { env });
  assert.equal(res.status, 0, res.stderr);
  const calls = mongosh.calls();
  const userCalls = calls.filter((c) => c.args.includes("--file"));
  assert.deepEqual(userCalls.map((c) => [c.env.FBX_DB, c.env.FBX_USER, c.env.FBX_CRED]),
    allMongoRows().map((r) => [r[3], r[5], creds[r[6]]]), "one user per mongodb row, in registry order");
  for (const c of userCalls) {
    assert.equal(c.args[c.args.indexOf("--file") + 1], mongoUserScript);
    assert.deepEqual([c.env.MONGO_ROOT_USER, c.env.MONGO_ROOT_CRED], ["fbx-root", "fixture-root-abcdefghijklmnop"]);
  }
  for (const c of calls) {
    const argv = c.args.join(" ");
    for (const secret of [...Object.values(creds), "fixture-root-abcdefghijklmnop"]) assert.ok(!argv.includes(secret), "no credential on the command line");
    for (const r of postgresRows()) assert.ok(!argv.includes(r.database) && c.env.FBX_DB !== r.database, `${r.key} is not a MongoDB service`);
  }
  assert.ok(calls.indexOf(userCalls[0]) > 0, "waits for MongoDB (ping) before creating users");
  // Re-runnable: a second run does the same calls (the script creates or updates).
  res = run("bash", [mongoInit], { env });
  assert.equal(res.status, 0, res.stderr);
  // A missing credential stops it.
  const { [MONGO_FIXTURE_ROWS[1][6]]: _dropped, ...partial } = env;
  res = run("bash", [mongoInit], { env: partial });
  assert.notEqual(res.status, 0);
  assert.match(res.stderr, new RegExp(`${MONGO_FIXTURE_ROWS[1][6]} is not set`));
});

test("mongo init: the registry's own mongodb rows are retail, corporate and metadata, each in its own database", () => {
  const mongosh = recordingStub("mongosh", ["FBX_DB", "FBX_USER"]);
  const creds = Object.fromEntries(mongoRows().map((r, i) => [r.credVar, `registry-cred-${i}-abcdefghijklmnop`]));
  const res = run("bash", [mongoInit], { env: { ...process.env, ...creds, FBX_SERVICES_TSV: servicesTsv, MONGO_ROOT_USER: "fbx-root",
    MONGO_ROOT_CRED: "fixture-root-abcdefghijklmnop", PATH: `${mongosh.dir}:${process.env.PATH}` } });
  assert.equal(res.status, 0, res.stderr);
  assert.deepEqual(mongosh.calls().filter((c) => c.args.includes("--file")).map((c) => [c.env.FBX_DB, c.env.FBX_USER]), [
    ["db_of_personal_financial_data_local", "personal_financial_data_app"],
    ["db_of_business_financial_data_local", "business_financial_data_app"],
    ["db_of_banking_metadata_local", "metadata_app"]
  ]);
});

// The user script runs inside mongosh; here it runs in a Node VM against a
// recording stand-in for mongosh's db object.
async function runUserScript(existingUsers, envOverrides = {}) {
  const vm = await import("node:vm");
  const ops = [];
  const sibling = (name) => ({
    auth: (user, pwd) => { ops.push(["auth", name, user, pwd]); return { ok: 1 }; },
    getUser: (user) => { ops.push(["getUser", name, user]); return existingUsers.includes(`${name}.${user}`) ? { user, db: name } : null; },
    createUser: (doc) => { ops.push(["createUser", name, doc]); return { ok: 1 }; },
    updateUser: (user, doc) => { ops.push(["updateUser", name, user, doc]); return { ok: 1 }; }
  });
  const env = { MONGO_ROOT_USER: "fbx-root", MONGO_ROOT_CRED: "root-cred", FBX_DB: "db_of_fixture_docs_local",
    FBX_USER: "fixture_docs_app", FBX_CRED: "user-cred", ...envOverrides };
  const context = { db: { getSiblingDB: sibling, ...sibling("admin") }, process: { env }, print: () => {} };
  let error = null;
  try { vm.runInNewContext(fs.readFileSync(mongoUserScript, "utf8"), context); } catch (e) { error = e; }
  // Objects built inside the VM have its prototypes: compare them as plain data.
  return { ops: JSON.parse(JSON.stringify(ops)), error };
}

test("mongo init user script: authenticates as root, creates the user with readWrite on its own database only", async () => {
  const { ops, error } = await runUserScript([]);
  assert.equal(error, null, String(error));
  assert.deepEqual(ops[0], ["auth", "admin", "fbx-root", "root-cred"]);
  const created = ops.filter((o) => o[0] === "createUser");
  assert.deepEqual(created, [["createUser", "db_of_fixture_docs_local",
    { user: "fixture_docs_app", pwd: "user-cred", roles: [{ role: "readWrite", db: "db_of_fixture_docs_local" }] }]]);
  assert.ok(!ops.some((o) => o[0] === "updateUser"));
});

test("mongo init user script: re-run updates the existing user's credential and roles", async () => {
  const { ops, error } = await runUserScript(["db_of_fixture_docs_local.fixture_docs_app"]);
  assert.equal(error, null, String(error));
  assert.deepEqual(ops.filter((o) => o[0] === "updateUser"), [["updateUser", "db_of_fixture_docs_local", "fixture_docs_app",
    { pwd: "user-cred", roles: [{ role: "readWrite", db: "db_of_fixture_docs_local" }] }]]);
  assert.ok(!ops.some((o) => o[0] === "createUser"));
});

test("mongo init user script: refuses to run without every input", async () => {
  for (const name of ["MONGO_ROOT_USER", "MONGO_ROOT_CRED", "FBX_DB", "FBX_USER", "FBX_CRED"]) {
    const { ops, error } = await runUserScript([], { [name]: "" });
    assert.ok(error && String(error.message).includes(name), `${name}: ${error}`);
    assert.deepEqual(ops, [], `${name}: nothing done`);
  }
});

test("sql fixtures run in the service's own database and schema with its own role, atomically", { skip: !pg && "no PostgreSQL available" }, () => {
  const { out } = generate();
  const env = parseEnv(path.join(out, ".env"));
  const pgEnv = { ...process.env, ...env, FBX_SERVICES_TSV: servicesTsv,
    PGHOST: pg.host, PGPORT: pg.port, PGUSER: pg.user, PGPASSWORD: pg.cred, PGDATABASE: "postgres" };
  let res = run("bash", [pgInit], { env: pgEnv });
  assert.equal(res.status, 0, res.stderr);
  const base = tmp();
  fs.mkdirSync(path.join(base, "db"), { recursive: true });
  fs.writeFileSync(path.join(base, "db", "seed.sql"), [
    "create table if not exists parity_seed_customers (customer_id text primary key, applied_by text not null);",
    "insert into parity_seed_customers values ('CUST-12345678', current_user) on conflict do nothing;", ""
  ].join("\n"));
  fs.writeFileSync(path.join(base, "db", "broken.sql"),
    "create table parity_half_applied (id int);\nselect * from no_such_table;\n");
  const envFile = path.join(out, ".env");
  res = sqlFixtureRun(["customer-profile-kyc-service=db/seed.sql"], { env: envFile, baseDir: base });
  assert.equal(res.status, 0, res.stderr);
  res = sqlFixtureRun(["svc-cus-profile-kyc=db/seed.sql"], { env: envFile, baseDir: base });
  assert.equal(res.status, 0, `fixtures must be re-runnable: ${res.stderr}`);
  const q = (sql) => run("psql", ["-X", "-At", "-v", "ON_ERROR_STOP=1", "-c", sql], { env: { ...pgEnv,
    PGUSER: "customer_profile_app", PGPASSWORD: env.FBX_DB_CRED_CUS_PROFILE_KYC, PGDATABASE: "db_cus_profile_kyc_local" } });
  res = q("select t.schemaname || ':' || t.tableowner || ':' || (select string_agg(applied_by, ',') from sc_cus_profile_kyc.parity_seed_customers) from pg_tables t where t.tablename = 'parity_seed_customers'");
  assert.equal(res.stdout.trim(), "sc_cus_profile_kyc:customer_profile_app:customer_profile_app", res.stderr);
  res = sqlFixtureRun(["customer-profile-kyc-service=db/broken.sql"], { env: envFile, baseDir: base });
  assert.notEqual(res.status, 0, "a failing fixture fails the step");
  res = q("select count(*) from pg_tables where tablename = 'parity_half_applied'");
  assert.equal(res.stdout.trim(), "0", "a failing fixture is rolled back (single transaction)");
});
