import { test, after } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import YAML from "yaml";

const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "fbx-qgate-"));
after(() => fs.rmSync(tmpRoot, { recursive: true, force: true }));

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const twelveFactorScript = path.join(repo, "scripts/ci/twelve-factor-lint.sh");
const testFirstScript = path.join(repo, "scripts/ci/test-first-evidence.sh");

function runBash(scriptPath, args, cwd) {
  return spawnSync("bash", [scriptPath, ...args], { cwd, encoding: "utf8" });
}

function makeFixtureRepo(files) {
  const dir = fs.mkdtempSync(path.join(tmpRoot, "repo-"));
  for (const [rel, content] of Object.entries(files)) {
    const full = path.join(dir, rel);
    fs.mkdirSync(path.dirname(full), { recursive: true });
    fs.writeFileSync(full, content);
  }
  return dir;
}

function initGitPrFixture(commits) {
  const dir = fs.mkdtempSync(path.join(tmpRoot, "git-"));
  const git = (...a) => {
    const r = spawnSync("git", a, { cwd: dir, encoding: "utf8" });
    assert.equal(r.status, 0, r.stderr);
    return r.stdout.trim();
  };
  git("init", "-q", "-b", "main");
  git("config", "user.email", "ci@example.invalid");
  git("config", "user.name", "ci");
  fs.writeFileSync(path.join(dir, "README.md"), "base\n");
  git("add", ".");
  git("commit", "-q", "-m", "base");
  const base = git("rev-parse", "HEAD");
  for (const commit of commits) {
    for (const [rel, content] of Object.entries(commit.files)) {
      const full = path.join(dir, rel);
      fs.mkdirSync(path.dirname(full), { recursive: true });
      fs.writeFileSync(full, content);
    }
    git("add", ".");
    git("commit", "-q", "-m", commit.message);
  }
  const head = git("rev-parse", "HEAD");
  return { dir, base, head };
}

test("twelve-factor-lint passes on compliant service, pinned compose with memory limit, and .env.example", () => {
  const dir = makeFixtureRepo({
    ".env.example": "PORT=8080\nDATABASE_URL=postgres://postgres:change-me@db:5432/app\n",
    "compose.yml": "services:\n  db:\n    image: postgres:16.6-alpine\n    mem_limit: 256m\n",
    "src/server.js": "const port = process.env.PORT;\napp.listen(port);\n",
  });
  const res = runBash(twelveFactorScript, [dir], dir);
  assert.equal(res.status, 0, res.stdout + res.stderr);
  assert.match(res.stdout, /PASS \[III\/VII hardcoded localhost or loopback\]/);
  assert.match(res.stdout, /PASS \[II pinned images\]/);
});

test("twelve-factor-lint fails on hardcoded localhost, port, backing-service URL, file logger, admin route, unpinned image, missing limit, missing .env.example", () => {
  const dir = makeFixtureRepo({
    "compose.yml": "services:\n  web:\n    image: nginx:latest\n  cache:\n    image: redis\n",
    "src/bad.js": [
      "const api = 'http://localhost:8080/v1';",
      "const db = 'postgres://user:pass@db:5432/app';",
      "const s = fs.createWriteStream('/var/log/app.log');",
      "app.post('/admin/reset-db', handler);",
      "app.listen(3000);",
    ].join("\n") + "\n",
  });
  const res = runBash(twelveFactorScript, [dir], dir);
  assert.notEqual(res.status, 0);
  const out = res.stdout + res.stderr;
  assert.match(out, /FAIL \[III\/VII hardcoded localhost or loopback\]/);
  assert.match(out, /FAIL \[III\/VII hardcoded public ports in code\]/);
  assert.match(out, /FAIL \[III baked backing-service URLs\]/);
  assert.match(out, /FAIL \[XI logs to files\]/);
  assert.match(out, /FAIL \[XII admin endpoints\]/);
  assert.match(out, /FAIL \[II unpinned image\]/);
  assert.match(out, /FAIL \[Mac safety: compose file without memory limits\]/);
  assert.match(out, /FAIL \[III missing \.env\.example\]/);
});

test("twelve-factor-lint allows explicit 12f-allow with non-empty reason, and rejects empty 12f-allow:", () => {
  const validDir = makeFixtureRepo({
    ".env.example": "HOST_PORT=8080\n",
    "src/ok.js": "const health = 'http://127.0.0.1:8080/health'; // 12f-allow: loopback self-probe documented in ADR-12\n",
  });
  const okRes = runBash(twelveFactorScript, [validDir], validDir);
  assert.equal(okRes.status, 0, okRes.stdout + okRes.stderr);

  const emptyReasonDir = makeFixtureRepo({
    ".env.example": "HOST_PORT=8080\n",
    "src/bad.js": "const health = 'http://127.0.0.1:8080/health'; # 12f-allow:   \n",
  });
  const badRes = runBash(twelveFactorScript, [emptyReasonDir], emptyReasonDir);
  assert.notEqual(badRes.status, 0, "empty 12f-allow: reason must fail");
});

test("twelve-factor-lint --baseline allows baselined legacy violations and fails only on newly introduced violations", () => {
  const dir = makeFixtureRepo({
    ".env.example": "HOST_PORT=8080\n",
    "src/legacy.js": "const oldUrl = 'http://localhost:8080/legacy';\n",
    ".12f-baseline": [
      "III/VII hardcoded localhost or loopback|src/legacy.js:const oldUrl = 'http://localhost:8080/legacy';",
      "III/VII hardcoded public ports in code|src/legacy.js:const oldUrl = 'http://localhost:8080/legacy';",
    ].join("\n") + "\n",
  });
  const passRes = runBash(twelveFactorScript, [dir, "--baseline", ".12f-baseline"], dir);
  assert.equal(passRes.status, 0, passRes.stdout + passRes.stderr);

  fs.writeFileSync(path.join(dir, "src/new_bad.js"), "const freshUrl = 'http://127.0.0.1:9000/new';\n");
  const failRes = runBash(twelveFactorScript, [dir, "--baseline", ".12f-baseline"], dir);
  assert.notEqual(failRes.status, 0, "new unbaselined violation must fail even with baseline");
  assert.match(failRes.stdout + failRes.stderr, /new_bad\.js/);
});

test("test-first-evidence passes when test commit precedes or shares commit with implementation", () => {
  const pr = initGitPrFixture([
    { message: "test: add failing acceptance test", files: { "src/test/java/AppTest.java": "class AppTest {}\n" } },
    { message: "feat: implement feature", files: { "src/main/java/App.java": "class App {}\n" } },
  ]);
  const res = runBash(testFirstScript, [pr.base, pr.head], pr.dir);
  assert.equal(res.status, 0, res.stdout + res.stderr);
  assert.match(res.stdout, /PASS: test-first evidence/);
});

test("test-first-evidence fails when implementation precedes tests, when .feature lacks steps, or when stub steps are added", () => {
  const implFirst = initGitPrFixture([
    { message: "feat: impl first", files: { "src/main/java/App.java": "class App {}\n" } },
    { message: "test: tests after", files: { "src/test/java/AppTest.java": "class AppTest {}\n" } },
  ]);
  const res1 = runBash(testFirstScript, [implFirst.base, implFirst.head], implFirst.dir);
  assert.notEqual(res1.status, 0);
  assert.match(res1.stdout + res1.stderr, /implementation commit #1 precedes any test commit/);

  const featureOnly = initGitPrFixture([
    { message: "test: feature only", files: { "features/journey.feature": "Feature: Pay\n  Scenario: Ok\n    Given ready\n" } },
  ]);
  const res2 = runBash(testFirstScript, [featureOnly.base, featureOnly.head], featureOnly.dir);
  assert.notEqual(res2.status, 0);
  assert.match(res2.stdout + res2.stderr, /\.feature changed without step definitions\/tests/);

  const stubPr = initGitPrFixture([
    { message: "test: stub step", files: { "src/test/java/Steps.java": "void givenReady() { throw new PendingException(); }\n" } },
  ]);
  const res3 = runBash(testFirstScript, [stubPr.base, stubPr.head], stubPr.dir);
  assert.notEqual(res3.status, 0);
  assert.match(res3.stdout + res3.stderr, /stub step definitions added/);
});

test("new reusable quality-gate workflows enforce least-privilege permissions, persist-credentials: false, zero ${{ }} in run:, and cleanup", () => {
  for (const file of ["twelve-factor-lint.yml", "test-first-evidence.yml", "journey-gate.yml"]) {
    const full = path.join(repo, ".github/workflows", file);
    assert.equal(fs.existsSync(full), true, `${file} must exist`);
    const wf = YAML.parse(fs.readFileSync(full, "utf8"));
    assert.deepEqual(wf.permissions, { contents: "read" }, `${file}: top-level permissions must be contents: read`);
    for (const [jobId, job] of Object.entries(wf.jobs ?? {})) {
      const perms = job.permissions ?? wf.permissions;
      assert.deepEqual(perms, { contents: "read" }, `${file}:${jobId} permissions must be contents: read`);
      for (const step of job.steps ?? []) {
        if (typeof step.run === "string") {
          assert.equal(/\$\{\{/.test(step.run), false, `${file}:${jobId} step '${step.name ?? ""}' must not interpolate \${{ }} inside run:`);
        }
        if (typeof step.uses === "string" && step.uses.startsWith("actions/checkout@")) {
          assert.equal(step.with?.["persist-credentials"], false, `${file}:${jobId} checkout must set persist-credentials: false`);
        }
      }
    }
  }

  const twelveFactorWf = YAML.parse(fs.readFileSync(path.join(repo, ".github/workflows/twelve-factor-lint.yml"), "utf8"));
  assert.ok(twelveFactorWf.on.workflow_call.inputs?.["baseline-file"], "twelve-factor-lint.yml must declare baseline-file input");

  const testFirstWf = YAML.parse(fs.readFileSync(path.join(repo, ".github/workflows/test-first-evidence.yml"), "utf8"));
  const runStep = testFirstWf.jobs["test-first"].steps.find((s) => typeof s.run === "string" && s.run.includes("test-first-evidence.sh"));
  assert.ok(runStep?.env?.BASE_SHA && runStep?.env?.HEAD_SHA, "test-first-evidence.yml must pass BASE_SHA and HEAD_SHA via env:");

  const journeyWf = YAML.parse(fs.readFileSync(path.join(repo, ".github/workflows/journey-gate.yml"), "utf8"));
  const journeyRaw = fs.readFileSync(path.join(repo, ".github/workflows/journey-gate.yml"), "utf8");
  assert.equal(/[A-Za-z0-9_.-]*password['"`]?\s*[:=]/i.test(journeyRaw), false, "journey-gate.yml must not trigger secret-pattern-scan password= matcher");
  const journeySteps = journeyWf.jobs.journey.steps;
  const cleanup = journeySteps.find((s) => s.if === "always()" && typeof s.run === "string" && s.run.includes("down") && s.run.includes(".auth-pass"));
  assert.ok(cleanup, "journey-gate.yml must clean up compose stack, .env, and .auth-pass in an always() step");
});
