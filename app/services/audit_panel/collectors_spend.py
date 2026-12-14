"""Model-spend facts: what the account has spent today against its plan's
daily cap (app/core/plans.py `max_ai_spend_usd_per_day`, read through
usage_meter.account_daily_cap so an exempt account and a capless plan are
handled the way enforcement handles them), and this strategy's share."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import ApiUsage
from app.services import spend_guard, usage_meter
from app.services.audit_panel import _scope
from app.services.audit_panel.contract import AREA_SPEND, AUDIT_EVERY_DAYS, Facts


def usd(micros: int) -> float:
    return round(int(micros or 0) / 1_000_000, 2)


def collect(db: Session, strategy_id, owner_id, *, now: datetime,
            window_days: int = AUDIT_EVERY_DAYS) -> Facts:
    _scope.owned_strategy(db, strategy_id, owner_id)
    owner = _scope.as_uuid(owner_id)
    sid = _scope.as_uuid(strategy_id)
    now = _scope.aware(now)

    def strategy_spend(since) -> int:
        # Both ids: a usage row is this strategy's AND this account's.
        return int(db.execute(
            select(func.coalesce(func.sum(ApiUsage.cost_micros), 0))
            .where(ApiUsage.user_id == owner, ApiUsage.strategy_id == sid,
                   ApiUsage.ts >= since, ApiUsage.ts <= now)).scalar_one() or 0)

    today = usage_meter.utc_day_start(now)
    spent_today = usage_meter.account_spent_today_micros(db, owner, now)
    cap, plan_name = usage_meter.account_daily_cap(db, owner)
    monthly_cap = spend_guard.cap_micros(db, owner)

    numbers: dict = {
        "account_spend_today_usd": usd(spent_today),
        "strategy_spend_today_usd": usd(strategy_spend(today)),
        "strategy_spend_in_window_usd": usd(
            strategy_spend(_scope.window_start(now, window_days))),
        "daily_cap_set": 1 if cap is not None else 0,
        "monthly_cap_set": 1 if monthly_cap is not None else 0,
        "window_days": window_days,
    }
    if cap is not None:
        numbers["daily_cap_usd"] = usd(cap)
        numbers["daily_cap_used_pct"] = round(100 * spent_today / cap, 1) if cap else 100.0
    if monthly_cap is not None:
        numbers["monthly_cap_usd"] = usd(monthly_cap)
    return Facts(AREA_SPEND, numbers, {"plan": str(plan_name or "")[:30]})
