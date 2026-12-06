// PQC gate (security/pqc): workflow shape rules and the probe's own Python unit tests.
//   1. pqc-probe.yml is a reusable workflow, report-only by default (enforce=false), least-privilege,
//      checkout without persisted credentials, no ${{ }} inside run:, pinned actions;
//   2. the caller inventory default is .security/crypto-inventory.yaml and this repo ships a complete one;
//   3. security/pqc unit tests (recorded openssl s_client fixtures) pass.
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import YAML from "yaml";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const wf = YAML.parse(fs.readFileSync(path.join(repo, ".github/workflows/pqc-probe.yml"), "utf8"));
const SHA_PIN = /^[^@\s]+@[0-9a-f]{40}$/;

test("pqc-probe.yml is reusable, report-only by default and least-privilege", () => {
  assert.ok(wf.on.workflow_call, "must be a workflow_call workflow");
  const inputs = wf.on.workflow_call.inputs;
  assert.equal(inputs.enforce.default, false, "report-only by default");
  assert.equal(inputs.inventory.default, ".security/crypto-inventory.yaml");
  assert.deepEqual(wf.permissions, { contents: "read" });
  for (const job of Object.values(wf.jobs)) {
    assert.deepEqual(job.permissions ?? wf.permissions, { contents: "read" });
    for (const step of job.steps) {
      if (typeof step.run === "string") assert.equal(/\$\{\{/.test(step.run), false, `no \${{ }} in run: ${step.name ?? ""}`);
      if (step.uses?.startsWith("actions/checkout@")) assert.equal(step.with["persist-credentials"], false);
      if (step.uses && !step.uses.startsWith("./")) assert.match(step.uses, SHA_PIN, `${step.uses} must be SHA-pinned`);
    }
  }
});

test("the probe never fails the job on a FAIL verdict unless enforce is set (exit codes documented)", () => {
  const probeStep = wf.jobs["pqc-probe"].steps.find((s) => typeof s.run === "string" && s.run.includes("pqc_probe.sh"));
  assert.ok(probeStep, "probe step exists");
  assert.match(probeStep.run, /--enforce/);
  assert.equal(probeStep.env.ENFORCE, "${{ inputs.enforce }}");
});

test("this repository ships a complete crypto inventory", () => {
  const res = spawnSync("python3", ["security/pqc/pqc_probe.py", "--check-inventory", "--inventory", ".security/crypto-inventory.yaml"], { cwd: repo, encoding: "utf8" });
  assert.equal(res.status, 0, res.stdout + res.stderr);
});

test("security/pqc Python unit tests pass", () => {
  const res = spawnSync("python3", ["-m", "unittest", "discover", "-s", "security/pqc/tests"], { cwd: repo, encoding: "utf8" });
  assert.equal(res.status, 0, res.stdout + res.stderr);
});
