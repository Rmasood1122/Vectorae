"""Tests for scripts/program/cost_ledger.py.

Offline and deterministic (R-G6): no network, no model, no sleeps, no order
dependency. The clock is pinned through ``cost_ledger.today`` rather than read
from the wall clock, because a relative figure measured against a real clock
passes on the day it is written and fails later with no code change (M-69).
"""
from __future__ import annotations

import csv
import importlib.util
from datetime import date
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "cost_ledger",
    Path(__file__).resolve().parents[1] / "scripts" / "program" / "cost_ledger.py",
)
cost_ledger = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(cost_ledger)

PINNED_TODAY = date(2026, 12, 13)


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch):
    """Every test runs on 2026-12-13, whatever day it is really (M-69)."""
    monkeypatch.setattr(cost_ledger, "today", lambda: PINNED_TODAY)


@pytest.fixture
def ledger(tmp_path) -> Path:
    return tmp_path / "COST-LEDGER.csv"


def run(args: list[str]) -> int:
    return cost_ledger.main(args)


def add(ledger: Path, step: str, kind: str, what: str, units: str, unit_cost: str,
        source: str, when: str | None = None) -> int:
    argv = ["--ledger", str(ledger), "add", "--step-id", step, "--kind", kind,
            "--what", what, "--units", units, "--unit-cost", unit_cost,
            "--source", source]
    if when:
        argv += ["--date", when]
    return run(argv)


# ---------------------------------------------------------------- the maths


class TestTheMaths:
    def test_cost_is_units_times_unit_cost(self, ledger):
        assert add(ledger, "P1", "ci", "verify run", "25.9", "0.006", "measured") == 0
        rows = list(csv.DictReader(ledger.read_text().splitlines()))
        assert len(rows) == 1
        assert float(rows[0]["cost_usd"]) == pytest.approx(0.1554)

    def test_the_header_is_written_once_and_rows_append(self, ledger):
        add(ledger, "P1", "ci", "first", "10", "0.006", "measured")
        add(ledger, "P1", "agent", "second", "20", "0.01", "measured")
        lines = [l for l in ledger.read_text().splitlines() if l.strip()]
        assert lines[0].startswith("date,step_id,kind")
        assert len(lines) == 3
        assert sum(1 for l in lines if l.startswith("date,")) == 1

    def test_totals_by_kind_and_by_step(self, ledger, capsys):
        add(ledger, "P1", "ci", "ci work", "100", "0.006", "measured")      # 0.60
        add(ledger, "P1", "agent", "agent work", "50", "0.01", "measured")  # 0.50
        add(ledger, "P2", "ci", "more ci", "200", "0.006", "measured")      # 1.20
        assert run(["--ledger", str(ledger), "report"]) == 0
        out = capsys.readouterr().out
        assert "ci             2        1.80" in out
        assert "agent          1        0.50" in out
        assert "TOTAL          3        2.30" in out
        # P2 at 1.20 outranks P1 at 1.10, so P2 is listed first and is "most
        # expensive". Scoped to the BY STEP block: capsys also holds the three
        # `add` echo lines, in which P1 naturally comes first.
        by_step = out.split("BY STEP")[1].split("BURN RATE")[0]
        assert by_step.index("P2") < by_step.index("P1")
        assert "step: P2" in out

    def test_the_product_wins_over_a_stored_figure_that_disagrees(self, ledger, capsys):
        ledger.write_text(
            "date,step_id,kind,what,units,unit_cost_usd,cost_usd,source,notes\n"
            "2026-12-01,P1,ci,typo,100,0.006,99.0000,measured,\n"
        )
        assert run(["--ledger", str(ledger), "report"]) == 0
        out = capsys.readouterr().out
        assert "TOTAL          1        0.60" in out, "the arithmetic, not the typo"
        assert "DATA ERRORS" in out
        assert "stored $99.0000, arithmetic $0.6000" in out

    def test_burn_rate_uses_the_pinned_clock_not_the_wall_clock(self, ledger, capsys):
        # One row dated 30 days before the pinned today. The span must be 31
        # days whatever day this test is actually run.
        add(ledger, "P1", "ci", "work", "1000", "0.006", "measured", when="2026-11-13")
        run(["--ledger", str(ledger), "report"])
        out = capsys.readouterr().out
        assert "31 day(s) covered" in out
        assert "$0.19/day" in out

    def test_a_span_too_short_to_extrapolate_prints_no_rate(self, ledger, capsys):
        add(ledger, "P1", "ci", "work", "1000", "0.006", "measured", when="2026-12-13")
        run(["--ledger", str(ledger), "report"])
        out = capsys.readouterr().out
        assert "too short to extrapolate" in out
        assert "/day" not in out.split("MOST EXPENSIVE")[0].split("BURN RATE")[1]


# ------------------------------------------------- estimated vs measured


class TestEstimatedVersusMeasured:
    def test_the_split_is_reported_and_the_total_is_not_called_measured(
        self, ledger, capsys
    ):
        add(ledger, "P1", "ci", "real run", "100", "0.006", "measured")   # 0.60
        add(ledger, "P2", "agent", "a guess", "100", "0.02", "estimated")  # 2.00
        run(["--ledger", str(ledger), "report"])
        out = capsys.readouterr().out
        assert "measured      1 rows  $     0.60" in out
        assert "estimated     1 rows  $     2.00" in out
        assert "is NOT a measured total" in out
        assert "The measured floor is $0.60" in out

    def test_an_estimate_priced_at_zero_is_still_flagged(self, ledger, capsys):
        """A $0.00 estimate must not let the report claim everything is measured."""
        add(ledger, "P1", "ci", "real run", "100", "0.006", "measured")
        add(ledger, "P2", "agent", "placeholder", "1", "0", "estimated")
        run(["--ledger", str(ledger), "report"])
        out = capsys.readouterr().out
        assert "is NOT a measured total" in out
        assert "Every row is measured." not in out

    def test_advise_tags_a_step_made_only_of_zero_cost_estimates(self, ledger, capsys):
        """A $0.00 estimate must not make its step read 'measured' in advise."""
        add(ledger, "P1", "agent", "placeholder", "1", "0", "estimated")
        add(ledger, "P2", "ci", "real", "100", "0.006", "measured")
        run(["--ledger", str(ledger), "advise", "P3"])
        out = capsys.readouterr().out
        assert "P1            $     0.00   (estimated)" in out
        assert "P2            $     0.60   (measured)" in out

    def test_advise_tags_a_mixed_step(self, ledger, capsys):
        add(ledger, "P1", "ci", "real", "100", "0.006", "measured")
        add(ledger, "P1", "agent", "a guess", "100", "0.01", "estimated")
        run(["--ledger", str(ledger), "advise", "P9"])
        assert "P1            $     1.60   ($0.60 measured, 1 row(s) estimated)" \
            in capsys.readouterr().out

    def test_an_all_measured_ledger_says_so(self, ledger, capsys):
        add(ledger, "P1", "ci", "real run", "100", "0.006", "measured")
        run(["--ledger", str(ledger), "report"])
        assert "Every row is measured." in capsys.readouterr().out

    def test_advise_warns_when_the_history_it_plans_from_is_estimated(
        self, ledger, capsys
    ):
        add(ledger, "P1", "ci", "a guess", "100", "0.02", "estimated")
        run(["--ledger", str(ledger), "advise", "P2"])
        out = capsys.readouterr().out
        # Changed requirement: the caution counts ROWS as well as dollars, so a
        # step made only of $0.00 estimates still reads "estimated" rather than
        # "measured" (the same zero-cost-estimate defect as the report's split).
        assert "1 of the 1 rows above are ESTIMATED ($2.00)" in out
        assert "a guess of the same quality" in out
        assert "P1            $     2.00   (estimated)" in out


# ------------------------------------------------------------------ advise


class TestAdvise:
    def test_it_prints_what_comparable_earlier_steps_cost(self, ledger, capsys):
        add(ledger, "P1", "ci", "cheap route", "50", "0.006", "measured")   # 0.30
        add(ledger, "P2", "ci", "dear route", "500", "0.006", "measured")   # 3.00
        assert run(["--ledger", str(ledger), "advise", "P3"]) == 0
        out = capsys.readouterr().out
        assert "WHAT 2 COMPARABLE EARLIER STEP(S) ACTUALLY COST" in out
        assert "P1            $     0.30" in out
        assert "P2            $     3.00" in out
        assert "mean          $     1.65" in out
        assert "plan on about $1.65" in out
        assert "$0.30 was achieved on P1" in out
        assert "$3.00 went wrong on P2" in out

    def test_it_shows_the_step_its_own_rows_when_it_has_some(self, ledger, capsys):
        add(ledger, "P1", "ci", "earlier", "50", "0.006", "measured")
        add(ledger, "P3", "ci", "already spent here", "10", "0.006", "measured")
        run(["--ledger", str(ledger), "advise", "P3"])
        out = capsys.readouterr().out
        assert "This step already has 1 row(s) costing $0.06" in out
        assert "already spent here" in out

    def test_with_no_history_it_says_so_instead_of_inventing_a_number(
        self, ledger, capsys
    ):
        add(ledger, "P3", "ci", "only this step", "10", "0.006", "measured")
        assert run(["--ledger", str(ledger), "advise", "P3"]) == 0
        out = capsys.readouterr().out
        assert "No comparable earlier step is on record" in out
        assert "every figure for this step is an ESTIMATE" in out
        assert "plan on about" not in out

    def test_the_cheapest_route_names_the_dominant_cost_kind(self, ledger, capsys):
        add(ledger, "P1", "agent", "subagent fleet", "1000", "0.01", "measured")
        add(ledger, "P2", "ci", "a little ci", "10", "0.006", "measured")
        run(["--ledger", str(ledger), "advise", "P3"])
        out = capsys.readouterr().out
        assert "Agents dominate earlier steps" in out
        assert "Re-address a finished agent" in out
        assert "CI dominates" not in out


# -------------------------------------------------------- refusing bad input


class TestBadInputIsRefused:
    @pytest.mark.parametrize(
        "kind,source,units,unit_cost,fragment",
        [
            ("rocket", "measured", "1", "1", "--kind must be one of"),
            ("ci", "vibes", "1", "1", "--source must be"),
            ("ci", "measured", "-1", "1", "--units must not be negative"),
            ("ci", "measured", "1", "-1", "--unit-cost must not be negative"),
        ],
    )
    def test_add_refuses(self, ledger, capsys, kind, source, units, unit_cost, fragment):
        assert add(ledger, "P1", kind, "what", units, unit_cost, source) == 2
        assert fragment in capsys.readouterr().err
        assert not ledger.exists(), "a refused row must not create the ledger"

    def test_add_refuses_an_empty_description(self, ledger, capsys):
        assert add(ledger, "P1", "ci", "   ", "1", "1", "measured") == 2
        assert "--what must not be empty" in capsys.readouterr().err

    def test_add_refuses_a_malformed_date(self, ledger, capsys):
        assert add(ledger, "P1", "ci", "what", "1", "1", "measured",
                   when="13-12-2026") == 2
        assert "--date must be YYYY-MM-DD" in capsys.readouterr().err

    def test_report_refuses_an_unknown_kind_in_the_file(self, ledger, capsys):
        ledger.write_text(
            "date,step_id,kind,what,units,unit_cost_usd,cost_usd,source,notes\n"
            "2026-12-01,P1,rocket,x,1,1,1,measured,\n"
        )
        assert run(["--ledger", str(ledger), "report"]) == 2
        assert "line 2: kind is 'rocket'" in capsys.readouterr().err

    def test_report_refuses_a_row_that_does_not_say_measured_or_estimated(
        self, ledger, capsys
    ):
        ledger.write_text(
            "date,step_id,kind,what,units,unit_cost_usd,cost_usd,source,notes\n"
            "2026-12-01,P1,ci,x,1,1,1,,\n"
        )
        assert run(["--ledger", str(ledger), "report"]) == 2
        err = capsys.readouterr().err
        assert "source is ''" in err
        assert "cannot be reported" in err

    def test_report_refuses_a_non_numeric_unit_count(self, ledger, capsys):
        ledger.write_text(
            "date,step_id,kind,what,units,unit_cost_usd,cost_usd,source,notes\n"
            "2026-12-01,P1,ci,x,lots,1,1,measured,\n"
        )
        assert run(["--ledger", str(ledger), "report"]) == 2
        assert "units is not a number: 'lots'" in capsys.readouterr().err

    def test_report_refuses_a_file_missing_a_column(self, ledger, capsys):
        ledger.write_text("date,step_id,kind,what\n2026-12-01,P1,ci,x\n")
        assert run(["--ledger", str(ledger), "report"]) == 2
        assert "missing column(s): units, unit_cost_usd, cost_usd, source, notes" \
            in capsys.readouterr().err

    def test_blank_lines_are_ignored_not_refused(self, ledger, capsys):
        ledger.write_text(
            "date,step_id,kind,what,units,unit_cost_usd,cost_usd,source,notes\n"
            "2026-12-01,P1,ci,x,100,0.006,0.6,measured,\n"
            "\n"
            ",,,,,,,,\n"
        )
        assert run(["--ledger", str(ledger), "report"]) == 0
        assert "TOTAL          1        0.60" in capsys.readouterr().out


# ----------------------------------------------------------- missing ledger


class TestAMissingLedger:
    def test_report_gives_one_clean_line_not_a_traceback(self, ledger, capsys):
        assert not ledger.exists()
        assert run(["--ledger", str(ledger), "report"]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("cost_ledger: No ledger at ")
        assert "cost_ledger.py add" in captured.err, "it must say how to start one"
        assert "Traceback" not in captured.err
        assert len(captured.err.strip().splitlines()) == 1

    def test_advise_gives_the_same_clean_line(self, ledger, capsys):
        assert run(["--ledger", str(ledger), "advise", "P1"]) == 2
        err = capsys.readouterr().err
        assert err.startswith("cost_ledger: No ledger at ")
        assert "Traceback" not in err

    def test_add_creates_it(self, ledger):
        assert not ledger.exists()
        assert add(ledger, "P1", "ci", "first ever", "1", "0.006", "measured") == 0
        assert ledger.exists()

    def test_add_creates_missing_parent_directories(self, tmp_path):
        nested = tmp_path / "docs" / "program" / "run-pipeline-v2" / "COST-LEDGER.csv"
        assert add(nested, "P1", "ci", "first ever", "1", "0.006", "measured") == 0
        assert nested.exists()

    def test_a_header_only_ledger_reports_nothing_rather_than_dividing_by_zero(
        self, ledger, capsys
    ):
        ledger.write_text(
            "date,step_id,kind,what,units,unit_cost_usd,cost_usd,source,notes\n"
        )
        assert run(["--ledger", str(ledger), "report"]) == 0
        assert "Nothing to report" in capsys.readouterr().out

    def test_a_truly_empty_file_is_refused_by_name(self, ledger, capsys):
        ledger.write_text("")
        assert run(["--ledger", str(ledger), "report"]) == 2
        assert "has not even a header row" in capsys.readouterr().err


class TestTheRealLedgerParses:
    def test_the_committed_ledger_is_valid(self):
        """The file this programme actually records into must load."""
        real = Path(__file__).resolve().parents[1] / "docs" / "program" / \
            "run-pipeline-v2" / "COST-LEDGER.csv"
        rows = cost_ledger.load(real)
        assert rows, "the committed ledger has no rows"
        assert all(r["source"] in cost_ledger.SOURCES for r in rows)
        assert not [r for r in rows if r["_arithmetic_disagrees"]], \
            "a committed row's cost_usd disagrees with units x unit_cost_usd"
