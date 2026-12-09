"""Shared parsing, formatting, math, and CSV helper utilities."""

import csv
from datetime import datetime, time
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Dict, List, Optional


def parse_datetime(value: str) -> Optional[datetime]:
    """Parse an ISO-style datetime string (YYYY-MM-DD HH:MM or ISO format)."""
    text = value.strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"Invalid datetime format: '{value}'. Expected YYYY-MM-DD HH:MM.")


def parse_time(value: str) -> Optional[time]:
    """Parse a 24-hour time string (HH:MM or HH:MM:SS)."""
    text = value.strip()
    if not text:
        return None
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    raise ValueError(f"Invalid time format: '{value}'. Expected HH:MM.")


def parse_bool(value: str) -> bool:
    """Convert common CSV boolean text values into a Python bool."""
    text = value.strip().lower()
    if text in ("true", "1", "yes", "y"):
        return True
    if text in ("false", "0", "no", "n", ""):
        return False
    raise ValueError(f"Invalid boolean value: '{value}'.")


def parse_decimal(value: str) -> Decimal:
    """Parse a numeric string safely into Decimal."""
    text = value.strip()
    if not text:
        return Decimal("0.00")
    return Decimal(text)


def round_currency(amount: Decimal) -> Decimal:
    """Round a Decimal currency value to two decimal places."""
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def parse_pipe_list(value: str) -> List[str]:
    """Split a pipe-delimited CSV field (e.g. 'CBC|FBS') into stripped non-empty items."""
    if not value or not value.strip():
        return []
    return [item.strip() for item in value.split("|") if item.strip()]


def read_csv_rows(file_path: str | Path) -> List[Dict[str, str]]:
    """Read a CSV file into a list of dictionaries using UTF-8 encoding."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"CSV file not found: {path}")
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return [dict(row) for row in reader]


def write_csv_rows(file_path: str | Path, fieldnames: List[str], rows: List[Dict[str, object]]) -> Path:
    """Write rows of dictionaries to a CSV file, creating parent folders if needed."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path
