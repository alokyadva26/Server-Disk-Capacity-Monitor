"""Data ingestion and preprocessing pipeline for Server Disk Capacity Monitor."""

import csv
import json
from dataclasses import dataclass
from datetime import datetime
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

        for row in reader:
            cleaned = {
                key: value.strip() if value is not None else ""
                for key, value in row.items()
                if key is not None
            }
            if not cleaned or all(not value for value in cleaned.values()):
                continue

            snapshot = Snapshot(
                date=cleaned["date"],
                host=cleaned["host"],
                used_gb=float(cleaned["used_gb"]),
                total_gb=float(cleaned["total_gb"]),
                inode_pct=float(cleaned["inode_pct"]),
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


def prepare_host_series(snapshots: list[Snapshot]) -> list[Snapshot]:
    """Deduplicate snapshots by date (keeping the latest row) and sort chronologically."""
    deduped_by_date: dict[datetime, Snapshot] = {}

    for snapshot in snapshots:
        parsed_date = datetime.strptime(snapshot.date.strip(), "%Y-%m-%d")
        deduped_by_date[parsed_date] = snapshot

    return [
        snapshot
        for _, snapshot in sorted(deduped_by_date.items(), key=lambda item: item[0])
    ]
