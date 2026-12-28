"""Analytics aggregates + manual campaign controls (M5 additions).

GET  /strategies/{id}/analytics?granularity=day
    Time series of outcome counts grouped by (bucket, channel, event) plus
    a per-variant aggregate (sent/replied/booked by A/B variant) — the
    groundwork the M8 learning loop and the Analytics page both read.
POST /strategies/{id}/campaign/pause   — manual pause (state + reason)
GET  /strategies/{id}/health
    Feature 1: the 0-100 pipeline health score, its band and the one-line
    instruction that goes with it. Available on every plan — a founder on
    the free tier needs to know their pipeline is empty most of all.
POST /strategies/{id}/campaign/resume  — clears a manual OR bounce pause
    (resuming after a bounce pause is a deliberate human decision; the 3%
    monitor will simply pause again if bounces continue).
"""

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.plans import get_plan
from app.db.base import get_db
from app.db.models import Lead, Message, Outcome, OutcomeEvent, Product, Strategy, User
from app.services import (
    campaign_control,
    pipeline_health,
    reply_intent,
    sequence_completion,
)

router = APIRouter(tags=["analytics"])

_BUCKETS = {"day": "%Y-%m-%d", "week": "%Y-%W", "month": "%Y-%m"}


def _owned_strategy(strategy_id: uuid.UUID, db: Session, current_user: User) -> Strategy:
    """Fetch a strategy and verify it belongs to current_user, else 404.

    Guards both read (analytics) and write (pause/resume) endpoints below —
    without this, any authenticated user could view another account's
    outcome data or sabotage their campaign by pausing/resuming it.
    """
    strategy = db.get(Strategy, strategy_id)
    if strategy is None:
        raise HTTPException(status_code=404, detail="strategy not found")
    product = db.get(Product, strategy.product_id)
    if product is None or product.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="strategy not found")
    return strategy


@router.get("/strategies/{strategy_id}/analytics")
def analytics(
    strategy_id: uuid.UUID,
    granularity: str = Query(default="day"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    _owned_strategy(strategy_id, db, current_user)
    fmt = _BUCKETS.get(granularity)
    if fmt is None:
        raise HTTPException(status_code=422,
                            detail=f"granularity must be one of {sorted(_BUCKETS)}")

    # NOTE: strftime works on SQLite (tests); PostgreSQL uses to_char via
    # func.to_char — pick per dialect so both run the same query shape.
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        pg_fmt = {"day": "YYYY-MM-DD", "week": "IYYY-IW", "month": "YYYY-MM"}[granularity]
        bucket = func.to_char(Outcome.ts, pg_fmt)
    else:
        bucket = func.strftime(fmt, Outcome.ts)

    # Product defect #18: the plan's analytics_history_days (30 on Free, 90 on
    # Starter, ...; -1 = all) limits how far back the time series goes, as the
    # pricing page advertises. Totals elsewhere are not windowed.
    history_days = get_plan(getattr(current_user, "plan", "free") or "free").get(
        "analytics_history_days", -1)
    # An opt-out is counted once per person, however often the link was opened.
    counted = func.count(func.distinct(case(
        (Outcome.event == OutcomeEvent.UNSUBSCRIBED, Outcome.lead_id), else_=Outcome.id)))
    series_query = (
        select(bucket.label("bucket"), Outcome.channel, Outcome.event, counted)
        .join(Lead, Lead.id == Outcome.lead_id)
        .where(Lead.strategy_id == strategy_id)
    )
    if history_days != -1:
        since = datetime.now(timezone.utc) - timedelta(days=int(history_days))
        series_query = series_query.where(Outcome.ts >= since)
    series_rows = db.execute(
        series_query.group_by("bucket", Outcome.channel, Outcome.event).order_by("bucket")
    ).all()

    variant_rows = db.execute(
        select(Message.variant, Outcome.event, counted)
        .join(Message, Message.id == Outcome.message_id)
        .join(Lead, Lead.id == Outcome.lead_id)
        .where(Lead.strategy_id == strategy_id)
        .group_by(Message.variant, Outcome.event)
    ).all()

    variants: dict[str, dict[str, int]] = {}
    for variant, event, count in variant_rows:
        variants.setdefault(variant, {})[event.value] = count

    return {
        "strategy_id": str(strategy_id),
        "granularity": granularity,
        # Days of history in `series`; None = all of it.
        "history_days": None if history_days == -1 else int(history_days),
        "series": [
            {"bucket": b, "channel": ch, "event": ev.value, "count": n}
            for b, ch, ev, n in series_rows
        ],
        "variants": variants,
        # Part 1 Feature 1: the positive reply rate sits BESIDE the raw reply
        # rate, never in place of it -- a high reply rate with a low positive
        # rate is a different problem from having neither.
        "reply_quality": reply_intent.strategy_metrics(db, strategy_id),
        # Part 1 Feature 3: did enrolled prospects receive the whole sequence,
        # and when they did not, was there a decision behind it?
        "completion": sequence_completion.strategy_metrics(db, strategy_id),
        # M8 fills this with playbook scores; the UI renders the container.
        "learning_insights": None,
    }


@router.get("/strategies/{strategy_id}/reply-quality")
def reply_quality(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Part 1 Feature 1, on its own so the campaign header can poll it
    without pulling the whole outcome time series."""
    _owned_strategy(strategy_id, db, current_user)
    return {"strategy_id": str(strategy_id), **reply_intent.strategy_metrics(db, strategy_id)}


@router.post("/strategies/{strategy_id}/campaign/pause")
def pause_campaign(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    # Shared with the connector (app/mcp/tools/campaigns.py).
    strategy = _owned_strategy(strategy_id, db, current_user)
    return campaign_control.pause(db, strategy, current_user)


@router.post("/strategies/{strategy_id}/campaign/stop")
def stop_campaign(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Permanently stop a strategy's outreach (irreversible; data is kept)."""
    strategy = _owned_strategy(strategy_id, db, current_user)
    return campaign_control.stop(db, strategy)


@router.post("/strategies/{strategy_id}/campaign/resume")
def resume_campaign(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    strategy = _owned_strategy(strategy_id, db, current_user)
    return campaign_control.resume(db, strategy)


# ---------------------------------------------------------------------------
# Feature 1 — pipeline health score
# ---------------------------------------------------------------------------


class PipelineHealthComponents(BaseModel):
    """Each sub-score on its own 0-100 scale, BEFORE weighting.

    Exposed because "your pipeline is 46" is not actionable and "your reply
    rate is fine, you have added no leads in three weeks" is.
    """

    model_config = ConfigDict(from_attributes=True)

    reply_rate: float
    completion: float
    freshness: float
    conversations: float


class PipelineHealthOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    score: int
    band: str
    message: str
    components: PipelineHealthComponents
    updated_at: datetime | None


@router.get("/strategies/{strategy_id}/health", response_model=PipelineHealthOut)
def pipeline_health_score(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PipelineHealthOut:
    """The strategy's current pipeline health score.

    Recomputed live on every call rather than read out of the cache columns:
    the whole point of the number is to answer "right now?", and four indexed
    aggregates is a cheaper query than the analytics endpoint next to it. The
    freshly computed result is written back to the strategy's cache columns
    (app/services/pipeline_health.py::persist) so lists and dashboards that
    render many strategies at once can show the score without repeating the
    work.

    No plan gate: this is available on every tier, deliberately. The founder
    whose pipeline is emptiest is the one least likely to be paying.
    """
    strategy = _owned_strategy(strategy_id, db, current_user)
    result = pipeline_health.compute_health_score(db, strategy.id)
    pipeline_health.persist(db, strategy, result)
    return PipelineHealthOut(
        score=result["score"],
        band=result["band"],
        message=result["message"],
        components=PipelineHealthComponents(**result["components"]),
        # None only when persist declined to write (a failed measurement),
        # which is exactly when "as of" must not claim to be now.
        updated_at=strategy.health_updated_at,
    )


@router.get("/strategies/{strategy_id}/completion")
def sequence_completion_metrics(
    strategy_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Part 1 Feature 3: the sequence completion rate and its reason breakdown.

    `completion_rate` counts only enrollments that have FINISHED — a campaign
    on step 2 of 5 has not failed to complete, it simply has not finished, so
    running enrollments are in neither the numerator nor the denominator.
    `dropped_unauthorised` is the number that matters: prospects who stopped
    being contacted without a decision behind it."""
    _owned_strategy(strategy_id, db, current_user)
    return sequence_completion.strategy_metrics(db, strategy_id)


@router.get("/strategies/{strategy_id}/completion/dropped")
def dropped_prospects(
    strategy_id: uuid.UUID,
    unauthorised_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """The work list behind the number: who stopped early and why.

    `unauthorised_only=true` is the one to act on — every prospect whose
    sequence ended without a reply, an unsubscribe, a bounce, a booking, a
    suppression or a human decision in the CRM."""
    _owned_strategy(strategy_id, db, current_user)
    items = sequence_completion.dropped_enrollments(
        db, strategy_id, unauthorised_only=unauthorised_only, limit=limit)
    return {"strategy_id": str(strategy_id), "unauthorised_only": unauthorised_only,
            "total": len(items), "items": items}
