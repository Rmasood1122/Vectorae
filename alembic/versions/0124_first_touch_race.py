"""One cold opener per person per channel IN FLIGHT -- a partial unique index.

WHY (docs/features/first-touch-suppression.md, "Closing the race").
`app/services/first_touch_guard` already cancels a step-1 message when the
lead had a step-1 from another sequence on the same channel. But
`send_message_impl` claims a message by moving it to SENDING ~400 lines AFTER
that gate runs, so two step-1 rows for one lead dispatched CONCURRENTLY could
both pass the gate before either claimed, and both send. That is not an exotic
interleaving here: `send_time` spreads leads by `spread_key=lead.id`, so every
sequence places the same lead in the same minute, and an audit found 142 leads
armed with 2-5 openers at an identical timestamp. Only `CELERY_CONCURRENCY`
being 1 kept it shut, which is CONFIGURATION -- raising concurrency would have
re-opened it silently.

This index makes the DATABASE arbitrate the claim: at most one message per
(lead_id, channel) may sit in SENDING as a live cold opener, so of two
simultaneous claims exactly one UPDATE can succeed and the loser gets an
IntegrityError, which the send path turns into the same cancellation the gate
would have made.

WHY THE PREDICATE IS `status = 'sending'` AND NOT `IN ('sent', 'sending')`
Measured on this branch before choosing, not assumed:

* Including SENT makes the index forbid two live step-1 rows for one lead on
  one channel in the SAME sequence too. `first_touch_guard.earlier_first_touch`
  deliberately PERMITS that (a resend, a re-enrolment, a repaired send) and
  existing fixtures build it. Probed: 9 cases red across 3 files, 6 of them in
  `tests/test_compliance.py` and `tests/test_deliverability_autopilot.py` --
  both SEALED by `evals/compliance_testset.yaml`, which a feature task may
  neither edit (R-G1) nor weaken (R-G2).
* Including SENT would also make THIS MIGRATION FAIL on any database that
  already holds two SENT openers for one lead and channel, and the API
  entrypoint runs `alembic upgrade head` on boot -- so the API would
  crash-loop on the next auto-deploy (M-35, M-67). With `'sending'` only, no
  historical row is in the index at all: nothing already sent can collide.
* SENDING-only is what the race actually needs, because the race is two
  workers CLAIMING at once. The other half -- a sibling that reached SENT
  while this message was being prepared -- is closed in code, by a re-check
  immediately before the claim.

STILL READ THE PRE-DEPLOY CHECK FIRST. A partial unique index cannot be
created while the table already violates it. A row left in SENDING by a worker
that died mid-send is the realistic violator (a crash between the claim and
the status write). The query is in the feature doc under "Before deploying";
it must return zero rows. It is NOT run from here: this migration must not
decide on its own that a stuck SENDING row may be rewritten, and no row is
deleted or mutated by it -- sent mail is evidence.

CONCURRENTLY is deliberately NOT used. `op.create_index(postgresql_concurrently=True)`
needs its own transaction and autocommit; the entrypoint runs migrations in
one, and `messages` on this deployment is small enough that a brief
ACCESS EXCLUSIVE lock is cheaper than the extra failure mode of an INVALID
index left behind by a failed concurrent build.

DOWNGRADE drops the index. That re-opens the race (it does not change any
row), so after a downgrade `CELERY_CONCURRENCY` must stay at 1.

Revision ID: 0124_first_touch_race
Revises: 0123_two_step_verification
"""

import sqlalchemy as sa

from alembic import op

revision = "0124_first_touch_race"
down_revision = "0123_two_step_verification"
branch_labels = None
depends_on = None

#: Kept byte-identical to `app.db.models.LIVE_FIRST_TOUCH_PREDICATE`, which is
#: what the model declares and what `first_touch_guard.INDEX_PREDICATE`
#: re-exports. The literals are the enum VALUES because `models._enum` is
#: VARCHAR-backed (native_enum=False), not a PostgreSQL enum type.
_INDEX = "uq_messages_live_first_touch"
_LIVE_FIRST_TOUCH = "step_no = 1 AND origin IS NULL AND status = 'sending'"


def upgrade() -> None:
    op.create_index(
        _INDEX, "messages", ["lead_id", "channel", "step_no"], unique=True,
        sqlite_where=sa.text(_LIVE_FIRST_TOUCH),
        postgresql_where=sa.text(_LIVE_FIRST_TOUCH),
    )


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="messages")
