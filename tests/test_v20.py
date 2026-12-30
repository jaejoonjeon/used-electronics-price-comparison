"""Checks for the v20 fixes (second --show run, Nov 27, 2026).

The titles are made-up look-alikes of the problem listings, not copies of
real eBay listings, so no eBay data is stored in the repo.
"""
import pytest

import sources
from test_sources import _keep


@pytest.mark.parametrize("query, title, expected", [
    # A3162 and A2777 are China-only Wi-Fi + Cellular iPads (Apple's model list)
    ("iPad 10th 64GB", "Apple iPad (10th Generation) A3162 64 GB, Wi-Fi, 10.9 in - Silver", False),
    ("iPad 10th 64GB", "Apple iPad 10th Gen A2777 64GB Blue", False),
    ("iPad 10th 64GB", "Apple iPad (10th Generation) A2696 64 GB, Wi-Fi, 10.9 in - Blue", True),
    # the M2 Air sold in 2023 is the 15-inch, even when "15" is left out
    ("MacBook Air M2 8GB 256GB", "Apple 2023 MacBook Air M2 8-Core CPU 10-Core GPU 8GB 256GB SSD", False),
    ("MacBook Air M2 8GB 256GB", "Apple MacBook Air 13.6 2022 M2 8GB 256GB Midnight MLY33LL/A", True),
    # iPads priced with a pencil or stylus
    ("iPad 10th 64GB", "Apple iPad 10th Generation 64GB Silver & Apple Pencil 2", False),
    ("iPad 10th 64GB", "iPad 10th Gen 64GB Wi-Fi Blue w/ Stylus", False),
    ("iPad 10th 64GB", "Apple iPad 10th Gen 64GB Wi-Fi Blue, Works With Apple Pencil", True),
    # a bare "Read" at the end of a title
    ("MacBook Air M2 8GB 256GB", "Apple MacBook Air 2022 13in M2 8GB RAM 256GB SSD Read", False),
    ("MacBook Air M2 8GB 256GB", "Apple MacBook Air 2022 M2 8GB 256GB Ready to Ship", True),
])
def test_v20_title_rules(query, title, expected):
    assert _keep(query, title) is expected


def _rows(prices):
    return [{"price_usd": p, "shipping_usd": 0.0, "title": "x"} for p in prices]


def test_outliers_rechecked_with_new_median():
    prices = [380, 400, 405, 410, 420, 1040, 50000, 50000, 50000, 20000]
    kept, dropped = sources.drop_price_outliers(_rows(prices))
    assert dropped == 5 and max(r["price_usd"] for r in kept) == 420
    kept, dropped = sources.drop_price_outliers(_rows(prices), passes=1)
    assert dropped == 4                                  # one pass keeps the 1,040
