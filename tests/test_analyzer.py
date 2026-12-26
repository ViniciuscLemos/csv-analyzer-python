import contextlib
import csv
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.analyzer import calculate_stats, format_money, format_report  # noqa: E402
from src.database import InvalidCSVError, create_database, insert_sales, keep_category, keep_period, keep_region, keep_seller  # noqa: E402
from src.csv_generator import generate_sample_csv  # noqa: E402
from src.html_report import format_html  # noqa: E402
import main  # noqa: E402

HEADER = ["date", "product", "category", "quantity", "price", "seller", "region"]


class FolderTestCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.csv = os.path.join(self.folder.name, "sales.csv")

    def tearDown(self):
        self.folder.cleanup()

    def write_csv(self, rows, header=HEADER):
        with open(self.csv, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(header)
            writer.writerows(rows)


class TestFormatMoney(unittest.TestCase):
    def test_dollar_format(self):
        self.assertEqual(format_money(1234.5), "$1,234.50")
        self.assertEqual(format_money(0), "$0.00")
        self.assertEqual(format_money(1_000_000), "$1,000,000.00")


class TestImport(FolderTestCase):
    def test_imports_valid_rows(self):
        self.write_csv([
            ["2024-01-10", "Coffee", "Food", "2", "10.50", "Ana", "South"],
            ["2024-02-01", "Honey", "Food", "1", "20,00", "Bruno", "North"],
        ])
        conn = create_database(":memory:")
        result = insert_sales(conn, self.csv)
        self.assertEqual(result.inserted, 2)
        self.assertEqual(result.rejected, [])
        total = conn.execute("SELECT SUM(total) FROM sales").fetchone()[0]
        self.assertAlmostEqual(total, 41.0)

    def test_rejects_invalid_rows_without_stopping(self):
        self.write_csv([
            ["2024-01-10", "Coffee", "Food", "2", "10", "Ana", "South"],
            ["Jan 10 2024", "Coffee", "Food", "2", "10", "Ana", "South"],  # wrong date
            ["2024-01-10", "Coffee", "Food", "two", "10", "Ana", "South"],  # quantity
            ["2024-01-10", "Coffee", "Food", "0", "10", "Ana", "South"],   # zero quantity
            ["2024-01-10", "", "Food", "1", "10", "Ana", "South"],         # empty product
        ])
        conn = create_database(":memory:")
        result = insert_sales(conn, self.csv)
        self.assertEqual(result.inserted, 1)
        self.assertEqual([n for n, _ in result.rejected], [3, 4, 5, 6])

    def test_csv_with_semicolons(self):
        with open(self.csv, "w", newline="", encoding="utf-8-sig") as f:
            f.write(";".join(HEADER) + "\n")
            f.write("2024-01-10;Coffee;Food;2;10,50;Ana;South\n")
        conn = create_database(":memory:")
        result = insert_sales(conn, self.csv)
        self.assertEqual(result.inserted, 1)
        total = conn.execute("SELECT SUM(total) FROM sales").fetchone()[0]
        self.assertAlmostEqual(total, 21.0)

    def test_csv_with_tabs(self):
        with open(self.csv, "w", newline="", encoding="utf-8") as f:
            f.write("\t".join(HEADER) + "\n")
            f.write("2024-01-10\tCoffee\tFood\t2\t10.50\tAna\tSouth\n")
        self.assertEqual(insert_sales(create_database(":memory:"), self.csv).inserted, 1)

    def test_price_with_currency_symbol(self):
        self.write_csv([
            ["2024-01-10", "Coffee", "Food", "1", "$10.50", "Ana", "South"],
            ["2024-01-11", "Coffee", "Food", "1", "R$ 9,50", "Ana", "South"],
        ])
        conn = create_database(":memory:")
        self.assertEqual(insert_sales(conn, self.csv).inserted, 2)
        total = conn.execute("SELECT SUM(total) FROM sales").fetchone()[0]
        self.assertAlmostEqual(total, 20.0)

    def test_price_with_thousands_separator(self):
        self.write_csv([
            ["2024-01-10", "Laptop", "Electronics", "1", "1,234.50", "Ana", "South"],
            ["2024-01-11", "Laptop", "Electronics", "1", "1.000,50", "Ana", "South"],
        ])
        conn = create_database(":memory:")
        self.assertEqual(insert_sales(conn, self.csv).inserted, 2)
        total = conn.execute("SELECT SUM(total) FROM sales").fetchone()[0]
        self.assertAlmostEqual(total, 2235.0)

    def test_extra_spaces_dont_split_groups(self):
        self.write_csv([
            ["2024-01-10", "Coffee", "Food", "1", "10", "Ana Lima", "South"],
            ["2024-01-11", "Coffee", "Food", "1", "10", " Ana  Lima ", "South"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        sellers = conn.execute("SELECT DISTINCT seller FROM sales").fetchall()
        self.assertEqual(sellers, [("Ana Lima",)])

    def test_empty_lines_are_skipped_quietly(self):
        self.write_csv([
            ["2024-01-10", "Coffee", "Food", "1", "10", "Ana", "South"],
            [""] * 7,
            [" "] * 7,
        ])
        result = insert_sales(create_database(":memory:"), self.csv)
        self.assertEqual((result.inserted, result.rejected), (1, []))

    def test_names_in_another_case_are_the_same(self):
        self.write_csv([
            ["2026-01-05", "Pen", "Office", "2", "3.50", "Ana Lima", "South"],
            ["2026-01-06", "PEN", "office", "1", "3.50", "ana lima", "SOUTH"],
            ["2026-01-07", "Book", "Books", "1", "20", "Bruno", "North"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        sellers = conn.execute("SELECT seller, SUM(quantity) FROM sales GROUP BY seller ORDER BY seller").fetchall()
        self.assertEqual(sellers, [("Ana Lima", 3), ("Bruno", 1)])
        self.assertEqual(conn.execute("SELECT COUNT(DISTINCT product) FROM sales").fetchone()[0], 2)
        self.assertEqual(conn.execute("SELECT COUNT(DISTINCT region) FROM sales").fetchone()[0], 2)

    def test_quantity_written_with_decimals_by_a_spreadsheet(self):
        self.write_csv([
            ["2026-01-05", "Pen", "Office", "2.0", "3.50", "Ana", "South"],
            ["2026-01-06", "Pen", "Office", "3,0", "3.50", "Ana", "South"],
            ["2026-01-07", "Pen", "Office", "1.5", "3.50", "Ana", "South"],
        ])
        conn = create_database(":memory:")
        result = insert_sales(conn, self.csv)
        self.assertEqual(result.inserted, 2)
        self.assertEqual([q for (q,) in conn.execute("SELECT quantity FROM sales ORDER BY date")], [2, 3])
        self.assertEqual(result.rejected, [(4, "quantity '1.5' is not a whole number")])

    def test_day_month_year_dates(self):
        self.write_csv([
            ["15/03/2026", "Pen", "Office", "2", "3.50", "Ana", "South"],
            ["31/02/2026", "Pen", "Office", "1", "3.50", "Ana", "South"],
            ["03-15-2026", "Pen", "Office", "1", "3.50", "Ana", "South"],
        ])
        conn = create_database(":memory:")
        result = insert_sales(conn, self.csv)
        self.assertEqual(result.inserted, 1)
        self.assertEqual(conn.execute("SELECT date FROM sales").fetchone()[0], "2026-03-15")
        self.assertEqual([line for line, _ in result.rejected], [3, 4])
        self.assertIn("DD/MM/YYYY", result.rejected[0][1])

    def test_header_in_any_case(self):
        self.write_csv([["2026-01-05", "Pen", "Office", "2", "3.50", "Ana", "South"]],
                       header=["Date", "Product", "Category", "QUANTITY", "Price", "Seller", "Region "])
        conn = create_database(":memory:")
        self.assertEqual(insert_sales(conn, self.csv).inserted, 1)

    def test_missing_columns(self):
        self.write_csv([["2024-01-10", "Coffee"]], header=["date", "product"])
        conn = create_database(":memory:")
        with self.assertRaises(InvalidCSVError):
            insert_sales(conn, self.csv)

    def test_reimport_replaces_data(self):
        self.write_csv([["2024-01-10", "Coffee", "Food", "1", "10", "Ana", "South"]])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        insert_sales(conn, self.csv)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)


class TestStats(FolderTestCase):
    def setUp(self):
        super().setUp()
        self.write_csv([
            ["2024-01-10", "Coffee", "Food", "2", "10", "Ana", "South"],     # 20
            ["2024-01-20", "Book", "Books", "1", "50", "Ana", "North"],      # 50
            ["2024-02-05", "Coffee", "Food", "3", "10", "Bruno", "South"],   # 30
        ])
        self.conn = create_database(":memory:")
        insert_sales(self.conn, self.csv)

    def test_summary(self):
        summary = calculate_stats(self.conn)["summary"]
        self.assertEqual(summary["total_sales"], 3)
        self.assertAlmostEqual(summary["total_revenue"], 100)
        self.assertAlmostEqual(summary["biggest_sale"], 50)
        self.assertEqual(summary["first_sale"], "2024-01-10")
        self.assertEqual(summary["units_sold"], 6)
        self.assertEqual(summary["best_day"], {"date": "2024-01-20", "revenue": 50})

    def test_groupings(self):
        stats = calculate_stats(self.conn)
        self.assertEqual(stats["top_products"][0]["product"], "Coffee")
        self.assertEqual(stats["top_products"][0]["units"], 5)
        ana = next(s for s in stats["sellers"] if s["seller"] == "Ana")
        self.assertAlmostEqual(ana["share"], 70.0)
        self.assertEqual([m["month"] for m in stats["monthly"]], ["2024-01", "2024-02"])

    def test_change_from_last_month(self):
        months = calculate_stats(self.conn)["monthly"]
        self.assertIsNone(months[0]["change"])
        self.assertAlmostEqual(months[1]["change"], -57.14, places=2)  # 70 -> 30
        self.assertIn("-57%", format_report(calculate_stats(self.conn)))
        self.assertIn("(-57% from the month before)", format_html(calculate_stats(self.conn)))

    def test_no_change_after_a_month_without_sales(self):
        self.write_csv([
            ["2024-11-10", "Pen", "Stationery", "1", "10", "Ana", "South"],
            ["2024-12-10", "Pen", "Stationery", "2", "10", "Ana", "South"],
            ["2025-02-10", "Pen", "Stationery", "1", "10", "Ana", "South"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        self.assertEqual([m["change"] for m in calculate_stats(conn)["monthly"]], [None, 100, None])

    def test_keep_period(self):
        self.assertEqual(keep_period(self.conn, "2024-01-15", None), 1)
        self.assertEqual(keep_period(self.conn, None, "2024-01-31"), 1)
        dates = self.conn.execute("SELECT date FROM sales").fetchall()
        self.assertEqual(dates, [("2024-01-20",)])

    def test_keep_category(self):
        self.assertEqual(keep_category(self.conn, " food "), 1)
        self.assertEqual(calculate_stats(self.conn)["summary"]["total_revenue"], 50)

    def test_keep_seller(self):
        self.assertEqual(keep_seller(self.conn, "ANA"), 1)
        self.assertEqual([s["seller"] for s in calculate_stats(self.conn)["sellers"]], ["Ana"])

    def test_best_product_in_each_category(self):
        self.write_csv([
            ["2024-01-10", "Coffee", "Food", "5", "10", "Ana", "South"],     # 50
            ["2024-01-11", "Cake", "Food", "1", "80", "Ana", "South"],       # 80, fewer units but more money
            ["2024-01-12", "Book", "Books", "1", "40", "Ana", "North"],
            ["2024-01-13", "Atlas", "Books", "2", "20", "Ana", "North"],     # 40, same as Book
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        leaders = {c["category"]: c["product"] for c in stats["category_leaders"]}
        self.assertEqual(leaders, {"Food": "Cake", "Books": "Atlas"})
        self.assertEqual(stats["category_leaders"][0]["category"], "Food")
        self.assertIn("BEST PRODUCT IN EACH CATEGORY", format_report(stats))

    def test_top_seller_in_each_region(self):
        self.write_csv([
            ["2024-01-10", "Coffee", "Food", "7", "10", "Ana", "South"],     # 70
            ["2024-01-11", "Cake", "Food", "1", "30", "Bruno", "South"],     # 30
            ["2024-01-12", "Book", "Books", "1", "40", "Ana", "North"],
            ["2024-01-13", "Atlas", "Books", "2", "20", "Carla", "North"],   # 40, a tie goes by name
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        self.assertEqual([(r["region"], r["seller"], round(r["share"])) for r in stats["region_leaders"]],
                         [("South", "Ana", 70), ("North", "Ana", 50)])
        self.assertIn("70% of the region", format_report(stats))

    def test_keep_region(self):
        self.assertEqual(keep_region(self.conn, "south "), 1)
        self.assertEqual([r["region"] for r in calculate_stats(self.conn)["regions"]], ["South"])

    def test_top_products_limit(self):
        stats = calculate_stats(self.conn, top=1)
        self.assertEqual([p["product"] for p in stats["top_products"]], ["Coffee"])
        self.assertIn("TOP 1 PRODUCTS", format_report(stats))
        self.assertIn("Top 1 products", format_html(stats))

    def test_region_average_ticket(self):
        south = next(r for r in calculate_stats(self.conn)["regions"] if r["region"] == "South")
        self.assertAlmostEqual(south["average_ticket"], 25)

    def test_weekdays_start_on_monday(self):
        weekdays = calculate_stats(self.conn)["weekdays"]
        self.assertEqual([(w["day"], w["revenue"]) for w in weekdays],
                         [("Monday", 30), ("Wednesday", 20), ("Saturday", 50)])
        self.assertIn("SALES BY WEEKDAY", format_report(calculate_stats(self.conn)))

    def test_text_report(self):
        text = format_report(calculate_stats(self.conn))
        self.assertIn("$100.00", text)
        self.assertIn("MONTHLY TREND", text)
        self.assertIn("Jan/2024", text)

    def test_month_with_few_sales_shows_in_chart(self):
        self.write_csv([
            ["2024-01-10", "Laptop", "Electronics", "1", "5000", "Ana", "South"],
            ["2024-02-10", "Pen", "Stationery", "1", "2", "Ana", "South"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        text = format_report(calculate_stats(conn))
        feb_line = next(line for line in text.splitlines() if line.strip().startswith("Feb/2024"))
        self.assertTrue(feb_line.endswith("█"))

    def test_empty_database_does_not_break(self):
        conn = create_database(":memory:")
        text = format_report(calculate_stats(conn))
        self.assertIn("No sales", text)
        self.assertIn("No sales", format_html(calculate_stats(conn)))

    def test_html_escapes_names(self):
        self.write_csv([["2024-01-10", "<b>Pen</b>", "Office", "1", "2", "Ana & Bia", "South"]])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        page = format_html(calculate_stats(conn))
        self.assertIn("&lt;b&gt;Pen&lt;/b&gt;", page)
        self.assertIn("Ana &amp; Bia", page)
        self.assertNotIn("<b>Pen</b>", page)


class TestUnusualSales(FolderTestCase):
    def test_a_sale_far_above_the_usual_is_pointed_out(self):
        rows = [["2024-01-1%d" % d, "Mouse", "Tech", "1", "50", "Ana", "South"] for d in range(5)]
        # 70 mice where it's always 1: the kind of typo the check is for
        rows.append(["2024-01-20", "Mouse", "Tech", "70", "50", "Bia", "North"])
        rows.append(["2024-01-21", "Mouse", "Tech", "2", "50", "Bia", "North"])
        # few sales of the laptop, so even a big one isn't judged
        rows += [["2024-01-10", "Laptop", "Tech", q, "900", "Ana", "South"] for q in ("1", "9")]
        self.write_csv(rows)
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        self.assertEqual(len(stats["unusual"]), 1)
        sale = stats["unusual"][0]
        self.assertEqual((sale["date"], sale["product"], sale["quantity"], sale["seller"]),
                         ("2024-01-20", "Mouse", 70, "Bia"))
        self.assertAlmostEqual(sale["times"], 70.0)
        report = format_report(stats)
        self.assertIn("SALES WAY ABOVE THE USUAL", report)
        self.assertIn("70.0x the usual (Bia)", report)

    def test_left_out_when_nothing_stands_out(self):
        self.write_csv([["2024-01-1%d" % d, "Mouse", "Tech", "1", "50", "Ana", "South"] for d in range(5)])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        self.assertEqual(stats["unusual"], [])
        self.assertNotIn("WAY ABOVE", format_report(stats))


class TestPriceGaps(FolderTestCase):
    def test_a_product_sold_at_very_different_prices(self):
        self.write_csv([
            ["2024-01-10", "Headset", "Tech", "1", "99.00", "Ana", "South"],
            ["2024-01-11", "Headset", "Tech", "1", "9.90", "Bia", "North"],
            ["2024-01-12", "Headset", "Tech", "1", "95.00", "Ana", "South"],
            # a small discount is normal and stays out
            ["2024-01-10", "Mug", "Home", "1", "20", "Ana", "South"],
            ["2024-01-11", "Mug", "Home", "1", "17", "Bia", "North"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        self.assertEqual(stats["price_gaps"], [{
            "product": "Headset", "lowest": 9.9, "highest": 99.0,
            "cheapest_date": "2024-01-11", "cheapest_seller": "Bia", "sales": 3,
        }])
        report = format_report(stats)
        self.assertIn("SAME PRODUCT, VERY DIFFERENT PRICES", report)
        self.assertIn("$9.90 to $99.00", report)
        self.assertIn("cheapest on 2024-01-11 by Bia", report)

    def test_biggest_gap_first(self):
        self.write_csv([
            ["2024-01-10", "Pen", "Office", "1", "2", "Ana", "South"],
            ["2024-01-11", "Pen", "Office", "1", "4", "Ana", "South"],
            ["2024-01-10", "Book", "Books", "1", "10", "Ana", "South"],
            ["2024-01-11", "Book", "Books", "1", "50", "Ana", "South"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        self.assertEqual([g["product"] for g in calculate_stats(conn)["price_gaps"]], ["Book", "Pen"])

    def test_left_out_when_prices_are_close(self):
        self.write_csv([["2024-01-1%d" % d, "Mouse", "Tech", "1", str(50 + d), "Ana", "South"] for d in range(5)])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        self.assertEqual(stats["price_gaps"], [])
        self.assertNotIn("VERY DIFFERENT PRICES", format_report(stats))


class TestRepeatedRows(FolderTestCase):
    def test_the_same_sale_pasted_twice(self):
        row = ["2024-01-10", "Headset", "Tech", "2", "99.00", "Ana", "South"]
        self.write_csv([
            row, row, row,
            # another seller, another day or another quantity is another sale
            ["2024-01-10", "Headset", "Tech", "2", "99.00", "Bia", "South"],
            ["2024-01-11", "Headset", "Tech", "2", "99.00", "Ana", "South"],
            ["2024-01-10", "Headset", "Tech", "1", "99.00", "Ana", "South"],
            ["2024-01-12", "Mug", "Home", "1", "20", "Ana", "South"],
            ["2024-01-12", "mug", "Home", "1", "20,00", "Ana", "South"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        self.assertEqual(stats["repeated"], [
            {"date": "2024-01-10", "product": "Headset", "quantity": 2, "price": 99.0, "seller": "Ana",
             "region": "South", "times": 3, "extra": 396.0},
            {"date": "2024-01-12", "product": "Mug", "quantity": 1, "price": 20.0, "seller": "Ana",
             "region": "South", "times": 2, "extra": 20.0},
        ])
        report = format_report(stats)
        self.assertIn("THE SAME SALE MORE THAN ONCE", report)
        self.assertIn("3x by Ana, $396.00 extra", report)

    def test_left_out_when_every_row_is_different(self):
        self.write_csv([["2024-01-1%d" % d, "Mouse", "Tech", "1", "50", "Ana", "South"] for d in range(3)])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        self.assertEqual(stats["repeated"], [])
        self.assertNotIn("MORE THAN ONCE", format_report(stats))


class TestPareto(FolderTestCase):
    def test_the_few_products_that_bring_most_of_the_money(self):
        self.write_csv([
            ["2024-01-10", "Laptop", "Tech", "1", "600", "Ana", "South"],
            ["2024-01-11", "Phone", "Tech", "1", "250", "Ana", "South"],
            ["2024-01-12", "Pen", "Office", "10", "5", "Bia", "North"],
            ["2024-01-13", "Mug", "Home", "2", "25", "Bia", "North"],
            ["2024-01-14", "Cable", "Tech", "1", "50", "Ana", "South"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        # 600 is 60% of the 1000, 600 + 250 crosses 80%
        self.assertEqual([p["product"] for p in stats["pareto"]["products"]], ["Laptop", "Phone"])
        self.assertEqual(stats["pareto"]["of"], 5)
        self.assertAlmostEqual(stats["pareto"]["products"][1]["share"], 25.0)
        report = format_report(stats)
        self.assertIn("WHERE 80% OF THE MONEY COMES FROM", report)
        self.assertIn("2 of 5 products:", report)

    def test_left_out_with_a_single_product(self):
        self.write_csv([["2024-01-10", "Laptop", "Tech", "1", "600", "Ana", "South"]])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        self.assertNotIn("80% OF THE MONEY", format_report(calculate_stats(conn)))


class TestStoppedSelling(FolderTestCase):
    def test_products_with_no_sale_in_the_last_30_days(self):
        self.write_csv([
            ["2024-01-05", "Tea", "Food", "4", "5", "Ana", "South"],
            ["2024-01-10", "Coffee", "Food", "2", "10", "Ana", "South"],
            ["2024-02-20", "Book", "Books", "1", "50", "Ana", "North"],
            ["2024-03-15", "Coffee", "Food", "1", "10", "Bruno", "South"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        # Coffee sold again, Book 24 days before the end of the file: only Tea stopped
        self.assertEqual(stats["stopped_selling"], [{"product": "Tea", "last_sale": "2024-01-05", "units_before": 4}])
        self.assertIn("Tea                        last sold 2024-01-05 (4 un. before)", format_report(stats))

    def test_section_left_out_when_everything_still_sells(self):
        self.write_csv([["2024-01-05", "Tea", "Food", "1", "5", "Ana", "South"]])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        self.assertNotIn("LAST 30 DAYS", format_report(calculate_stats(conn)))


class TestSellerDrops(FolderTestCase):
    def test_sellers_who_sold_a_lot_less_in_the_last_month(self):
        self.write_csv([
            ["2024-01-10", "Laptop", "Tech", "1", "1000", "Ana", "South"],
            ["2024-01-11", "Mouse", "Tech", "4", "50", "Bia", "North"],
            ["2024-01-12", "Pen", "Office", "10", "10", "Caio", "North"],
            ["2024-01-13", "Mug", "Home", "1", "100", "Duda", "South"],
            ["2024-02-10", "Mouse", "Tech", "1", "50", "Bia", "North"],
            ["2024-02-11", "Laptop", "Tech", "1", "900", "Ana", "South"],
            ["2024-02-12", "Mug", "Home", "3", "100", "Eva", "South"],
            ["2024-02-14", "Mug", "Home", "1", "75", "Duda", "South"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        drops = stats["seller_drops"]
        self.assertEqual((drops["month"], drops["before"]), ("2024-02", "2024-01"))
        # Caio sold nothing in Feb, Bia went 200 -> 50; Ana (-10%) and Duda (-25%) are fine,
        # Eva is new
        self.assertEqual([(s["seller"], s["was"], s["now"]) for s in drops["sellers"]],
                         [("Bia", 200.0, 50.0), ("Caio", 100.0, 0.0)])
        self.assertAlmostEqual(drops["sellers"][0]["change"], -75.0)
        report = format_report(stats)
        self.assertIn("SELLING LESS IN FEB/2024 THAN IN JAN/2024", report)
        self.assertIn("Caio                   $100.00 -> $0.00          -100%", report)

    def test_needs_two_months_in_a_row(self):
        self.write_csv([
            ["2024-01-10", "Mouse", "Tech", "4", "50", "Bia", "North"],
            ["2024-03-10", "Mouse", "Tech", "1", "50", "Bia", "North"],
        ])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        stats = calculate_stats(conn)
        self.assertIsNone(stats["seller_drops"])
        self.assertNotIn("SELLING LESS", format_report(stats))


class TestQuietStretches(FolderTestCase):
    def stats(self, days):
        self.write_csv([[day, "Pen", "Office", "1", "10", "Ana", "South"] for day in days])
        conn = create_database(":memory:")
        insert_sales(conn, self.csv)
        return calculate_stats(conn)

    def test_a_hole_in_the_middle_of_the_file(self):
        # January and March day by day, with February's file forgotten
        days = [f"2026-01-{d:02d}" for d in range(1, 32)] + [f"2026-03-{d:02d}" for d in range(1, 11)]
        stats = self.stats(days)
        self.assertEqual(stats["quiet_stretches"],
                         [{"last_before": "2026-01-31", "first_after": "2026-03-01", "days": 28}])
        self.assertIn("28 days between 2026-01-31 and 2026-03-01", format_report(stats))
        self.assertIn("28 days between 2026-01-31 and 2026-03-01", format_html(stats))

    def test_a_long_weekend_or_a_slow_business_is_left_alone(self):
        # six quiet days is under a week
        stats = self.stats(["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-11"])
        self.assertEqual(stats["quiet_stretches"], [])
        self.assertNotIn("NO SALES AT ALL", format_report(stats))
        # a sale every ten days, and once it took twenty
        slow = ["2026-01-01", "2026-01-11", "2026-01-21", "2026-01-31", "2026-02-20", "2026-03-02"]
        self.assertEqual(self.stats(slow)["quiet_stretches"], [])
        # two days with sales say nothing about what's usual
        self.assertEqual(self.stats(["2026-01-01", "2026-06-01"])["quiet_stretches"], [])


class TestGenerator(FolderTestCase):
    def test_seed_reproduces_same_file(self):
        other = os.path.join(self.folder.name, "other.csv")
        generate_sample_csv(self.csv, 30, seed=7)
        generate_sample_csv(other, 30, seed=7)
        with open(self.csv, encoding="utf-8") as a, open(other, encoding="utf-8") as b:
            self.assertEqual(a.read(), b.read())


class TestMain(FolderTestCase):
    def test_full_run(self):
        output = os.path.join(self.folder.name, "out")
        with redirect_stdout(StringIO()):
            code = main.main(["--csv", self.csv, "--output", output, "--generate", "50", "--seed", "1", "--json", "--html"])
        self.assertEqual(code, 0)
        self.assertTrue(os.path.exists(os.path.join(output, "report.txt")))
        with open(os.path.join(output, "report.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["summary"]["total_sales"], 50)
        with open(os.path.join(output, "report.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn("<title>Sales report</title>", page)
        self.assertIn("Revenue by month", page)

    def test_a_filter_that_matches_nothing_lists_the_names(self):
        self.write_csv([
            ["2026-01-05", "Pen", "Office", "2", "3.50", "Ana Lima", "South"],
            ["2026-03-05", "Book", "Books", "1", "20", "Bruno Reis", "North"],
        ])
        for flag, value, hint in (("--category", "pens", "No category called 'pens'. In this file: Books, Office"),
                                  ("--seller", "Bruno", "No seller called 'Bruno'. In this file: Ana Lima, Bruno Reis"),
                                  ("--region", "east", "No region called 'east'. In this file: North, South")):
            with redirect_stdout(StringIO()) as out:
                main.main(["--csv", self.csv, "--output", self.folder.name, flag, value])
            self.assertIn(hint, out.getvalue())

    def test_the_hint_still_shows_after_a_date_filter(self):
        self.write_csv([
            ["2026-01-05", "Pen", "Office", "2", "3.50", "Ana Lima", "South"],
            ["2026-03-05", "Book", "Books", "1", "20", "Bruno Reis", "North"],
        ])
        with redirect_stdout(StringIO()) as out:
            main.main(["--csv", self.csv, "--output", self.folder.name, "--from", "2026-02-01", "--seller", "Bruno"])
        self.assertIn("No seller called 'Bruno'", out.getvalue())
        with redirect_stdout(StringIO()) as out:
            main.main(["--csv", self.csv, "--output", self.folder.name, "--seller", "bruno reis"])
        self.assertNotIn("No seller called", out.getvalue())

    def test_several_files_are_read_as_one(self):
        self.write_csv([["2026-01-05", "Pen", "Office", "2", "3.50", "Ana Lima", "South"]])
        february = os.path.join(self.folder.name, "feb.csv")
        with open(february, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows([HEADER,
                                     ["2026-02-05", "pen", "Office", "1", "3.50", "Bruno", "North"],
                                     ["Feb 6", "Book", "Books", "1", "20", "Bruno", "North"]])
        output = os.path.join(self.folder.name, "out")
        with redirect_stdout(StringIO()) as out:
            code = main.main(["--csv", self.csv, february, "--output", output, "--json"])
        self.assertEqual(code, 0)
        self.assertIn("line 3: date 'Feb 6' is not in the YYYY-MM-DD or DD/MM/YYYY format (in feb.csv)", out.getvalue())
        with open(os.path.join(output, "report.json"), encoding="utf-8") as f:
            stats = json.load(f)
        self.assertEqual(stats["summary"]["total_sales"], 2)
        # the same product across the files is still one
        self.assertEqual(stats["top_products"], [{"product": "Pen", "units": 3, "revenue": 10.5}])

    def test_a_missing_file_among_several_is_not_made_up(self):
        self.write_csv([["2026-01-05", "Pen", "Office", "2", "3.50", "Ana Lima", "South"]])
        nowhere = os.path.join(self.folder.name, "mar.csv")
        with redirect_stdout(StringIO()) as out:
            code = main.main(["--csv", self.csv, nowhere, "--output", self.folder.name])
        self.assertEqual(code, 1)
        self.assertIn("not found", out.getvalue())
        self.assertFalse(os.path.exists(nowhere))
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit), \
                open(os.devnull, "w") as null, contextlib.redirect_stderr(null):
            main.read_args(["--csv", "a.csv", "b.csv", "--generate", "10"])

    def test_the_page_has_the_checks_from_the_text_report(self):
        def page():
            conn = create_database(":memory:")
            insert_sales(conn, self.csv)
            return format_html(calculate_stats(conn))

        self.write_csv([
            ["2026-01-02", "Old <b>mug</b>", "Kitchen", "1", "10", "Ana", "South"],
            *[[f"2026-03-0{d}", "Pen", "Office", "1", "10", "Ana", "South"] for d in range(1, 5)],
            ["2026-03-10", "Pen", "Office", "70", "10", "Bruno", "South"],
            ["2026-04-02", "Book", "Books", "1", "20", "Ana", "South"],
            ["2026-04-02", "Book", "Books", "1", "20", "Ana", "South"],
            ["2026-04-03", "Book", "Books", "1", "50", "Bruno", "South"],
        ])
        html = page()
        self.assertIn("Worth a look", html)
        self.assertIn("2026-03-10: 70 x Pen by Bruno, $700.00 (70.0x the usual)", html)
        self.assertIn("Book: $20.00 to $50.00, cheapest on 2026-04-02 by Ana", html)
        self.assertIn("2026-04-02: 1 x Book by Ana, 2 times ($20.00 extra)", html)
        self.assertIn("Selling less in Apr/2026 than in Mar/2026", html)
        self.assertIn("Bruno: $700.00 to $50.00 (-93%)", html)
        # a name from the file can't put tags in the page
        self.assertIn("Old &lt;b&gt;mug&lt;/b&gt;: last sold 2026-01-02", html)
        self.assertNotIn("<b>mug", html)

        # nothing found: no empty card
        self.write_csv([["2026-01-05", "Pen", "Office", "2", "3.50", "Ana", "South"]])
        self.assertNotIn("Worth a look", page())

    def test_open_turns_on_html(self):
        self.assertTrue(main.read_args(["--open"]).html)
        self.assertFalse(main.read_args([]).html)

    def test_generate_zero_is_refused(self):
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit), \
                open(os.devnull, "w") as null, contextlib.redirect_stderr(null):
            main.read_args(["--generate", "0"])

    def test_from_after_to_is_refused(self):
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit), \
                open(os.devnull, "w") as null, contextlib.redirect_stderr(null):
            main.read_args(["--from", "2026-05-01", "--to", "2026-04-01"])
        self.assertEqual(main.read_args(["--from", "2026-04-01", "--to", "2026-04-01"]).start, "2026-04-01")

    def test_period_written_the_brazilian_way(self):
        args = main.read_args(["--from", "05/03/2026", "--to", "2026-03-31"])
        self.assertEqual((args.start, args.end), ("2026-03-05", "2026-03-31"))
        # 31/04 doesn't exist, and 03/05 written the other way round isn't guessed
        for wrong in ("31/04/2026", "2026/03/05"):
            with redirect_stdout(StringIO()), self.assertRaises(SystemExit), \
                    open(os.devnull, "w") as null, contextlib.redirect_stderr(null):
                main.read_args(["--from", wrong])
        # once turned into YYYY-MM-DD the order check works for them too
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit), \
                open(os.devnull, "w") as null, contextlib.redirect_stderr(null):
            main.read_args(["--from", "10/04/2026", "--to", "05/04/2026"])

    def test_invalid_csv_returns_error(self):
        self.write_csv([["x"]], header=["wrong_column"])
        with redirect_stdout(StringIO()):
            code = main.main(["--csv", self.csv, "--output", self.folder.name])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
