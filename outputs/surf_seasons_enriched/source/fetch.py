"""Build the pinned FreshRetailNet-50K hourly panel with Python's standard library."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, timedelta
from decimal import Decimal
import gzip
from hashlib import sha256
import io
import json
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen


DATASET = "Dingdong-Inc/FreshRetailNet-50K"
REVISION = "c374e85975c82816c495acfa904cc55ab14a47d3"
VIEWER = "https://datasets-server.huggingface.co/rows"
PAGE_SIZE = 100
POOL_SIZE = 20
SPLITS = {"train": (date(2024, 3, 28), 90, 2000), "eval": (date(2024, 6, 26), 7, 200)}
DAILY_FIELDS = ("discount", "holiday_flag", "activity_flag", "precpt", "avg_temperature",
                "avg_humidity", "avg_wind_level", "city_id")
COLUMNS = ("store_id", "product_id", "date", "hour", "sales", "stockout", "split", *DAILY_FIELDS)


def get_page(task):
    split, offset = task
    query = urlencode({"dataset": DATASET, "config": "default", "split": split,
                       "offset": offset, "length": PAGE_SIZE})
    for attempt in range(4):
        try:
            with urlopen(f"{VIEWER}?{query}", timeout=25) as response:
                revision = response.headers.get("X-Revision")
                if revision != REVISION:
                    raise ValueError(f"Expected FreshRetailNet revision {REVISION}, got {revision!r}")
                page = json.load(response, parse_float=Decimal)
            if [entry["row_idx"] for entry in page["rows"]] != list(range(offset, offset + PAGE_SIZE)):
                raise ValueError(f"Unexpected source row indexes in {split} at offset {offset}")
            return split, [entry["row"] for entry in page["rows"]]
        except HTTPError as error:
            if attempt == 3 or error.code not in {429, 500, 502, 503, 504}:
                raise
        except (URLError, TimeoutError):
            if attempt == 3:
                raise
        sleep(2 ** attempt)


def source_prefixes():
    tasks = [(split, offset) for split, (_, _, limit) in SPLITS.items() for offset in range(0, limit, PAGE_SIZE)]
    by_split = {split: defaultdict(list) for split in SPLITS}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for split, rows in pool.map(get_page, tasks):
            for row in rows:
                by_split[split][row["store_id"], row["product_id"]].append(row)
    return by_split


def complete_days(rows, first, count):
    dates = [(first + timedelta(days=offset)).isoformat() for offset in range(count)]
    if sorted(row["dt"] for row in rows) != dates:
        return False
    for row in rows:
        sales, availability = row["hours_sale"], row["hours_stock_status"]
        if not (isinstance(sales, list) and isinstance(availability, list) and len(sales) == len(availability) == 24):
            return False
        if any(type(value) not in (int, Decimal) or not Decimal(value).is_finite() or value < 0 for value in sales):
            return False
        if any(type(value) is not int or value not in (0, 1) for value in availability):
            return False
    return True


def export(prefixes, output):
    pairs = [pair for pair in prefixes["train"] if all(complete_days(prefixes[split].get(pair, []), first, days)
             for split, (first, days, _) in SPLITS.items())][:POOL_SIZE]
    if len(pairs) != POOL_SIZE:
        raise ValueError(f"Expected {POOL_SIZE} continuous train/eval pairs, found {len(pairs)}")

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as compressed, \
            io.TextIOWrapper(compressed, encoding="utf-8", newline="") as text:
        writer = csv.writer(text, lineterminator="\n")
        writer.writerow(COLUMNS)
        for pair in pairs:
            for split in SPLITS:
                for row in sorted(prefixes[split][pair], key=lambda item: item["dt"]):
                    covariates = [row[field] for field in DAILY_FIELDS]
                    for hour, (sales, stockout) in enumerate(zip(row["hours_sale"], row["hours_stock_status"], strict=True)):
                        writer.writerow([*pair, row["dt"], hour, sales, stockout, split, *covariates])
    hours = len(pairs) * sum(days for _, days, _ in SPLITS.values()) * 24
    print(f"{len(pairs)} pairs, {hours} observed hours, {output.stat().st_size} compressed bytes")
    print(f"SHA-256 {sha256(output.read_bytes()).hexdigest()}")
    print("Pairs (store_id, product_id):", pairs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("hourly.csv.gz"))
    export(source_prefixes(), parser.parse_args().output)
