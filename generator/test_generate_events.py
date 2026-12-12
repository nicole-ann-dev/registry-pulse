"""Tests for the event generator: reproducibility, due dates, continuing a run.

Run: .venv/bin/python -m pytest generator -q
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("generate_events.py")
ARGS = ["--registries", "200", "--schema-change-day", "20"]


def run(out, *extra):
    subprocess.run([sys.executable, str(SCRIPT), *ARGS, "--out", str(out), *extra],
                   check=True, capture_output=True)
    return out


def read_events(out):
    """{dt: [event, ...]} for every day folder under out."""
    return {d.name[3:]: [json.loads(line) for line in (d / "events.jsonl").open()]
            for d in sorted(out.glob("dt=*"))}


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    return run(tmp_path_factory.mktemp("base"), "--days", "30")


def test_same_seed_gives_identical_files(base, tmp_path):
    again = run(tmp_path, "--days", "30")
    files = sorted(p.relative_to(base) for p in base.rglob("*") if p.is_file())
    assert files == sorted(p.relative_to(again) for p in again.rglob("*") if p.is_file())
    for f in files:
        assert (base / f).read_bytes() == (again / f).read_bytes(), f


def test_registries_are_created_across_the_window(base):
    created = [e for evs in read_events(base).values() for e in evs
               if e["event_type"] == "registry_created"]
    days = {e["event_ts"][:10] for e in created}
    assert len({e["registry_id"] for e in created}) == 200
    assert min(days) <= "2026-11-03" and max(days) >= "2026-11-27"


def test_due_dates(base):
    events = [e for evs in read_events(base).values() for e in evs]
    created = {e["registry_id"]: e for e in events if e["event_type"] == "registry_created"}
    changes = {}
    for e in events:
        if e["event_type"] == "due_date_changed":
            changes.setdefault(e["registry_id"], set()).add(e["event_id"])

    # every registry_created carries a due date, in both schema versions
    assert all(e.get("due_date") for e in created.values())
    assert {e["schema_version"] for e in created.values()} == {1, 2}

    assert changes, "expected some due_date_changed events"
    for e in events:
        if e["event_type"] != "due_date_changed":
            continue
        assert len(changes[e["registry_id"]]) == 1           # moved at most once (dups share an id)
        assert e["previous_due_date"] == created[e["registry_id"]]["due_date"]
        assert e["due_date"] != e["previous_due_date"]
        assert e["event_ts"] > created[e["registry_id"]]["event_ts"]


def test_continuation_follows_the_earlier_run(base, tmp_path):
    """--emit-from writes only the new days, none of them dated before emit-from, and the
    simulation is the same one: new days only reference registries base already created."""
    nxt = read_events(run(tmp_path, "--days", "33", "--emit-from", "2026-12-01"))
    assert sorted(nxt) == ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert not (tmp_path / "products.json").exists()
    assert all(e["event_ts"][:10] >= "2026-12-01" for evs in nxt.values() for e in evs)

    created = {e["registry_id"] for evs in read_events(base).values() for e in evs
               if e["event_type"] == "registry_created"}
    assert {e["registry_id"] for evs in nxt.values() for e in evs} <= created
