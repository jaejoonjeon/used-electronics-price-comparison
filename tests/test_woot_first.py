"""Tests for the Woot-first comparison (fake API responses only)."""
import csv
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import woot_first  # noqa: E402
from test_sources import (FakeResponse, FakeSession, WOOT_FEED, WOOT_OFFERS,  # noqa: E402
                          ebay_route)


@pytest.mark.parametrize("title, query", [
    ("Apple iPhone 14 Pro 128GB Unlocked - Space Black (Refurbished)", "iPhone 14 Pro 128GB"),
    ("Apple iPhone 13 (Choose Your Storage: 128GB, 256GB) (Refurbished)", "iPhone 13 256GB"),
    ("Bose QuietComfort Ultra Wireless Noise Cancelling Headphones (Refurbished)",
     "Bose QuietComfort Ultra"),
    ('Dell Latitude 7420 14" Laptop, Intel Core i5, 16GB RAM, 512GB SSD (Refurbished)',
     "Dell Latitude 7420 14 512GB"),
    ("Samsung Galaxy Tab S9 FE 128GB Wi-Fi Tablet (Open Box)", "Samsung Galaxy Tab S9 FE 128GB"),
    ('Apple MacBook Air 13.6" M2 8GB 256GB SSD (Refurbished)', "MacBook Air M2 256GB"),
    ("Apple AirPods Pro (2nd Generation) with MagSafe Case (Refurbished)", "AirPods Pro 2"),
    ("Apple iPad 10th Gen 64GB Wi-Fi - Silver (Refurbished)", "iPad 10 64GB"),
    # stock codes and repeated brands (made-up look-alikes)
    ("Dell Z-LT-DELL-AB12CD-N Dell Alienware 16 Aurora Laptop (New)",
     "Dell Alienware 16 Aurora"),
    ("Lenovo Z-LT-LEN-12AB345CDE-R Lenovo IdeaPad Pro 5i (Refurbished)", "Lenovo IdeaPad Pro 5i"),
    ('HP 16-bh0095cl HP OmniBook 7 16" Touch Laptop (Refurbished)', "HP OmniBook 7 16"),
    ('Apple MH9G4LL/A iPad Air 13" M4 Wi-Fi + Cell 128GB (New)', "iPad Air 13 M4 Cellular 128GB"),
    ("Apple IPAD AIR-M2 13IN PURPLE US MV2N3LL/A 512GB (Open Box)", "IPAD AIR-M2 13 512GB"),
    ("HP 123456789012 HP 600G6 mini i7-10700T 2TB (Refurbished)", "HP 600G6 mini i7-10700T 2TB"),
])
def test_woot_query(title, query):
    assert woot_first.woot_query(title) == query


def test_variant_excludes():
    assert woot_first.variant_excludes("iPhone 14 Pro 128GB") == \
        ["max", "plus", "mini", "ultra", "lite", "fe", "air"]
    assert "pro" in woot_first.variant_excludes("iPhone 14 128GB")
    assert "air" not in woot_first.variant_excludes("IPAD AIR-M2 13 512GB")
    # laptops: "Ultra" and "Pro" name processors and options, not other models
    assert woot_first.variant_excludes("HP OmniBook 7 16", "laptop") == []


def test_candidates_put_standard_products_first():
    items = [
        {"title": "ASUS ROG Zephyrus G16 Laptop", "price_usd": 1800.0, "tier": "refurbished"},
        {"title": "Samsung Soundbar HW-Q900H", "price_usd": 750.0, "tier": "new"},
        {"title": "Apple iPhone 14 128GB", "price_usd": 250.0, "tier": "refurbished"},
        {"title": "Sony WH-1000XM5 Headphones", "price_usd": 228.0, "tier": "refurbished"},
    ]
    got = woot_first.candidates(items)                    # laptops left out by default
    assert [c["category"] for c in got] == ["phone", "headphones", None]
    got = woot_first.candidates(items, include_laptops=True)
    assert [c["category"] for c in got] == ["phone", "headphones", "laptop", None]


@pytest.mark.parametrize("item, offer, query", [
    # cut-off item titles and colours (made-up look-alikes)
    ("Beats Powerbeats Pro 2 Earbud Quick Sand", "Beats Powerbeats Pro 2 Wireless Earbuds",
     "Beats Powerbeats Pro 2"),
    ("iPad Air 13 M4 Cell Starli 128GB", 'Apple iPad Air 13" M4 Wi-Fi + Cellular (New)',
     "iPad Air 13 M4 Cellular 128GB"),
    ("Sony WH-1000XM5 Headph", None, "Sony WH-1000XM5"),
    ("JBL JBLT770NCBLKAM Tune 770NC Bla", None, "JBL Tune 770NC"),
    ("Beats Studio Buds Cosmic Cos", "Beats Studio Buds True Wireless Earbuds", "Beats Studio Buds"),
    ("Apple iPhone 14 128GB Unlocked - Midnight", "Apple iPhone 14 (Refurbished)", "iPhone 14 128GB"),
])
def test_woot_query_uses_offer_title(item, offer, query):
    assert woot_first.woot_query(item, offer) == query


def test_candidates():
    items = [
        {"title": "Apple iPhone 14 128GB Unlocked - Blue", "price_usd": 400.0, "tier": "refurbished"},
        {"title": "Apple iPhone 14 128GB Unlocked - Red", "price_usd": 380.0, "tier": "refurbished"},
        {"title": "Anker USB Hub", "price_usd": 20.0, "tier": "new"},              # too cheap
        {"title": "Mystery Gadget X1 Pro", "price_usd": 90.0, "tier": "unknown"},  # no condition
        {"title": "Apple AirPods 3 2-Pack", "price_usd": 150.0, "tier": "new"},    # bundle
        {"title": "Samsung Galaxy S23 128GB", "price_usd": 300.0, "tier": "used"},
    ]
    got = woot_first.candidates(items)
    assert [(c["query"], c["price_usd"]) for c in got] == \
        [("iPhone 14 128GB", 380.0), ("Samsung Galaxy S23 128GB", 300.0)]


def test_run_end_to_end(tmp_path, monkeypatch):
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "WOOT_API_KEY"]:
        monkeypatch.setenv(k, "x")
    s = FakeSession({"/oauth2/token": FakeResponse({"access_token": "T"}),
                     "/item_summary/search": ebay_route,
                     "/feed/": FakeResponse(WOOT_FEED),
                     "/getoffers": FakeResponse(WOOT_OFFERS)})
    out = tmp_path / "woot_first.csv"
    assert woot_first.main(["--out", str(out), "--woot-feeds", "Electronics"], session=s) == 0
    rows = list(csv.DictReader(open(out, encoding="utf-8")))
    top = rows[0]
    assert top["woot_query"] == "iPhone 15 Pro 256GB" and top["woot_tier"] == "refurbished"
    # eBay refurbished (certified + seller IDs) median 620; used 490, 500, 520 -> 500
    # (the $15 case and the Pro Max are left out)
    assert float(top["ebay_same_tier_median_usd"]) == 620.0
    # the refurbished search is split by grade without extra calls
    assert top["ebay_certified_refurb_n"] == "3" and float(top["ebay_certified_refurb_median_usd"]) == 620.0
    assert top["ebay_refurb_good_n"] == "0" and top["ebay_refurb_good_median_usd"] == ""
    assert float(top["ebay_used_median_usd"]) == 500.0 and top["ebay_used_n"] == "3"
    # Woot price (free Prime shipping, no tax) vs eBay medians, which include shipping
    assert float(top["woot_vs_ebay_same_tier_pct"]) == -11.3   # 549.99 vs 620
    # phone shipping $9; eBay fee on 500 x 1.0753; Woot price taxed 8.875%
    # 500 - (0.136 x 537.65 + 0.40) - 9 - 549.99 x 1.08875 = -181.32
    assert float(top["ship_out_usd"]) == 9.0
    assert float(top["resale_margin_usd"]) == pytest.approx(-181.32)
    assert top["confidence"] == "low"                          # under 10 listings
    assert rows[1]["woot_query"] == "iPhone 15 Pro 128GB"
    assert rows[1]["confidence"] == "no match" and rows[1]["resale_margin_usd"] == ""
    # no eBay titles, links or sellers are saved
    assert set(top) == set(woot_first.fieldnames())


def test_skipped_without_woot_key(monkeypatch, capsys):
    monkeypatch.delenv("WOOT_API_KEY", raising=False)
    assert woot_first.main([], session=FakeSession({})) == 0
    assert "skipped" in capsys.readouterr().out
