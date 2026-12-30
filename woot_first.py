"""Woot-first comparison: start from what Woot is selling today, then price it on eBay.

The product list in products.csv rarely overlaps with Woot's small, rotating
catalog, so this mode works the other way round. For each in-stock Woot item
in the chosen categories it:

  1. turns the item title into a short search query
     ("Apple iPhone 14 Pro 128GB Unlocked - Black (Refurbished)" -> "iPhone 14 Pro 128GB")
  2. finds eBay asking prices for the same condition and for plain used
  3. compares the Woot price with both, and estimates the margin from buying
     on Woot and reselling on eBay as used

Each run appends one row per Woot product to results/woot_first.csv: the
derived query, Woot's price and condition, and eBay counts and medians only
(no eBay titles, links or sellers). Rows whose eBay tiers have fewer than
MIN_LISTINGS listings are marked "low" confidence.

Usage:
  python woot_first.py --out results/woot_first.csv --max-products 40
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import sys

import batch
import compare
import sources
from sources import CONDITION_TIERS, MIN_LISTINGS

# eBay condition IDs to compare each Woot condition against.
SAME_TIER_IDS = {
    "new": CONDITION_TIERS["new"],
    "open_box": CONDITION_TIERS["open_box"],
    "refurbished": sources.REFURB_IDS,   # certified and every seller-refurbished grade
    "used": CONDITION_TIERS["used"],
}

# Words dropped when turning a Woot title into a search query: conditions,
# filler, and product-type words that eBay sellers often leave out.
NOISE_WORDS = {
    "apple", "refurbished", "renewed", "unlocked", "open", "box", "new", "used",
    "pre", "owned", "preowned", "grade", "certified", "excellent", "good", "fair",
    "condition", "factory", "choose", "your", "color", "colors", "storage",
    "capacity", "size", "and", "or", "with", "the", "for", "of", "in", "a",
    "wireless", "bluetooth", "noise", "cancelling", "canceling", "headphones",
    "earbuds", "laptop", "notebook", "smartphone", "phone", "tablet", "speaker",
    "wifi", "wi", "fi", "only", "version", "edition", "model",
    "gen", "generation", "inch", "ssd", "ram", "chip", "memory",
    # colours and screen terms that sellers word differently or leave out
    "black", "white", "silver", "gray", "grey", "gold", "blue", "purple", "pink",
    "green", "red", "yellow", "midnight", "starlight", "graphite", "space", "rose",
    "touch", "touchscreen", "fhd", "qhd", "uhd", "wuxga", "2in1", "us", "pc", "ai",
    "sand", "orange", "cosmic", "warm", "cool", "natural", "titanium", "navy", "teal",
    "coral", "lavender", "mint", "cream", "beige", "charcoal", "jet", "matte",
    "platinum", "bronze", "copper", "champagne", "sage", "olive", "ivory", "slate",
    "stone", "sky", "deep", "light", "dark", "frost", "storm", "carbon",
    # audio and form-factor words
    "earbud", "inear", "true", "overear", "onear", "sport", "lcd", "led",
}

# Words rewritten so they match how eBay sellers write them.
WORD_ALIASES = {"cell": "Cellular"}

# Categories priced first: their models are standard, so a Woot item and an
# eBay listing with the same name are the same product. Laptops come later
# because one model name covers many configurations.
CATEGORY_PRIORITY = {"phone": 0, "tablet": 0, "headphones": 0, "gaming": 0, "laptop": 1}


def is_sku(word: str) -> bool:
    """Retailer stock codes that eBay titles never contain: Woot codes
    (Z-LT-DELL-..., LT-HP-...-RE), HP model numbers (16-bh0095cl), Apple part
    numbers (MH9G4LL/A), UPCs and long Lenovo-style codes (83UL0004US).
    Model names with one hyphen, like WH-1000XM5, are kept."""
    w = word.lower()
    alnum = re.sub(r"[^a-z0-9]", "", w)
    digits = sum(ch.isdigit() for ch in alnum)
    return (w.startswith(("z-lt", "lt-")) or w.count("-") >= 2
            or bool(re.fullmatch(r"\d{2}-[a-z]{2}\d{4}[a-z]{2,3}", w))
            or bool(re.fullmatch(r"m[a-z0-9]{3,4}(ll/?a)?", w)) and digits >= 1
               and sum(ch.isalpha() for ch in alnum) >= 3
            or (alnum.isdigit() and len(alnum) >= 6)
            or (len(alnum) >= 10 and digits >= 3)          # 83UL0004US, WHULT900NW
            or (len(alnum) >= 12 and digits >= 1))         # JBLLIVEBUDS3BLKAM

# Model-family words. Any of these not in the query is excluded, so
# "iPhone 14 Pro" does not pick up "iPhone 14 Pro Max" listings.
VARIANT_WORDS = ["pro", "max", "plus", "mini", "ultra", "lite", "fe", "air"]

# Woot items that are multi-packs or bundles are not comparable to one unit.
SKIP_WORDS = ["pack", "bundle", "lot of", "set of", "kit"]

# For a refurbished Woot item, the one eBay refurbished search is also split by
# grade (no extra API calls), to show which eBay grade the Woot price matches.
REFURB_GRADES = ["certified_refurb", "refurb_excellent", "refurb_very_good",
                 "refurb_good", "seller_refurb"]

# eBay listings priced below this share of the Woot price are treated as parts
# or accessories and dropped.
FLOOR_SHARE = 0.3


def _storage_gb(token: str) -> float | None:
    m = sources.STORAGE_RE.fullmatch(token)
    if not m:
        return None
    return float(m.group(1)) * (1024 if m.group(2) == "tb" else 1)


def _clean_words(text: str) -> list[str]:
    """Words of a title's main part, before the first bracket, dash, comma or
    "with": stock codes, decimals (13.6", 2.8K), single letters, filler,
    colours and storage sizes removed; ordinals and sizes written as numbers
    (10th -> 10, 13IN -> 13); repeated words dropped."""
    head = re.split(r"\(|\[| - | – | — |,|\||\bw/|\bwith\b", text, maxsplit=1, flags=re.I)[0]
    words = []
    for raw in head.split():
        word = raw.strip(",;:()[]\"'")
        if re.search(r"\d\.\d", word) or is_sku(word):
            continue
        word = re.sub(r"[^\w\-+]", "", word).strip("-")
        ordinal = re.fullmatch(r"(\d+)(?:st|nd|rd|th|in|inch)", word, flags=re.I)
        if ordinal:
            word = ordinal.group(1)       # 10th -> 10, 13IN -> 13
        key = re.sub(r"[^a-z0-9]", "", word.lower())
        if (not key or key in NOISE_WORDS or _storage_gb(key)
                or (len(key) == 1 and not key.isdigit())):
            continue
        word = WORD_ALIASES.get(key, word)
        if word.lower() in (w.lower() for w in words):
            continue                      # "Dell ... Dell": brand repeated after a code
        words.append(word)
    return words


def _key(word: str) -> str:
    return re.sub(r"[^a-z0-9]", "", word.lower())


def woot_query(title: str, offer_title: str | None = None, max_words: int = 6) -> str:
    """Turn a Woot item title into a short eBay search query.

    Woot item titles are often cut short and end with a colour ("Beats
    Powerbeats Pro 2 Earbud Quick", "iPad Air 13 M4 Cell Starli"). When the
    offer's own title is given, only words that also appear in it are kept, so
    colours and cut-off words drop out; storage and generation are then added
    back from the item title. Without an offer title, a final word that is a
    cut-off filler word ("Headph", "Bla") is dropped.

    - adds the largest storage size in the title (for a laptop, the SSD, not the RAM)
    - adds the generation number if the title gives one in brackets,
      e.g. "AirPods Pro (2nd Generation)" -> "AirPods Pro 2"
    """
    title = sources.clean_title(title)
    words = _clean_words(title)
    if offer_title:
        offer_keys = {_key(w) for w in _clean_words(sources.clean_title(offer_title))}
        offer_keys |= {_key(w) for w in sources.clean_title(offer_title).split()}
        shared = [w for w in words if _key(w) in offer_keys]
        if len(shared) >= 2:
            words = shared
    if words and words[-1].isalpha() and len(words[-1]) >= 3 and any(
            n.startswith(_key(words[-1])) and n != _key(words[-1]) for n in NOISE_WORDS):
        words = words[:-1]                # cut-off word such as "Headph" or "Bla"
    words = words[:max_words]
    generation = re.search(r"\b(\d+)(?:st|nd|rd|th)\s*gen", title, flags=re.I)
    if generation and generation.group(1) not in words:
        words.append(generation.group(1))
    sizes = [(gb, tok.replace(" ", "")) for tok in re.findall(r"\d+\s*(?:GB|TB)", title, flags=re.I)
             if (gb := _storage_gb(tok.lower().replace(" ", "")))]
    if sizes:
        words.append(max(sizes)[1])
    return " ".join(words)


def variant_excludes(query: str, category: str | None = None) -> list[str]:
    """Model-family words to exclude. Not used for laptops, where words like
    "Ultra" and "Pro" name processors and screen options, not other models."""
    if category == "laptop":
        return []
    words = set(re.findall(r"[a-z0-9]+", query.lower()))   # "AIR-M2" counts as "air"
    return [v for v in VARIANT_WORDS if v not in words]


def candidates(items: list[dict], min_price: float = 50.0,
               max_products: int = 40, include_laptops: bool = False) -> list[dict]:
    """Woot items worth pricing on eBay: known condition, at least `min_price`,
    not a bundle, one per (query, condition) keeping the cheapest. Phones,
    tablets, headphones and consoles come first, then laptops (only with
    `include_laptops`), then anything else; most expensive first within each
    group. Colour variants of one product collapse into one query."""
    best = {}
    for it in items:
        if it["tier"] not in SAME_TIER_IDS or it["price_usd"] < min_price:
            continue
        spaced = " ".join(it["title"].lower().split())
        if any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", spaced) for w in SKIP_WORDS):
            continue
        category = sources.guess_category(it["title"] + " " + it.get("offer_title", ""))
        if category == "laptop" and not include_laptops:
            continue
        query = woot_query(it["title"], it.get("offer_title"))
        if len(query.split()) < 2:
            continue
        key = (query.lower(), it["tier"])
        if key not in best or it["price_usd"] < best[key]["price_usd"]:
            best[key] = {**it, "query": query, "category": category}
    ordered = sorted(best.values(),
                     key=lambda c: (CATEGORY_PRIORITY.get(c["category"], 2), -c["price_usd"]))
    return ordered[:max_products]


def fieldnames() -> list[str]:
    cols = ["date", "woot_query", "woot_tier", "woot_price_usd", "woot_list_price_usd",
            "ebay_same_tier_n", "ebay_same_tier_median_usd", "woot_vs_ebay_same_tier_pct"]
    for g in REFURB_GRADES:
        cols += [f"ebay_{g}_n", f"ebay_{g}_median_usd"]
    cols += ["ebay_used_n", "ebay_used_median_usd", "woot_vs_ebay_used_pct",
             "ship_out_usd", "resale_margin_usd", "confidence", "error"]
    return cols


def _pct(price, base):
    return None if not (price and base) else (price / base - 1) * 100


def compare_one(session, token, cand: dict, sandbox=False, fee_rate=compare.FEE_RATE_DEFAULT,
                fixed_fee=compare.FIXED_FEE_DEFAULT, ship_out=None,
                woot_shipping=compare.WOOT_SHIPPING_DEFAULT,
                buyer_tax=compare.BUYER_TAX_DEFAULT,
                purchase_tax=compare.PURCHASE_TAX_DEFAULT) -> dict:
    """eBay prices for one Woot item: same condition and plain used.
    `ship_out` None = estimate from the item's category, guessed from its title."""
    category = cand.get("category", sources.guess_category(cand["title"]))
    if ship_out is None:
        ship_out = compare.ship_out_for(category)
    query, tier = cand["query"], cand["tier"]
    exclude = variant_excludes(query, category)
    floor = round(cand["price_usd"] * FLOOR_SHARE, 2)
    used = compare.ebay_tier(session, token, query, CONDITION_TIERS["used"], exclude,
                             sandbox=sandbox, min_price=floor)
    same = used if tier == "used" else compare.ebay_tier(
        session, token, query, SAME_TIER_IDS[tier], exclude, sandbox=sandbox, min_price=floor)
    # Price comparisons include Woot's shipping (eBay medians include shipping)
    # but not sales tax, which a buyer pays on both sites.
    buy = cand["price_usd"] + woot_shipping
    sell = used["median_usd"]
    margin = compare.resale_margin(cand["price_usd"], sell, fee_rate, fixed_fee, ship_out,
                                   buyer_tax, purchase_tax, woot_shipping) if sell else None
    if used["n"] == 0:
        confidence = "no match"
    elif used["n"] < MIN_LISTINGS or same["n"] < MIN_LISTINGS:
        confidence = "low"
    elif category == "laptop":
        confidence = "low"   # one model name covers many configurations
    else:
        confidence = "ok"
    grades = {}
    for g in REFURB_GRADES:
        if tier == "refurbished":
            ids = set(CONDITION_TIERS[g])
            s = compare.summarize([r for r in same["listings"] if r["condition_id"] in ids], 0)
            grades[f"ebay_{g}_n"] = s["n"]
            grades[f"ebay_{g}_median_usd"] = batch._num(s["median_usd"])
        else:
            grades[f"ebay_{g}_n"] = grades[f"ebay_{g}_median_usd"] = ""
    return {
        **grades,
        "woot_query": query, "woot_tier": tier,
        "woot_price_usd": batch._num(cand["price_usd"]),
        "woot_list_price_usd": batch._num(cand.get("list_price_usd")),
        "ebay_same_tier_n": same["n"],
        "ebay_same_tier_median_usd": batch._num(same["median_usd"]),
        "woot_vs_ebay_same_tier_pct": batch._num(_pct(buy, same["median_usd"]), 1),
        "ebay_used_n": used["n"],
        "ebay_used_median_usd": batch._num(used["median_usd"]),
        "woot_vs_ebay_used_pct": batch._num(_pct(buy, used["median_usd"]), 1),
        "ship_out_usd": batch._num(ship_out),
        "resale_margin_usd": batch._num(margin),
        "confidence": confidence, "error": "",
    }


def run(session, api_key: str, feed_items: list[dict], date: str, sandbox=False,
        max_products=40, min_woot_price=50.0, include_laptops=False,
        fee_rate=compare.FEE_RATE_DEFAULT,
        fixed_fee=compare.FIXED_FEE_DEFAULT, ship_out=None,
        woot_shipping=compare.WOOT_SHIPPING_DEFAULT, buyer_tax=compare.BUYER_TAX_DEFAULT,
        purchase_tax=compare.PURCHASE_TAX_DEFAULT):
    """Returns (rows to save, Woot titles in the same order, for checking)."""
    items = sources.woot_live_items(session, api_key, feed_items)
    cands = candidates(items, min_woot_price, max_products, include_laptops)
    token = compare.ebay_token_cached(session, sandbox)
    rows = []
    for c in cands:
        try:
            if token is None:
                raise sources.SourceError("no eBay keys")
            row = compare_one(session, token, c, sandbox, fee_rate, fixed_fee,
                              ship_out, woot_shipping, buyer_tax, purchase_tax)
        except sources.SourceError as e:
            row = {k: "" for k in fieldnames()}
            row.update({"woot_query": c["query"], "woot_tier": c["tier"],
                        "woot_price_usd": batch._num(c["price_usd"]),
                        "confidence": "error", "error": f"eBay: {e}"})
        row["date"] = date
        rows.append(row)
    return rows, [c["title"] for c in cands]


def print_table(rows: list[dict], titles: list[str]) -> None:
    def money(v):
        if v in ("", None):
            return "-".rjust(9)
        return (f"-${-v:,.0f}" if v < 0 else f"${v:,.0f}").rjust(9)

    print(f"\nWoot-first: {len(rows)} Woot products priced on eBay")
    print(f"{'eBay query (from Woot title)':<36}{'Cond':<7}{'Woot':>9}{'eBay same':>10}"
          f"{'eBay used':>10}{'Margin':>9}  Confidence")
    for r in rows:
        print(f"{r['woot_query'][:35]:<36}{r['woot_tier'][:6]:<7}{money(r['woot_price_usd'])}"
              f"{money(r['ebay_same_tier_median_usd']):>10}{money(r['ebay_used_median_usd']):>10}"
              f"{money(r['resale_margin_usd'])}  {r['confidence']}")
    ok = [r for r in rows if r["confidence"] == "ok"]
    print(f"\n{len(ok)} of {len(rows)} rows have at least {MIN_LISTINGS} eBay listings in both "
          "tiers; treat the rest as unreliable.")
    print("Check the queries against the Woot titles they came from:")
    for r, t in zip(rows, titles):
        print(f"  {r['woot_query'][:35]:<36}<- {t[:70]}")


def main(argv=None, session=None, feed_items=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="results/woot_first.csv")
    p.add_argument("--woot-feeds", nargs="*", default=["Electronics", "Computers"])
    p.add_argument("--max-products", type=int, default=40)
    p.add_argument("--min-woot-price", type=float, default=50.0)
    p.add_argument("--include-laptops", action="store_true",
                   help="also price laptops (off by default: one laptop model name "
                        "covers too many configurations to compare)")
    p.add_argument("--fee-rate", type=float, default=compare.FEE_RATE_DEFAULT)
    p.add_argument("--fixed-fee", type=float, default=compare.FIXED_FEE_DEFAULT)
    p.add_argument("--ship-out", type=float, default=None,
                   help="your shipping to the eBay buyer (default: estimate by category)")
    p.add_argument("--woot-shipping", type=float, default=compare.WOOT_SHIPPING_DEFAULT,
                   help="Woot shipping per order (default 0 with Amazon Prime; 6 without)")
    p.add_argument("--buyer-tax", type=float, default=compare.BUYER_TAX_DEFAULT)
    p.add_argument("--purchase-tax", type=float, default=compare.PURCHASE_TAX_DEFAULT)
    p.add_argument("--sandbox", action="store_true")
    args = p.parse_args(argv)

    key = os.getenv("WOOT_API_KEY")
    if not key:
        print("Woot-first skipped: no WOOT_API_KEY.")
        return 0
    if session is None:
        import requests
        session = requests.Session()
    if feed_items is None:
        feed_items = []
        for feed in args.woot_feeds:
            feed_items.extend(sources.woot_feed(session, key.strip(), feed))
    date = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    rows, titles = run(session, key.strip(), feed_items, date, sandbox=args.sandbox,
                       max_products=args.max_products, min_woot_price=args.min_woot_price,
                       include_laptops=args.include_laptops, fee_rate=args.fee_rate,
                       fixed_fee=args.fixed_fee, ship_out=args.ship_out,
                       woot_shipping=args.woot_shipping, buyer_tax=args.buyer_tax,
                       purchase_tax=args.purchase_tax)
    batch.append_rows(args.out, rows, fieldnames())
    print_table(rows, titles)
    print(f"\nSaved {len(rows)} rows to {args.out} ({date}).")
    print(f"Woot API requests this run: {sources.woot_requests_made(session)} "
          f"(Woot allows {sources.WOOT_DAILY_QUOTA:,} a day).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
