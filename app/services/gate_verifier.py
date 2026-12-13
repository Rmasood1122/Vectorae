"""An AI checks the scoring gate's work; fixed rules settle who was right.

docs/features/run-pipeline-v2-gate-verifier.md. P10 of
docs/program/run-pipeline-v2/STEPS.yaml -- "then all leads go to AI That
verify Gates work if any leads get any Problem an AI Agent Fix those verify
which is right? AI or Gate".

WHAT IT DOES, in this order, for one stored gate breakdown
(`scoring_gate.GateResult.to_json()`):

  1. RE-CHECK, no model. `scoring_gate.recompute` runs every rule again on the
     inputs the breakdown records. Anything that does not follow is a gate
     BUG: reported as `gate_wrong` with the rule id, the model is not asked,
     and the final result is the rules run again on those inputs.
  2. MODEL. One call. The model is shown the gate's per-rule points, evidence
     flag and reason and the same recorded inputs -- nothing else about the
     lead -- and answers per rule `agree` or `disagree`, with a reason and the
     one input it relied on.
  3. WHO IS RIGHT is decided here, by code, never by a model. An objection is
     accepted only when (a) the input and value it cites are in the recorded
     inputs, (b) a correction from the CLOSED list below changes that value,
     and (c) the rule, run again on the corrected inputs, gives a different
     outcome. Otherwise the gate stands.
  4. THE FIX is that correction and nothing else, applied to a COPY of the
     breakdown and recorded with before/after, the rule id, the correction
     type and who was right.

THE AI CANNOT RAISE A LEAD FROM FAIL TO PASS ON ITS OPINION. The model's words
never become points. Every number in the final breakdown is the output of a
`scoring_gate` rule on recorded (or closed-list-corrected) inputs, so
`scoring_gate.recompute(final)` is always clean, and `passed` is always
`total >= scoring_gate.PASS_THRESHOLD`. The model only points at where to
look; a pass can follow only from a correction in the list.

THE CLOSED LIST OF CORRECTIONS (`CORRECTION_TYPES`). Each undoes a way the
gate's exact comparisons misread a value; none adds a fact:
  * case_whitespace      -- a status that is a known value once trimmed and
                            lower-cased (email status, website status);
  * boolean_as_text      -- the text "true"/"false" where the rule wants a
                            boolean (has_email, a dimension's evidence flag);
  * number_as_text       -- a plain decimal written as text where the rule
                            wants a number (industry_match, a dimension score);
  * timestamp_whitespace -- an ISO timestamp with spaces around it (as_of,
                            newest.<kind>);
  * title_abbreviation   -- an abbreviation from `_TITLE_ABBREVIATIONS`
                            written out (C.E.O., V.P., G.M., SVP, EVP, Sr,
                            Mgr, Dir, Pres), which `lead_scoring.seniority`
                            does not recognise as written.

DISCARDED WHOLE (`model_unsupported`): an answer in which any item cites an
input that is not recorded, a value that is not the recorded one, objects
without citing an input, or gives a reason holding a number that appears
nowhere in what the model was shown. A failed call or an answer of the wrong
shape is `not_verified`. In both the gate stands.

WHAT IT IS NOT. It writes no row, moves no `Lead.status`, is no send gate
(R-L1) and is called by nothing yet. `FLAG` is off: `verify` and
`verify_many` then return the gate's result untouched without even the
re-check. The usage meter records the call's cost when a real call is made
(`usage_meter.scope`), which is that module's write, not this one's.

PROMPT (R-L5, R-S5). Every recorded string and every gate reason is escaped
and delimited by `prompt_safety.inline`; anything shaped like an email address
or a phone number inside one is replaced first. The lead's id, name, address
and phone number are never in a breakdown and are not sent.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime

from app.db.models import LeadStatus
from app.services import prompt_safety, system_settings
from app.services import scoring_gate as sg

logger = logging.getLogger(__name__)

#: The result's shape. Raise it when an outcome, a verdict field or the closed
#: list of corrections changes.
VERSION = 1

#: The switch a future caller reads. Not registered in
#: `system_settings.DEFAULTS` by this change, so `enabled` reads it
#: defensively. Off.
FLAG = "gate_verifier_enabled"
FLAG_DEFAULT = False

#: Metered under the existing lead-scoring purpose, which the account's daily
#: model-spend cap already stops (usage_meter.ACCOUNT_CAPPED_PURPOSES).
USAGE_PURPOSE = "lead_scoring"
#: `verify_many` asks the model about at most this many leads per call; the
#: rest keep the gate's result and say so. One call per lead is the cost.
MAX_MODEL_CALLS = 50
MAX_OUTPUT_TOKENS = 900
REASON_MAX_CHARS = 300
VALUE_MAX_CHARS = 160

OUTCOME_DISABLED = "disabled"
OUTCOME_GATE_WRONG = "gate_wrong"
OUTCOME_AGREED = "agreed"
OUTCOME_GATE_UPHELD = "gate_upheld"
OUTCOME_CORRECTED = "corrected"
OUTCOME_MODEL_UNSUPPORTED = "model_unsupported"
OUTCOME_NOT_VERIFIED = "not_verified"
OUTCOMES = (OUTCOME_DISABLED, OUTCOME_GATE_WRONG, OUTCOME_AGREED, OUTCOME_GATE_UPHELD,
            OUTCOME_CORRECTED, OUTCOME_MODEL_UNSUPPORTED, OUTCOME_NOT_VERIFIED)

DECIDED_GATE = "gate"
DECIDED_AI_CORRECTION = "ai_correction"
DECIDED_GATE_BUG = "gate_bug"
DECIDED_BY = (DECIDED_GATE, DECIDED_AI_CORRECTION, DECIDED_GATE_BUG)

RIGHT_GATE = "gate"
RIGHT_AI = "ai"

WHY_CORRECTED = "a_listed_correction_changes_what_the_rule_gives"
WHY_NO_CORRECTION = "no_listed_correction_applies_to_the_cited_input"
WHY_NO_EFFECT = "the_listed_correction_changes_nothing_the_rule_gives"

NOTE_RUN_CAP = "run_cap_reached"
NOTE_MODEL_FAILED = "model_call_failed"
NOTE_MALFORMED = "answer_not_in_the_required_shape"

#: A gate bug that belongs to no single rule: the total, the threshold, the
#: pass flag, or a rule the gate does not have.
BREAKDOWN = "breakdown"

CORRECTION_CASE_WHITESPACE = "case_whitespace"
CORRECTION_BOOLEAN_AS_TEXT = "boolean_as_text"
CORRECTION_NUMBER_AS_TEXT = "number_as_text"
CORRECTION_TIMESTAMP_WHITESPACE = "timestamp_whitespace"
CORRECTION_TITLE_ABBREVIATION = "title_abbreviation"
CORRECTION_TYPES = (CORRECTION_CASE_WHITESPACE, CORRECTION_BOOLEAN_AS_TEXT,
                    CORRECTION_NUMBER_AS_TEXT, CORRECTION_TIMESTAMP_WHITESPACE,
                    CORRECTION_TITLE_ABBREVIATION)

VERDICT_AGREE = "agree"
VERDICT_DISAGREE = "disagree"

# NOTE for whoever edits this: tests/conftest.py's FakeClaude routes canned
# answers by words in the system prompt. Keep its marker words out of here.
SYSTEM = (
    "You are Vectorae's scoring-gate audit checker. A fixed set of rules scored "
    "one business contact. For EACH rule you are shown how it scores, the inputs "
    "it recorded, and the points it gave. Say whether the points follow from "
    "those inputs. Disagree only when a recorded input was plainly misread: "
    "stray spaces or capitals, a number or true/false stored as text, or an "
    "abbreviated job title. Use ONLY what you are shown: never add a fact, a "
    "figure or an input that is not there, and never propose points. Respond "
    'with ONLY JSON: {"rules": [{"rule_id": "...", "verdict": "agree" or '
    '"disagree", "input": "the one recorded input you relied on, by its name", '
    '"value": "that input\'s recorded value, copied exactly", "reason": "one '
    'sentence"}]}, one entry per rule, every rule exactly once. No prose, no '
    "markdown fences."
)
SCHEMA = {
    "type": "object",
    "properties": {"rules": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "rule_id": {"type": "string"},
            "verdict": {"type": "string", "enum": [VERDICT_AGREE, VERDICT_DISAGREE]},
            "input": {"type": "string"},
            "value": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["rule_id", "verdict", "input", "value", "reason"],
        "additionalProperties": False,
    }}},
    "required": ["rules"],
    "additionalProperties": False,
}

def _title_points(rank: float) -> int:
    return sg.rule_title({"title": {1.0: "owner", 0.8: "director", 0.55: "manager"}
                          .get(rank, "technician")})[0]


#: Our own words about each rule (trusted, not wrapped). Built from the gate's
#: constants so a changed weight cannot leave a stale figure here.
_HOW = {
    sg.RULE_EMAIL: (
        f"status 'verified' with has_email true gives {sg.MAX_EMAIL}; 'flagged' with "
        f"has_email true gives {sg.EMAIL_FLAGGED_POINTS}; 'dropped', no address, or any "
        "other status gives 0. The comparison is exact."),
    sg.RULE_TITLE: (
        f"a job title naming an owner, founder or chief gives {_title_points(1.0)}; a vice "
        f"president (VP), head, director or general manager (GM) gives {_title_points(0.8)}; "
        f"a manager, lead or senior gives {_title_points(0.55)}; any other title gives "
        f"{_title_points(0.3)}; no title gives 0. Whole words only."),
    sg.RULE_INDUSTRY: (
        f"industry_match 1.0 or more gives {sg.MAX_INDUSTRY}; above 0.5 gives "
        f"{sg.INDUSTRY_COMPANY_POINTS}; exactly 0.5 or not a number gives 0 as unknown; "
        "below 0.5 gives 0 as a known mismatch."),
    sg.RULE_FPTA: (
        f"only a dimension whose evidence is exactly true and whose score is a number is "
        f"counted, weighted, up to {sg.MAX_FPTA}. A dimension with evidence false or null "
        "counts for nothing by design."),
    sg.RULE_EVIDENCE: (
        f"the newest pain or website_problem dated on or before as_of gives "
        f"{sg.PROBLEM_FRESH_POINTS} if {sg.EVIDENCE_FRESH_DAYS} days old or newer, else "
        f"{sg.PROBLEM_STALE_POINTS}; the newest hiring_signal, funding or news gives "
        f"{sg.TIMING_FRESH_POINTS} or {sg.TIMING_STALE_POINTS} the same way. A date that "
        "is not a plain ISO timestamp is not counted."),
    sg.RULE_WEBSITE: (
        f"status exactly 'ok' gives {sg.MAX_WEBSITE}; anything else gives 0."),
}

_RULES = {rule.rule_id: rule for rule in sg.RULES}
_SAFE_KEY = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_PLAIN_DECIMAL = re.compile(r"-?\d{1,6}(?:\.\d{1,6})?\Z")
_EMAIL_LIKE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*")
_PHONE_LIKE = re.compile(r"\+?\d[\d\s().-]{6,}\d")
_REDACTED = "[removed]"

_EMAIL_STATUSES = frozenset(status.value for status in LeadStatus)
_WEBSITE_STATUSES = frozenset({sg.WEBSITE_OK})

#: Abbreviations `lead_scoring.seniority` does not recognise as written, and
#: what each stands for. Closed: adding one changes who can pass, so it is a
#: product decision. "MD" is left out (managing director or a physician).
_TITLE_ABBREVIATIONS: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(rf"(?<![A-Za-z]){pattern}(?![A-Za-z])", re.IGNORECASE), full)
    for pattern, full in (
        (r"c\.\s?e\.\s?o\.?", "CEO"),
        (r"v\.\s?p\.?", "VP"),
        (r"g\.\s?m\.?", "GM"),
        (r"svp", "Senior VP"),
        (r"evp", "Executive VP"),
        (r"sr\.?", "Senior"),
        (r"mgr\.?", "Manager"),
        (r"dir\.?", "Director"),
        (r"pres\.?", "President"),
    ))


@dataclass(frozen=True)
class Verification:
    lead_id: str | None
    outcome: str
    decided_by: str
    #: The final pass/fail: always `final["passed"]`.
    passed: bool
    #: What the gate's own breakdown said, right or wrong.
    gate_passed: bool
    #: The breakdown to use: the gate's own, a corrected copy, or (gate bug)
    #: the rules run again on the recorded inputs.
    final: dict
    disagreements: tuple[dict, ...] = ()
    corrections: tuple[dict, ...] = ()
    gate_problems: tuple[str, ...] = ()
    gate_bug_rules: tuple[str, ...] = ()
    note: str | None = None

    def to_json(self) -> dict:
        return {
            "version": VERSION, "lead_id": self.lead_id, "outcome": self.outcome,
            "decided_by": self.decided_by, "passed": self.passed,
            "gate_passed": self.gate_passed,
            "disagreements": list(self.disagreements),
            "corrections": list(self.corrections),
            "gate_problems": list(self.gate_problems),
            "gate_bug_rules": list(self.gate_bug_rules),
            "final": self.final, "note": self.note,
        }


@dataclass(frozen=True)
class Batch:
    results: tuple[Verification, ...]
    counts: dict

    def to_json(self) -> dict:
        return {"version": VERSION, "counts": dict(self.counts),
                "results": [result.to_json() for result in self.results]}


# --------------------------------------------------------------------------
# The recorded inputs, as named leaves
# --------------------------------------------------------------------------

def _leaves(value, prefix: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], object]]:
    if isinstance(value, dict) and value:
        out: list[tuple[tuple[str, ...], object]] = []
        for key in value:
            out.extend(_leaves(value[key], (*prefix, str(key))))
        return out
    return [(prefix, value)] if prefix else []


def _rows(payload: dict) -> dict[str, dict]:
    rows = payload.get("rules")
    return {row["rule_id"]: row for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and row.get("rule_id") in _RULES}


def _inputs_of(row: dict | None) -> dict:
    read = row.get("inputs") if isinstance(row, dict) else None
    return read if isinstance(read, dict) else {}


def _is_timestamp(text: str) -> bool:
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _depersonalise(text: str) -> str:
    """`text` with anything shaped like an address or a phone number removed."""
    if _is_timestamp(text.strip()):
        return text
    return _PHONE_LIKE.sub(_REDACTED, _EMAIL_LIKE.sub(_REDACTED, text))


def _shown(value) -> str:
    """A recorded value as the model is shown it, before wrapping."""
    if isinstance(value, str):
        return _depersonalise(value)[:VALUE_MAX_CHARS]
    return json.dumps(value, sort_keys=True, default=str)[:VALUE_MAX_CHARS]


def _fold(text) -> str:
    """Whitespace folded and our own delimiters dropped, for comparing a
    citation with what was shown (`prompt_safety.inline` folds too)."""
    out = str(text).replace(prompt_safety.OPEN, " ").replace(prompt_safety.CLOSE, " ")
    return " ".join(prompt_safety.escape(out).split())


def _cites(cited, recorded) -> bool:
    """Is `cited` the recorded value? Spaces are forgiven; nothing else is."""
    if isinstance(cited, bool) or not isinstance(cited, (str, int, float)):
        return isinstance(cited, bool) and cited is recorded
    forms = [_shown(recorded)]
    if isinstance(recorded, str):
        forms.append(recorded[:VALUE_MAX_CHARS])
    else:
        forms.append(str(recorded))
    return _fold(cited) in {_fold(form) for form in forms}


# --------------------------------------------------------------------------
# The closed list of corrections
# --------------------------------------------------------------------------

def _known_value(value, known: frozenset[str]):
    if isinstance(value, str) and value not in known and value.strip().lower() in known:
        return CORRECTION_CASE_WHITESPACE, value.strip().lower()
    return None


def _boolean(value):
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return CORRECTION_BOOLEAN_AS_TEXT, value.strip().lower() == "true"
    return None


def _number(value):
    if isinstance(value, str) and _PLAIN_DECIMAL.match(value.strip()):
        text = value.strip()
        return CORRECTION_NUMBER_AS_TEXT, (float(text) if "." in text else int(text))
    return None


def _timestamp(value):
    if isinstance(value, str) and value != value.strip() and _is_timestamp(value.strip()):
        return CORRECTION_TIMESTAMP_WHITESPACE, value.strip()
    return None


def _title(value):
    if not isinstance(value, str):
        return None
    out = value
    for pattern, full in _TITLE_ABBREVIATIONS:
        out = pattern.sub(f" {full} ", out)
    out = " ".join(out.split())
    if out == " ".join(value.split()):
        return None
    return CORRECTION_TITLE_ABBREVIATION, out


def correction_for(rule_id: str, path: tuple[str, ...], value):
    """(correction type, corrected value) for one recorded input, or None.

    This function IS the closed list: an input and a misreading not named
    here cannot be corrected, whatever the model says."""
    if rule_id == sg.RULE_EMAIL and path == ("status",):
        return _known_value(value, _EMAIL_STATUSES)
    if rule_id == sg.RULE_EMAIL and path == ("has_email",):
        return _boolean(value)
    if rule_id == sg.RULE_TITLE and path == ("title",):
        return _title(value)
    if rule_id == sg.RULE_INDUSTRY and path == ("industry_match",):
        return _number(value)
    if rule_id == sg.RULE_FPTA and len(path) == 3 and path[0] == "dimensions":
        if path[2] == "score":
            return _number(value)
        if path[2] == "evidence":
            return _boolean(value)
        return None
    if rule_id == sg.RULE_EVIDENCE and (path == ("as_of",)
                                        or (len(path) == 2 and path[0] == "newest")):
        return _timestamp(value)
    if rule_id == sg.RULE_WEBSITE and path == ("status",):
        return _known_value(value, _WEBSITE_STATUSES)
    return None


def _with(inputs: dict, path: tuple[str, ...], value) -> dict:
    out = copy.deepcopy(inputs)
    node = out
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return out


def _rebuild(payload: dict, inputs: dict[str, dict]) -> dict:
    """A breakdown made by running the gate's own rules on `inputs`.

    The only place a final number comes from. No argument carries a model's
    opinion, so nothing here can."""
    rules = []
    for rule in sg.RULES:
        read = inputs.get(rule.rule_id, {})
        points, evidence, reason = rule.fn(read)
        rules.append({"rule_id": rule.rule_id, "points": points,
                      "max_points": rule.max_points, "evidence": evidence,
                      "reason": reason, "inputs": read})
    total = sum(row["points"] for row in rules)
    return {
        "version": payload.get("version", sg.VERSION), "lead_id": payload.get("lead_id"),
        "as_of": payload.get("as_of"), "total": total, "max_total": sg.MAX_TOTAL,
        "threshold": sg.PASS_THRESHOLD, "passed": total >= sg.PASS_THRESHOLD,
        "unknown_rules": [row["rule_id"] for row in rules if not row["evidence"]],
        "rules": rules,
    }


# --------------------------------------------------------------------------
# The prompt
# --------------------------------------------------------------------------

def _path_label(path: tuple[str, ...]) -> str:
    return ".".join(key if _SAFE_KEY.match(key) else prompt_safety.inline(_depersonalise(key))
                    for key in path)


def _value_label(value) -> str:
    if isinstance(value, str):
        # `inline` folds spaces; say so in our own words, or a misreading caused
        # by them is invisible to the model.
        spaced = "" if value == " ".join(value.split()) else " (recorded with extra spaces)"
        return prompt_safety.inline(_shown(value)) + spaced
    return _shown(value)


def build_prompt(payload: dict) -> str:
    """What the model is sent: the breakdown and its recorded inputs, only."""
    rows = _rows(payload)
    lines = [
        prompt_safety.NOTICE, "",
        f"Total {payload.get('total')} of {sg.MAX_TOTAL}. Pass mark {sg.PASS_THRESHOLD}. "
        f"The rules' result: {'passed' if payload.get('passed') is True else 'failed'}.",
    ]
    for rule in sg.RULES:
        row = rows.get(rule.rule_id, {})
        lines += ["", f"RULE {rule.rule_id} (0 to {rule.max_points} points)",
                  f"HOW IT SCORES: {_HOW[rule.rule_id]}", "RECORDED INPUTS:"]
        leaves = _leaves(_inputs_of(row))
        for path, value in leaves:
            lines.append(f"  {_path_label(path)} = {_value_label(value)}")
        if not leaves:
            lines.append("  (none)")
        lines.append(
            f"RESULT: {row.get('points')} points, evidence "
            f"{json.dumps(row.get('evidence'))}, reason: "
            f"{prompt_safety.inline(_depersonalise(str(row.get('reason') or '')))}")
    return "\n".join(lines)


def _ask(prompt: str) -> dict:
    from app.services import anthropic_client  # noqa: PLC0415

    return anthropic_client.get_client().complete_json(
        system=SYSTEM, prompt=prompt, schema=SCHEMA, max_tokens=MAX_OUTPUT_TOKENS,
        temperature=anthropic_client.JUDGE_TEMPERATURE)


# --------------------------------------------------------------------------
# Reading the answer
# --------------------------------------------------------------------------

def _items(answer) -> list[dict] | None:
    """The answer's six entries in rule order, or None when it is not in the
    required shape (a rule missing, repeated or unknown; no verdict; no reason)."""
    rules = answer.get("rules") if isinstance(answer, dict) else None
    if not isinstance(rules, list):
        return None
    by_rule: dict[str, dict] = {}
    for item in rules:
        if not isinstance(item, dict):
            return None
        rule_id = item.get("rule_id")
        reason = item.get("reason")
        if rule_id not in _RULES or rule_id in by_rule:
            return None
        if item.get("verdict") not in (VERDICT_AGREE, VERDICT_DISAGREE):
            return None
        if not isinstance(reason, str) or not reason.strip():
            return None
        by_rule[rule_id] = item
    if len(by_rule) != len(_RULES):
        return None
    return [by_rule[rule.rule_id] for rule in sg.RULES]


def _numbers(text: str) -> frozenset[str]:
    found = []
    for token in _NUMBER.findall(text):
        found.append(token.rstrip("0").rstrip(".") if "." in token else token)
    return frozenset(found)


def _find(inputs: dict, cited) -> tuple[tuple[str, ...], object] | None:
    wanted = _fold(cited)
    for path, value in _leaves(inputs):
        if _fold(".".join(path)) == wanted:
            return path, value
    return None


def _unsupported(items: list[dict], rows: dict[str, dict], shown: str) -> str | None:
    """Why the whole answer is discarded, or None. One bad item is enough: an
    answer that made something up once is not trusted about the rest."""
    allowed = _numbers(shown)
    for item in items:
        rule_id = item["rule_id"]
        strange = sorted(_numbers(item["reason"]) - allowed)
        if strange:
            return f"{rule_id}: the reason holds a number that was not shown ({strange[0]})"
        cited = item.get("input")
        cited = cited.strip() if isinstance(cited, str) else ""
        if not cited:
            if item["verdict"] == VERDICT_DISAGREE:
                return f"{rule_id}: an objection that cites no recorded input"
            continue
        leaf = _find(_inputs_of(rows.get(rule_id)), cited)
        if leaf is None:
            return f"{rule_id}: cites an input that is not recorded"
        value = item.get("value")
        if item["verdict"] == VERDICT_AGREE and value in (None, ""):
            continue
        if not _cites(value, leaf[1]):
            return f"{rule_id}: cites a value that is not the recorded one"
    return None


# --------------------------------------------------------------------------
# The decision
# --------------------------------------------------------------------------

def _stands(payload: dict, outcome: str, **more) -> Verification:
    passed = payload.get("passed") is True
    return Verification(lead_id=_lead_id(payload), outcome=outcome, decided_by=DECIDED_GATE,
                        passed=passed, gate_passed=passed, final=payload, **more)


def _lead_id(payload: dict) -> str | None:
    lead_id = payload.get("lead_id")
    return str(lead_id) if lead_id is not None else None


def _gate_bug(payload: dict, problems: list[str]) -> Verification:
    named = []
    for line in problems:
        head = line.split(":", 1)[0]
        rule_id = head if head in _RULES else BREAKDOWN
        if rule_id not in named:
            named.append(rule_id)
    rows = _rows(payload)
    final = _rebuild(payload, {rule_id: _inputs_of(row) for rule_id, row in rows.items()})
    return Verification(
        lead_id=_lead_id(payload), outcome=OUTCOME_GATE_WRONG, decided_by=DECIDED_GATE_BUG,
        passed=final["passed"], gate_passed=payload.get("passed") is True, final=final,
        gate_problems=tuple(problems), gate_bug_rules=tuple(named))


def arbitrate(payload: dict, items: list[dict]) -> Verification:
    """Settle every objection in a well-formed, supported answer. No model.

    `payload` has already passed `scoring_gate.recompute`. It is not changed."""
    rows = _rows(payload)
    inputs = {rule_id: _inputs_of(row) for rule_id, row in rows.items()}
    disagreements, corrections = [], []
    for item in items:
        if item["verdict"] != VERDICT_DISAGREE:
            continue
        rule_id = item["rule_id"]
        row = rows[rule_id]
        path, recorded = _find(inputs[rule_id], item["input"])
        verdict = {"rule_id": rule_id, "input": ".".join(path), "value": _shown(recorded),
                   "reason": _depersonalise(item["reason"].strip())[:REASON_MAX_CHARS],
                   "right": RIGHT_GATE, "why": WHY_NO_CORRECTION, "correction": None}
        found = correction_for(rule_id, path, recorded)
        if found is not None:
            kind, after = found
            fixed = _with(inputs[rule_id], path, after)
            points, evidence, _reason = _RULES[rule_id].fn(fixed)
            if (points, evidence) == (row.get("points"), row.get("evidence")):
                verdict["why"] = WHY_NO_EFFECT
            else:
                inputs[rule_id] = fixed
                verdict.update(right=RIGHT_AI, why=WHY_CORRECTED, correction=kind)
                corrections.append({
                    "rule_id": rule_id, "type": kind, "input": ".".join(path),
                    "before": recorded, "after": after,
                    "points_before": row.get("points"), "points_after": points,
                    "evidence_before": row.get("evidence"), "evidence_after": evidence,
                    "right": RIGHT_AI})
        disagreements.append(verdict)
    if not disagreements:
        return _stands(payload, OUTCOME_AGREED)
    if not corrections:
        return _stands(payload, OUTCOME_GATE_UPHELD, disagreements=tuple(disagreements))
    final = _rebuild(payload, inputs)
    return Verification(
        lead_id=_lead_id(payload), outcome=OUTCOME_CORRECTED,
        decided_by=DECIDED_AI_CORRECTION, passed=final["passed"],
        gate_passed=payload.get("passed") is True, final=final,
        disagreements=tuple(disagreements), corrections=tuple(corrections))


def review(payload: dict, *, use_model: bool) -> Verification:
    """Check one gate breakdown. Reads no table and writes nothing.

    `use_model=False` stops after the re-check: a consistent breakdown comes
    back `not_verified` with the gate standing."""
    if not isinstance(payload, dict):
        raise TypeError("a gate breakdown is a dict (GateResult.to_json())")
    problems = sg.recompute(payload)
    if problems:
        return _gate_bug(payload, problems)
    if not use_model:
        return _stands(payload, OUTCOME_NOT_VERIFIED, note=NOTE_RUN_CAP)
    prompt = build_prompt(payload)
    try:
        answer = _ask(prompt)
    except Exception as exc:  # noqa: BLE001 -- any failure leaves the gate standing
        logger.warning("gate_verifier: model call failed (%s); the gate stands",
                       type(exc).__name__)
        return _stands(payload, OUTCOME_NOT_VERIFIED, note=NOTE_MODEL_FAILED)
    items = _items(answer)
    if items is None:
        return _stands(payload, OUTCOME_NOT_VERIFIED, note=NOTE_MALFORMED)
    why = _unsupported(items, _rows(payload), SYSTEM + "\n" + prompt)
    if why is not None:
        return _stands(payload, OUTCOME_MODEL_UNSUPPORTED, note=why)
    return arbitrate(payload, items)


# --------------------------------------------------------------------------
# The flag, one lead, a run
# --------------------------------------------------------------------------

def enabled(db) -> bool:
    """The flag, read defensively: unknown to `system_settings` means off."""
    try:
        return system_settings.get(db, FLAG) is True
    except KeyError:
        return FLAG_DEFAULT


def _counts(results: list[Verification], model_calls: int) -> dict:
    def of(outcome: str) -> int:
        return sum(1 for result in results if result.outcome == outcome)

    passed = sum(1 for result in results if result.passed)
    return {
        "leads": len(results), "agreed": of(OUTCOME_AGREED),
        "corrected": of(OUTCOME_CORRECTED), "gate_bugs": of(OUTCOME_GATE_WRONG),
        "not_verified": of(OUTCOME_NOT_VERIFIED),
        "model_unsupported": of(OUTCOME_MODEL_UNSUPPORTED),
        "gate_upheld": of(OUTCOME_GATE_UPHELD), "disabled": of(OUTCOME_DISABLED),
        "passed": passed, "failed": len(results) - passed, "model_calls": model_calls,
    }


def verify_many(db, payloads: list[dict], *, user_id=None) -> Batch:
    """Check a run's gate breakdowns, asking the model about at most
    `MAX_MODEL_CALLS` of them. `user_id` is the account the spend belongs to.

    Flag off: every breakdown comes back untouched and nothing is asked."""
    if not enabled(db):
        untouched = [_stands(payload, OUTCOME_DISABLED) for payload in payloads]
        return Batch(tuple(untouched), _counts(untouched, 0))
    from app.services import usage_meter  # noqa: PLC0415

    results: list[Verification] = []
    calls = 0
    with usage_meter.user_scope(db, user_id, USAGE_PURPOSE):
        for payload in payloads:
            asked = calls < MAX_MODEL_CALLS
            result = review(payload, use_model=asked)
            if asked and result.outcome != OUTCOME_GATE_WRONG:
                calls += 1
            results.append(result)
    return Batch(tuple(results), _counts(results, calls))


def verify(db, payload: dict, *, user_id=None) -> Verification:
    """Check one breakdown, or hand it back untouched when the flag is off."""
    return verify_many(db, [payload], user_id=user_id).results[0]
