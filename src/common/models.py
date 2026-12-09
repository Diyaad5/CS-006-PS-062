"""Shared dataclasses and state container used across all three team modules."""

from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from typing import Dict, List, Optional, Tuple


@dataclass
class LabTest:
    """Represents a single diagnostic test from master data."""

    test_code: str
    test_name: str
    sample_type: str  # BLOOD, URINE, SWAB, or TISSUE
    tube_type: str
    fasting_hours: int
    standard_tat_hours: int
    lab_tier: str  # L1, L2, or REFERENCE
    price: Decimal


@dataclass
class Panel:
    """Represents a bundled test panel from master data."""

    panel_code: str
    panel_name: str
    included_tests: List[str]
    bundled_price: Decimal


@dataclass
class Lab:
    """Represents a diagnostic lab facility with operating hours and daily capacities."""

    lab_id: str
    lab_name: str
    tier: str  # L1, L2, or REFERENCE
    open_time: time
    close_time: time
    daily_capacity: Dict[str, int]  # sample_type -> max daily tests
    courier_cutoff_time: Optional[time] = None


@dataclass
class Phlebotomist:
    """Represents a phlebotomist available for sample collection slots."""

    phlebotomist_id: str
    name: str
    available_slots: List[str]  # e.g. ["07:00", "07:30", "08:00"]


@dataclass
class OrderTest:
    """Tracks one deduplicated test inside an order through routing, lifecycle, and billing."""

    order_id: str
    test_code: str
    sample_type: str
    tube_type: str
    assigned_lab_id: Optional[str] = None
    assigned_lab_tier: Optional[str] = None
    status: str = "PENDING"
    non_fasting: bool = False
    billed_price: Decimal = Decimal("0.00")
    from_panel: Optional[str] = None
    collected_at: Optional[datetime] = None
    received_at: Optional[datetime] = None
    processing_at: Optional[datetime] = None
    resulted_at: Optional[datetime] = None
    verified_at: Optional[datetime] = None
    reported_at: Optional[datetime] = None
    promised_report_time: Optional[datetime] = None
    rejection_count: int = 0
    rejection_reason: Optional[str] = None
    recollection_deadline: Optional[datetime] = None
    patient_caused_recollection: bool = False
    is_critical: bool = False
    doctor_verified: bool = False
    critical_breach: bool = False
    tat_breach: bool = False
    delay_credit: Decimal = Decimal("0.00")
    refund_amount: Decimal = Decimal("0.00")


@dataclass
class Order:
    """Represents a patient diagnostic order and its derived validation/billing state."""

    order_id: str
    patient_id: str
    patient_name: str
    ordered_codes: List[str]  # Requested test codes and/or panel codes
    priority: str = "ROUTINE"  # ROUTINE, URGENT, or STAT
    home_collection: bool = False
    collection_slot: Optional[datetime] = None
    last_meal_time: Optional[datetime] = None
    fasting_waiver: bool = False
    distance_km: Decimal = Decimal("0")
    patient_x_km: Decimal = Decimal("0")
    patient_y_km: Decimal = Decimal("0")
    phlebotomist_id: Optional[str] = None

    # Populated during order processing and billing
    status: str = "CREATED"
    expanded_test_codes: List[str] = field(default_factory=list)
    applied_panels: List[str] = field(default_factory=list)
    individual_tests: List[str] = field(default_factory=list)
    non_fasting_tests: List[str] = field(default_factory=list)
    total_tubes: int = 0
    tube_surcharge: Decimal = Decimal("0.00")
    home_collection_charge: Decimal = Decimal("0.00")
    subtotal_price: Decimal = Decimal("0.00")
    priority_surcharge: Decimal = Decimal("0.00")
    total_price: Decimal = Decimal("0.00")
    delay_credit_amount: Decimal = Decimal("0.00")
    refund_amount: Decimal = Decimal("0.00")
    cancellation_charge: Decimal = Decimal("0.00")
    created_at: Optional[datetime] = None
    tests: List[OrderTest] = field(default_factory=list)


@dataclass
class LabDataStore:
    """In-memory store holding master data, orders, and daily lab capacity usage."""

    tests: Dict[str, LabTest] = field(default_factory=dict)
    panels: Dict[str, Panel] = field(default_factory=dict)
    labs: Dict[str, Lab] = field(default_factory=dict)
    phlebotomists: Dict[str, Phlebotomist] = field(default_factory=dict)
    orders: Dict[str, Order] = field(default_factory=dict)
    # Keyed by (lab_id, YYYY-MM-DD, sample_type) -> number of assigned tests
    lab_usage: Dict[Tuple[str, str, str], int] = field(default_factory=dict)
    # Keyed by (phlebotomist_id, YYYY-MM-DD) -> ordered list of (slot_dt, x_km, y_km, order_id)
    phlebotomist_visits: Dict[Tuple[str, str], List[Tuple[datetime, Decimal, Decimal, str]]] = field(
        default_factory=dict
    )
