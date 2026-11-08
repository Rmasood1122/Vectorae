"""Single-step verification: one call checks every criterion AND corrects.

Each round is ONE model call. The reviewer reads the strategy and the research,
judges all ten criteria, and -- when any criterion fails -- returns the fully
corrected document in the same answer. The next round checks the corrected
document. Rounds repeat automatically (``verification_single_max_rounds``,
default 3) until every criterion passes; the final round only checks, so a
document is never marked VERIFIED without a check after its last change.

Fail-closed rules kept from the earlier loops:

* Legal & compliance must come back an explicit PASS. It is never assumed,
  voted through or overridden by the corrector.
* A missing or unparseable verdict is a FAIL.
* Deterministic guards (no model calls) vet every correction before it is
  applied: it must keep every compliance element the document already stated,
  and must not introduce figures or customer names absent from the research.
  A correction that trips a guard is NOT applied; the guard's finding is fed
  into the next round so the step corrects it automatically.
* A correction cut off at the output ceiling (even after one retry at double
  the ceiling) is never applied.

Anything still failing after the last round leaves the strategy in
NEEDS_HUMAN_REVIEW. Every verdict is logged to ``verified_passes_json`` in the
legacy per-criterion shape, so the override flow and the UI read it unchanged.

Selected by ``settings.verification_mode == "single"`` (the default).
"""

import json
import logging

from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import Strategy, StrategyStatus
from app.services import notifications, prompt_safety, usage_meter
from app.services.anthropic_client import (JUDGE_TEMPERATURE, TruncatedResponseError,
                                            get_client)
from app.verification.passes import (JUDGE_MATERIAL, PRECEDENCE_RULE,
                                     VerificationPassSpec, build_passes)

logger = logging.getLogger(__name__)

DOC_MARKER = "<<<CORRECTED_DOCUMENT>>>"

SINGLE_SYSTEM = (
    "You are Vectorae's senior go-to-market reviewer AND editor. In one pass "
    "you (1) judge the strategy against EVERY criterion listed, strictly: "
    "FAIL whenever a criterion is not clearly satisfied; and (2) if any "
    "criterion fails, rewrite the strategy so that every failed criterion is "
    "satisfied, changing only what the fixes require and preserving everything "
    "else, including all markdown structure and every compliance element "
    "(unsubscribe, postal address, lawful basis, approved templates, opt-in). "
    "Never invent statistics, figures or customer names that are not in the "
    "research; label any estimate as an assumption."
)

SINGLE_QUESTION = """CRITERIA (judge every one; key in brackets):
{criteria}

{precedence_rule}
{open_findings}
OUTPUT FORMAT -- exactly this, nothing else:
1. A JSON object on its own: {{"verdicts": [{{"key": "<criterion key>",
   "result": "PASS" | "FAIL", "fix_description": "<when FAIL: at most three
   sentences on what you changed or must change; null on PASS>"}}]}}
   with exactly one verdict per criterion key, judged on the document AS GIVEN.
2. The line {marker}
3. If every verdict is PASS: the single word NONE. Otherwise: the complete
   corrected document (markdown), with every failed criterion fixed. No
   <<<EXTERNAL_TEXT / EXTERNAL_TEXT>>> markers, no preamble, no commentary."""


def _criteria_text(specs: list[VerificationPassSpec]) -> str:
    return "\n".join(f"{s.pass_no}. [{s.key}] {s.name}: {s.criterion}" for s in specs)


def parse_answer(text: str, specs) -> tuple[dict[str, tuple[bool, str | None]], str | None]:
    """(verdicts by key, corrected document or None). Fail closed: a criterion
    with no parseable verdict is FAIL."""
    head, _, tail = (text or "").partition(DOC_MARKER)
    verdicts: dict[str, tuple[bool, str | None]] = {}
    start, end = head.find("{"), head.rfind("}")
    data = {}
    if start != -1 and end > start:
        try:
            data = json.loads(head[start:end + 1])
        except ValueError:
            data = {}
    raw = data.get("verdicts") if isinstance(data, dict) else None
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict):
            key = str(item.get("key", "")).strip()
            if key and key not in verdicts:
                verdicts[key] = (str(item.get("result", "")).strip().upper() == "PASS",
                                 item.get("fix_description"))
    for spec in specs:
        verdicts.setdefault(spec.key, (False, f"Reviewer gave no verdict for '{spec.name}'."))
    document = tail.strip()
    if not document or document.upper() == "NONE":
        document = None
    return verdicts, document


def _review_and_correct(strategy: Strategy, support: str, specs,
                        open_findings: list[str]) -> str:
    from app.verification import loop  # noqa: PLC0415  (shared helpers)

    findings = ""
    if open_findings:
        findings = ("\nOPEN FINDINGS from the previous round (fix these too):\n"
                    + prompt_safety.block("\n".join(f"- {f}" for f in open_findings)) + "\n")
    kwargs = dict(
        system=SINGLE_SYSTEM,
        temperature=JUDGE_TEMPERATURE,
        cache_prefix=JUDGE_MATERIAL.format(
            strategy_document=loop._document_for_prompt(strategy), support_block=support),
        prompt=SINGLE_QUESTION.format(criteria=_criteria_text(specs),
                                      precedence_rule=PRECEDENCE_RULE,
                                      open_findings=findings, marker=DOC_MARKER),
    )
    ceiling = settings.verification_single_max_tokens
    try:
        return get_client().complete(max_tokens=ceiling, **kwargs)
    except TruncatedResponseError as first:
        retry = min(ceiling * 2, loop._MODEL_MAX_OUTPUT_TOKENS)
        if retry <= first.limit:
            raise
        logger.warning("single-step verification hit %s tokens -- retrying at %s",
                       first.limit, retry)
        return get_client().complete(max_tokens=retry, **kwargs)


def run_single_step_verification(session: Session, strategy: Strategy,
                                 max_rounds: int | None = None) -> StrategyStatus:
    from app.verification import loop  # noqa: PLC0415  (shared helpers)

    strategy.status = StrategyStatus.VERIFYING
    session.commit()

    specs = build_passes(strategy.flow_type)
    by_key = {s.key: s for s in specs}
    rounds = max(1, max_rounds if max_rounds is not None
                 else settings.verification_single_max_rounds)
    original_doc = strategy.strategy_document or ""
    approved_compliance = loop._compliance_elements(original_doc)
    open_findings: list[str] = []
    all_pass = False

    for rnd in range(1, rounds + 1):
        last_round = rnd == rounds
        support = loop._support_block(session, strategy)
        try:
            try:
                answer = _review_and_correct(strategy, support, specs, open_findings)
            finally:
                usage_meter.flush_active(session)  # F-AI-01: durable spend
        except TruncatedResponseError as exc:
            loop._log_attempt(
                strategy, by_key[loop.FACTUAL_PASS_KEY], rnd, "FAIL",
                "The corrected document exceeded the output ceiling; it was not saved.",
                False, conflict={"reason": f"Correction cut off at {exc.limit} tokens; "
                                           f"the document was left unchanged.",
                                 "candidates": list(open_findings),
                                 "output_token_ceiling": exc.limit})
            session.commit()
            break

        verdicts, corrected = parse_answer(answer, specs)
        failing = {k: fix for k, (ok, fix) in verdicts.items() if not ok}
        # Guard findings from the previous round are only cleared by a PASS on
        # a document that no longer has the problem; re-check deterministically.
        guard_issues = []
        dropped = sorted(approved_compliance
                         - loop._compliance_elements(strategy.strategy_document))
        if dropped:
            guard_issues.append(f"Restore compliance elements: {', '.join(dropped)}.")
            failing.setdefault(loop.SHIP_BLOCKING_PASS_KEY, guard_issues[-1])

        will_correct = bool(failing) and not last_round and corrected is not None
        for spec in specs:
            ok = spec.key not in failing
            loop._log_attempt(strategy, spec, rnd, "PASS" if ok else "FAIL",
                              None if ok else (failing[spec.key] or
                                               f"Criterion '{spec.name}' not satisfied."),
                              will_correct and not ok, outcome="single_step")
        session.commit()

        if not failing:
            all_pass = True
            break
        if last_round:
            break

        open_findings = [f"[{by_key[k].name}] {fix}" for k, fix in failing.items() if fix]
        if corrected is None:
            continue  # nothing returned to apply; the next round tries again

        # Vet the correction before applying it (no model calls).
        lost = sorted(approved_compliance - loop._compliance_elements(corrected))
        invented = loop._unsupported_facts(corrected, [support, original_doc, *open_findings])
        if lost or invented:
            if lost:
                open_findings.append(f"Your correction removed compliance elements "
                                     f"({', '.join(lost)}); keep them.")
            if invented:
                open_findings.append(f"Your correction added {'; '.join(invented)}; "
                                     f"remove them or use only figures from the research.")
            loop._log_attempt(strategy, by_key[loop.FACTUAL_PASS_KEY if invented
                                               else loop.SHIP_BLOCKING_PASS_KEY],
                              rnd, "FAIL", " ".join(open_findings[-2:]), False,
                              outcome="correction_rejected")
            session.commit()
            continue  # correction rejected; next round corrects it again
        strategy.strategy_document = corrected
        session.commit()

    strategy.status = StrategyStatus.VERIFIED if all_pass else StrategyStatus.NEEDS_HUMAN_REVIEW
    session.commit()

    owner = notifications.owner_of_strategy(session, strategy)
    if owner is not None:
        notifications.dispatch(
            notifications.notify_strategy_ready(owner, strategy.id) if all_pass
            else notifications.notify_strategy_needs_review(owner, strategy.id))
    else:
        logger.warning("strategy %s has no resolvable owner - no notification sent",
                       strategy.id)
    return strategy.status
