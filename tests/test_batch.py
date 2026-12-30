"""Tests for batch mode and the `allow` option (fake API responses only)."""
import csv
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
import batch  # noqa: E402
import sources  # noqa: E402
from test_sources import (FakeResponse, FakeSession, WOOT_FEED, WOOT_OFFERS,  # noqa: E402
                          ebay_route)


def test_allow_keeps_a_default_word():
    title = "Apple AirPods Pro 2 with MagSafe Charging Case"
    assert not sources.title_matches(title, "AirPods Pro 2", sources.exclusion_words())
    assert sources.title_matches(title, "AirPods Pro 2",
                                 sources.exclusion_words(allow=["case"]))
    # allow removes only that word; others still apply
    assert not sources.title_matches("AirPods Pro 2 case for parts", "AirPods Pro 2",
                                     sources.exclusion_words(allow=["case"]))


def test_load_products(tmp_path):
    f = tmp_path / "p.csv"
    f.write_text("# comment\nquery,exclude,allow,category,min_price\n"
                 "iPhone 15 Pro 256GB,max,,phone,200\n,,,,\n"
                 "AirPods Pro 2,left right,case,headphones,\n")
    prods = batch.load_products(str(f))
    assert [p["query"] for p in prods] == ["iPhone 15 Pro 256GB", "AirPods Pro 2"]
    assert prods[1]["exclude"] == ["left", "right"] and prods[1]["allow"] == ["case"]
    assert prods[0]["min_price"] == 200.0 and prods[1]["min_price"] is None
    # the shipped product list loads and every category maps to an eBay ID
    shipped = batch.load_products(os.path.join(os.path.dirname(__file__), "..", "products.csv"))
    assert len(shipped) == 16
    assert all(sources.ebay_category_id(p["category"]) for p in shipped)


def test_batch_end_to_end(tmp_path, monkeypatch):
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "WOOT_API_KEY"]:
        monkeypatch.setenv(k, "x")
    products = tmp_path / "products.csv"
    products.write_text("query,exclude,allow,category\n"
                        "iPhone 15 Pro 256GB,max,,phone\n"
                        "Galaxy S24 128GB,ultra,,phone\n")
    out = tmp_path / "results" / "summary.csv"
    s = FakeSession({"/oauth2/token": FakeResponse({"access_token": "T"}),
                     "/item_summary/search": ebay_route,
                     "/feed/": FakeResponse(WOOT_FEED),
                     "/getoffers": FakeResponse(WOOT_OFFERS)})
    argv = ["--products", str(products), "--out", str(out), "--woot-feeds", "Electronics"]
    assert batch.main(argv, session=s) == 0

    rows = list(csv.DictReader(open(out, encoding="utf-8")))
    assert len(rows) == 2 and rows[0]["category"] == "phone"
    iphone = rows[0]
    assert float(iphone["ebay_used_median_usd"]) == 500.0
    assert float(iphone["ebay_certified_refurb_premium_vs_used_pct"]) == 24.0  # 620 vs 500
    assert float(iphone["woot_refurbished_min_usd"]) == 549.99
    assert iphone["woot_matching_offers"] == "1" and iphone["error"] == ""
    assert float(iphone["ebay_refurb_excellent_median_usd"]) == 560.0
    assert float(iphone["ebay_refurbished_premium_vs_used_pct"]) == 8.0   # 540 vs 500
    assert iphone["thin_tiers"] == ("new:3 open_box:2 certified_refurb:3 refurb_excellent:1 "
                                    "refurb_very_good:1 refurb_good:1 refurbished:3 used:3")
    galaxy = rows[1]                       # no matching listings in the fake data
    assert galaxy["ebay_used_median_usd"] == "" and galaxy["woot_matching_offers"] == "0"

    # Woot feed downloaded once for both products, not once per product
    feed_calls = [c for c in s.calls if "/feed/" in c[1]]
    assert len(feed_calls) == 1
    # each offer's details fetched once, shared by the product list and Woot-first
    posted = [oid for c in s.calls if "/getoffers" in c[1] for oid in c[2]["json"]]
    assert len(posted) == len(set(posted))
    # nothing but summary columns is saved (no titles, links or sellers)
    assert set(rows[0]) == set(batch.fieldnames())

    # the Woot-first comparison ran too, from the same feed download
    woot_rows = list(csv.DictReader(open(tmp_path / "results" / "woot_first.csv",
                                         encoding="utf-8")))
    assert [r["woot_query"] for r in woot_rows] == ["iPhone 15 Pro 256GB", "iPhone 15 Pro 128GB"]
    # one eBay token for the whole run, not one per product
    assert len([c for c in s.calls if "/oauth2/token" in c[1]]) == 1

    # a second run on the same day replaces that day's rows instead of doubling them
    batch.main(argv, session=s)
    rows = list(csv.DictReader(open(out, encoding="utf-8")))
    assert len(rows) == 2
    woot_rows = list(csv.DictReader(open(tmp_path / "results" / "woot_first.csv",
                                         encoding="utf-8")))
    assert len(woot_rows) == 2


def test_append_rows_keeps_one_run_per_day(tmp_path):
    out = str(tmp_path / "s.csv")
    batch.append_rows(out, [{"date": "2026-11-19", "x": 1}], ["date", "x"])
    batch.append_rows(out, [{"date": "2026-11-20", "x": 2}, {"date": "2026-11-20", "x": 3}],
                      ["date", "x"])
    batch.append_rows(out, [{"date": "2026-11-20", "x": 4}], ["date", "x"])   # rerun
    rows = list(csv.DictReader(open(out, encoding="utf-8")))
    assert [(r["date"], r["x"]) for r in rows] == [("2026-11-19", "1"), ("2026-11-20", "4")]


def test_batch_records_errors(tmp_path, monkeypatch):
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"]:
        monkeypatch.setenv(k, "x")
    monkeypatch.delenv("WOOT_API_KEY", raising=False)
    products = tmp_path / "products.csv"
    products.write_text("query,exclude,allow,category\niPhone 15 Pro 256GB,,,phone\n")
    out = tmp_path / "summary.csv"
    s = FakeSession({"/oauth2/token": FakeResponse({"error": "invalid_client"}, 401)})
    batch.main(["--products", str(products), "--out", str(out)], session=s)
    row = next(csv.DictReader(open(out, encoding="utf-8")))
    assert "eBay token request failed (401)" in row["error"]
    assert row["woot_matching_offers"] == ""          # no Woot key -> skipped


def test_append_rows_keeps_old_columns_apart(tmp_path):
    out = tmp_path / "summary.csv"
    out.write_text("date,query\n2026-11-19,iPhone\n")       # written by an older version
    batch.append_rows(str(out), [{"date": "2026-11-20", "x": 1}], ["date", "x"])
    assert (tmp_path / "summary_old_columns.csv").read_text().startswith("date,query")
    assert out.read_text().splitlines() == ["date,x", "2026-11-20,1"]
    batch.append_rows(str(out), [{"date": "2026-11-21", "x": 2}], ["date", "x"])
    assert len(out.read_text().splitlines()) == 3           # same columns: just appended


def test_batch_show_prints_listings(tmp_path, monkeypatch, capsys):
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"]:
        monkeypatch.setenv(k, "x")
    monkeypatch.delenv("WOOT_API_KEY", raising=False)
    products = tmp_path / "products.csv"
    products.write_text("query,exclude,allow,category,min_price\niPhone 15 Pro 256GB,max,,phone,\n")
    s = FakeSession({"/oauth2/token": FakeResponse({"access_token": "T"}),
                     "/item_summary/search": ebay_route})
    batch.main(["--products", str(products), "--out", str(tmp_path / "s.csv"), "--show", "3"],
               session=s)
    out = capsys.readouterr().out
    assert "listings used (shown only, not saved)" in out
    assert "Refurbished: Very Good (1 kept)" in out and "Apple iPhone 15 Pro 256GB Unlocked" in out
    saved = (tmp_path / "s.csv").read_text()
    assert "Unlocked" not in saved                       # titles are never written


def test_batch_no_woot(tmp_path, monkeypatch):
    """--no-woot skips Woot even when a key is set: no Woot requests, no error."""
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "WOOT_API_KEY"]:
        monkeypatch.setenv(k, "x")
    products = tmp_path / "products.csv"
    products.write_text("query,exclude,allow,category\niPhone 15 Pro 256GB,max,,phone\n")
    out = tmp_path / "results" / "summary.csv"
    s = FakeSession({"/oauth2/token": FakeResponse({"access_token": "T"}),
                     "/item_summary/search": ebay_route,
                     "/feed/": FakeResponse({"message": "Forbidden"}, status=403)})
    assert batch.main(["--products", str(products), "--out", str(out), "--no-woot"],
                      session=s) == 0
    assert not [c for c in s.calls if "woot" in c[1]]
    row = list(csv.DictReader(open(out, encoding="utf-8")))[0]
    assert row["error"] == "" and row["woot_matching_offers"] == ""
    assert float(row["ebay_used_median_usd"]) == 500.0
    assert not (tmp_path / "results" / "woot_first.csv").exists()


def test_batch_stops_without_ebay_keys(tmp_path, monkeypatch, capsys):
    """Missing eBay keys save nothing, so a good run's rows are never replaced by blanks."""
    for k in ["EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET", "WOOT_API_KEY"]:
        monkeypatch.delenv(k, raising=False)
    out = tmp_path / "results" / "summary.csv"
    assert batch.main(["--out", str(out), "--no-woot"], session=FakeSession({})) == 1
    assert not out.exists() and "Nothing was saved" in capsys.readouterr().out
