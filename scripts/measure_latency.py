#!/usr/bin/env python3
"""Measure end-to-end latency (S3 upload -> DynamoDB result) for a burst of trace uploads."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    if not s:
        return 0.0
    k = (len(s) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--traces-dir", default="data/traces")
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int, default=240)
    args = ap.parse_args()

    out = json.loads(subprocess.check_output(["terraform", "output", "-json"], cwd="infra"))
    bucket = out["artifacts_bucket"]["value"]
    table_name = out["incidents_table"]["value"]
    s3 = boto3.client("s3", region_name="us-east-1")
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(table_name)

    files = sorted(p for p in Path(args.traces_dir).glob("*.json") if p.name != "ground_truth_labels.json")[: args.limit]
    ids = {p.stem for p in files}
    uploads: dict[str, datetime] = {}

    def up(p: Path) -> None:
        uploads[p.stem] = datetime.now(UTC)
        s3.upload_file(str(p), bucket, f"traces/{p.name}")

    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(up, files))
    upload_span = time.time() - t0

    found: dict[str, dict[str, Any]] = {}
    deadline = time.time() + 400
    while time.time() < deadline and len(found) < len(ids):
        kwargs: dict[str, Any] = {}
        while True:
            resp = table.scan(**kwargs)
            for it in resp.get("Items", []):
                cid = str(it.get("call_id"))
                fresh = cid in ids and datetime.fromisoformat(str(it.get("processed_at"))) >= uploads.get(cid, datetime.now(UTC))
                if fresh and not str(it.get("ivr_service", "")).startswith(("rules#", "llm#")):
                    found[cid] = it
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        if len(found) < len(ids):
            time.sleep(2)

    lat = []
    proc = []
    for cid, it in found.items():
        done = datetime.fromisoformat(str(it["processed_at"]))
        lat.append(max(0.0, (done - uploads[cid]).total_seconds() * 1000))
        proc.append(float(it.get("processing_ms", 0)))
    res = {
        "label": args.label,
        "files": len(files),
        "processed": len(found),
        "upload_span_s": round(upload_span, 2),
        "e2e_ms": {"p50": pct(lat, 50), "p95": pct(lat, 95), "p99": pct(lat, 99), "max": round(max(lat), 1) if lat else 0},
        "lambda_processing_ms": {"p50": pct(proc, 50), "p95": pct(proc, 95)},
        "measured_at_utc": datetime.now(UTC).isoformat(),
    }
    Path(args.out).write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
