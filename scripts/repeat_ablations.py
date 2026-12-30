#!/usr/bin/env python3
"""Repeat the trace ablations on the deployed stack and report variance across runs.

Each repeat re-uploads the same frozen traces. A record counts only if its
processed_at is later than that repeat's upload time, so stale results are ignored.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import statistics
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3
from run_holdout_eval import scan_all, score


def wait_fresh(table, ids, mode, since: datetime, timeout=420):
    deadline = time.time() + timeout
    found: dict[str, dict[str, Any]] = {}
    while time.time() < deadline:
        found = {}
        for it in scan_all(table):
            cid = str(it.get("call_id"))
            svc = str(it.get("ivr_service", ""))
            if cid not in ids:
                continue
            if datetime.fromisoformat(str(it["processed_at"])) < since:
                continue
            if mode == "hybrid" and not svc.startswith(("rules#", "llm#")):
                found[cid] = it
            elif mode != "hybrid" and svc.startswith(mode + "#"):
                found[cid] = it
        if len(found) >= len(ids):
            break
        time.sleep(3)
    return found


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--out", default="eval/repeat_runs.json")
    args = ap.parse_args()

    outs = json.loads(subprocess.check_output(["terraform", "output", "-json"], cwd="infra"))
    bucket = outs["artifacts_bucket"]["value"]
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(outs["incidents_table"]["value"])
    s3 = boto3.client("s3", region_name="us-east-1")
    lam = boto3.client("lambda", region_name="us-east-1")
    fn = outs["ingest_lambda_name"]["value"]

    sets = {
        "heldout": Path("eval/heldout/traces"),
        "fictional": Path("samples/fictional-operator/traces"),
    }
    results: dict[str, Any] = {"repeats": args.repeats, "sets": {}}
    for set_name, tdir in sets.items():
        labels = json.loads((tdir / "ground_truth_labels.json").read_text())
        ids = set(labels)
        files = [tdir / f"{cid}.json" for cid in sorted(ids)]
        per_mode: dict[str, list[dict[str, Any]]] = {"hybrid": [], "rules": [], "llm": []}
        for rep in range(args.repeats):
            since = datetime.now(UTC)
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                list(pool.map(lambda p: s3.upload_file(str(p), bucket, f"traces/{p.name}"), files))
            recs = wait_fresh(table, ids, "hybrid", since)
            preds = {c: str(r.get("root_cause_category")) for c, r in recs.items()}
            sc = score(labels, preds)
            per_mode["hybrid"].append({"accuracy": sc["accuracy"], "macro_f1": sc["macro_f1"], "records": len(recs)})

            for mode in ("rules", "llm"):
                since = datetime.now(UTC)
                prefix = f"ablation-{mode}/"
                for p in files:
                    s3.upload_file(str(p), bucket, f"{prefix}{p.name}")

                def invoke(p: Path, prefix=prefix):
                    ev = {"Records": [{"s3": {"bucket": {"name": bucket}, "object": {"key": f"{prefix}{p.name}"}}}]}
                    lam.invoke(FunctionName=fn, Payload=json.dumps(ev).encode())

                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    list(pool.map(invoke, files))
                recs = wait_fresh(table, ids, mode, since)
                preds = {c: str(r.get("root_cause_category")) for c, r in recs.items()}
                sc = score(labels, preds)
                per_mode[mode].append({"accuracy": sc["accuracy"], "macro_f1": sc["macro_f1"], "records": len(recs)})
            print(set_name, "repeat", rep + 1, {m: per_mode[m][-1] for m in per_mode}, flush=True)

        summary = {}
        for mode, runs in per_mode.items():
            acc = [r["accuracy"] for r in runs]
            f1 = [r["macro_f1"] for r in runs]
            summary[mode] = {
                "runs": runs,
                "accuracy_mean": round(statistics.mean(acc), 4),
                "accuracy_stdev": round(statistics.stdev(acc), 4) if len(acc) > 1 else 0.0,
                "accuracy_min": min(acc),
                "accuracy_max": max(acc),
                "macro_f1_mean": round(statistics.mean(f1), 4),
                "macro_f1_stdev": round(statistics.stdev(f1), 4) if len(f1) > 1 else 0.0,
            }
        results["sets"][set_name] = summary
    Path(args.out).write_text(json.dumps(results, indent=2))
    print(json.dumps({s: {m: {k: v[k] for k in v if k != "runs"} for m, v in d.items()} for s, d in results["sets"].items()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
