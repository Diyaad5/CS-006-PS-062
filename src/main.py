"""Command-line entry point for the Diagnostic Lab Test Ordering and Report TAT Engine."""

import argparse
import sys
from pathlib import Path

# Allow executing `python src/main.py` directly as well as `python -m src.main`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.common.constants import DEFAULT_INPUT_DIR, DEFAULT_OUTPUT_DIR, DEFAULT_SAMPLE_DIR
from src.common.models import LabDataStore
from src.common.utils import read_csv_rows


def print_banner() -> None:
    """Display the application header in the terminal."""
    print("=" * 65)
    print("CS-006-PS-062 | Diagnostic Lab Test Ordering & Report TAT Engine")
    print("Backend-only CLI application (Python 3.10+)")
    print("=" * 65)


def inspect_data_directory(data_dir: Path) -> None:
    """Show available CSV files and row counts in the selected data directory."""
    if not data_dir.exists():
        print(f"Directory not found: {data_dir}")
        return
    csv_files = sorted(data_dir.glob("*.csv"))
    if not csv_files:
        print(f"No CSV files found in: {data_dir}")
        return
    print(f"CSV files in {data_dir}:")
    for csv_file in csv_files:
        rows = read_csv_rows(csv_file)
        print(f"  - {csv_file.name}: {len(rows)} record(s)")


def show_interactive_menu(store: LabDataStore, data_dir: Path, output_dir: Path) -> None:
    """Run a simple terminal menu loop for beginner-friendly interaction."""
    print_banner()
    print(f"Data directory  : {data_dir}")
    print(f"Output directory: {output_dir}")
    print("Note: Initial project scaffold is active. Business logic will be added in stages.\n")

    while True:
        print("Menu:")
        print("  1. Inspect CSV files in data directory")
        print("  2. Show loaded in-memory counts")
        print("  3. Load master data (Member 1 & 2 - upcoming)")
        print("  4. Create/validate order (Member 1 - upcoming)")
        print("  5. Process lifecycle events (Member 3 - upcoming)")
        print("  6. Generate reports (Member 2 & 3 - upcoming)")
        print("  0. Exit")

        choice = input("\nSelect an option [0-6]: ").strip()
        if choice == "0":
            print("Exiting. Goodbye.")
            break
        if choice == "1":
            inspect_data_directory(data_dir)
        elif choice == "2":
            print(
                f"Tests: {len(store.tests)}, Panels: {len(store.panels)}, "
                f"Labs: {len(store.labs)}, Phlebotomists: {len(store.phlebotomists)}, "
                f"Orders: {len(store.orders)}"
            )
        elif choice in {"3", "4", "5", "6"}:
            print("This command is a scaffold placeholder and will be implemented in the next stages.")
        else:
            print("Invalid choice. Please enter a number from 0 to 6.")
        print()


def build_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="CS-006-PS-062 Diagnostic Lab Test Ordering and Report TAT Engine (CLI)"
    )
    parser.add_argument(
        "--data-dir",
        default=DEFAULT_SAMPLE_DIR,
        help=f"Directory containing CSV input files (default: {DEFAULT_SAMPLE_DIR}, official: {DEFAULT_INPUT_DIR})",
    )
    parser.add_argument(
        "--output-dir",
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory where output CSV/text reports are saved (default: {DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Inspect CSV files in the selected data directory and exit",
    )
    return parser


def main() -> None:
    """Parse CLI arguments and launch either a one-shot command or the interactive menu."""
    parser = build_parser()
    args = parser.parse_args()
    store = LabDataStore()
    data_dir = Path(args.data_dir)
    output_dir = Path(args.output_dir)

    if args.inspect:
        print_banner()
        inspect_data_directory(data_dir)
        return

    show_interactive_menu(store, data_dir, output_dir)


if __name__ == "__main__":
    main()
