#!/usr/bin/env python3
"""Import a shared business dataset ONCE, from a file or an API URL.

For datasets too large to upload through the API (over 100 MB). Streams the
rows and commits every 1,000, against the database in DATABASE_URL.

    python3 scripts/import_business_dataset.py --name "TDLR All Licenses" \
        --url https://data.texas.gov/resource/7358-krk7.json

    python3 scripts/import_business_dataset.py --name "My list" --file businesses.csv \
        --mapping '{"industry": "license_type"}'

Spec: docs/features/business-dataset.md.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Import a shared business dataset once.")
    parser.add_argument("--name", required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--url", help="Socrata / JSON API endpoint (paged automatically)")
    source.add_argument("--file", help=".csv, .json, .jsonl or .ndjson file")
    parser.add_argument("--mapping", help="JSON object: field -> source column")
    args = parser.parse_args(argv)

    from app.db.base import SessionLocal
    from app.db.models import BusinessDataset
    from app.services import business_dataset as bd

    override = json.loads(args.mapping) if args.mapping else None
    db = SessionLocal()
    handle = None
    try:
        if args.url:
            url = bd.validate_source_url(args.url)
            dataset = BusinessDataset(name=args.name, source_url=url)
            rows = bd.iter_socrata(url)
        else:
            dataset = BusinessDataset(name=args.name,
                                      source_url=f"upload:{os.path.basename(args.file)}")
            if args.file.lower().endswith(".csv"):
                handle = open(args.file, encoding="utf-8-sig", newline="")
                rows = bd.iter_csv(handle)
            else:
                with open(args.file, "rb") as fh:
                    rows = bd.iter_json(fh.read())
        db.add(dataset)
        db.commit()
        bd.import_rows(db, dataset, rows, override)
        print(f"dataset {dataset.id}: {dataset.status}, {dataset.rows_imported} imported, "
              f"{dataset.rows_skipped} skipped of {dataset.rows_seen}")
        return 0
    except bd.DatasetError as exc:
        print(f"import failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if handle is not None:
            handle.close()
        db.close()


if __name__ == "__main__":
    sys.exit(main())
