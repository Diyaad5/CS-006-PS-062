# Design Document & Staged Implementation Plan (`CS-006-PS-062`)

## 1. Architecture Overview
The system is a backend-only, modular Python 3.10+ application organized around a shared in-memory state container (`LabDataStore`) and three independent domain modules corresponding to the three team members:

1. **`src/common/`**: Shared `constants.py`, `models.py` (dataclasses), and `utils.py` (CSV, datetime, Decimal helpers).
2. **`src/order_management/orders.py` (Member 1)**: Master data ingestion for tests/panels/phlebotomists, order creation, panel expansion & deduplication, fasting validation, tube sharing calculation, and home collection validation.
3. **`src/routing_tat/routing.py` (Member 2)**: Lab registration, daily capacity tracking, tier-based routing with spillover, courier cut-off handling, operating hours adjustments, and promised TAT calculation.
4. **`src/lifecycle_billing/lifecycle.py` (Member 3)**: Sample lifecycle state machine, rejection/recollection, critical value doctor verification, report release gating, billing/surcharges/credits/cancellations, and CSV report generation.
5. **`src/main.py`**: Terminal CLI driving data loading, order processing, lifecycle event simulation, and report generation.

---

## 2. Planned Implementation Stages (Post-Scaffold)

- **Stage 1 – Member 1 (Order Management & Master Data Loading):**
  - Implement CSV loaders for tests, panels, and phlebotomists.
  - Implement panel expansion, duplicate removal (BR-08), fasting validation (BR-01), tube calculation (BR-02), and home collection validation (BR-09).
  - Add and run unit tests in `tests/test_orders.py`.

- **Stage 2 – Member 2 (Lab Routing & TAT Engine):**
  - Implement CSV loader for labs and daily capacity tracking.
  - Implement lowest-tier routing with spillover (BR-03), courier cut-off logic (BR-03), operating hours & STAT L1 24×7 rules (BR-05), and promised TAT calculation (BR-04).
  - Add and run unit tests in `tests/test_routing.py`.

- **Stage 3 – Member 3 (Lifecycle, Billing & Reporting):**
  - Implement billing, priority surcharges (BR-08), sample lifecycle transitions, rejection/recollection (BR-06), critical verification (BR-07), report release (BR-12), delayed credits (BR-10), and cancellations (BR-11).
  - Implement the CSV report generators (`order_status`, `tat_breach`, `daily_capacity`, `billing`).
  - Add and run unit tests in `tests/test_lifecycle.py`.

- **Stage 4 – Edge Cases, CLI Integration & Final Docs:**
  - Connect all commands in `src/main.py` for end-to-end CSV/CLI execution.
  - Implement and run all 9 required edge cases + end-to-end flow in `tests/test_edge_cases.py`.
  - Finalize 5-minute demo guide and viva preparation document.
