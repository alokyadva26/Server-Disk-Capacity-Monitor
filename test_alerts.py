"""Comprehensive unit and integration test suite for alerts.py."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

from alerts import (
    Snapshot,
    evaluate_all,
    evaluate_daily_growth_gb,
    evaluate_days_to_full,
    evaluate_inode_divergence,
    evaluate_utilization_pct,
    format_num,
    load_rules,
    load_snapshots,
    prepare_host_series,
)


class TestEndToEndScenarios(unittest.TestCase):
    """End-to-end pipeline and sorting tests."""

    def test_end_to_end_four_alert_scenario_shuffled_csv(self) -> None:
        """Reconstruct 4-alert scenario with shuffled CSV rows and unordered rules."""
        rows = [
            # web-01: hits 85% on 2026-09-03, drops to 83% on 09-07, then 70% with 92% inode on 09-08
            "2026-09-01,web-01,70,100,20",
            "2026-09-02,web-01,80,100,30",
            "2026-09-03,web-01,85,100,40",
            "2026-09-04,web-01,86,100,50",
            "2026-09-05,web-01,84,100,60",
            "2026-09-06,web-01,83,100,75",
            "2026-09-07,web-01,83,100,90",
            "2026-09-08,web-01,70,100,92",
            # db-01: 3-day growth streak (>=5 GB/d) completes 2026-09-05; days_to_full (3d lookback <=7d) fires 2026-09-06
            "2026-09-01,db-01,120,200,10",
            "2026-09-02,db-01,122,200,10",
            "2026-09-03,db-01,128,200,10",
            "2026-09-04,db-01,134,200,10",
            "2026-09-05,db-01,140,200,10",
            "2026-09-06,db-01,158,200,10",
            "2026-09-07,db-01,166,200,10",
            "2026-09-08,db-01,170,200,10",
        ]
        shuffled_rows = [
            rows[15], rows[2], rows[10], rows[5],
            rows[0], rows[13], rows[7], rows[9],
            rows[1], rows[14], rows[4], rows[11],
            rows[6], rows[12], rows[3], rows[8],
        ]
        csv_content = "date,host,used_gb,total_gb,inode_pct\n" + "\n".join(shuffled_rows) + "\n"

        rules = [
            {"id": 10, "host": "web-01", "type": "inode_divergence", "min_gap_pct": 20},
            {"id": 3, "host": "db-01", "type": "days_to_full", "lookback_days": 3, "max_days_left": 7},
            {"id": 2, "host": "db-01", "type": "daily_growth_gb", "min_delta_gb": 5, "streak_days": 3},
            {"id": 1, "host": "web-01", "type": "utilization_pct", "threshold_pct": 85, "hysteresis_pct": 3},
        ]

        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".csv", delete=False) as f_csv:
            f_csv.write(csv_content)
            csv_path = f_csv.name

        try:
            snapshots_by_host = load_snapshots(csv_path)
            alerts = evaluate_all(snapshots_by_host, rules)
            self.assertEqual(
                alerts,
                [
                    "2026-09-03 | 1 | web-01 | utilization_pct >= 85%",
                    "2026-09-05 | 2 | db-01 | daily_growth_gb >= 5GB (3d)",
                    "2026-09-06 | 3 | db-01 | days_to_full <= 7d (3d)",
                    "2026-09-08 | 10 | web-01 | inode_divergence >= 20%",
                ],
            )
        finally:
            os.remove(csv_path)

    def test_evaluate_all_orders_by_date_then_natural_rule_id(self) -> None:
        """Alerts on the same date sort numeric rule IDs numerically before string IDs."""
        snapshots_by_host = {
            "web-01": [
                Snapshot("2026-09-01", "web-01", 50.0, 100.0, 50.0),
                Snapshot("2026-09-02", "web-01", 90.0, 100.0, 95.0),
            ]
        }
        rules = [
            {"id": "beta", "host": "web-01", "type": "utilization_pct", "threshold_pct": 85, "hysteresis_pct": 5},
            {"id": "10", "host": "web-01", "type": "daily_growth_gb", "min_delta_gb": 10, "streak_days": 1},
            {"id": "2", "host": "web-01", "type": "inode_divergence", "min_gap_pct": 4},
            {"id": "alpha", "host": "web-01", "type": "days_to_full", "lookback_days": 1, "max_days_left": 1},
        ]
        alerts = evaluate_all(snapshots_by_host, rules)
        self.assertEqual(
            [line.split(" | ")[1] for line in alerts],
            ["2", "10", "alpha", "beta"],
        )


class TestUtilizationPctEvaluator(unittest.TestCase):
    """Hysteresis boundary and re-arming tests for evaluate_utilization_pct."""

    def test_hysteresis_boundary_and_rearming(self) -> None:
        rule = {
            "id": 1,
            "host": "web-01",
            "type": "utilization_pct",
            "threshold_pct": 85.0,
            "hysteresis_pct": 3.0,
        }
        series = [
            Snapshot("2026-09-01", "web-01", 84.9, 100.0, 10.0),  # below threshold
            Snapshot("2026-09-02", "web-01", 85.0, 100.0, 10.0),  # exact threshold -> FIRE
            Snapshot("2026-09-03", "web-01", 90.0, 100.0, 10.0),  # stays >= threshold -> no re-fire
            Snapshot("2026-09-04", "web-01", 82.0, 100.0, 10.0),  # exact reset boundary (82.0 is NOT < 82.0) -> stays active
            Snapshot("2026-09-05", "web-01", 86.0, 100.0, 10.0),  # still active -> no re-fire
            Snapshot("2026-09-06", "web-01", 81.9, 100.0, 10.0),  # strictly below 82.0 -> re-arms
            Snapshot("2026-09-07", "web-01", 85.0, 100.0, 10.0),  # crosses >= 85.0 again -> FIRE
        ]
        self.assertEqual(
            evaluate_utilization_pct(rule, series),
            [
                ("2026-09-02", "1", "web-01", "utilization_pct >= 85%"),
                ("2026-09-07", "1", "web-01", "utilization_pct >= 85%"),
            ],
        )


class TestDailyGrowthGbEvaluator(unittest.TestCase):
    """Streak counting, reset, and date-gap tests for evaluate_daily_growth_gb."""

    def test_exact_streak_day_no_refire_and_low_growth_reset(self) -> None:
        rule = {
            "id": 2,
            "host": "db-01",
            "type": "daily_growth_gb",
            "min_delta_gb": 10.0,
            "streak_days": 2,
        }
        series = [
            Snapshot("2026-09-01", "db-01", 100.0, 500.0, 10.0),
            Snapshot("2026-09-02", "db-01", 110.0, 500.0, 10.0),  # +10 (streak 1)
            Snapshot("2026-09-03", "db-01", 125.0, 500.0, 10.0),  # +15 (streak 2 -> FIRE)
            Snapshot("2026-09-04", "db-01", 140.0, 500.0, 10.0),  # +15 (streak 3 -> no re-fire)
            Snapshot("2026-09-05", "db-01", 145.0, 500.0, 10.0),  # +5 < 10 -> reset streak=0
            Snapshot("2026-09-06", "db-01", 155.0, 500.0, 10.0),  # +10 (streak 1)
            Snapshot("2026-09-07", "db-01", 165.0, 500.0, 10.0),  # +10 (streak 2 -> FIRE)
        ]
        self.assertEqual(
            evaluate_daily_growth_gb(rule, series),
            [
                ("2026-09-03", "2", "db-01", "daily_growth_gb >= 10GB (2d)"),
                ("2026-09-07", "2", "db-01", "daily_growth_gb >= 10GB (2d)"),
            ],
        )

    def test_missing_calendar_date_gap_breaks_streak(self) -> None:
        rule = {
            "id": 2,
            "host": "db-01",
            "type": "daily_growth_gb",
            "min_delta_gb": 5.0,
            "streak_days": 2,
        }
        series = [
            Snapshot("2026-09-01", "db-01", 100.0, 500.0, 10.0),
            # Missing 2026-09-02 -> gap resets streak even with large delta
            Snapshot("2026-09-03", "db-01", 150.0, 500.0, 10.0),
            Snapshot("2026-09-04", "db-01", 160.0, 500.0, 10.0),  # streak 1
            Snapshot("2026-09-05", "db-01", 170.0, 500.0, 10.0),  # streak 2 -> FIRE
        ]
        self.assertEqual(
            evaluate_daily_growth_gb(rule, series),
            [("2026-09-05", "2", "db-01", "daily_growth_gb >= 5GB (2d)")],
        )


class TestDaysToFullEvaluator(unittest.TestCase):
    """Projection, zero/negative growth, re-arming, and short-series tests."""

    def test_zero_and_negative_growth_do_not_fire_or_crash(self) -> None:
        rule = {
            "id": 3,
            "host": "app-01",
            "type": "days_to_full",
            "lookback_days": 2,
            "max_days_left": 5.0,
        }
        series = [
            Snapshot("2026-09-01", "app-01", 95.0, 100.0, 10.0),
            Snapshot("2026-09-02", "app-01", 95.0, 100.0, 10.0),
            Snapshot("2026-09-03", "app-01", 95.0, 100.0, 10.0),  # 0 growth
            Snapshot("2026-09-04", "app-01", 80.0, 100.0, 10.0),  # negative growth (cleanup)
        ]
        self.assertEqual(evaluate_days_to_full(rule, series), [])

    def test_edge_trigger_danger_zone_and_recovery_rearming(self) -> None:
        rule = {
            "id": 3,
            "host": "app-01",
            "type": "days_to_full",
            "lookback_days": 2,
            "max_days_left": 5.0,
        }
        series = [
            Snapshot("2026-09-01", "app-01", 50.0, 100.0, 10.0),
            Snapshot("2026-09-02", "app-01", 55.0, 100.0, 10.0),
            Snapshot("2026-09-03", "app-01", 60.0, 100.0, 10.0),  # avg 5/d, rem 40 -> 8d (>5)
            Snapshot("2026-09-04", "app-01", 75.0, 100.0, 10.0),  # avg 10/d, rem 25 -> 2.5d (<=5 -> FIRE)
            Snapshot("2026-09-05", "app-01", 85.0, 100.0, 10.0),  # avg 12.5/d, rem 15 -> 1.2d (stays active -> no)
            Snapshot("2026-09-06", "app-01", 76.0, 100.0, 10.0),  # avg 0.5/d, rem 24 -> 48d (>5 -> reset)
            Snapshot("2026-09-07", "app-01", 95.0, 100.0, 10.0),  # avg 5/d, rem 5 -> 1d (<=5 -> FIRE again)
        ]
        self.assertEqual(
            evaluate_days_to_full(rule, series),
            [
                ("2026-09-04", "3", "app-01", "days_to_full <= 5d (2d)"),
                ("2026-09-07", "3", "app-01", "days_to_full <= 5d (2d)"),
            ],
        )

    def test_insufficient_history_returns_empty(self) -> None:
        rule = {
            "id": 3,
            "host": "app-01",
            "type": "days_to_full",
            "lookback_days": 3,
            "max_days_left": 5,
        }
        short_series = [
            Snapshot("2026-09-01", "app-01", 70.0, 100.0, 10.0),
            Snapshot("2026-09-02", "app-01", 80.0, 100.0, 10.0),
            Snapshot("2026-09-03", "app-01", 95.0, 100.0, 10.0),
        ]
        self.assertEqual(evaluate_days_to_full(rule, []), [])
        self.assertEqual(evaluate_days_to_full(rule, short_series), [])


class TestInodeDivergenceEvaluator(unittest.TestCase):
    """First-day suppression and crossing-transition tests for evaluate_inode_divergence."""

    def test_does_not_fire_on_first_day_and_fires_only_on_crossing(self) -> None:
        rule = {
            "id": 4,
            "host": "mail-01",
            "type": "inode_divergence",
            "min_gap_pct": 20.0,
        }
        series = [
            Snapshot("2026-09-01", "mail-01", 10.0, 100.0, 50.0),  # gap 40% on day 1 -> must NOT fire
            Snapshot("2026-09-02", "mail-01", 15.0, 100.0, 45.0),  # gap 30% (prev >= 20 -> no)
            Snapshot("2026-09-03", "mail-01", 30.0, 100.0, 49.9),  # gap 19.9% (< 20)
            Snapshot("2026-09-04", "mail-01", 30.0, 100.0, 50.0),  # gap 20.0% (prev < 20 -> FIRE)
            Snapshot("2026-09-05", "mail-01", 30.0, 100.0, 65.0),  # gap 35.0% (stays >= 20 -> no)
        ]
        self.assertEqual(
            evaluate_inode_divergence(rule, series),
            [("2026-09-04", "4", "mail-01", "inode_divergence >= 20%")],
        )

    def test_date_gap_blocks_crossing_fire(self) -> None:
        rule = {"id": 4, "host": "mail-01", "type": "inode_divergence", "min_gap_pct": 20.0}
        series = [
            Snapshot("2026-09-01", "mail-01", 30.0, 100.0, 40.0),  # gap 10%
            Snapshot("2026-09-03", "mail-01", 20.0, 100.0, 55.0),  # gap 35%, but non-consecutive
        ]
        self.assertEqual(evaluate_inode_divergence(rule, series), [])


class TestRealWorldMessyDataAndCLI(unittest.TestCase):
    """Messy CSV/JSON inputs, zero-capacity safety, and CLI subprocess checks."""

    def test_duplicate_date_host_rows_latest_wins_and_bom_whitespace_blank_rows(self) -> None:
        csv_content = (
            "\ufeff date , host , used_gb , total_gb , inode_pct \n"
            "\n"
            "2026-09-01, web-01, 50, 100, 20\n"
            "  ,  ,  ,  ,  \n"
            "2026-09-02, web-01, 60, 100, 25\n"
            "2026-09-02, web-01, 88, 100, 30\n"
        )
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".csv", delete=False) as tmp:
            tmp.write(csv_content)
            path = tmp.name

        try:
            grouped = load_snapshots(path)
            series = prepare_host_series(grouped["web-01"])
            self.assertEqual(len(series), 2)
            self.assertEqual(series[1].date, "2026-09-02")
            self.assertEqual(series[1].used_gb, 88.0)
            self.assertEqual(series[1].inode_pct, 30.0)
        finally:
            os.remove(path)

    def test_total_gb_zero_does_not_raise_zero_division(self) -> None:
        snap = Snapshot("2026-09-01", "zero-01", 10.0, 0.0, 5.0)
        self.assertEqual(snap.utilization_pct, 0.0)

        rule = {"id": 1, "host": "zero-01", "type": "utilization_pct", "threshold_pct": 85, "hysteresis_pct": 5}
        self.assertEqual(evaluate_utilization_pct(rule, [snap]), [])

    def test_missing_host_headers_only_csv_and_empty_rules(self) -> None:
        csv_headers_only = "date,host,used_gb,total_gb,inode_pct\n"
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".csv", delete=False) as f_csv:
            f_csv.write(csv_headers_only)
            csv_path = f_csv.name

        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".json", delete=False) as f_json:
            f_json.write("[]")
            json_path = f_json.name

        try:
            empty_snapshots = load_snapshots(csv_path)
            empty_rules = load_rules(json_path)
            self.assertEqual(empty_snapshots, {})
            self.assertEqual(empty_rules, [])

            sample_rules = [{"id": 1, "host": "ghost-01", "type": "utilization_pct", "threshold_pct": 80, "hysteresis_pct": 5}]
            self.assertEqual(evaluate_all(empty_snapshots, sample_rules), [])
            self.assertEqual(
                evaluate_all({"web-01": [Snapshot("2026-09-01", "web-01", 90.0, 100.0, 10.0)]}, sample_rules),
                [],
            )
            self.assertEqual(
                evaluate_all({"web-01": [Snapshot("2026-09-01", "web-01", 90.0, 100.0, 10.0)]}, empty_rules),
                [],
            )
        finally:
            os.remove(csv_path)
            os.remove(json_path)

    def test_format_num_and_unknown_rule_type(self) -> None:
        self.assertEqual(format_num(85.0), "85")
        self.assertEqual(format_num(40.5), "40.5")
        with self.assertRaises(ValueError):
            evaluate_all(
                {"web-01": [Snapshot("2026-09-01", "web-01", 50.0, 100.0, 10.0)]},
                [{"id": 1, "host": "web-01", "type": "invalid_type"}],
            )

    def test_cli_subprocess_success_and_missing_args_exit_1(self) -> None:
        proc_bad = subprocess.run(
            [sys.executable, "alerts.py", "only_one.csv"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc_bad.returncode, 1)
        self.assertEqual(proc_bad.stdout, "")
        self.assertIn("Usage: python alerts.py <disk_usage.csv> <rules.json>", proc_bad.stderr)

        csv_content = (
            "date,host,used_gb,total_gb,inode_pct\n"
            "2026-09-01,web-01,70,100,10\n"
            "2026-09-02,web-01,88,100,20\n"
        )
        rules_content = json.dumps(
            [
                {"id": 1, "host": "web-01", "type": "utilization_pct", "threshold_pct": 85, "hysteresis_pct": 5},
                {"id": 2, "host": "web-01", "type": "daily_growth_gb", "min_delta_gb": 15, "streak_days": 1},
            ]
        )
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".csv", delete=False) as f_csv:
            f_csv.write(csv_content)
            csv_path = f_csv.name
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".json", delete=False) as f_json:
            f_json.write(rules_content)
            json_path = f_json.name

        try:
            proc_ok = subprocess.run(
                [sys.executable, "alerts.py", csv_path, json_path],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_ok.returncode, 0)
            self.assertEqual(proc_ok.stderr, "")
            self.assertEqual(
                proc_ok.stdout.splitlines(),
                [
                    "2026-09-02 | 1 | web-01 | utilization_pct >= 85%",
                    "2026-09-02 | 2 | web-01 | daily_growth_gb >= 15GB (1d)",
                ],
            )
        finally:
            os.remove(csv_path)
            os.remove(json_path)

    def test_invalid_date_logs_error_to_stderr_and_exits_nonzero(self) -> None:
        csv_content = (
            "date,host,used_gb,total_gb,inode_pct\n"
            "2026-10-01,web-01,50,100,20\n"
            "2026-10-35,web-01,75,100,35\n"
        )
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".csv", delete=False) as tmp:
            tmp.write(csv_content)
            csv_path = tmp.name

        try:
            stderr_buf = io.StringIO()
            with contextlib.redirect_stderr(stderr_buf), self.assertRaises(SystemExit) as ctx:
                load_snapshots(csv_path)

            self.assertEqual(ctx.exception.code, 1)
            err_msg = stderr_buf.getvalue()
            self.assertIn("invalid date '2026-10-35'", err_msg)
            self.assertIn("row 3", err_msg)
            self.assertIn("web-01", err_msg)
        finally:
            os.remove(csv_path)

    def test_negative_total_gb_logs_warning_to_stderr_and_skips_row(self) -> None:
        csv_content = (
            "date,host,used_gb,total_gb,inode_pct\n"
            "2026-10-01,web-01,50,-100,20\n"
            "2026-10-02,web-01,90,100,25\n"
        )
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".csv", delete=False) as tmp:
            tmp.write(csv_content)
            csv_path = tmp.name

        try:
            stderr_buf = io.StringIO()
            with contextlib.redirect_stderr(stderr_buf):
                grouped = load_snapshots(csv_path)

            warn_msg = stderr_buf.getvalue()
            self.assertIn("negative total_gb", warn_msg)
            self.assertIn("row 2", warn_msg)
            self.assertIn("web-01", warn_msg)
            self.assertEqual(len(grouped["web-01"]), 1)
            self.assertEqual(grouped["web-01"][0].date, "2026-10-02")

            rules = [
                {"id": 1, "host": "web-01", "type": "utilization_pct", "threshold_pct": 85, "hysteresis_pct": 5}
            ]
            self.assertEqual(
                evaluate_all(grouped, rules),
                ["2026-10-02 | 1 | web-01 | utilization_pct >= 85%"],
            )
        finally:
            os.remove(csv_path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
