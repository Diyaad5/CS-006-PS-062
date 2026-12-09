"""Unit tests for Member 1: Order Management module."""

import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from src.common.models import LabDataStore, LabTest, Order, Phlebotomist
from src.order_management.orders import (
    calculate_tubes_and_fee,
    create_order,
    expand_and_deduplicate_items,
    load_panels_from_csv,
    load_phlebotomists_from_csv,
    load_tests_from_csv,
    register_phlebotomist,
    register_test,
    validate_and_price_home_collection,
    validate_fasting,
)


def build_sample_store() -> LabDataStore:
    """Load the synthetic sample CSV data into a fresh LabDataStore."""
    store = LabDataStore()
    sample_dir = Path("data/sample")
    load_tests_from_csv(store, sample_dir / "tests.csv")
    load_panels_from_csv(store, sample_dir / "panels.csv")
    load_phlebotomists_from_csv(store, sample_dir / "phlebotomists.csv")
    return store


class TestCsvLoadingAndRegistration(unittest.TestCase):
    """Tests for CSV loading and master-data validation."""

    def test_load_sample_csvs(self) -> None:
        store = build_sample_store()
        self.assertEqual(len(store.tests), 7)
        self.assertEqual(len(store.panels), 2)
        self.assertEqual(len(store.phlebotomists), 2)
        self.assertEqual(store.tests["CBC"].price, Decimal("350.00"))
        self.assertEqual(store.panels["BASIC_HEALTH"].included_tests, ["CBC", "FBS", "URINE_RE"])

    def test_load_invalid_test_csv_raises_clear_error(self) -> None:
        store = LabDataStore()
        with tempfile.TemporaryDirectory() as tmp_dir:
            bad_csv = Path(tmp_dir) / "bad_tests.csv"
            bad_csv.write_text(
                "test_code,test_name,sample_type,tube_type,fasting_hours,standard_tat_hours,lab_tier,price\n"
                "T1,Bad Sample,PLASMA,EDTA,0,4,L1,100.00\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError) as ctx:
                load_tests_from_csv(store, bad_csv)
            self.assertIn("sample_type", str(ctx.exception))

    def test_register_phlebotomist_requires_30_min_slots(self) -> None:
        store = LabDataStore()
        with self.assertRaises(ValueError):
            register_phlebotomist(
                store,
                Phlebotomist(
                    phlebotomist_id="PHL_BAD",
                    name="Bad Slot",
                    available_slots=["08:15"],
                ),
            )


class TestPanelExpansionAndDuplicates(unittest.TestCase):
    """Tests for BR-08 panel expansion and duplicate test removal."""

    def setUp(self) -> None:
        self.store = build_sample_store()

    def test_auto_panel_match_when_all_member_tests_ordered(self) -> None:
        unique_tests, panels, individuals = expand_and_deduplicate_items(
            self.store, ["CBC", "FBS", "URINE_RE"]
        )
        self.assertEqual(panels, ["BASIC_HEALTH"])
        self.assertEqual(individuals, [])
        self.assertEqual(set(unique_tests), {"CBC", "FBS", "URINE_RE"})

    def test_panel_plus_member_test_removes_duplicate(self) -> None:
        unique_tests, panels, individuals = expand_and_deduplicate_items(
            self.store, ["BASIC_HEALTH", "CBC", "LIPID"]
        )
        self.assertEqual(panels, ["BASIC_HEALTH"])
        self.assertEqual(individuals, ["LIPID"])
        self.assertEqual(unique_tests, ["CBC", "FBS", "URINE_RE", "LIPID"])

    def test_overlapping_panels_and_duplicate_member_test(self) -> None:
        # Edge case 6: Panel + individual member test + overlapping panel
        unique_tests, panels, individuals = expand_and_deduplicate_items(
            self.store, ["BASIC_HEALTH", "CBC", "METABOLIC_PRO"]
        )
        self.assertEqual(panels, ["BASIC_HEALTH", "METABOLIC_PRO"])
        self.assertEqual(individuals, [])
        # FBS is shared by both panels but appears only once for processing
        self.assertEqual(unique_tests, ["CBC", "FBS", "URINE_RE", "LIPID", "LFT"])
        self.assertEqual(len(unique_tests), 5)


class TestFastingValidation(unittest.TestCase):
    """Tests for BR-01 fasting validation and waivers."""

    def setUp(self) -> None:
        self.store = build_sample_store()

    def test_fasting_exact_boundary_is_valid(self) -> None:
        # LIPID requires 12 hours; exactly 12 hours elapsed must pass
        last_meal = datetime(2026, 12, 9, 20, 0)
        collection = datetime(2026, 12, 10, 8, 0)
        status, non_fasting = validate_fasting(
            self.store, ["CBC", "FBS", "LIPID"], collection, last_meal, fasting_waiver=False
        )
        self.assertEqual(status, "OK")
        self.assertEqual(non_fasting, [])

    def test_insufficient_fasting_returns_needs_reschedule(self) -> None:
        last_meal = datetime(2026, 12, 9, 22, 0)
        collection = datetime(2026, 12, 10, 8, 0)  # 10h elapsed < 12h required for LIPID
        status, non_fasting = validate_fasting(
            self.store, ["FBS", "LIPID"], collection, last_meal, fasting_waiver=False
        )
        self.assertEqual(status, "NEEDS_RESCHEDULE")
        self.assertEqual(non_fasting, [])

    def test_fasting_waiver_marks_only_affected_tests_non_fasting(self) -> None:
        last_meal = datetime(2026, 12, 9, 22, 0)
        collection = datetime(2026, 12, 10, 8, 0)  # 10h elapsed: FBS (8h) OK, LIPID (12h) affected
        status, non_fasting = validate_fasting(
            self.store, ["CBC", "FBS", "LIPID"], collection, last_meal, fasting_waiver=True
        )
        self.assertEqual(status, "OK")
        self.assertEqual(non_fasting, ["LIPID"])


class TestTubeCalculation(unittest.TestCase):
    """Tests for BR-02 tube sharing and extra tube fees."""

    def setUp(self) -> None:
        self.store = build_sample_store()
        for idx in range(1, 6):
            register_test(
                self.store,
                LabTest(
                    test_code=f"EDTA_{idx}",
                    test_name=f"EDTA Test {idx}",
                    sample_type="BLOOD",
                    tube_type="EDTA",
                    fasting_hours=0,
                    standard_tat_hours=4,
                    lab_tier="L1",
                    price=Decimal("100.00"),
                ),
            )

    def test_four_tests_share_one_tube_and_fifth_requires_second_tube(self) -> None:
        tubes_4, fee_4, groups_4 = calculate_tubes_and_fee(
            self.store, ["EDTA_1", "EDTA_2", "EDTA_3", "EDTA_4"]
        )
        self.assertEqual(tubes_4, 1)
        self.assertEqual(groups_4[("BLOOD", "EDTA")], 1)
        self.assertEqual(fee_4, Decimal("0.00"))

        # Edge case 2: Fifth test in same group forces a 2nd tube
        tubes_5, fee_5, groups_5 = calculate_tubes_and_fee(
            self.store, ["EDTA_1", "EDTA_2", "EDTA_3", "EDTA_4", "EDTA_5"]
        )
        self.assertEqual(tubes_5, 2)
        self.assertEqual(groups_5[("BLOOD", "EDTA")], 2)
        self.assertEqual(fee_5, Decimal("0.00"))

    def test_fifth_test_beyond_two_total_tubes_charges_50(self) -> None:
        # URINE_RE (1) + CULTURE_SWAB (1) + 4 EDTA (1) = 3 tubes -> ₹50
        # Adding 5th EDTA makes 2 EDTA tubes -> 4 total tubes -> ₹100
        tubes, fee, _ = calculate_tubes_and_fee(
            self.store,
            ["URINE_RE", "CULTURE_SWAB", "EDTA_1", "EDTA_2", "EDTA_3", "EDTA_4", "EDTA_5"],
        )
        self.assertEqual(tubes, 4)
        self.assertEqual(fee, Decimal("100.00"))

    def test_same_sample_different_tube_types_do_not_share_tube(self) -> None:
        # CBC (BLOOD/EDTA), FBS (BLOOD/FLUORIDE), LIPID (BLOOD/PLAIN) -> 3 separate tubes -> ₹50
        tubes, fee, groups = calculate_tubes_and_fee(self.store, ["CBC", "FBS", "LIPID"])
        self.assertEqual(tubes, 3)
        self.assertEqual(len(groups), 3)
        self.assertEqual(fee, Decimal("50.00"))


class TestHomeCollectionAndOrders(unittest.TestCase):
    """Tests for BR-09 home collection rules and full order creation."""

    def setUp(self) -> None:
        self.store = build_sample_store()

    def _make_home_order(
        self,
        order_id: str,
        distance_km: Decimal,
        slot_hour: int = 8,
        slot_minute: int = 0,
        x_km: Decimal = Decimal("0"),
        y_km: Decimal = Decimal("0"),
        ordered_codes=None,
    ) -> Order:
        return Order(
            order_id=order_id,
            patient_id="PAT_1",
            patient_name="Test Patient",
            ordered_codes=ordered_codes or ["CBC"],
            priority="ROUTINE",
            home_collection=True,
            collection_slot=datetime(2026, 12, 10, slot_hour, slot_minute),
            last_meal_time=datetime(2026, 12, 9, 18, 0),
            distance_km=distance_km,
            patient_x_km=x_km,
            patient_y_km=y_km,
            phlebotomist_id="PHL_01",
        )

    def test_home_collection_distance_boundaries(self) -> None:
        # Exactly 10 km -> ₹200
        ok_10, fee_10, _ = validate_and_price_home_collection(
            self.store, self._make_home_order("O_10", Decimal("10.0")), Decimal("350.00")
        )
        self.assertTrue(ok_10)
        self.assertEqual(fee_10, Decimal("200.00"))

        # Above 10 km and exactly 25 km -> ₹400
        ok_25, fee_25, _ = validate_and_price_home_collection(
            self.store, self._make_home_order("O_25", Decimal("25.0")), Decimal("350.00")
        )
        self.assertTrue(ok_25)
        self.assertEqual(fee_25, Decimal("400.00"))

        # Beyond 25 km -> unavailable
        ok_26, fee_26, msg = validate_and_price_home_collection(
            self.store, self._make_home_order("O_26", Decimal("25.1")), Decimal("350.00")
        )
        self.assertFalse(ok_26)
        self.assertEqual(fee_26, Decimal("0.00"))
        self.assertIn("25", msg)

    def test_home_collection_waived_at_exact_2000_rupees(self) -> None:
        # BASIC_HEALTH (650) + METABOLIC_PRO (1350) = exactly ₹2,000
        order = self._make_home_order(
            "O_WAIVE",
            Decimal("15.0"),
            ordered_codes=["BASIC_HEALTH", "METABOLIC_PRO"],
        )
        created = create_order(self.store, order)
        self.assertEqual(created.status, "CREATED")
        self.assertEqual(created.home_collection_charge, Decimal("0.00"))
        self.assertEqual(len(created.tests), 5)

    def test_phlebotomist_max_eight_visits_and_consecutive_distance(self) -> None:
        # Book 8 valid visits for PHL_01 (07:00..10:30), each 1 km apart
        slots = [
            (7, 0), (7, 30), (8, 0), (8, 30),
            (9, 0), (9, 30), (10, 0), (10, 30),
        ]
        for idx, (hr, mn) in enumerate(slots):
            order = self._make_home_order(
                f"ORD_V{idx + 1}",
                Decimal("5.0"),
                slot_hour=hr,
                slot_minute=mn,
                x_km=Decimal(str(idx)),
                y_km=Decimal("0"),
            )
            create_order(self.store, order)

        # Register extra slot on PHL_01 to verify 8-visit daily cap blocks a 9th visit
        register_phlebotomist(
            self.store,
            Phlebotomist(
                phlebotomist_id="PHL_01",
                name="Asha Nair (Synthetic)",
                available_slots=[
                    "07:00", "07:30", "08:00", "08:30",
                    "09:00", "09:30", "10:00", "10:30", "11:00",
                ],
            ),
        )
        ninth_order = self._make_home_order("ORD_V9", Decimal("5.0"), slot_hour=11, slot_minute=0)
        with self.assertRaises(ValueError) as ctx:
            create_order(self.store, ninth_order)
        self.assertIn("maximum of 8 visits", str(ctx.exception))

        # Consecutive visit distance check on PHL_02: 6-8-10 right triangle == 10 km passes, > 10 km fails
        create_order(
            self.store,
            Order(
                order_id="PHL2_1",
                patient_id="P1",
                patient_name="Patient 1",
                ordered_codes=["CBC"],
                home_collection=True,
                collection_slot=datetime(2026, 12, 10, 7, 30),
                distance_km=Decimal("5.0"),
                patient_x_km=Decimal("0"),
                patient_y_km=Decimal("0"),
                phlebotomist_id="PHL_02",
            ),
        )
        # Exactly 10 km straight-line distance (6, 8) -> allowed
        create_order(
            self.store,
            Order(
                order_id="PHL2_2",
                patient_id="P2",
                patient_name="Patient 2",
                ordered_codes=["CBC"],
                home_collection=True,
                collection_slot=datetime(2026, 12, 10, 8, 0),
                distance_km=Decimal("5.0"),
                patient_x_km=Decimal("6"),
                patient_y_km=Decimal("8"),
                phlebotomist_id="PHL_02",
            ),
        )
        # > 10 km from (6, 8) -> rejected
        with self.assertRaises(ValueError) as dist_ctx:
            create_order(
                self.store,
                Order(
                    order_id="PHL2_3",
                    patient_id="P3",
                    patient_name="Patient 3",
                    ordered_codes=["CBC"],
                    home_collection=True,
                    collection_slot=datetime(2026, 12, 10, 8, 30),
                    distance_km=Decimal("5.0"),
                    patient_x_km=Decimal("17"),
                    patient_y_km=Decimal("8"),
                    phlebotomist_id="PHL_02",
                ),
            )
        self.assertIn("10 km limit", str(dist_ctx.exception))

    def test_invalid_orders_raise_clear_errors(self) -> None:
        # Invalid priority
        with self.assertRaises(ValueError):
            create_order(
                self.store,
                Order(
                    order_id="BAD_1",
                    patient_id="P1",
                    patient_name="Patient",
                    ordered_codes=["CBC"],
                    priority="EXPRESS",
                    collection_slot=datetime(2026, 12, 10, 9, 0),
                ),
            )
        # Unknown test code
        with self.assertRaises(ValueError):
            create_order(
                self.store,
                Order(
                    order_id="BAD_2",
                    patient_id="P1",
                    patient_name="Patient",
                    ordered_codes=["NON_EXISTENT"],
                    collection_slot=datetime(2026, 12, 10, 9, 0),
                ),
            )
        # Order exceeding 25 km home collection
        with self.assertRaises(ValueError):
            create_order(
                self.store,
                self._make_home_order("BAD_3", Decimal("30.0")),
            )

    def test_create_order_needs_reschedule_does_not_reserve_phlebotomist_slot(self) -> None:
        order = Order(
            order_id="RESCHED_1",
            patient_id="P1",
            patient_name="Patient",
            ordered_codes=["LIPID"],
            home_collection=True,
            collection_slot=datetime(2026, 12, 10, 8, 0),
            last_meal_time=datetime(2026, 12, 10, 2, 0),  # 6h < 12h required
            fasting_waiver=False,
            distance_km=Decimal("5.0"),
            phlebotomist_id="PHL_01",
        )
        result = create_order(self.store, order)
        self.assertEqual(result.status, "NEEDS_RESCHEDULE")
        self.assertEqual(len(self.store.phlebotomist_visits.get(("PHL_01", "2026-12-10"), [])), 0)

    def test_create_order_with_fasting_waiver_sets_order_test_flags(self) -> None:
        order = Order(
            order_id="WAIVER_1",
            patient_id="P1",
            patient_name="Patient",
            ordered_codes=["CBC", "FBS", "LIPID"],
            home_collection=False,
            collection_slot=datetime(2026, 12, 10, 8, 0),
            last_meal_time=datetime(2026, 12, 9, 22, 0),  # 10h elapsed: FBS (8h) OK, LIPID (12h) flagged
            fasting_waiver=True,
        )
        created = create_order(self.store, order)
        self.assertEqual(created.status, "CREATED")
        self.assertEqual(created.non_fasting_tests, ["LIPID"])
        non_fasting_by_code = {item.test_code: item.non_fasting for item in created.tests}
        self.assertFalse(non_fasting_by_code["CBC"])
        self.assertFalse(non_fasting_by_code["FBS"])
        self.assertTrue(non_fasting_by_code["LIPID"])

    def test_home_collection_not_waived_below_2000(self) -> None:
        # BASIC_HEALTH (650) + LIPID (650) = ₹1,300 < ₹2,000 -> ₹400 fee for 15 km
        order = self._make_home_order(
            "O_NOWAIVE",
            Decimal("15.0"),
            ordered_codes=["BASIC_HEALTH", "LIPID"],
        )
        created = create_order(self.store, order)
        self.assertEqual(created.home_collection_charge, Decimal("400.00"))

    def test_double_booking_and_out_of_order_consecutive_visits(self) -> None:
        # Book 07:30 at (0, 0) and 08:30 at (12, 0) for PHL_02
        create_order(
            self.store,
            Order(
                order_id="SEQ_1",
                patient_id="P1",
                patient_name="Patient 1",
                ordered_codes=["CBC"],
                home_collection=True,
                collection_slot=datetime(2026, 12, 10, 7, 30),
                distance_km=Decimal("5.0"),
                patient_x_km=Decimal("0"),
                patient_y_km=Decimal("0"),
                phlebotomist_id="PHL_02",
            ),
        )
        # Double-booking 07:30 must fail and not mutate orders/visits
        with self.assertRaises(ValueError) as dup_ctx:
            create_order(
                self.store,
                Order(
                    order_id="SEQ_DUP",
                    patient_id="P2",
                    patient_name="Patient 2",
                    ordered_codes=["CBC"],
                    home_collection=True,
                    collection_slot=datetime(2026, 12, 10, 7, 30),
                    distance_km=Decimal("5.0"),
                    patient_x_km=Decimal("1"),
                    patient_y_km=Decimal("0"),
                    phlebotomist_id="PHL_02",
                ),
            )
        self.assertIn("already has visit", str(dup_ctx.exception))
        self.assertNotIn("SEQ_DUP", self.store.orders)
        self.assertEqual(len(self.store.phlebotomist_visits[("PHL_02", "2026-12-10")]), 1)

        # Book 08:30 at (8, 0) -> 8 km from (0, 0), allowed
        create_order(
            self.store,
            Order(
                order_id="SEQ_3",
                patient_id="P3",
                patient_name="Patient 3",
                ordered_codes=["CBC"],
                home_collection=True,
                collection_slot=datetime(2026, 12, 10, 8, 30),
                distance_km=Decimal("5.0"),
                patient_x_km=Decimal("8"),
                patient_y_km=Decimal("0"),
                phlebotomist_id="PHL_02",
            ),
        )
        # Out-of-order middle visit at 08:00 placed at (15, 0) violates 10 km to 07:30 (0, 0) -> rejected
        with self.assertRaises(ValueError):
            create_order(
                self.store,
                Order(
                    order_id="SEQ_MID_BAD",
                    patient_id="P4",
                    patient_name="Patient 4",
                    ordered_codes=["CBC"],
                    home_collection=True,
                    collection_slot=datetime(2026, 12, 10, 8, 0),
                    distance_km=Decimal("5.0"),
                    patient_x_km=Decimal("15"),
                    patient_y_km=Decimal("0"),
                    phlebotomist_id="PHL_02",
                ),
            )
        self.assertNotIn("SEQ_MID_BAD", self.store.orders)
        self.assertEqual(len(self.store.phlebotomist_visits[("PHL_02", "2026-12-10")]), 2)

        # Out-of-order middle visit at 08:00 placed at (4, 0) is 4 km from both -> allowed
        create_order(
            self.store,
            Order(
                order_id="SEQ_MID_OK",
                patient_id="P5",
                patient_name="Patient 5",
                ordered_codes=["CBC"],
                home_collection=True,
                collection_slot=datetime(2026, 12, 10, 8, 0),
                distance_km=Decimal("5.0"),
                patient_x_km=Decimal("4"),
                patient_y_km=Decimal("0"),
                phlebotomist_id="PHL_02",
            ),
        )
        ordered_ids = [v[3] for v in self.store.phlebotomist_visits[("PHL_02", "2026-12-10")]]
        self.assertEqual(ordered_ids, ["SEQ_1", "SEQ_MID_OK", "SEQ_3"])


if __name__ == "__main__":
    unittest.main()
