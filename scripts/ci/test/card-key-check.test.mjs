import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import YAML from "yaml";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const workflowPath = path.join(repo, ".github/workflows/card-key-check.yml");
const scriptPath = path.join(repo, "scripts/ci/card-key-check.sh");

function runScript(envOverrides) {
  return spawnSync("bash", [scriptPath], {
    cwd: repo,
    env: { ...process.env, ...envOverrides },
    encoding: "utf8",
  });
}

test("reusable workflow .github/workflows/card-key-check.yml follows security and runner contracts", () => {
  assert.ok(fs.existsSync(workflowPath), "missing .github/workflows/card-key-check.yml");
  const raw = fs.readFileSync(workflowPath, "utf8");
  const wf = YAML.parse(raw);

  assert.equal(wf.name, "card-key-check");
  assert.deepEqual(wf.permissions, { contents: "read" });

  const inputs = wf.on?.workflow_call?.inputs;
  assert.ok(inputs, "must trigger on workflow_call");
  assert.equal(inputs.runner?.type, "string");
  assert.equal(inputs.strict?.type, "boolean");
  assert.equal(inputs.strict?.default, false);
  assert.equal(inputs["platform-repository"]?.default, "COPUR/fintechbankx-platform-delivery-iac-cicd-templates");
  assert.equal(inputs["platform-ref"]?.type, "string");

  const job = wf.jobs?.["card-key"];
  assert.ok(job, "missing card-key job");
  assert.deepEqual(job.permissions, { contents: "read" });
  assert.equal(job["runs-on"], "${{ inputs.runner || vars.CI_RUNNER || 'ubuntu-latest' }}");

  const runSteps = (job.steps ?? []).filter((s) => typeof s.run === "string");
  assert.ok(runSteps.length > 0);
  for (const step of runSteps) {
    assert.ok(!step.run.includes("${{"), "must not interpolate GitHub expressions directly inside run:");
  }
  const checkStep = runSteps.find((s) => s.run.includes("card-key-check.sh"));
  assert.ok(checkStep, "must invoke card-key-check.sh");
  assert.equal(checkStep.env?.TITLE, "${{ github.event.pull_request.title }}");
  assert.equal(checkStep.env?.BRANCH, "${{ github.head_ref }}");
  assert.equal(checkStep.env?.STRICT, "${{ inputs.strict && 'true' || 'false' }}");
});

test("card-key-check.sh accepts canonical card keys and legacy/special tags with STRICT=true", () => {
  assert.ok(fs.existsSync(scriptPath), "missing scripts/ci/card-key-check.sh");
  const cases = [
    { TITLE: "[PLT-111] ship card-key-check", BRANCH: "main" },
    { TITLE: "chore: misc", BRANCH: "feat/plt-111-card-key-check" },
    { TITLE: "fix(den): DEN-93 healthcheck", BRANCH: "main" },
    { TITLE: "feat(msf): MSF-20 cancel", BRANCH: "main" },
    { TITLE: "feat(elms): ELMS-49 ledger", BRANCH: "main" },
    { TITLE: "feat(con): CON-45 capture", BRANCH: "main" },
    { TITLE: "feat(opf): OPF-43 revoke", BRANCH: "main" },
    { TITLE: "feat(fbx): FBX-111 pins", BRANCH: "main" },
    { TITLE: "feat(cbdc): CBDC-12 freeze", BRANCH: "main" },
    { TITLE: "feat(lend): LEND-3 payoff", BRANCH: "main" },
    { TITLE: "feat(agap): AGAP-35 gate", BRANCH: "main" },
    { TITLE: "feat(orch): ORCH-5 domain", BRANCH: "main" },
    { TITLE: "fix(dna): DNA-7 cross-spawn", BRANCH: "main" },
    { TITLE: "[PLT-GH-3] reusable card-key check", BRANCH: "main" },
    { TITLE: "[CBDC-ACC] acceptance pack", BRANCH: "main" },
    { TITLE: "[MVP2-LEND] smoke", BRANCH: "main" },
  ];

  for (const c of cases) {
    const res = runScript({ ...c, STRICT: "true" });
    assert.equal(res.status, 0, `expected exit 0 for ${JSON.stringify(c)}, got ${res.status}: ${res.stderr}`);
    assert.match(res.stdout, /card-key: OK/);
  }
});

test("card-key-check.sh fails with ::error:: when STRICT=true and warns when STRICT=false on non-matching inputs", () => {
  const noiseCases = [
    { TITLE: "XPLT-12 typo", BRANCH: "main" },
    { TITLE: "OPF-43a suffix", BRANCH: "main" },
    { TITLE: "t99u-reviewer setup", BRANCH: "main" },
    { TITLE: "RC-01 gate", BRANCH: "main" },
    { TITLE: "KAI-33 note", BRANCH: "main" },
    { TITLE: "chore: docs cleanup", BRANCH: "chore/docs-cleanup" },
  ];

  for (const c of noiseCases) {
    const strictRes = runScript({ ...c, STRICT: "true" });
    assert.equal(strictRes.status, 1, `expected exit 1 in strict mode for ${JSON.stringify(c)}`);
    assert.match(`${strictRes.stdout}\n${strictRes.stderr}`, /::error::No Kaneo card key/);

    const warnRes = runScript({ ...c, STRICT: "false" });
    assert.equal(warnRes.status, 0, `expected exit 0 in warn mode for ${JSON.stringify(c)}`);
    assert.match(`${warnRes.stdout}\n${warnRes.stderr}`, /::warning::No Kaneo card key/);
  }
});
