"""Member 2: Lab Routing and TAT module.

Responsibilities:
- Lab registration and daily capacity tracking per sample type
- Tier-based lab routing with capacity spillover (BR-03)
- Courier cut-off handling (BR-03)
- Lab operating hours enforcement and STAT 24x7 L1 acceptance (BR-05)
- Promised TAT calculation with priority multipliers, min 2h, courier +24h, and rounding (BR-04)
"""

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.common.constants import (
    LAB_TIERS,
    MINIMUM_TAT_HOURS,
    REFERENCE_LAB_COURIER_HOURS,
    TAT_MULTIPLIERS,
    TIER_ORDER,
    VALID_PRIORITIES,
    VALID_SAMPLE_TYPES,
)
from src.common.models import Lab, LabDataStore, LabTest, Order
from src.common.utils import parse_time, read_csv_rows


def _require_columns(rows: List[Dict[str, str]], required: Tuple[str, ...], file_label: str) -> None:
    """Verify that a non-empty CSV has all expected column headers."""
    if not rows:
        return
    missing = [col for col in required if col not in rows[0]]
    if missing:
        raise ValueError(f"{file_label} is missing required column(s): {', '.join(missing)}")


def _normalize_priority(priority: str) -> str:
    """Validate and normalize an order priority string."""
    normalized = priority.strip().upper()
    if normalized not in VALID_PRIORITIES:
        raise ValueError(
            f"Invalid priority '{priority}'. Expected one of: {', '.join(VALID_PRIORITIES)}."
        )
    return normalized


def _normalize_sample_type(sample_type: str) -> str:
    """Validate and normalize a sample type string."""
    normalized = sample_type.strip().upper()
    if normalized not in VALID_SAMPLE_TYPES:
        raise ValueError(
            f"Invalid sample_type '{sample_type}'. Expected one of: {', '.join(VALID_SAMPLE_TYPES)}."
        )
    return normalized


def _round_up_to_next_hour(dt: datetime) -> datetime:
    """Round a timestamp up to the next whole hour if it has non-zero minutes/seconds (DL-04)."""
    base = dt.replace(minute=0, second=0, microsecond=0)
    if dt.minute > 0 or dt.second > 0 or dt.microsecond > 0:
        return base + timedelta(hours=1)
    return base


def register_lab(store: LabDataStore, lab: Lab) -> Lab:
    """Validate and register a lab facility into the store."""
    lab_id = lab.lab_id.strip().upper()
    lab_name = lab.lab_name.strip()
    tier = lab.tier.strip().upper()

    if not lab_id:
        raise ValueError("Lab ID cannot be empty.")
    if not lab_name:
        raise ValueError(f"Lab '{lab_id}' must have a non-empty lab_name.")
    if tier not in LAB_TIERS:
        raise ValueError(
            f"Lab '{lab_id}' has invalid tier '{lab.tier}'. "
            f"Expected one of: {', '.join(LAB_TIERS)}."
        )
    if lab.open_time >= lab.close_time:
        raise ValueError(
            f"Lab '{lab_id}' open_time ({lab.open_time}) must be before close_time ({lab.close_time})."
        )

    normalized_capacity: Dict[str, int] = {stype: 0 for stype in VALID_SAMPLE_TYPES}
    for raw_type, raw_limit in lab.daily_capacity.items():
        stype = _normalize_sample_type(raw_type)
        limit = int(raw_limit)
        if limit < 0:
            raise ValueError(f"Lab '{lab_id}' daily capacity for '{stype}' cannot be negative.")
        normalized_capacity[stype] = limit

    cleaned = Lab(
        lab_id=lab_id,
        lab_name=lab_name,
        tier=tier,
        open_time=lab.open_time,
        close_time=lab.close_time,
        daily_capacity=normalized_capacity,
        courier_cutoff_time=lab.courier_cutoff_time,
    )
    store.labs[lab_id] = cleaned
    return cleaned


def load_labs_from_csv(store: LabDataStore, csv_path: str | Path) -> int:
    """Load lab master records from a CSV file and return the count loaded."""
    rows = read_csv_rows(csv_path)
    required_cols = (
        "lab_id",
        "lab_name",
        "tier",
        "open_time",
        "close_time",
        "blood_capacity",
        "urine_capacity",
        "swab_capacity",
        "tissue_capacity",
        "courier_cutoff_time",
    )
    _require_columns(rows, required_cols, str(csv_path))

    loaded = 0
    for row_num, row in enumerate(rows, start=2):
        try:
            open_time = parse_time(row["open_time"])
            close_time = parse_time(row["close_time"])
            if open_time is None or close_time is None:
                raise ValueError("Both open_time and close_time are required.")

            cutoff = parse_time(row["courier_cutoff_time"])
            daily_capacity = {
                "BLOOD": int(row["blood_capacity"].strip()),
                "URINE": int(row["urine_capacity"].strip()),
                "SWAB": int(row["swab_capacity"].strip()),
                "TISSUE": int(row["tissue_capacity"].strip()),
            }
            lab = Lab(
                lab_id=row["lab_id"],
                lab_name=row["lab_name"],
                tier=row["tier"],
                open_time=open_time,
                close_time=close_time,
                daily_capacity=daily_capacity,
                courier_cutoff_time=cutoff,
            )
            register_lab(store, lab)
            loaded += 1
        except Exception as exc:
            raise ValueError(f"Invalid lab record at {csv_path} row {row_num}: {exc}") from exc
    return loaded


def get_remaining_capacity(
    store: LabDataStore,
    lab_id: str,
    target_date: datetime,
    sample_type: str,
) -> int:
    """Return remaining daily capacity for a lab, date, and sample type."""
    lab_key = lab_id.strip().upper()
    if lab_key not in store.labs:
        raise ValueError(f"Unknown lab '{lab_id}'.")

    sample_key = _normalize_sample_type(sample_type)
    date_key = target_date.strftime("%Y-%m-%d")
    limit = store.labs[lab_key].daily_capacity.get(sample_key, 0)
    used = store.lab_usage.get((lab_key, date_key, sample_key), 0)
    return max(0, limit - used)


def route_test_to_lab(
    store: LabDataStore,
    test: LabTest,
    collection_time: datetime,
    priority: str,
) -> Lab:
    """Select the lowest-tier capable lab with remaining daily capacity (BR-03)."""
    _normalize_priority(priority)
    sample_type = _normalize_sample_type(test.sample_type)
    required_tier = test.lab_tier.strip().upper()
    if required_tier not in TIER_ORDER:
        raise ValueError(f"Test '{test.test_code}' has invalid lab_tier '{test.lab_tier}'.")

    min_tier_rank = TIER_ORDER[required_tier]
    capable_labs = [
        lab
        for lab in store.labs.values()
        if TIER_ORDER[lab.tier] >= min_tier_rank
        and get_remaining_capacity(store, lab.lab_id, collection_time, sample_type) > 0
    ]

    if not capable_labs:
        raise ValueError(
            f"No capable lab with remaining {sample_type} capacity for test "
            f"'{test.test_code}' (min tier {required_tier}) on {collection_time.strftime('%Y-%m-%d')}."
        )

    capable_labs.sort(key=lambda lab: (TIER_ORDER[lab.tier], lab.lab_id))
    return capable_labs[0]


def calculate_courier_dispatch_time(
    collected_at: datetime,
    source_lab: Lab,
    target_lab: Lab,
) -> datetime:
    """Determine when a sample is dispatched/arrives considering courier cut-off (BR-03)."""
    if (
        source_lab.lab_id == target_lab.lab_id
        or TIER_ORDER[target_lab.tier] <= TIER_ORDER[source_lab.tier]
        or source_lab.courier_cutoff_time is None
    ):
        return collected_at

    # DL-03: Collection strictly after cutoff waits for next day's courier dispatch
    dispatch_date = collected_at.date()
    if collected_at.time() > source_lab.courier_cutoff_time:
        dispatch_date += timedelta(days=1)

    return datetime.combine(dispatch_date, source_lab.courier_cutoff_time)


def is_within_operating_hours(check_time: datetime, lab: Lab) -> bool:
    """Check whether a timestamp falls within the lab's operating hours [open, close) (BR-05)."""
    return lab.open_time <= check_time.time() < lab.close_time


def get_effective_received_time(
    arrival_time: datetime,
    lab: Lab,
    priority: str,
) -> datetime:
    """Adjust arrival time to lab operating hours unless STAT at an L1 lab (BR-05)."""
    normalized_priority = _normalize_priority(priority)

    # BR-05 / DL-05: STAT samples are accepted 24x7 at L1 labs only
    if lab.tier == "L1" and normalized_priority == "STAT":
        return arrival_time

    if is_within_operating_hours(arrival_time, lab):
        return arrival_time

    if arrival_time.time() < lab.open_time:
        return datetime.combine(arrival_time.date(), lab.open_time)

    next_day = arrival_time.date() + timedelta(days=1)
    return datetime.combine(next_day, lab.open_time)


def calculate_promised_report_time(
    collected_at: datetime,
    test: LabTest,
    assigned_lab: Lab,
    priority: str,
) -> datetime:
    """Compute promised report timestamp using BR-04 rules and next-hour ceiling."""
    normalized_priority = _normalize_priority(priority)
    multiplier = TAT_MULTIPLIERS[normalized_priority]

    base_tat_hours = max(
        Decimal(MINIMUM_TAT_HOURS),
        Decimal(test.standard_tat_hours) * multiplier,
    )
    courier_hours = (
        Decimal(REFERENCE_LAB_COURIER_HOURS)
        if assigned_lab.tier == "REFERENCE"
        else Decimal("0")
    )
    total_minutes = int((base_tat_hours + courier_hours) * Decimal("60"))
    raw_promised = collected_at + timedelta(minutes=total_minutes)
    return _round_up_to_next_hour(raw_promised)


def route_order_tests(
    store: LabDataStore,
    order: Order,
    collected_at: Optional[datetime] = None,
) -> Order:
    """Route all tests in an order to labs, reserve capacity, and set promised TATs."""
    if order.status in ("NEEDS_RESCHEDULE", "CANCELLED"):
        raise ValueError(
            f"Order '{order.order_id}' with status '{order.status}' cannot be routed."
        )
    if not order.tests:
        raise ValueError(f"Order '{order.order_id}' contains no tests to route.")

    collection_dt = collected_at or order.collection_slot
    if collection_dt is None:
        raise ValueError(f"Order '{order.order_id}' requires a collection timestamp for routing.")

    date_key = collection_dt.strftime("%Y-%m-%d")
    reserved_keys: List[Tuple[str, str, str]] = []
    assignments: List[Tuple[int, Lab, datetime]] = []

    # Reserve sequentially so multiple same-type tests in one order respect capacity,
    # and roll back all reservations if any test fails to route.
    try:
        for idx, order_test in enumerate(order.tests):
            lab_test = store.tests.get(order_test.test_code)
            if lab_test is None:
                raise ValueError(
                    f"Order '{order.order_id}' references unknown test '{order_test.test_code}'."
                )

            assigned_lab = route_test_to_lab(store, lab_test, collection_dt, order.priority)
            usage_key = (assigned_lab.lab_id, date_key, lab_test.sample_type)
            store.lab_usage[usage_key] = store.lab_usage.get(usage_key, 0) + 1
            reserved_keys.append(usage_key)

            promised_time = calculate_promised_report_time(
                collected_at=collection_dt,
                test=lab_test,
                assigned_lab=assigned_lab,
                priority=order.priority,
            )
            assignments.append((idx, assigned_lab, promised_time))
    except Exception:
        for usage_key in reserved_keys:
            remaining = store.lab_usage.get(usage_key, 0) - 1
            if remaining <= 0:
                store.lab_usage.pop(usage_key, None)
            else:
                store.lab_usage[usage_key] = remaining
        raise

    for idx, assigned_lab, promised_time in assignments:
        order_test = order.tests[idx]
        order_test.assigned_lab_id = assigned_lab.lab_id
        order_test.assigned_lab_tier = assigned_lab.tier
        order_test.promised_report_time = promised_time

    return order


def get_daily_lab_capacity_summary(
    store: LabDataStore,
    target_date: datetime,
) -> Dict[str, Dict[str, Dict[str, int]]]:
    """Return capacity summary per lab and sample type (limit, used, remaining) for a date."""
    date_key = target_date.strftime("%Y-%m-%d")
    summary: Dict[str, Dict[str, Dict[str, int]]] = {}

    for lab_id, lab in sorted(store.labs.items()):
        lab_summary: Dict[str, Dict[str, int]] = {}
        for sample_type in VALID_SAMPLE_TYPES:
            limit = lab.daily_capacity.get(sample_type, 0)
            used = store.lab_usage.get((lab_id, date_key, sample_type), 0)
            lab_summary[sample_type] = {
                "limit": limit,
                "used": used,
                "remaining": max(0, limit - used),
            }
        summary[lab_id] = lab_summary

    return summary
