"""Domain 6 of 7 -- limits: what each strategy costs, and whether any limit binds.

Blind to mailboxes, cadence, copy, leads and identity. Every figure is a row
this account already holds; nothing here estimates, and an unmeasurable
figure is reported as unmeasurable rather than as zero.
"""
from __future__ import annotations

from auditor.collect import View, whole
from auditor.record import Evidence, Observation, Subject

READS = frozenset({"list_strategies", "get_strategy"})
DOMAIN = "limits"
CHECKS = frozenset({
    "strategy_budget_nearly_spent",
    "strategy_over_budget",
    "strategy_has_no_budget_on_record",
})

NEAR = 0.85


def _subject(key: str) -> Subject:
    return Subject("account", "self", key)


def run(view: View, *, now: str) -> list[Observation]:
    out: list[Observation] = []
    for strat in whole(view.call("list_strategies")):
        sid = strat.get("id")
        detail = view.call("get_strategy", strategy_id=sid)
        label = detail.get("product_name") or strat.get("product_name") or sid
        budget = detail.get("budget_usd")
        spent = detail.get("spent_usd")

        if budget in (None, 0):
            out.append(Observation(
                check_id="strategy_has_no_budget_on_record", domain=DOMAIN,
                subject=_subject(f"budget:{sid}"),
                statement=(
                    f"Strategy {label} carries no budget, so nothing in this "
                    f"domain can say whether its spend is contained. Reported "
                    f"as unmeasurable, not as zero."),
                evidence=[Evidence("api", "GET /strategies/{id} -> budget_usd",
                                   observed_value=str(budget))],
                suggested_fix="Record a budget, or accept that it is uncapped here."))
            continue

        if spent is None:
            continue
        if spent > budget:
            out.append(Observation(
                check_id="strategy_over_budget", domain=DOMAIN,
                subject=_subject(f"overspend:{sid}"),
                statement=(f"Strategy {label} has spent ${spent:.2f} of a "
                           f"${budget:.2f} budget."),
                evidence=[Evidence("api", "GET /strategies/{id} -> spent_usd, budget_usd",
                                   observed_value=f"{spent} of {budget}")],
                suggested_fix="Raise the budget deliberately, or stop the strategy.",
                money_at_risk_cents=int(round((spent - budget) * 100))))
        elif spent >= budget * NEAR:
            out.append(Observation(
                check_id="strategy_budget_nearly_spent", domain=DOMAIN,
                subject=_subject(f"near_budget:{sid}"),
                statement=(f"Strategy {label} has spent ${spent:.2f} of a "
                           f"${budget:.2f} budget."),
                evidence=[Evidence("api", "GET /strategies/{id} -> spent_usd, budget_usd",
                                   observed_value=f"{spent} of {budget}")],
                suggested_fix="Decide now whether it should keep running."))
    return out
