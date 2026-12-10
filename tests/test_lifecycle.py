"""Unit tests for Member 3: Sample Lifecycle, Billing, and Reporting module."""

import csv
import tempfile
import unittest
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path

from src.common.constants import PRIORITY_SURCHARGE_RATES
from src.common.models import Lab, LabDataStore, Order
from src.lifecycle_billing.lifecycle import (
    calculate_delay_credit,
    calculate_order_billing,
    cancel_order_or_item,
    doctor_verify_critical_result,
    generate_billing_report,
    generate_daily_capacity_report,
    generate_order_status_report,
    generate_tat_breach_report,
    recollect_sample,
    reject_sample,
    release_eligible_reports,
    update_sample_status,
)
from src.order_management.orders import (
    create_order,
    load_panels_from_csv,
    load_phlebotomists_from_csv,
    load_tests_from_csv,
)


def _build_test_store() -> LabDataStore:
    """Create a populated store using synthetic CSV templates plus synthetic labs."""
    store = LabDataStore()
    sample_dir = Path("data/sample")
    load_tests_from_csv(store, sample_dir / "tests.csv")
    load_panels_from_csv(store, sample_dir / "panels.csv")
    load_phlebotomists_from_csv(store, sample_dir / "phlebotomists.csv")

    store.labs["LAB_L1_CENTRAL"] = Lab(
        lab_id="LAB_L1_CENTRAL",
        lab_name="Central L1 Diagnostics",
        tier="L1",
        open_time=time(7, 0),
        close_time=time(21, 0),
        daily_capacity={"BLOOD": 50, "URINE": 30, "SWAB": 15, "TISSUE": 0},
        courier_cutoff_time=time(14, 0),
    )
    store.labs["LAB_L2_METRO"] = Lab(
        lab_id="LAB_L2_METRO",
        lab_name="Metro L2 Regional Lab",
        tier="L2",
        open_time=time(7, 0),
        close_time=time(22, 0),
        daily_capacity={"BLOOD": 80, "URINE": 50, "SWAB": 40, "TISSUE": 10},
        courier_cutoff_time=time(16, 0),
    )
    store.labs["LAB_REF_NAT"] = Lab(
        lab_id="LAB_REF_NAT",
        lab_name="National Reference Lab",
        tier="REFERENCE",
        open_time=time(6, 0),
        close_time=time(23, 0),
        daily_capacity={"BLOOD": 200, "URINE": 100, "SWAB": 100, "TISSUE": 50},
        courier_cutoff_time=None,
    )
    return store


class TestBillingRules(unittest.TestCase):
    """Tests for BR-08, BR-09, and BR-02 billing behavior."""

    def setUp(self) -> None:
        self.store = _build_test_store()

    def test_priority_surcharge_rates(self) -> None:
        self.assertEqual(PRIORITY_SURCHARGE_RATES["ROUTINE"], Decimal("0.00"))
        self.assertEqual(PRIORITY_SURCHARGE_RATES["URGENT"], Decimal("0.50"))
        self.assertEqual(PRIORITY_SURCHARGE_RATES["STAT"], Decimal("1.00"))

    def test_overlapping_panels_plus_member_test_and_waiver_at_exact_2000(self) -> None:
        # BASIC_HEALTH (650) + METABOLIC_PRO (1350) = 2000.00 -> CBC duplicate not charged
        # Exact Rs 2,000 order value waives Rs 200 home collection fee at 10 km
        order = create_order(
            self.store,
            Order(
                order_id="BILL_OVERLAP",
                patient_id="P1",
                patient_name="Meera",
                ordered_codes=["BASIC_HEALTH", "METABOLIC_PRO", "CBC"],
                priority="ROUTINE",
                home_collection=True,
                collection_slot=datetime(2026, 12, 10, 8, 0),
                last_meal_time=datetime(2026, 12, 9, 19, 0),  # 13h >= 12h
                distance_km=Decimal("10.0"),
                phlebotomist_id="PHL_01",
            ),
        )
        billed = calculate_order_billing(self.store, order)
        self.assertEqual(billed.subtotal_price, Decimal("2000.00"))
        self.assertEqual(billed.priority_surcharge, Decimal("0.00"))
        self.assertEqual(billed.tube_surcharge, Decimal("100.00"))  # 4 distinct tube groups -> 2 extra tubes
        self.assertEqual(billed.home_collection_charge, Decimal("0.00"))
        self.assertEqual(billed.total_price, Decimal("2100.00"))
        # Shared tests across both panels are only executed once (5 OrderTests, sum = 2000.00)
        self.assertEqual(len(billed.tests), 5)
        self.assertEqual(sum(t.billed_price for t in billed.tests), Decimal("2000.00"))

    def test_urgent_surcharge_and_home_fee_below_2000(self) -> None:
        # CBC (350) + URINE_RE (200) = 550; URGENT +50% = 275 -> 825 < 2000; 15 km -> Rs 400
        order = create_order(
            self.store,
            Order(
                order_id="BILL_URGENT",
                patient_id="P2",
                patient_name="Arjun",
                ordered_codes=["CBC", "URINE_RE"],
                priority="URGENT",
                home_collection=True,
                collection_slot=datetime(2026, 12, 10, 8, 30),
                distance_km=Decimal("15.0"),
                phlebotomist_id="PHL_01",
            ),
        )
        billed = calculate_order_billing(self.store, order)
        self.assertEqual(billed.subtotal_price, Decimal("550.00"))
        self.assertEqual(billed.priority_surcharge, Decimal("275.00"))
        self.assertEqual(billed.home_collection_charge, Decimal("400.00"))
        self.assertEqual(billed.total_price, Decimal("1225.00"))


class TestLifecycleAndClinicalRules(unittest.TestCase):
    """Tests for BR-05, BR-06, BR-07, BR-10, BR-11, and BR-12."""

    def setUp(self) -> None:
        self.store = _build_test_store()

    def _create_routine_two_test_order(
        self, order_id: str = "ORD_100", fasting_waiver: bool = False
    ) -> Order:
        last_meal = (
            datetime(2026, 12, 10, 4, 0) if fasting_waiver else datetime(2026, 12, 9, 20, 0)
        )
        order = create_order(
            self.store,
            Order(
                order_id=order_id,
                patient_id="P10",
                patient_name="Kiran",
                ordered_codes=["CBC", "FBS"],
                priority="ROUTINE",
                home_collection=False,
                collection_slot=datetime(2026, 12, 10, 8, 0),
                last_meal_time=last_meal,
                fasting_waiver=fasting_waiver,
            ),
        )
        for t in order.tests:
            t.assigned_lab_id = "LAB_L1_CENTRAL"
            t.assigned_lab_tier = "L1"
        return calculate_order_billing(self.store, order)

    def test_operating_hours_received_adjustment_and_stat_l1_24x7(self) -> None:
        order = self._create_routine_two_test_order("ORD_HOURS")
        # Arrives at 06:30 before LAB_L1_CENTRAL opens (07:00) -> effective received is 07:00
        update_sample_status(self.store, "ORD_HOURS", "CBC", "COLLECTED", datetime(2026, 12, 10, 6, 15))
        cbc = update_sample_status(
            self.store, "ORD_HOURS", "CBC", "RECEIVED", datetime(2026, 12, 10, 6, 30)
        )
        self.assertEqual(cbc.received_at, datetime(2026, 12, 10, 7, 0))

        # Cannot begin PROCESSING before 07:00
        with self.assertRaises(ValueError):
            update_sample_status(
                self.store, "ORD_HOURS", "CBC", "PROCESSING", datetime(2026, 12, 10, 6, 45)
            )

        # Arriving 1 minute before closing (20:59) is accepted immediately
        update_sample_status(self.store, "ORD_HOURS", "FBS", "COLLECTED", datetime(2026, 12, 10, 20, 30))
        fbs = update_sample_status(
            self.store, "ORD_HOURS", "FBS", "RECEIVED", datetime(2026, 12, 10, 20, 59)
        )
        self.assertEqual(fbs.received_at, datetime(2026, 12, 10, 20, 59))

        # STAT sample at L1 lab accepted 24x7 (22:30)
        stat_order = create_order(
            self.store,
            Order(
                order_id="ORD_STAT_24X7",
                patient_id="P11",
                patient_name="Riya",
                ordered_codes=["CBC"],
                priority="STAT",
                collection_slot=datetime(2026, 12, 10, 22, 15),
            ),
        )
        stat_order.tests[0].assigned_lab_id = "LAB_L1_CENTRAL"
        stat_order.tests[0].assigned_lab_tier = "L1"
        update_sample_status(
            self.store, "ORD_STAT_24X7", "CBC", "COLLECTED", datetime(2026, 12, 10, 22, 15)
        )
        stat_cbc = update_sample_status(
            self.store, "ORD_STAT_24X7", "CBC", "RECEIVED", datetime(2026, 12, 10, 22, 30)
        )
        self.assertEqual(stat_cbc.received_at, datetime(2026, 12, 10, 22, 30))

    def test_critical_value_requires_doctor_verify_and_1h_sla(self) -> None:
        order = self._create_routine_two_test_order("ORD_CRIT")
        for code in ("CBC", "FBS"):
            update_sample_status(self.store, "ORD_CRIT", code, "COLLECTED", datetime(2026, 12, 10, 8, 0))
            update_sample_status(self.store, "ORD_CRIT", code, "RECEIVED", datetime(2026, 12, 10, 8, 15))
            update_sample_status(
                self.store, "ORD_CRIT", code, "PROCESSING", datetime(2026, 12, 10, 8, 30)
            )

        # CBC is critical; FBS is normal
        update_sample_status(
            self.store, "ORD_CRIT", "CBC", "RESULTED", datetime(2026, 12, 10, 9, 0), is_critical=True
        )
        update_sample_status(
            self.store, "ORD_CRIT", "FBS", "RESULTED", datetime(2026, 12, 10, 9, 0), is_critical=False
        )
        update_sample_status(self.store, "ORD_CRIT", "FBS", "VERIFIED", datetime(2026, 12, 10, 9, 10))

        # Direct VERIFIED without doctor verification must fail
        with self.assertRaises(ValueError):
            update_sample_status(
                self.store, "ORD_CRIT", "CBC", "VERIFIED", datetime(2026, 12, 10, 9, 10)
            )

        # Doctor verifies CBC at 09:15; released at 10:20 (> 1h) -> critical_breach even before promised 12:00
        doctor_verify_critical_result(self.store, "ORD_CRIT", "CBC", datetime(2026, 12, 10, 9, 15))
        released = release_eligible_reports(self.store, "ORD_CRIT", datetime(2026, 12, 10, 10, 20))
        self.assertEqual(len(released), 2)
        cbc_item = next(t for t in order.tests if t.test_code == "CBC")
        self.assertTrue(cbc_item.critical_breach)
        self.assertFalse(cbc_item.tat_breach)

    def test_rejection_recollection_and_second_rejection_partial_release(self) -> None:
        order = self._create_routine_two_test_order("ORD_REJ")
        for code in ("CBC", "FBS"):
            update_sample_status(self.store, "ORD_REJ", code, "COLLECTED", datetime(2026, 12, 10, 8, 0))
            update_sample_status(self.store, "ORD_REJ", code, "RECEIVED", datetime(2026, 12, 10, 8, 15))

        # Verify CBC; leave FBS waiting
        update_sample_status(self.store, "ORD_REJ", "CBC", "PROCESSING", datetime(2026, 12, 10, 8, 30))
        update_sample_status(self.store, "ORD_REJ", "CBC", "RESULTED", datetime(2026, 12, 10, 9, 30))
        update_sample_status(self.store, "ORD_REJ", "CBC", "VERIFIED", datetime(2026, 12, 10, 9, 45))

        # Routine order holds CBC while FBS is not yet VERIFIED
        self.assertEqual(release_eligible_reports(self.store, "ORD_REJ", datetime(2026, 12, 10, 10, 0)), [])

        # 1st rejection on FBS -> RECOLLECTION within 24h
        fbs = reject_sample(self.store, "ORD_REJ", "FBS", "HAEMOLYSED", datetime(2026, 12, 10, 9, 0))
        self.assertEqual(fbs.status, "RECOLLECTION")
        self.assertEqual(fbs.rejection_count, 1)

        # Recollect at 11:00 restarts TAT clock (3h FBS -> promised 14:00)
        recollect_sample(self.store, "ORD_REJ", "FBS", datetime(2026, 12, 10, 11, 0))
        self.assertEqual(fbs.status, "COLLECTED")
        self.assertEqual(fbs.promised_report_time, datetime(2026, 12, 10, 14, 0))

        # 2nd rejection on FBS -> cancelled with full refund (Rs 180) + partial release of CBC
        reject_sample(self.store, "ORD_REJ", "FBS", "CLOTTED", datetime(2026, 12, 10, 11, 30))
        self.assertEqual(fbs.status, "CANCELLED")
        self.assertEqual(fbs.refund_amount, Decimal("180.00"))
        self.assertEqual(order.refund_amount, Decimal("180.00"))

        released = release_eligible_reports(self.store, "ORD_REJ", datetime(2026, 12, 10, 11, 35))
        self.assertEqual([t.test_code for t in released], ["CBC"])
        self.assertEqual(order.status, "PARTIAL_REPORTED")

    def test_stat_individual_release(self) -> None:
        order = create_order(
            self.store,
            Order(
                order_id="ORD_STAT_REL",
                patient_id="P12",
                patient_name="Sonia",
                ordered_codes=["CBC", "LFT"],
                priority="STAT",
                collection_slot=datetime(2026, 12, 10, 8, 0),
            ),
        )
        calculate_order_billing(self.store, order)
        for code in ("CBC", "LFT"):
            update_sample_status(
                self.store, "ORD_STAT_REL", code, "COLLECTED", datetime(2026, 12, 10, 8, 0)
            )
            update_sample_status(
                self.store, "ORD_STAT_REL", code, "RECEIVED", datetime(2026, 12, 10, 8, 10)
            )
            update_sample_status(
                self.store, "ORD_STAT_REL", code, "PROCESSING", datetime(2026, 12, 10, 8, 20)
            )

        update_sample_status(
            self.store, "ORD_STAT_REL", "CBC", "RESULTED", datetime(2026, 12, 10, 8, 45)
        )
        update_sample_status(
            self.store, "ORD_STAT_REL", "CBC", "VERIFIED", datetime(2026, 12, 10, 8, 50)
        )

        released = release_eligible_reports(self.store, "ORD_STAT_REL", datetime(2026, 12, 10, 9, 0))
        self.assertEqual([t.test_code for t in released], ["CBC"])
        self.assertEqual(order.status, "PARTIAL_REPORTED")

    def test_delay_credit_exact_two_hour_boundary_and_waivers(self) -> None:
        order = self._create_routine_two_test_order("ORD_DELAY")
        cbc = next(t for t in order.tests if t.test_code == "CBC")
        cbc.promised_report_time = datetime(2026, 12, 10, 12, 0)

        # Exact 2 hours delay -> Rs 0.00
        cbc.reported_at = datetime(2026, 12, 10, 14, 0)
        self.assertEqual(calculate_delay_credit(cbc), Decimal("0.00"))

        # 2h 01m delay -> 10% of 350.00 = 35.00
        cbc.reported_at = datetime(2026, 12, 10, 14, 1)
        self.assertEqual(calculate_delay_credit(cbc), Decimal("35.00"))

        # > 24h delay -> 50% of 350.00 = 175.00
        cbc.reported_at = datetime(2026, 12, 11, 13, 0)
        self.assertEqual(calculate_delay_credit(cbc), Decimal("175.00"))

        # Non-fasting or patient recollection disqualifies credit
        cbc.non_fasting = True
        self.assertEqual(calculate_delay_credit(cbc), Decimal("0.00"))
        cbc.non_fasting = False
        cbc.patient_caused_recollection = True
        self.assertEqual(calculate_delay_credit(cbc), Decimal("0.00"))

    def test_cancellation_stages_and_all_or_nothing_panel(self) -> None:
        # 1. Free cancellation before COLLECTED
        order_pending = self._create_routine_two_test_order("ORD_CAN_1")
        cancel_order_or_item(self.store, "ORD_CAN_1", datetime(2026, 12, 10, 7, 30))
        self.assertEqual(order_pending.status, "CANCELLED")
        self.assertEqual(order_pending.cancellation_charge, Decimal("0.00"))
        self.assertEqual(order_pending.refund_amount, Decimal("530.00"))

        # 2. Panel order: cannot cancel single member test; after COLLECTED -> 50% charge
        panel_order = create_order(
            self.store,
            Order(
                order_id="ORD_CAN_PANEL",
                patient_id="P13",
                patient_name="Vikram",
                ordered_codes=["BASIC_HEALTH"],
                collection_slot=datetime(2026, 12, 10, 8, 0),
                last_meal_time=datetime(2026, 12, 9, 22, 0),
            ),
        )
        calculate_order_billing(self.store, panel_order)
        update_sample_status(
            self.store, "ORD_CAN_PANEL", "CBC", "COLLECTED", datetime(2026, 12, 10, 8, 0)
        )

        with self.assertRaises(ValueError):
            cancel_order_or_item(
                self.store, "ORD_CAN_PANEL", datetime(2026, 12, 10, 8, 10), item_code="CBC"
            )

        cancel_order_or_item(
            self.store, "ORD_CAN_PANEL", datetime(2026, 12, 10, 8, 15), item_code="BASIC_HEALTH"
        )
        self.assertEqual(panel_order.status, "CANCELLED")
        self.assertEqual(panel_order.cancellation_charge, Decimal("325.00"))
        self.assertEqual(panel_order.refund_amount, Decimal("325.00"))

        # 3. After PROCESSING -> no refund
        order_proc = self._create_routine_two_test_order("ORD_CAN_PROC")
        update_sample_status(
            self.store, "ORD_CAN_PROC", "CBC", "COLLECTED", datetime(2026, 12, 10, 8, 0)
        )
        update_sample_status(
            self.store, "ORD_CAN_PROC", "CBC", "RECEIVED", datetime(2026, 12, 10, 8, 10)
        )
        update_sample_status(
            self.store, "ORD_CAN_PROC", "CBC", "PROCESSING", datetime(2026, 12, 10, 8, 20)
        )
        cancel_order_or_item(
            self.store, "ORD_CAN_PROC", datetime(2026, 12, 10, 8, 30), item_code="CBC"
        )
        cbc_proc = next(t for t in order_proc.tests if t.test_code == "CBC")
        self.assertEqual(cbc_proc.refund_amount, Decimal("0.00"))
        self.assertEqual(order_proc.cancellation_charge, Decimal("350.00"))


class TestCsvReports(unittest.TestCase):
    """Tests for Member 3 CSV report generation."""

    def setUp(self) -> None:
        self.store = _build_test_store()

    def test_generate_all_four_reports(self) -> None:
        order = create_order(
            self.store,
            Order(
                order_id="ORD_REP",
                patient_id="P20",
                patient_name="Anita",
                ordered_codes=["CBC"],
                priority="ROUTINE",
                collection_slot=datetime(2026, 12, 10, 8, 0),
            ),
        )
        order.tests[0].assigned_lab_id = "LAB_L1_CENTRAL"
        order.tests[0].assigned_lab_tier = "L1"
        self.store.lab_usage[("LAB_L1_CENTRAL", "2026-12-10", "BLOOD")] = 1
        calculate_order_billing(self.store, order)

        update_sample_status(self.store, "ORD_REP", "CBC", "COLLECTED", datetime(2026, 12, 10, 8, 0))
        update_sample_status(self.store, "ORD_REP", "CBC", "RECEIVED", datetime(2026, 12, 10, 8, 15))
        update_sample_status(self.store, "ORD_REP", "CBC", "PROCESSING", datetime(2026, 12, 10, 8, 30))
        update_sample_status(self.store, "ORD_REP", "CBC", "RESULTED", datetime(2026, 12, 10, 9, 30))
        update_sample_status(self.store, "ORD_REP", "CBC", "VERIFIED", datetime(2026, 12, 10, 10, 0))
        # Promised is 12:00; release at 15:00 -> 3h late (TAT breach + 10% credit)
        release_eligible_reports(self.store, "ORD_REP", datetime(2026, 12, 10, 15, 0))

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            status_path = generate_order_status_report(self.store, tmp / "order_status.csv")
            breach_path = generate_tat_breach_report(self.store, tmp / "tat_breach.csv")
            cap_path = generate_daily_capacity_report(
                self.store, datetime(2026, 12, 10), tmp / "capacity.csv"
            )
            bill_path = generate_billing_report(self.store, tmp / "billing.csv")

            for p in (status_path, breach_path, cap_path, bill_path):
                self.assertTrue(p.exists())

            with breach_path.open("r", encoding="utf-8", newline="") as handle:
                breach_rows = list(csv.DictReader(handle))
            self.assertEqual(len(breach_rows), 1)
            self.assertEqual(breach_rows[0]["delay_credit"], "35.00")

            with bill_path.open("r", encoding="utf-8", newline="") as handle:
                bill_rows = list(csv.DictReader(handle))
            self.assertEqual(bill_rows[0]["net_payable"], "315.00")

            with cap_path.open("r", encoding="utf-8", newline="") as handle:
                cap_rows = list(csv.DictReader(handle))
            l1_blood = next(
                r for r in cap_rows if r["lab_id"] == "LAB_L1_CENTRAL" and r["sample_type"] == "BLOOD"
            )
            self.assertEqual(l1_blood["used"], "1")
            self.assertEqual(l1_blood["remaining"], "49")


if __name__ == "__main__":
    unittest.main()
