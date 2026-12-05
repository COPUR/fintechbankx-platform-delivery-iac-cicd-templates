// Verification tests for PLT-36 shared MVP regression CI workflow, nightly scorer,
// .gherkin-lintrc allow-list, and fail-closed gates.json baseline.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import YAML from "yaml";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");

function readYaml(relPath) {
  return YAML.parse(fs.readFileSync(path.join(repo, relPath), "utf8"));
}

test("regression.yml is a valid workflow_call gate composing coverage-summary and tools/score.py", () => {
  const wf = readYaml(".github/workflows/regression.yml");
  assert.ok(wf.on?.workflow_call, "regression.yml must trigger on workflow_call");
  assert.equal(wf.permissions?.contents, "read");

  const regJob = wf.jobs?.regression;
  assert.ok(regJob, "regression job must exist");
  const steps = regJob.steps ?? [];

  const usesList = steps.map((s) => s.uses).filter(Boolean);
  assert.ok(
    usesList.some((u) =>
      u.startsWith("COPUR/fintechbankx-platform-delivery-iac-cicd-templates/.github/actions/coverage-summary@7835fb2ebd4f2aeeb504bab5620335520cb4c210"),
    ),
    "regression.yml must compose pinned coverage-summary composite action",
  );

  const runBlocks = steps.map((s) => String(s.run ?? "")).filter(Boolean);
  assert.ok(runBlocks.some((r) => r.includes("gherkin-lint")), "regression.yml must invoke gherkin-lint");
  assert.ok(
    steps.some(
      (s) =>
        String(s.run ?? "").includes("score.py") ||
        String(s.env?.SCORE_SCRIPT ?? "").includes("tools/score.py"),
    ),
    "regression.yml must invoke tools/score.py",
  );

  for (const job of Object.values(wf.jobs ?? {})) {
    for (const step of job.steps ?? []) {
      const script = String(step.run ?? "");
      assert.equal(
        /\$\{\{/.test(script),
        false,
        `step "${step.name ?? "unnamed"}" must not interpolate GitHub expressions directly in run:`,
      );
    }
  }

  const commentJob = wf.jobs?.["pr-comment"];
  assert.ok(commentJob, "pr-comment job must exist");
  assert.equal(commentJob.permissions?.["pull-requests"], "write");
});

test("mvp-nightly-score.yml runs at 02:00 Asia/Dubai (22:00 UTC) and publishes dashboard score artifacts", () => {
  const wf = readYaml(".github/workflows/mvp-nightly-score.yml");
  const crons = (wf.on?.schedule ?? []).map((s) => s.cron);
  assert.deepEqual(crons, ["0 22 * * *"]);
  assert.ok(wf.on?.workflow_dispatch, "mvp-nightly-score.yml must allow manual workflow_dispatch");
  assert.equal(wf.permissions?.contents, "read");

  const steps = wf.jobs?.["nightly-score"]?.steps ?? [];
  assert.ok(steps.some((s) => s.uses === "./.github/actions/coverage-summary"));
  assert.ok(steps.some((s) => String(s.run ?? "").includes("refresh_gates.py")));
  assert.ok(steps.some((s) => String(s.run ?? "").includes("score.py")));
  assert.ok(
    steps.some(
      (s) =>
        String(s.uses ?? "").startsWith("actions/upload-artifact@") &&
        String(s.with?.name ?? "") === "mvp-nightly-shippability-dashboard",
    ),
  );
  for (const step of steps) {
    assert.equal(/\$\{\{/.test(String(step.run ?? "")), false);
  }
});

test("templates/github/workflows/mvp-regression.yml sample caller pins v1.0.0 and grants required permissions", () => {
  const sample = readYaml("templates/github/workflows/mvp-regression.yml");
  const job = sample.jobs?.regression;
  assert.ok(job);
  assert.equal(
    job.uses,
    "COPUR/fintechbankx-platform-delivery-iac-cicd-templates/.github/workflows/regression.yml@v1.0.0",
  );
  assert.equal(job.with?.["platform-ref"], "v1.0.0");
  assert.equal(job.permissions?.contents, "read");
  assert.equal(job.permissions?.["pull-requests"], "write");
});

test(".gherkin-lintrc and gates.json cover all six MVP families with fail-closed defaults", () => {
  const lintRc = JSON.parse(fs.readFileSync(path.join(repo, ".gherkin-lintrc"), "utf8"));
  assert.ok(Array.isArray(lintRc["allowed-tags"]));
  const allowedPatterns = lintRc["allowed-tags"][1].tags;
  assert.ok(allowedPatterns.includes("^@(opf|cbdc|lend|evpnc|den|msf)$"));
  assert.ok(allowedPatterns.includes("^@mvp$"));

  const gates = JSON.parse(fs.readFileSync(path.join(repo, "gates.json"), "utf8"));
  for (const fam of ["opf", "cbdc", "lend", "evpnc", "den", "msf"]) {
    assert.equal(gates[fam].ci_green, null, `${fam}.ci_green must fail closed as null`);
    assert.equal(gates[fam].coverage_85, null, `${fam}.coverage_85 must fail closed as null`);
    assert.equal(gates[fam].no_critical_dependabot, null, `${fam}.no_critical_dependabot must fail closed as null`);
  }
});
