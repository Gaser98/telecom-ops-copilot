#!/usr/bin/env python3
"""Evaluate held-out and fictional-operator sets on the deployed stack, with ablations.

Uploads are placed under traces/ (hybrid, S3 event driven), ablation-rules/ and
ablation-llm/ (invoked on the deployed Lambda directly, since those prefixes have
no S3 notification). Results are read back from DynamoDB.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import statistics
import subprocess
import time
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3

NOVA_IN = 0.06 / 1_000_000
NOVA_OUT = 0.24 / 1_000_000
LAMBDA_REQ = 0.20 / 1_000_000
LAMBDA_GBS = 0.0000166667


def clean(o: Any) -> Any:
    if isinstance(o, Decimal):
        return int(o) if o == int(o) else float(o)
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    return o


def pct(v: list[float], p: float) -> float:
    s = sorted(v)
    if not s:
        return 0.0
    k = (len(s) - 1) * p / 100
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 1)


def score(labels: dict[str, Any], preds: dict[str, str]) -> dict[str, Any]:
    classes = sorted({v["ground_truth_category"] for v in labels.values()} | set(preds.values()))
    conf: dict[str, dict[str, int]] = {c: defaultdict(int) for c in classes}
    correct = 0
    for cid, lab in labels.items():
        p = preds.get(cid, "MISSING")
        conf.setdefault(lab["ground_truth_category"], defaultdict(int))[p] += 1
        correct += p == lab["ground_truth_category"]
    per = {}
    f1s = []
    for c in classes:
        tp = conf.get(c, {}).get(c, 0)
        support = sum(conf.get(c, {}).values())
        fn = support - tp
        fp = sum(conf[o].get(c, 0) for o in conf if o != c)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        per[c] = {"precision": round(pr, 4), "recall": round(rc, 4), "f1": round(f1, 4), "support": support}
        if support:
            f1s.append(f1)
    n = len(labels)
    return {
        "n": n,
        "accuracy": round(correct / n, 4) if n else 0.0,
        "macro_f1": round(statistics.mean(f1s), 4) if f1s else 0.0,
        "per_class": per,
        "confusion_matrix": {c: dict(conf[c]) for c in conf},
    }


def by_difficulty(labels, preds):
    groups = defaultdict(lambda: [0, 0])
    for cid, lab in labels.items():
        g = lab.get("difficulty") or lab.get("scenario")
        groups[g][1] += 1
        groups[g][0] += preds.get(cid) == lab["ground_truth_category"]
    return {k: {"correct": v[0], "total": v[1], "accuracy": round(v[0] / v[1], 4)} for k, v in sorted(groups.items())}


def scan_all(table) -> list[dict[str, Any]]:
    items = []
    kw: dict[str, Any] = {}
    while True:
        r = table.scan(**kw)
        items.extend(r.get("Items", []))
        if "LastEvaluatedKey" not in r:
            break
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]
    return [clean(i) for i in items]


def wait_records(table, ids: set[str], mode: str, timeout=420) -> dict[str, dict[str, Any]]:
    deadline = time.time() + timeout
    found: dict[str, dict[str, Any]] = {}
    while time.time() < deadline:
        found = {}
        for it in scan_all(table):
            cid = str(it.get("call_id"))
            svc = str(it.get("ivr_service", ""))
            if cid not in ids:
                continue
            if mode == "hybrid" and not svc.startswith(("rules#", "llm#")):
                found[cid] = it
            elif mode != "hybrid" and svc.startswith(mode + "#"):
                found[cid] = it
        if len(found) >= len(ids):
            break
        time.sleep(3)
    return found


def summarize_mode(labels, recs, uploads, mode):
    preds = {cid: str(r.get("root_cause_category")) for cid, r in recs.items()}
    res = score(labels, preds)
    res["by_group"] = by_difficulty(labels, preds)
    lat = []
    for cid, r in recs.items():
        if cid in uploads:
            lat.append(max(0.0, (datetime.fromisoformat(str(r["processed_at"])) - uploads[cid]).total_seconds() * 1000))
    res["e2e_latency_ms"] = {"p50": pct(lat, 50), "p95": pct(lat, 95)} if lat else None
    tin = sum(int(r.get("input_tokens", 0)) for r in recs.values())
    tout = sum(int(r.get("output_tokens", 0)) for r in recs.values())
    proc = [float(r.get("processing_ms", 0)) for r in recs.values()]
    avg_s = statistics.mean(proc) / 1000 if proc else 0
    n = max(1, len(recs))
    mem_gb = 0.5
    cost = tin * NOVA_IN + tout * NOVA_OUT + n * (LAMBDA_REQ + avg_s * mem_gb * LAMBDA_GBS)
    res["tokens"] = {"input": tin, "output": tout}
    res["llm_invoked"] = sum(1 for r in recs.values() if r.get("llm_invoked"))
    res["llm_invalid_output"] = sum(1 for r in recs.values() if r.get("llm_fallback_used"))
    res["cost_per_1000_calls_usd"] = round(cost / n * 1000, 4)
    res["records"] = len(recs)
    if mode == "hybrid":
        failed = [cid for cid, lab in labels.items() if lab["ground_truth_category"] != "HEALTHY"]
        mapped = sum(1 for cid in failed if recs.get(cid, {}).get("flow_node_id"))
        exact = sum(1 for cid in failed if recs.get(cid, {}).get("flow_node_id") == labels[cid].get("expected_flow_node_id"))
        res["flow_node_mapping"] = {
            "failed_calls": len(failed),
            "mapped_to_any_node": mapped,
            "mapped_to_expected_node": exact,
            "expected_node_rate": round(exact / len(failed), 4) if failed else 0.0,
        }
        res["predictions"] = {cid: {"truth": labels[cid]["ground_truth_category"], "pred": preds.get(cid), "scenario": labels[cid].get("scenario")} for cid in sorted(labels)}
    else:
        res["predictions"] = {cid: {"truth": labels[cid]["ground_truth_category"], "pred": preds.get(cid), "scenario": labels[cid].get("scenario")} for cid in sorted(labels)}
    return res


def prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": round(p, 4), "recall": round(r, 4), "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0}


def eval_flows(s3, bucket, apps_dir: Path, gt_path: Path):
    gt = json.loads(gt_path.read_text())
    apps = gt.get("apps", gt)
    for app_id in apps:
        d = apps_dir / app_id
        for f in sorted(d.iterdir()):
            if f.suffix in (".ccxml", ".vxml", ".xml"):
                s3.upload_file(str(f), bucket, f"ivr-apps/{app_id}/{f.name}")
        (d / "trigger.json").write_text(json.dumps({"app_id": app_id}))
        s3.upload_file(str(d / "trigger.json"), bucket, f"ivr-apps/{app_id}/trigger.json")
    flows = {}
    deadline = time.time() + 180
    while time.time() < deadline and len(flows) < len(apps):
        for app_id in apps:
            if app_id in flows:
                continue
            try:
                flows[app_id] = json.loads(s3.get_object(Bucket=bucket, Key=f"flows/{app_id}/flow.json")["Body"].read())
            except Exception:
                pass
        if len(flows) < len(apps):
            time.sleep(3)
    tot = {k: [0, 0, 0] for k in ("nodes", "edges", "issues")}
    per_app = {}
    for app_id, exp in apps.items():
        fj = flows.get(app_id)
        if not fj:
            per_app[app_id] = {"error": "no flow output"}
            continue
        pairs = {
            "nodes": (set(exp["nodes"]), {n["node_id"] for n in fj["nodes"]}),
            "edges": ({tuple(e) for e in exp["edges"]}, {(e["source"], e["target"], e["edge_type"]) for e in fj["edges"]}),
            "issues": ({tuple(i) for i in exp["issues"]}, {(i["issue_type"], i["node_id"]) for i in fj["issues"]}),
        }
        per_app[app_id] = {}
        for k, (e, a) in pairs.items():
            tp, fp, fn = len(e & a), len(a - e), len(e - a)
            tot[k][0] += tp
            tot[k][1] += fp
            tot[k][2] += fn
            per_app[app_id][k] = {**prf(tp, fp, fn), "missing": sorted(map(list, e - a)), "extra": sorted(map(list, a - e))}
    return {"apps": len(apps), **{k: prf(*v) for k, v in tot.items()}, "per_app": per_app, "_flows": flows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", required=True, choices=["heldout", "fictional"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--root", default=None, help="Override dataset root (e.g. eval/heldout-seed2)")
    ap.add_argument("--docs-dir", default=None, help="Override where flow docs are written")
    args = ap.parse_args()
    root = Path(args.root) if args.root else (Path("eval/heldout") if args.set == "heldout" else Path("samples/fictional-operator"))
    traces_dir = root / "traces"
    apps_dir = root / "ivr-apps" if args.set == "heldout" else root
    gt_flows = apps_dir / "ground_truth_flows.json"

    outs = json.loads(subprocess.check_output(["terraform", "output", "-json"], cwd="infra"))
    bucket = outs["artifacts_bucket"]["value"]
    table = boto3.resource("dynamodb", region_name="us-east-1").Table(outs["incidents_table"]["value"])
    s3 = boto3.client("s3", region_name="us-east-1")
    lam = boto3.client("lambda", region_name="us-east-1")
    fn = outs["ingest_lambda_name"]["value"]

    flow_res = eval_flows(s3, bucket, apps_dir, gt_flows)
    flows = flow_res.pop("_flows")

    labels = json.loads((traces_dir / "ground_truth_labels.json").read_text())
    ids = set(labels)
    files = [traces_dir / f"{cid}.json" for cid in sorted(ids)]

    # hybrid through S3 event
    uploads: dict[str, datetime] = {}

    def up(p: Path):
        uploads[p.stem] = datetime.now(UTC)
        s3.upload_file(str(p), bucket, f"traces/{p.name}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(up, files))
    hybrid = wait_records(table, ids, "hybrid")

    modes = {"hybrid": summarize_mode(labels, hybrid, uploads, "hybrid")}
    for mode in ("rules", "llm"):
        prefix = f"ablation-{mode}/"
        for p in files:
            s3.upload_file(str(p), bucket, f"{prefix}{p.name}")

        def invoke(p: Path, prefix=prefix):
            ev = {"Records": [{"s3": {"bucket": {"name": bucket}, "object": {"key": f"{prefix}{p.name}"}}}]}
            lam.invoke(FunctionName=fn, Payload=json.dumps(ev).encode())

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(invoke, files))
        recs = wait_records(table, ids, mode)
        modes[mode] = summarize_mode(labels, recs, {}, mode)

    result = {
        "set": args.set,
        "evaluated_at_utc": datetime.now(UTC).isoformat(),
        "traces": len(labels),
        "flow_evaluation": flow_res,
        "ablations": modes,
    }
    Path(args.out).write_text(json.dumps(result, indent=2))
    outdir = Path(args.docs_dir) if args.docs_dir else Path("docs") / ("heldout-flows" if args.set == "heldout" else "fictional-flows")
    outdir.mkdir(parents=True, exist_ok=True)
    for app_id, fj in flows.items():
        (outdir / f"{app_id}-flow.json").write_text(json.dumps(fj, indent=2))
    brief = {m: {k: modes[m][k] for k in ("accuracy", "macro_f1", "cost_per_1000_calls_usd", "records")} for m in modes}
    print(json.dumps({"flows": {k: flow_res[k] for k in ("nodes", "edges", "issues")}, "ablations": brief}, indent=2))


if __name__ == "__main__":
    main()
