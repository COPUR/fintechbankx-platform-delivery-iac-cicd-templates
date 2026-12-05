// Verification tests for PLT-36 shared MVP regression CI workflow, nightly scorer,
// verbatim .gherkin-lintrc allow-list, COPUR family-repos manifest, and fail-closed gates.json.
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

test("regression.yml is a valid workflow_call gate composing coverage-summary, score.py, and dashboard_report.py", () => {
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
    steps.some((s) => String(s.env?.SCORE_SCRIPT ?? "").includes("tools/score.py")),
    "regression.yml must invoke tools/score.py",
  );
  assert.ok(
    runBlocks.some((r) => r.includes("--by-phase")),
    "regression.yml must pass --by-phase to tools/score.py for v1.1 ADM phase reporting",
  );
  assert.ok(
    steps.some((s) => String(s.env?.DASHBOARD_SCRIPT ?? "").includes("tools/dashboard_report.py")),
    "regression.yml must gate evaluated families via tools/dashboard_report.py",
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

test("mvp-nightly-score.yml runs at 02:00 Asia/Dubai (22:00 UTC), fetches repo artifacts, and publishes dashboard JSON", () => {
  const wf = readYaml(".github/workflows/mvp-nightly-score.yml");
  const crons = (wf.on?.schedule ?? []).map((s) => s.cron);
  assert.deepEqual(crons, ["0 22 * * *"]);
  assert.ok(wf.on?.workflow_dispatch, "mvp-nightly-score.yml must allow manual workflow_dispatch");
  assert.equal(wf.permissions?.contents, "read");

  const steps = wf.jobs?.["nightly-score"]?.steps ?? [];
  const covStep = steps.find((s) => s.uses === "./.github/actions/coverage-summary");
  assert.ok(covStep, "mvp-nightly-score.yml must compose ./.github/actions/coverage-summary");
  assert.notEqual(covStep.with?.["search-root"], ".", "must not summarize the template repo itself");
  assert.ok(steps.some((s) => String(s.run ?? "").includes("fetch_nightly_artifacts.py")));
  assert.ok(steps.some((s) => String(s.run ?? "").includes("refresh_gates.py")));
  assert.ok(steps.some((s) => String(s.run ?? "").includes("tools/score.py")));
  assert.ok(steps.some((s) => String(s.run ?? "").includes("--by-phase")));
  assert.ok(steps.some((s) => String(s.run ?? "").includes("dashboard_report.py")));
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

test(".gherkin-lintrc uses valid gherkin-lint@4.2.4 rules and patterns; gates.json fails closed; family-repos.json has real COPUR repos", () => {
  const lintRc = JSON.parse(fs.readFileSync(path.join(repo, ".gherkin-lintrc"), "utf8"));
  assert.equal(lintRc["no-partially-commented-tag-lines"], "on");
  assert.equal(lintRc["no-partially-written-gap-tags"], undefined);
  assert.ok(Array.isArray(lintRc["allowed-tags"][1].patterns));
  assert.ok(lintRc["allowed-tags"][1].patterns.includes("^@(opf|cbdc|lend|evpnc|den|msf)$"));
  assert.ok(lintRc["allowed-tags"][1].patterns.includes("^@mvp$"));
  assert.ok(lintRc["allowed-tags"][1].patterns.includes("^@adm-(prelim|a|b|c|d|e|f|g|h)$"));

  assert.equal(fs.existsSync(path.join(repo, "tools/steplib.py")), true, "tools/steplib.py must exist");
  assert.equal(fs.existsSync(path.join(repo, "tools/analyze.py")), true, "tools/analyze.py must exist");

  const gates = JSON.parse(fs.readFileSync(path.join(repo, "gates.json"), "utf8"));
  for (const fam of ["opf", "cbdc", "lend", "evpnc", "den", "msf"]) {
    assert.equal(gates[fam].ci_green, null, `${fam}.ci_green must fail closed as null`);
    assert.equal(gates[fam].coverage_85, null, `${fam}.coverage_85 must fail closed as null`);
    assert.equal(gates[fam].no_critical_dependabot, null, `${fam}.no_critical_dependabot must fail closed as null`);
  }

  const familyRepos = JSON.parse(fs.readFileSync(path.join(repo, "tools/family-repos.json"), "utf8"));
  const allRepos = Object.values(familyRepos)
    .filter((v) => typeof v === "object" && v !== null && Array.isArray(v.repositories))
    .flatMap((v) => v.repositories);
  assert.ok(allRepos.includes("COPUR/fintechbankx-openfinance-consent-auth-service"));
  assert.ok(allRepos.includes("COPUR/MasruFi_Framework"));
  assert.ok(allRepos.includes("COPUR/EV_PnC_Consent_registry"));
  assert.ok(allRepos.includes("COPUR/daily-ev-news-agent"));
  for (const stale of ["COPUR/mbridge-cbdc-wallet-platform", "COPUR/enhanced-loan-management-system", "COPUR/EV_PNC_platform", "COPUR/msf-platform"]) {
    assert.equal(allRepos.includes(stale), false, `stale non-existent repo ${stale} must not appear`);
  }
});
