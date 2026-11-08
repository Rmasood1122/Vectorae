"""Consensus verification — the fast replacement for the 10-pass loop.

Instead of 10 sequential judge calls (each with its own fail -> rewrite ->
re-judge cycle), one review round is:

1. Combined review: ONE judge call scores every criterion at once and returns
   a PASS/FAIL verdict per criterion.
2. Reviewer panel: that review runs ``verification_consensus_reviewers`` times
   (default 3) in parallel; each criterion takes the majority verdict.
3. Strict legal gate: the legal-compliance criterion is never decided by
   majority. It passes only if EVERY reviewer passes it (unanimous). A missing
   or malformed verdict counts as FAIL (fail closed).

If any criterion fails and rounds remain:

4. Combined fix: ONE rewrite addresses every failed criterion together, then
   the panel reviews again.
5. Deterministic guards on the rewrite (no model calls): it must keep every
   compliance element the original document stated, and must not introduce
   figures or customer names absent from the research (``_unsupported_facts``).
   Either regression fails the strategy closed and the rewrite is discarded,
   so the stored document is always the text the panel last judged.

A criterion still failing after the last round leaves the strategy in
NEEDS_HUMAN_REVIEW, exactly like the legacy loop. Every verdict is logged to
``verified_passes_json`` in the legacy per-pass shape, so the override flow
and the UI read it unchanged.

Selected by ``settings.verification_mode == "consensus"`` (the default);
``"legacy"`` keeps the original 10-pass loop as a fallback.
"""

import contextvars
import logging
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import Strategy, StrategyStatus
from app.services import notifications, usage_meter
from app.services.anthropic_client import (JUDGE_TEMPERATURE, TruncatedResponseError,
                                            get_client)
from app.verification.passes import (JUDGE_MATERIAL, PRECEDENCE_RULE,
                                     VerificationPassSpec, build_passes)

logger = logging.getLogger(__name__)

PANEL_SYSTEM = (
    "You are a strict, senior go-to-market reviewer inside Vectorae. You "
    "evaluate a strategy against EVERY criterion listed and respond with ONLY "
    'a JSON object: {"verdicts": [{"key": "<criterion key>", "result": '
    '"PASS" | "FAIL", "fix_description": "<required when FAIL: a concrete '
    'instruction describing exactly what to change>"}]}. Give exactly one '
    "verdict per criterion. Judge each criterion independently. No prose. No "
    "markdown fences. FAIL whenever a criterion is not clearly satisfied. "
    "Keep each fix_description to at most three sentences; use null on PASS."
)

PANEL_QUESTION = """CRITERIA (judge every one; key in brackets):
{criteria}

{precedence_rule}

Return one verdict per criterion key."""

PANEL_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "result": {"type": "string"},
                    "fix_description": {"type": ["string", "null"]},
                },
                "required": ["key", "result"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["verdicts"],
    "additionalProperties": False,
}


def _criteria_text(specs: list[VerificationPassSpec]) -> str:
    return "\n".join(f"{s.pass_no}. [{s.key}] {s.name}: {s.criterion}" for s in specs)


def _one_review(specs, strategy: Strategy, support: str) -> dict[str, tuple[bool, str | None]]:
    """One reviewer's verdicts, keyed by criterion. A reviewer that errors or
    omits a criterion yields FAIL for it (fail closed)."""
    from app.verification import loop  # noqa: PLC0415  (shared helpers)

    try:
        data = get_client().complete_json(
            temperature=JUDGE_TEMPERATURE,
            system=PANEL_SYSTEM,
            cache_prefix=JUDGE_MATERIAL.format(
                strategy_document=loop._document_for_prompt(strategy),
                support_block=support,
            ),
            prompt=PANEL_QUESTION.format(criteria=_criteria_text(specs),
                                         precedence_rule=PRECEDENCE_RULE),
            schema=PANEL_SCHEMA,
            # Ten verdicts with fix notes overflow the 4,096-token default
            # (seen live 2026-11-08: all three reviewers cut off -> every
            # criterion FAIL). A cut-off answer still fails closed.
            max_tokens=settings.verification_consensus_max_tokens,
        )
    except Exception as exc:  # noqa: BLE001 — a failed reviewer is a FAIL vote
        logger.warning("consensus reviewer failed: %s", exc)
        data = {}
    verdicts: dict[str, tuple[bool, str | None]] = {}
    raw = data.get("verdicts") if isinstance(data, dict) else None
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", "")).strip()
        if key and key not in verdicts:
            verdicts[key] = (str(item.get("result", "")).strip().upper() == "PASS",
                             item.get("fix_description"))
    for spec in specs:
        verdicts.setdefault(spec.key, (False, f"Reviewer gave no verdict for '{spec.name}'."))
    return verdicts


def _panel_review(specs, strategy: Strategy, support: str, reviewers: int):
    """Run `reviewers` combined reviews in parallel; each runs in a copy of the
    caller's context so usage metering (contextvars) still sees the calls."""
    def run():
        return _one_review(specs, strategy, support)

    if reviewers == 1:
        return [run()]
    with ThreadPoolExecutor(max_workers=reviewers) as pool:
        futures = [pool.submit(contextvars.copy_context().run, run) for _ in range(reviewers)]
        return [f.result() for f in futures]


def aggregate(specs, reviews, strict_key: str) -> dict[str, tuple[bool, str | None, str]]:
    """Per criterion: (passed, fix_description, vote summary).

    Majority wins, except `strict_key` (legal) which needs every reviewer to
    pass it. A tie is not a majority, so it fails."""
    out = {}
    for spec in specs:
        votes = [r[spec.key] for r in reviews]
        passes = sum(1 for ok, _ in votes if ok)
        if spec.key == strict_key:
            passed = passes == len(votes)
        else:
            passed = passes * 2 > len(votes)
        fixes = [fix for ok, fix in votes if not ok and fix]
        fix = None
        if not passed:
            fix = Counter(fixes).most_common(1)[0][0] if fixes else (
                f"Criterion '{spec.name}' not satisfied; revise the strategy to satisfy it.")
        out[spec.key] = (passed, fix, f"{passes}/{len(votes)} reviewers PASS")
    return out


def run_consensus_verification(session: Session, strategy: Strategy,
                               max_rounds: int | None = None) -> StrategyStatus:
    from app.verification import loop  # noqa: PLC0415  (shared helpers)

    strategy.status = StrategyStatus.VERIFYING
    session.commit()

    specs = build_passes(strategy.flow_type)
    by_key = {s.key: s for s in specs}
    reviewers = max(1, settings.verification_consensus_reviewers)
    rounds = max(1, max_rounds if max_rounds is not None
                 else min(loop.max_attempts_for(strategy), settings.verification_consensus_max_rounds))

    original_doc = strategy.strategy_document or ""
    approved_compliance = loop._compliance_elements(original_doc)
    failed_closed = False
    failing: dict[str, str] = {}

    for rnd in range(1, rounds + 1):
        support = loop._support_block(session, strategy)
        reviews = _panel_review(specs, strategy, support, reviewers)
        usage_meter.flush_active(session)  # F-AI-01: durable spend
        verdicts = aggregate(specs, reviews, loop.SHIP_BLOCKING_PASS_KEY)

        failing = {k: fix for k, (ok, fix, _) in verdicts.items() if not ok}
        last_round = rnd == rounds
        for spec in specs:
            ok, fix, votes = verdicts[spec.key]
            loop._log_attempt(strategy, spec, rnd, "PASS" if ok else "FAIL",
                              fix, bool(failing) and not last_round and not ok,
                              outcome=f"consensus: {votes}")
        session.commit()

        if not failing or last_round:
            break

        # One combined rewrite for every failed criterion.
        failed_specs = [by_key[k] for k in failing]
        combined = VerificationPassSpec(
            0, "combined_fix", "; ".join(s.name for s in failed_specs), "")
        instruction = "\n".join(f"- [{by_key[k].name}] {fix}" for k, fix in failing.items())
        try:
            try:
                revised = loop._generate_fix(combined, strategy, instruction)
            finally:
                usage_meter.flush_active(session)
        except TruncatedResponseError as exc:
            loop._log_attempt(
                strategy, failed_specs[0], rnd, "FAIL", instruction, False,
                conflict={"reason": (f"The combined rewrite exceeded the {exc.limit}-token "
                                     f"output ceiling; the document was left unchanged."),
                          "candidates": list(failing.values()),
                          "output_token_ceiling": exc.limit})
            session.commit()
            failed_closed = True
            break
        if not revised:
            break

        # Deterministic guards — no model calls. A rejected rewrite is
        # DISCARDED, not saved: the panel verdicts just logged judged the
        # current text, and the manual sign-off reads that run, so saving a
        # rejected rewrite would let a sign-off ship text no reviewer passed
        # (seen live 2026-11-08: four unsourced figures).
        dropped = sorted(approved_compliance - loop._compliance_elements(revised))
        invented = loop._unsupported_facts(revised, [support, original_doc, instruction])
        if dropped:
            loop._log_attempt(
                strategy, by_key[loop.SHIP_BLOCKING_PASS_KEY], rnd, "FAIL",
                f"The automatic rewrite removed compliance elements "
                f"({', '.join(dropped)}), so it was discarded and the document "
                f"is unchanged. The failed checks below still apply to it.",
                False, outcome="compliance_regressed")
            failed_closed = True
        if invented:
            loop._log_attempt(
                strategy, by_key[loop.FACTUAL_PASS_KEY], rnd, "FAIL",
                f"The automatic rewrite added {'; '.join(invented)}, so it was "
                f"discarded and the document is unchanged. The failed checks "
                f"below still apply to it.",
                False, outcome="facts_regressed")
            failed_closed = True
        if not failed_closed:
            strategy.strategy_document = revised
        session.commit()
        if failed_closed:
            break

    needs_review = failed_closed or bool(failing)
    strategy.status = (StrategyStatus.NEEDS_HUMAN_REVIEW if needs_review
                       else StrategyStatus.VERIFIED)
    session.commit()

    owner = notifications.owner_of_strategy(session, strategy)
    if owner is not None:
        notifications.dispatch(
            notifications.notify_strategy_needs_review(owner, strategy.id)
            if needs_review else notifications.notify_strategy_ready(owner, strategy.id))
    else:
        logger.warning("strategy %s has no resolvable owner - no notification sent",
                       strategy.id)
    return strategy.status
