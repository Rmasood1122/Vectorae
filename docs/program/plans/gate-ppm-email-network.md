# Gate change: the email network on the Pay per meeting plan

Date: 2026-11-09. Branch `claude/gate-ppm-email-network`, stacked on
`claude/exciting-carson-s8iq9t` (PR #214), because it builds on that PR's split
of the two network plan sets (`_LINKEDIN_NETWORK_PLANS` / `_EMAIL_NETWORK_PLANS`).
Merge it **after #214**.

## Why this is its own PR

CLAUDE.md: a sealed-file change is its own reviewed PR with a written
justification, never a side effect of a feature. `tests/test_email_network_guards.py`
is sealed (`evals/compliance_testset.yaml`, phase5-seal-email-network) and one of
its tests asserted that Pay per meeting is refused (402). Sealed files may change
only on `gate/` or `claude/gate-` branches (`.claude/hooks/protect_sealed.py`).

## The decision

Founder decision, 2026-11-09: a Pay per meeting account may import its own mail
data (the email network), as it may now import its LinkedIn connections (#214).
A PPM account pays per booked meeting; finding those meetings among the people
it already emails is the point of the plan. Pay per meeting was excluded only
because it "is not a higher tier" than Growth — a pricing choice, not a
compliance one. Nothing about the email network's legal posture depends on the
plan.

## 1. The sealed test: one plan moved, one test added, no guard weakened

`tests/test_email_network_guards.py::TestGates`

| Before | After |
|---|---|
| `test_lower_plans_get_402_and_store_nothing[FREE, STARTER, PAY_PER_MEETING]` | `[FREE, STARTER]` — still 402, still nothing stored |
| — | `test_pay_per_meeting_imports_and_keeps_every_other_guard` (new) |

The new test asserts, for a PPM account specifically, that:

- the server flag `email_network_enabled` still decides first (off → 409, nothing stored);
- the own-business-contacts attestation is still required (missing → 422, nothing stored);
- with both, the import succeeds and stores the account's own contacts only;
- the B2B filter still drops a personal address (`ben.personal@gmail.com`).

Every other sealed guard in the file (headers only — no subject, body or
Message-ID stored; suppression, F05 and erasure respected; tenancy; sends only
through the chokepoint with the compliant footer; strictest regime for an
unknown region; CASL at send) is plan-independent and runs unchanged.

Legal basis unchanged: GDPR Art. 6(1)(f) / Art. 14 (own business contacts,
attested), CAN-SPAM §7704, CASL s. 6/s. 10 (checked at send), PDPA.

## 2. Code and docs

- `app/core/plans.py`: `_EMAIL_NETWORK_PLANS` gains `pay_per_meeting`.
- `tests/test_email_network.py`, `tests/test_linkedin_network.py` (not sealed):
  plan-table assertions updated.
- Help center (`docs/help-center/02`, `11`, `22`, synced copy, index manifest)
  and `docs/features/email-network.md` say Pay per meeting is included.

## 3. Seal, registry, thresholds, baseline: unchanged

`evals/compliance_testset.yaml` is not edited (the same 61 files stay sealed).
`dataset_hash` covers `evals/compliance_testset.yaml` and `evals/run_evals.py`
only (`run_evals.py::GATED_INPUTS`), so it does not change and the baseline needs
no rebuild. `offline_test_count` rises by one, above its floor.

## Evidence

| Command | Exit | Result |
|---|---|---|
| sealed + related tests on the pre-gate tree (#214), with this branch's tests | 1 | 3 failed: `test_pay_per_meeting_imports_and_keeps_every_other_guard`, `test_the_plan_table` (email network), `test_the_plan_table_says_the_same` |
| `pytest tests/test_email_network_guards.py tests/test_email_network.py` on this branch | 0 | 175 passed |
| `pytest tests/test_linkedin_network.py tests/help_center tests/test_plan_advertising.py tests/test_billing.py` | 0 | passed (with the above: 822) |
| `scripts/gate/quick_gate.sh` | see PR | |
