#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const SKIP_DIRS = new Set([
  ".git",
  "node_modules",
  ".gradle",
  ".venv",
  "__pycache__",
  ".fbx-platform",
  ".npm",
  ".pytest_cache",
]);

function round2(n) {
  return Math.round(n * 100) / 100;
}

function classifyTier(relPath, suiteName = "") {
  const hay = `${relPath} ${suiteName}`;
  if (/(?:failsafe-reports|integrationTest|integration[-_/.]|IntegrationTest\b|TestTenantIsolation|IT\.xml$)/i.test(hay)) {
    return "integration";
  }
  if (/(?:regression|parity|contract[-_/.]?test|Contracts?AndArchTest|ContractTest|e2e)/i.test(hay)) {
    return "regression";
  }
  return "unit";
}

function walkFiles(rootDir) {
  const out = [];
  const stack = [rootDir];
  while (stack.length > 0) {
    const dir = stack.pop();
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    entries.sort((a, b) => a.name.localeCompare(b.name));
    for (const entry of entries) {
      if (entry.isDirectory()) {
        if (!SKIP_DIRS.has(entry.name)) {
          stack.push(path.join(dir, entry.name));
        }
      } else if (entry.isFile()) {
        out.push(path.join(dir, entry.name));
      }
    }
  }
  return out.sort();
}

function moduleLabelFromRel(relPath) {
  const parts = relPath.split(path.sep);
  for (const marker of ["build", "target", "coverage", ".coverage"]) {
    const idx = parts.indexOf(marker);
    if (idx > 0) {
      return parts.slice(0, idx).join("/");
    }
    if (idx === 0) {
      return "root";
    }
  }
  const dir = path.dirname(relPath);
  return dir === "." ? path.basename(relPath) : dir;
}

function parseXmlAttributes(raw) {
  const attrs = {};
  const re = /([A-Za-z0-9_:-]+)\s*=\s*"([^"]*)"/g;
  for (const m of raw.matchAll(re)) {
    attrs[m[1]] = m[2];
  }
  return attrs;
}

export function parseJacocoXml(xmlText, relPath) {
  if (!/<report\b/i.test(xmlText) || !/<counter\b/i.test(xmlText)) {
    return null;
  }
  // Remove nested <group> and <package> elements so only root <report> <counter> tags remain.
  const stripped = xmlText
    .replace(/<package\b[\s\S]*?<\/package>/g, "")
    .replace(/<group\b[\s\S]*?<\/group>/g, "");
  const counters = {};
  for (const m of stripped.matchAll(/<counter\s+([^/>]+?)\/>/g)) {
    const attrs = parseXmlAttributes(m[1]);
    if (!attrs.type) continue;
    const missed = Number.parseInt(attrs.missed ?? "0", 10);
    const covered = Number.parseInt(attrs.covered ?? "0", 10);
    counters[attrs.type] = {
      covered,
      missed,
      total: covered + missed,
    };
  }
  const primary = counters.LINE ?? counters.INSTRUCTION ?? counters.BRANCH;
  if (!primary || primary.total <= 0) {
    return null;
  }
  return {
    tool: "jacoco",
    suite: moduleLabelFromRel(relPath),
    metric: counters.LINE ? "LINE" : counters.INSTRUCTION ? "INSTRUCTION" : "BRANCH",
    covered: primary.covered,
    total: primary.total,
    percent: round2((primary.covered * 100.0) / primary.total),
    source: relPath,
  };
}

export function parseVitestSummaryJson(jsonText, relPath) {
  let data;
  try {
    data = JSON.parse(jsonText);
  } catch {
    return null;
  }
  const totalBlock = data?.total;
  if (!totalBlock || typeof totalBlock !== "object") {
    return null;
  }
  const metricEntry = totalBlock.lines ?? totalBlock.statements ?? totalBlock.functions ?? totalBlock.branches;
  if (!metricEntry || typeof metricEntry !== "object") {
    return null;
  }
  const total = Number(metricEntry.total ?? 0);
  const covered = Number(metricEntry.covered ?? 0);
  const pct = typeof metricEntry.pct === "number" ? round2(metricEntry.pct) : total > 0 ? round2((covered * 100.0) / total) : 0;
  return {
    tool: "vitest",
    suite: moduleLabelFromRel(relPath),
    metric: totalBlock.lines ? "LINES" : "STATEMENTS",
    covered,
    total,
    percent: pct,
    source: relPath,
  };
}

export function parseLcovInfo(lcovText, relPath) {
  let lf = 0;
  let lh = 0;
  for (const line of lcovText.split(/\r?\n/)) {
    if (line.startsWith("LF:")) {
      lf += Number.parseInt(line.slice(3).trim(), 10) || 0;
    } else if (line.startsWith("LH:")) {
      lh += Number.parseInt(line.slice(3).trim(), 10) || 0;
    }
  }
  if (lf <= 0) {
    return null;
  }
  return {
    tool: "vitest",
    suite: moduleLabelFromRel(relPath),
    metric: "LCOV_LINES",
    covered: lh,
    total: lf,
    percent: round2((lh * 100.0) / lf),
    source: relPath,
  };
}

export function parsePytestCovJson(jsonText, relPath) {
  let data;
  try {
    data = JSON.parse(jsonText);
  } catch {
    return null;
  }
  const totals = data?.totals;
  if (!totals || typeof totals !== "object") {
    return null;
  }
  const total = Number(totals.num_statements ?? 0);
  const covered = Number(totals.covered_lines ?? 0);
  if (total <= 0 && typeof totals.percent_covered !== "number") {
    return null;
  }
  const pct = total > 0 ? round2((covered * 100.0) / total) : round2(totals.percent_covered);
  return {
    tool: "pytest-cov",
    suite: moduleLabelFromRel(relPath),
    metric: "LINES",
    covered,
    total,
    percent: pct,
    source: relPath,
  };
}

export function parseCoberturaXml(xmlText, relPath) {
  const m = xmlText.match(/<coverage\b([^>]*)>/i);
  if (!m) {
    return null;
  }
  const attrs = parseXmlAttributes(m[1]);
  const total = Number.parseInt(attrs["lines-valid"] ?? "0", 10);
  const covered = Number.parseInt(attrs["lines-covered"] ?? "0", 10);
  const lineRate = Number.parseFloat(attrs["line-rate"] ?? "NaN");
  if (total > 0) {
    return {
      tool: "pytest-cov",
      suite: moduleLabelFromRel(relPath),
      metric: "LINES",
      covered,
      total,
      percent: round2((covered * 100.0) / total),
      source: relPath,
    };
  }
  if (!Number.isNaN(lineRate)) {
    return {
      tool: "pytest-cov",
      suite: moduleLabelFromRel(relPath),
      metric: "LINE_RATE",
      covered: null,
      total: null,
      percent: round2(lineRate * 100.0),
      source: relPath,
    };
  }
  return null;
}

export function parseGoCoverProfile(profileText, relPath) {
  const lines = profileText.split(/\r?\n/);
  let hasMode = false;
  const blocks = new Map();
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) continue;
    if (line.startsWith("mode:")) {
      hasMode = true;
      continue;
    }
    const colonIdx = line.indexOf(":");
    if (colonIdx <= 0) continue;
    const loc = line.slice(0, colonIdx);
    const parts = line.slice(colonIdx + 1).trim().split(/\s+/);
    if (parts.length !== 3) continue;
    const stmts = Number.parseInt(parts[1], 10);
    const hits = Number.parseInt(parts[2], 10);
    if (Number.isNaN(stmts) || Number.isNaN(hits)) continue;
    const key = `${loc}:${parts[0]}`;
    const existing = blocks.get(key);
    if (!existing) {
      blocks.set(key, { stmts, covered: hits > 0 });
    } else if (hits > 0) {
      existing.covered = true;
    }
  }
  if (!hasMode || blocks.size === 0) {
    return null;
  }
  let total = 0;
  let covered = 0;
  for (const blk of blocks.values()) {
    total += blk.stmts;
    if (blk.covered) covered += blk.stmts;
  }
  if (total <= 0) return null;
  return {
    tool: "go-cover",
    suite: moduleLabelFromRel(relPath),
    metric: "STATEMENTS",
    covered,
    total,
    percent: round2((covered * 100.0) / total),
    source: relPath,
  };
}

export function parseGoCoverFuncText(funcText, relPath) {
  const m = funcText.match(/^total:\s+\(statements\)\s+([0-9]+(?:\.[0-9]+)?)%/m);
  if (!m) {
    return null;
  }
  return {
    tool: "go-cover",
    suite: moduleLabelFromRel(relPath),
    metric: "STATEMENTS",
    covered: null,
    total: null,
    percent: round2(Number.parseFloat(m[1])),
    source: relPath,
  };
}

export function parseJunitXml(xmlText, relPath) {
  if (!/<testsuite\b/i.test(xmlText)) {
    return [];
  }
  const results = [];
  for (const m of xmlText.matchAll(/<testsuite\b([^>]*)>/gi)) {
    const attrs = parseXmlAttributes(m[1]);
    const tests = Number.parseInt(attrs.tests ?? "0", 10);
    const failures = Number.parseInt(attrs.failures ?? "0", 10);
    const errors = Number.parseInt(attrs.errors ?? "0", 10);
    const skipped = Number.parseInt(attrs.skipped ?? attrs.disabled ?? "0", 10);
    if (tests <= 0 && failures === 0 && errors === 0 && skipped === 0) continue;
    const failed = failures + errors;
    const passed = Math.max(0, tests - failed - skipped);
    const tier = classifyTier(relPath, attrs.name ?? "");
    results.push({
      framework: "junit-xml",
      suite: attrs.name || moduleLabelFromRel(relPath),
      tier,
      total: tests,
      passed,
      failed,
      skipped,
      source: relPath,
    });
  }
  return results;
}

export function parseVitestResultsJson(jsonText, relPath) {
  let data;
  try {
    data = JSON.parse(jsonText);
  } catch {
    return [];
  }
  if (typeof data?.numTotalTests !== "number" || !Array.isArray(data?.testResults)) {
    return [];
  }
  const tiers = {
    unit: { passed: 0, failed: 0, skipped: 0, total: 0 },
    integration: { passed: 0, failed: 0, skipped: 0, total: 0 },
    regression: { passed: 0, failed: 0, skipped: 0, total: 0 },
  };
  for (const suite of data.testResults) {
    const tier = classifyTier(relPath, suite?.name ?? "");
    const assertions = Array.isArray(suite?.assertionResults) ? suite.assertionResults : [];
    if (assertions.length > 0) {
      for (const a of assertions) {
        tiers[tier].total += 1;
        if (a.status === "passed") tiers[tier].passed += 1;
        else if (a.status === "failed") tiers[tier].failed += 1;
        else tiers[tier].skipped += 1;
      }
    } else {
      const p = Number(suite?.numPassingTests ?? 0);
      const f = Number(suite?.numFailingTests ?? 0);
      const s = Number(suite?.numPendingTests ?? 0) + Number(suite?.numTodoTests ?? 0);
      const t = p + f + s;
      tiers[tier].passed += p;
      tiers[tier].failed += f;
      tiers[tier].skipped += s;
      tiers[tier].total += t;
    }
  }
  const out = [];
  for (const [tier, counts] of Object.entries(tiers)) {
    if (counts.total > 0) {
      out.push({
        framework: "vitest-json",
        suite: `${moduleLabelFromRel(relPath)} (${tier})`,
        tier,
        ...counts,
        source: relPath,
      });
    }
  }
  if (out.length === 0 && data.numTotalTests > 0) {
    const failed = Number(data.numFailedTests ?? 0);
    const skipped = Number(data.numPendingTests ?? 0) + Number(data.numTodoTests ?? 0);
    const passed = Number(data.numPassedTests ?? Math.max(0, data.numTotalTests - failed - skipped));
    out.push({
      framework: "vitest-json",
      suite: moduleLabelFromRel(relPath),
      tier: classifyTier(relPath),
      total: data.numTotalTests,
      passed,
      failed,
      skipped,
      source: relPath,
    });
  }
  return out;
}

export function parseGoTestJson(ndjsonText, relPath) {
  const tiers = {
    unit: { passed: 0, failed: 0, skipped: 0, total: 0 },
    integration: { passed: 0, failed: 0, skipped: 0, total: 0 },
    regression: { passed: 0, failed: 0, skipped: 0, total: 0 },
  };
  let matched = 0;
  for (const raw of ndjsonText.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line.startsWith("{")) continue;
    let ev;
    try {
      ev = JSON.parse(line);
    } catch {
      continue;
    }
    if (!ev.Test || ev.Test.includes("/")) continue;
    if (ev.Action !== "pass" && ev.Action !== "fail" && ev.Action !== "skip") continue;
    matched += 1;
    const tier = classifyTier(relPath, `${ev.Package ?? ""} ${ev.Test}`);
    tiers[tier].total += 1;
    if (ev.Action === "pass") tiers[tier].passed += 1;
    else if (ev.Action === "fail") tiers[tier].failed += 1;
    else tiers[tier].skipped += 1;
  }
  if (matched === 0) return [];
  return Object.entries(tiers)
    .filter(([, c]) => c.total > 0)
    .map(([tier, counts]) => ({
      framework: "go-test-json",
      suite: `${moduleLabelFromRel(relPath)} (${tier})`,
      tier,
      ...counts,
      source: relPath,
    }));
}

export function collectSummary({
  searchRoot = ".",
  minCoverage = null,
  failOnMissing = false,
  repository = "",
  commitSha = "",
  refName = "",
  title = "Test & Coverage Summary",
} = {}) {
  const absRoot = path.resolve(searchRoot);
  const allFiles = walkFiles(absRoot);

  const coverageByDirAndTool = new Map();
  const testSuites = [];

  for (const absPath of allFiles) {
    const relPath = path.relative(absRoot, absPath);
    const base = path.basename(absPath);
    const lowerBase = base.toLowerCase();
    const dir = path.dirname(relPath);

    if (lowerBase === "coverage-summary.json") {
      const parsed = parseVitestSummaryJson(fs.readFileSync(absPath, "utf8"), relPath);
      if (parsed) coverageByDirAndTool.set(`vitest:${dir}`, parsed);
      continue;
    }
    if (lowerBase === "lcov.info") {
      if (!coverageByDirAndTool.has(`vitest:${dir}`)) {
        const parsed = parseLcovInfo(fs.readFileSync(absPath, "utf8"), relPath);
        if (parsed) coverageByDirAndTool.set(`vitest:${dir}`, parsed);
      }
      continue;
    }
    if (lowerBase === "coverage.json") {
      const parsed = parsePytestCovJson(fs.readFileSync(absPath, "utf8"), relPath);
      if (parsed) coverageByDirAndTool.set(`pytest-cov:${dir}`, parsed);
      continue;
    }
    if (lowerBase === "coverage.xml") {
      if (!coverageByDirAndTool.has(`pytest-cov:${dir}`)) {
        const parsed = parseCoberturaXml(fs.readFileSync(absPath, "utf8"), relPath);
        if (parsed) coverageByDirAndTool.set(`pytest-cov:${dir}`, parsed);
      }
      continue;
    }
    if (lowerBase === "coverage.out" || lowerBase.endsWith(".coverprofile")) {
      const parsed = parseGoCoverProfile(fs.readFileSync(absPath, "utf8"), relPath);
      if (parsed) coverageByDirAndTool.set(`go-cover:${dir}`, parsed);
      continue;
    }
    if (/cover.*func.*\.txt$/i.test(lowerBase)) {
      if (!coverageByDirAndTool.has(`go-cover:${dir}`)) {
        const parsed = parseGoCoverFuncText(fs.readFileSync(absPath, "utf8"), relPath);
        if (parsed) coverageByDirAndTool.set(`go-cover:${dir}`, parsed);
      }
      continue;
    }
    if (lowerBase.endsWith(".xml")) {
      const xmlText = fs.readFileSync(absPath, "utf8");
      if (lowerBase.includes("jacoco")) {
        const parsed = parseJacocoXml(xmlText, relPath);
        if (parsed) coverageByDirAndTool.set(`jacoco:${relPath}`, parsed);
        continue;
      }
      if (/cobertura|coverage/i.test(lowerBase) && /<coverage\b/i.test(xmlText)) {
        const parsed = parseCoberturaXml(xmlText, relPath);
        if (parsed) coverageByDirAndTool.set(`pytest-cov:${dir}`, parsed);
        continue;
      }
      const junitSuites = parseJunitXml(xmlText, relPath);
      if (junitSuites.length > 0) {
        testSuites.push(...junitSuites);
      }
      continue;
    }
    if (lowerBase.endsWith(".json") || lowerBase.endsWith(".jsonl")) {
      const text = fs.readFileSync(absPath, "utf8");
      if (lowerBase.endsWith(".json")) {
        const vitestSuites = parseVitestResultsJson(text, relPath);
        if (vitestSuites.length > 0) {
          testSuites.push(...vitestSuites);
          continue;
        }
      }
      if (lowerBase.includes("go-test") || lowerBase.includes("test-events") || lowerBase.endsWith(".jsonl")) {
        const goSuites = parseGoTestJson(text, relPath);
        if (goSuites.length > 0) {
          testSuites.push(...goSuites);
        }
      }
    }
  }

  const coverageReports = [...coverageByDirAndTool.values()].sort((a, b) =>
    `${a.tool}:${a.suite}`.localeCompare(`${b.tool}:${b.suite}`),
  );

  let totalCovered = 0;
  let totalItems = 0;
  let pctOnlySum = 0;
  let pctOnlyCount = 0;
  for (const r of coverageReports) {
    if (typeof r.covered === "number" && typeof r.total === "number" && r.total > 0) {
      totalCovered += r.covered;
      totalItems += r.total;
    } else {
      pctOnlySum += r.percent;
      pctOnlyCount += 1;
    }
  }

  let overallPercent = null;
  if (totalItems > 0) {
    overallPercent = round2((totalCovered * 100.0) / totalItems);
  } else if (pctOnlyCount > 0) {
    overallPercent = round2(pctOnlySum / pctOnlyCount);
  }

  const tiers = {
    unit: { total: 0, passed: 0, failed: 0, skipped: 0 },
    integration: { total: 0, passed: 0, failed: 0, skipped: 0 },
    regression: { total: 0, passed: 0, failed: 0, skipped: 0 },
  };
  for (const s of testSuites) {
    const t = tiers[s.tier] ?? tiers.unit;
    t.total += s.total;
    t.passed += s.passed;
    t.failed += s.failed;
    t.skipped += s.skipped;
  }

  const totalTests = tiers.unit.total + tiers.integration.total + tiers.regression.total;
  const passedTests = tiers.unit.passed + tiers.integration.passed + tiers.regression.passed;
  const failedTests = tiers.unit.failed + tiers.integration.failed + tiers.regression.failed;
  const skippedTests = tiers.unit.skipped + tiers.integration.skipped + tiers.regression.skipped;

  const thresholdNum = minCoverage !== null && minCoverage !== "" ? Number.parseFloat(String(minCoverage)) : null;
  let thresholdPassed = true;
  if (thresholdNum !== null && !Number.isNaN(thresholdNum)) {
    thresholdPassed = overallPercent !== null && overallPercent >= thresholdNum;
  }
  const missingFailed = failOnMissing && coverageReports.length === 0;

  return {
    schemaVersion: "1.0",
    title,
    generatedAt: new Date().toISOString(),
    repository,
    commitSha,
    refName,
    coverage: {
      overallPercent,
      covered: totalCovered,
      total: totalItems,
      minThreshold: thresholdNum !== null && !Number.isNaN(thresholdNum) ? thresholdNum : null,
      thresholdPassed,
      reports: coverageReports,
    },
    tests: {
      total: totalTests,
      passed: passedTests,
      failed: failedTests,
      skipped: skippedTests,
      tiers,
    },
    suites: testSuites,
    ok: thresholdPassed && !missingFailed,
    missingCoverage: coverageReports.length === 0,
  };
}

export function renderMarkdownSummary(summary) {
  const lines = [];
  lines.push(`## ${summary.title}`);
  lines.push("");
  const covLabel = summary.coverage.overallPercent !== null ? `${summary.coverage.overallPercent.toFixed(2)}%` : "N/A";
  const statusLabel = summary.ok ? "PASS" : "FAIL";
  const meta = [];
  if (summary.repository) meta.push(`Repo: \`${summary.repository}\``);
  if (summary.commitSha) meta.push(`Commit: \`${summary.commitSha.slice(0, 12)}\``);
  if (summary.coverage.minThreshold !== null) meta.push(`Floor: \`>= ${summary.coverage.minThreshold.toFixed(2)}%\``);
  meta.push(`Status: **${statusLabel}**`);
  lines.push(`**Measured Coverage:** \`${covLabel}\` | **Tests:** \`${summary.tests.passed}/${summary.tests.total} passed\` (${summary.tests.failed} failed, ${summary.tests.skipped} skipped) | ${meta.join(" · ")}`);
  lines.push("");

  lines.push("### Coverage Breakdown");
  lines.push("");
  if (summary.coverage.reports.length === 0) {
    lines.push("_No coverage reports discovered (`jacoco`, `vitest`, `pytest-cov`, or `go cover`)._");
  } else {
    lines.push("| Suite / Module | Ecosystem | Metric | Covered | Total | Coverage % |");
    lines.push("|---|---|---|---:|---:|---:|");
    for (const r of summary.coverage.reports) {
      const cov = r.covered !== null ? String(r.covered) : "-";
      const tot = r.total !== null ? String(r.total) : "-";
      lines.push(`| \`${r.suite}\` | ${r.tool} | ${r.metric} | ${cov} | ${tot} | **${r.percent.toFixed(2)}%** |`);
    }
  }
  lines.push("");

  lines.push("### Test Counts by Tier");
  lines.push("");
  lines.push("| Tier | Passed | Failed | Skipped | Total |");
  lines.push("|---|---:|---:|---:|---:|");
  for (const tierName of ["unit", "integration", "regression"]) {
    const t = summary.tests.tiers[tierName];
    lines.push(`| ${tierName} | ${t.passed} | ${t.failed} | ${t.skipped} | ${t.total} |`);
  }
  lines.push(`| **total** | **${summary.tests.passed}** | **${summary.tests.failed}** | **${summary.tests.skipped}** | **${summary.tests.total}** |`);
  lines.push("");
  return `${lines.join("\n")}\n`;
}

function main() {
  const args = process.argv.slice(2);
  const opts = {
    searchRoot: process.env.SEARCH_ROOT || ".",
    summaryJsonPath: process.env.SUMMARY_JSON_PATH || "coverage-summary.json",
    minCoverage: process.env.MIN_COVERAGE || "",
    failOnMissing: String(process.env.FAIL_ON_MISSING || "false").toLowerCase() === "true",
    writeStepSummary: String(process.env.WRITE_STEP_SUMMARY || "true").toLowerCase() === "true",
    repository: process.env.REPOSITORY || process.env.GITHUB_REPOSITORY || "",
    commitSha: process.env.COMMIT_SHA || process.env.GITHUB_SHA || "",
    refName: process.env.REF_NAME || process.env.GITHUB_REF_NAME || "",
    title: process.env.SUMMARY_TITLE || "Test & Coverage Summary",
  };
  for (let i = 0; i < args.length; i += 2) {
    const flag = args[i];
    const val = args[i + 1];
    if (flag === "--root") opts.searchRoot = val;
    else if (flag === "--summary-json") opts.summaryJsonPath = val;
    else if (flag === "--min-coverage") opts.minCoverage = val;
    else if (flag === "--fail-on-missing") opts.failOnMissing = val === "true";
    else if (flag === "--write-step-summary") opts.writeStepSummary = val === "true";
    else if (flag === "--title") opts.title = val;
    else if (flag === "--repository") opts.repository = val;
    else if (flag === "--commit-sha") opts.commitSha = val;
    else if (flag === "--ref-name") opts.refName = val;
  }

  const summary = collectSummary(opts);
  const markdown = renderMarkdownSummary(summary);

  const absJsonOut = path.resolve(opts.summaryJsonPath);
  fs.mkdirSync(path.dirname(absJsonOut), { recursive: true });
  fs.writeFileSync(absJsonOut, `${JSON.stringify(summary, null, 2)}\n`, "utf8");

  const stepSummaryPath = process.env.GITHUB_STEP_SUMMARY;
  if (opts.writeStepSummary && stepSummaryPath) {
    fs.appendFileSync(stepSummaryPath, markdown, "utf8");
  }

  const githubOutput = process.env.GITHUB_OUTPUT;
  if (githubOutput) {
    const covOut = summary.coverage.overallPercent !== null ? summary.coverage.overallPercent.toFixed(2) : "0.00";
    const lines = [
      `coverage-percent=${covOut}`,
      `total-tests=${summary.tests.total}`,
      `unit-tests=${summary.tests.tiers.unit.total}`,
      `integration-tests=${summary.tests.tiers.integration.total}`,
      `regression-tests=${summary.tests.tiers.regression.total}`,
      `failed-tests=${summary.tests.failed}`,
      `skipped-tests=${summary.tests.skipped}`,
      `summary-json-path=${opts.summaryJsonPath}`,
    ];
    fs.appendFileSync(githubOutput, `${lines.join("\n")}\n`, "utf8");
  }

  process.stdout.write(markdown);

  if (summary.missingCoverage && opts.failOnMissing) {
    process.stderr.write("::error::No coverage reports found and fail-on-missing=true\n");
    process.exit(1);
  }
  if (!summary.coverage.thresholdPassed) {
    const measured = summary.coverage.overallPercent !== null ? summary.coverage.overallPercent.toFixed(2) : "N/A";
    process.stderr.write(
      `::error::Measured coverage ${measured}% is below required threshold ${summary.coverage.minThreshold}%\n`,
    );
    process.exit(1);
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
