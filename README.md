# Server Disk Capacity Monitor

A lightweight, zero-dependency Python CLI tool that evaluates daily disk and inode usage snapshots across production hosts against configurable exhaustion rules and prints chronological capacity alerts.

## Requirements & How to Run

- **Requirements:** Python 3.10+ (uses only Python standard library modules: `csv`, `json`, `sys`, `datetime`, `dataclasses`, `typing`, `unittest` — no `pip install` required).
- **Run the CLI:**
  ```bash
  python alerts.py disk_usage.csv rules.json
  ```
- **Run the test suite:**
  ```bash
  python -m unittest discover -v
  ```

## Input Formats

### `disk_usage.csv`

UTF-8 (with or without BOM) CSV file with the following headers:

```csv
date,host,used_gb,total_gb,inode_pct
2026-09-01,web-01,70,100,20
```

- Whitespace around headers and cell values is stripped, and blank rows are skipped.
- Duplicate `(date, host)` entries are deduplicated per host (keeping the latest row) and sorted chronologically by `date` (`YYYY-MM-DD`).
- If `total_gb <= 0`, `utilization_pct` safely evaluates to `0.0`.

### `rules.json`

A JSON array of rule objects. Each rule requires `id`, `host`, and `type` (rules targeting hosts absent from the CSV are safely skipped):

1. **`utilization_pct`** (`threshold_pct`, optional `hysteresis_pct` defaulting to `0.0`)
   - Fires when disk utilization (`used_gb / total_gb * 100`) reaches `>= threshold_pct`.
   - Enters an active state and will not re-fire until utilization drops strictly below `threshold_pct - hysteresis_pct`.
2. **`daily_growth_gb`** (`min_delta_gb`, `streak_days`)
   - Tracks consecutive calendar days where `curr.used_gb - prev.used_gb >= min_delta_gb`.
   - Resets on date gaps or smaller deltas, and fires once on the exact day the streak reaches `streak_days`.
3. **`days_to_full`** (`lookback_days`, `max_days_left`)
   - Over consecutive calendar-day windows of `lookback_days`, computes `avg_daily_growth = (curr.used_gb - start.used_gb) / lookback_days` and `days_left = max(0.0, curr.total_gb - curr.used_gb) / avg_daily_growth` when `avg_daily_growth > 0`.
   - Edge-triggered when `days_left <= max_days_left`, resetting on non-consecutive windows, non-positive growth, or recovery (`days_left > max_days_left`).
4. **`inode_divergence`** (`min_gap_pct`)
   - Fires when `inode_pct - utilization_pct >= min_gap_pct` immediately following a consecutive calendar day where the gap was strictly `< min_gap_pct`.

## Output Format

Alerts are printed to `stdout` sorted by `date` ascending and then `rule_id` ascending (numeric IDs ordered numerically before non-numeric IDs):

```text
2026-09-03 | 1 | web-01 | utilization_pct >= 85%
2026-09-05 | 2 | db-01 | daily_growth_gb >= 5GB (3d)
2026-09-06 | 3 | db-01 | days_to_full <= 7d (3d)
2026-09-08 | 10 | web-01 | inode_divergence >= 20%
```

If no alerts fire, nothing is printed to `stdout`. Passing an invalid argument count prints usage to `stderr` and exits with status `1`.
