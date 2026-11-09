# Gate change: the sealed billing tests read prices from the catalog

Date: 2026-11-09. Branch `claude/gate-catalog-priced-billing-tests`. Merge it
**before** the founder pricing PR (`claude/nice-rubin-dij6v0`), which needs it.

## Why this is its own PR

CLAUDE.md: a change to a sealed test file is its own reviewed PR with a
written justification, never a side effect of making a feature pass. The
founders re-priced the plans (2026-11-09). Two sealed files,
`tests/test_annual_billing.py` and `tests/test_annual_billing_review.py`,
wrote the old prices as literals ($349 Growth, $3,490 Growth annual, $6,990
Scale annual, the $124.17 Starter monthly equivalent, the tier list
`starter, growth, scale, enterprise`). They also had two tests where a brand-new
account buys pay per meeting. So a price change by itself would turn the
compliance gate red, even though no legal guard changed.

## What changes (tests only; no app code, no threshold, no list change)

`evals/compliance_testset.yaml`, `evals/registry.yaml` and `evals/baseline.json`
are unchanged. The sealed list is still the same files, and the dataset hash is
unchanged (it covers the testset list and `run_evals.py` only).

| File | Test | Before | After |
|---|---|---|---|
| test_annual_billing.py | `test_annual_price_is_monthly_times_the_constant` | tier ids written out, `== 349_000`, `== 12_417` | annual tiers == monthly tiers == `catalog.MONTHLY_TIERS`, in order. The monthly equivalent is now checked for **every** tier (annual / 12, rounded half up), not one hard-coded value. **Stronger.** |
| test_annual_billing.py | stub / live annual checkout, adapter | `349_000`, `699_000` | `catalog.annual_price_cents("growth" / "scale")` |
| test_annual_billing.py | `test_pay_per_meeting_is_untouched_by_a_pilot` | a new account buys pay per meeting | an account that already has a (cancelled) pay-per-meeting row re-activates it. The guard under test (a pilot never gives pay per meeting a trial) is unchanged. |
| test_annual_billing.py | renewal / trial-end notices | `349_000`, `34_900`, `"$3,490"`, `"$349"` | the catalog price, formatted by `billing._money` (the formatter the emails use) |
| test_annual_billing_review.py | `test_P5_notice_amount_does_not_follow_a_catalog_change` | `== 349_000` | records the billed price **before** the catalog change, asserts the catalog really changed, then asserts the notice still uses the billed price. **Stronger.** |
| test_annual_billing_review.py | `test_stub_rows_use_the_catalog`, consent price tests | `699_000`, `349_000`, `34_900` | `catalog.annual_price_cents` / `catalog.price_cents` |
| test_annual_billing_review.py | `test_pay_per_meeting_needs_no_renewal_consent` | new account | an existing pay-per-meeting account (as above) |

What these tests guard stays the same: annual = monthly × the constant,
renewal consent, stored consent price and interval, notices naming the billed
amount, date and cancel path, and P5 (a later catalog change never changes
what a renewal notice says).

The literals that are **test data** (a webhook that reports a price of
`299_000` or `333_300`, a row the test writes with `349_000`) stay as they
are. They are values the test sets itself, not claims about the catalog.

## Evidence

| Command | Exit | Result |
|---|---|---|
| `pytest tests/test_annual_billing.py tests/test_annual_billing_review.py` on **this branch (master app code)** | 0 | 81 passed |
| The same two files, with the founder pricing change applied | 0 | 81 passed |
| The **old** sealed files, with the founder pricing change applied | 1 | 12 failed, 69 passed. Every failure is a price literal or a new-account pay-per-meeting checkout; none is a guard regression. |
