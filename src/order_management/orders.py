"""Member 1: Order Management module.

Responsibilities:
- Test, panel, and phlebotomist registration (CSV and manual registration)
- Order creation and input validation
- Panel expansion and duplicate test removal (BR-08)
- Fasting validation and waiver handling (BR-01)
- Tube sharing calculation and extra tube fees (BR-02)
- Home collection fee, range, and phlebotomist slot validation (BR-09)
"""

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.common.constants import (
    EXTRA_TUBE_FEE,
    FREE_TUBES_LIMIT,
    HOME_COLLECTION_TIER1_FEE,
    HOME_COLLECTION_TIER1_MAX_KM,
    HOME_COLLECTION_TIER2_FEE,
    HOME_COLLECTION_TIER2_MAX_KM,
    HOME_COLLECTION_WAIVER_THRESHOLD,
    LAB_TIERS,
    MAX_CONSECUTIVE_VISIT_DISTANCE_KM,
    MAX_HOME_VISITS_PER_DAY,
    MAX_TESTS_PER_TUBE,
    PHLEBOTOMIST_SLOT_MINUTES,
    PRIORITY_SURCHARGE_RATES,
    VALID_PRIORITIES,
    VALID_SAMPLE_TYPES,
)
from src.common.models import LabDataStore, LabTest, Order, OrderTest, Panel, Phlebotomist
from src.common.utils import (
    parse_decimal,
    parse_pipe_list,
    parse_time,
    read_csv_rows,
    round_currency,
)


def _require_columns(rows: List[Dict[str, str]], required: Tuple[str, ...], file_label: str) -> None:
    """Verify that a non-empty CSV has all expected column headers."""
    if not rows:
        return
    missing = [col for col in required if col not in rows[0]]
    if missing:
        raise ValueError(f"{file_label} is missing required column(s): {', '.join(missing)}")


def _calculate_straight_line_distance(
    x1: Decimal, y1: Decimal, x2: Decimal, y2: Decimal
) -> Decimal:
    """Return Euclidean straight-line distance in km between two 2D coordinates."""
    dx = x2 - x1
    dy = y2 - y1
    return (dx * dx + dy * dy).sqrt()


def _estimate_order_value_for_waiver(
    store: LabDataStore,
    applied_panels: List[str],
    individual_tests: List[str],
    priority: str,
) -> Decimal:
    """Estimate test/panel value including priority surcharge for BR-09 waiver check."""
    base_value = Decimal("0.00")
    for panel_code in applied_panels:
        base_value += store.panels[panel_code].bundled_price
    for test_code in individual_tests:
        base_value += store.tests[test_code].price

    surcharge_rate = PRIORITY_SURCHARGE_RATES[priority]
    return round_currency(base_value * (Decimal("1.00") + surcharge_rate))


def register_test(store: LabDataStore, test: LabTest) -> LabTest:
    """Validate and register a single diagnostic test into the store."""
    code = test.test_code.strip().upper()
    name = test.test_name.strip()
    sample_type = test.sample_type.strip().upper()
    tube_type = test.tube_type.strip().upper()
    lab_tier = test.lab_tier.strip().upper()

    if not code:
        raise ValueError("Test code cannot be empty.")
    if not name:
        raise ValueError(f"Test '{code}' must have a non-empty test_name.")
    if sample_type not in VALID_SAMPLE_TYPES:
        raise ValueError(
            f"Test '{code}' has invalid sample_type '{test.sample_type}'. "
            f"Expected one of: {', '.join(VALID_SAMPLE_TYPES)}."
        )
    if not tube_type:
        raise ValueError(f"Test '{code}' must have a non-empty tube_type.")
    if test.fasting_hours < 0:
        raise ValueError(f"Test '{code}' fasting_hours cannot be negative.")
    if test.standard_tat_hours <= 0:
        raise ValueError(f"Test '{code}' standard_tat_hours must be greater than zero.")
    if lab_tier not in LAB_TIERS:
        raise ValueError(
            f"Test '{code}' has invalid lab_tier '{test.lab_tier}'. "
            f"Expected one of: {', '.join(LAB_TIERS)}."
        )
    if test.price < Decimal("0"):
        raise ValueError(f"Test '{code}' price cannot be negative.")

    cleaned = LabTest(
        test_code=code,
        test_name=name,
        sample_type=sample_type,
        tube_type=tube_type,
        fasting_hours=int(test.fasting_hours),
        standard_tat_hours=int(test.standard_tat_hours),
        lab_tier=lab_tier,
        price=round_currency(test.price),
    )
    store.tests[code] = cleaned
    return cleaned


def load_tests_from_csv(store: LabDataStore, csv_path: str | Path) -> int:
    """Load test master records from a CSV file and return the count loaded."""
    rows = read_csv_rows(csv_path)
    required_cols = (
        "test_code",
        "test_name",
        "sample_type",
        "tube_type",
        "fasting_hours",
        "standard_tat_hours",
        "lab_tier",
        "price",
    )
    _require_columns(rows, required_cols, str(csv_path))

    loaded = 0
    for row_num, row in enumerate(rows, start=2):
        try:
            test = LabTest(
                test_code=row["test_code"],
                test_name=row["test_name"],
                sample_type=row["sample_type"],
                tube_type=row["tube_type"],
                fasting_hours=int(row["fasting_hours"].strip()),
                standard_tat_hours=int(row["standard_tat_hours"].strip()),
                lab_tier=row["lab_tier"],
                price=parse_decimal(row["price"]),
            )
            register_test(store, test)
            loaded += 1
        except Exception as exc:
            raise ValueError(f"Invalid test record at {csv_path} row {row_num}: {exc}") from exc
    return loaded


def register_panel(store: LabDataStore, panel: Panel) -> Panel:
    """Validate and register a bundled test panel into the store."""
    code = panel.panel_code.strip().upper()
    name = panel.panel_name.strip()
    if not code:
        raise ValueError("Panel code cannot be empty.")
    if not name:
        raise ValueError(f"Panel '{code}' must have a non-empty panel_name.")

    # Deduplicate included test codes while preserving order
    included: List[str] = []
    seen = set()
    for raw_test_code in panel.included_tests:
        test_code = raw_test_code.strip().upper()
        if not test_code:
            continue
        if test_code not in store.tests:
            raise ValueError(
                f"Panel '{code}' references unknown test '{test_code}'. Register tests first."
            )
        if test_code not in seen:
            seen.add(test_code)
            included.append(test_code)

    if not included:
        raise ValueError(f"Panel '{code}' must include at least one valid test.")
    if panel.bundled_price < Decimal("0"):
        raise ValueError(f"Panel '{code}' bundled_price cannot be negative.")

    cleaned = Panel(
        panel_code=code,
        panel_name=name,
        included_tests=included,
        bundled_price=round_currency(panel.bundled_price),
    )
    store.panels[code] = cleaned
    return cleaned


def load_panels_from_csv(store: LabDataStore, csv_path: str | Path) -> int:
    """Load panel master records from a CSV file and return the count loaded."""
    rows = read_csv_rows(csv_path)
    required_cols = ("panel_code", "panel_name", "included_tests", "bundled_price")
    _require_columns(rows, required_cols, str(csv_path))

    loaded = 0
    for row_num, row in enumerate(rows, start=2):
        try:
            panel = Panel(
                panel_code=row["panel_code"],
                panel_name=row["panel_name"],
                included_tests=parse_pipe_list(row["included_tests"]),
                bundled_price=parse_decimal(row["bundled_price"]),
            )
            register_panel(store, panel)
            loaded += 1
        except Exception as exc:
            raise ValueError(f"Invalid panel record at {csv_path} row {row_num}: {exc}") from exc
    return loaded


def register_phlebotomist(store: LabDataStore, phlebotomist: Phlebotomist) -> Phlebotomist:
    """Validate and register a phlebotomist and their available 30-minute slots."""
    phl_id = phlebotomist.phlebotomist_id.strip().upper()
    name = phlebotomist.name.strip()
    if not phl_id:
        raise ValueError("Phlebotomist ID cannot be empty.")
    if not name:
        raise ValueError(f"Phlebotomist '{phl_id}' must have a non-empty name.")

    normalized_slots: List[str] = []
    seen = set()
    for raw_slot in phlebotomist.available_slots:
        parsed_slot = parse_time(raw_slot)
        if parsed_slot is None:
            continue
        # BR-09: Phlebotomist slots are 30 minutes (aligned to :00 or :30)
        if parsed_slot.minute % PHLEBOTOMIST_SLOT_MINUTES != 0 or parsed_slot.second != 0:
            raise ValueError(
                f"Phlebotomist '{phl_id}' has invalid slot '{raw_slot}'. "
                f"Slots must be on {PHLEBOTOMIST_SLOT_MINUTES}-minute boundaries (HH:00 or HH:30)."
            )
        slot_str = parsed_slot.strftime("%H:%M")
        if slot_str not in seen:
            seen.add(slot_str)
            normalized_slots.append(slot_str)

    if not normalized_slots:
        raise ValueError(f"Phlebotomist '{phl_id}' must have at least one available slot.")

    cleaned = Phlebotomist(
        phlebotomist_id=phl_id,
        name=name,
        available_slots=normalized_slots,
    )
    store.phlebotomists[phl_id] = cleaned
    return cleaned


def load_phlebotomists_from_csv(store: LabDataStore, csv_path: str | Path) -> int:
    """Load phlebotomist records from a CSV file and return the count loaded."""
    rows = read_csv_rows(csv_path)
    required_cols = ("phlebotomist_id", "name", "available_slots")
    _require_columns(rows, required_cols, str(csv_path))

    loaded = 0
    for row_num, row in enumerate(rows, start=2):
        try:
            phlebotomist = Phlebotomist(
                phlebotomist_id=row["phlebotomist_id"],
                name=row["name"],
                available_slots=parse_pipe_list(row["available_slots"]),
            )
            register_phlebotomist(store, phlebotomist)
            loaded += 1
        except Exception as exc:
            raise ValueError(
                f"Invalid phlebotomist record at {csv_path} row {row_num}: {exc}"
            ) from exc
    return loaded


def expand_and_deduplicate_items(
    store: LabDataStore, ordered_codes: List[str]
) -> Tuple[List[str], List[str], List[str]]:
    """Expand panels, match full panels, and deduplicate ordered tests (BR-08).

    Returns:
        (unique_test_codes, applied_panel_codes, individually_billed_test_codes)
    """
    if not ordered_codes:
        raise ValueError("Order must contain at least one test or panel code.")

    applied_panels: List[str] = []
    explicit_individual_tests: List[str] = []

    for raw_code in ordered_codes:
        code = raw_code.strip().upper()
        if not code:
            continue
        if code in store.panels:
            # Retain distinct panels (even if overlapping), ignore exact duplicate panel entries
            if code not in applied_panels:
                applied_panels.append(code)
        elif code in store.tests:
            if code not in explicit_individual_tests:
                explicit_individual_tests.append(code)
        else:
            raise ValueError(f"Unknown test or panel code: '{raw_code}'.")

    if not applied_panels and not explicit_individual_tests:
        raise ValueError("Order must contain at least one valid test or panel code.")

    # Track tests already covered by explicitly selected panels
    panel_covered_tests = set()
    unique_test_codes: List[str] = []
    for panel_code in applied_panels:
        for test_code in store.panels[panel_code].included_tests:
            panel_covered_tests.add(test_code)
            if test_code not in unique_test_codes:
                unique_test_codes.append(test_code)

    # Remove duplicate individual tests that belong to an already-ordered panel
    remaining_individuals = [
        test_code for test_code in explicit_individual_tests if test_code not in panel_covered_tests
    ]

    # BR-08: Apply panel price automatically if remaining individual tests form a full panel
    remaining_set = set(remaining_individuals)
    candidate_panels = [
        panel
        for panel in store.panels.values()
        if panel.panel_code not in applied_panels
    ]
    # Prefer panels covering the most remaining tests first, with code tie-breaker
    candidate_panels.sort(key=lambda p: (-len(p.included_tests), p.panel_code))

    for panel in candidate_panels:
        panel_tests = set(panel.included_tests)
        if panel_tests.issubset(remaining_set):
            applied_panels.append(panel.panel_code)
            panel_covered_tests.update(panel_tests)
            remaining_set -= panel_tests
            for test_code in panel.included_tests:
                if test_code not in unique_test_codes:
                    unique_test_codes.append(test_code)

    individually_billed_tests = [
        test_code for test_code in remaining_individuals if test_code in remaining_set
    ]

    for test_code in individually_billed_tests:
        if test_code not in unique_test_codes:
            unique_test_codes.append(test_code)

    return unique_test_codes, applied_panels, individually_billed_tests


def validate_fasting(
    store: LabDataStore,
    test_codes: List[str],
    collection_time: datetime,
    last_meal_time: Optional[datetime],
    fasting_waiver: bool = False,
) -> Tuple[str, List[str]]:
    """Validate fasting requirements for ordered tests (BR-01).

    Returns:
        (validation_status, non_fasting_test_codes)
        where validation_status is 'OK' or 'NEEDS_RESCHEDULE'.
    """
    for code in test_codes:
        if code not in store.tests:
            raise ValueError(f"Unknown test code in fasting check: '{code}'.")

    max_fasting_hours = max((store.tests[code].fasting_hours for code in test_codes), default=0)
    if max_fasting_hours == 0:
        return "OK", []

    if last_meal_time is None:
        if not fasting_waiver:
            return "NEEDS_RESCHEDULE", []
        non_fasting = [
            code for code in test_codes if store.tests[code].fasting_hours > 0
        ]
        return "OK", non_fasting

    if last_meal_time > collection_time:
        raise ValueError("last_meal_time cannot be later than collection_time.")

    elapsed = collection_time - last_meal_time
    required_duration = timedelta(hours=max_fasting_hours)

    # Exact equality (elapsed == required_duration) satisfies the fasting rule
    if elapsed >= required_duration:
        return "OK", []

    if not fasting_waiver:
        return "NEEDS_RESCHEDULE", []

    non_fasting = [
        code
        for code in test_codes
        if timedelta(hours=store.tests[code].fasting_hours) > elapsed
    ]
    return "OK", non_fasting


def calculate_tubes_and_fee(
    store: LabDataStore, test_codes: List[str]
) -> Tuple[int, Decimal, Dict[Tuple[str, str], int]]:
    """Calculate total tubes needed (max 4 tests/tube per sample+tube type) and surcharge (BR-02).

    Returns:
        (total_tubes, tube_surcharge, tubes_per_group)
    """
    counts_by_group: Dict[Tuple[str, str], int] = {}
    for code in test_codes:
        if code not in store.tests:
            raise ValueError(f"Unknown test code in tube calculation: '{code}'.")
        test = store.tests[code]
        group_key = (test.sample_type, test.tube_type)
        counts_by_group[group_key] = counts_by_group.get(group_key, 0) + 1

    tubes_per_group: Dict[Tuple[str, str], int] = {}
    for group_key, count in counts_by_group.items():
        # Integer ceiling division: 1-4 -> 1 tube, 5-8 -> 2 tubes, etc.
        tubes_per_group[group_key] = (count + MAX_TESTS_PER_TUBE - 1) // MAX_TESTS_PER_TUBE

    total_tubes = sum(tubes_per_group.values())
    extra_tubes = max(0, total_tubes - FREE_TUBES_LIMIT)
    tube_surcharge = round_currency(EXTRA_TUBE_FEE * extra_tubes)
    return total_tubes, tube_surcharge, tubes_per_group


def validate_and_price_home_collection(
    store: LabDataStore,
    order: Order,
    order_value: Decimal,
) -> Tuple[bool, Decimal, str]:
    """Validate home collection distance, phlebotomist availability/visits, and fee (BR-09).

    Returns:
        (is_valid, home_collection_charge, message)
    """
    if not order.home_collection:
        return True, Decimal("0.00"), "Walk-in order; home collection not requested."

    if order.distance_km < Decimal("0"):
        return False, Decimal("0.00"), "Home collection distance cannot be negative."

    if order.distance_km > HOME_COLLECTION_TIER2_MAX_KM:
        return (
            False,
            Decimal("0.00"),
            f"Home collection unavailable beyond {HOME_COLLECTION_TIER2_MAX_KM} km "
            f"(requested {order.distance_km} km).",
        )

    if order.collection_slot is None:
        return False, Decimal("0.00"), "Collection slot is required for home collection."

    if (
        order.collection_slot.minute % PHLEBOTOMIST_SLOT_MINUTES != 0
        or order.collection_slot.second != 0
        or order.collection_slot.microsecond != 0
    ):
        return (
            False,
            Decimal("0.00"),
            f"Collection slot must align to {PHLEBOTOMIST_SLOT_MINUTES}-minute intervals (HH:00 or HH:30).",
        )

    phl_id = (order.phlebotomist_id or "").strip().upper()
    if not phl_id or phl_id not in store.phlebotomists:
        return False, Decimal("0.00"), f"Unknown or missing phlebotomist_id '{order.phlebotomist_id}'."

    phlebotomist = store.phlebotomists[phl_id]
    slot_str = order.collection_slot.strftime("%H:%M")
    if slot_str not in phlebotomist.available_slots:
        return (
            False,
            Decimal("0.00"),
            f"Phlebotomist '{phl_id}' is not available at slot {slot_str}.",
        )

    date_key = order.collection_slot.strftime("%Y-%m-%d")
    existing_visits = store.phlebotomist_visits.get((phl_id, date_key), [])
    # Exclude same order_id if re-validating an existing visit
    other_visits = [visit for visit in existing_visits if visit[3] != order.order_id]

    for visit_dt, _, _, other_order_id in other_visits:
        if visit_dt == order.collection_slot:
            return (
                False,
                Decimal("0.00"),
                f"Phlebotomist '{phl_id}' already has visit '{other_order_id}' at {slot_str}.",
            )

    if len(other_visits) >= MAX_HOME_VISITS_PER_DAY:
        return (
            False,
            Decimal("0.00"),
            f"Phlebotomist '{phl_id}' has reached the maximum of {MAX_HOME_VISITS_PER_DAY} visits on {date_key}.",
        )

    # Verify straight-line distance <= 10 km between consecutive visits on that day
    candidate_visit = (order.collection_slot, order.patient_x_km, order.patient_y_km, order.order_id)
    scheduled_visits = sorted([*other_visits, candidate_visit], key=lambda item: item[0])
    for idx in range(len(scheduled_visits) - 1):
        _, x1, y1, id1 = scheduled_visits[idx]
        _, x2, y2, id2 = scheduled_visits[idx + 1]
        consecutive_distance = _calculate_straight_line_distance(x1, y1, x2, y2)
        if consecutive_distance > MAX_CONSECUTIVE_VISIT_DISTANCE_KM:
            return (
                False,
                Decimal("0.00"),
                f"Distance between consecutive visits '{id1}' and '{id2}' is "
                f"{consecutive_distance:.2f} km, exceeding {MAX_CONSECUTIVE_VISIT_DISTANCE_KM} km limit.",
            )

    # Calculate home collection fee with >= ₹2,000 waiver
    if order_value >= HOME_COLLECTION_WAIVER_THRESHOLD:
        fee = Decimal("0.00")
        msg = f"Home collection charge waived (order value ₹{order_value} >= ₹{HOME_COLLECTION_WAIVER_THRESHOLD})."
    elif order.distance_km <= HOME_COLLECTION_TIER1_MAX_KM:
        fee = HOME_COLLECTION_TIER1_FEE
        msg = f"Home collection valid (<= {HOME_COLLECTION_TIER1_MAX_KM} km): ₹{fee}."
    else:
        fee = HOME_COLLECTION_TIER2_FEE
        msg = (
            f"Home collection valid (> {HOME_COLLECTION_TIER1_MAX_KM} km and "
            f"<= {HOME_COLLECTION_TIER2_MAX_KM} km): ₹{fee}."
        )

    return True, round_currency(fee), msg


def create_order(
    store: LabDataStore,
    order: Order,
) -> Order:
    """Validate an order, expand panels, check fasting, compute tubes/home fee, and save it."""
    order_id = order.order_id.strip()
    patient_id = order.patient_id.strip()
    patient_name = order.patient_name.strip()
    priority = order.priority.strip().upper()

    if not order_id:
        raise ValueError("order_id cannot be empty.")
    if order_id in store.orders:
        raise ValueError(f"Duplicate order_id '{order_id}'.")
    if not patient_id or not patient_name:
        raise ValueError("Both patient_id and patient_name are required.")
    if priority not in VALID_PRIORITIES:
        raise ValueError(
            f"Invalid priority '{order.priority}'. Expected one of: {', '.join(VALID_PRIORITIES)}."
        )
    if order.collection_slot is None:
        raise ValueError("collection_slot is required.")

    unique_tests, applied_panels, individual_tests = expand_and_deduplicate_items(
        store, order.ordered_codes
    )

    fasting_status, non_fasting_tests = validate_fasting(
        store=store,
        test_codes=unique_tests,
        collection_time=order.collection_slot,
        last_meal_time=order.last_meal_time,
        fasting_waiver=order.fasting_waiver,
    )

    order.order_id = order_id
    order.patient_id = patient_id
    order.patient_name = patient_name
    order.priority = priority
    order.expanded_test_codes = unique_tests
    order.applied_panels = applied_panels
    order.individual_tests = individual_tests
    order.non_fasting_tests = non_fasting_tests

    if fasting_status == "NEEDS_RESCHEDULE":
        order.status = "NEEDS_RESCHEDULE"
        store.orders[order_id] = order
        return order

    total_tubes, tube_surcharge, _ = calculate_tubes_and_fee(store, unique_tests)
    order.total_tubes = total_tubes
    order.tube_surcharge = tube_surcharge

    # Estimate order value for BR-09 waiver check (final billing stays in Member 3)
    estimated_order_value = _estimate_order_value_for_waiver(
        store, applied_panels, individual_tests, priority
    )
    home_ok, home_fee, home_message = validate_and_price_home_collection(
        store, order, estimated_order_value
    )
    if not home_ok:
        raise ValueError(home_message)
    order.home_collection_charge = home_fee

    # Map each unique test back to the first applied panel covering it (if any)
    test_to_panel: Dict[str, Optional[str]] = {}
    for panel_code in applied_panels:
        for test_code in store.panels[panel_code].included_tests:
            if test_code not in test_to_panel:
                test_to_panel[test_code] = panel_code

    non_fasting_set = set(non_fasting_tests)
    order.tests = [
        OrderTest(
            order_id=order_id,
            test_code=test_code,
            sample_type=store.tests[test_code].sample_type,
            tube_type=store.tests[test_code].tube_type,
            non_fasting=(test_code in non_fasting_set),
            from_panel=test_to_panel.get(test_code),
        )
        for test_code in unique_tests
    ]

    if order.home_collection:
        phl_id = (order.phlebotomist_id or "").strip().upper()
        order.phlebotomist_id = phl_id
        date_key = order.collection_slot.strftime("%Y-%m-%d")
        visits = store.phlebotomist_visits.setdefault((phl_id, date_key), [])
        visits.append(
            (order.collection_slot, order.patient_x_km, order.patient_y_km, order_id)
        )
        visits.sort(key=lambda item: item[0])

    order.status = "CREATED"
    store.orders[order_id] = order
    return order
