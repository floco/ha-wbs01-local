#!/usr/bin/env python3
"""Convert weight.csv from a Withings data export to recorder.import_statistics actions (JSON)."""
import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def column(header, *names):
    """First column whose title starts with one of the names (exports are in the account's language)."""
    return next((h for h in header if h.lower().startswith(names)), None)


def convert(lines, prefix, tz, before):
    """{statistic_id: action data}, with one row per hour that has a weigh-in."""
    rows = csv.DictReader(lines)
    header = rows.fieldnames or []
    date, weight, fat = column(header, "date"), column(header, "weight (kg", "poids (kg"), column(header, "fat mass (kg", "gras (kg")
    if not date or not weight:
        sys.exit(f"Expected 'Date' and 'Weight (kg)' columns, in English or French, found: {header}")
    cutoff = datetime.fromisoformat(before).replace(tzinfo=tz) if before else None
    values = defaultdict(lambda: defaultdict(list))
    for row in rows:
        when = datetime.fromisoformat(row[date])
        when = when if when.tzinfo else when.replace(tzinfo=tz)
        if not row[weight] or (cutoff and when >= cutoff):
            continue
        hour = when.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0).isoformat()
        kg = float(row[weight])
        values["weight"][hour].append(kg)
        if fat and row[fat] and kg > 0:
            f = float(row[fat])
            values["fat_mass"][hour].append(f)
            values["fat_free_mass"][hour].append(kg - f)
            values["fat_ratio"][hour].append(100 * f / kg)
    return {f"{prefix}_{key}": {
        "statistic_id": f"{prefix}_{key}", "source": "recorder", "has_mean": True, "has_sum": False,
        "unit_of_measurement": "%" if key == "fat_ratio" else "kg",
        "stats": [{"start": h, "mean": round(sum(v) / len(v), 3), "min": round(min(v), 3), "max": round(max(v), 3)}
                  for h, v in sorted(hours.items())]} for key, hours in values.items()}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("csv")
    p.add_argument("--prefix", required=True, help="e.g. sensor.withings_wbs01_anna")
    p.add_argument("--before", help="skip weigh-ins from this date on (YYYY-MM-DD)")
    p.add_argument("--tz", default="Europe/Brussels", help="timezone of the dates in the export")
    a = p.parse_args()
    with open(a.csv, encoding="utf-8-sig", newline="") as f:
        json.dump(list(convert(f, a.prefix, ZoneInfo(a.tz), a.before).values()), sys.stdout, indent=1)
