"""Single-step verification: one call checks every criterion AND corrects.

Each round is ONE model call. The reviewer reads the strategy (and, for Flow 2,
the GTM plan) with the research, judges all ten criteria, and -- when any
criterion fails -- returns the corrected document(s) in the same answer.

Corrections accumulate. Each round's correction becomes the WORKING DRAFT the
next round judges and corrects further, so a later round fixes what an earlier
one got almost right instead of starting over from the original. Rounds repeat
(``verification_single_max_rounds``, default 4) until every criterion passes
on a draft that is also clean under the deterministic guards. The final round
only checks, so nothing is VERIFIED without a check after its last change.

Fail-closed rules:

* Legal & compliance must come back an explicit PASS; never assumed.
* A missing or unparseable verdict is a FAIL.
* Deterministic guards (no model calls) vet every draft:
  - a draft that drops a compliance element the strategy stated is discarded
    (the previous draft is kept) and the next round is told to restore it;
  - a draft that introduces figures or customer names found in none of the
    research, the original documents or the findings is kept as the working
    draft, but is not saved and cannot pass until the next round removes or
    sources them. The research is checked in full, not the bounded excerpt
    the reviewer reads.
* A draft is written to the database only when it is guard-clean.
* An answer cut off at the output ceiling (even after one retry at double) is
  never applied.

Still failing after the last round -> NEEDS_HUMAN_REVIEW. Every verdict is
logged to ``verified_passes_json`` in the per-criterion shape the UI and the
override flow read.

Selected by ``settings.verification_mode == "single"`` (the default).
"""

import json
import logging
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import FlowType, ResearchStep, Strategy, StrategyStatus
from app.services import notifications, prompt_safety, usage_meter
from app.services.anthropic_client import (JUDGE_TEMPERATURE, TruncatedResponseError,
                                            get_client)
from app.verification.passes import (JUDGE_MATERIAL, PRECEDENCE_RULE,
                                     VerificationPassSpec, build_passes)

logger = logging.getLogger(__name__)

DOC_MARKER = "<<<CORRECTED_DOCUMENT>>>"
GTM_MARKER = "<<<CORRECTED_GTM_PLAN>>>"

SINGLE_SYSTEM = (
    "You are Vectorae's senior go-to-market reviewer AND editor. In one pass "
    "you (1) judge the strategy against EVERY criterion listed, strictly: "
    "FAIL whenever a criterion is not clearly satisfied; and (2) if any "
    "criterion fails, rewrite the document(s) so that every failed criterion "
    "is satisfied, changing only what the fixes require and preserving "
    "everything else, including all markdown structure and every compliance "
    "element (unsubscribe, postal address, lawful basis, approved templates, "
    "opt-in). Use ONLY figures that already appear in the research or the "
    "documents; never introduce a new number, percentage or customer name -- "
    "describe an estimate in words and label it an assumption instead."
)

SINGLE_QUESTION = """CRITERIA (judge every one; key in brackets):
{criteria}

{precedence_rule}
{open_findings}
OUTPUT FORMAT -- exactly this, nothing else:
1. A JSON object on its own: {{"verdicts": [{{"key": "<criterion key>",
   "result": "PASS" | "FAIL", "fix_description": "<when FAIL: at most three
   sentences on what is wrong; null on PASS>"}}]}}
   with exactly one verdict per criterion key, judged on the document(s) AS GIVEN.
2. The line {marker}
3. If every verdict is PASS: the single word NONE. Otherwise: the complete
   corrected strategy document (markdown), with every failed criterion fixed.
{gtm_instructions}No <<<EXTERNAL_TEXT / EXTERNAL_TEXT>>> markers, no preamble, no commentary."""

GTM_INSTRUCTIONS = """4. The line {gtm_marker}
5. NONE if the GTM plan needs no change; otherwise the complete corrected GTM
   plan (markdown). Correct the GTM plan when a criterion -- e.g. consistency
   between the two documents -- is best fixed there; both documents must end
   up carrying the same figures.
"""


def _criteria_text(specs: list[VerificationPassSpec]) -> str:
    return "\n".join(f"{s.pass_no}. [{s.key}] {s.name}: {s.criterion}" for s in specs)


def _section(text: str) -> str | None:
    text = (text or "").strip()
    return None if not text or text.upper() == "NONE" else text


def parse_answer(text: str, specs) -> tuple[dict[str, tuple[bool, str | None]],
                                            str | None, str | None]:
    """(verdicts by key, corrected strategy or None, corrected GTM or None).
    Fail closed: a criterion with no parseable verdict is FAIL."""
    head, _, rest = (text or "").partition(DOC_MARKER)
    doc_part, _, gtm_part = rest.partition(GTM_MARKER)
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
    return verdicts, _section(doc_part), _section(gtm_part)


def _full_research(session: Session, strategy: Strategy) -> list[str]:
    """Every phase synthesis, unbounded -- the guard's ground truth."""
    return list(session.execute(
        select(ResearchStep.output).where(ResearchStep.strategy_id == strategy.id,
                                          ResearchStep.step_no % 9 == 0)
    ).scalars())


def _review_and_correct(session: Session, strategy: Strategy, draft: str,
                        gtm_draft: str | None, specs, open_findings: list[str]) -> str:
    from app.verification import loop  # noqa: PLC0415  (shared helpers)

    # The reviewer judges the WORKING drafts, not what is saved.
    view = SimpleNamespace(id=strategy.id, flow_type=strategy.flow_type,
                           product_id=strategy.product_id, gtm_document=gtm_draft)
    support = loop._support_block(session, view)
    findings = ""
    if open_findings:
        findings = ("\nOPEN FINDINGS from the previous round (fix these too):\n"
                    + prompt_safety.block("\n".join(f"- {f}" for f in open_findings)) + "\n")
    gtm_instructions = (GTM_INSTRUCTIONS.format(gtm_marker=GTM_MARKER)
                        if gtm_draft is not None else "")
    kwargs = dict(
        system=SINGLE_SYSTEM,
        temperature=JUDGE_TEMPERATURE,
        cache_prefix=JUDGE_MATERIAL.format(
            strategy_document=prompt_safety.block(draft) if draft else "(empty)",
            support_block=support),
        prompt=SINGLE_QUESTION.format(criteria=_criteria_text(specs),
                                      precedence_rule=PRECEDENCE_RULE,
                                      open_findings=findings, marker=DOC_MARKER,
                                      gtm_instructions=gtm_instructions),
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
    has_gtm = strategy.flow_type is FlowType.NO_CLIENTS and bool(strategy.gtm_document)
    original_gtm = strategy.gtm_document if has_gtm else None
    approved_compliance = loop._compliance_elements(original_doc)
    research = _full_research(session, strategy)

    draft, gtm_draft = original_doc, original_gtm
    draft_issues: list[str] = []  # guard problems of the current drafts
    open_findings: list[str] = []
    all_pass = False

    def invented_in(text: str | None, own_original: str | None) -> list[str]:
        if not text:
            return []
        sources = [*research, original_doc, original_gtm or "", own_original or "",
                   *open_findings]
        return loop._unsupported_facts(text, sources)

    for rnd in range(1, rounds + 1):
        last_round = rnd == rounds
        try:
            try:
                answer = _review_and_correct(session, strategy, draft, gtm_draft,
                                             specs, open_findings)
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

        verdicts, corrected, corrected_gtm = parse_answer(answer, specs)
        failing = {k: fix for k, (ok, fix) in verdicts.items() if not ok}
        # A draft with unresolved guard problems cannot pass, whatever the
        # reviewer said: the factual criterion stays FAIL until they are gone.
        if draft_issues:
            failing.setdefault(loop.FACTUAL_PASS_KEY, " ".join(draft_issues))

        will_correct = bool(failing) and not last_round and (
            corrected is not None or corrected_gtm is not None)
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
        if corrected is None and corrected_gtm is None:
            continue  # nothing to apply; the next round tries again

        new_draft = corrected if corrected is not None else draft
        new_gtm = corrected_gtm if (has_gtm and corrected_gtm is not None) else gtm_draft

        lost = sorted(approved_compliance - loop._compliance_elements(new_draft))
        if lost:
            # Never carry a draft that drops compliance; keep the previous one.
            msg = (f"Your correction removed compliance elements ({', '.join(lost)}); "
                   f"keep them.")
            open_findings.append(msg)
            loop._log_attempt(strategy, by_key[loop.SHIP_BLOCKING_PASS_KEY], rnd, "FAIL",
                              msg, False, outcome="correction_rejected")
            session.commit()
            continue

        draft, gtm_draft = new_draft, new_gtm
        invented = invented_in(draft, original_doc) + invented_in(
            gtm_draft if gtm_draft != original_gtm else None, original_gtm)
        if invented:
            # Keep the draft (its fixes are progress) but do not save it, and
            # have the next round remove or source the new figures.
            draft_issues = [f"The corrected draft added {'; '.join(invented)}; remove "
                            f"them or use only figures from the research."]
            open_findings.extend(draft_issues)
            loop._log_attempt(strategy, by_key[loop.FACTUAL_PASS_KEY], rnd, "FAIL",
                              draft_issues[0], False, outcome="draft_needs_sourcing")
        else:
            draft_issues = []
            strategy.strategy_document = draft
            if has_gtm:
                strategy.gtm_document = gtm_draft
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
