"""Server Disk Capacity Monitor alert pipeline and CLI."""

import csv
import json
import sys
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any


@dataclass
class Snapshot:
    """Represents a single point-in-time disk capacity snapshot for a host."""

    date: str
    host: str
    used_gb: float
    total_gb: float
    inode_pct: float

    @property
    def utilization_pct(self) -> float:
        """Return disk utilization percentage, or 0.0 when total_gb <= 0."""
        if self.total_gb <= 0:
            return 0.0
        return (self.used_gb / self.total_gb) * 100.0


def load_snapshots(csv_path: str) -> dict[str, list[Snapshot]]:
    """Load disk snapshots from a CSV file and group them by host."""
    grouped: dict[str, list[Snapshot]] = {}

    with open(csv_path, mode="r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            return grouped

        reader.fieldnames = [field.strip() for field in reader.fieldnames]

        for row_num, row in enumerate(reader, start=2):
            cleaned = {
                key: value.strip() if value is not None else ""
                for key, value in row.items()
                if key is not None
            }
            if not cleaned or all(not value for value in cleaned.values()):
                continue

            date_str = cleaned["date"]
            host = cleaned["host"]
            try:
                date.fromisoformat(date_str)
            except ValueError:
                print(
                    f"Error: invalid date '{date_str}' on row {row_num} for host '{host}'",
                    file=sys.stderr,
                )
                sys.exit(1)

            used_gb = float(cleaned["used_gb"])
            total_gb = float(cleaned["total_gb"])
            inode_pct = float(cleaned["inode_pct"])

            if total_gb < 0:
                print(
                    f"Warning: negative total_gb ({total_gb}) on row {row_num} for host '{host}' on {date_str}; skipping row",
                    file=sys.stderr,
                )
                continue

            snapshot = Snapshot(
                date=date_str,
                host=host,
                used_gb=used_gb,
                total_gb=total_gb,
                inode_pct=inode_pct,
            )
            grouped.setdefault(snapshot.host, []).append(snapshot)

    return grouped


def load_rules(json_path: str) -> list[dict[str, Any]]:
    """Load alert rule objects from a JSON file."""
    with open(json_path, mode="r", encoding="utf-8-sig") as handle:
        data = json.load(handle)

    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError("Alert rules JSON must contain a list of rule objects.")

    return data


def _parse_date(date_str: str) -> datetime:
    """Parse a YYYY-MM-DD date string into a datetime."""
    return datetime.strptime(date_str.strip(), "%Y-%m-%d")


def format_num(val: float | int) -> str:
    """Format whole numbers without '.0' and keep decimals as-is."""
    if float(val).is_integer():
        return str(int(val))
    return str(val)


def prepare_host_series(snapshots: list[Snapshot]) -> list[Snapshot]:
    """Deduplicate snapshots by date (keeping the latest row) and sort chronologically."""
    deduped_by_date: dict[datetime, Snapshot] = {}

    for snapshot in snapshots:
        parsed_date = _parse_date(snapshot.date)
        deduped_by_date[parsed_date] = snapshot

    return [
        snapshot
        for _, snapshot in sorted(deduped_by_date.items(), key=lambda item: item[0])
    ]


def evaluate_utilization_pct(
    rule: dict[str, Any], series: list[Snapshot]
) -> list[tuple[str, str, str, str]]:
    """Evaluate disk utilization percentage alerts with hysteresis."""
    threshold_pct = float(rule["threshold_pct"])
    hysteresis_pct = float(rule.get("hysteresis_pct", 0.0))
    reset_threshold = threshold_pct - hysteresis_pct
    rule_id = str(rule["id"])
    host = rule["host"]
    message = f"utilization_pct >= {format_num(threshold_pct)}%"

    alerts: list[tuple[str, str, str, str]] = []
    active = False

    for snapshot in series:
        util_pct = snapshot.utilization_pct
        if not active:
            if util_pct >= threshold_pct:
                alerts.append((snapshot.date, rule_id, host, message))
                active = True
        elif util_pct < reset_threshold:
            active = False

    return alerts


def evaluate_daily_growth_gb(
    rule: dict[str, Any], series: list[Snapshot]
) -> list[tuple[str, str, str, str]]:
    """Evaluate consecutive daily disk growth alerts."""
    if len(series) < 2:
        return []

    min_delta_gb = float(rule["min_delta_gb"])
    streak_days = int(rule["streak_days"])
    rule_id = str(rule["id"])
    host = rule["host"]
    message = f"daily_growth_gb >= {format_num(min_delta_gb)}GB ({streak_days}d)"

    alerts: list[tuple[str, str, str, str]] = []
    streak = 0
    prev_snapshot = series[0]
    prev_date = _parse_date(prev_snapshot.date)

    for curr_snapshot in series[1:]:
        curr_date = _parse_date(curr_snapshot.date)
        if (
            (curr_date - prev_date).days == 1
            and curr_snapshot.used_gb - prev_snapshot.used_gb >= min_delta_gb
        ):
            streak += 1
            if streak == streak_days:
                alerts.append((curr_snapshot.date, rule_id, host, message))
        else:
            streak = 0

        prev_snapshot = curr_snapshot
        prev_date = curr_date

    return alerts


def evaluate_days_to_full(
    rule: dict[str, Any], series: list[Snapshot]
) -> list[tuple[str, str, str, str]]:
    """Evaluate days-to-full projection alerts based on rolling average growth."""
    lookback_days = int(rule["lookback_days"])
    if lookback_days <= 0 or len(series) <= lookback_days:
        return []

    max_days_left = float(rule["max_days_left"])
    rule_id = str(rule["id"])
    host = rule["host"]
    message = f"days_to_full <= {format_num(max_days_left)}d ({lookback_days}d)"

    dates = [_parse_date(snapshot.date) for snapshot in series]
    alerts: list[tuple[str, str, str, str]] = []
    active = False

    for i in range(lookback_days, len(series)):
        if (dates[i] - dates[i - lookback_days]).days != lookback_days:
            active = False
            continue

        avg_daily_growth = (
            series[i].used_gb - series[i - lookback_days].used_gb
        ) / lookback_days
        if avg_daily_growth <= 0:
            active = False
            continue

        remaining_gb = max(0.0, series[i].total_gb - series[i].used_gb)
        days_left = remaining_gb / avg_daily_growth

        if days_left <= max_days_left:
            if not active:
                alerts.append((series[i].date, rule_id, host, message))
                active = True
        else:
            active = False

    return alerts


def evaluate_inode_divergence(
    rule: dict[str, Any], series: list[Snapshot]
) -> list[tuple[str, str, str, str]]:
    """Evaluate inode vs. space utilization divergence alerts."""
    if len(series) < 2:
        return []

    min_gap_pct = float(rule["min_gap_pct"])
    rule_id = str(rule["id"])
    host = rule["host"]
    message = f"inode_divergence >= {format_num(min_gap_pct)}%"

    alerts: list[tuple[str, str, str, str]] = []
    prev_date = _parse_date(series[0].date)
    prev_gap = series[0].inode_pct - series[0].utilization_pct

    for curr_snap in series[1:]:
        curr_date = _parse_date(curr_snap.date)
        curr_gap = curr_snap.inode_pct - curr_snap.utilization_pct
        if (
            (curr_date - prev_date).days == 1
            and prev_gap < min_gap_pct
            and curr_gap >= min_gap_pct
        ):
            alerts.append((curr_snap.date, rule_id, host, message))

        prev_date = curr_date
        prev_gap = curr_gap

    return alerts


def _rule_id_sort_key(rule_id: str) -> tuple[int, int, str]:
    """Sort numeric rule IDs numerically before non-numeric string IDs."""
    try:
        return (0, int(rule_id), rule_id)
    except ValueError:
        return (1, 0, rule_id)


def evaluate_all(
    snapshots_by_host: dict[str, list[Snapshot]], rules: list[dict[str, Any]]
) -> list[str]:
    """Evaluate all alert rules across hosts and return sorted, formatted alerts."""
    evaluators = {
        "utilization_pct": evaluate_utilization_pct,
        "daily_growth_gb": evaluate_daily_growth_gb,
        "days_to_full": evaluate_days_to_full,
        "inode_divergence": evaluate_inode_divergence,
    }

    prepared_by_host = {
        host: prepare_host_series(snapshots)
        for host, snapshots in snapshots_by_host.items()
    }

    collected_alerts: list[tuple[str, str, str, str]] = []

    for rule in rules:
        host = rule["host"]
        series = prepared_by_host.get(host)
        if series is None:
            continue

        rule_type = rule["type"]
        evaluator = evaluators.get(rule_type)
        if evaluator is None:
            raise ValueError(f"Unknown alert rule type: {rule_type!r}")

        collected_alerts.extend(evaluator(rule, series))

    collected_alerts.sort(
        key=lambda alert: (_parse_date(alert[0]), _rule_id_sort_key(alert[1]))
    )

    return [
        f"{date} | {rule_id} | {host} | {message}"
        for date, rule_id, host, message in collected_alerts
    ]


def main() -> None:
    """CLI entry point for evaluating server disk capacity alerts."""
    if len(sys.argv) != 3:
        print(
            "Usage: python alerts.py <disk_usage.csv> <rules.json>",
            file=sys.stderr,
        )
        sys.exit(1)

    csv_path = sys.argv[1]
    json_path = sys.argv[2]

    snapshots_by_host = load_snapshots(csv_path)
    rules = load_rules(json_path)
    for alert_line in evaluate_all(snapshots_by_host, rules):
        print(alert_line)


if __name__ == "__main__":
    main()
