"""The 72-step pipeline engine.

Resumability contract (project knowledge, section C):
- every step's output is committed to `research_steps` BEFORE the next
  step starts;
- a crashed run resumes from the first missing step, never from step 1;
- the UNIQUE (strategy_id, pipeline, step_no) constraint makes duplicate
  execution physically impossible even under racing workers.

Flow 1 (with_clients) runs the STRATEGY 72. Flow 2 (no_clients) runs
STRATEGY 72 then GTM 72 (144 total).
"""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import (
    FlowType,
    PastClient,
    PipelineKind,
    Product,
    ResearchStep,
    Strategy,
)
from app.pipeline.budget_plan import planned_step_nos
from app.pipeline.registry import SYSTEM_PROMPT, StepSpec, get_steps
from app.services.anthropic_client import get_client

logger = logging.getLogger(__name__)


def pipelines_for_flow(flow_type: FlowType) -> list[PipelineKind]:
    if flow_type is FlowType.NO_CLIENTS:
        return [PipelineKind.STRATEGY, PipelineKind.GTM]
    return [PipelineKind.STRATEGY]


# --------------------------------------------------------------------------
# Progress / resume position
# --------------------------------------------------------------------------


def completed_step_nos(session: Session, strategy_id: uuid.UUID, pipeline: PipelineKind) -> set[int]:
    rows = session.execute(
        select(ResearchStep.step_no).where(
            ResearchStep.strategy_id == strategy_id,
            ResearchStep.pipeline == pipeline,
        )
    ).scalars()
    return set(rows)


def next_step(session: Session, strategy: Strategy) -> StepSpec | None:
    """First not-yet-persisted PLANNED step across the strategy's pipelines.

    F-AI-01b: a budget-fitted strategy (steps_per_phase set) skips the steps its
    plan dropped; the phase syntheses are always planned."""
    planned = planned_step_nos(getattr(strategy, "steps_per_phase", None))
    for pipeline in pipelines_for_flow(strategy.flow_type):
        done = completed_step_nos(session, strategy.id, pipeline)
        for spec in get_steps(pipeline):
            if spec.step_no in planned and spec.step_no not in done:
                return spec
    return None


# --------------------------------------------------------------------------
# Context assembly for a step's prompt
# --------------------------------------------------------------------------


def _product_block(product: Product, local_block: str = "") -> str:
    """The product as every step's prompt sees it. Local business mode
    (docs/features/local-business-mode.md) appends the LOCAL BUSINESS CONTEXT
    section when the product is a local business; otherwise the block is
    byte-identical to what it always was."""
    block = f"Name: {product.name}\nType: {product.type.value}\nDescription: {product.description}"
    return f"{block}\n\n{local_block}" if local_block else block


def _patterns_block(session: Session, strategy: Strategy) -> str:
    if strategy.flow_type is not FlowType.WITH_CLIENTS:
        return "(none — Flow 2: no past clients; rely on market research)"
    clients = session.execute(
        select(PastClient).where(PastClient.product_id == strategy.product_id)
    ).scalars().all()
    parts = []
    for i, c in enumerate(clients, 1):
        parts.append(f"Client {i} patterns: {c.extracted_patterns_json or 'not extracted'}")
    return "\n".join(parts) or "(no past clients recorded)"


def _context_block(session: Session, strategy: Strategy, spec: StepSpec) -> tuple[str, str]:
    """Prior research relevant to this step, without blowing the context:
    each earlier phase's synthesis step (step 9 of that phase) + full outputs
    of the current phase so far.

    Returned as (stable, phase). `stable` -- earlier phases' syntheses, the
    strategy syntheses a GTM step sees, playbook insights and market signals
    -- is the same for every step of a phase, so it goes in the cached prefix
    (Phase 3 item 3); `phase` -- this phase's outputs so far -- grows step by
    step and follows it."""
    rows = session.execute(
        select(ResearchStep)
        .where(
            ResearchStep.strategy_id == strategy.id,
            ResearchStep.pipeline == spec.pipeline,
            ResearchStep.step_no < spec.step_no,
        )
        .order_by(ResearchStep.step_no)
    ).scalars().all()

    parts: list[str] = []
    phase_parts: list[str] = []
    for r in rows:
        entry = f"[Phase {r.phase} / Step {r.step_no}: {r.name}]\n{r.output}"
        if r.phase == spec.phase:
            phase_parts.append(entry)
        elif r.step_no % 9 == 0:
            parts.append(entry)

    # Flow 2 GTM steps also see the strategy pipeline's phase syntheses.
    if spec.pipeline is PipelineKind.GTM:
        strat_rows = session.execute(
            select(ResearchStep)
            .where(
                ResearchStep.strategy_id == strategy.id,
                ResearchStep.pipeline == PipelineKind.STRATEGY,
                ResearchStep.step_no % 9 == 0,
            )
            .order_by(ResearchStep.step_no)
        ).scalars().all()
        for r in strat_rows:
            parts.append(f"[Strategy research — Phase {r.phase} synthesis]\n{r.output}")

    # M8-C1: playbook injection at Phase 6 (messaging & offer design) and
    # Phase 8 (execution plan). Graceful on empty playbooks — get_insights()
    # never raises and returns an explicit "no data yet" block on first runs.
    if spec.pipeline is PipelineKind.STRATEGY and spec.phase in (6, 8):
        from app.services.playbook_service import PlaybookService

        user_id = None
        try:
            user_id = str(strategy.product.user_id)
        except Exception:
            pass
        parts.append(PlaybookService.get_insights(session, user_id=user_id))

    # Feature Group 1: live market signals (news + Apollo funding/hiring for
    # the ICP), fetched once before Phase 1 by run_pipeline. Injected where
    # they change the research: Phase 1 (value proposition, triggers worth
    # naming) and Phase 3 (which segments are moving right now).
    if spec.pipeline is PipelineKind.STRATEGY and spec.phase in (1, 3):
        from app.services.market_intel import signals_block

        block = signals_block(strategy)
        if block:
            parts.append(block)

    return ("\n\n".join(parts) or "(none yet — this is the first phase)",
            "\n\n".join(phase_parts) or "(this is the first step of this phase)")


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------


def run_step(session: Session, strategy: Strategy, spec: StepSpec) -> None:
    """Execute ONE step and commit its row before returning."""
    product = session.get(Product, strategy.product_id)
    from app.services import local_business  # noqa: PLC0415

    stable_context, phase_context = _context_block(session, strategy, spec)
    prefix, prompt = spec.build_prompt(
        product_block=_product_block(product,
                                     local_business.block_for_strategy(session, strategy)),
        patterns_block=_patterns_block(session, strategy),
        stable_context=stable_context,
        phase_context=phase_context,
    )
    # Feature Group 1: on a phase-synthesis step, with consensus enabled and an
    # OpenAI key configured, GPT-4o answers the same brief in parallel and
    # disagreements become uncertain zones. Claude's answer is still the one
    # persisted below -- see app/services/consensus.py.
    from app.services import consensus  # noqa: PLC0415

    claude = get_client()
    if consensus.applies(session, strategy, spec):
        output = consensus.run_step(session, strategy, spec, system=SYSTEM_PROMPT,
                                    prompt=prompt, claude=claude, cache_prefix=prefix)
    else:
        output = claude.complete(system=SYSTEM_PROMPT, prompt=prompt, cache_prefix=prefix)

    # An empty answer is not research. Persisting it would mark the step done
    # and feed nothing to every later step; fail closed and let the worker
    # retry, as the OpenAI path and a truncated answer already do.
    if not (output or "").strip():
        raise RuntimeError(f"step {spec.id}: the model returned an empty answer")

    session.add(
        ResearchStep(
            strategy_id=strategy.id,
            pipeline=spec.pipeline,
            phase=spec.phase,
            step_no=spec.step_no,
            step_id=spec.id,
            name=spec.name,
            inputs_json={"prompt_chars": len(prefix) + len(prompt)},
            output=output,
            model=settings.anthropic_model,
        )
    )
    try:
        session.commit()  # persist BEFORE the next step starts — the rule
    except IntegrityError:
        # A racing worker persisted this step first. Its output is saved;
        # discard ours and move on. Resumability holds either way.
        session.rollback()
        logger.warning("step %s already persisted by another worker — skipping", spec.id)


# --------------------------------------------------------------------------
# Advanced mode (steps_per_phase == 0): no step-by-step research
# --------------------------------------------------------------------------

ADVANCED_STEPS_PER_PHASE = 0

ADVANCED_INSTRUCTION = """ADVANCED RESEARCH MODE — produce the WHOLE pipeline in one pass.

Work through these eight phases in order. For each phase, internally:
1. decompose it into the sub-questions its listed topics raise;
2. reason from at least three perspectives (buyer, competitor, operator);
3. draft the answer, then self-critique it: flag every claim that is an
   assumption, remove anything unsupported, resolve contradictions with
   earlier phases (later phases refine earlier ones);
4. write the final, decision-ready synthesis for that phase.

PHASES:
{phases}

Respond with ONLY a JSON object: {{"phases": [{{"phase": <1-8>, "synthesis":
"<the final synthesis for that phase, markdown>"}}]}} — exactly one entry per
phase, no prose outside the JSON."""

ADVANCED_SCHEMA = {
    "type": "object",
    "properties": {"phases": {"type": "array", "items": {
        "type": "object",
        "properties": {"phase": {"type": "integer"}, "synthesis": {"type": "string"}},
        "required": ["phase", "synthesis"], "additionalProperties": False}}},
    "required": ["phases"], "additionalProperties": False,
}


def is_advanced(strategy: Strategy) -> bool:
    return getattr(strategy, "steps_per_phase", None) == ADVANCED_STEPS_PER_PHASE


def _run_advanced_pipeline(session: Session, strategy: Strategy, pipeline: PipelineKind) -> int:
    """One model call writes the eight phase syntheses (step_no 9, 18, ..., 72)
    the rest of the system reads. Only phases not yet persisted are written,
    so a resumed run never redoes saved work. Returns rows written."""
    specs = get_steps(pipeline)
    synths = [s for s in specs if s.step_no % 9 == 0]
    done = completed_step_nos(session, strategy.id, pipeline)
    missing = [s for s in synths if s.step_no not in done]
    if not missing:
        return 0

    product = session.get(Product, strategy.product_id)
    from app.services import local_business  # noqa: PLC0415

    first_ctx, _ = _context_block(session, strategy, synths[0])
    last_ctx, _ = _context_block(session, strategy, synths[-1])
    stable = first_ctx if first_ctx == last_ctx else f"{first_ctx}\n\n{last_ctx}"
    phase_lines = []
    for s in synths:
        topics = ", ".join(x.name for x in specs if x.phase == s.phase and x.step_no != s.step_no)
        phase_lines.append(f"{s.phase}. {s.phase_title} — covers: {topics}")
    prefix, _ = synths[0].build_prompt(
        product_block=_product_block(product,
                                     local_business.block_for_strategy(session, strategy)),
        patterns_block=_patterns_block(session, strategy),
        stable_context=stable, phase_context="")
    data = get_client().complete_json(
        system=SYSTEM_PROMPT, cache_prefix=prefix,
        prompt=ADVANCED_INSTRUCTION.format(phases="\n".join(phase_lines)),
        schema=ADVANCED_SCHEMA, max_tokens=settings.research_advanced_max_tokens)

    by_phase = {}
    for item in (data or {}).get("phases") or []:
        if isinstance(item, dict) and str(item.get("synthesis") or "").strip():
            by_phase.setdefault(int(item.get("phase") or 0), item["synthesis"])
    absent = [s.phase for s in missing if s.phase not in by_phase]
    if absent:
        # Fail closed: an empty phase is not research. The worker retries and
        # the phases already saved are kept.
        raise RuntimeError(f"advanced research returned no synthesis for phases {absent}")

    written = 0
    for s in missing:
        session.add(ResearchStep(
            strategy_id=strategy.id, pipeline=pipeline, phase=s.phase,
            step_no=s.step_no, step_id=s.id, name=s.name,
            inputs_json={"mode": "advanced", "prompt_chars": len(prefix)},
            output=by_phase[s.phase], model=settings.anthropic_model))
        try:
            session.commit()
            written += 1
        except IntegrityError:
            session.rollback()
            logger.warning("step %s already persisted by another worker — skipping", s.id)
    return written


def run_all_steps(session: Session, strategy: Strategy) -> int:
    """Run from wherever the strategy currently is to completion.

    Safe to call on a fresh strategy, a crashed run, or a finished one.
    Returns the number of steps executed in THIS call.
    """
    if is_advanced(strategy):
        from app.services import usage_meter  # noqa: PLC0415

        total = 0
        for pipeline in pipelines_for_flow(strategy.flow_type):
            total += _run_advanced_pipeline(session, strategy, pipeline)
            usage_meter.flush_active(session)
        return total

    executed = 0
    while True:
        spec = next_step(session, strategy)
        if spec is None:
            return executed
        logger.info(
            "strategy %s: running %s step %s/72 — %s",
            strategy.id, spec.pipeline.value, spec.step_no, spec.name,
        )
        run_step(session, strategy, spec)
        # F-AI-01: make this step's spend durable now, so the budget survives a
        # killed worker and a resume counts it.
        from app.services import usage_meter  # noqa: PLC0415

        usage_meter.flush_active(session)
        executed += 1


# --------------------------------------------------------------------------
# Final document assembly
# --------------------------------------------------------------------------


def _assemble(session: Session, strategy: Strategy, pipeline: PipelineKind, heading: str) -> str:
    rows = session.execute(
        select(ResearchStep)
        .where(
            ResearchStep.strategy_id == strategy.id,
            ResearchStep.pipeline == pipeline,
            ResearchStep.step_no % 9 == 0,  # the 8 phase syntheses
        )
        .order_by(ResearchStep.step_no)
    ).scalars().all()
    sections = [f"# {heading}\n"]
    for r in rows:
        sections.append(f"## Phase {r.phase}: {r.name}\n\n{r.output}\n")
    return "\n".join(sections)


def assemble_documents(session: Session, strategy: Strategy) -> None:
    """Write strategy_document (and gtm_document for Flow 2) from the
    eight phase-synthesis outputs of each completed pipeline."""
    strategy.strategy_document = _assemble(
        session, strategy, PipelineKind.STRATEGY, "Client Acquisition Strategy"
    )
    if strategy.flow_type is FlowType.NO_CLIENTS:
        strategy.gtm_document = _assemble(
            session, strategy, PipelineKind.GTM, "Go-To-Market Plan"
        )
    session.commit()
