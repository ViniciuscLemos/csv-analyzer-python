# Sales CSV Analyzer

![Tests](https://github.com/ViniciuscLemos/csv-analyzer-python/actions/workflows/tests.yml/badge.svg)

A Python program that reads a sales CSV, loads the data into a SQLite database and generates a report with the queries written in SQL.

You don't need to install anything besides Python (3.10+).

## Running

```bash
python main.py
```

If there's no CSV at `data/sales.csv`, it generates one with 200 made-up sales. The report goes to `output/report.txt` and also shows up in the terminal.

The report has:
- total revenue and average ticket
- sales by category and by region, and the top seller in each region with how much of the region's money is theirs (a region that depends on one person shows up here)
- the best-selling products, and the one that brought the most money in each category
- the seller ranking
- a simple text chart with the revenue for each month
- sales way above the usual for that product (3 times the median or more), which in a typed spreadsheet is often a typo like 70 units instead of 7
- the same product sold at very different prices (the highest 1.5 times the lowest or more), with who sold it cheapest and when, which catches a discount nobody approved or a price typed as 9.90 instead of 99.00
- the same sale more than once (same day, product, quantity, price, seller and region), how many times and how much the extra copies added, since in a sheet filled by hand that's usually a block of rows pasted twice
- where 80% of the money comes from: the few products that bring most of it, biggest first (the "80/20" check)
- the sellers who sold a lot less in the last month of the file than in the month before (30% or more, or nothing at all), biggest loss first, since the month total can look fine while one person is falling behind
- a week or more in the middle of the file with no sale by anyone, when that's well over the usual wait between sales: the shop was closed, or one of the files (a week, a month) was left out
- the products that sold before but not in the last 30 days of the file, oldest first (counted from the last sale in the file, so an old CSV still makes sense)

Options:

```bash
python main.py --csv my_sales.csv          # use another file
python main.py --csv jan.csv feb.csv mar.csv   # several files read as one (a file per month, say)
python main.py --generate 1000 --seed 42   # generate a new CSV
python main.py --json                      # also save it as JSON
python main.py --html                      # also save a page with charts
python main.py --open                      # same, and opens it in the browser at the end
python main.py --top 10                    # top 10 products instead of 5
python main.py --from 2024-06-01 --to 2024-06-30   # only one period
python main.py --from 01/06/2024 --to 30/06/2024   # the same, written the Brazilian way
python main.py --category books            # only one category
python main.py --seller "ana lima"          # only one seller (case doesn't matter)
python main.py --region south              # only one region
```

## What the report looks like

A run with 200 generated sales (`python main.py --generate 200 --seed 3`):

<p>
  <img src="docs/screenshot-run.png" alt="Importing the CSV and the start of the report" width="49%">
  <img src="docs/screenshot-report.png" alt="Seller ranking, sales by region and the monthly chart" width="49%">
</p>

With `--html` the same report also goes to `output/report.html`, a single page with the charts (plain HTML and CSS, no library, so it opens offline). It follows the system's dark mode too. The checks from the text report (possible typos, odd prices, rows pasted twice, sellers falling behind, days with no sales, products that stopped selling) come together in a "Worth a look" card at the end, which only shows up when there's something in it.

![The HTML report with revenue by month, category, region and the rankings](docs/screenshot-html.png)

## CSV format

```
date,product,category,quantity,price,seller,region
2024-03-10,Laptop,Electronics,1,2500.00,Ana Lima,Southeast
```

The date can be `YYYY-MM-DD` or `DD/MM/YYYY` (how a spreadsheet in Portuguese writes it), and the price can be written with a dot or a comma, with a currency symbol in front (`$1,234.50`, `R$ 1.234,50`) or without. The separator can be a comma, a semicolon (that is how Excel saves the file in some languages) or a tab. If a row is wrong, the program skips it and tells you which one and why. Completely empty lines (Excel likes to leave a few `,,,,,,` at the end) are just ignored. Names in different case (`Ana Lima` and `ana lima`) count as the same seller, product, category or region, kept the way they first appear. The column names can be in any case (`Date`, `PRICE`...), since a file exported from a spreadsheet often comes capitalized.

## Tests

```bash
python -m unittest discover -s tests
```

## Files

```
main.py
src/database.py        creates the database and imports the CSV
src/analyzer.py        queries and building the report
src/csv_generator.py   generates the sample data
src/html_report.py     the HTML version of the report
```
