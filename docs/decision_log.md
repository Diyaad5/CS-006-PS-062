# Decision Log (`CS-006-PS-062`)

This document records explicit design interpretations for potentially ambiguous requirements across BR-01 through BR-12 so all three team members implement consistent logic.

---

## DL-01: Fasting Validation Exact Boundary & Missing Last Meal (BR-01)
- **Rule:** Collection must happen at least `max(fasting_hours)` hours after `last_meal_time`.
- **Decision:**
  - Exact boundary: `collection_slot - last_meal_time >= timedelta(hours=required_fasting_hours)` is **valid** (allowed).
  - If `required_fasting_hours > 0` and `last_meal_time` is missing (`None`), return `NEEDS_RESCHEDULE` unless `fasting_waiver` is `True`.
  - When `fasting_waiver` is `True`, only individual tests whose own `fasting_hours > elapsed_hours` (or missing meal time with `fasting_hours > 0`) are marked `NON_FASTING`.

## DL-02: Tube Sharing Across Deduplicated Tests (BR-02 & BR-08)
- **Rule:** Same `sample_type` and `tube_type` share a tube (max 4 tests per tube); ₹50 for every tube beyond the 2nd tube.
- **Decision:**
  - Tube calculation runs **after** panel expansion and duplicate test removal, so shared tests across overlapping panels are counted once.
  - Tubes needed for a `(sample_type, tube_type)` group of size `n` is `ceil(n / 4)`.
  - The 2-free-tubes limit is **global across the entire order** (sum of tubes across all `(sample_type, tube_type)` groups), not per tube group.
  - Surcharge = `Decimal("50.00") * max(0, total_tubes - 2)`.

## DL-03: Collection Exactly at Courier Cut-Off (BR-03)
- **Rule:** "Samples collected after the courier cut-off are dispatched the following day."
- **Decision:**
  - "After the courier cut-off" is interpreted strictly as `collected_at.time() > courier_cutoff_time`.
  - Therefore, a sample collected **exactly at** `courier_cutoff_time` (`==`) makes **today's** courier dispatch (same-day dispatch), while `00:01` or `1` second after cut-off waits until the next day's courier dispatch.
  - Note: Courier cut-off applies when a sample must be sent from a lower-tier collection/source lab to a higher-tier lab (e.g., L1 -> L2 or L1/L2 -> REFERENCE).

## DL-04: Promised Report Time Rounding & TAT Calculation (BR-04)
- **Rule:** `ROUTINE = 1.0 × standard TAT`, `URGENT = 0.5 × standard TAT`, `STAT = 0.25 × standard TAT`, min 2 hours, `REFERENCE` adds 24 hours for courier, promised report time rounded up to the next hour, TAT starts at `COLLECTED`.
- **Decision:**
  - Effective TAT hours = `max(2.0, multiplier * standard_tat_hours)` + (`24.0` if `assigned_lab.tier == "REFERENCE"` else `0.0`).
  - Raw promised time = `collected_at + timedelta(hours=effective_tat_hours)`.
  - Next-hour ceiling rule: If `raw_promised_time` has non-zero minutes, seconds, or microseconds, advance to the start of the next whole hour (e.g., `11:01` -> `12:00`). If it already lands exactly on the hour (`11:00:00`), keep `11:00:00`.

## DL-05: Sample Received Outside / 1 Minute Before Operating Hours (BR-05)
- **Rule:** Processing only during operating hours; received outside operating hours becomes `RECEIVED` at next lab opening; STAT accepted 24×7 at L1 labs only.
- **Decision:**
  - Operating window is `[open_time, close_time)`.
  - If a sample arrives **1 minute before closing** (e.g., `20:59` when `close_time` is `21:00`), it is inside operating hours and becomes `RECEIVED` immediately at `20:59`.
  - If a sample arrives at or after `close_time` (or before `open_time`), and it is **not** a `STAT` sample at an `L1` lab, `received_at` is set to the next `open_time`.
  - `PROCESSING` can only begin when `open_time <= event_time.time() < close_time`.

## DL-06: Panel Matching, Overlapping Panels & Refund Allocation (BR-08, BR-11, BR-06)
- **Rule:** Apply panel price when all tests of a panel are ordered; deduplicate member tests ordered alongside a panel; charge both overlapping panels while processing shared tests once; panel cancellation is all-or-nothing.
- **Decision:**
  - When explicit panels or full-panel sets of tests are ordered, apply bundled panel pricing and remove redundant individual member charges.
  - Auto-matching of panels from individually ordered tests evaluates remaining individual tests not already covered by an explicitly ordered panel (greedy largest-panel match), preventing unintended double-charging of a shared test.
  - For overlapping panels (e.g., `BASIC_HEALTH` + `METABOLIC_PRO` sharing `FBS`), both panels are billed, and `FBS` is processed/routed/tubed **only once**.
  - Member 1 stores `order.applied_panels`, `order.individual_tests`, `order.expanded_test_codes`, and `OrderTest.from_panel` so Member 3 can compute final billing without re-expanding panels.
  - For per-test delay credits (BR-10) or single-test second-rejection refunds (BR-06) on a test belonging to a panel, the test's `billed_price` share is allocated proportionally (or equal/catalog-ratio share of the panel's `bundled_price`, rounded to ₹0.01) so refunds/credits never exceed what the patient paid.

## DL-07: Home Collection Distance & Waiver Threshold (BR-09)
- **Rule:** ₹200 within 10 km; ₹400 above 10 km up to 25 km; unavailable beyond 25 km; waived if order value is ₹2,000 or more; max 8 visits/day; 30-min slots; max 10 km straight-line between consecutive visits.
- **Decision:**
  - `distance_km <= 10`: ₹200.00.
  - `10 < distance_km <= 25`: ₹400.00.
  - `distance_km > 25`: invalid order (home collection unavailable).
  - "Order value" for waiver check = billed subtotal of `applied_panels` + `individual_tests` including priority surcharge (before tube or home collection fees) `>= Decimal("2000.00")`.
  - Straight-line distance between consecutive phlebotomist visits on the same date uses Euclidean distance in km on `(patient_x_km, patient_y_km)`: `sqrt((x2 - x1)^2 + (y2 - y1)^2) <= 10`.
  - An order that returns `NEEDS_RESCHEDULE` during fasting validation does **not** reserve a phlebotomist visit slot.

## DL-08: Delayed Report Credit Boundary (BR-10)
- **Rule:** > 2h late = 10% credit; > 24h late = 50% credit; exact 2h late = no credit; excluded for patient-caused recollection or waived fasting breaches.
- **Decision:**
  - `delay = reported_at - promised_report_time`.
  - `delay <= timedelta(hours=2)`: ₹0.00.
  - `timedelta(hours=2) < delay <= timedelta(hours=24)`: `10%` of `billed_price` (with applicable priority surcharge or base test price — using `billed_price` as stored on `OrderTest`).
  - `delay > timedelta(hours=24)`: `50%` of `billed_price`.

## DL-09: Output Directory Convention
- **Decision:** CLI-generated CSV/text reports default to `outputs/` (`order_status_report.csv`, `tat_breach_report.csv`, `lab_capacity_report.csv`, `billing_report.csv`). `data/output/` is preserved for batch output compatibility if needed.
