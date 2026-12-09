"""A daily Run Pipeline at a time the strategy's owner chooses.

WHY (docs/features/auto-run-schedule.md).
Everything the pipeline does already runs server-side without anyone's
device: `auto-lead-discovery` sources at 03:15 UTC, the standing-enrolment
sweep enrols hourly, and `dispatch-due-messages` sends every burst. What did
not exist was the WHOLE pipeline on a clock the owner picks -- the thing the
"Run pipeline now" button calls (`app/services/pipeline_run.py` run) was on no
schedule at all, so a daily run meant a person pressing it.

Three columns, all NULLABLE, and NULL means OFF. An existing strategy gains
nothing and behaves exactly as it does today; no deployment-wide default
turns this on for anybody (contrast GAP-RT-09, where daily sourcing is
default-on with no flag).

WHY THE ZONE IS STORED HERE AND NOT READ FROM THE ACCOUNT
A fixed UTC hour is wrong for half the year: "9am EST" is UTC-5 in winter and
UTC-4 (EDT) in summer, so a crontab pinned to 14:00 UTC drifts an hour every
spring. The run therefore resolves an IANA zone each time. It is stored on
the STRATEGY rather than taken from the account because there is no reliable
account timezone on master -- `users.timezone` exists only on the unmerged
branch, and `daily_send_approval.account_timezone` falls back to UTC via a
calendar-availability row (GAP-OUT-12). A schedule's zone is a property of
the schedule, so storing it here is also the more honest model, and it leaves
GAP-OUT-12 untouched either way.

WHY A LAST-FIRED DATE AND NOT A TIMESTAMP
`auto_run_last_fired_on` holds the LOCAL date the run last fired, and the
worker claims it with one conditional UPDATE before doing any work. That is
what makes a double fire impossible: Render's zero-downtime deploy runs the
old and new API containers side by side and beat lives in the API container
(M-37), so for the length of a deploy TWO beats fire every schedule entry.
For an hourly idempotent sweep that is tolerable; for a once-a-day run that
pays a lead provider it is not. A local DATE is the right grain because the
question being asked is "has today's run already happened?", and a timestamp
would need the zone applied again to answer it.

A session-level advisory lock is deliberately not used: `pipeline_run.run`
commits part-way through (M-99), and production's DATABASE_URL is Neon's
pooled endpoint, so a lock taken on one backend can be released on another.
The conditional UPDATE needs neither.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0125_strategy_auto_run_schedule"
down_revision = "0124_first_touch_race"
branch_labels = None
depends_on = None

_TABLE = "strategies"
_COLUMNS = (
    # The local wall-clock time of day the run should fire, e.g. 09:00.
    # NULL = no schedule, which is every strategy that exists today.
    ("auto_run_local_time", sa.Time()),
    # An IANA zone name ("America/New_York"), never an offset and never an
    # abbreviation: "EST" cannot express the summer half of the year.
    ("auto_run_timezone", sa.String(length=64)),
    # The LOCAL date of the last fire, claimed conditionally before any work.
    ("auto_run_last_fired_on", sa.Date()),
)


def upgrade() -> None:
    for name, type_ in _COLUMNS:
        op.add_column(_TABLE, sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    for name, _type in reversed(_COLUMNS):
        op.drop_column(_TABLE, name)
