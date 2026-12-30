# Used vs. Refurbished: What Does Buying Safety Cost?

When you buy a used phone or laptop, you can take a plain used listing from a stranger, or pay more for a refurbished one that comes with an inspection, returns and usually a warranty. How big is that premium, and does it hold for every product?

This tool compares **eBay asking prices by condition** for a list of electronics: new, open box, certified refurbished, each refurbished grade (Excellent, Very Good, Good) and used. For each product it reports the median price of every condition and the premium that condition carries over plain used.

It grew out of my experience reselling electronics on secondhand marketplaces, where pricing meant checking many listings by hand.

## No price data in this repository

This repository has the code only. eBay's API License Agreement limits how its content can be stored and published, so my own results are not included. You can run the tool with your own free eBay developer keys and see current prices.

`examples/sample_output_FAKE.csv` shows what the output looks like. **Its products and numbers are made up.**

If you save or publish your own results, check the [eBay API License Agreement](https://developer.ebay.com/develop/get-started/api-license-agreement) first.

## Setup

1. Create an [eBay developer account](https://developer.ebay.com/) and a **Production** keyset.
2. Set the keys as Colab Secrets or environment variables: `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET`. **Never put keys in the code or commit them.**

## Run it

**In Google Colab:** open `run_in_colab.ipynb` and run the cells in order.

**On your computer:**

```
pip install requests pytest
python -m pytest -q tests

# one product
python compare.py "iPhone 15 Pro 256GB" --no-woot

# every product in products.csv
python batch.py --products products.csv --out results/summary.csv --no-woot
```

`--show 5` prints five listings per condition with links, so you can check by eye what a median is made of. They are printed only, never saved.

## Products

`products.csv` holds the 16 products I tracked: phones, tablets, laptops, headphones and game consoles. Edit it freely.

| Column | Meaning |
| --- | --- |
| `query` | Product to search |
| `exclude` | Words that rule a listing out, such as `max`, so "15 Pro" does not match "15 Pro Max" |
| `allow` | Words that are normally excluded but should be kept |
| `category` | `phone`, `tablet`, `laptop`, `headphones` or `gaming` |
| `min_price` | Listings below this price (USD) are dropped as accessories or parts |

## How it works

1. **Search.** Each condition is searched separately through eBay's official Browse API, in one eBay category. No site is scraped.
2. **Match.** A listing counts only if its title contains every word of the product name and none of the excluded words (cases, "for parts", "locked" and similar).
3. **Clean.** Prices far from the median (below 0.4x or above 2.5x) are dropped, and the check repeats with the new median.
4. **Summarize.** The tool reports each condition's listing count, median price with shipping, and premium over used. Conditions with fewer than 10 listings are flagged as too thin to trust.

## Limits

- These are **asking prices, not sold prices**.
- Title matching is not perfect. It can miss listings or keep wrong ones.
- Sellers' titles do not always match eBay's condition grade. The tool uses eBay's grade.
- I ran it weekly for five weeks, which is enough to see a pattern but not to prove what causes it.

## About the Woot code

An earlier version also compared eBay with Woot!, an Amazon company. Woot stopped giving out API keys on November 20, 2026, so the project now uses eBay alone. The Woot code is still here, and `--no-woot` skips it.

## AI assistance

An AI assistant (Claude) wrote most of the code. I chose the question, the products and the comparison.

## License

The code is under the [MIT License](LICENSE). It does not cover any eBay data you collect with it.
