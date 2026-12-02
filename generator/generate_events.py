"""Registry Pulse event generator.

Simulates baby registry activity and writes newline-delimited JSON files,
one file per batch, ready to land in S3.

Real-world mess is added on purpose so the pipeline has something to handle:
  - duplicate events (same event_id sent twice)
  - late-arriving events (event_ts older than the batch)
  - a schema change partway through (v2 adds `channel`, renames `price` -> `unit_price`)

Usage:
  python generate_events.py --registries 500 --days 30 --out ./out
  python generate_events.py --registries 500 --days 30 --schema-change-day 20 --out ./out
"""

import argparse
import json
import random
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

CATEGORIES = {
    "strollers": (150, 900),
    "car_seats": (100, 500),
    "nursery": (40, 800),
    "feeding": (10, 300),
    "diapering": (10, 120),
    "clothing": (8, 60),
    "toys": (10, 80),
}
DUP_RATE = 0.02
LATE_RATE = 0.03
CHANNELS = ["web", "ios", "android"]


def make_products(n=300):
    products = []
    for i in range(n):
        cat = random.choice(list(CATEGORIES))
        lo, hi = CATEGORIES[cat]
        products.append({
            "product_id": f"p_{i:05d}",
            "category": cat,
            "price": round(random.uniform(lo, hi), 2),
        })
    return products


def make_registries(n, start):
    regs = []
    for i in range(n):
        created = start + timedelta(days=random.uniform(0, 10))
        regs.append({
            "registry_id": f"r_{i:06d}",
            "created_at": created,
            # due dates 1 to 7 months out; drives purchase timing
            "due_date": (created + timedelta(days=random.randint(30, 210))).date(),
            "items": [],
        })
    return regs


def seasonality(day):
    # weekend bump: more registry activity on Sat and Sun
    weekend = 1.3 if day.weekday() >= 5 else 1.0
    return weekend


def event(kind, ts, registry_id, product, qty, schema_v2):
    e = {
        "event_id": str(uuid.uuid4()),
        "event_type": kind,
        "event_ts": ts.isoformat(),
        "registry_id": registry_id,
        "product_id": product["product_id"] if product else None,
        "category": product["category"] if product else None,
        "quantity": qty,
        "schema_version": 2 if schema_v2 else 1,
    }
    price = product["price"] if product else None
    if schema_v2:
        e["unit_price"] = price
        e["channel"] = random.choice(CHANNELS)
    else:
        e["price"] = price
    return e


def simulate_day(day, regs, products, schema_v2):
    events = []
    day_start = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
    mult = seasonality(day)
    for r in regs:
        if r["created_at"].date() == day:
            events.append(event("registry_created", r["created_at"], r["registry_id"], None, None, schema_v2))
        if r["created_at"].date() > day:
            continue
        # adds slow down as the due date approaches; purchases speed up
        days_to_due = (r["due_date"] - day).days
        p_add = 0.25 if days_to_due > 60 else 0.08
        p_buy = 0.05 if days_to_due > 60 else 0.18
        if random.random() < p_add * mult:
            prod = random.choice(products)
            r["items"].append(prod)
            ts = day_start + timedelta(seconds=random.randint(0, 86399))
            events.append(event("item_added", ts, r["registry_id"], prod, random.choice([1, 1, 1, 2]), schema_v2))
        if r["items"] and random.random() < p_buy * mult:
            prod = random.choice(r["items"])
            kind = "gift_purchased" if random.random() < 0.7 else "item_purchased"
            ts = day_start + timedelta(seconds=random.randint(0, 86399))
            events.append(event(kind, ts, r["registry_id"], prod, 1, schema_v2))
            if random.random() < 0.06:
                events.append(event("item_returned", ts + timedelta(days=random.randint(1, 5)),
                                    r["registry_id"], prod, 1, schema_v2))
    return events


def add_mess(events, day):
    out = list(events)
    for e in events:
        if random.random() < DUP_RATE:
            out.append(dict(e))  # exact duplicate, same event_id
        if random.random() < LATE_RATE:
            late = dict(e)
            late["event_id"] = str(uuid.uuid4())
            late["event_ts"] = (datetime.fromisoformat(e["event_ts"]) - timedelta(days=random.randint(1, 4))).isoformat()
            out.append(late)
    random.shuffle(out)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--registries", type=int, default=500)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--start", default="2026-11-01")
    ap.add_argument("--schema-change-day", type=int, default=None,
                    help="day index when schema v2 starts (omit for no change)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default="./out")
    args = ap.parse_args()

    random.seed(args.seed)
    start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
    products = make_products()
    regs = make_registries(args.registries, start)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # product catalog, so dbt has a dimension source
    with open(out_dir / "products.json", "w") as f:
        for p in products:
            f.write(json.dumps(p) + "\n")

    total = 0
    for d in range(args.days):
        day = (start + timedelta(days=d)).date()
        schema_v2 = args.schema_change_day is not None and d >= args.schema_change_day
        events = add_mess(simulate_day(day, regs, products, schema_v2), day)
        path = out_dir / f"dt={day.isoformat()}" / "events.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            for e in events:
                f.write(json.dumps(e) + "\n")
        total += len(events)
        print(f"{day}  {len(events):>6} events  schema_v{2 if schema_v2 else 1}")
    print(f"done: {total} events across {args.days} days in {out_dir}")


if __name__ == "__main__":
    main()
