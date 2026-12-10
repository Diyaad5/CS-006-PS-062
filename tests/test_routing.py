"""Unit tests for Member 2: Lab Routing and TAT module."""

import tempfile
import unittest
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path

from src.common.models import Lab, LabDataStore, LabTest, Order
from src.order_management.orders import (
    create_order,
    load_panels_from_csv,
    load_phlebotomists_from_csv,
    load_tests_from_csv,
)
from src.routing_tat.routing import (
    calculate_courier_dispatch_time,
    calculate_promised_report_time,
    get_daily_lab_capacity_summary,
    get_effective_received_time,
    get_remaining_capacity,
    is_within_operating_hours,
    load_labs_from_csv,
    register_lab,
    route_order_tests,
    route_test_to_lab,
)


def build_routing_store() -> LabDataStore:
    """Load all synthetic sample master data including labs."""
    store = LabDataStore()
    sample_dir = Path("data/sample")
    load_tests_from_csv(store, sample_dir / "tests.csv")
    load_panels_from_csv(store, sample_dir / "panels.csv")
    load_phlebotomists_from_csv(store, sample_dir / "phlebotomists.csv")
    load_labs_from_csv(store, sample_dir / "labs.csv")
    return store


class TestLabLoadingAndCapacity(unittest.TestCase):
    """Tests for lab loading, registration validation, and daily capacity tracking."""

    def test_load_sample_labs_csv(self) -> None:
        store = build_routing_store()
        self.assertEqual(len(store.labs), 3)
        l1 = store.labs["LAB_L1_CENTRAL"]
        self.assertEqual(l1.tier, "L1")
        self.assertEqual(l1.open_time, time(7, 0))
        self.assertEqual(l1.close_time, time(21, 0))
        self.assertEqual(l1.courier_cutoff_time, time(14, 0))
        self.assertEqual(l1.daily_capacity["BLOOD"], 50)
        self.assertEqual(l1.daily_capacity["TISSUE"], 0)
        self.assertIsNone(store.labs["LAB_REF_NAT"].courier_cutoff_time)

    def test_register_lab_validation_errors(self) -> None:
        store = LabDataStore()
        with self.assertRaises(ValueError):
            register_lab(
                store,
                Lab(
                    lab_id="BAD_TIER",
                    lab_name="Invalid Tier",
                    tier="L4",
                    open_time=time(8, 0),
                    close_time=time(18, 0),
                    daily_capacity={"BLOOD": 10},
                ),
            )
        with self.assertRaises(ValueError):
            register_lab(
                store,
                Lab(
                    lab_id="BAD_CAP",
                    lab_name="Negative Cap",
                    tier="L1",
                    open_time=time(8, 0),
                    close_time=time(18, 0),
                    daily_capacity={"BLOOD": -1},
                ),
            )
        with self.assertRaises(ValueError):
            register_lab(
                store,
                Lab(
                    lab_id="BAD_HOURS",
                    lab_name="Bad Hours",
                    tier="L1",
                    open_time=time(20, 0),
                    close_time=time(8, 0),
                    daily_capacity={"BLOOD": 5},
                ),
            )

    def test_load_labs_missing_columns_raises(self) -> None:
        store = LabDataStore()
        with tempfile.TemporaryDirectory() as tmp_dir:
            bad_csv = Path(tmp_dir) / "labs.csv"
            bad_csv.write_text("lab_id,lab_name\nL1,Test\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_labs_from_csv(store, bad_csv)

    def test_capacity_summary_and_date_isolation(self) -> None:
        store = build_routing_store()
        day1 = datetime(2026, 12, 10, 9, 0)
        day2 = datetime(2026, 12, 11, 9, 0)
        store.lab_usage[("LAB_L1_CENTRAL", "2026-12-10", "BLOOD")] = 12

        self.assertEqual(get_remaining_capacity(store, "LAB_L1_CENTRAL", day1, "BLOOD"), 38)
        self.assertEqual(get_remaining_capacity(store, "LAB_L1_CENTRAL", day2, "BLOOD"), 50)

        summary = get_daily_lab_capacity_summary(store, day1)
        self.assertEqual(
            summary["LAB_L1_CENTRAL"]["BLOOD"],
            {"limit": 50, "used": 12, "remaining": 38},
        )


class TestTierRoutingAndSpillover(unittest.TestCase):
    """Tests for BR-03 tier-based routing and capacity spillover."""

    def test_routes_to_lowest_capable_tier_and_spills_over(self) -> None:
        store = build_routing_store()
        day = datetime(2026, 12, 10, 10, 0)
        cbc = store.tests["CBC"]  # L1 blood test

        # Initially routes to L1
        self.assertEqual(route_test_to_lab(store, cbc, day, "ROUTINE").lab_id, "LAB_L1_CENTRAL")

        # Exhaust L1 BLOOD capacity -> spills over to L2
        store.lab_usage[("LAB_L1_CENTRAL", "2026-12-10", "BLOOD")] = 50
        self.assertEqual(route_test_to_lab(store, cbc, day, "ROUTINE").lab_id, "LAB_L2_METRO")

        # Exhaust L2 BLOOD capacity -> spills over to REFERENCE
        store.lab_usage[("LAB_L2_METRO", "2026-12-10", "BLOOD")] = 80
        self.assertEqual(route_test_to_lab(store, cbc, day, "ROUTINE").lab_id, "LAB_REF_NAT")

        # Exhaust REFERENCE BLOOD capacity -> raises clear error
        store.lab_usage[("LAB_REF_NAT", "2026-12-10", "BLOOD")] = 200
        with self.assertRaises(ValueError):
            route_test_to_lab(store, cbc, day, "ROUTINE")

    def test_higher_tier_test_skips_lower_tier_labs(self) -> None:
        store = build_routing_store()
        day = datetime(2026, 12, 10, 10, 0)
        lft = store.tests["LFT"]  # L2 blood test
        biopsy = store.tests["BIOPSY"]  # REFERENCE tissue test

        self.assertEqual(route_test_to_lab(store, lft, day, "URGENT").lab_id, "LAB_L2_METRO")
        self.assertEqual(route_test_to_lab(store, biopsy, day, "STAT").lab_id, "LAB_REF_NAT")

    def test_route_order_tests_rolls_back_capacity_on_failure(self) -> None:
        store = build_routing_store()
        day = datetime(2026, 12, 10, 10, 0)
        # Exhaust TISSUE capacity at REFERENCE so BIOPSY fails while CBC would have succeeded
        store.lab_usage[("LAB_REF_NAT", "2026-12-10", "TISSUE")] = 50

        order = create_order(
            store,
            Order(
                order_id="ORD_ROLLBACK",
                patient_id="PAT_1",
                patient_name="Test Patient",
                ordered_codes=["CBC", "BIOPSY"],
                priority="ROUTINE",
                collection_slot=day,
            ),
        )
        with self.assertRaises(ValueError):
            route_order_tests(store, order)

        # CBC reservation must have been rolled back
        self.assertEqual(get_remaining_capacity(store, "LAB_L1_CENTRAL", day, "BLOOD"), 50)
        self.assertIsNone(order.tests[0].assigned_lab_id)


class TestCourierCutoffAndOperatingHours(unittest.TestCase):
    """Tests for DL-03 courier cut-off and BR-05 / DL-05 operating hours & L1 STAT 24x7."""

    def test_courier_cutoff_exact_boundary_and_after(self) -> None:
        store = build_routing_store()
        l1 = store.labs["LAB_L1_CENTRAL"]  # cutoff 14:00
        l2 = store.labs["LAB_L2_METRO"]
        ref = store.labs["LAB_REF_NAT"]

        # Exactly at 14:00 -> same-day dispatch
        at_cutoff = datetime(2026, 12, 10, 14, 0)
        self.assertEqual(
            calculate_courier_dispatch_time(at_cutoff, l1, l2),
            datetime(2026, 12, 10, 14, 0),
        )

        # 1 minute after 14:00 -> next day's courier dispatch
        after_cutoff = datetime(2026, 12, 10, 14, 1)
        self.assertEqual(
            calculate_courier_dispatch_time(after_cutoff, l1, ref),
            datetime(2026, 12, 11, 14, 0),
        )

        # Same lab needs no courier dispatch
        self.assertEqual(calculate_courier_dispatch_time(after_cutoff, l1, l1), after_cutoff)

    def test_operating_hours_boundaries(self) -> None:
        store = build_routing_store()
        l1 = store.labs["LAB_L1_CENTRAL"]  # 07:00 - 21:00

        self.assertTrue(is_within_operating_hours(datetime(2026, 12, 10, 7, 0), l1))
        self.assertTrue(is_within_operating_hours(datetime(2026, 12, 10, 20, 59), l1))
        self.assertFalse(is_within_operating_hours(datetime(2026, 12, 10, 21, 0), l1))
        self.assertFalse(is_within_operating_hours(datetime(2026, 12, 10, 6, 59), l1))

    def test_stat_24x7_at_l1_only(self) -> None:
        store = build_routing_store()
        l1 = store.labs["LAB_L1_CENTRAL"]  # 07:00 - 21:00
        l2 = store.labs["LAB_L2_METRO"]  # 07:00 - 22:00

        late_night = datetime(2026, 12, 10, 22, 15)
        early_morning = datetime(2026, 12, 10, 5, 30)

        # STAT at L1 is accepted immediately 24x7
        self.assertEqual(get_effective_received_time(late_night, l1, "STAT"), late_night)
        self.assertEqual(get_effective_received_time(early_morning, l1, "STAT"), early_morning)

        # ROUTINE/URGENT at L1 wait until next opening
        self.assertEqual(
            get_effective_received_time(late_night, l1, "ROUTINE"),
            datetime(2026, 12, 11, 7, 0),
        )
        self.assertEqual(
            get_effective_received_time(early_morning, l1, "URGENT"),
            datetime(2026, 12, 10, 7, 0),
        )

        # STAT at L2 (non-L1) is NOT 24x7 and waits for next opening
        self.assertEqual(
            get_effective_received_time(late_night, l2, "STAT"),
            datetime(2026, 12, 11, 7, 0),
        )


class TestPromisedTatAndIntegration(unittest.TestCase):
    """Tests for BR-04 / DL-04 TAT calculation and full Member 1 + Member 2 flow."""

    def test_priority_multipliers_minimum_2h_reference_courier_and_rounding(self) -> None:
        store = build_routing_store()
        l1 = store.labs["LAB_L1_CENTRAL"]
        ref = store.labs["LAB_REF_NAT"]
        cbc = store.tests["CBC"]  # standard_tat_hours = 4
        lipid = store.tests["LIPID"]  # standard_tat_hours = 6
        biopsy = store.tests["BIOPSY"]  # standard_tat_hours = 48

        # STAT on 4h test -> 4 * 0.25 = 1h -> min 2h rule -> 09:00 + 2h = 11:00 (exact hour kept)
        self.assertEqual(
            calculate_promised_report_time(datetime(2026, 12, 10, 9, 0), cbc, l1, "STAT"),
            datetime(2026, 12, 10, 11, 0),
        )

        # URGENT on 6h test -> 6 * 0.5 = 3h; collected 09:01 -> raw 12:01 -> rounded up to 13:00
        self.assertEqual(
            calculate_promised_report_time(datetime(2026, 12, 10, 9, 1), lipid, l1, "URGENT"),
            datetime(2026, 12, 10, 13, 0),
        )

        # ROUTINE on 6h test -> 6 * 1.0 = 6h
        self.assertEqual(
            calculate_promised_report_time(datetime(2026, 12, 10, 9, 0), lipid, l1, "ROUTINE"),
            datetime(2026, 12, 10, 15, 0),
        )

        # STAT on 48h REFERENCE test -> 48 * 0.25 = 12h + 24h courier = 36h; 22:15 + 36h = 10:15 -> 11:00
        self.assertEqual(
            calculate_promised_report_time(datetime(2026, 12, 10, 22, 15), biopsy, ref, "STAT"),
            datetime(2026, 12, 12, 11, 0),
        )

    def test_end_to_end_order_creation_and_routing(self) -> None:
        store = build_routing_store()
        order = create_order(
            store,
            Order(
                order_id="ORD_E2E",
                patient_id="PAT_102",
                patient_name="Arjun Patel",
                ordered_codes=["CBC", "BIOPSY"],
                priority="STAT",
                home_collection=False,
                collection_slot=datetime(2026, 12, 10, 22, 15),
                distance_km=Decimal("0"),
            ),
        )
        routed = route_order_tests(store, order)

        tests_by_code = {t.test_code: t for t in routed.tests}
        self.assertEqual(tests_by_code["CBC"].assigned_lab_id, "LAB_L1_CENTRAL")
        self.assertEqual(tests_by_code["CBC"].assigned_lab_tier, "L1")
        self.assertEqual(
            tests_by_code["CBC"].promised_report_time,
            datetime(2026, 12, 11, 1, 0),
        )

        self.assertEqual(tests_by_code["BIOPSY"].assigned_lab_id, "LAB_REF_NAT")
        self.assertEqual(tests_by_code["BIOPSY"].assigned_lab_tier, "REFERENCE")
        self.assertEqual(
            tests_by_code["BIOPSY"].promised_report_time,
            datetime(2026, 12, 12, 11, 0),
        )
        self.assertEqual(
            get_remaining_capacity(store, "LAB_L1_CENTRAL", datetime(2026, 12, 10, 22, 15), "BLOOD"),
            49,
        )
        self.assertEqual(
            get_remaining_capacity(store, "LAB_REF_NAT", datetime(2026, 12, 10, 22, 15), "TISSUE"),
            49,
        )


if __name__ == "__main__":
    unittest.main()
