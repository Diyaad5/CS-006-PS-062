# CS-006-PS-062 – Diagnostic Lab Test Ordering and Report TAT Engine

A backend-only, CLI-driven Python 3.10+ project for managing diagnostic laboratory test ordering, sample routing, Turnaround Time (TAT) tracking, sample lifecycle events, billing, and CSV reporting.

> **Important:** This project has **no UI / web frontend**. All interactions happen through the terminal CLI and CSV input/output files.

---

## Project Folder Structure

```text
CS-006-PS-062/
├── data/
│   ├── input/        # Place official organizer CSV files here
│   ├── sample/       # Synthetic CSV templates for development & schema checks
│   └── output/       # Optional batch CSV outputs
├── docs/
│   ├── decision_log.md    # Recorded interpretations of ambiguous requirements
│   └── design_document.md # Architecture, shared models, and implementation plan
├── outputs/          # Primary CLI-generated report CSV/text files
├── src/
│   ├── common/
│   │   ├── constants.py   # Business rule rates, limits, valid enums
│   │   ├── models.py      # Shared dataclasses (LabTest, Panel, Lab, Order, etc.)
│   │   └── utils.py       # Date/time, Decimal, and CSV read/write helpers
│   ├── order_management/
│   │   └── orders.py      # Member 1 module interface
│   ├── routing_tat/
│   │   └── routing.py     # Member 2 module interface
│   ├── lifecycle_billing/
│   │   └── lifecycle.py   # Member 3 module interface
│   └── main.py            # CLI entry point
├── tests/
│   ├── test_orders.py
│   ├── test_routing.py
│   ├── test_lifecycle.py
│   └── test_edge_cases.py
├── requirements.txt
└── README.md
```

---

## Team Module Separation

- **Member 1 (`src/order_management/orders.py`)**: Test/panel/phlebotomist registration, order creation, panel expansion, duplicate test removal, fasting validation (BR-01), tube sharing (BR-02), and home collection validation (BR-09).
- **Member 2 (`src/routing_tat/routing.py`)**: Lab registration, daily capacity checks, tier-based lab routing (BR-03), courier cut-off handling (BR-03), lab operating hours (BR-05), and promised TAT calculation (BR-04).
- **Member 3 (`src/lifecycle_billing/lifecycle.py`)**: Sample lifecycle transitions, rejection/recollection (BR-06), critical value verification (BR-07), report release (BR-12), billing & surcharges (BR-08), delay credits (BR-10), cancellations (BR-11), and CSV reporting.

---

## Prerequisites

- Python **3.10 or higher** (uses standard library only; no external packages required).

---

## How to Run the Initial Project

Run all commands from the repository root (`CS-006-PS-062/`):

1. **Inspect the synthetic sample CSV templates (one-shot command):**
   ```bash
   python -m src.main --inspect
   ```

2. **Launch the interactive CLI menu:**
   ```bash
   python -m src.main
   ```

3. **Point to official input data (once available in `data/input/`):**
   ```bash
   python -m src.main --data-dir data/input --inspect
   ```

4. **Run the initial unit test suite:**
   ```bash
   python -m unittest discover -s tests -v
   ```

---

## Sample Data Disclaimer

Files in `data/sample/` (`tests.csv`, `panels.csv`, `labs.csv`, `phlebotomists.csv`, `orders.csv`, `events.csv`) are **synthetic sample templates** created for initial setup and testing. They are not official organizer data.
