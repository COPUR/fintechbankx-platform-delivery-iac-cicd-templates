// Unit and 5-pilot-repo fixture tests for .github/actions/coverage-summary (P0-8 / PLT-92).
import { test, after } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import YAML from "yaml";
import {
  collectSummary,
  parseCoberturaXml,
  parseGoCoverFuncText,
  parseGoCoverProfile,
  parseGoTestJson,
  parseJacocoXml,
  parseJunitXml,
  parseLcovInfo,
  parsePytestCovJson,
  parseVitestResultsJson,
  parseVitestSummaryJson,
  renderMarkdownSummary,
} from "../../../.github/actions/coverage-summary/coverage_summary.mjs";

const tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "fbx-test-"));
after(() => fs.rmSync(tmpRoot, { recursive: true, force: true }));

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const actionPath = path.join(repo, ".github/actions/coverage-summary/action.yml");
const scriptPath = path.join(repo, ".github/actions/coverage-summary/coverage_summary.mjs");

function writeFixture(root, rel, content) {
  const full = path.join(root, rel);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  fs.writeFileSync(full, content, "utf8");
}

function runActionCli(ws, extraEnv = {}) {
  const stepSummary = path.join(ws, "step-summary.md");
  const githubOutput = path.join(ws, "github-output.txt");
  const jsonOut = path.join(ws, "out", "coverage-summary.json");
  fs.writeFileSync(stepSummary, "", "utf8");
  fs.writeFileSync(githubOutput, "", "utf8");
  const res = spawnSync(process.execPath, [scriptPath], {
    cwd: ws,
    encoding: "utf8",
    env: {
      PATH: process.env.PATH,
      SEARCH_ROOT: ws,
      SUMMARY_JSON_PATH: jsonOut,
      GITHUB_STEP_SUMMARY: stepSummary,
      GITHUB_OUTPUT: githubOutput,
      WRITE_STEP_SUMMARY: "true",
      ...extraEnv,
    },
  });
  const outputs = Object.fromEntries(
    fs
      .readFileSync(githubOutput, "utf8")
      .split(/\r?\n/)
      .filter(Boolean)
      .map((line) => [line.slice(0, line.indexOf("=")), line.slice(line.indexOf("=") + 1)]),
  );
  return {
    status: res.status,
    stdout: res.stdout,
    stderr: res.stderr,
    markdown: fs.readFileSync(stepSummary, "utf8"),
    json: fs.existsSync(jsonOut) ? JSON.parse(fs.readFileSync(jsonOut, "utf8")) : null,
    outputs,
  };
}

test("composite action.yml declares required inputs, outputs, and uses zero unpinned external actions", () => {
  const raw = fs.readFileSync(actionPath, "utf8");
  const action = YAML.parse(raw);
  assert.equal(action.runs.using, "composite");
  for (const key of ["title", "search-root", "summary-json-path", "min-coverage", "fail-on-missing", "write-step-summary"]) {
    assert.ok(action.inputs[key], `missing input ${key}`);
  }
  for (const out of ["coverage-percent", "total-tests", "unit-tests", "integration-tests", "regression-tests", "failed-tests", "skipped-tests", "summary-json-path"]) {
    assert.ok(action.outputs[out], `missing output ${out}`);
  }
  for (const step of action.runs.steps) {
    assert.equal(step.uses, undefined, "composite action must stay self-contained without third-party action refs");
  }
});

test("Pilot 1 (enhanced-loan-management): parses JaCoCo root LINE counter ignoring nested package counters + JUnit tiers", () => {
  const ws = fs.mkdtempSync(path.join(tmpRoot, "pilot-elms-"));
  writeFixture(
    ws,
    "loan-marketplace/build/reports/jacoco/test/jacocoTestReport.xml",
    `<?xml version="1.0" encoding="UTF-8"?>
<report name="loan-marketplace">
  <package name="com/loanmanagement/marketplace">
    <counter type="LINE" missed="10" covered="90"/>
  </package>
  <counter type="INSTRUCTION" missed="478" covered="4268"/>
  <counter type="LINE" missed="93" covered="948"/>
</report>`,
  );
  writeFixture(
    ws,
    "loan-marketplace/build/test-results/test/TEST-com.loanmanagement.marketplace.LoanMarketplaceDomainTest.xml",
    `<testsuite name="com.loanmanagement.marketplace.LoanMarketplaceDomainTest" tests="8" failures="0" errors="0" skipped="0"/>`,
  );
  writeFixture(
    ws,
    "loan-marketplace/build/test-results/test/TEST-com.loanmanagement.marketplace.LoanMarketplaceContractsAndArchTest.xml",
    `<testsuite name="com.loanmanagement.marketplace.LoanMarketplaceContractsAndArchTest" tests="4" failures="0" errors="0" skipped="0"/>`,
  );
  writeFixture(
    ws,
    "loan-marketplace/build/test-results/integrationTest/TEST-com.loanmanagement.marketplace.MarketplaceIT.xml",
    `<testsuite name="com.loanmanagement.marketplace.MarketplaceIT" tests="4" failures="0" errors="0" skipped="1"/>`,
  );

  const res = runActionCli(ws, {
    REPOSITORY: "COPUR/enhanced-loan-management",
    COMMIT_SHA: "331a7a3c7baf8c18a93416f0f7232a7817afc5f7",
    MIN_COVERAGE: "85",
  });
  assert.equal(res.status, 0, res.stderr);
  assert.equal(res.outputs["coverage-percent"], "91.07");
  assert.equal(res.outputs["total-tests"], "16");
  assert.equal(res.outputs["unit-tests"], "8");
  assert.equal(res.outputs["integration-tests"], "4");
  assert.equal(res.outputs["regression-tests"], "4");
  assert.equal(res.outputs["skipped-tests"], "1");
  assert.match(res.markdown, /\*\*Measured Coverage:\*\* `91\.07%`/);
  assert.match(res.markdown, /\| `loan-marketplace` \| jacoco \| LINE \| 948 \| 1041 \| \*\*91\.07%\*\* \|/);
});

test("Pilot 2 (den-engagement-analytics): parses Vitest coverage-summary.json without double-counting sibling lcov.info + fallback lcov", () => {
  const ws = fs.mkdtempSync(path.join(tmpRoot, "pilot-dea-"));
  writeFixture(
    ws,
    "coverage/coverage-summary.json",
    JSON.stringify({
      total: {
        lines: { total: 200, covered: 185, skipped: 0, pct: 92.5 },
        statements: { total: 210, covered: 190, skipped: 0, pct: 90.48 },
      },
    }),
  );
  writeFixture(ws, "coverage/lcov.info", "SF:src/analytics.ts\nLF:200\nLH:185\nend_of_record\n");
  writeFixture(
    ws,
    "coverage/vitest-results.json",
    JSON.stringify({
      numTotalTests: 14,
      numPassedTests: 13,
      numFailedTests: 0,
      numPendingTests: 1,
      testResults: [
        { name: "tests/cohort.test.ts", numPassingTests: 9, numFailingTests: 0, numPendingTests: 1 },
        { name: "tests/analytics.integration.test.ts", numPassingTests: 4, numFailingTests: 0, numPendingTests: 0 },
      ],
    }),
  );

  const res = runActionCli(ws, {
    REPOSITORY: "COPUR/den-engagement-analytics",
    COMMIT_SHA: "a".repeat(40),
    MIN_COVERAGE: "85",
  });
  assert.equal(res.status, 0, res.stderr);
  assert.equal(res.outputs["coverage-percent"], "92.50");
  assert.equal(res.outputs["total-tests"], "14");
  assert.equal(res.outputs["unit-tests"], "10");
  assert.equal(res.outputs["integration-tests"], "4");
  assert.equal(res.json.coverage.reports.length, 1);

  const lcovOnly = parseLcovInfo("LF:100\nLH:88\nend_of_record\n", "web/coverage/lcov.info");
  assert.equal(lcovOnly.percent, 88);
  assert.equal(lcovOnly.suite, "web");
});

test("Pilot 3 (den-mail-dispatcher): parses pytest-cov XML/JSON and pytest JUnit XML", () => {
  const ws = fs.mkdtempSync(path.join(tmpRoot, "pilot-dmd-"));
  writeFixture(
    ws,
    "coverage.xml",
    `<?xml version="1.0" ?>
<coverage version="7.6.0" timestamp="1733390000" lines-valid="310" lines-covered="295" line-rate="0.9516" branches-covered="0" branches-valid="0" branch-rate="0" complexity="0"/>`,
  );
  writeFixture(
    ws,
    "pytest-junit.xml",
    `<testsuites><testsuite name="pytest" tests="22" errors="0" failures="0" skipped="0"/></testsuites>`,
  );

  const res = runActionCli(ws, {
    REPOSITORY: "COPUR/den-mail-dispatcher",
    COMMIT_SHA: "b".repeat(40),
    MIN_COVERAGE: "85",
  });
  assert.equal(res.status, 0, res.stderr);
  assert.equal(res.outputs["coverage-percent"], "95.16");
  assert.equal(res.outputs["total-tests"], "22");
  assert.equal(res.json.coverage.reports[0].tool, "pytest-cov");

  const covJson = parsePytestCovJson(JSON.stringify({ totals: { covered_lines: 306, num_statements: 308 } }), "svc/coverage.json");
  assert.equal(covJson.percent, 99.35);
});

test("Pilot 4 (daily-ev-news-serverless-go): deduplicates Go multi-binary coverage.out and parses go test -json", () => {
  const ws = fs.mkdtempSync(path.join(tmpRoot, "pilot-go-"));
  // Block 1 appears twice (unit + integration); deduplication prevents inflating denominator.
  writeFixture(
    ws,
    "coverage.out",
    [
      "mode: set",
      "internal/content/domain/feed.go:10.1,20.2 10 1",
      "internal/content/domain/feed.go:10.1,20.2 10 0",
      "internal/platform/httpjson/codec.go:5.1,15.2 10 0",
      "internal/sharedkernel/tenant.go:1.1,10.2 20 2",
    ].join("\n"),
  );
  writeFixture(
    ws,
    "go-test-events.jsonl",
    [
      JSON.stringify({ Package: "internal/sharedkernel", Test: "TestTenantIdRoundTrip", Action: "pass" }),
      JSON.stringify({ Package: "internal/sharedkernel", Test: "TestTenantIdRoundTrip/valid", Action: "pass" }),
      JSON.stringify({ Package: "internal/content/adapters", Test: "TestTenantIsolationAcrossTenants", Action: "pass" }),
      JSON.stringify({ Package: "contracts", Test: "TestOpenApiContractParity", Action: "pass" }),
    ].join("\n"),
  );

  const res = runActionCli(ws, {
    REPOSITORY: "COPUR/daily-ev-news-serverless-go",
    COMMIT_SHA: "c".repeat(40),
    MIN_COVERAGE: "75",
  });
  assert.equal(res.status, 0, res.stderr);
  assert.equal(res.outputs["coverage-percent"], "75.00");
  assert.equal(res.outputs["total-tests"], "3");
  assert.equal(res.outputs["unit-tests"], "1");
  assert.equal(res.outputs["integration-tests"], "1");
  assert.equal(res.outputs["regression-tests"], "1");

  const funcParsed = parseGoCoverFuncText("pkg/foo.go:10:\tBar\t100.0%\ntotal:\t\t(statements)\t88.4%\n", "cover-func.txt");
  assert.equal(funcParsed.percent, 88.4);
});

test("Pilot 5 (OPF_Agentive_Platform_V4): aggregates multi-module Maven JaCoCo + Vitest + Surefire/Failsafe and exposes P1-23 JSON", () => {
  const ws = fs.mkdtempSync(path.join(tmpRoot, "pilot-opf-"));
  writeFixture(
    ws,
    "cognitive-layer/target/site/jacoco/jacoco.xml",
    `<report name="cognitive-layer"><counter type="LINE" missed="20" covered="180"/></report>`,
  );
  writeFixture(
    ws,
    "ai-patterns/target/site/jacoco/jacoco.xml",
    `<report name="ai-patterns"><counter type="LINE" missed="10" covered="90"/></report>`,
  );
  writeFixture(
    ws,
    "presentation-layer/internal-hitl-dashboard/coverage/coverage-summary.json",
    JSON.stringify({ total: { lines: { total: 100, covered: 88, pct: 88.0 } } }),
  );
  writeFixture(
    ws,
    "cognitive-layer/target/surefire-reports/TEST-DecisionEngineTest.xml",
    `<testsuite name="DecisionEngineTest" tests="12" failures="0" errors="0" skipped="0"/>`,
  );
  writeFixture(
    ws,
    "cognitive-layer/target/failsafe-reports/TEST-DecisionEngineIT.xml",
    `<testsuite name="DecisionEngineIT" tests="5" failures="0" errors="0" skipped="0"/>`,
  );
  writeFixture(
    ws,
    "ai-patterns/target/surefire-reports/TEST-GuardrailRegressionTest.xml",
    `<testsuite name="GuardrailRegressionTest" tests="3" failures="0" errors="0" skipped="0"/>`,
  );

  const res = runActionCli(ws, {
    REPOSITORY: "COPUR/OPF_Agentive_Platform_V4",
    COMMIT_SHA: "d".repeat(40),
    REF_NAME: "main",
    MIN_COVERAGE: "85",
  });
  assert.equal(res.status, 0, res.stderr);
  // Weighted: (180 + 90 + 88) / (200 + 100 + 100) = 358 / 400 = 89.50%
  assert.equal(res.outputs["coverage-percent"], "89.50");
  assert.equal(res.outputs["total-tests"], "20");
  assert.equal(res.outputs["unit-tests"], "12");
  assert.equal(res.outputs["integration-tests"], "5");
  assert.equal(res.outputs["regression-tests"], "3");
  assert.equal(res.json.schemaVersion, "1.0");
  assert.equal(res.json.repository, "COPUR/OPF_Agentive_Platform_V4");
  assert.equal(res.json.coverage.reports.length, 3);
  assert.equal(res.json.ok, true);
});

test("threshold failure & fail-on-missing fail closed while still publishing summary and JSON artifact", () => {
  const ws = fs.mkdtempSync(path.join(tmpRoot, "pilot-fail-"));
  writeFixture(
    ws,
    "merchant-bnpl/build/reports/jacoco/test/jacocoTestReport.xml",
    `<report name="merchant-bnpl"><counter type="LINE" missed="115" covered="839"/></report>`,
  );
  const low = runActionCli(ws, { MIN_COVERAGE: "90" });
  assert.equal(low.status, 1);
  assert.match(low.stderr, /Measured coverage 87\.95% is below required threshold 90%/);
  assert.match(low.markdown, /Status: \*\*FAIL\*\*/);
  assert.equal(low.json.coverage.thresholdPassed, false);
  assert.equal(low.json.ok, false);

  const emptyWs = fs.mkdtempSync(path.join(tmpRoot, "pilot-empty-"));
  const allowMissing = runActionCli(emptyWs, { FAIL_ON_MISSING: "false" });
  assert.equal(allowMissing.status, 0);
  assert.equal(allowMissing.outputs["coverage-percent"], "0.00");

  const rejectMissing = runActionCli(emptyWs, { FAIL_ON_MISSING: "true" });
  assert.equal(rejectMissing.status, 1);
  assert.match(rejectMissing.stderr, /No coverage reports found/);
});

test("individual parser helpers handle malformed or empty inputs cleanly", () => {
  assert.equal(parseJacocoXml("<notjacoco/>", "a.xml"), null);
  assert.equal(parseVitestSummaryJson("{bad json", "a.json"), null);
  assert.equal(parseLcovInfo("SF:foo.ts\n", "lcov.info"), null);
  assert.equal(parsePytestCovJson("{}", "coverage.json"), null);
  assert.equal(parseCoberturaXml("<empty/>", "coverage.xml"), null);
  assert.equal(parseCoberturaXml('<coverage line-rate="0.885"/>', "coverage.xml").percent, 88.5);
  assert.equal(parseGoCoverProfile("not a profile", "coverage.out"), null);
  assert.equal(parseGoCoverFuncText("no total here", "func.txt"), null);
  assert.deepEqual(parseJunitXml("<nope/>", "a.xml"), []);
  assert.deepEqual(parseVitestResultsJson("{}", "a.json"), []);
  assert.deepEqual(parseGoTestJson("not json\n{}", "a.jsonl"), []);

  const md = renderMarkdownSummary(collectSummary({ searchRoot: tmpRoot }));
  assert.match(md, /## Test & Coverage Summary/);
});
