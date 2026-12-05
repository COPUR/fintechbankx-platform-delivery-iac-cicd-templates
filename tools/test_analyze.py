import contextlib
import importlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def _ensure_gherkin_available():
    try:
        import gherkin.parser  # noqa: F401
        import gherkin.pickles.compiler  # noqa: F401
        import gherkin.token_scanner  # noqa: F401
        return
    except ImportError:
        pass

    class TokenScanner:
        def __init__(self, text):
            self.text = text

    class Parser:
        def parse(self, scanner):
            text = scanner.text
            if "INVALID_GHERKIN_SYNTAX" in text:
                raise ValueError("unexpected syntax")
            lines = text.splitlines()
            ftags = []
            feat_desc = []
            children = []
            pend_tags = []
            feat_name = None
            in_feat_header = False
            cur = None
            in_examples = False
            ex_headers = None
            ex_rows = []

            def flush_scenario():
                nonlocal cur, in_examples, ex_headers, ex_rows
                if cur is None:
                    return
                if ex_headers is not None:
                    cur["examples"] = [{"tableHeader": ex_headers, "tableBody": ex_rows}]
                children.append(
                    {"background": cur} if cur["keyword"] == "Background" else {"scenario": cur}
                )
                cur = None
                in_examples = False
                ex_headers = None
                ex_rows = []

            for raw in lines:
                s = raw.strip()
                if not s or s.startswith("#"):
                    continue
                if s.startswith("@"):
                    pend_tags.extend({"name": tok} for tok in s.split())
                    continue
                if s.startswith("Feature:"):
                    ftags = pend_tags
                    pend_tags = []
                    feat_name = s.split(":", 1)[1].strip()
                    in_feat_header = True
                    continue
                if s.startswith("Background:"):
                    in_feat_header = False
                    flush_scenario()
                    cur = {"keyword": "Background", "name": "", "tags": [], "steps": []}
                    continue
                if s.startswith(("Scenario Outline:", "Scenario Template:", "Scenario:", "Example:")):
                    in_feat_header = False
                    flush_scenario()
                    kw, nm = s.split(":", 1)
                    cur = {"keyword": kw.strip(), "name": nm.strip(), "tags": pend_tags, "steps": []}
                    pend_tags = []
                    continue
                if s.startswith("Examples:"):
                    in_examples = True
                    ex_headers = None
                    ex_rows = []
                    continue
                if in_examples and s.startswith("|"):
                    cells = [c.strip() for c in s.strip("|").split("|")]
                    if ex_headers is None:
                        ex_headers = cells
                    else:
                        ex_rows.append(cells)
                    continue
                if cur is not None and any(
                    s.startswith(p) for p in ("Given ", "When ", "Then ", "And ", "But ", "* ")
                ):
                    cur["steps"].append({"text": s.split(" ", 1)[1].strip()})
                    continue
                if in_feat_header:
                    feat_desc.append(s)

            flush_scenario()
            if feat_name is None:
                raise ValueError("missing Feature")
            return {
                "feature": {
                    "name": feat_name,
                    "tags": ftags,
                    "description": "\n".join(feat_desc),
                    "children": children,
                }
            }

    class Compiler:
        def compile(self, doc):
            feat = doc["feature"]
            bg_steps = []
            pickles = []
            for ch in feat["children"]:
                if "background" in ch:
                    bg_steps = list(ch["background"]["steps"])
                    continue
                sc = ch.get("scenario")
                if not sc:
                    continue
                examples = sc.get("examples") or []
                if examples:
                    hdr = examples[0]["tableHeader"]
                    for row in examples[0]["tableBody"]:
                        mapping = dict(zip(hdr, row))
                        steps = []
                        for st in bg_steps + sc["steps"]:
                            txt = st["text"]
                            for k, v in mapping.items():
                                txt = txt.replace(f"<{k}>", v)
                            steps.append({"text": txt})
                        pickles.append({"name": sc["name"], "steps": steps})
                else:
                    pickles.append({"name": sc["name"], "steps": list(bg_steps + sc["steps"])})
            return pickles

    gherkin_mod = types.ModuleType("gherkin")
    parser_mod = types.ModuleType("gherkin.parser")
    parser_mod.Parser = Parser
    pickles_mod = types.ModuleType("gherkin.pickles")
    compiler_mod = types.ModuleType("gherkin.pickles.compiler")
    compiler_mod.Compiler = Compiler
    scanner_mod = types.ModuleType("gherkin.token_scanner")
    scanner_mod.TokenScanner = TokenScanner
    sys.modules["gherkin"] = gherkin_mod
    sys.modules["gherkin.parser"] = parser_mod
    sys.modules["gherkin.pickles"] = pickles_mod
    sys.modules["gherkin.pickles.compiler"] = compiler_mod
    sys.modules["gherkin.token_scanner"] = scanner_mod


_ensure_gherkin_available()
analyze = importlib.import_module("analyze")  # noqa: E402


class AnalyzeTests(unittest.TestCase):
    def test_template_normalizes_quotes_currencies_and_numbers(self):
        self.assertEqual(
            analyze.template('user "ali" pays 12.50 AED with 2x retries and -3 delta'),
            'user "{p}" pays {n} {n} with {n} retries and {n} delta',
        )

    def test_main_analyzes_valid_adm_issues_and_near_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "ignore").mkdir()
            (root / "ignore" / "00_skip.feature").write_text("Feature: Ignored\n", encoding="utf-8")

            # Valid feature + ADM subdir feature sharing a step across families
            (root / "opf" / "adm").mkdir(parents=True)
            (root / "opf" / "01_consent.feature").write_text(
                "@mvp @opf\n"
                "Feature: OPF Consent\n"
                "  As a customer\n"
                "  I want consent validation\n"
                "  So that access is audited\n\n"
                "  Background:\n"
                "    Given platform event bus is healthy\n\n"
                "  @p0 @smoke @mvp-v0.1\n"
                "  Scenario: Reject invalid token and refund\n"
                "    When customer sends 100 AED transfer\n"
                "    Then status 403 is returned and refund triggers\n"
                "    And transaction log records transfer attempt cleanly\n",
                encoding="utf-8",
            )
            (root / "opf" / "adm" / "02_adm_a.feature").write_text(
                "@mvp @opf @adm-a\n"
                "Feature: OPF ADM Phase A\n"
                "  As an architect\n"
                "  I want governance tracking\n"
                "  So that boundaries stay clean\n\n"
                "  Background:\n"
                "    Given platform event bus is healthy\n\n"
                "  @p1 @regression @mvp-v0.1\n"
                "  Scenario Outline: Refused cross check\n"
                "    When client sends <amt> TRY payment\n"
                "    Then request is rejected\n"
                "    Examples:\n"
                "      | amt |\n"
                "      | 50  |\n",
                encoding="utf-8",
            )

            # Second family sharing a step + near-duplicate wording
            (root / "msf").mkdir()
            (root / "msf" / "01_shared.feature").write_text(
                "@mvp @msf\n"
                "Feature: MSF Compensation\n"
                "  As a member\n"
                "  I want compensation rules\n"
                "  So that balances reconcile\n\n"
                "  Background:\n"
                "    Given platform event bus is healthy\n\n"
                "  @p0 @e2e @mvp-v0.1\n"
                "  Scenario: Declined request compensates cleanly\n"
                "    When transaction logs record transfer attempt cleanly\n"
                "    Then request is declined and compensation runs\n",
                encoding="utf-8",
            )

            # Feature exercising issue detectors + parse error file
            (root / "cbdc").mkdir()
            (root / "cbdc" / "01_issues.feature").write_text(
                "@cbdc\n"
                "Feature: Incomplete Feature\n"
                "  @smoke\n"
                "  Scenario: Long UI scenario\n"
                "    Given customer opens portal\n"
                "    When user clicks the submit button\n"
                "    And step three runs\n"
                "    And step four runs\n"
                "    And step five runs\n"
                "    And step six runs\n"
                "    And step seven runs\n"
                "    And step eight runs\n"
                "    And step nine runs\n\n"
                "  @p1 @e2e @mvp-v0.1\n"
                "  Scenario Outline: Missing examples outline\n"
                "    Given value \"<x>\"\n",
                encoding="utf-8",
            )
            (root / "cbdc" / "02_broken.feature").write_text(
                "INVALID_GHERKIN_SYNTAX\n:::\n", encoding="utf-8"
            )

            prev_cwd = os.getcwd()
            buf = io.StringIO()
            try:
                os.chdir(root)
                with mock.patch.object(sys, "argv", ["analyze.py", "--gen-steps"]):
                    with contextlib.redirect_stdout(buf):
                        analyze.main()
            finally:
                os.chdir(prev_cwd)

            self.assertIn("tools/steplib.py --gen", buf.getvalue())
            report = json.loads((root / "reports" / "analysis.json").read_text(encoding="utf-8"))
            self.assertEqual(report["features"], 4)
            self.assertEqual(len(report["parse_errors"]), 1)
            self.assertGreaterEqual(report["shared_across_families"], 1)
            self.assertIn("tag-hygiene", report["issues"])
            self.assertIn("narrative", report["issues"])
            self.assertIn("background", report["issues"])
            self.assertIn("long-scenario", report["issues"])
            self.assertIn("imperative-ui", report["issues"])
            self.assertIn("outline", report["issues"])
            self.assertIn("missing-negative", report["issues"])
            self.assertIn("missing-compensation", report["issues"])
            self.assertGreaterEqual(len(report["near_duplicates"]), 1)

    def test_gen_steps_writes_common_and_family_step_modules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prev_cwd = os.getcwd()
            try:
                os.chdir(root)
                analyze.gen_steps(
                    ['"{p}" pays {n} {n}', "system checks 'health' cleanly"],
                    {
                        '"{p}" pays {n} {n}': {"opf", "msf"},
                        "system checks 'health' cleanly": {"evpnc"},
                    },
                )
            finally:
                os.chdir(prev_cwd)

            common = (root / "steps" / "common_steps.py").read_text(encoding="utf-8")
            evpnc = (root / "steps" / "evpnc_steps.py").read_text(encoding="utf-8")
            self.assertIn("@step('\"{a1:Q}\" pays {a2:N} {a3:N}')", common)
            self.assertIn("def step_common_0(context, **kw):", common)
            self.assertIn("\\'health\\'", evpnc)
            self.assertIn("NotImplementedError('wire me: evpnc')", evpnc)


if __name__ == "__main__":
    unittest.main()
