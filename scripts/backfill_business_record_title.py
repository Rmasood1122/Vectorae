"""One-off backfill: fill business_records.title on rows imported before the
column existed (migration 0115_business_record_title).

WHY
    #282 made a non-empty Lead.title a precondition of an automatic VERIFIED,
    and VERIFIED is the send gate (sequence_engine.ENROLLABLE_STATUSES is
    exactly {VERIFIED}). Until migration 0115 the dataset path had nowhere to
    keep a title, so dataset leads held at FLAGGED and could not be mailed.
    New imports now carry the title; this recovers it for rows already stored.

RULES
    title <- the title column of the record's own stored source row
             (business_dataset.title_from_raw: same aliases, same cleaning as
             a live import, so a backfilled value equals a re-imported one)
    Rows that already have a title are never touched. A title is never
    guessed: a row whose source gave none keeps None, and its leads keep
    holding at FLAGGED, which is the #282 rule working as intended.

EFFECT
    Rows written here change what FUTURE leads carry. It does NOT touch the
    `leads` table: leads already created keep title=None and stay FLAGGED.
    Re-verifying those is a separate decision -- the flagged -> verified move
    is deliberately manual (app/services/lead_status.py ALLOWED_TRANSITIONS).
    Nothing is sent, enrolled or verified by this script.

USAGE
    python -m scripts.backfill_business_record_title              # dry run: count only
    python -m scripts.backfill_business_record_title --batch-size 1000
    python -m scripts.backfill_business_record_title --apply      # writes; back up first
"""
from __future__ import annotations

import argparse
import sys

WARNING = """\
WARNING: --apply writes to business_records on PRODUCTION data. Run the dry
run first, take a database backup, and run --apply only on a founder decision
(R-S7). It fills an empty title only, from the row's own source payload.
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true",
                        help="write the changes (default: dry run, nothing written)")
    parser.add_argument("--batch-size", type=int, default=500,
                        help="records per batch / commit (default 500)")
    args = parser.parse_args(argv)
    if args.batch_size < 1:
        parser.error("--batch-size must be at least 1")

    from app.db.base import SessionLocal
    from app.services import business_dataset

    print(WARNING)
    print("MODE:", "APPLY (writing)" if args.apply else "DRY RUN (nothing is written)")
    session = SessionLocal()
    try:
        changed = business_dataset.backfill_titles(
            session, dry_run=not args.apply, batch_size=args.batch_size,
            progress=lambda line: print(line, flush=True))
    finally:
        session.close()
    verb = "updated" if args.apply else "would update"
    print(f"business_records {verb}: {changed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
