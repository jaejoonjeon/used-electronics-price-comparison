"""Checks for the v19 fixes (found with --show on Nov 27, 2026).

The titles below are made-up look-alikes of the problem listings, not copies
of real eBay listings, so no eBay data is stored in the repo.
"""
import os

import pytest

import compare
import sources
from test_sources import FakeResponse, FakeSession

PRODUCTS = os.path.join(os.path.dirname(__file__), "..", "products.csv")


def _keep(query, title, exclude=""):
    return sources.title_matches(title, query, sources.exclusion_words(exclude.split()))


@pytest.mark.parametrize("query, title, expected", [
    # parts and empty boxes
    ("MacBook Air M2 256GB", "MacBook Air 13 M2 A2681 Logic Board 8GB 256GB Tested", False),
    ("MacBook Air M2 256GB", "Apple MacBook Air M2 256GB *Empty Box* Only Packaging", False),
    ("MacBook Air M2 256GB", "MacBook Air M2 13in 8GB 256GB Motherboard Replacement", False),
    ("MacBook Air M2 256GB", "Apple MacBook Air M2 8GB 256GB Midnight - Read Desc", False),
    # bundles priced with extras
    ("iPad 10th 64GB", "Apple iPad 10th Gen 64GB Wi-Fi Blue AND Magic Keyboard Folio", False),
    ("iPad 10th 64GB", "iPad 10th Generation 64GB WiFi Bundle w/ Pencil", False),
    # models made for other regions
    ("iPad 10th 64GB", "Apple iPad 10th Gen 64GB Silver Wi-Fi MPQ03J/A Japan Model", False),
    ("MacBook Air M2 256GB", "Apple MacBook Air M2 256GB 8GB Gray MQKR3B/A UK", False),
    ("Pixel 8 128GB", "Google Pixel 8 128GB SIM Free Japanese Version Obsidian", False),
    # still kept
    ("MacBook Air M2 256GB", "Apple MacBook Air 13.6 M2 8GB 256GB Midnight MLY33LL/A", True),
    ("iPad 10th 64GB", "Apple iPad 10th Gen 64GB Wi-Fi Blue A2696 MPQ13LL/A", True),
    ("Pixel 8 128GB", "Google Pixel 8 128GB Unlocked Hazel No iCloud Lock", True),
    ("MacBook Air M2 256GB", "MacBook Air M2 256GB 8GB Starlight, keyboard like new", True),
])
def test_v19_title_rules(query, title, expected):
    assert _keep(query, title) is expected


def test_apple_region_codes():
    assert sources.foreign_apple_model("iPad MPQ03J/A") is True
    assert sources.foreign_apple_model("MacBook MQKR3B/A") is True
    assert sources.foreign_apple_model("MacBook MLY33LL/A") is False
    assert sources.foreign_apple_model("MacBook Air M2 2022 A2681") is False   # no part number


def _rows(prices):
    return [{"price_usd": p, "shipping_usd": 0.0, "title": "x"} for p in prices]


def test_drop_price_outliers():
    kept, dropped = sources.drop_price_outliers(_rows([300, 310, 290, 305, 50000]))
    assert dropped == 1 and max(r["price_usd"] for r in kept) == 310
    kept, dropped = sources.drop_price_outliers(_rows([1000, 950, 1050, 25, 355]))
    assert dropped == 2                                   # empty box and logic board
    kept, dropped = sources.drop_price_outliers(_rows([300, 50000]))
    assert dropped == 0 and len(kept) == 2                # too few to judge
    # shipping counts toward the price
    rows = [{"price_usd": 1.0, "shipping_usd": 299.0, "title": "x"}] + _rows([300, 300, 300])
    assert sources.drop_price_outliers(rows)[1] == 0


def test_find_product_row_with_missing_word():
    import batch
    products = batch.load_products(PRODUCTS)
    row, _ = compare.find_product_row("MacBook Air M2 256GB", products)
    assert row["query"] == "MacBook Air M2 8GB 256GB"
    row, _ = compare.find_product_row("ipad 10th 64gb", products)          # exact, any case
    assert row["query"] == "iPad 10th 64GB"
    row, _ = compare.find_product_row("Pixel 8 Pro", products)             # only the Pro row
    assert row["query"] == "Pixel 8 Pro 128GB"
    row, cands = compare.find_product_row("MacBook Air 256GB", products)   # M2 or M3?
    assert row is None and len(cands) >= 2
    row, cands = compare.find_product_row("Galaxy Tab S9", products)
    assert row is None and cands == []


def test_apply_defaults_prints_which_row(tmp_path, capsys):
    import argparse
    args = argparse.Namespace(query="MacBook Air M2 256GB", exclude=None, allow=None,
                              category=None, min_price=None, products=PRODUCTS)
    compare.apply_product_defaults(args)
    out = capsys.readouterr().out
    assert "MacBook Air M2 8GB 256GB" in out and "Using settings" in out
    assert args.category == "laptop" and "16gb" in args.exclude and args.min_price == 250
    assert args.query == "MacBook Air M2 256GB"           # your query is still the search
    args = argparse.Namespace(query="Galaxy Tab S9", exclude=None, allow=None,
                              category=None, min_price=None, products=PRODUCTS)
    compare.apply_product_defaults(args)
    assert "only the default filters are used" in capsys.readouterr().out


def _item(title, price):
    return {"title": title, "price": {"value": str(price), "currency": "USD"},
            "shippingOptions": [{"shippingCost": {"value": "0"}}],
            "conditionId": "1000", "condition": "New", "itemWebUrl": ""}


def test_report_shows_dropped_outliers(monkeypatch, capsys):
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"]:
        monkeypatch.setenv(k, "x")
    new = [_item("Apple iPad 10th Gen 64GB Wi-Fi Silver", p) for p in (450, 460, 470, 480)]
    new.append(_item("Apple iPad 10th Gen 64GB Wi-Fi Pink", 50000))

    def route(url, kw):
        first_id = kw["params"]["filter"].split("{")[1].split("|")[0].split("}")[0]
        return FakeResponse({"itemSummaries": new if first_id == "1000" else []})

    s = FakeSession({"/oauth2/token": FakeResponse({"access_token": "T"}),
                     "/item_summary/search": route})
    assert compare.main(["iPad 10th 64GB", "--no-woot", "--products", ""], session=s) == 0
    out = capsys.readouterr().out
    line = next(l for l in out.splitlines() if l.strip().startswith("New "))
    assert "$465" in line and "4 of 5 kept" in line and "1 far-off price(s) dropped" in line
