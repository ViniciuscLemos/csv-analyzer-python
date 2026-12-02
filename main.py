"""Reads a sales CSV, imports it into SQLite and generates the report."""

import argparse
import os
import sys
import webbrowser
from pathlib import Path

from datetime import datetime

from src.database import create_database, insert_sales, keep_category, keep_period, keep_region, keep_seller, InvalidCSVError
from src.analyzer import generate_report
from src.csv_generator import generate_sample_csv

PROJECT_FOLDER = os.path.dirname(os.path.abspath(__file__))


def positive(text: str) -> int:
    number = int(text)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def day(text: str) -> str:
    """A day as YYYY-MM-DD, also accepting it the Brazilian way (05/03/2026), the same
    as the dates in the CSV. It always comes back as YYYY-MM-DD, so the filters can
    compare it as text."""
    for layout in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(text.strip(), layout).strftime("%Y-%m-%d")
        except ValueError:
            pass
    raise argparse.ArgumentTypeError("use YYYY-MM-DD or DD/MM/YYYY")


def read_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Imports a sales CSV into SQLite and generates a report.",
    )
    parser.add_argument("--csv", nargs="+", default=[os.path.join(PROJECT_FOLDER, "data", "sales.csv")],
                        metavar="FILE",
                        help="input CSV file, or several read as one (default: data/sales.csv)")
    parser.add_argument("--output", default=os.path.join(PROJECT_FOLDER, "output"),
                        help="folder where the report is saved (default: output/)")
    parser.add_argument("--json", action="store_true",
                        help="also saves the stats to output/report.json")
    parser.add_argument("--open", action="store_true",
                        help="opens the HTML report in the browser at the end (turns on --html)")
    parser.add_argument("--html", action="store_true",
                        help="also saves a page with charts to output/report.html")
    parser.add_argument("--generate", type=positive, metavar="N",
                        help="generates a sample CSV with N sales before analyzing")
    parser.add_argument("--top", type=positive, default=5, metavar="N",
                        help="how many products in the ranking (default: 5)")
    parser.add_argument("--from", dest="start", type=day, metavar="DATE",
                        help="only sales on or after this day (YYYY-MM-DD or DD/MM/YYYY)")
    parser.add_argument("--to", dest="end", type=day, metavar="DATE",
                        help="only sales up to this day (YYYY-MM-DD or DD/MM/YYYY)")
    parser.add_argument("--category",
                        help="only sales from this category")
    parser.add_argument("--seller",
                        help="only sales from this seller")
    parser.add_argument("--region",
                        help="only sales from this region")
    parser.add_argument("--seed", type=int,
                        help="seed for the sample CSV (same value = same data)")
    args = parser.parse_args(argv)
    # the same format on both, so comparing the text works
    if args.start and args.end and args.start > args.end:
        parser.error(f"--from {args.start} is after --to {args.end}, nothing would be left")
    if args.generate and len(args.csv) > 1:
        parser.error("--generate writes a single CSV, give only one with --csv")
    args.html = args.html or args.open
    return args


def show(path: str) -> str:
    """Path to print: relative when it's inside the current folder, so the
    output doesn't fill up with long absolute paths."""
    full = os.path.abspath(path)
    try:
        relative = os.path.relpath(full)
    except ValueError:  # another drive on Windows
        return full
    return full if relative.startswith("..") else relative


def main(argv=None) -> int:
    # On Windows, with the output redirected to a file (python main.py > log.txt),
    # Python uses cp1252 and breaks on the chart's █
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    args = read_args(argv)

    print("=" * 55)
    print("  SALES DATA ANALYZER")
    print("=" * 55)

    csv_files = args.csv
    csv_file = csv_files[0]
    csv_folder = os.path.dirname(os.path.abspath(csv_file))
    db_file = os.path.join(csv_folder, "sales.db")

    os.makedirs(csv_folder, exist_ok=True)
    os.makedirs(args.output, exist_ok=True)

    missing = [f for f in csv_files if not os.path.exists(f)]
    if len(csv_files) > 1 and missing:
        # a sample made up in place of one month would mix fake sales with real ones
        print(f"\n      Error: {', '.join(show(f) for f in missing)} not found")
        return 1

    if args.generate or missing:
        quantity = args.generate or 200
        print(f"\n[1/4] Generating a sample CSV with {quantity} sales...")
        generate_sample_csv(csv_file, quantity, seed=args.seed)
        print(f"      CSV created at: {show(csv_file)}")
    elif len(csv_files) > 1:
        print(f"\n[1/4] Using {len(csv_files)} CSVs: {', '.join(show(f) for f in csv_files)}")
    else:
        print(f"\n[1/4] Using existing CSV: {show(csv_file)}")

    print("\n[2/4] Creating the SQLite database...")
    conn = create_database(db_file)
    print(f"      Database created at: {show(db_file)}")

    try:
        print("\n[3/4] Importing the CSV data into the database...")
        try:
            result = insert_sales(conn, csv_files)
        except InvalidCSVError as error:
            print(f"      Error: {error}")
            print("      Expected columns: date, product, category, quantity, price, seller, region")
            return 1

        print(f"      {result.inserted} records imported.")
        if result.rejected:
            print(f"      {len(result.rejected)} line(s) skipped:")
            for number, reason in result.rejected[:10]:
                print(f"        line {number}: {reason}")
            if len(result.rejected) > 10:
                print(f"        ... and {len(result.rejected) - 10} more")

        if args.start or args.end:
            removed = keep_period(conn, args.start, args.end)
            print(f"      {removed} sale(s) outside the period left out.")
        for column, plural, wanted, keep in (("category", "categories", args.category, keep_category),
                                             ("seller", "sellers", args.seller, keep_seller),
                                             ("region", "regions", args.region, keep_region)):
            if not wanted:
                continue
            names = [row[0] for row in conn.execute(f"SELECT DISTINCT {column} FROM sales ORDER BY {column}")]
            removed = keep(conn, wanted)
            print(f"      {removed} sale(s) from other {plural} left out.")
            if names and wanted.strip().lower() not in (name.lower() for name in names):
                # easy to type just a first name or a typo, so say which names exist
                print(f"      No {column} called '{wanted}'. In this file: {', '.join(names)}")

        print("\n[4/4] Generating the report...")
        report_file = os.path.join(args.output, "report.txt")
        json_file = os.path.join(args.output, "report.json") if args.json else None
        html_file = os.path.join(args.output, "report.html") if args.html else None
        generate_report(conn, report_file, json_file, html_file, top=args.top)
        print(f"      Report saved to: {show(report_file)}")
        if json_file:
            print(f"      JSON saved to: {show(json_file)}")
        if html_file:
            print(f"      HTML saved to: {show(html_file)} (open it in the browser)")
            if args.open:
                webbrowser.open(Path(html_file).resolve().as_uri())
    finally:
        conn.close()

    print("\n" + "=" * 55)
    print("  Done!")
    print("=" * 55)
    return 0


if __name__ == "__main__":
    sys.exit(main())
