"""Registry Pulse event generator.

Simulates baby registry activity and writes newline-delimited JSON files,
one file per batch, ready to land in S3.

Real-world mess is added on purpose so the pipeline has something to handle:
  - duplicate events (same event_id sent twice, in the same file)
  - late-arriving events: the event itself (same event_id, same event_ts) is held back and
    delivered in a file 1-4 days later, so its event_ts is older than that file's dt
  - a schema change partway through (v2 adds `channel`, renames `price` -> `unit_price`)

Registries are created throughout the first 30 days (fixed, so continuing a run does not move
them). registry_created carries the due_date in every schema version. About 15% of registries
later move it once, with a due_date_changed event (due_date = new, previous_due_date = old).
event_ids come from their own seeded generator, so the same seed gives byte-identical files.

Returns happen 1-5 days after the purchase and are emitted on the day they happen, so no
event is ever dated after the file that carries it.

Usage:
  python generate_events.py --registries 500 --days 30 --out ./out
  python generate_events.py --registries 500 --days 30 --schema-change-day 20 --out ./out

Continuing an earlier run (new days only):
  python generate_events.py --days 33 --schema-change-day 20 --emit-from 2026-12-02 --out ./out_next
The same seed replays the same simulation, so the new days follow on from the earlier run.
Only files for days >= emit-from are written, and events dated before emit-from are dropped:
the earlier run already delivered them, because it puts every held-back event into its last
file. emit-from must be the day after the earlier run's last day. Replayed events would keep
their seeded event_id (dbt would dedupe them), but dropping them keeps RAW free of redundant copies.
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
CREATION_WINDOW_DAYS = 30   # registries are created over this many days from --start
DUE_CHANGE_RATE = 0.15      # share of registries that move their due date once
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
        created = start + timedelta(days=random.uniform(0, CREATION_WINDOW_DAYS))
        # due dates 1 to 7 months out; drives purchase timing
        due = (created + timedelta(days=random.randint(30, 210))).date()
        due_change = None
        if random.random() < DUE_CHANGE_RATE:
            change_day = created.date() + timedelta(days=random.randint(3, 45))
            shift = random.choice([d for d in range(-21, 22) if d != 0])
            # the new date stays at least a week after the day it is changed
            new_due = max(due + timedelta(days=shift), change_day + timedelta(days=7))
            if change_day < due and new_due != due:
                due_change = (change_day, new_due)
        regs.append({
            "registry_id": f"r_{i:06d}",
            "created_at": created,
            "due_date": due,
            "due_change": due_change,   # (day it changes, new due date) or None
            "items": [],
        })
    return regs


def seasonality(day):
    # weekend bump: more registry activity on Sat and Sun
    weekend = 1.3 if day.weekday() >= 5 else 1.0
    return weekend


# Separate from the simulation's `random`, so changing how ids are made never changes the data.
_id_rng = random.Random(0)


def new_event_id():
    return str(uuid.UUID(int=_id_rng.getrandbits(128), version=4))


def event(kind, ts, registry_id, product, qty, schema_v2, **extra):
    e = {
        "event_id": new_event_id(),
        "event_type": kind,
        "event_ts": ts.isoformat(),
        "registry_id": registry_id,
        "product_id": product["product_id"] if product else None,
        "category": product["category"] if product else None,
        "quantity": qty,
        "schema_version": 2 if schema_v2 else 1,
        **extra,
    }
    price = product["price"] if product else None
    if schema_v2:
        e["unit_price"] = price
        e["channel"] = random.choice(CHANNELS)
    else:
        e["price"] = price
    return e


def simulate_day(day, regs, products, schema_v2, returns_due):
    """Events that happen on `day`. returns_due maps a date to the returns scheduled for it;
    returns for today are emitted here, new ones are added for later days."""
    events = []
    # Returns scheduled by earlier purchases. They get today's schema version: the event
    # is produced today, by whatever client version is live today.
    for registry_id, prod, ts in returns_due.pop(day, []):
        events.append(event("item_returned", ts, registry_id, prod, 1, schema_v2))
    day_start = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
    mult = seasonality(day)
    for r in regs:
        if r["created_at"].date() == day:
            events.append(event("registry_created", r["created_at"], r["registry_id"], None, None, schema_v2,
                                due_date=r["due_date"].isoformat()))
        if r["created_at"].date() > day:
            continue
        if r["due_change"] and r["due_change"][0] == day:
            new_due = r["due_change"][1]
            ts = day_start + timedelta(seconds=random.randint(0, 86399))
            events.append(event("due_date_changed", ts, r["registry_id"], None, None, schema_v2,
                                due_date=new_due.isoformat(),
                                previous_due_date=r["due_date"].isoformat()))
            r["due_date"] = new_due   # purchase timing follows the new date from today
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
                delay = random.randint(1, 5)
                returns_due.setdefault(day + timedelta(days=delay), []).append(
                    (r["registry_id"], prod, ts + timedelta(days=delay)))
    return events


def add_mess(events, d, last_d, deliveries):
    """Route today's (day index d) events into delivery batches.

    deliveries maps a day index to the events that arrive in that day's file. Most events
    arrive today; LATE_RATE of them are held back 1-4 days (moved, not copied), capped at
    the last day so nothing silently disappears. A duplicate travels with its original.
    """
    for e in events:
        copies = [e, dict(e)] if random.random() < DUP_RATE else [e]  # dup: same event_id
        arrive = d
        if random.random() < LATE_RATE:
            arrive = min(d + random.randint(1, 4), last_d)
        deliveries.setdefault(arrive, []).extend(copies)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--registries", type=int, default=500)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--start", default="2026-11-01")
    ap.add_argument("--schema-change-day", type=int, default=None,
                    help="day index when schema v2 starts (omit for no change)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default="./out")
    ap.add_argument("--emit-from", default=None,
                    help="YYYY-MM-DD: continue an earlier run that ended the day before; "
                         "write only files from this day on, without events dated earlier")
    args = ap.parse_args()
    emit_from = datetime.fromisoformat(args.emit_from).date() if args.emit_from else None

    random.seed(args.seed)
    _id_rng.seed(args.seed)
    start = datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc)
    products = make_products()
    regs = make_registries(args.registries, start)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # product catalog, so dbt has a dimension source (already delivered when continuing)
    if emit_from is None:
        with open(out_dir / "products.json", "w") as f:
            for p in products:
                f.write(json.dumps(p) + "\n")

    total = 0
    returns_due = {}   # date -> returns that will happen that day
    deliveries = {}    # day index -> events that arrive in that day's file
    for d in range(args.days):
        day = (start + timedelta(days=d)).date()
        schema_v2 = args.schema_change_day is not None and d >= args.schema_change_day
        # Late events keep the schema of the day they happened, so a v2 file can carry v1 events.
        add_mess(simulate_day(day, regs, products, schema_v2, returns_due), d, args.days - 1, deliveries)
        events = deliveries.pop(d, [])
        random.shuffle(events)
        if emit_from is not None:
            if day < emit_from:
                continue
            events = [e for e in events
                      if datetime.fromisoformat(e["event_ts"]).date() >= emit_from]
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
