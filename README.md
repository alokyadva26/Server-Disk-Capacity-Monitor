# Server Disk Capacity Monitor

A lightweight, zero-dependency Python CLI tool that evaluates daily disk and inode usage snapshots across hosts against configurable exhaustion rules and prints chronological capacity alerts.

## Overview & Requirements

- **Python:** 3.10+ using standard library modules only (`csv`, `json`, `sys`, `datetime`, `dataclasses`, `unittest`) — no `pip install` required.
- **Files:** `alerts.py` (ingestion, rule evaluators, CLI) and `test_alerts.py` (`unittest` suite).

## How to Run & Test

```bash
# Evaluate alerts from CSV snapshots and JSON rules
python alerts.py disk_usage.csv rules.json

# Run the full test suite
python -m unittest discover -v
```

## How I Used the AI Assistant

Used Antigravity / Gemini iteratively in small, focused steps instead of generating the entire script in one shot:

- **Ingestion & Preprocessing:** Designed the `Snapshot` dataclass, UTF-8 BOM-safe CSV/JSON loaders, and chronological per-host series preparation.
- **Rule Evaluators:** Implemented `utilization_pct`, `daily_growth_gb`, `days_to_full`, and `inode_divergence` as isolated, edge-triggered state machines before wiring up the CLI dispatcher.
- **Tests & Edge Cases:** Built `unittest` coverage for hysteresis boundaries, growth streaks, negative growth, missing dates, and out-of-order CSV inputs.

## What the AI Assistant Got Wrong & My Fixes

- **Missing Calendar Dates Treated as Consecutive Days:**
  - *Mistake:* Initial streak (`daily_growth_gb`) and forecast (`days_to_full`) logic only compared adjacent list indices (`series[i]` vs `series[i - 1]`), assuming every calendar day existed in the CSV. Missing snapshot days (e.g., Sept 1 jumping to Sept 3) falsely triggered streak alerts.
  - *Fix & Why:* Enforced explicit calendar-day delta checks (`(curr_date - prev_date).days == 1` for streaks and `== lookback_days` for forecasts) so missing dates cleanly reset the state machine.
- **First-Day Trigger on `inode_divergence`:**
  - *Mistake:* Fired immediately on a host's very first recorded day if `inode_pct - disk_util_pct >= min_gap_pct`.
  - *Fix & Why:* Required a strictly consecutive prior day with `gap < min_gap_pct` before firing, matching the rule specification.
- **Duplicate Rows & Zero Capacity (`total_gb == 0`):**
  - *Mistake:* Messy CSV inputs with duplicate `(date, host)` entries or `total_gb == 0` risked duplicate evaluations or `ZeroDivisionError`.
  - *Fix & Why:* Deduplicated snapshots per `(date, host)` (latest row wins) and guarded `utilization_pct` to return `0.0` when `total_gb <= 0`.
