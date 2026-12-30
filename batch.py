"""Run the comparison for a list of products and save one summary row each.

Usage:
  python batch.py --products products.csv --out results/summary.csv

products.csv columns: query, exclude, allow, category, min_price
  exclude / allow: words separated by spaces (see compare.py --help)
  category: phone, tablet, laptop, headphones or gaming; limits eBay to that
            category so accessories are left out (blank = all categories)
  min_price: eBay listings below this price in USD are dropped (blank = none)

Each run appends one row per product to the output CSV, stamped with today's
date (UTC). Only summary numbers are saved (counts, medians, lowest Woot
price), never individual listings, titles, sellers or links. Tiers with fewer
than 10 listings are named in the thin_tiers column.

If a Woot key is set, the run then does the Woot-first comparison as well
(see woot_first.py) and saves it to woot_first.csv next to the summary.
Pass --no-woot-first to skip it.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import os
import sys

import compare
import sources
from sources import MIN_LISTINGS, REPORT_TIERS

WOOT_TIERS = ("new", "open_box", "refurbished", "used")


def fieldnames() -> list[str]:
    cols = ["date", "query", "category"]
    for tier in REPORT_TIERS:
        cols += [f"ebay_{tier}_n", f"ebay_{tier}_median_usd"]
        if tier != "used":
            cols.append(f"ebay_{tier}_premium_vs_used_pct")
    cols += [f"woot_{t}_min_usd" for t in WOOT_TIERS]
    cols += ["woot_matching_offers", "thin_tiers", "error"]
    return cols


def _price(text):
    try:
        return float(text) if text and str(text).strip() else None
    except ValueError:
        return None


def load_products(path: str) -> list[dict]:
    """Read the product list. Lines starting with # are ignored."""
    with open(path, newline="", encoding="utf-8") as f:
        lines = [line for line in f if not line.lstrip().startswith("#")]
    out = []
    for r in csv.DictReader(lines):
        query = (r.get("query") or "").strip()
        if query:
            out.append({"query": query,
                        "exclude": (r.get("exclude") or "").split(),
                        "allow": (r.get("allow") or "").split(),
                        "category": (r.get("category") or "").strip(),
                        "min_price": _price(r.get("min_price"))})
    return out


def _num(x, digits=2):
    return "" if x is None else round(x, digits)


def summary_row(product: dict, ebay: dict | None, woot: dict | None,
                date: str, error: str = "") -> dict:
    row = {"date": date, "query": product["query"],
           "category": product["category"], "error": error}
    used = (ebay or {}).get("used", {}).get("median_usd")
    for tier in REPORT_TIERS:
        s = (ebay or {}).get(tier)
        row[f"ebay_{tier}_n"] = s["n"] if s else ""
        row[f"ebay_{tier}_median_usd"] = _num(s["median_usd"]) if s else ""
        if tier != "used":
            pct = (s["median_usd"] / used - 1) * 100 if s and s["median_usd"] and used else None
            row[f"ebay_{tier}_premium_vs_used_pct"] = _num(pct, 1)
    by_tier = (woot or {}).get("by_tier", {})
    for t in WOOT_TIERS:
        row[f"woot_{t}_min_usd"] = _num(by_tier[t]["min_usd"]) if t in by_tier else ""
    row["woot_matching_offers"] = woot["n_offers"] if woot else ""
    thin = [f"{t}:{ebay[t]['n']}" for t in REPORT_TIERS
            if ebay and ebay[t]["n"] and ebay[t]["n"] < MIN_LISTINGS]
    row["thin_tiers"] = " ".join(thin)
    return row


def append_rows(path: str, rows: list[dict], fields: list[str] | None = None) -> None:
    """Append rows to a CSV, keeping one set of rows per date: if the file
    already has rows for a date being written (an earlier run the same day),
    those rows are replaced, so the history never double-counts a day.

    If the file was written by an older version with different columns, it is
    renamed (kept, not deleted) and a new file starts, so columns never mix."""
    fields = fields or fieldnames()
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        with open(path, newline="", encoding="utf-8") as f:
            header = next(csv.reader(f), [])
        if header != fields:
            root, ext = os.path.splitext(path)
            old = f"{root}_old_columns{ext}"
            n = 2
            while os.path.exists(old):
                old, n = f"{root}_old_columns_{n}{ext}", n + 1
            os.rename(path, old)
            print(f"Note: {path} had different columns (older version); kept it as {old}.")
    dates = {str(r.get("date")) for r in rows}
    if os.path.exists(path) and os.path.getsize(path) > 0:
        with open(path, newline="", encoding="utf-8") as f:
            old_rows = list(csv.DictReader(f))
        kept = [r for r in old_rows if r.get("date") not in dates]
        if len(kept) < len(old_rows):
            print(f"Note: replaced {len(old_rows) - len(kept)} earlier rows from "
                  f"{', '.join(sorted(dates))} in {path} (one run per day is kept).")
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=fields)
                w.writeheader()
                w.writerows(kept)
    new_file = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new_file:
            w.writeheader()
        w.writerows(rows)


def print_table(rows: list[dict]) -> None:
    def cell(r, tier, width, money=False):
        v = r[f"ebay_{tier}_median_usd"] if money else r[f"ebay_{tier}_premium_vs_used_pct"]
        if v in ("", None):
            return "-".rjust(width)
        n = r[f"ebay_{tier}_n"]
        star = "*" if n != "" and n < MIN_LISTINGS else ""
        return ((f"${v:,.0f}" if money else f"{v:+.0f}%") + star).rjust(width)

    cols = [("open_box", "Open box"), ("certified_refurb", "Certified"),
            ("refurb_excellent", "Ref Exc"), ("refurb_very_good", "Ref VG"),
            ("refurb_good", "Ref Good"), ("refurbished", "Ref all"), ("new", "New")]
    print(f"\n{'Product':<26}{'Used':>9}" + "".join(f"{h:>10}" for _, h in cols)
          + f"{'Woot min':>10}")
    for r in rows:
        woot = [r[f"woot_{t}_min_usd"] for t in WOOT_TIERS if r[f"woot_{t}_min_usd"] != ""]
        line = (f"{r['query'][:25]:<26}{cell(r, 'used', 9, money=True)}"
                + "".join(cell(r, t, 10) for t, _ in cols)
                + f"{(f'${min(woot):,.0f}' if woot else '-'):>10}")
        if r["error"]:
            line += f"   error: {r['error'][:60]}"
        print(line)
    print("\nPercentages are the premium over the eBay used median. Ref Exc / VG / Good = "
          "eBay's Excellent, Very Good and Good refurbished grades; Ref all = every seller-"
          "refurbished grade together (certified refurbished is separate).")
    print(f"* = fewer than {MIN_LISTINGS} listings: too few to trust.")


def main(argv=None, session=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--products", default="products.csv")
    p.add_argument("--out", default="results/summary.csv")
    p.add_argument("--woot-feeds", nargs="*", default=["Electronics", "Computers"])
    p.add_argument("--no-woot", action="store_true",
                   help="skip Woot even if WOOT_API_KEY is set (Woot stopped issuing "
                        "API keys on Nov 20, 2026)")
    p.add_argument("--sandbox", action="store_true", help="use eBay sandbox (mock data)")
    p.add_argument("--no-woot-first", action="store_true",
                   help="skip the Woot-first comparison")
    p.add_argument("--woot-out", default=None,
                   help="where to save Woot-first rows (default: woot_first.csv next to --out)")
    p.add_argument("--max-woot-products", type=int, default=40)
    p.add_argument("--include-laptops", action="store_true",
                   help="also price Woot laptops (off by default: one laptop model "
                        "name covers too many configurations to compare)")
    p.add_argument("--woot-shipping", type=float, default=compare.WOOT_SHIPPING_DEFAULT,
                   help="Woot shipping per order for the Woot-first margin "
                        "(default 0 with Amazon Prime; 6 without)")
    p.add_argument("--show", type=int, default=0, metavar="N",
                   help="print N listings per condition for each product, to check the "
                        "matching by eye (printed only, never saved)")
    args = p.parse_args(argv)

    if session is None:
        import requests
        session = requests.Session()
    if not (os.getenv("EBAY_CLIENT_ID") and os.getenv("EBAY_CLIENT_SECRET")):
        print("eBay keys missing: set EBAY_CLIENT_ID and EBAY_CLIENT_SECRET (Colab Secrets, "
              "with notebook access on). Nothing was saved.")
        return 1
    products = load_products(args.products)
    date = datetime.datetime.now(datetime.timezone.utc).date().isoformat()

    # Download the Woot feeds once and reuse them for every product.
    feed_items, woot_error = None, ""
    key = None if args.no_woot else os.getenv("WOOT_API_KEY")
    if key:
        try:
            feed_items = []
            for feed in args.woot_feeds:
                feed_items.extend(sources.woot_feed(session, key.strip(), feed))
        except sources.SourceError as e:
            feed_items, woot_error = None, f"Woot: {e}"

    rows = []
    for prod in products:
        ebay = woot = None
        errors = [woot_error] if woot_error else []
        try:
            ebay, _ = compare.ebay_by_condition(
                session, prod["query"], prod["exclude"], args.sandbox, allow=prod["allow"],
                category_id=sources.ebay_category_id(prod["category"]),
                min_price=prod["min_price"])
        except sources.SourceError as e:
            errors.append(f"eBay: {e}")
        if feed_items is not None:
            try:
                woot, _ = compare.woot_by_condition(session, prod["query"], prod["exclude"],
                                                    tuple(args.woot_feeds), allow=prod["allow"],
                                                    feed_items=feed_items)
            except sources.SourceError as e:
                errors.append(f"Woot: {e}")
        rows.append(summary_row(prod, ebay, woot, date, "; ".join(errors)))
        if args.show and ebay:
            print(f"\n=== {prod['query']}: listings used (shown only, not saved) ==="
                  + compare.show_listings(ebay, args.show))

    append_rows(args.out, rows)
    print_table(rows)
    print(f"\nSaved {len(rows)} rows to {args.out} ({date}).")

    if feed_items is not None and not args.no_woot_first:
        import woot_first  # imported here: woot_first itself imports this module
        woot_out = args.woot_out or os.path.join(os.path.dirname(args.out), "woot_first.csv")
        try:
            wrows, titles = woot_first.run(session, key.strip(), feed_items, date,
                                           args.sandbox, args.max_woot_products,
                                           woot_shipping=args.woot_shipping,
                                           include_laptops=args.include_laptops)
            append_rows(woot_out, wrows, woot_first.fieldnames())
            woot_first.print_table(wrows, titles)
            print(f"\nSaved {len(wrows)} Woot-first rows to {woot_out}.")
        except Exception as e:  # noqa: BLE001 - Woot's response shapes are not fully documented
            print(f"\nWoot-first skipped ({type(e).__name__}): {e}. The product table above was saved.")
    if key:
        print(f"\nWoot API requests this run: {sources.woot_requests_made(session)} "
              f"(Woot allows {sources.WOOT_DAILY_QUOTA:,} a day, reset at 00:00 UTC).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
