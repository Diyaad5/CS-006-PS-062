"""Member 3: Sample Lifecycle, Billing, and Reporting module.

Responsibilities:
- Sample lifecycle transitions (COLLECTED -> RECEIVED -> PROCESSING -> RESULTED -> VERIFIED -> REPORTED)
- Sample rejection and 24-hour recollection / 2nd-rejection cancellation & refund (BR-06)
- Critical value doctor verification and 1-hour critical breach check (BR-07)
- Report release gating (full, STAT individual, partial on 2nd rejection) (BR-12)
- Order pricing, priority surcharges, delayed report credits, and cancellations (BR-08, BR-10, BR-11)
- Order status, TAT breach, daily capacity, and billing report generation
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from src.common.constants import (
    AFTER_COLLECTED_CANCELLATION_FEE_RATE,
    CRITICAL_REPORT_DEADLINE_HOURS,
    DELAY_TIER1_CREDIT_RATE,
    DELAY_TIER1_HOURS,
    DELAY_TIER2_CREDIT_RATE,
    DELAY_TIER2_HOURS,
    EXTRA_TUBE_FEE,
    FREE_TUBES_LIMIT,
    HOME_COLLECTION_TIER1_FEE,
    HOME_COLLECTION_TIER1_MAX_KM,
    HOME_COLLECTION_TIER2_FEE,
    HOME_COLLECTION_TIER2_MAX_KM,
    HOME_COLLECTION_WAIVER_THRESHOLD,
    MAX_REJECTIONS_BEFORE_CANCEL,
    MAX_TESTS_PER_TUBE,
    MINIMUM_TAT_HOURS,
    PRIORITY_SURCHARGE_RATES,
    RECOLLECTION_WINDOW_HOURS,
    REFERENCE_LAB_COURIER_HOURS,
    SAMPLE_STATUSES,
    TAT_MULTIPLIERS,
    VALID_REJECTION_REASONS,
    VALID_SAMPLE_TYPES,
)
from src.common.models import Lab, LabDataStore, LabTest, Order, OrderTest
from src.common.utils import round_currency, write_csv_rows

# Valid forward transitions in the primary sample lifecycle
_ALLOWED_TRANSITIONS: Dict[str, Set[str]] = {
    "PENDING": {"COLLECTED"},
    "COLLECTED": {"RECEIVED"},
    "RECEIVED": {"PROCESSING"},
    "PROCESSING": {"RESULTED"},
    "RESULTED": {"VERIFIED"},
    "VERIFIED": {"REPORTED"},
}

_PRE_PROCESSING_CANCEL_STATUSES = {"COLLECTED", "RECEIVED", "RECOLLECTION", "REJECTED_SAMPLE"}
_NO_REFUND_STATUSES = {"PROCESSING", "RESULTED", "VERIFIED", "REPORTED"}


def _get_order_and_test(store: LabDataStore, order_id: str, test_code: str) -> Tuple[Order, OrderTest]:
    """Look up an order and its matching OrderTest by normalized ID/code."""
    norm_order_id = order_id.strip()
    norm_test_code = test_code.strip().upper()
    if norm_order_id not in store.orders:
        raise ValueError(f"Unknown order_id '{order_id}'.")
    order = store.orders[norm_order_id]
    for order_test in order.tests:
        if order_test.test_code.upper() == norm_test_code:
            return order, order_test
    raise ValueError(f"Test '{test_code}' not found in order '{order_id}'.")


def _is_within_operating_window(check_time: time, lab: Lab) -> bool:
    """Return True if check_time falls inside [open_time, close_time)."""
    return lab.open_time <= check_time < lab.close_time


def _compute_effective_received_time(arrival_time: datetime, lab: Optional[Lab], priority: str) -> datetime:
    """Adjust arrival time to lab operating hours unless STAT at an L1 lab (BR-05)."""
    if lab is None:
        return arrival_time
    if priority == "STAT" and lab.tier == "L1":
        return arrival_time

    # Delegate to Member 2 if implemented; otherwise use agreed DL-05 operating-hours rule
    try:
        from src.routing_tat.routing import get_effective_received_time

        return get_effective_received_time(arrival_time, lab, priority)
    except NotImplementedError:
        pass

    t = arrival_time.time()
    if _is_within_operating_window(t, lab):
        return arrival_time
    if t < lab.open_time:
        return datetime.combine(arrival_time.date(), lab.open_time)
    return datetime.combine(arrival_time.date() + timedelta(days=1), lab.open_time)


def _compute_promised_report_time(
    collected_at: datetime,
    test: LabTest,
    assigned_lab: Lab,
    priority: str,
) -> datetime:
    """Compute promised report time per BR-04/DL-04, delegating to Member 2 when implemented."""
    try:
        from src.routing_tat.routing import calculate_promised_report_time

        return calculate_promised_report_time(collected_at, test, assigned_lab, priority)
    except NotImplementedError:
        pass

    multiplier = TAT_MULTIPLIERS[priority]
    effective_hours = max(Decimal(MINIMUM_TAT_HOURS), multiplier * Decimal(test.standard_tat_hours))
    if assigned_lab.tier == "REFERENCE":
        effective_hours += Decimal(REFERENCE_LAB_COURIER_HOURS)

    raw_time = collected_at + timedelta(hours=float(effective_hours))
    if raw_time.minute > 0 or raw_time.second > 0 or raw_time.microsecond > 0:
        return raw_time.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return raw_time.replace(second=0, microsecond=0)


def _allocate_proportional_prices(
    total_amount: Decimal,
    test_codes: List[str],
    store: LabDataStore,
) -> Dict[str, Decimal]:
    """Allocate a panel's bundled charge proportionally across its member tests (DL-06)."""
    if not test_codes:
        return {}
    catalog_total = sum((store.tests[code].price for code in test_codes), Decimal("0.00"))
    allocations: Dict[str, Decimal] = {}
    allocated_so_far = Decimal("0.00")

    for idx, code in enumerate(test_codes):
        if idx == len(test_codes) - 1:
            # Assign rounding remainder to the final test so shares sum exactly to total_amount
            allocations[code] = round_currency(total_amount - allocated_so_far)
        elif catalog_total > Decimal("0.00"):
            share = round_currency(total_amount * (store.tests[code].price / catalog_total))
            allocations[code] = share
            allocated_so_far += share
        else:
            share = round_currency(total_amount / Decimal(len(test_codes)))
            allocations[code] = share
            allocated_so_far += share

    return allocations


def _compute_tubes_and_fee_from_tests(order: Order) -> Tuple[int, Decimal]:
    """Fallback tube count & fee computation if an Order was built without orders.create_order."""
    counts: Dict[Tuple[str, str], int] = {}
    for order_test in order.tests:
        key = (order_test.sample_type, order_test.tube_type)
        counts[key] = counts.get(key, 0) + 1
    total_tubes = sum((count + MAX_TESTS_PER_TUBE - 1) // MAX_TESTS_PER_TUBE for count in counts.values())
    extra_tubes = max(0, total_tubes - FREE_TUBES_LIMIT)
    return total_tubes, round_currency(Decimal(extra_tubes) * EXTRA_TUBE_FEE)


def _recalculate_order_totals_on_refund(order: Order) -> None:
    """Keep order-level refund and cancellation totals synchronized with OrderTests."""
    order.refund_amount = round_currency(sum((t.refund_amount for t in order.tests), Decimal("0.00")))
    order.delay_credit_amount = round_currency(
        sum((t.delay_credit for t in order.tests), Decimal("0.00"))
    )


def _refresh_order_status(order: Order) -> None:
    """Update order.status based on the states of its OrderTest items."""
    if not order.tests:
        return
    statuses = [t.status for t in order.tests]
    if all(s == "CANCELLED" for s in statuses):
        order.status = "CANCELLED"
        return

    active_tests = [t for t in order.tests if t.status != "CANCELLED"]
    has_cancelled = any(t.status == "CANCELLED" for t in order.tests)
    if all(t.status == "REPORTED" for t in active_tests):
        order.status = "PARTIAL_REPORTED" if has_cancelled else "REPORTED"
    elif any(t.status == "REPORTED" for t in active_tests):
        order.status = "PARTIAL_REPORTED"
    elif any(t.status != "PENDING" for t in active_tests):
        order.status = "ACTIVE"


def calculate_order_billing(store: LabDataStore, order: Order) -> Order:
    """Compute panel/test subtotal, priority surcharges, tube/home fees, and total price (BR-08)."""
    if order.priority not in PRIORITY_SURCHARGE_RATES:
        raise ValueError(f"Invalid order priority '{order.priority}'.")

    surcharge_rate = PRIORITY_SURCHARGE_RATES[order.priority]
    surcharge_multiplier = Decimal("1.00") + surcharge_rate

    # Ensure OrderTest entries exist if an order was constructed manually in tests
    if not order.tests and order.expanded_test_codes:
        non_fasting_set = set(order.non_fasting_tests)
        order.tests = [
            OrderTest(
                order_id=order.order_id,
                test_code=code,
                sample_type=store.tests[code].sample_type,
                tube_type=store.tests[code].tube_type,
                non_fasting=(code in non_fasting_set),
            )
            for code in order.expanded_test_codes
        ]

    # Reset per-test billed_price before computing allocations
    test_billed_map: Dict[str, Decimal] = {t.test_code: Decimal("0.00") for t in order.tests}
    base_subtotal = Decimal("0.00")
    surcharged_subtotal = Decimal("0.00")

    for panel_code in order.applied_panels:
        if panel_code not in store.panels:
            raise ValueError(f"Unknown panel_code '{panel_code}' in order '{order.order_id}'.")
        panel = store.panels[panel_code]
        base_subtotal += panel.bundled_price
        panel_with_surcharge = round_currency(panel.bundled_price * surcharge_multiplier)
        surcharged_subtotal += panel_with_surcharge

        shares = _allocate_proportional_prices(panel_with_surcharge, panel.included_tests, store)
        for code, share in shares.items():
            if code in test_billed_map:
                test_billed_map[code] += share

    for test_code in order.individual_tests:
        if test_code not in store.tests:
            raise ValueError(f"Unknown test_code '{test_code}' in order '{order.order_id}'.")
        test_base = store.tests[test_code].price
        base_subtotal += test_base
        test_with_surcharge = round_currency(test_base * surcharge_multiplier)
        surcharged_subtotal += test_with_surcharge
        if test_code in test_billed_map:
            test_billed_map[test_code] += test_with_surcharge

    for order_test in order.tests:
        order_test.billed_price = round_currency(test_billed_map[order_test.test_code])

    order.subtotal_price = round_currency(base_subtotal)
    order.priority_surcharge = round_currency(surcharged_subtotal - order.subtotal_price)

    if order.total_tubes == 0 and order.tests:
        order.total_tubes, order.tube_surcharge = _compute_tubes_and_fee_from_tests(order)

    # BR-09: Home collection fee and >= Rs 2,000 waiver based on order value (with surcharge)
    if order.home_collection:
        if order.distance_km < Decimal("0"):
            raise ValueError("Home collection distance cannot be negative.")
        if order.distance_km > HOME_COLLECTION_TIER2_MAX_KM:
            raise ValueError(
                f"Home collection distance {order.distance_km} km exceeds {HOME_COLLECTION_TIER2_MAX_KM} km limit."
            )
        if surcharged_subtotal >= HOME_COLLECTION_WAIVER_THRESHOLD:
            order.home_collection_charge = Decimal("0.00")
        elif order.distance_km <= HOME_COLLECTION_TIER1_MAX_KM:
            order.home_collection_charge = HOME_COLLECTION_TIER1_FEE
        else:
            order.home_collection_charge = HOME_COLLECTION_TIER2_FEE
    else:
        order.home_collection_charge = Decimal("0.00")

    order.total_price = round_currency(
        order.subtotal_price
        + order.priority_surcharge
        + order.tube_surcharge
        + order.home_collection_charge
    )
    return order


def update_sample_status(
    store: LabDataStore,
    order_id: str,
    test_code: str,
    new_status: str,
    event_time: datetime,
    is_critical: bool = False,
) -> OrderTest:
    """Transition a sample test through lifecycle states while enforcing operating hours (BR-05)."""
    order, order_test = _get_order_and_test(store, order_id, test_code)
    target_status = new_status.strip().upper()
    if target_status not in SAMPLE_STATUSES:
        raise ValueError(f"Invalid sample status '{new_status}'.")

    current_status = order_test.status
    if current_status in {"CANCELLED", "REPORTED"}:
        raise ValueError(
            f"Cannot transition test '{order_test.test_code}' in order '{order.order_id}' "
            f"from terminal status '{current_status}'."
        )

    allowed_next = _ALLOWED_TRANSITIONS.get(current_status, set())
    if target_status not in allowed_next:
        raise ValueError(
            f"Invalid transition '{current_status}' -> '{target_status}' "
            f"for '{order.order_id}:{order_test.test_code}'."
        )

    assigned_lab: Optional[Lab] = (
        store.labs.get(order_test.assigned_lab_id) if order_test.assigned_lab_id else None
    )

    if target_status == "COLLECTED":
        order_test.collected_at = event_time
        order_test.status = "COLLECTED"
        if order_test.promised_report_time is None and assigned_lab is not None:
            master_test = store.tests.get(order_test.test_code)
            if master_test is not None:
                order_test.promised_report_time = _compute_promised_report_time(
                    event_time, master_test, assigned_lab, order.priority
                )

    elif target_status == "RECEIVED":
        effective_received = _compute_effective_received_time(event_time, assigned_lab, order.priority)
        order_test.received_at = effective_received
        order_test.status = "RECEIVED"

    elif target_status == "PROCESSING":
        if assigned_lab is not None and not _is_within_operating_window(event_time.time(), assigned_lab):
            raise ValueError(
                f"Lab '{assigned_lab.lab_id}' cannot begin PROCESSING at {event_time.time()} "
                f"outside operating hours ({assigned_lab.open_time} - {assigned_lab.close_time})."
            )
        if order_test.received_at is not None and event_time < order_test.received_at:
            raise ValueError(
                f"PROCESSING time {event_time} cannot be earlier than effective RECEIVED time "
                f"{order_test.received_at}."
            )
        order_test.processing_at = event_time
        order_test.status = "PROCESSING"

    elif target_status == "RESULTED":
        order_test.resulted_at = event_time
        order_test.is_critical = bool(is_critical)
        order_test.status = "RESULTED"

    elif target_status == "VERIFIED":
        if order_test.is_critical and not order_test.doctor_verified:
            raise ValueError(
                f"Critical result for '{order.order_id}:{order_test.test_code}' "
                "requires doctor verification before moving to VERIFIED (BR-07)."
            )
        order_test.verified_at = event_time
        order_test.status = "VERIFIED"

    elif target_status == "REPORTED":
        released = release_eligible_reports(store, order.order_id, event_time)
        if order_test not in released:
            raise ValueError(
                f"Test '{order_test.test_code}' is not yet eligible for report release under BR-12."
            )

    _refresh_order_status(order)
    return order_test


def reject_sample(
    store: LabDataStore,
    order_id: str,
    test_code: str,
    reason: str,
    rejected_at: datetime,
    patient_caused: bool = False,
) -> OrderTest:
    """Record sample rejection; allow 1st recollection or cancel+refund on 2nd rejection (BR-06)."""
    order, order_test = _get_order_and_test(store, order_id, test_code)
    norm_reason = reason.strip().upper()
    if norm_reason not in VALID_REJECTION_REASONS:
        raise ValueError(
            f"Invalid rejection reason '{reason}'. Expected one of: {', '.join(VALID_REJECTION_REASONS)}."
        )
    if order_test.status in {"PENDING", "CANCELLED", "REPORTED", "RECOLLECTION", "REJECTED_SAMPLE"}:
        raise ValueError(
            f"Cannot reject sample in status '{order_test.status}' "
            f"for '{order.order_id}:{order_test.test_code}'."
        )

    order_test.rejection_count += 1
    order_test.rejection_reason = norm_reason
    if patient_caused:
        order_test.patient_caused_recollection = True

    if order_test.rejection_count < MAX_REJECTIONS_BEFORE_CANCEL:
        order_test.status = "RECOLLECTION"
        order_test.recollection_deadline = rejected_at + timedelta(hours=RECOLLECTION_WINDOW_HOURS)
    else:
        # BR-06: Second rejection cancels affected test with full refund
        order_test.status = "CANCELLED"
        order_test.refund_amount = round_currency(order_test.billed_price)
        _recalculate_order_totals_on_refund(order)

    _refresh_order_status(order)
    return order_test


def recollect_sample(
    store: LabDataStore,
    order_id: str,
    test_code: str,
    recollected_at: datetime,
) -> OrderTest:
    """Process sample recollection within 24h and restart TAT from new collection time (BR-06)."""
    order, order_test = _get_order_and_test(store, order_id, test_code)
    if order_test.status not in {"RECOLLECTION", "REJECTED_SAMPLE"}:
        raise ValueError(
            f"Test '{order_test.test_code}' in order '{order.order_id}' is not awaiting recollection "
            f"(current status: '{order_test.status}')."
        )
    if order_test.recollection_deadline is not None and recollected_at > order_test.recollection_deadline:
        raise ValueError(
            f"Recollection at {recollected_at} missed the 24-hour deadline "
            f"({order_test.recollection_deadline})."
        )

    order_test.status = "COLLECTED"
    order_test.collected_at = recollected_at
    order_test.received_at = None
    order_test.processing_at = None
    order_test.resulted_at = None
    order_test.verified_at = None
    order_test.reported_at = None
    order_test.is_critical = False
    order_test.doctor_verified = False

    if order_test.assigned_lab_id and order_test.assigned_lab_id in store.labs:
        master_test = store.tests.get(order_test.test_code)
        if master_test is not None:
            order_test.promised_report_time = _compute_promised_report_time(
                recollected_at,
                master_test,
                store.labs[order_test.assigned_lab_id],
                order.priority,
            )

    _refresh_order_status(order)
    return order_test


def doctor_verify_critical_result(
    store: LabDataStore,
    order_id: str,
    test_code: str,
    verified_at: datetime,
) -> OrderTest:
    """Record doctor verification for a critical result before VERIFIED/REPORTED (BR-07)."""
    order, order_test = _get_order_and_test(store, order_id, test_code)
    if order_test.status != "RESULTED":
        raise ValueError(
            f"Doctor verification requires status 'RESULTED', got '{order_test.status}'."
        )
    if not order_test.is_critical:
        raise ValueError(
            f"Test '{order_test.test_code}' in order '{order.order_id}' is not marked as critical."
        )

    order_test.doctor_verified = True
    order_test.verified_at = verified_at
    order_test.status = "VERIFIED"
    _refresh_order_status(order)
    return order_test


def calculate_delay_credit(order_test: OrderTest) -> Decimal:
    """Calculate delayed report credit (10% > 2h, 50% > 24h) excluding patient/fasting faults (BR-10)."""
    if order_test.reported_at is None or order_test.promised_report_time is None:
        return Decimal("0.00")
    if order_test.non_fasting or order_test.patient_caused_recollection:
        return Decimal("0.00")

    delay = order_test.reported_at - order_test.promised_report_time
    # Exact 2-hour delay earns 0 credit ("exceeds promised by more than 2 hours")
    if delay <= timedelta(hours=DELAY_TIER1_HOURS):
        return Decimal("0.00")

    if delay <= timedelta(hours=DELAY_TIER2_HOURS):
        rate = DELAY_TIER1_CREDIT_RATE
    else:
        rate = DELAY_TIER2_CREDIT_RATE

    credit = round_currency(order_test.billed_price * rate)
    return min(credit, round_currency(order_test.billed_price))


def release_eligible_reports(
    store: LabDataStore,
    order_id: str,
    release_time: datetime,
) -> List[OrderTest]:
    """Release full, STAT-individual, or partial reports per BR-12 and check critical/TAT breaches."""
    norm_order_id = order_id.strip()
    if norm_order_id not in store.orders:
        raise ValueError(f"Unknown order_id '{order_id}'.")
    order = store.orders[norm_order_id]

    active_tests = [t for t in order.tests if t.status != "CANCELLED"]
    if not active_tests:
        return []

    eligible: List[OrderTest] = []
    if order.priority == "STAT":
        # BR-12: STAT tests are released individually as soon as each is VERIFIED
        eligible = [t for t in active_tests if t.status == "VERIFIED"]
    else:
        # Full release once all non-cancelled tests are VERIFIED (covers partial release after 2nd rejection)
        if all(t.status in {"VERIFIED", "REPORTED"} for t in active_tests):
            eligible = [t for t in active_tests if t.status == "VERIFIED"]

    for order_test in eligible:
        order_test.status = "REPORTED"
        order_test.reported_at = release_time

        if order_test.is_critical and order_test.verified_at is not None:
            if release_time - order_test.verified_at > timedelta(hours=CRITICAL_REPORT_DEADLINE_HOURS):
                order_test.critical_breach = True

        if order_test.promised_report_time is not None and release_time > order_test.promised_report_time:
            order_test.tat_breach = True

        order_test.delay_credit = calculate_delay_credit(order_test)

    _recalculate_order_totals_on_refund(order)
    _refresh_order_status(order)
    return eligible


def _refund_rate_for_status(status: str) -> Decimal:
    """Return BR-11 refund fraction based on current sample status."""
    if status == "PENDING":
        return Decimal("1.00")
    if status in _PRE_PROCESSING_CANCEL_STATUSES:
        return Decimal("1.00") - AFTER_COLLECTED_CANCELLATION_FEE_RATE
    if status in _NO_REFUND_STATUSES:
        return Decimal("0.00")
    return Decimal("0.00")


def cancel_order_or_item(
    store: LabDataStore,
    order_id: str,
    cancel_time: datetime,
    item_code: Optional[str] = None,
) -> Order:
    """Cancel an entire order or item according to BR-11 refund and all-or-nothing panel rules."""
    norm_order_id = order_id.strip()
    if norm_order_id not in store.orders:
        raise ValueError(f"Unknown order_id '{order_id}'.")
    order = store.orders[norm_order_id]

    if item_code is None:
        active_tests = [t for t in order.tests if t.status != "CANCELLED"]
        if not active_tests:
            raise ValueError(f"Order '{order.order_id}' has no active tests to cancel.")

        # If every active test is still pre-collection, full order (including fees) is refunded free
        if all(t.status == "PENDING" for t in active_tests):
            for order_test in active_tests:
                order_test.status = "CANCELLED"
                order_test.refund_amount = round_currency(order_test.billed_price)
            extra_fees = order.tube_surcharge + order.home_collection_charge
            order.refund_amount = round_currency(
                sum((t.refund_amount for t in order.tests), Decimal("0.00")) + extra_fees
            )
            order.cancellation_charge = Decimal("0.00")
            order.status = "CANCELLED"
            return order

        for order_test in active_tests:
            rate = _refund_rate_for_status(order_test.status)
            order_test.refund_amount = round_currency(order_test.billed_price * rate)
            order_test.status = "CANCELLED"

        _recalculate_order_totals_on_refund(order)
        billed_tests_total = round_currency(
            sum((t.billed_price for t in order.tests), Decimal("0.00"))
        )
        order.cancellation_charge = round_currency(billed_tests_total - order.refund_amount)
        order.status = "CANCELLED"
        return order

    # Single item cancellation (panel or standalone test)
    code = item_code.strip().upper()
    if code in order.applied_panels:
        panel = store.panels[code]
        panel_tests = set(panel.included_tests)

        # Tests still required by another remaining active panel are not cancelled in the lab
        other_panels = [p for p in order.applied_panels if p != code]
        kept_by_other_panels: Set[str] = set()
        for other_code in other_panels:
            kept_by_other_panels.update(store.panels[other_code].included_tests)

        member_order_tests = [t for t in order.tests if t.test_code in panel_tests]
        # All-or-nothing panel stage: strictest stage among active member tests governs refund
        active_members = [t for t in member_order_tests if t.status != "CANCELLED"]
        if not active_members:
            raise ValueError(f"Panel '{code}' in order '{order.order_id}' has no active tests.")

        if any(t.status in _NO_REFUND_STATUSES for t in active_members):
            refund_rate = Decimal("0.00")
        elif any(t.status in _PRE_PROCESSING_CANCEL_STATUSES for t in active_members):
            refund_rate = Decimal("1.00") - AFTER_COLLECTED_CANCELLATION_FEE_RATE
        else:
            refund_rate = Decimal("1.00")

        surcharge_mult = Decimal("1.00") + PRIORITY_SURCHARGE_RATES[order.priority]
        panel_charge = round_currency(panel.bundled_price * surcharge_mult)
        panel_refund = round_currency(panel_charge * refund_rate)

        refund_shares = _allocate_proportional_prices(
            panel_refund, [t.test_code for t in active_members], store
        )
        for order_test in active_members:
            order_test.refund_amount = round_currency(
                order_test.refund_amount + refund_shares.get(order_test.test_code, Decimal("0.00"))
            )
            if order_test.test_code not in kept_by_other_panels:
                order_test.status = "CANCELLED"

        order.applied_panels = other_panels
        _recalculate_order_totals_on_refund(order)
        order.cancellation_charge = round_currency(
            order.cancellation_charge + (panel_charge - panel_refund)
        )
        _refresh_order_status(order)
        return order

    # Check if code is a member of an active panel -> reject individual cancellation (BR-11)
    for panel_code in order.applied_panels:
        if code in store.panels[panel_code].included_tests:
            raise ValueError(
                f"Panel cancellation is all-or-nothing: cannot cancel '{code}' alone "
                f"because it belongs to panel '{panel_code}'."
            )

    _, target_test = _get_order_and_test(store, order.order_id, code)
    if target_test.status == "CANCELLED":
        raise ValueError(f"Test '{code}' in order '{order.order_id}' is already cancelled.")

    refund_rate = _refund_rate_for_status(target_test.status)
    refund = round_currency(target_test.billed_price * refund_rate)
    charge = round_currency(target_test.billed_price - refund)
    target_test.refund_amount = refund
    target_test.status = "CANCELLED"

    _recalculate_order_totals_on_refund(order)
    order.cancellation_charge = round_currency(order.cancellation_charge + charge)
    _refresh_order_status(order)
    return order


def _fmt_dt(value: Optional[datetime]) -> str:
    """Format an optional datetime consistently for CSV reports."""
    return value.strftime("%Y-%m-%d %H:%M") if value is not None else ""


def generate_order_status_report(
    store: LabDataStore,
    output_path: str | Path,
) -> Path:
    """Export current order and test lifecycle statuses to a CSV file."""
    fieldnames = [
        "order_id",
        "patient_id",
        "priority",
        "order_status",
        "test_code",
        "assigned_lab_id",
        "assigned_lab_tier",
        "status",
        "non_fasting",
        "is_critical",
        "doctor_verified",
        "rejection_count",
        "collected_at",
        "received_at",
        "processing_at",
        "resulted_at",
        "verified_at",
        "promised_report_time",
        "reported_at",
    ]
    rows: List[Dict[str, object]] = []
    for order_id in sorted(store.orders):
        order = store.orders[order_id]
        for t in order.tests:
            rows.append(
                {
                    "order_id": order.order_id,
                    "patient_id": order.patient_id,
                    "priority": order.priority,
                    "order_status": order.status,
                    "test_code": t.test_code,
                    "assigned_lab_id": t.assigned_lab_id or "",
                    "assigned_lab_tier": t.assigned_lab_tier or "",
                    "status": t.status,
                    "non_fasting": str(t.non_fasting).lower(),
                    "is_critical": str(t.is_critical).lower(),
                    "doctor_verified": str(t.doctor_verified).lower(),
                    "rejection_count": t.rejection_count,
                    "collected_at": _fmt_dt(t.collected_at),
                    "received_at": _fmt_dt(t.received_at),
                    "processing_at": _fmt_dt(t.processing_at),
                    "resulted_at": _fmt_dt(t.resulted_at),
                    "verified_at": _fmt_dt(t.verified_at),
                    "promised_report_time": _fmt_dt(t.promised_report_time),
                    "reported_at": _fmt_dt(t.reported_at),
                }
            )
    return write_csv_rows(output_path, fieldnames, rows)


def generate_tat_breach_report(
    store: LabDataStore,
    output_path: str | Path,
) -> Path:
    """Export all TAT and critical-value breaches with delay credits to a CSV file."""
    fieldnames = [
        "order_id",
        "test_code",
        "priority",
        "assigned_lab_id",
        "promised_report_time",
        "verified_at",
        "reported_at",
        "delay_hours",
        "tat_breach",
        "critical_breach",
        "non_fasting",
        "patient_caused_recollection",
        "delay_credit",
    ]
    rows: List[Dict[str, object]] = []
    for order_id in sorted(store.orders):
        order = store.orders[order_id]
        for t in order.tests:
            if not (t.tat_breach or t.critical_breach):
                continue
            delay_hours = ""
            if t.reported_at is not None and t.promised_report_time is not None:
                delta_hours = (t.reported_at - t.promised_report_time).total_seconds() / 3600.0
                delay_hours = f"{max(0.0, delta_hours):.2f}"
            rows.append(
                {
                    "order_id": order.order_id,
                    "test_code": t.test_code,
                    "priority": order.priority,
                    "assigned_lab_id": t.assigned_lab_id or "",
                    "promised_report_time": _fmt_dt(t.promised_report_time),
                    "verified_at": _fmt_dt(t.verified_at),
                    "reported_at": _fmt_dt(t.reported_at),
                    "delay_hours": delay_hours,
                    "tat_breach": str(t.tat_breach).lower(),
                    "critical_breach": str(t.critical_breach).lower(),
                    "non_fasting": str(t.non_fasting).lower(),
                    "patient_caused_recollection": str(t.patient_caused_recollection).lower(),
                    "delay_credit": f"{t.delay_credit:.2f}",
                }
            )
    return write_csv_rows(output_path, fieldnames, rows)


def generate_daily_capacity_report(
    store: LabDataStore,
    target_date: datetime,
    output_path: str | Path,
) -> Path:
    """Export daily lab capacity utilization for a given date to a CSV file."""
    date_str = target_date.strftime("%Y-%m-%d")
    fieldnames = [
        "date",
        "lab_id",
        "lab_name",
        "tier",
        "sample_type",
        "daily_limit",
        "used",
        "remaining",
    ]
    rows: List[Dict[str, object]] = []
    for lab_id in sorted(store.labs):
        lab = store.labs[lab_id]
        for sample_type in VALID_SAMPLE_TYPES:
            limit = lab.daily_capacity.get(sample_type, 0)
            used = store.lab_usage.get((lab_id, date_str, sample_type), 0)
            remaining = max(0, limit - used)
            rows.append(
                {
                    "date": date_str,
                    "lab_id": lab.lab_id,
                    "lab_name": lab.lab_name,
                    "tier": lab.tier,
                    "sample_type": sample_type,
                    "daily_limit": limit,
                    "used": used,
                    "remaining": remaining,
                }
            )
    return write_csv_rows(output_path, fieldnames, rows)


def generate_billing_report(
    store: LabDataStore,
    output_path: str | Path,
) -> Path:
    """Export order billing, surcharges, credits, and refunds to a CSV file."""
    fieldnames = [
        "order_id",
        "patient_id",
        "priority",
        "order_status",
        "applied_panels",
        "individual_tests",
        "total_tubes",
        "subtotal_price",
        "priority_surcharge",
        "tube_surcharge",
        "home_collection_charge",
        "total_price",
        "delay_credit_amount",
        "refund_amount",
        "cancellation_charge",
        "net_payable",
    ]
    rows: List[Dict[str, object]] = []
    for order_id in sorted(store.orders):
        order = store.orders[order_id]
        net_payable = max(
            Decimal("0.00"),
            round_currency(order.total_price - order.delay_credit_amount - order.refund_amount),
        )
        rows.append(
            {
                "order_id": order.order_id,
                "patient_id": order.patient_id,
                "priority": order.priority,
                "order_status": order.status,
                "applied_panels": "|".join(order.applied_panels),
                "individual_tests": "|".join(order.individual_tests),
                "total_tubes": order.total_tubes,
                "subtotal_price": f"{order.subtotal_price:.2f}",
                "priority_surcharge": f"{order.priority_surcharge:.2f}",
                "tube_surcharge": f"{order.tube_surcharge:.2f}",
                "home_collection_charge": f"{order.home_collection_charge:.2f}",
                "total_price": f"{order.total_price:.2f}",
                "delay_credit_amount": f"{order.delay_credit_amount:.2f}",
                "refund_amount": f"{order.refund_amount:.2f}",
                "cancellation_charge": f"{order.cancellation_charge:.2f}",
                "net_payable": f"{net_payable:.2f}",
            }
        )
    return write_csv_rows(output_path, fieldnames, rows)
