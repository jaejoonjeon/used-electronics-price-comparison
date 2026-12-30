"""What does buying safety cost? Used vs refurbished vs retailer prices.

For one product it reports:
  1. eBay asking prices by condition: new, open box, certified refurbished,
     seller refurbished, used (median incl. shipping)
  2. The premium each condition carries over plain used
  3. Woot! (an Amazon company) retailer offers for the same product, by condition
  4. A reseller check: buy the cheapest Woot offer, sell it on eBay as used
     at the used median, after eBay fees and shipping

API keys come from environment variables (or Colab secrets):
  EBAY_CLIENT_ID, EBAY_CLIENT_SECRET, WOOT_API_KEY
A source whose keys are missing is skipped.

Example:
  python compare.py "iPhone 15 Pro 256GB" --exclude max --category phone --min-price 200
"""

from __future__ import annotations

import argparse
import os
import sys

import sources
from sources import CONDITION_TIERS, MIN_LISTINGS, POOLED_TIERS, REPORT_TIERS, TIER_LABELS

# Costs used in the reseller margin (checked Nov 19, 2026).
#
# eBay final value fee for sellers without a Store: 13.6% plus $0.40 per order
# over $10 in phones, tablets, laptops, headphones and consoles. eBay charges
# it on the total the buyer pays, including shipping and sales tax.
FEE_RATE_DEFAULT = 0.136
FIXED_FEE_DEFAULT = 0.40
# Buyer's sales tax, which eBay's fee is also charged on: the US
# population-weighted average combined rate (Tax Foundation, midyear 2026).
BUYER_TAX_DEFAULT = 0.0753
# Sales tax you pay when buying on Woot: New York City combined rate. Buying
# tax-free for resale needs a New York Certificate of Authority.
PURCHASE_TAX_DEFAULT = 0.08875
# Woot shipping: free standard shipping with Amazon Prime, which the project
# owner has. Without Prime it is $6 per order (use --woot-shipping 6).
WOOT_SHIPPING_DEFAULT = 0.0
# Your cost to ship the item to an eBay buyer: USPS Ground Advantage through
# eBay Labels, about zone 5, including the 2026 holiday surcharge (Oct 4, 2026
# to Jan 17, 2027), rounded up. Estimates by packed weight: phone ~1 lb,
# tablet and headphones ~2 lb, consoles and laptops ~4-5 lb.
SHIP_OUT_BY_CATEGORY = {"phone": 9.0, "tablet": 10.0, "headphones": 10.0,
                        "gaming": 12.0, "laptop": 12.0}
SHIP_OUT_UNKNOWN = 12.0


def ship_out_for(category):
    """Shipping cost estimate for a products.csv category (or None)."""
    return SHIP_OUT_BY_CATEGORY.get((category or "").strip().lower(), SHIP_OUT_UNKNOWN)


def ebay_token_cached(session, sandbox=False):
    """eBay token from the environment keys, fetched once per session.
    Returns None when the keys are missing."""
    cid, secret = os.getenv("EBAY_CLIENT_ID"), os.getenv("EBAY_CLIENT_SECRET")
    if not (cid and secret):
        return None
    cache = getattr(session, "_ebay_tokens", None)
    if cache is None:
        cache = {}
        try:
            session._ebay_tokens = cache
        except AttributeError:
            pass
    key = (cid.strip(), sandbox)
    if key not in cache:
        cache[key] = sources.ebay_token(session, cid.strip(), secret.strip(), sandbox=sandbox)
    return cache[key]


def ebay_tier(session, token, query, condition_ids, extra_exclude=None, allow=None,
              sandbox=False, category_id=None, min_price=None):
    """Search one set of condition IDs and summarize the matching listings."""
    raw = sources.ebay_search(session, query, token, condition_ids, sandbox=sandbox,
                              category_id=category_id, min_price=min_price)
    kept = sources.filter_results(raw, query, extra_exclude, allow, min_price)
    kept, n_outliers = sources.drop_price_outliers(kept)
    return summarize(kept, len(raw), n_outliers)


def summarize(kept, n_raw, n_outliers=0):
    """Counts and medians for a set of kept listings. The listings stay in
    memory only (for --show); they are never written to a file.
    `n_outliers` is how many listings were already dropped for a price far
    from the median (see sources.drop_price_outliers)."""
    totals = [r["price_usd"] + r["shipping_usd"] for r in kept]
    return {
        "n_raw": n_raw, "n": len(kept),
        "median_usd": sources.median_or_none(totals),
        "item_median_usd": sources.median_or_none([r["price_usd"] for r in kept]),
        "low_outliers": sources.low_outliers(totals),
        "n_outliers": n_outliers,
        "listings": kept,
    }


def ebay_by_condition(session, query, extra_exclude, sandbox=False, allow=None,
                      category_id=None, min_price=None):
    """One eBay search per condition tier. Returns ({tier: summary}, note)."""
    token = ebay_token_cached(session, sandbox)
    if token is None:
        return None, "skipped (no eBay keys)"
    out = {tier: ebay_tier(session, token, query, ids, extra_exclude, allow, sandbox,
                           category_id, min_price)
           for tier, ids in CONDITION_TIERS.items()}
    for pooled, parts in POOLED_TIERS.items():
        out[pooled] = summarize([r for t in parts for r in out[t]["listings"]],
                                sum(out[t]["n_raw"] for t in parts),
                                sum(out[t]["n_outliers"] for t in parts))
    return out, None


def show_listings(ebay, count, tiers=None):
    """Up to `count` kept listings per tier, spread from cheapest to most
    expensive, for checking by eye. Printed only, never saved."""
    lines = []
    for tier in tiers or [t for t in REPORT_TIERS if t not in POOLED_TIERS]:
        rows = sorted(ebay[tier]["listings"], key=lambda r: r["price_usd"] + r["shipping_usd"])
        if not rows:
            continue
        if len(rows) > count:
            step = (len(rows) - 1) / max(count - 1, 1)
            rows = [rows[round(i * step)] for i in range(count)] if count > 1 else [rows[len(rows) // 2]]
        lines.append(f"\n  {TIER_LABELS[tier]} ({ebay[tier]['n']} kept), cheapest to most expensive:")
        for r in rows:
            total = r["price_usd"] + r["shipping_usd"]
            link = (r.get("url") or "").split("?")[0]
            lines.append(f"    ${total:>8,.2f}  {sources.clean_title(r['title'])[:75]}")
            if link:
                lines.append(f"               {link}")
    return "\n".join(lines)


def woot_by_condition(session, query, extra_exclude,
                      feeds=("Electronics", "Computers"), allow=None,
                      feed_items=None):
    """Matching in-stock Woot offers, grouped by condition tier."""
    key = os.getenv("WOOT_API_KEY")
    if not key:
        return None, "skipped (no Woot key)"
    found = sources.woot_search(session, key.strip(), query, extra_exclude, feeds,
                                allow=allow, feed_items=feed_items)
    by_tier = {}
    for r in found["results"]:
        by_tier.setdefault(r["tier"], []).append(r)
    summary = {tier: {"n": len(rows),
                      "min_usd": min(x["price_usd"] for x in rows),
                      "cheapest": min(rows, key=lambda x: x["price_usd"])}
               for tier, rows in by_tier.items()}
    return {"n_feed": found["n_feed"], "n_offers": found["n_offers"],
            "by_tier": summary}, None


def usd(x):
    """Right-aligned dollar amount, e.g. '    $820' or '   -$132'."""
    text = f"-${-x:,.0f}" if x < 0 else f"${x:,.0f}"
    return f"{text:>8}"


WOOT_LABELS = {"new": "New", "open_box": "Open box", "refurbished": "Refurbished",
               "used": "Used", "unknown": "Condition not stated"}


def premium(price, base):
    """Dollar and percent premium of `price` over `base`."""
    return price - base, price / base - 1


def resale_margin(buy_price, sell_price, fee_rate=FEE_RATE_DEFAULT,
                  fixed_fee=FIXED_FEE_DEFAULT, ship_out=0.0, buyer_tax=0.0,
                  purchase_tax=0.0, buy_shipping=0.0):
    """Profit from buying an item and reselling it on eBay.

    sell_price: what the eBay buyer pays before tax, shipping included
    fee:        fee_rate x (sell_price + buyer's sales tax) + fixed_fee
    cost:       buy_price x (1 + purchase_tax) + buy_shipping
    """
    fee = fee_rate * sell_price * (1 + buyer_tax) + fixed_fee
    cost = buy_price * (1 + purchase_tax) + buy_shipping
    return sell_price - fee - ship_out - cost


def margin_breakdown(buy_price, sell_price, fee_rate, fixed_fee, ship_out,
                     buyer_tax, purchase_tax, buy_shipping):
    """The margin's parts, for printing."""
    fee = fee_rate * sell_price * (1 + buyer_tax) + fixed_fee
    tax = buy_price * purchase_tax
    return {"sell": sell_price, "fee": fee, "ship_out": ship_out, "buy": buy_price,
            "tax": tax, "buy_shipping": buy_shipping,
            "margin": resale_margin(buy_price, sell_price, fee_rate, fixed_fee, ship_out,
                                    buyer_tax, purchase_tax, buy_shipping)}


def report(query, ebay, woot, notes, fee_rate=FEE_RATE_DEFAULT,
           fixed_fee=FIXED_FEE_DEFAULT, ship_out=SHIP_OUT_UNKNOWN,
           woot_shipping=WOOT_SHIPPING_DEFAULT, buyer_tax=BUYER_TAX_DEFAULT,
           purchase_tax=PURCHASE_TAX_DEFAULT):
    lines = [f"\n=== {query} ==="]
    used = (ebay or {}).get("used", {}).get("median_usd")
    new = (ebay or {}).get("new", {}).get("median_usd")

    lines.append("\neBay asking prices by condition (median incl. shipping):")
    if not ebay:
        lines.append(f"  {notes['ebay']}")
    else:
        for tier in REPORT_TIERS:
            s = ebay[tier]
            label = f"  {TIER_LABELS[tier]:<26}"
            if not s["median_usd"]:
                lines.append(f"{label}no matches ({s['n_raw']} found)")
                continue
            line = f"{label}{usd(s['median_usd'])}   {s['n']} of {s['n_raw']} kept"
            if used and tier != "used":
                d, pct = premium(s["median_usd"], used)
                line += f"   {d:+,.0f} ({pct:+.0%}) vs used"
            if s["n"] < MIN_LISTINGS:
                line += f"   [under {MIN_LISTINGS} listings: unreliable]"
            if s.get("n_outliers"):
                line += f"   [{s['n_outliers']} far-off price(s) dropped]"
            if s["low_outliers"]:
                line += f"   [{s['low_outliers']} suspiciously cheap]"
            lines.append(line)

    lines.append("\nWoot! retailer offers (lowest in-stock price):")
    if not woot:
        lines.append(f"  {notes['woot']}")
    elif not woot["by_tier"]:
        lines.append(f"  no matching in-stock offers among {woot['n_feed']} live offers"
                     " (Woot runs limited-time deals, so check again later)")
    else:
        for tier, s in sorted(woot["by_tier"].items(), key=lambda kv: kv[1]["min_usd"]):
            label = WOOT_LABELS.get(tier, tier)
            total = s["min_usd"] + woot_shipping
            line = f"  {label:<24}{usd(total)}   {s['n']} offer(s)"
            if used:
                d, pct = premium(total, used)
                line += f"   {d:+,.0f} ({pct:+.0%}) vs eBay used"
            lines.append(line)
            lines.append(f"    e.g. {s['cheapest']['title'][:70]} ({s['cheapest']['condition']})")
        lines.append("  Woot shipping: free with Amazon Prime (use --woot-shipping 6 without Prime)."
                     if not woot_shipping else
                     f"  Prices include Woot shipping of ${woot_shipping:,.2f}.")

    sell = used
    if woot and woot.get("by_tier") and sell:
        cheapest = min(woot["by_tier"].values(), key=lambda s: s["min_usd"])
        b = margin_breakdown(cheapest["min_usd"], sell, fee_rate, fixed_fee, ship_out,
                             buyer_tax, purchase_tax, woot_shipping)
        cost = b["buy"] + b["tax"] + b["buy_shipping"]
        lines.append("\nReseller check: buy the cheapest Woot offer, sell on eBay as used:")
        rows = [
            ("Sell at eBay used median (incl. shipping)", b["sell"]),
            (f"- eBay fee: {fee_rate:.1%} of price + {buyer_tax:.2%} buyer tax, "
             f"+ ${fixed_fee:.2f}", -b["fee"]),
            ("- Your shipping to the buyer", -b["ship_out"]),
            (f"- Woot: ${b['buy']:,.2f} + {purchase_tax:.3%} sales tax "
             f"+ ${b['buy_shipping']:,.2f} shipping", -cost),
            ("= Estimated margin", b["margin"]),
        ]
        for label, amount in rows:
            lines.append(f"  {label:<62}{usd(amount)}")
        lines.append(f"  That is {b['margin'] / cost:+.0%} on cost. Verdict: "
                     + ("worth a closer look" if b["margin"] > 0 else "not worth it at these prices"))

    if new and used:
        lines.append(f"\nUsed on eBay is {1 - used / new:.0%} below new on eBay.")
    lines.append("\nReminders: eBay and Woot show asking prices, not sold prices. "
                 "Condition labels are defined differently on each site. A used "
                 "device you resell ships by ground only (USPS rules for lithium "
                 "batteries in used devices).")
    return "\n".join(lines)


def main(argv=None, session=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("query", help='product, e.g. "iPhone 15 Pro 256GB"')
    p.add_argument("--exclude", nargs="*", default=None,
                   help="extra words that rule a result out, e.g. max mini")
    p.add_argument("--allow", nargs="*", default=None,
                   help="default excluded words to allow, e.g. case (AirPods)")
    p.add_argument("--category", default=None,
                   help="phone, tablet, laptop, headphones, gaming, or an eBay category ID")
    p.add_argument("--min-price", type=float, default=None,
                   help="drop eBay listings priced below this (USD), e.g. accessories")
    p.add_argument("--products", default="products.csv",
                   help="if the query is a row in this file, its exclude, allow, category "
                        "and min_price are used unless you give them here")
    p.add_argument("--show", type=int, default=0, metavar="N",
                   help="print N listings per condition (cheapest to most expensive) "
                        "with links, to check the matching by eye; nothing is saved")
    p.add_argument("--fee-rate", type=float, default=FEE_RATE_DEFAULT,
                   help="eBay final value fee as a share (default 0.136)")
    p.add_argument("--fixed-fee", type=float, default=FIXED_FEE_DEFAULT,
                   help="eBay fee per order in USD (default 0.40)")
    p.add_argument("--ship-out", type=float, default=None,
                   help="what you pay to ship to your eBay buyer, in USD "
                        "(default: estimate for the product's category, $9 to $12)")
    p.add_argument("--woot-shipping", type=float, default=WOOT_SHIPPING_DEFAULT,
                   help="Woot shipping on your purchase (default 0 with Amazon Prime; 6 without)")
    p.add_argument("--buyer-tax", type=float, default=BUYER_TAX_DEFAULT,
                   help="buyer's sales tax, which eBay's fee is charged on (default 0.0753)")
    p.add_argument("--purchase-tax", type=float, default=PURCHASE_TAX_DEFAULT,
                   help="sales tax you pay on Woot (default 0.08875, New York City)")
    p.add_argument("--no-woot", action="store_true",
                   help="skip Woot (eBay only), e.g. when the Woot key is refused")
    p.add_argument("--woot-feeds", nargs="*", default=["Electronics", "Computers"],
                   help="Woot categories to search (Electronics, Computers, All, ...)")
    p.add_argument("--sandbox", action="store_true", help="use eBay sandbox (mock data)")
    args = p.parse_args(argv)
    apply_product_defaults(args)

    if session is None:
        import requests
        session = requests.Session()
    notes = {}
    ebay, notes["ebay"] = ebay_by_condition(session, args.query, args.exclude,
                                            args.sandbox, allow=args.allow,
                                            category_id=sources.ebay_category_id(args.category),
                                            min_price=args.min_price)
    # A Woot failure (key refused, limit reached) must not hide the eBay results.
    woot = None
    if args.no_woot:
        notes["woot"] = "skipped (--no-woot)"
    else:
        try:
            woot, notes["woot"] = woot_by_condition(session, args.query, args.exclude,
                                                    tuple(args.woot_feeds), allow=args.allow)
        except sources.SourceError as e:
            notes["woot"] = f"unavailable: {e}"
    ship_out = args.ship_out if args.ship_out is not None else ship_out_for(args.category)
    print(report(args.query, ebay, woot, notes, args.fee_rate, args.fixed_fee,
                 ship_out, args.woot_shipping, args.buyer_tax, args.purchase_tax))
    if args.show and ebay:
        print("\nListings used (shown only, not saved):" + show_listings(ebay, args.show))
    return 0


def find_product_row(query, products):
    """The products.csv row for a query: an exact match, or else the only row
    that contains every word of the query ("MacBook Air M2 256GB" finds
    "MacBook Air M2 8GB 256GB"). Returns (row, candidates); row is None when
    there is no exact match and zero or several rows contain the query."""
    q = query.lower()
    for prod in products:
        if prod["query"].lower() == q:
            return prod, [prod]
    words = set(q.split())
    candidates = [p for p in products
                  if words <= set(p["query"].lower().split())
                  # a row that excludes a word you asked for cannot be meant
                  and not words & {w.lower() for w in p["exclude"]}]
    return (candidates[0] if len(candidates) == 1 else None), candidates


def apply_product_defaults(args):
    """Fill settings the user did not give from the matching products.csv row."""
    row, candidates = None, []
    if args.products and os.path.exists(args.products):
        import batch
        row, candidates = find_product_row(args.query, batch.load_products(args.products))
        if row and row["query"].lower() != args.query.lower():
            print(f"No row in {args.products} is called \"{args.query}\"; using the settings "
                  f"of \"{row['query']}\", the only row with all its words.")
        elif not row:
            names = "; ".join(f"\"{c['query']}\"" for c in candidates)
            print(f"Note: no row in {args.products} matches \"{args.query}\", so only the "
                  "default filters are used"
                  + (f". Several rows could fit: {names}. Use one of those names." if candidates
                     else ". Add a row, or give --exclude, --category and --min-price."))
    if row:
        print(f"Using settings from {args.products} for \"{row['query']}\" "
              "(override with --exclude, --allow, --category, --min-price).")
    args.exclude = args.exclude if args.exclude is not None else (row["exclude"] if row else [])
    args.allow = args.allow if args.allow is not None else (row["allow"] if row else [])
    args.category = args.category if args.category is not None else (row["category"] if row else "")
    if args.min_price is None and row:
        args.min_price = row["min_price"]


if __name__ == "__main__":
    sys.exit(main())
