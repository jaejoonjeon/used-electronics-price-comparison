"""Tests using fake API responses (no internet or keys needed)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import compare  # noqa: E402
import sources  # noqa: E402


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload, self.status_code = payload, status
        self.text = str(payload)

    def json(self):
        return self._payload


class FakeSession:
    """Returns canned responses. `routes` maps a URL fragment to a response,
    or to a function(url, kw) -> response for responses that depend on params."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def _match(self, url, kw):
        for key, resp in self.routes.items():
            if key in url:
                return resp(url, kw) if callable(resp) else resp
        return FakeResponse({}, 404)

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self._match(url, kw)

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return self._match(url, kw)


def ebay_item(title, price, cond_id, ship=0.0):
    return {"title": title, "price": {"value": str(price), "currency": "USD"},
            "conditionId": str(cond_id), "condition": "x",
            "shippingOptions": [{"shippingCost": {"value": str(ship), "currency": "USD"}}],
            "itemWebUrl": "u"}


# Fake eBay listings for each condition tier, keyed by the first condition ID.
EBAY_BY_TIER = {
    "1000": [ebay_item("Apple iPhone 15 Pro 256GB New", p, 1000) for p in (800, 820, 840)],
    "1500": [ebay_item("Apple iPhone 15 Pro 256GB Open Box", p, 1500) for p in (700, 720)],
    "2000": [ebay_item("Apple iPhone 15 Pro 256GB Certified Refurbished", p, 2000)
             for p in (600, 620, 640)],
    "2010": [ebay_item("Apple iPhone 15 Pro 256GB Excellent Refurbished", 560, 2010)],
    "2020": [ebay_item("Apple iPhone 15 Pro 256GB Very Good Refurbished", 540, 2020)],
    "2030": [ebay_item("Apple iPhone 15 Pro 256GB Good Refurbished", 520, 2030)],
    "3000": [ebay_item("Apple iPhone 15 Pro 256GB Unlocked", 480, 3000, 10),
             ebay_item("Apple iPhone 15 Pro 256GB", 500, 3000, 0),
             ebay_item("iPhone 15 Pro 256GB case", 15, 3000),          # accessory
             ebay_item("Apple iPhone 15 Pro Max 256GB", 650, 3000),   # other model
             ebay_item("Apple iPhone 15 Pro 256GB Good", 520, 3000, 0)],
}


def ebay_route(url, kw):
    first_id = kw["params"]["filter"].split("{")[1].split("|")[0].split("}")[0]
    return FakeResponse({"itemSummaries": EBAY_BY_TIER.get(first_id, [])})


WOOT_FEED = {"Items": [
    {"OfferId": "a1", "Title": "Apple iPhone 15 Pro 256GB (Refurbished)", "IsSoldOut": False},
    {"OfferId": "a2", "Title": "Apple iPhone 15 Pro 256GB (New)", "IsSoldOut": True},
    {"OfferId": "a3", "Title": "Bluetooth Speaker", "IsSoldOut": False},
], "TotalPages": 1}

WOOT_OFFERS = [{
    "Id": "a1", "Title": "Apple iPhone 15 Pro (Refurbished)", "IsSoldOut": False,
    "Url": "https://electronics.woot.com/offers/x",
    "Items": [
        {"Title": "Apple iPhone 15 Pro 256GB Unlocked", "SalePrice": 549.99,
         "ListPrice": 999.0, "Attributes": [{"Key": "Condition", "Value": "Refurbished"}]},
        {"Title": "Apple iPhone 15 Pro 128GB Unlocked", "SalePrice": 499.99,
         "Attributes": [{"Key": "Condition", "Value": "Refurbished"}]},  # other storage
    ],
}]


def test_title_matching():
    assert sources.title_matches("Apple iPhone 15 Pro 256 GB", "iPhone 15 Pro 256GB")
    assert not sources.title_matches("iPhone 15 Pro 256GB case", "iPhone 15 Pro 256GB")
    assert sources.title_matches("iPhone 15 Pro 256GB Unlocked", "iPhone 15 Pro 256GB")
    assert not sources.title_matches("iPhone 15 Pro 256GB iCloud locked", "iPhone 15 Pro 256GB")
    assert sources.title_matches("Apple iPhone15 128GB", "iPhone 15 128GB")


def test_numbers_match_whole_words():
    # v7 bug: "2" matched any title containing a 2 (2021, 1st gen, 8GB...)
    q = "AirPods Pro 2"
    assert sources.title_matches("Apple AirPods Pro 2", q, [])
    assert sources.title_matches("Apple AirPods Pro (2nd Generation) USB-C", q, [])
    assert sources.title_matches("AirPods Pro2 with MagSafe", q, [])
    assert not sources.title_matches("Apple AirPods Pro (1st Generation) 2021", q, [])
    # "8" must not match "8GB", and Pixel 8a is a different phone
    assert not sources.title_matches("Google Pixel 7 128GB 8GB RAM", "Pixel 8 128GB", [])
    assert not sources.title_matches("Google Pixel 8a 128GB", "Pixel 8 128GB", [])
    assert sources.title_matches("Google Pixel 8 - 128GB - Obsidian", "Pixel 8 128GB", [])
    # model codes with a hyphen or without
    assert sources.title_matches("Sony WH1000XM5 Wireless", "Sony WH-1000XM5", [])
    assert sources.title_matches("SONY WH-1000XM5/B", "Sony WH-1000XM5", [])
    assert not sources.title_matches("Sony WF-1000XM5 Earbuds", "Sony WH-1000XM5", [])
    # screen sizes written as 13in still match "13"; a 10.2" screen is not a "10"
    assert sources.title_matches('MacBook Air 13in M3 256GB', "MacBook Air 13 M3", [])
    assert not sources.title_matches('Apple iPad 10.2" 9th Gen 64GB', "iPad 10 64GB", [])
    assert sources.title_matches("Apple iPad (10th Generation) 64GB", "iPad 10 64GB", [])


def test_min_price_and_category():
    rows = [{"title": "iPhone 15 Pro 256GB", "price_usd": 500.0},
            {"title": "iPhone 15 Pro 256GB", "price_usd": 40.0}]
    assert len(sources.filter_results(rows, "iPhone 15 Pro 256GB", min_price=100)) == 1
    assert sources.ebay_category_id("phone") == "9355"
    assert sources.ebay_category_id("Laptop") == "175672"
    assert sources.ebay_category_id("12345") == "12345"
    assert sources.ebay_category_id("") is None and sources.ebay_category_id("toys") is None


def test_low_outliers():
    assert sources.low_outliers([500, 510, 520, 530, 540, 50]) == 1
    assert sources.low_outliers([500, 510]) == 0


def test_ebay_search_sends_condition_filter():
    s = FakeSession({"/item_summary/search": ebay_route})
    res = sources.ebay_search(s, "iPhone 15 Pro 256GB", "T", [2010, 2020, 2030, 2500])
    _, _, kw = s.calls[-1]
    assert kw["params"]["filter"].startswith("conditionIds:{2010|2020|2030|2500}")
    assert kw["headers"]["Authorization"] == "Bearer T"
    assert res[0]["condition_id"] == 2010 and res[0]["price_usd"] == 560.0
    assert "category_ids" not in kw["params"]
    sources.ebay_search(s, "q", "T", [3000], category_id="9355", min_price=80)
    _, _, kw = s.calls[-1]
    assert kw["params"]["category_ids"] == "9355"
    assert kw["params"]["filter"].endswith(",price:[80..1000000]")


def test_woot_price_shapes():
    assert sources.woot_price(549.99) == 549.99
    assert sources.woot_price({"Minimum": 10, "Maximum": 20}) == 10.0
    assert sources.woot_price([{"Minimum": 30}, {"Minimum": 25}]) == 25.0
    assert sources.woot_price(None) is None


def test_woot_tier():
    assert sources.woot_tier("Refurbished") == "refurbished"
    assert sources.title_condition("Apple iPhone 14 (Open Box)") == "open_box"
    assert sources.title_condition("Bose QC45 [Renewed]") == "refurbished"
    assert sources.title_condition("Bose QC45") == "unknown"
    assert sources.woot_tier("Open Box") == "open_box"
    assert sources.woot_tier("New") == "new"
    assert sources.woot_tier("Used - Very Good") == "used"
    assert sources.woot_tier(None) == "unknown"


def test_woot_search():
    s = FakeSession({"/feed/": FakeResponse(WOOT_FEED),
                     "/getoffers": FakeResponse(WOOT_OFFERS)})
    found = sources.woot_search(s, "K", "iPhone 15 Pro 256GB", feeds=("Electronics",))
    assert found["n_offers"] == 1                       # sold-out and speaker dropped
    assert [r["price_usd"] for r in found["results"]] == [549.99]   # 128GB dropped
    assert found["results"][0]["tier"] == "refurbished"
    post = [c for c in s.calls if c[0] == "POST"][0]
    assert post[2]["json"] == ["a1"] and post[2]["headers"]["x-api-key"] == "K"


def test_woot_feed_paging():
    pages = {1: {"Items": [{"OfferId": "p1"}], "TotalPages": 2},
             2: {"Items": [{"OfferId": "p2"}], "TotalPages": 2}}
    s = FakeSession({"/feed/": lambda url, kw: FakeResponse(pages[kw["params"]["page"]])})
    assert [i["OfferId"] for i in sources.woot_feed(s, "K", "All")] == ["p1", "p2"]
    s = FakeSession({"/feed/": FakeResponse([{"OfferId": "z"}])})   # array shape
    assert sources.woot_feed(s, "K", "All") == [{"OfferId": "z"}]


def test_resale_margin():
    # sell $500, 13.6% fee = $68, + $0.40, + $8 shipping, bought for $400
    assert compare.resale_margin(400, 500, 0.136, 0.40, 8) == pytest.approx(23.6)
    # eBay's fee is also charged on the buyer's sales tax; Woot's price is taxed
    # 500 - (0.136 x 500 x 1.0753 + 0.40) - 9 - (400 x 1.08875 + 6) = -24.02
    assert compare.resale_margin(400, 500, 0.136, 0.40, 9, buyer_tax=0.0753,
                                 purchase_tax=0.08875, buy_shipping=6) == pytest.approx(-24.0204)


def test_shipping_estimates():
    assert compare.ship_out_for("phone") == 9.0 and compare.ship_out_for("Laptop") == 12.0
    assert compare.ship_out_for(None) == compare.SHIP_OUT_UNKNOWN
    assert sources.guess_category("Apple MacBook Air 13 M2 (Refurbished)") == "laptop"
    assert sources.guess_category("Samsung Galaxy Tab S9 FE") == "tablet"
    assert sources.guess_category("Samsung Galaxy S23 128GB") == "phone"
    assert sources.guess_category("Sony WH-1000XM5 Headphones") == "headphones"
    assert sources.guess_category("Nintendo Switch OLED") == "gaming"
    assert sources.guess_category("Ninja Air Fryer") is None


def test_end_to_end(monkeypatch):
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "WOOT_API_KEY"]:
        monkeypatch.setenv(k, "x")
    s = FakeSession({"/oauth2/token": FakeResponse({"access_token": "T"}),
                     "/item_summary/search": ebay_route,
                     "/feed/": FakeResponse(WOOT_FEED),
                     "/getoffers": FakeResponse(WOOT_OFFERS)})
    ebay, _ = compare.ebay_by_condition(s, "iPhone 15 Pro 256GB", ["max"])
    assert ebay["used"]["n"] == 3 and ebay["used"]["n_raw"] == 5
    assert ebay["used"]["median_usd"] == 500.0          # 490, 500, 520
    assert ebay["used"]["item_median_usd"] == 500.0     # 480, 500, 520
    assert ebay["certified_refurb"]["median_usd"] == 620.0
    # refurbished grades are priced separately, then pooled
    assert [ebay[t]["median_usd"] for t in ("refurb_excellent", "refurb_very_good",
                                            "refurb_good")] == [560.0, 540.0, 520.0]
    assert ebay["seller_refurb"]["n"] == 0 and ebay["seller_refurb"]["median_usd"] is None
    assert ebay["refurbished"]["n"] == 3 and ebay["refurbished"]["median_usd"] == 540.0
    woot, _ = compare.woot_by_condition(s, "iPhone 15 Pro 256GB", ["max"], ("Electronics",))
    assert woot["by_tier"]["refurbished"]["min_usd"] == 549.99
    text = compare.report("iPhone 15 Pro 256GB", ebay, woot, {},
                          ship_out=8, woot_shipping=6, buyer_tax=0, purchase_tax=0)
    assert "+120 (+24%) vs used" in text                # certified refurb 620 vs 500
    assert "Refurbished: Excellent" in text and "+60 (+12%) vs used" in text
    # --show: cheapest to most expensive, with links; printed, not saved
    shown = compare.show_listings(ebay, 2)
    assert "Used (3 kept)" in shown and "$  490.00" in shown and "$  520.00" in shown
    assert "$  500.00" not in shown.split("Used (3 kept)")[1]   # only 2 of 3 shown
    assert "+56 (+11%) vs eBay used" in text            # Woot 555.99 vs 500
    # margin = 500 * 0.864 - 0.40 - 8 - 555.99 = -132.39
    assert "Estimated margin" in text and "-$132" in text and "not worth it" in text
    # with the defaults: fee on 500 x 1.0753, Woot price taxed at 8.875%,
    # Woot shipping free with Prime
    # 500 - (0.136 x 537.65 + 0.40) - 8 - 549.99 x 1.08875 = -180.32
    text = compare.report("iPhone 15 Pro 256GB", ebay, woot, {}, ship_out=8)
    assert "-$180" in text and "8.875% sales tax" in text and "free with Amazon Prime" in text
    assert "Used on eBay is 39% below new" in text      # 1 - 500/820


def test_missing_keys_skip(monkeypatch):
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "WOOT_API_KEY"]:
        monkeypatch.delenv(k, raising=False)
    ebay, note = compare.ebay_by_condition(FakeSession({}), "q", [])
    assert ebay is None and "no eBay keys" in note
    woot, note = compare.woot_by_condition(FakeSession({}), "q", [])
    assert woot is None and "no Woot key" in note
    text = compare.report("q", None, None, {"ebay": "skipped (no eBay keys)",
                                            "woot": "skipped (no Woot key)"})
    assert "no eBay keys" in text and "no Woot key" in text


def test_products_csv_defaults(tmp_path):
    import argparse
    f = tmp_path / "p.csv"
    f.write_text("query,exclude,allow,category,min_price\nAirPods Pro 2,left right,case,headphones,50\n")
    args = argparse.Namespace(query="airpods pro 2", exclude=None, allow=None,
                              category=None, min_price=None, products=str(f))
    compare.apply_product_defaults(args)
    assert (args.exclude, args.allow, args.category, args.min_price) == \
        (["left", "right"], ["case"], "headphones", 50.0)
    args = argparse.Namespace(query="AirPods Pro 2", exclude=["only"], allow=None,
                              category="12345", min_price=None, products=str(f))
    compare.apply_product_defaults(args)                 # what you type wins
    assert args.exclude == ["only"] and args.category == "12345" and args.allow == ["case"]
    args = argparse.Namespace(query="Unknown thing", exclude=None, allow=None,
                              category=None, min_price=None, products=str(f))
    compare.apply_product_defaults(args)
    assert args.exclude == [] and args.category == "" and args.min_price is None


def test_compare_survives_woot_refusal(monkeypatch, capsys):
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "WOOT_API_KEY"]:
        monkeypatch.setenv(k, "x")
    s = FakeSession({"/oauth2/token": FakeResponse({"access_token": "T"}),
                     "/item_summary/search": ebay_route,
                     "/feed/": FakeResponse({"message": "Forbidden"}, status=403)})
    assert compare.main(["iPhone 15 Pro 256GB", "--exclude", "max", "--show", "2",
                         "--products", ""], session=s) == 0
    out = capsys.readouterr().out
    assert "Used" in out and "unavailable" in out and "did not accept the key" in out
    assert "Listings used (shown only, not saved)" in out
    assert compare.main(["iPhone 15 Pro 256GB", "--no-woot", "--products", ""], session=s) == 0
    assert not [c for c in s.calls if "/feed/" in c[1] and c is s.calls[-1]]


@pytest.mark.parametrize("query, title, expected", [
    # made-up look-alikes of problem listings, not copies of real ones
    ("Pixel 8 128GB", 'Google Pixel7 8+128GB Unlocked phone, 8GB RAM', False),
    ("Pixel 8 128GB", "Google Pixel 6 8/128GB Black, very good", False),
    ("Pixel 8 128GB", "Google Pixel 8 128GB Black *LCD Burn*", False),
    ("Pixel 8 128GB", "Google Pixel 8 128GB Rose Unlocked, *Heavy Shadow* on display", False),
    ("Pixel 8 128GB", 'Google Pixel 8 6.2" 128GB Fully Unlocked for Any Carrier', True),
    ("Pixel 8 128GB", "Google Pixel 8 128GB Unlocked, No Burn-In", True),   # "no" cancels
    ("MacBook Air M3 8GB 256GB", "Apple MacBook Air 13 in 2024 Apple M3 256 GB 8 GB Gray", True),
    ("MacBook Air M3 8GB 256GB", 'Apple MacBook Air 13" M3 8GB 256GB Midnight, sold AS-IS', False),
    ("MacBook Air M3 16GB 256GB", "MacBook Air 13\" M3 16GB 256GB, SCREEN ISSUE", False),
    ("iPad 10th 64GB", 'Apple iPad (10th Generation) 10.9" 64GB WiFi', True),
    ("iPhone 13 128GB", "Apple iPhone 13 128GB Unlocked - no cracks, no damage", True),
])
def test_show_findings(query, title, expected):
    assert sources.title_matches(title, query) == expected


def test_woot_throttle(monkeypatch):
    """Woot allows 1 request per second: requests are spaced 1.1 s apart."""
    monkeypatch.setattr(sources, "WOOT_MIN_INTERVAL", 1.1)
    clock, waits = [100.0], []
    monkeypatch.setattr(sources.time, "monotonic", lambda: clock[0])
    def fake_sleep(sec):
        waits.append(round(sec, 2))
        clock[0] += sec
    monkeypatch.setattr(sources.time, "sleep", fake_sleep)
    pages = {1: {"Items": [{"OfferId": "p1"}], "TotalPages": 3},
             2: {"Items": [{"OfferId": "p2"}], "TotalPages": 3},
             3: {"Items": [{"OfferId": "p3"}], "TotalPages": 3}}
    s = FakeSession({"/feed/": lambda url, kw: FakeResponse(pages[kw["params"]["page"]])})
    sources.woot_feed(s, "K", "All")
    assert waits == [1.1, 1.1]                 # no wait before the first request
    assert sources.woot_requests_made(s) == 3


def test_woot_offer_cache():
    """An offer fetched once in a run is not requested again."""
    s = FakeSession({"/getoffers": FakeResponse(WOOT_OFFERS)})
    first = sources.woot_offer_details(s, "K", ["a1"])
    again = sources.woot_offer_details(s, "K", ["a1", "a1"])
    assert first == again == WOOT_OFFERS
    assert len([c for c in s.calls if c[0] == "POST"]) == 1


@pytest.mark.parametrize("status, words", [
    (403, "did not accept the key"), (429, "1,000 per day"), (500, "(500)")])
def test_woot_error_hints(status, words):
    s = FakeSession({"/feed/": FakeResponse({"message": "x"}, status=status)})
    with pytest.raises(sources.SourceError, match=r".*") as err:
        sources.woot_feed(s, "K", "Electronics")
    assert words in str(err.value)


def _keep(query, title):
    """Match a title with the product's own settings from products.csv."""
    import csv
    path = os.path.join(os.path.dirname(__file__), "..", "products.csv")
    rows = {r["query"]: r for r in csv.DictReader(l for l in open(path) if not l.startswith("#"))}
    p = rows[query]
    return sources.title_matches(title, query,
                                 sources.exclusion_words(p["exclude"].split(), p["allow"].split()))


@pytest.mark.parametrize("query, title, expected", [
    # made-up look-alikes of problem listings, not copies of real ones
    ("iPad 10th 64GB", "Apple iPad 10th Gen. 64GB Wi-Fi Silver, 10.9in", True),
    ("iPad 10th 64GB", "Apple iPad 10th Gen 64 GB with TikTok, A2757 Wi-Fi + 5G", False),
    ("iPad 10th 64GB", "Apple iPad 10th Gen A2696 64 GB Wi-Fi Pink, TIKTOK installed", False),
    ("iPad 10th 64GB", "Apple iPad 10th 64GB Wi-Fi + Cellular, very good", False),
    ("iPad 10th 64GB", "iPad 10th Gen 64GB A2757 Unlocked Silver", False),
    ("Pixel 8 128GB", "Google Pixel 8 128 GB or 256 GB, Unlocked, choose size", False),
    ("Pixel 8 128GB", "Google Pixel 8 Tensor G3 8+128GB 6.2in, new and sealed", True),
    ("Pixel 8 128GB", "Google Pixel 8 128GB Black, Spectrum Lock", False),
    ("Pixel 8 128GB", "Google Pixel 8 128GB Unlocked, No iCloud Lock", True),
    ("Pixel 8 128GB", "Google Pixel 8 128GB no box, cracked back", False),
    ("MacBook Air M2 8GB 256GB", 'Apple MacBook Air 13.6" laptop, M2, 8GB, 256GB SSD', True),
    ("MacBook Air M2 8GB 256GB", "Apple MacBook Air 13.6 M2 16GB 256GB Midnight", False),
    ("MacBook Air M2 8GB 256GB", 'MacBook Air 13" M2 8GB 256GB, SPEAKER ISSUE', False),
    ("Steam Deck OLED 512GB", "Valve Steam Deck OLED 512GB / 1TB", False),
])
def test_second_show_findings(query, title, expected):
    assert _keep(query, title) is expected


def test_other_storage():
    assert sources.other_storage("Pixel 8 128GB 256GB", "Pixel 8 128GB")
    assert not sources.other_storage("Pixel 8 128GB 8GB RAM", "Pixel 8 128GB")   # memory
    assert not sources.other_storage("MacBook Air 16GB 256GB", "MacBook Air M3 16GB 256GB")
    assert not sources.other_storage("AirPods Pro 2 128GB", "AirPods Pro 2")     # no size asked
    assert sources.other_storage("Steam Deck OLED 1TB", "Steam Deck OLED 512GB")
