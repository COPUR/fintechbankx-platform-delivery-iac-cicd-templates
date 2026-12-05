import contextlib
import importlib
import io
import json
import os
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from test_analyze import _ensure_gherkin_available  # noqa: E402

_ensure_gherkin_available()
steplib = importlib.import_module("steplib")  # noqa: E402


class _FakeMatcher:
    def __init__(self, pattern):
        self.pattern = pattern
        esc = re.escape(pattern)
        esc = re.sub(r"\\\{[^}]+\\\}", r".+", esc)
        self._rx = re.compile("^" + esc + "$")

    def parse(self, text):
        return {} if self._rx.match(text) else None


class SteplibTests(unittest.TestCase):
    def test_verb_slot_and_to_pattern_typed_slots(self):
        # Skip -ing forms and verbs inside quotes; convert perfect before present
        self.assertEqual(steplib.verb_slot('pending requests "requests" stay'), 'pending requests "requests" stay')
        self.assertEqual(steplib.verb_slot('customer "c1" has requested a consent'), 'customer "c1" {act:Requests} a consent')

        self.assertEqual(steplib.to_pattern("the request is rejected as a conflict"), "the request is {outcome:Outcome}")
        self.assertEqual(
            steplib.to_pattern('consent "C-1" has status "Authorised"'),
            '{entity:Entity} "{value:Q}" has status "{status:Q}"',
        )
        self.assertEqual(
            steplib.to_pattern('customer "alice" has passed KYC'),
            '{role:Role} "{value:Q}" has passed KYC',
        )
        self.assertEqual(
            steplib.to_pattern('deposit account "acc-1" is credited with 25.50 AED and 10.5 kWh at 15% and 1.25 rate for 3 days'),
            'deposit account "{account_ref:Q}" is {direction:Direction} with {amount:Money} and {energy:Energy} at {rate:Percent} and {x:Decimal} rate for {n:d} days',
        )
        self.assertEqual(steplib.to_pattern("the PSP will decline the pre-authorisation"), "the PSP will decline the {stage:PspStage}")
        self.assertEqual(steplib.to_pattern("reads the transactions of account"), "{act:Reads} the {data:AisData} of account")
        self.assertEqual(steplib.to_pattern('an event "evt.test.v1" emits'), '{presence:Presence} event "{topic:Q}" emits')
        self.assertEqual(steplib.to_pattern("caller acts without data-sharing consent"), "caller acts {consent_mode:WithWithout} data-sharing consent")
        self.assertEqual(steplib.to_pattern('the payee check result is "Match"'), 'the {kind:ResultKind} is "{value:Q}"')
        self.assertEqual(steplib.to_pattern("the weekly learning loop runs"), "the {job:Job} runs")
        self.assertEqual(
            steplib.to_pattern('transfer "t1" and transfer "t2"'),
            'transfer "{transfer_ref:Q}" and transfer "{transfer_ref2:Q}"',
        )
        self.assertEqual(
            steplib.legacy_pattern('user "u1" sends 10 TRY'),
            'user "{a1:Q}" sends {a2:N} {a3:N}',
        )

    def test_main_generates_steps_legacy_aliases_conflicts_and_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "opf" / "adm").mkdir(parents=True)
            (root / "msf").mkdir()
            (root / "skip").mkdir()
            (root / "reports").mkdir()
            (root / "steps").mkdir()

            (root / "skip" / "ignored.feature").write_text("Feature: Skip\n  Scenario: S\n    Given ignored\n", encoding="utf-8")
            (root / "opf" / "01_consent.feature").write_text(
                "@mvp @opf\n"
                "Feature: OPF Consent\n"
                "  Scenario: Create consent\n"
                '    Given customer "alice" has requested consent "c1"\n'
                "    When platform emits event\n"
                "    Then the request is accepted\n",
                encoding="utf-8",
            )
            (root / "opf" / "adm" / "02_adm.feature").write_text(
                "@mvp @opf @adm-a\n"
                "Feature: ADM\n"
                "  Scenario: Boundary\n"
                "    Then orphan undefined line\n",
                encoding="utf-8",
            )
            (root / "msf" / "01_msf.feature").write_text(
                "@mvp @msf\n"
                "Feature: MSF Shared\n"
                "  Scenario: Shared\n"
                "    When platform emits event\n",
                encoding="utf-8",
            )

            legacy_dir = root / "legacy" / "opf"
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "01_old.feature").write_text(
                "@mvp @opf\n"
                "Feature: Legacy\n"
                "  Scenario: Old\n"
                '    Given legacy customer "alice" submits consent "c1"\n'
                "    And completely unmapped legacy step\n"
                "    Then the request is accepted\n",
                encoding="utf-8",
            )
            (legacy_dir / "02_conflict.feature").write_text(
                "@mvp @opf\n"
                "Feature: Conflict\n"
                "  Scenario: Conflicting alias\n"
                '    Given legacy customer "bob" submits consent "c2"\n',
                encoding="utf-8",
            )

            (root / "reports" / "step-mapping.json").write_text(
                json.dumps(
                    {
                        'legacy customer "alice" submits consent "c1"': 'customer "alice" has requested consent "c1"',
                        'legacy customer "bob" submits consent "c2"': "the request is forbidden",
                    }
                ),
                encoding="utf-8",
            )

            # First verify real build_matchers via mocked parse/types_lib
            fake_parse = types.ModuleType("parse")
            fake_parse.compile = lambda p, extra_types=None: _FakeMatcher(p)
            fake_types_lib = types.ModuleType("types_lib")
            fake_types_lib.TYPES = {"Q": object()}
            with mock.patch.dict(sys.modules, {"parse": fake_parse, "types_lib": fake_types_lib}):
                built = steplib.build_matchers(["the request is {outcome:Outcome}"])
                self.assertIn("the request is {outcome:Outcome}", built)

            def custom_build_matchers(patterns):
                out = {}
                for p in patterns:
                    if p == "orphan undefined line":
                        m = mock.Mock()
                        m.parse.return_value = None
                        out[p] = m
                    elif p == "platform emits event":
                        m = mock.Mock()
                        m.parse.side_effect = lambda txt: {} if txt == "platform emits event" else None
                        out[p] = m
                    else:
                        out[p] = _FakeMatcher(p)
                # Force ambiguity check branch (>1 matches for one text)
                out["platform {val:Q} event"] = _FakeMatcher("platform {val:Q} event")
                return out

            prev_cwd = os.getcwd()
            buf = io.StringIO()
            try:
                os.chdir(root)
                with mock.patch.object(steplib, "build_matchers", side_effect=custom_build_matchers):
                    with mock.patch.object(
                        sys,
                        "argv",
                        ["steplib.py", "--legacy", str(root / "legacy"), "--gen"],
                    ):
                        with contextlib.redirect_stdout(buf):
                            steplib.main()
            finally:
                os.chdir(prev_cwd)

            summary = json.loads(buf.getvalue())
            self.assertEqual(summary["v1.1"]["self_check_ambiguous"], 1)
            self.assertEqual(summary["v1.1"]["self_check_undefined"], 1)
            self.assertEqual(summary["alias_patterns"], 1)

            metrics_file = json.loads((root / "reports" / "steplib-metrics.json").read_text(encoding="utf-8"))
            self.assertEqual(len(metrics_file["alias_conflicts"]), 1)
            self.assertEqual(metrics_file["undefined"], ["orphan undefined line"])

            common_steps = (root / "steps" / "common_steps.py").read_text(encoding="utf-8")
            opf_steps = (root / "steps" / "opf_steps.py").read_text(encoding="utf-8")
            self.assertIn("platform emits event", common_steps)
            self.assertIn("# legacy v1.0 alias", opf_steps)
            self.assertTrue((root / "steps" / "msf_steps.py").is_file())


if __name__ == "__main__":
    unittest.main()
