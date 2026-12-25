"""What the site costs per month, item by item, from AWS's public price list:

    python scripts/estimate_cost.py [--region eu-central-1]

An estimate for a demo that is always on and hardly used. Not included: tax, data that visitors
download, and the short time during a release when two tasks run. It needs no account.
"""

from __future__ import annotations

import argparse
import csv
import io
import urllib.request

HOURS = 730
PRICES = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/{service}/current/{region}/index.csv"

# What the infrastructure code creates: (item, price list, words in the price's description, units per month, note)
ITEMS = [
    ("Site task: 0.5 vCPU", "AmazonECS", ("Fargate - vCPU",), 0.5 * HOURS, "always on"),
    ("Site task: 1 GB memory", "AmazonECS", ("Fargate - Memory",), 1.0 * HOURS, ""),
    ("Gate task: 0.25 vCPU", "AmazonECS", ("Fargate - vCPU",), 0.25 * HOURS, "a service of its own"),
    ("Gate task: 0.5 GB memory", "AmazonECS", ("Fargate - Memory",), 0.5 * HOURS, ""),
    ("Load balancer", "AWSELB", ("per Application LoadBalancer-hour",), HOURS, "internal"),
    ("Load balancer use", "AWSELB", ("used Application load balancer capacity",), 0.05 * HOURS, "assumed: 5% of one unit"),
    ("Two public addresses", "AmazonVPC", ("In-use public IPv4",), 2 * HOURS, "the tasks' way out"),
    ("Key for the state", "awskms", ("customer managed KMS key version",), 1, ""),
    ("Secret", "AWSSecretsManager", ("per Secret",), 1, ""),
    ("Five log metrics", "AmazonCloudWatch", ("metric-month for the first 10,000",), 5, ""),
    ("Eight alarms", "AmazonCloudWatch", ("per alarm metric month (standard",), 8, ""),
    ("Logs", "AmazonCloudWatch", ("custom log data ingested in Standard",), 0.5, "assumed: 0.5 GB"),
    ("Images", "AmazonECR", ("GB-month of data storage",), 3, "assumed: 3 GB"),
]


def price_list(service: str, region: str) -> list[dict[str, str]]:
    with urllib.request.urlopen(PRICES.format(service=service, region=region), timeout=120) as reply:  # noqa: S310 - a fixed https address
        text = io.TextIOWrapper(reply, encoding="utf-8")
        for _ in range(5):  # lines about the file itself
            next(text)
        return [row for row in csv.DictReader(text) if row["TermType"] == "OnDemand"]


def price(rows: list[dict[str, str]], words: tuple[str, ...]) -> float:
    prices = {
        float(r["PricePerUnit"]) for r in rows if all(w in r["PriceDescription"] for w in words) and "ARM" not in r["PriceDescription"] and "Windows" not in r["PriceDescription"]
    }
    prices.discard(0.0)
    if len(prices) != 1:
        raise SystemExit(f"expected one price for {words}, found {sorted(prices)}: AWS has changed its list")
    return prices.pop()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--region", default="eu-central-1")
    region = parser.parse_args().region
    lists = {service: price_list(service, region) for service in {item[1] for item in ITEMS}}
    total = 0.0
    print(f"{'item':28}{'price':>12}{'units':>9}{'USD a month':>13}")
    for item, service, words, units, note in ITEMS:
        each = price(lists[service], words)
        total += each * units
        print(f"{item:28}{each:>12.5f}{units:>9.1f}{each * units:>13.2f}  {note}")
    print(f"{'total':28}{'':>21}{total:>13.2f}")


if __name__ == "__main__":
    main()
