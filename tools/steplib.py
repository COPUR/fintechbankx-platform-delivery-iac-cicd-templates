#!/usr/bin/env python3
"""Typed step library v1.1 for the MVP + ADM Gherkin suite.

- Parses every feature under the suite root (recursive, official Cucumber parser).
- Converts each concrete step text into a typed behave/parse pattern (Money, Outcome, Entity, Role, Energy, Percent, Q, d, Decimal).
- Writes steps/common_steps.py (patterns used by >1 family) and steps/<family>_steps.py, plus steps/types.py.
- Legacy aliases: for every pre-v1.1 step text (from --legacy DIR) that no v1.1 pattern matches, the old pattern is
  stacked on the same function, so in-flight wiring of the old wording keeps working during the transition.
- Metrics: reuse ratio = 1 - unique step definitions / step instances (expanded scenarios).
Usage: python tools/steplib.py [--legacy ../gherkin.orig] [--gen] [--mapping reports/step-mapping.json]
"""
import glob, json, os, re, sys, collections
from gherkin.parser import Parser
from gherkin.pickles.compiler import Compiler
from gherkin.token_scanner import TokenScanner

FAMS = ["opf", "cbdc", "lend", "evpnc", "den", "msf"]
OUTCOMES = ["accepted", "forbidden", "rejected as a conflict", "rejected", "unauthenticated", "declined"]
ENTITIES = ["consent", "payment", "transfer", "loan", "case", "wallet", "mandate", "Sharia rule catalogue", "main video"]
ROLES = ["customer", "shopper", "driver"]
HTTP = {"accepted": "2xx", "unauthenticated": "401", "declined": "402", "forbidden": "403",
        "rejected as a conflict": "409", "rejected": "422"}
NAME_BY_WORD = {"consent": "consent_ref", "consents": "consent_refs", "payment": "payment_ref", "transfer": "transfer_ref",
                "event": "topic", "events": "topics", "wallet": "wallet_ref", "account": "account_ref", "customer": "party",
                "shopper": "party", "driver": "party", "TPP": "tpp", "role": "role_name", "LFI": "lfi", "case": "case_ref",
                "mandate": "mandate_ref", "agent": "agent_ref", "repository": "repo", "contract": "contract", "channel": "channel",
                "platform": "platform", "source": "source", "sources": "sources", "status": "status", "state": "state",
                "eMAID": "emaid", "vehicle": "vehicle", "order": "order_ref", "offer": "offer_ref", "partner": "partner",
                "partners": "partners", "banks": "banks", "decision": "decision", "purpose": "purpose", "topic": "topic_name",
                "locale": "locale", "attributes": "attributes", "data": "fields", "subdomain": "subdomain", "address": "address",
                "addresses": "addresses", "subscribers": "addresses", "for": "what", "the": "dependency", "reason": "reason",
                "tier": "tier", "toggle": "toggle", "family": "family", "video": "video_ref", "publication": "publication",
                "platforms": "platforms", "IBAN": "iban", "payee": "payee", "is": "value", "CDR": "cdr", "EVSE": "evse",
                "top-up": "topup_ref", "loan": "loan_ref", "path": "path", "item": "item", "with": "with_value", "catalogue": "catalogue", "version": "version", "a": "asset", "of": "of_ref", "from": "from_ref",
                "on": "on_value", "under": "under_ref", "with": "with_value", "lists": "list", "stages": "stages", "type": "problem",
                "contract\"": "contract"}

# Present / perfect pairs: ONE step definition serves the When (present) and the Given (perfect) wording.
VERBS = {"Requests": ("requests", "has requested"), "Authorises": ("authorises", "has authorised"), "Pays": ("pays", "has paid"),
         "Reads": ("reads", "has read"), "Opens": ("opens", "has opened"), "Sends": ("sends", "has sent"),
         "Freezes": ("freezes", "has frozen"), "TopsUp": ("tops up", "has topped up"), "Accepts": ("accepts", "has accepted"),
         "Grants": ("grants", "has granted"), "Revokes": ("revokes", "has revoked"), "Buys": ("buys", "has bought"),
         "PreAuthorises": ("pre-authorises", "has pre-authorised"), "Signs": ("signs", "has signed"),
         "IsDispatched": ("is dispatched", "has been dispatched"), "ArePrepared": ("are prepared", "have been prepared"),
         "IsAssembled": ("is assembled", "has been assembled"), "IsGenerated": ("is generated", "has been generated"),
         "IsSynthesised": ("is synthesised", "has been synthesised"), "IsPrepared": ("is prepared", "has been prepared"),
         "Mints": ("mints", "has minted"), "IsRendered": ("is rendered", "has been rendered")}
ENUMS = {"Direction": ["debited", "credited"], "PspStage": ["capture", "pre-authorisation"],
         "AisData": ["balance", "transactions"], "Presence": ["an", "no"], "WithWithout": ["with", "without"],
         "ResultKind": ["payee check result", "screening outcome", "reply outcome", "authorisation decision", "refusal reason"],
         "Job": ["weekly learning loop", "weekly content plan", "offer expiry check", "BNPL collection for the first due date"]}

def verb_slot(t):
    """Replace the first known verb form (perfect first, then present) by a typed slot."""
    for key, (pres, perf) in VERBS.items():
        for form in (perf, pres):
            m = re.search(r"(?<![\w-])" + re.escape(form) + r"(?![\w-])", t)
            if m and t[:m.start()].rstrip().endswith("ing"): continue
            if m and '"' not in t[:m.start()].split(" ")[-1]:
                if t[:m.start()].count('"') % 2: continue
                return t[:m.start()] + "{act:" + key + "}" + t[m.end():]
    return t

def money_re(): return r"\d+(?:\.\d+)? (?:AED|TRY)"

def to_pattern(text):
    """Concrete step text -> typed parse pattern (deterministic)."""
    m = re.fullmatch(r"the request is (%s)" % "|".join(OUTCOMES), text)
    if m: return "the request is {outcome:Outcome}"
    t = text
    m = re.match(r"(%s) \"" % "|".join(re.escape(e) for e in ENTITIES), t)
    if m and re.search(r"\" (has status|is in state) \"[^\"]*\"$", t):
        t = "{entity:Entity}" + t[len(m.group(1)):]
    m = re.match(r"(%s) \"[^\"]*\" has (passed|failed) KYC" % "|".join(ROLES), t)
    if m: t = "{role:Role}" + t[len(m.group(1)):]
    t = verb_slot(t)
    t = re.sub(r"deposit account (\"[^\"]*\") is (debited|credited) ", r"deposit account \1 is {direction:Direction} ", t)
    t = re.sub(r"will decline the (capture|pre-authorisation)$", "will decline the {stage:PspStage}", t)
    t = re.sub(r"the (balance|transactions) of account", "the {data:AisData} of account", t)
    t = re.sub(r"^(an|no) (event \"|e-Arsiv invoice is issued)", r"{presence:Presence} \2", t)
    t = re.sub(r" (with|without) data-sharing consent$", " {consent_mode:WithWithout} data-sharing consent", t)
    t = re.sub(r"^the (payee check result|screening outcome|reply outcome|authorisation decision|refusal reason) is \"", "the {kind:ResultKind} is \"", t)
    t = re.sub(r"^the (weekly learning loop|weekly content plan|offer expiry check|BNPL collection for the first due date) runs$", "the {job:Job} runs", t)
    names = collections.Counter()
    def nm(base):
        names[base] += 1
        return base if names[base] == 1 else f"{base}{names[base]}"
    out, i = [], 0
    tokens = re.split(r'("[^"]*"|\d+(?:\.\d+)? (?:AED|TRY)\b|\d+(?:\.\d+)? kWh\b|\d+(?:\.\d+)?%|(?<![\w{-])\d+\.\d+(?![\w}])|(?<![\w{*-])\d+(?=-character)|(?<![\w{*-])\d+(?![\w}%*-]))', t)
    prev_words = []
    for tok in tokens:
        if not tok: continue
        if tok.startswith('"'):
            w = prev_words[-1] if prev_words else ""
            out.append('"{' + nm(NAME_BY_WORD.get(w, "value")) + ':Q}"')
        elif re.fullmatch(money_re(), tok): out.append("{" + nm("amount") + ":Money}")
        elif re.fullmatch(r"\d+(?:\.\d+)? kWh", tok): out.append("{" + nm("energy") + ":Energy}")
        elif re.fullmatch(r"\d+(?:\.\d+)?%", tok): out.append("{" + nm("rate") + ":Percent}")
        elif re.fullmatch(r"\d+\.\d+", tok): out.append("{" + nm("x") + ":Decimal}")
        elif re.fullmatch(r"\d+", tok): out.append("{" + nm("n") + ":d}")
        else:
            out.append(tok); prev_words = re.findall(r"[\w-]+", tok) or prev_words
    return "".join(out)

def legacy_pattern(text):
    """Pre-v1.1 generator (tools/analyze.py template + Q/N types), used for alias patterns."""
    t = re.sub(r'"[^"]*"', '"{p}"', text)
    t = re.sub(r"\b(AED|TRY)\b", "{n}", t)
    t = re.sub(r"(?<![\w{])-?\d+(\.\d+)?x?(?![\w}])", "{n}", t)
    k = 0
    def rep(m):
        nonlocal k; k += 1
        return ('"{a%d:Q}"' % k) if m.group(0).startswith('"') else ("{a%d:N}" % k)
    return re.sub(r'"\{p\}"|\{n\}', rep, t)

def load(root):
    """-> list of (family, uri, pickle) for all features under root."""
    res = []
    for f in sorted(glob.glob(os.path.join(root, "**", "*.feature"), recursive=True)):
        rel = os.path.relpath(f, root); fam = rel.split(os.sep)[0]
        if fam not in FAMS: continue
        doc = Parser().parse(TokenScanner(open(f, encoding="utf-8").read())); doc["uri"] = rel
        for p in Compiler().compile(doc): res.append((fam, rel, p))
    return res

def build_matchers(patterns):
    import parse
    from types_lib import TYPES
    return {p: parse.compile(p, extra_types=TYPES) for p in patterns}

def main():
    root = "."
    legacy = sys.argv[sys.argv.index("--legacy") + 1] if "--legacy" in sys.argv else None
    picks = load(root)
    uses = collections.Counter(); fams = collections.defaultdict(set); first_text = {}
    for fam, uri, p in picks:
        for s in p["steps"]:
            pat = to_pattern(s["text"]); uses[pat] += 1; fams[pat].add(fam); first_text.setdefault(pat, s["text"])
    inst = sum(uses.values())
    metrics = {"step_instances": inst, "step_definitions": len(uses), "reuse_ratio": round(1 - len(uses) / inst, 3),
               "definitions_shared_across_families": sum(1 for p in uses if len(fams[p]) > 1),
               "pickles": len(picks)}
    sys.path.insert(0, os.path.join(root, "steps"))
    matchers = build_matchers(uses)
    # ambiguity self-check: every concrete text must match exactly one v1.1 pattern
    amb, undef = [], []
    for fam, uri, p in picks:
        for s in p["steps"]:
            hits = [k for k, m in matchers.items() if m.parse(s["text"]) is not None]
            if len(hits) > 1: amb.append((s["text"], hits))
            if not hits: undef.append(s["text"])
    metrics["self_check_ambiguous"] = len({a[0] for a in amb}); metrics["self_check_undefined"] = len(set(undef))
    aliases = collections.defaultdict(set); legacy_metrics = {}; alias_conflicts = []
    if legacy:
        mapping = json.load(open("reports/step-mapping.json")) if os.path.exists("reports/step-mapping.json") else {}
        lp = load(legacy)
        old_uses = collections.Counter(legacy_pattern(s["text"]) for _, _, p in lp for s in p["steps"])
        legacy_metrics = {"step_instances": sum(old_uses.values()), "step_definitions": len(old_uses),
                          "reuse_ratio": round(1 - len(old_uses) / sum(old_uses.values()), 3)}
        for _, _, p in lp:
            for s in p["steps"]:
                if any(m.parse(s["text"]) is not None for m in matchers.values()): continue
                new_text = mapping.get(s["text"])
                if not new_text: continue
                lpat = legacy_pattern(s["text"])
                owner = next((k for k, v in aliases.items() if lpat in v), None)
                if owner is None: aliases[to_pattern(new_text)].add(lpat)
                elif owner != to_pattern(new_text): alias_conflicts.append({"legacy": lpat, "kept_on": owner, "also_maps_to": to_pattern(new_text)})
    json.dump({"v1.1": metrics, "v1.0": legacy_metrics, "ambiguous": amb[:20], "undefined": sorted(set(undef))[:50],
               "aliases": {k: sorted(v) for k, v in aliases.items()}, "alias_conflicts": alias_conflicts},
              open("reports/steplib-metrics.json", "w"), indent=2)
    if "--gen" in sys.argv: gen(uses, fams, first_text, aliases)
    print(json.dumps({"v1.1": metrics, "v1.0": legacy_metrics, "alias_patterns": sum(len(v) for v in aliases.values())}, indent=1))

def gen(uses, fams, first_text, aliases):
    by = collections.defaultdict(list)
    for p in sorted(uses):
        by["common" if len(fams[p]) > 1 else sorted(fams[p])[0]].append(p)
    for key in ["common"] + FAMS:
        ps = by.get(key, [])
        L = [f"# GENERATED by tools/steplib.py --gen (step library v1.1, {key}). Do not edit patterns by hand; edit the feature",
             "# files and regenerate. Replace each body with the real API / Kafka / Testcontainers call.",
             "# Each function carries the v1.1 pattern first, then any legacy v1.0 alias patterns (transition only; remove in v1.2).",
             "from behave import step", "import types_lib  # registers Money, Outcome, Entity, Role, Energy, Percent, Q, Decimal", ""]
        for i, p in enumerate(ps):
            L.append(f"@step({p!r})")
            for a in sorted(aliases.get(p, ())): L.append(f"@step({a!r})  # legacy v1.0 alias")
            L += [f"def step_{key}_{i}(context, **kw):", "    " + repr("e.g. " + first_text[p]),
                  f"    raise NotImplementedError('wire me: {key}')", ""]
        open(f"steps/{key}_steps.py", "w").write("\n".join(L))

if __name__ == "__main__":
    main()
