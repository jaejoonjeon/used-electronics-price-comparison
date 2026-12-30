"""Price sources. Official APIs only.

- eBay Browse API: active fixed-price listings, one search per condition tier
- Woot! Developer API (an Amazon company): retailer deals, including refurbished

No site is scraped, and no eBay listing is stored: results are summarized.

Every function takes a `session` argument (a requests.Session or anything with
the same .get/.post methods) so the code can be tested without the internet.
"""

from __future__ import annotations

import base64
import html
import re
import statistics
import time

EBAY_HOSTS = {False: "https://api.ebay.com", True: "https://api.sandbox.ebay.com"}
EBAY_SCOPE = "https://api.ebay.com/oauth/api_scope"
WOOT_HOST = "https://developer.woot.com"

# eBay condition IDs, from eBay's developer documentation (checked 2026-11-13).
# Each condition is searched separately because prices differ by grade: an
# "Excellent - Refurbished" phone costs more than a "Good - Refurbished" one.
# 2500 ("Seller refurbished") is the older single grade, still used in some
# categories.
CONDITION_TIERS = {
    "new": [1000],
    "open_box": [1500],
    "certified_refurb": [2000],
    "refurb_excellent": [2010],
    "refurb_very_good": [2020],
    "refurb_good": [2030],
    "seller_refurb": [2500],
    "used": [3000],
}

# Tiers built by pooling searched tiers (no extra API calls). "refurbished"
# is every seller-refurbished grade together, as in earlier versions.
POOLED_TIERS = {
    "refurbished": ["refurb_excellent", "refurb_very_good", "refurb_good", "seller_refurb"],
}

# Order used in reports and in the summary CSV.
REPORT_TIERS = ["new", "open_box", "certified_refurb", "refurb_excellent",
                "refurb_very_good", "refurb_good", "seller_refurb", "refurbished", "used"]

TIER_LABELS = {
    "new": "New",
    "open_box": "Open box (New other)",
    "certified_refurb": "Certified refurbished",
    "refurb_excellent": "Refurbished: Excellent",
    "refurb_very_good": "Refurbished: Very Good",
    "refurb_good": "Refurbished: Good",
    "seller_refurb": "Seller refurbished",
    "refurbished": "Refurbished (all grades)",
    "used": "Used",
}

# Every eBay condition ID that counts as refurbished (for Woot-first).
REFURB_IDS = [i for t in ["certified_refurb", "refurb_excellent", "refurb_very_good",
                          "refurb_good", "seller_refurb"] for i in CONDITION_TIERS[t]]

# eBay US category IDs (eBay category pages and developer docs, checked 2026-11-19).
# Searching inside a category keeps out cases, chargers and other accessories,
# which eBay files in separate accessory categories.
EBAY_CATEGORIES = {
    "phone": "9355",        # Cell Phones & Smartphones
    "tablet": "171485",     # Tablets & eBook Readers
    "laptop": "175672",     # Laptops & Netbooks (Apple and PC)
    "headphones": "112529", # Headphones (includes earbuds such as AirPods)
    "gaming": "139971",     # Video Game Consoles
}

# A tier with fewer listings than this is flagged as too thin to trust.
MIN_LISTINGS = 10

# Words that usually mean the result is an accessory or a broken item.
EXCLUDE_WORDS = [
    "case", "cover", "protector", "screen guard", "skin", "charger", "cable",
    "box only", "for parts", "parts only", "not working", "broken", "locked",
    "replacement", "housing", "dummy", "read description",
    # damaged units (seen with --show, Nov 20, 2026: "LCD Burn", "LCD Line",
    # "SCREEN ISSUE", "AS-IS", "Heavy Shadow"). Ignored after "no", so
    # "No Burn-In" or "no cracks" listings are kept.
    "as-is", "as is", "screen issue", "screen issues", "lcd line", "lcd lines",
    "screen line", "screen lines", "lines on screen", "lcd burn", "screen burn",
    "burn-in", "burn in", "shadow", "cracked", "damaged", "water damage",
    "faulty", "defective", "no power", "bad battery", "needs repair",
    # seen with --show on Nov 20, 2026: "SPEAKER ISSUE" (MacBook), "Spectrum
    # Lock" (a carrier-locked Pixel), joke "TikTok" iPads at absurd prices.
    # "lock" is a whole word, so "Unlocked" is kept; "No iCloud Lock" is kept too.
    "issue", "issues", "lock", "tiktok",
    # seen with --show on Nov 27, 2026: parts and empty boxes kept as MacBooks
    # ("LOGIC BOARD", "*EMPTY BOX*"), bundles priced with extras ("AND Magic
    # Keyboard"), and models made for Japan ("JAPAN NEW ... Dual SIM").
    "logic board", "motherboard", "empty box", "read desc",
    "magic keyboard", "smart keyboard", "keyboard folio", "bundle",
    "japan", "japanese",
    # seen with --show on Nov 27, 2026 (second run): iPads sold "& Apple
    # Pencil" or "w/ Stylus", and a MacBook whose title ends in a bare "Read".
    # "Works with Apple Pencil" is kept: only phrases that add a pencil are listed.
    "& apple pencil", "+ apple pencil", "and apple pencil", "w/ apple pencil",
    "includes apple pencil", "& pencil", "+ pencil", "w/ pencil",
    "w/ stylus", "with stylus", "read",
]

# Apple part numbers end in a region code: MLY33LL/A is a US model, MPQ03J/A
# a Japanese one and MQKR3B/A a UK one. Only US models ("LL") are kept, since
# other models can differ (keyboard layout, plug, camera sound, warranty) and
# sell for different prices. Titles without a part number are not affected.
APPLE_PART_RE = re.compile(r"(?<![a-z0-9])m[a-z0-9]{4}([a-z]{1,2})/a(?![a-z0-9])")
APPLE_US_REGIONS = {"ll"}

# A listing priced far from its condition's median is usually a typo, a joke
# price, a part or a scam (an "empty box", or an iPad at 100x its value).
# Listings below LOW x median or above HIGH x median are dropped before the
# median is taken again. Tiers with fewer than OUTLIER_MIN_N listings are left
# as they are (too few to judge, and flagged as unreliable anyway).
OUTLIER_LOW = 0.4
OUTLIER_HIGH = 2.5
OUTLIER_MIN_N = 3

# Words before an excluded word that cancel it ("no burn-in", "No iCloud Lock",
# "never had issues"): either of the two words before it, within the same part
# of the title, so "no box, cracked screen" is still excluded.
NEGATIONS = {"no", "without", "zero", "never"}

# A number in a query also matches the number with one of these endings, so
# "2" matches "2nd" (AirPods Pro 2nd Generation) and "13" matches "13in".
# It never matches "8GB" or "2021": a different number or a storage size.
NUMBER_SUFFIXES = ("st", "nd", "rd", "th", "gen", "in", "inch")

STORAGE_RE = re.compile(r"(\d+)\s*(gb|tb)")

# A storage size in a title, as opposed to memory: "128GB", "256 GB", "1TB".
# Sizes under 32 GB are taken to be memory ("8GB RAM") and ignored.
_TITLE_STORAGE_RE = re.compile(r"(?<![0-9.])(\d+)\s*(gb|tb)(?![a-z])")


def _gigabytes(number: str, unit: str) -> int:
    return int(number) * (1024 if unit == "tb" else 1)


def other_storage(title: str, query: str) -> bool:
    """Does the title name a storage size the query doesn't? A listing for
    "Pixel 8 128GB 256GB, all colours" offers several sizes at one price, so
    it is not a price for the 128GB phone. Only checked when the query names
    a storage size."""
    wanted = {_gigabytes(n, u) for n, u in STORAGE_RE.findall(query.lower())}
    if not wanted:
        return False
    found = {_gigabytes(n, u) for n, u in _TITLE_STORAGE_RE.findall(clean_title(title).lower())}
    return any(size >= 32 and size not in wanted for size in found)


def foreign_apple_model(title: str) -> bool:
    """Does the title give a non-US Apple part number, e.g. MPQ03J/A (Japan)?"""
    regions = APPLE_PART_RE.findall(clean_title(title).lower())
    return any(r not in APPLE_US_REGIONS for r in regions)


class SourceError(Exception):
    """Raised when an API call fails or returns something unexpected."""


# ---------------------------------------------------------------- helpers

def clean_title(title: str) -> str:
    """Remove HTML tags like <b> and decode entities (&amp;)."""
    return html.unescape(re.sub(r"<[^>]+>", "", title or "")).strip()


def title_tokens(text: str) -> list[str]:
    """Lowercase letter-and-digit runs: "WH-1000XM5 (2nd Gen)" -> wh, 1000xm5, 2nd, gen.
    Decimals stay whole ("10.2"), so a 10.2-inch screen is not read as a "10"."""
    return re.findall(r"\d+(?:\.\d+)+|[a-z0-9]+", clean_title(text).lower())


def _windows(tokens: list[str], size: int = 3) -> set[str]:
    """Each token, and each run of up to `size` neighbouring tokens joined
    together, so "256 GB" also reads as "256gb" and "WH 1000XM5" as "wh1000xm5"."""
    out = set()
    for i in range(len(tokens)):
        joined = ""
        for j in range(i, min(i + size, len(tokens))):
            joined += tokens[j]
            out.add(joined)
    return out


_SUFFIX = "(?:" + "|".join(NUMBER_SUFFIXES) + ")?"


def _number_follows(prev_word: str, number: str, tokens: list[str]) -> bool:
    """Does `number` come right after `prev_word` in the title?

    "Pixel 8" must read Pixel, then 8 (or "Pixel8"). A Pixel 7 listing that
    mentions "8+128GB", or a Pixel 6 with "8/128GB", no longer matches. Up to
    two other words may sit in between ("iPad 10.9-inch 10th Gen"), unless one
    of them is another number ("Pixel 6 - 8/128GB").
    """
    prev = re.sub(r"[^a-z0-9]", "", prev_word.lower())
    num = re.compile(number + _SUFFIX)
    other_number = re.compile(r"\d+" + _SUFFIX)
    for i in range(len(tokens)):
        if re.fullmatch(re.escape(prev) + number + _SUFFIX, tokens[i]):
            return True                          # glued: "iPhone15", "Pro2"
        for k in (1, 2, 3):                      # previous word, maybe split: "Air Pods"
            if "".join(tokens[i:i + k]) != prev:
                continue
            for t in tokens[i + k:i + k + 3]:
                if num.fullmatch(t):
                    return True
                if other_number.fullmatch(t):
                    break
    return False


def word_in_title(word: str, tokens: list[str], windows: set[str] | None = None,
                  after: str | None = None) -> bool:
    """Does one query word appear in the title as a whole word?

    - A number ("2", "15") must stand alone, follow letters ("iPhone15") or
      carry an ending from NUMBER_SUFFIXES ("2nd", "13in"). So "2" no longer
      matches "2021" or "1st", and "8" no longer matches "8GB". When the query
      word before it is given (`after`), the number must also follow that
      word ("Pixel 8", not a Pixel 7 listing that mentions 8GB).
    - Any other word ("256GB", "WH-1000XM5", "iPhone") must equal a title word
      or a run of neighbouring title words, optionally followed by digits
      ("iPhone" matches "iPhone15").
    """
    w = re.sub(r"[^a-z0-9]", "", word.lower())
    if not w:
        return True
    if w.isdigit():
        pattern = re.compile(rf"[a-z]*{w}(?:{'|'.join(NUMBER_SUFFIXES)})?")
        if after is not None:
            return _number_follows(after, w, tokens)
        return any(pattern.fullmatch(t) for t in tokens)
    if windows is None:
        windows = _windows(tokens)
    return any(win == w or (win.startswith(w) and win[len(w):].isdigit())
               for win in windows)


def title_matches(title: str, query: str,
                  exclude_words: list[str] | None = None) -> bool:
    """True if every word of the query is in the title and no excluded word is."""
    tokens = title_tokens(title)
    windows = _windows(tokens)
    words = query.split()
    if not all(word_in_title(word, tokens, windows, words[i - 1] if i else None)
               for i, word in enumerate(words)):
        return False
    if other_storage(title, query):
        return False
    if foreign_apple_model(title):
        return False
    spaced = " ".join(clean_title(title).lower().split())
    for bad in (exclude_words if exclude_words is not None else EXCLUDE_WORDS):
        bad = bad.lower()
        # Whole-word match, so "locked" does not rule out "unlocked".
        for m in re.finditer(rf"(?<![a-z0-9]){re.escape(bad)}(?![a-z0-9])", spaced):
            part = re.split(r"[,;|/()\[\]]|\s-\s|\s\u2013\s", spaced[:m.start()])[-1]
            before = re.findall(r"[a-z]+", part)
            if not set(before[-2:]) & NEGATIONS:
                return False
    return True


def median_or_none(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def low_outliers(values: list[float]) -> int:
    """How many values sit below Q1 - 1.5 x IQR (often scams, typos or parts)."""
    if len(values) < 4:
        return 0
    q1, _, q3 = statistics.quantiles(values, n=4)
    return sum(v < q1 - 1.5 * (q3 - q1) for v in values)


def drop_price_outliers(rows: list[dict], low: float = OUTLIER_LOW,
                        high: float = OUTLIER_HIGH, min_n: int = OUTLIER_MIN_N,
                        passes: int = 3) -> tuple[list[dict], int]:
    """Listings priced (with shipping) within low..high x the median, and the
    number dropped. Fewer than `min_n` listings are returned unchanged.

    The check is repeated (up to `passes` times) with the new median, because
    extreme prices pull the first median up, so a smaller outlier can pass
    until the largest ones are gone."""
    kept = rows
    for _ in range(passes):
        if len(kept) < min_n:
            break
        mid = statistics.median(r["price_usd"] + r["shipping_usd"] for r in kept)
        nxt = [r for r in kept if low * mid <= r["price_usd"] + r["shipping_usd"] <= high * mid]
        if len(nxt) == len(kept):
            break
        kept = nxt
    return kept, len(rows) - len(kept)


def exclusion_words(extra_exclude: list[str] | None = None,
                    allow: list[str] | None = None) -> list[str]:
    """Default excluded words, minus any `allow`ed ones, plus `extra_exclude`.

    `allow` exists because some products legitimately mention a default word,
    e.g. AirPods come with a "charging case".
    """
    allowed = {w.lower() for w in (allow or [])}
    return [w for w in EXCLUDE_WORDS if w.lower() not in allowed] + list(extra_exclude or [])


def filter_results(results: list[dict], query: str,
                   extra_exclude: list[str] | None = None,
                   allow: list[str] | None = None,
                   min_price: float | None = None) -> list[dict]:
    words = exclusion_words(extra_exclude, allow)
    return [r for r in results
            if title_matches(r["title"], query, words)
            and (min_price is None or r["price_usd"] >= min_price)]


# Keywords to guess a Woot item's category (for the shipping estimate and
# matching rules). Checked in this order, so "Legion Go" is a console before
# "Legion" is a laptop, and "Galaxy Tab" is a tablet before "Galaxy" is a phone.
CATEGORY_KEYWORDS = [
    ("gaming", ["nintendo switch", "steam deck", "playstation", "ps5", "xbox",
                "console", "rog ally", "legion go"]),
    ("laptop", ["macbook", "laptop", "notebook", "chromebook", "thinkpad", "latitude",
                "elitebook", "probook", "ideapad", "zenbook", "vivobook", "zephyrus",
                "rog flow", "rog strix", "asus tuf", "omnibook", "spectre", "envy",
                "pavilion", "inspiron", "alienware", "xps", "yoga", "legion",
                "surface laptop"]),
    ("tablet", ["ipad", "tablet", "galaxy tab", "fire hd", "kindle", "surface pro"]),
    ("headphones", ["airpods", "headphone", "earbud", "buds", "wh-1000", "wh1000",
                    "quietcomfort", "beats"]),
    ("phone", ["iphone", "galaxy s", "galaxy z", "galaxy a", "pixel", "smartphone",
               "motorola", "moto g", "oneplus", "unlocked phone"]),
]


def guess_category(title: str) -> str | None:
    t = " ".join(clean_title(title).lower().split())
    for category, words in CATEGORY_KEYWORDS:
        if any(w in t for w in words):
            return category
    return None


def ebay_category_id(category: str | None) -> str | None:
    """Category name from products.csv (or an eBay category number) -> eBay ID."""
    c = (category or "").strip().lower()
    if not c:
        return None
    if c.isdigit():
        return c
    return EBAY_CATEGORIES.get(c)


# ---------------------------------------------------------------- eBay

def ebay_token(session, client_id: str, client_secret: str,
               sandbox: bool = False) -> str:
    """Get an application access token (client credentials flow)."""
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    r = session.post(
        f"{EBAY_HOSTS[sandbox]}/identity/v1/oauth2/token",
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Authorization": f"Basic {basic}"},
        data={"grant_type": "client_credentials", "scope": EBAY_SCOPE},
        timeout=15,
    )
    if r.status_code != 200:
        raise SourceError(f"eBay token request failed ({r.status_code}): {r.text[:200]}")
    return r.json()["access_token"]


def ebay_search(session, query: str, token: str, condition_ids: list[int],
                limit: int = 200, sandbox: bool = False,
                category_id: str | None = None,
                min_price: float | None = None) -> list[dict]:
    """Active fixed-price eBay US listings with the given condition IDs.

    `category_id` limits the search to one eBay category; `min_price` drops
    listings priced below it (USD, before shipping). These are asking prices
    of items for sale now, not sold prices.
    """
    ids = "|".join(str(i) for i in condition_ids)
    flt = f"conditionIds:{{{ids}}},buyingOptions:{{FIXED_PRICE}},priceCurrency:USD"
    if min_price:
        flt += f",price:[{min_price:g}..1000000]"
    params = {"q": query, "limit": min(limit, 200), "filter": flt}
    if category_id:
        params["category_ids"] = str(category_id)
    r = session.get(
        f"{EBAY_HOSTS[sandbox]}/buy/browse/v1/item_summary/search",
        headers={"Authorization": f"Bearer {token}",
                 "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"},
        params=params,
        timeout=15,
    )
    if r.status_code != 200:
        raise SourceError(f"eBay search failed ({r.status_code}): {r.text[:200]}")
    out = []
    for item in r.json().get("itemSummaries", []):
        price = item.get("price", {})
        if price.get("currency") != "USD":
            continue
        shipping = 0.0
        options = item.get("shippingOptions") or []
        if options:
            cost = options[0].get("shippingCost") or {}
            try:
                shipping = float(cost.get("value", 0))
            except (TypeError, ValueError):
                shipping = 0.0
        try:
            condition_id = int(item.get("conditionId") or 0)
        except (TypeError, ValueError):
            condition_id = 0
        out.append({
            "title": item.get("title", ""),
            "price_usd": float(price.get("value", 0)),
            "shipping_usd": shipping,
            "condition_id": condition_id,
            "condition": item.get("condition", ""),
            "url": item.get("itemWebUrl", ""),
        })
    return out


# ---------------------------------------------------------------- Woot

def woot_price(value) -> float | None:
    """Woot prices come as {"Minimum": x, "Maximum": y}, a list of those,
    a plain number, or null (the documentation and examples disagree).
    Returns the lowest price found, or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, list):
        found = [p for p in (woot_price(v) for v in value) if p is not None]
        return min(found) if found else None
    if isinstance(value, dict):
        for key in ("Minimum", "Maximum"):
            if value.get(key) is not None:
                return float(value[key])
    return None


def woot_tier(condition: str | None) -> str:
    """Map a Woot condition label to the same tiers used for eBay."""
    c = (condition or "").lower()
    if "refurb" in c or "renewed" in c:
        return "refurbished"
    if "open" in c:
        return "open_box"
    if "used" in c or "pre-owned" in c or "preowned" in c:
        return "used"
    if "new" in c:
        return "new"
    return "unknown"


def title_condition(title: str) -> str:
    """Condition stated in brackets in a Woot title, e.g. "(Refurbished)"."""
    for part in re.findall(r"[\(\[]([^\)\]]*)[\)\]]", title or ""):
        tier = woot_tier(part)
        if tier != "unknown":
            return tier
    return "unknown"


# Woot's published limits (developer.woot.com, checked 2026-11-20): 1 request
# per second, bursts of 10, 1,000 requests per day, reset at 00:00 UTC.
WOOT_MIN_INTERVAL = 1.1      # seconds between any two Woot requests
WOOT_DAILY_QUOTA = 1000

WOOT_403_HINT = (" (Woot did not accept the key. A rate or daily limit normally "
                 "gives 429, not 403, so check WOOT_API_KEY in Colab Secrets and run "
                 "the 'Check the Woot key' cell; if it still fails after 00:00 UTC "
                 "(7 pm New York), ask on the Woot forum thread where you got the key)")
WOOT_429_HINT = (" (Woot's limit was reached: 1 request per second, 1,000 per day, "
                 "reset at 00:00 UTC; try again later)")


def _woot_headers(api_key: str) -> dict:
    return {"x-api-key": api_key, "Accept": "application/json"}


def _session_attr(session, name, default):
    """Per-run state kept on the requests session (shared by every product)."""
    if not hasattr(session, name):
        try:
            setattr(session, name, default)
        except AttributeError:
            return default
    return getattr(session, name)


def woot_requests_made(session) -> int:
    """Woot API requests sent with this session so far."""
    return getattr(session, "_woot_count", 0)


def _woot_call(session, method: str, path: str, api_key: str, what: str, **kw):
    """One Woot request, at least WOOT_MIN_INTERVAL after the previous one."""
    last = getattr(session, "_woot_last", None)
    if last is not None:
        wait = WOOT_MIN_INTERVAL - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
    r = getattr(session, method)(f"{WOOT_HOST}{path}", headers=_woot_headers(api_key),
                                 timeout=15, **kw)
    try:
        session._woot_last = time.monotonic()
        session._woot_count = woot_requests_made(session) + 1
    except AttributeError:
        pass
    if r.status_code != 200:
        hint = {403: WOOT_403_HINT, 429: WOOT_429_HINT}.get(r.status_code, "")
        raise SourceError(f"Woot {what} failed ({r.status_code}): {r.text[:200]}{hint}")
    return r


def woot_feed(session, api_key: str, feed: str = "Electronics",
              max_pages: int = 3) -> list[dict]:
    """Live offers in one Woot category (100 per page)."""
    items, page = [], 1
    while page <= max_pages:
        r = _woot_call(session, "get", f"/feed/{feed}", api_key, f"feed '{feed}'",
                       params={"page": page})
        data = r.json()
        if isinstance(data, list):             # schema says a top-level array
            items.extend(data)
            break
        items.extend(data.get("Items") or [])  # examples show an object
        if page >= (data.get("TotalPages") or 1):
            break
        page += 1
    return items


def woot_offer_details(session, api_key: str, offer_ids: list[str]) -> list[dict]:
    """Full offer records (with per-item price and condition), 25 per request.

    Offers already fetched in this run are reused, so the product list and the
    Woot-first step never ask Woot for the same offer twice."""
    cache = _session_attr(session, "_woot_offers", {})
    wanted = list(dict.fromkeys(offer_ids))
    todo = [o for o in wanted if o not in cache]
    todo_set, unkeyed = set(todo), []
    for i in range(0, len(todo), 25):
        r = _woot_call(session, "post", "/getoffers", api_key, "getoffers",
                       json=todo[i:i + 25])
        data = r.json()
        for rec in (data if isinstance(data, list) else [data]):
            oid = rec.get("Id") or rec.get("OfferId") if isinstance(rec, dict) else None
            if oid in todo_set and oid not in cache:
                cache[oid] = rec
            elif oid is None or oid not in cache:   # unrecognised ID: use, don't cache
                unkeyed.append(rec)
    return [cache[o] for o in wanted if o in cache] + unkeyed


def _item_condition(attributes) -> str | None:
    for a in attributes or []:
        if str(a.get("Key", "")).lower() == "condition":
            return a.get("Value")
    return None


def _in_stock_offers(feed_items: list[dict], keep) -> list[dict]:
    """Unique, not sold out feed entries whose title passes `keep(title)`."""
    seen, out = set(), []
    for it in feed_items:
        oid = it.get("OfferId")
        if not oid or oid in seen:
            continue
        seen.add(oid)
        if not it.get("IsSoldOut") and keep(it.get("Title", "")):
            out.append(it)
    return out


def _offer_items(offers: list[dict], keep) -> list[dict]:
    """One record per priced item inside the offers, if `keep(title)`."""
    results = []
    for offer in offers:
        if offer.get("IsSoldOut"):
            continue
        for item in offer.get("Items") or []:
            title = item.get("Title") or offer.get("Title", "")
            if not keep(title):
                continue
            price = woot_price(item.get("SalePrice"))
            if price is None:
                continue
            condition = _item_condition(item.get("Attributes"))
            tier = woot_tier(condition) if condition else "unknown"
            if tier == "unknown":
                tier = title_condition(title)
            if tier == "unknown":
                tier = title_condition(offer.get("Title", ""))
            results.append({
                "title": clean_title(title),
                "offer_title": clean_title(offer.get("Title", "")),
                "price_usd": price,
                "list_price_usd": woot_price(item.get("ListPrice")),
                "condition": condition or tier,
                "tier": tier,
                "url": offer.get("Url", ""),
            })
    return results


def woot_search(session, api_key: str, query: str,
                extra_exclude: list[str] | None = None,
                feeds: tuple[str, ...] = ("Electronics", "Computers"),
                max_pages: int = 3, allow: list[str] | None = None,
                feed_items: list[dict] | None = None) -> dict:
    """Find live, in-stock Woot offers matching the query.

    Woot has no keyword search, so this reads the category feeds and filters
    titles, then fetches the matching offers' details for each item's price
    and condition. Pass `feed_items` (already fetched feeds) to reuse one
    download across many products.
    """
    words = exclusion_words(extra_exclude, allow)
    if feed_items is None:
        feed_items = []
        for feed in feeds:
            feed_items.extend(woot_feed(session, api_key, feed, max_pages))
    n_feed = len({it.get("OfferId") for it in feed_items if it.get("OfferId")})
    # A feed title often leaves out the storage size ("iPhone 15 Pro, Choose
    # Your Storage"), so the feed is screened without it and each item is
    # then checked against the full query.
    loose = " ".join(w for w in query.split() if not STORAGE_RE.fullmatch(w.lower()))
    matches = _in_stock_offers(feed_items, lambda t: title_matches(t, loose, words))
    results = []
    if matches:
        offers = woot_offer_details(session, api_key, [m["OfferId"] for m in matches])
        results = _offer_items(offers, lambda t: title_matches(t, query, words))
    return {"n_feed": n_feed, "n_offers": len(matches), "results": results}


def woot_live_items(session, api_key: str, feed_items: list[dict],
                    exclude_words: list[str] | None = None) -> list[dict]:
    """Every priced item in the in-stock offers, skipping titles with an
    excluded word (accessories, parts). Used by the Woot-first mode."""
    words = EXCLUDE_WORDS if exclude_words is None else exclude_words

    def keep(title):
        spaced = " ".join(clean_title(title).lower().split())
        return not any(re.search(rf"(?<![a-z0-9]){re.escape(b.lower())}(?![a-z0-9])", spaced)
                       for b in words)

    offers = _in_stock_offers(feed_items, keep)
    if not offers:
        return []
    details = woot_offer_details(session, api_key, [o["OfferId"] for o in offers])
    return _offer_items(details, keep)
