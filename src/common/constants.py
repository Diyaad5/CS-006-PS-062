"""Shared constants and business-rule thresholds for CS-006-PS-062."""

from decimal import Decimal

# Sample types allowed across tests, labs, and capacity tracking
VALID_SAMPLE_TYPES = ("BLOOD", "URINE", "SWAB", "TISSUE")

# Lab tiers ordered from lowest to highest capability/escalation
LAB_TIERS = ("L1", "L2", "REFERENCE")
TIER_ORDER = {"L1": 1, "L2": 2, "REFERENCE": 3}

# Order priority levels
VALID_PRIORITIES = ("ROUTINE", "URGENT", "STAT")

# Sample lifecycle statuses (BR-06, BR-07, BR-12)
SAMPLE_STATUSES = (
    "PENDING",
    "COLLECTED",
    "RECEIVED",
    "PROCESSING",
    "RESULTED",
    "VERIFIED",
    "REPORTED",
    "REJECTED_SAMPLE",
    "RECOLLECTION",
    "CANCELLED",
)

# Order-level statuses
ORDER_STATUSES = (
    "CREATED",
    "NEEDS_RESCHEDULE",
    "ACTIVE",
    "PARTIAL_REPORTED",
    "REPORTED",
    "CANCELLED",
)

# BR-02: Tube sharing rules
MAX_TESTS_PER_TUBE = 4
FREE_TUBES_LIMIT = 2
EXTRA_TUBE_FEE = Decimal("50.00")

# BR-04: TAT multipliers and courier/minimum rules
TAT_MULTIPLIERS = {
    "ROUTINE": Decimal("1.0"),
    "URGENT": Decimal("0.5"),
    "STAT": Decimal("0.25"),
}
MINIMUM_TAT_HOURS = 2
REFERENCE_LAB_COURIER_HOURS = 24

# BR-06: Sample rejection and recollection rules
VALID_REJECTION_REASONS = ("HAEMOLYSED", "CLOTTED", "INSUFFICIENT")
RECOLLECTION_WINDOW_HOURS = 24
MAX_REJECTIONS_BEFORE_CANCEL = 2

# BR-07: Critical value verification deadline after VERIFIED
CRITICAL_REPORT_DEADLINE_HOURS = 1

# BR-08: Priority surcharge rates
PRIORITY_SURCHARGE_RATES = {
    "ROUTINE": Decimal("0.00"),
    "URGENT": Decimal("0.50"),
    "STAT": Decimal("1.00"),
}

# BR-09: Home collection rules
HOME_COLLECTION_TIER1_MAX_KM = Decimal("10")
HOME_COLLECTION_TIER2_MAX_KM = Decimal("25")
HOME_COLLECTION_TIER1_FEE = Decimal("200.00")
HOME_COLLECTION_TIER2_FEE = Decimal("400.00")
HOME_COLLECTION_WAIVER_THRESHOLD = Decimal("2000.00")
PHLEBOTOMIST_SLOT_MINUTES = 30
MAX_HOME_VISITS_PER_DAY = 8
MAX_CONSECUTIVE_VISIT_DISTANCE_KM = Decimal("10")

# BR-10: Delayed report credit thresholds
DELAY_TIER1_HOURS = 2
DELAY_TIER2_HOURS = 24
DELAY_TIER1_CREDIT_RATE = Decimal("0.10")
DELAY_TIER2_CREDIT_RATE = Decimal("0.50")

# BR-11: Cancellation fee rate after COLLECTED (before PROCESSING)
AFTER_COLLECTED_CANCELLATION_FEE_RATE = Decimal("0.50")

# Default directories relative to repository root
DEFAULT_INPUT_DIR = "data/input"
DEFAULT_SAMPLE_DIR = "data/sample"
DEFAULT_OUTPUT_DIR = "outputs"
