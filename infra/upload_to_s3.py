"""Upload generated Registry Pulse data to the raw S3 bucket.

Layout in S3:
  events/dt=YYYY-MM-DD/events.jsonl   one file per day (Hive-style partition)
  products/products.json              product catalog

Re-runs are safe: each local file maps to one fixed S3 key, so uploading
again overwrites the object instead of adding a duplicate.

Usage:
  python infra/upload_to_s3.py --bucket registry-pulse-raw-nicole --src ./out
"""

import argparse
from pathlib import Path

import boto3

REGION = "us-east-2"


def plan_uploads(src: Path):
    """Return (local_path, s3_key) pairs for everything under src."""
    uploads = []
    for day_dir in sorted(src.glob("dt=*")):
        events = day_dir / "events.jsonl"
        if events.is_file():
            uploads.append((events, f"events/{day_dir.name}/events.jsonl"))

    products = src / "products.json"
    if products.is_file():
        uploads.append((products, "products/products.json"))
    return uploads


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--src", default="./out", type=Path)
    args = parser.parse_args()

    uploads = plan_uploads(args.src)
    if not uploads:
        raise SystemExit(f"Nothing to upload under {args.src}")

    s3 = boto3.client("s3", region_name=REGION)
    for local_path, key in uploads:
        s3.upload_file(str(local_path), args.bucket, key)
        print(f"uploaded {local_path} -> s3://{args.bucket}/{key}")
    print(f"done: {len(uploads)} files")


if __name__ == "__main__":
    main()
