"""A beat-entry citation in the gap register must point at that entry.

`scripts/agent/check_doc_citations.py` does not read
`evals/vectorae/gap_register.csv`, and its line check passes for any
non-blank line, so GAP-RT-03's `celery_app.py:511-514
('scan-displacement-signals'` went on resolving after the entry moved to
another line (M-77). The row now cites the file and the entry's name, with no
line number; this test fails if a line number comes back that does not hold
the name.
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTER = ROOT / "evals" / "vectorae" / "gap_register.csv"
BEAT = ROOT / "app" / "workers" / "celery_app.py"
NUMBERED = re.compile(r"celery_app\.py:(\d+)(?:-(\d+))? \('([a-z0-9-]+)'")
NAMED = re.compile(r"celery_app\.py \('([a-z0-9-]+)'")


def _cells():
    with REGISTER.open(newline="", encoding="utf-8") as f:
        for row in csv.reader(f):
            yield from row


def test_a_numbered_beat_citation_holds_the_entry_it_names():
    lines = BEAT.read_text(encoding="utf-8").splitlines()
    wrong = []
    for cell in _cells():
        for first, last, name in NUMBERED.findall(cell):
            span = lines[int(first) - 1:int(last or first)]
            if not any(f'"{name}"' in line for line in span):
                wrong.append(f"celery_app.py:{first}-{last} does not hold {name!r}")
    assert wrong == []


def test_a_named_beat_citation_names_an_entry_that_exists():
    source = BEAT.read_text(encoding="utf-8")
    names = [name for cell in _cells() for name in NAMED.findall(cell)]
    assert "scan-displacement-signals" in names, "GAP-RT-03 cites the entry by name"
    assert [name for name in names if f'"{name}"' not in source] == []
