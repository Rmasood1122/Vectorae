#!/usr/bin/env python3
"""Import one catalogued open-data lead source (dry run unless --apply).

The catalogue is app/services/lead_source_catalog.py; the spec is
docs/features/open-data-lead-sources.md. Every source is a Socrata endpoint
already pageable by app/services/business_dataset.iter_socrata, so this script
fetches and maps -- it has no fetcher of its own.

    # what is on offer, and what was measured about each
    python3 scripts/import_open_data_source.py --list

    # read a sample, report the mapping, the fill and the overlap. Writes NOTHING.
    python3 scripts/import_open_data_source.py --source wa_lni_contractors

    # the real import, against DATABASE_URL
    python3 scripts/import_open_data_source.py --source wa_lni_contractors --apply

A dry run is the default because --apply changes data (rule R-S7) and because
the measured numbers in the catalogue are from one day: the dry run is how the
operator sees what the endpoint returns TODAY before anything is written.

Exit codes
    0  the run did what was asked
    2  usage error, or no such source
    3  the dry run found nothing importable (no rows, or no mapped column
       present in the rows the endpoint returned)
    4  the import failed; the dataset row carries the reason
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: Rows a dry run reads. Enough to see the mapping and the fill of a source,
#: small enough to be one page against any of the catalogued endpoints.
SAMPLE_ROWS = 500
#: A --dedupe-against dataset bigger than this is refused rather than loaded:
#: the keys are held in memory and the worker this runs beside has 512 MiB
#: (MEMORY.md M-38).
DEDUPE_KEY_CAP = 200_000


def _print_catalogue(catalog) -> None:
    print(f"{'key':<30} {'rows':>9} {'name%':>6} {'phone%':>7} {'email%':>7}  licence")
    for source in catalog.SOURCES:
        def pc(field: str) -> str:
            value = source.fill_percent(field)
            return "-" if value is None else f"{value:g}"
        print(f"{source.key:<30} {source.measured_rows:>9,} {pc('business_name'):>6} "
              f"{pc('phone'):>7} {pc('email'):>7}  {source.licence[:44]}")
    print(f"\n{len(catalog.SOURCES)} sources. Counts measured against the live "
          f"endpoints on {catalog.SOURCES[0].measured_on}; re-check with a dry run.")


def _sample(catalog, source, limit: int) -> list[dict]:
    from app.services import business_dataset as bd

    url = bd.validate_source_url(source.query_url)
    rows: list[dict] = []
    for row in bd.iter_socrata(url, page_size=min(limit, bd.SOCRATA_PAGE_SIZE),
                               max_pages=1):
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


def _report_sample(catalog, source, rows: list[dict]) -> int:
    """Print what the endpoint really returned. Returns an exit code."""
    from app.services import business_dataset as bd

    print(f"source      {source.key}")
    print(f"endpoint    {source.query_url}")
    print(f"licence     {source.licence}"
          + ("  (SHARE-ALIKE: keep in its own dataset)" if source.share_alike else ""))
    if source.attribution:
        print(f"attribution {source.attribution}")
    print(f"dataset     {source.dataset_name}")
    if not rows:
        print("\nrefused: the endpoint returned no rows.", file=sys.stderr)
        return 3

    # Socrata leaves a null field OUT of the row object rather than sending it
    # as null, so a column's absence from a row says nothing about whether the
    # column exists. The sample is also the FIRST rows by :id, not a random
    # draw. So a column is only called gone when the catalogue measured it as
    # near-always filled and not one sampled row carries it.
    print(f"\nsample      {len(rows)} rows read (the first by :id, not a random sample)")
    print(f"{'field':<16}    {'column':<34} {'sample':>7} {'measured':>9}")
    gone: list[str] = []
    thin: list[str] = []
    for field, column in source.columns.items():
        filled = sum(1 for row in rows if str(row.get(column) or "").strip())
        observed = 100 * filled / len(rows)
        expected = source.fill_percent(field)
        if filled == 0 and expected is not None and expected >= 90:
            gone.append(column)
        elif expected is not None and observed < expected / 2:
            thin.append(f"{column} ({observed:.0f}% here, {expected:g}% measured)")
        print(f"  {field:<16}  <- {column:<34} {observed:>6.0f}% "
              f"{'-' if expected is None else format(expected, 'g') + '%':>9}")
    if gone:
        print("\nrefused: " + ", ".join(sorted(gone)) + " is filled on nearly every row "
              "of this source, by a count run on " + source.measured_on + ", and is "
              "empty on all " + str(len(rows)) + " rows sampled now. The portal has "
              "most likely renamed or dropped it; fix the catalogue entry rather than "
              "letting the field be guessed.", file=sys.stderr)
        return 3
    if thin:
        print("\nwarning: thinner than measured -- " + "; ".join(thin)
              + ". A sparse column can simply be empty near the start of the data.")

    mapping = dict(source.columns)
    normalised = [values for values in (bd.normalise(row, mapping) for row in rows)
                  if values is not None]
    print(f"\nnormalised  {len(normalised)} of {len(rows)} rows have a name to use")
    if not normalised:
        print("refused: no row in the sample had a business or contact name.",
              file=sys.stderr)
        return 3
    for column in ("phone", "email", "domain", "state", "industry"):
        got = sum(1 for values in normalised if values.get(column))
        print(f"  {column:<10} {got:>5} ({100 * got / len(normalised):.0f}%)")

    keys = [catalog.dedupe_key(v.get("business_name") or v.get("contact_name"),
                               v.get("state")) for v in normalised]
    real = [key for key in keys if key]
    print(f"\nwithin the sample: {len(real) - len(set(real))} of {len(real)} rows repeat "
          "another row's business")
    return 0


def _dedupe_against(db, catalog, name: str) -> set[str]:
    """Comparison keys for every record of an existing dataset, by its name."""
    from sqlalchemy import func, select

    from app.db.models import BusinessDataset, BusinessRecord

    dataset = db.execute(
        select(BusinessDataset).where(BusinessDataset.name == name)
    ).scalars().first()
    if dataset is None:
        raise SystemExit(f"no dataset named {name!r} (--dedupe-against)")
    total = db.execute(select(func.count(BusinessRecord.id))
                       .where(BusinessRecord.dataset_id == dataset.id)).scalar_one()
    if total > DEDUPE_KEY_CAP:
        raise SystemExit(
            f"{name!r} holds {total:,} records, over the {DEDUPE_KEY_CAP:,} this script "
            "will hold in memory. Compare with a SQL query instead of this flag.")
    rows = db.execute(select(BusinessRecord.business_name, BusinessRecord.contact_name,
                             BusinessRecord.state)
                      .where(BusinessRecord.dataset_id == dataset.id)).all()
    keys = {catalog.dedupe_key(business or contact, state)
            for business, contact, state in rows}
    keys.discard(None)
    print(f"compared against {name!r}: {len(keys):,} comparison keys from "
          f"{total:,} records")
    return keys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Import one catalogued open-data lead source.")
    parser.add_argument("--list", action="store_true",
                        help="print the catalogue and stop")
    parser.add_argument("--source", help="a catalogue key (see --list)")
    parser.add_argument("--apply", action="store_true",
                        help="really import; without it this is a dry run that "
                             "writes nothing")
    parser.add_argument("--sample", type=int, default=SAMPLE_ROWS,
                        help=f"rows a dry run reads (default {SAMPLE_ROWS})")
    parser.add_argument("--dedupe-against", metavar="DATASET_NAME",
                        help="report how many incoming businesses an existing dataset "
                             "already holds (dry run only; needs the database)")
    parser.add_argument("--max-pages", type=int, default=None,
                        help="stop an --apply import after this many pages")
    args = parser.parse_args(argv)

    from app.services import lead_source_catalog as catalog

    if args.list:
        _print_catalogue(catalog)
        return 0
    if not args.source:
        parser.error("give --source KEY, or --list")

    try:
        source = catalog.by_key(args.source)
    except catalog.UnknownSource as exc:
        print(str(exc).strip("\"'"), file=sys.stderr)
        return 2

    from app.services import business_dataset as bd

    if not args.apply:
        try:
            rows = _sample(catalog, source, max(1, args.sample))
        except bd.DatasetError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 3
        code = _report_sample(catalog, source, rows)
        if code == 0 and args.dedupe_against:
            from app.db.base import SessionLocal
            db = SessionLocal()
            try:
                known = _dedupe_against(db, catalog, args.dedupe_against)
            finally:
                db.close()
            overlap = 0
            for row in rows:
                values = bd.normalise(row, dict(source.columns))
                if values is None:
                    continue
                key = catalog.dedupe_key(
                    values.get("business_name") or values.get("contact_name"),
                    values.get("state"))
                if key and key in known:
                    overlap += 1
            print(f"overlap: {overlap} of the {len(rows)} sampled rows name a business "
                  f"that dataset already holds")
        print("\nDRY RUN: nothing was written. Re-run with --apply to import.")
        return code

    from app.db.base import SessionLocal
    from app.db.models import BusinessDataset

    url = bd.validate_source_url(source.query_url)
    provenance = catalog.provenance(source)
    db = SessionLocal()
    try:
        dataset = db.execute(
            BusinessDataset.__table__.select().where(
                BusinessDataset.name == source.dataset_name)
        ).first()
        if dataset is not None:
            row = db.get(BusinessDataset, dataset.id)
        else:
            row = BusinessDataset(name=source.dataset_name, source_url=url)
            db.add(row)
        # The explicit mapping, so no column is ever guessed for a catalogued
        # source, plus the provenance keys and the asserted title, which reach
        # raw_json as if they were source columns.
        mapping = catalog.import_mapping(source)
        row.column_mapping_json = mapping
        row.status = "importing"
        row.error = None
        db.commit()
        # The asserted title is per ROW, not per source: only a row that names
        # a contact gets one, so a business with nobody to address still holds
        # at FLAGGED (catalog.assumed_title_cell).
        rows = ({**page_row, **provenance,
                 **catalog.assumed_title_cell(source, page_row)}
                for page_row in bd.iter_socrata(url, max_pages=args.max_pages))
        bd.import_rows(db, row, rows, mapping)
        print(f"dataset {row.id}: {row.status}, {row.rows_imported} imported, "
              f"{row.rows_skipped} skipped of {row.rows_seen}")
        return 0 if row.status == "ready" else 4
    except bd.DatasetError as exc:
        print(f"import failed: {exc}", file=sys.stderr)
        return 4
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
