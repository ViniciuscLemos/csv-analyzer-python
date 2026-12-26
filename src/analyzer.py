import json
import sqlite3
from datetime import datetime
from statistics import median

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def format_money(value: float) -> str:
    # 1234.5 -> "$1,234.50"
    return f"${value:,.2f}"


def _title(text: str) -> str:
    line = "-" * 55
    return f"\n{line}\n  {text}\n{line}"


def _rows(cursor, fields):
    return [dict(zip(fields, r)) for r in cursor.fetchall()]


def calculate_stats(conn: sqlite3.Connection, top: int = 5) -> dict:
    cursor = conn.cursor()

    cursor.execute("""
        SELECT
            COUNT(*)                    AS total_sales,
            COALESCE(SUM(total), 0)     AS total_revenue,
            COALESCE(AVG(total), 0)     AS average_ticket,
            COALESCE(MAX(total), 0)     AS biggest_sale,
            COALESCE(MIN(total), 0)     AS smallest_sale,
            MIN(date)                   AS first_sale,
            MAX(date)                   AS last_sale,
            COALESCE(SUM(quantity), 0)  AS units_sold
        FROM sales
    """)
    columns = [c[0] for c in cursor.description]
    summary = dict(zip(columns, cursor.fetchone()))

    cursor.execute("""
        SELECT date, SUM(total) AS revenue
        FROM sales
        GROUP BY date
        ORDER BY revenue DESC, date
        LIMIT 1
    """)
    best = cursor.fetchone()
    summary["best_day"] = {"date": best[0], "revenue": best[1]} if best else None

    cursor.execute("""
        SELECT category, COUNT(*), SUM(total), AVG(price)
        FROM sales
        GROUP BY category
        ORDER BY SUM(total) DESC
    """)
    categories = _rows(cursor, ("category", "sales", "revenue", "average_price"))

    cursor.execute("""
        SELECT product, SUM(quantity) AS units, SUM(total) AS revenue
        FROM sales
        GROUP BY product
        ORDER BY units DESC, revenue DESC
        LIMIT ?
    """, (top,))
    products = _rows(cursor, ("product", "units", "revenue"))

    # the product that brought the most money in each category. The window function ranks
    # inside each category; ties go to the name so the result doesn't change between runs
    cursor.execute("""
        SELECT category, product, units, revenue
        FROM (
            SELECT category, product, SUM(quantity) AS units, SUM(total) AS revenue,
                   ROW_NUMBER() OVER (PARTITION BY category ORDER BY SUM(total) DESC, product) AS place
            FROM sales
            GROUP BY category, product
        )
        WHERE place = 1
        ORDER BY revenue DESC
    """)
    category_leaders = _rows(cursor, ("category", "product", "units", "revenue"))

    cursor.execute("""
        SELECT
            seller,
            COUNT(*),
            SUM(total) AS revenue,
            100.0 * SUM(total) / (SELECT SUM(total) FROM sales)
        FROM sales
        GROUP BY seller
        ORDER BY revenue DESC
    """)
    sellers = _rows(cursor, ("seller", "sales", "revenue", "share"))

    cursor.execute("""
        SELECT region, COUNT(*), SUM(total) AS revenue, AVG(total)
        FROM sales
        GROUP BY region
        ORDER BY revenue DESC
    """)
    regions = _rows(cursor, ("region", "sales", "revenue", "average_ticket"))

    # who sells the most in each region, and how much of that region's money it is: a seller
    # with 70% of a region is someone the region depends on. Same ranking trick as above
    cursor.execute("""
        SELECT region, seller, revenue, 100.0 * revenue / region_total
        FROM (
            SELECT region, seller, SUM(total) AS revenue,
                   SUM(SUM(total)) OVER (PARTITION BY region) AS region_total,
                   ROW_NUMBER() OVER (PARTITION BY region ORDER BY SUM(total) DESC, seller) AS place
            FROM sales
            GROUP BY region, seller
        )
        WHERE place = 1
        ORDER BY revenue DESC
    """)
    region_leaders = _rows(cursor, ("region", "seller", "revenue", "share"))

    cursor.execute("""
        SELECT strftime('%Y-%m', date) AS month, COUNT(*), SUM(total)
        FROM sales
        GROUP BY month
        ORDER BY month
    """)
    months = _rows(cursor, ("month", "sales", "revenue"))
    # compared with the month right before; a gap in the data (no sales at all) also gives None
    previous = None
    for m in months:
        follows = previous and _next_month(previous["month"]) == m["month"]
        m["change"] = (100 * (m["revenue"] - previous["revenue"]) / previous["revenue"]
                       if follows and previous["revenue"] else None)
        previous = m

    # %w gives 0 for Sunday; turned into Monday first, the way people read a week
    cursor.execute("""
        SELECT (CAST(strftime('%w', date) AS INTEGER) + 6) % 7 AS day, COUNT(*), SUM(total)
        FROM sales
        GROUP BY day
        ORDER BY day
    """)
    weekdays = [{**w, "day": WEEKDAYS[w["day"]]}
                for w in _rows(cursor, ("day", "sales", "revenue"))]

    # products that sold before but not in the last 30 days of the file: counted from the
    # last sale in it, not from today, so an old file still says something
    cursor.execute("""
        SELECT product, MAX(date) AS last, SUM(quantity)
        FROM sales
        GROUP BY product
        HAVING julianday(MAX(date)) < julianday((SELECT MAX(date) FROM sales)) - 30
        ORDER BY last, product
        LIMIT 10
    """)
    stopped = _rows(cursor, ("product", "last_sale", "units_before"))

    # the "80/20" check: how few products bring in 80% of the money. Biggest first, adding up
    # until the running total crosses 80%; the one that crosses it counts too
    cursor.execute("""
        SELECT product, revenue, running, (SELECT SUM(total) FROM sales) AS everything
        FROM (
            SELECT product, SUM(total) AS revenue,
                   SUM(SUM(total)) OVER (ORDER BY SUM(total) DESC, product
                                         ROWS UNBOUNDED PRECEDING) AS running
            FROM sales
            GROUP BY product
        )
        ORDER BY revenue DESC, product
    """)
    ranked = cursor.fetchall()
    core = []
    for product, revenue, running, everything in ranked:
        core.append({"product": product, "revenue": revenue, "share": 100 * revenue / everything})
        if running >= 0.8 * everything:
            break
    pareto = {"products": core, "of": len(ranked)}

    unusual = unusual_sales(cursor)
    price_gaps = price_gaps_of(cursor)
    repeated = repeated_rows(cursor)
    drops = seller_drops(cursor)
    quiet = quiet_stretches(cursor)

    return {
        "summary": summary,
        "categories": categories,
        "top_products": products,
        "category_leaders": category_leaders,
        "sellers": sellers,
        "regions": regions,
        "region_leaders": region_leaders,
        "monthly": months,
        "weekdays": weekdays,
        "stopped_selling": stopped,
        "pareto": pareto,
        "unusual": unusual,
        "price_gaps": price_gaps,
        "repeated": repeated,
        "seller_drops": drops,
        "quiet_stretches": quiet,
    }


# a sale this many times the product's usual one is worth a second look
UNUSUAL_TIMES = 3


def unusual_sales(cursor, limit: int = 10) -> list[dict]:
    """Sales way above the usual for that product, which in a typed spreadsheet is often a
    typo (70 units instead of 7). "Usual" is the median, so the odd sale doesn't pull it up
    the way it would pull the average; products with fewer than 4 sales have no usual yet."""
    cursor.execute("SELECT date, product, quantity, total, seller FROM sales ORDER BY product, date")
    by_product: dict[str, list[tuple]] = {}
    for row in cursor.fetchall():
        by_product.setdefault(row[1], []).append(row)
    found = []
    for rows in by_product.values():
        if len(rows) < 4:
            continue
        usual = median(r[3] for r in rows)
        for date, product, quantity, total, seller in rows:
            if usual > 0 and total >= UNUSUAL_TIMES * usual:
                found.append({"date": date, "product": product, "quantity": quantity, "total": total,
                              "seller": seller, "times": total / usual})
    found.sort(key=lambda s: (-s["times"], s["date"]))
    return found[:limit]


# the highest price this many times the lowest one, for the same product
PRICE_GAP_TIMES = 1.5


def price_gaps_of(cursor, limit: int = 10) -> list[dict]:
    """Products sold at very different prices in the file: a 50% discount nobody approved,
    or a price typed as 9.90 instead of 99.00. Says who sold it cheapest and when, the
    sale to look at first; on a tie in price, the earliest one."""
    cursor.execute("""
        SELECT product, lowest, highest, date, seller, sales
        FROM (
            SELECT product, price, date, seller,
                   MIN(price) OVER (PARTITION BY product) AS lowest,
                   MAX(price) OVER (PARTITION BY product) AS highest,
                   COUNT(*) OVER (PARTITION BY product) AS sales,
                   ROW_NUMBER() OVER (PARTITION BY product ORDER BY price, date, seller) AS place
            FROM sales
        )
        WHERE place = 1 AND lowest > 0 AND highest >= ? * lowest
        ORDER BY highest / lowest DESC, product
        LIMIT ?
    """, (PRICE_GAP_TIMES, limit))
    return _rows(cursor, ("product", "lowest", "highest", "cheapest_date", "cheapest_seller", "sales"))


def repeated_rows(cursor, limit: int = 10) -> list[dict]:
    """The same sale more than once: same day, product, quantity, price, seller and region.
    Two equal sales on one day can happen, but in a sheet filled by hand it's more often a
    block of rows pasted twice, and every copy counts again in the revenue. Says how many
    times it shows up and how much the extra copies added."""
    cursor.execute("""
        SELECT date, product, quantity, price, seller, region, COUNT(*) AS times,
               (COUNT(*) - 1) * SUM(total) / COUNT(*) AS extra
        FROM sales
        GROUP BY date, product, quantity, price, seller, region
        HAVING COUNT(*) > 1
        ORDER BY extra DESC, date, product
        LIMIT ?
    """, (limit,))
    return _rows(cursor, ("date", "product", "quantity", "price", "seller", "region", "times", "extra"))


# a seller who sold this much less in the last month than in the one before
SELLER_DROP = 0.3


def seller_drops(cursor) -> dict | None:
    """Sellers who sold a lot less in the last month of the file than in the month before
    (30% or more, sold nothing at all included). The month total can look fine while one
    person is falling behind, out sick or lost their biggest client. Biggest loss in money
    first. None when the file doesn't have two months in a row at the end."""
    cursor.execute("SELECT DISTINCT strftime('%Y-%m', date) AS month FROM sales ORDER BY month DESC LIMIT 2")
    months = [r[0] for r in cursor.fetchall()]
    if len(months) < 2 or _next_month(months[1]) != months[0]:
        return None
    last, before = months
    cursor.execute("""
        SELECT seller,
               SUM(CASE WHEN strftime('%Y-%m', date) = ? THEN total ELSE 0 END) AS was,
               SUM(CASE WHEN strftime('%Y-%m', date) = ? THEN total ELSE 0 END) AS now
        FROM sales
        WHERE strftime('%Y-%m', date) IN (?, ?)
        GROUP BY seller
        HAVING was > 0 AND now <= ? * was
        ORDER BY was - now DESC, seller
    """, (before, last, before, last, 1 - SELLER_DROP))
    sellers = [{**s, "change": 100 * (s["now"] - s["was"]) / s["was"]}
               for s in _rows(cursor, ("seller", "was", "now"))]
    return {"month": last, "before": before, "sellers": sellers}


# days in a row with no sale at all, and how many times the usual wait between two sales
QUIET_DAYS = 7
QUIET_TIMES = 7


def quiet_stretches(cursor, limit: int = 5) -> list[dict]:
    """A week or more in the middle of the file with no sale by anyone. The shop may have been
    closed, but it's also what a forgotten file looks like when there's one per week or month,
    and the totals never show it. It has to be well over the usual wait between two days with
    sales, so a business that sells every other week isn't flagged for being itself."""
    cursor.execute("""
        SELECT before, after, CAST(julianday(after) - julianday(before) AS INTEGER) AS wait
        FROM (
            SELECT LAG(date) OVER (ORDER BY date) AS before, date AS after
            FROM (SELECT DISTINCT date FROM sales)
        )
        WHERE before IS NOT NULL
        ORDER BY wait DESC, before
    """)
    waits = _rows(cursor, ("last_before", "first_after", "wait"))
    # with only a few days in the file there's no "usual" to compare with
    if len(waits) < 4:
        return []
    usual = median(w["wait"] for w in waits)
    return [{"last_before": w["last_before"], "first_after": w["first_after"], "days": w["wait"] - 1}
            for w in waits if w["wait"] > QUIET_DAYS and w["wait"] >= QUIET_TIMES * usual][:limit]


def _next_month(year_month: str) -> str:
    year, month = map(int, year_month.split("-"))
    return f"{year + month // 12}-{month % 12 + 1:02d}"


def _month_name(year_month: str) -> str:
    year, month = year_month.split("-")
    return f"{MONTHS[int(month) - 1]}/{year}"


def format_report(stats: dict) -> str:
    lines = [
        "=" * 55,
        "  SALES REPORT",
        f"  Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "=" * 55,
    ]

    summary = stats["summary"]
    if summary["total_sales"] == 0:
        lines.append("\n  No sales found in the file.")
        lines.append("\n" + "=" * 55)
        return "\n".join(lines)

    lines.append(_title("OVERVIEW"))
    lines.append(f"  Period:             {summary['first_sale']} to {summary['last_sale']}")
    lines.append(f"  Total sales:        {summary['total_sales']}")
    lines.append(f"  Total revenue:      {format_money(summary['total_revenue'])}")
    lines.append(f"  Average ticket:     {format_money(summary['average_ticket'])}")
    lines.append(f"  Biggest sale:       {format_money(summary['biggest_sale'])}")
    lines.append(f"  Smallest sale:      {format_money(summary['smallest_sale'])}")
    lines.append(f"  Units sold:         {summary['units_sold']}")
    best = summary["best_day"]
    lines.append(f"  Best day:           {best['date']} ({format_money(best['revenue'])})")

    lines.append(_title("SALES BY CATEGORY"))
    lines.append(f"  {'Category':<15} {'Sales':>7} {'Revenue':>16} {'Avg Price':>14}")
    lines.append("  " + "-" * 53)
    for c in stats["categories"]:
        lines.append(f"  {c['category']:<15} {c['sales']:>7} {format_money(c['revenue']):>16} "
                     f"{format_money(c['average_price']):>14}")

    lines.append(_title(f"TOP {len(stats['top_products'])} PRODUCTS (by units)"))
    for i, p in enumerate(stats["top_products"], start=1):
        lines.append(f"  {i}. {p['product']:<26} {p['units']:>4} un. - {format_money(p['revenue'])}")

    lines.append(_title("BEST PRODUCT IN EACH CATEGORY (by revenue)"))
    for c in stats["category_leaders"]:
        lines.append(f"  {c['category']:<15} {c['product']:<26} {format_money(c['revenue']):>12}")

    lines.append(_title("SELLER RANKING"))
    lines.append(f"  {'Seller':<15} {'Sales':>7} {'Revenue':>16} {'Share':>7}")
    lines.append("  " + "-" * 48)
    for s in stats["sellers"]:
        share = f"{s['share']:.1f}%"
        lines.append(f"  {s['seller']:<15} {s['sales']:>7} {format_money(s['revenue']):>16} "
                     f"{share:>7}")

    lines.append(_title("SALES BY REGION"))
    for r in stats["regions"]:
        lines.append(f"  {r['region']:<15} {format_money(r['revenue']):>16}  ({r['sales']} sales, "
                     f"avg {format_money(r['average_ticket'])})")

    lines.append(_title("TOP SELLER IN EACH REGION"))
    for r in stats["region_leaders"]:
        lines.append(f"  {r['region']:<15} {r['seller']:<15} {format_money(r['revenue']):>16} "
                     f"{r['share']:>5.0f}% of the region")

    lines.append(_title("MONTHLY TREND"))
    biggest = max(m["revenue"] for m in stats["monthly"])
    for m in stats["monthly"]:
        # a month with few sales gets at least 1 block, otherwise it looks like nothing was sold
        bar = "█" * max(1, round(20 * m["revenue"] / biggest)) if biggest and m["revenue"] > 0 else ""
        change = f"{m['change']:+.0f}%" if m["change"] is not None else ""
        lines.append(f"  {_month_name(m['month']):<9} {format_money(m['revenue']):>16} {change:>6}  {bar}")

    lines.append(_title("SALES BY WEEKDAY"))
    for w in stats["weekdays"]:
        lines.append(f"  {w['day']:<10} {format_money(w['revenue']):>16}  ({w['sales']} sales)")

    pareto = stats.get("pareto")
    if pareto and pareto["of"] > 1:
        lines.append(_title("WHERE 80% OF THE MONEY COMES FROM"))
        lines.append(f"  {len(pareto['products'])} of {pareto['of']} products:")
        for p in pareto["products"][:10]:
            lines.append(f"  {p['product']:<26} {format_money(p['revenue']):>16} {p['share']:>5.1f}%")
        if len(pareto["products"]) > 10:
            lines.append(f"  ... and {len(pareto['products']) - 10} more")

    if stats.get("unusual"):
        lines.append(_title("SALES WAY ABOVE THE USUAL (typos?)"))
        for s in stats["unusual"]:
            lines.append(f"  {s['date']}  {s['product']:<20} {s['quantity']:>4} un. {format_money(s['total']):>14}"
                         f"  {s['times']:.1f}x the usual ({s['seller']})")

    if stats.get("price_gaps"):
        lines.append(_title("SAME PRODUCT, VERY DIFFERENT PRICES"))
        for g in stats["price_gaps"]:
            lines.append(f"  {g['product']:<20} {format_money(g['lowest']):>12} to {format_money(g['highest']):<12}"
                         f" cheapest on {g['cheapest_date']} by {g['cheapest_seller']}")

    if stats.get("repeated"):
        lines.append(_title("THE SAME SALE MORE THAN ONCE (pasted twice?)"))
        for r in stats["repeated"]:
            lines.append(f"  {r['date']}  {r['product']:<20} {r['quantity']:>4} un. x {format_money(r['price'])}"
                         f"  {r['times']}x by {r['seller']}, {format_money(r['extra'])} extra")

    drops = stats.get("seller_drops")
    if drops and drops["sellers"]:
        lines.append(_title(f"SELLING LESS IN {_month_name(drops['month']).upper()} "
                            f"THAN IN {_month_name(drops['before']).upper()}"))
        for s in drops["sellers"]:
            lines.append(f"  {s['seller']:<15} {format_money(s['was']):>14} -> {format_money(s['now']):<14}"
                         f" {s['change']:+.0f}%")

    if stats.get("quiet_stretches"):
        lines.append(_title("NO SALES AT ALL (a file missing?)"))
        for q in stats["quiet_stretches"]:
            lines.append(f"  {q['days']} days between {q['last_before']} and {q['first_after']}")

    if stats.get("stopped_selling"):
        lines.append(_title("NO SALES IN THE LAST 30 DAYS"))
        for p in stats["stopped_selling"]:
            lines.append(f"  {p['product']:<26} last sold {p['last_sale']} ({p['units_before']} un. before)")

    lines.append("\n" + "=" * 55)
    return "\n".join(lines)


def generate_report(conn: sqlite3.Connection, output_path: str, json_path: str | None = None,
                    html_path: str | None = None, top: int = 5) -> dict:
    stats = calculate_stats(conn, top)
    content = format_report(stats)

    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(content)

    if json_path:
        with open(json_path, 'w', encoding='utf-8') as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)

    if html_path:
        # imported here because html_report imports helpers from this file
        from src.html_report import format_html
        with open(html_path, 'w', encoding='utf-8') as f:
            f.write(format_html(stats))

    print(content)
    return stats
