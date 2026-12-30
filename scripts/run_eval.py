#!/usr/bin/env python3
"""End-to-end AWS evaluation harness for Telecom Ops Copilot.

Uploads synthetic IVR XML apps and 240 labeled call traces to the deployed S3 bucket,
waits for S3 -> Lambda -> Bedrock -> DynamoDB/S3 processing, scores accuracy/P/R/F1,
latency, token cost, flow-node mapping, and queries the live API Gateway endpoint.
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
import requests

# Published AWS on-demand pricing (us-east-1) as of 2026:
# Amazon Nova Lite: $0.06 / 1M input tokens, $0.24 / 1M output tokens
NOVA_LITE_INPUT_PER_1M = 0.06
NOVA_LITE_OUTPUT_PER_1M = 0.24
# AWS Lambda (x86_64): $0.20 / 1M requests + $0.0000166667 / GB-second
LAMBDA_REQ_PRICE = 0.20 / 1_000_000
LAMBDA_GB_SEC_PRICE = 0.0000166667
# DynamoDB on-demand: $0.625 / 1M WRU, $0.125 / 1M RRU (approx)
DDB_WRITE_PRICE = 0.625 / 1_000_000
# S3 PUT: $0.005 / 1,000 requests
S3_PUT_PRICE = 0.005 / 1_000


def _clean_decimals(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return int(obj) if obj == int(obj) else float(obj)
    if isinstance(obj, dict):
        return {k: _clean_decimals(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean_decimals(v) for v in obj]
    return obj


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    if f == c:
        return round(s[f], 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 1)


def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
    }


def get_tf_outputs(infra_dir: Path) -> dict[str, str]:
    raw = subprocess.check_output(["terraform", "output", "-json"], cwd=infra_dir, text=True)
    parsed = json.loads(raw)
    return {k: v["value"] for k, v in parsed.items()}


def evaluate_flows(
    s3: Any,
    ddb: Any,
    bucket: str,
    flows_table: str,
    apps_dir: Path,
    docs_dir: Path,
) -> dict[str, Any]:
    gt = json.loads((apps_dir / "ground_truth_flows.json").read_text(encoding="utf-8"))
    app_ids = sorted(gt.keys())
    upload_times: dict[str, datetime] = {}

    for app_id in app_ids:
        app_path = apps_dir / app_id
        for xml_file in sorted(app_path.glob("*.ccxml")) + sorted(app_path.glob("*.vxml")):
            s3.upload_file(str(xml_file), bucket, f"ivr-apps/{app_id}/{xml_file.name}")
        upload_times[app_id] = datetime.now(UTC)
        s3.upload_file(str(app_path / "trigger.json"), bucket, f"ivr-apps/{app_id}/trigger.json")

    table = ddb.Table(flows_table)
    deadline = time.time() + 120
    found_apps: dict[str, dict[str, Any]] = {}
    while time.time() < deadline and len(found_apps) < len(app_ids):
        for app_id in app_ids:
            if app_id in found_apps:
                continue
            resp = table.get_item(Key={"app_id": app_id})
            if "Item" in resp:
                found_apps[app_id] = _clean_decimals(resp["Item"])
        if len(found_apps) < len(app_ids):
            time.sleep(2)

    node_tp = node_fp = node_fn = 0
    edge_tp = edge_fp = edge_fn = 0
    issue_tp = issue_fp = issue_fn = 0
    issue_by_type: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    total_in_tokens = 0
    total_out_tokens = 0
    e2e_latencies_ms: list[float] = []
    per_app_results: dict[str, Any] = {}

    for app_id in app_ids:
        flow_json = json.loads(
            s3.get_object(Bucket=bucket, Key=f"flows/{app_id}/flow.json")["Body"].read().decode("utf-8")
        )
        gen_dt = datetime.fromisoformat(flow_json["generated_at"])
        e2e_ms = max(0.0, (gen_dt - upload_times[app_id]).total_seconds() * 1000)
        e2e_latencies_ms.append(e2e_ms)
        total_in_tokens += int(flow_json.get("input_tokens", 0))
        total_out_tokens += int(flow_json.get("output_tokens", 0))

        exp = gt[app_id]
        exp_nodes = set(exp["nodes"])
        act_nodes = {n["node_id"] for n in flow_json["nodes"]}
        node_tp += len(exp_nodes & act_nodes)
        node_fp += len(act_nodes - exp_nodes)
        node_fn += len(exp_nodes - act_nodes)

        exp_edges = {tuple(e) for e in exp["edges"]}
        act_edges = {(e["source"], e["target"], e["edge_type"]) for e in flow_json["edges"]}
        edge_tp += len(exp_edges & act_edges)
        edge_fp += len(act_edges - exp_edges)
        edge_fn += len(exp_edges - act_edges)

        exp_issues = {tuple(i) for i in exp["issues"]}
        act_issues = {(i["issue_type"], i["node_id"]) for i in flow_json["issues"]}
        issue_tp += len(exp_issues & act_issues)
        issue_fp += len(act_issues - exp_issues)
        issue_fn += len(exp_issues - act_issues)

        for itype, nid in exp_issues | act_issues:
            in_exp = (itype, nid) in exp_issues
            in_act = (itype, nid) in act_issues
            if in_exp and in_act:
                issue_by_type[itype][0] += 1
            elif in_act and not in_exp:
                issue_by_type[itype][1] += 1
            elif in_exp and not in_act:
                issue_by_type[itype][2] += 1

        described_count = sum(1 for n in flow_json["nodes"] if n.get("description"))
        per_app_results[app_id] = {
            "documents": len(flow_json["documents"]),
            "nodes": len(act_nodes),
            "edges": len(act_edges),
            "issues_detected": len(act_issues),
            "nodes_with_llm_descriptions": described_count,
            "e2e_latency_ms": round(e2e_ms, 1),
            "input_tokens": flow_json.get("input_tokens", 0),
            "output_tokens": flow_json.get("output_tokens", 0),
        }

        if app_id == "billing-ivr":
            sample_dir = docs_dir / "sample-flow"
            sample_dir.mkdir(parents=True, exist_ok=True)
            (sample_dir / "billing-ivr-flow.json").write_text(json.dumps(flow_json, indent=2), encoding="utf-8")
            mmd = s3.get_object(Bucket=bucket, Key=f"flows/{app_id}/flow.mmd")["Body"].read().decode("utf-8")
            md = s3.get_object(Bucket=bucket, Key=f"flows/{app_id}/flow.md")["Body"].read().decode("utf-8")
            (sample_dir / "billing-ivr-flow.mmd").write_text(mmd, encoding="utf-8")
            (sample_dir / "billing-ivr-flow.md").write_text(md, encoding="utf-8")

    return {
        "apps_evaluated": len(app_ids),
        "node_extraction": _prf(node_tp, node_fp, node_fn),
        "edge_extraction": _prf(edge_tp, edge_fp, edge_fn),
        "issue_detection_overall": _prf(issue_tp, issue_fp, issue_fn),
        "issue_detection_by_type": {k: _prf(*v) for k, v in sorted(issue_by_type.items())},
        "latency_ms": {
            "p50": _percentile(e2e_latencies_ms, 50),
            "p95": _percentile(e2e_latencies_ms, 95),
        },
        "tokens": {"input": total_in_tokens, "output": total_out_tokens},
        "per_app": per_app_results,
    }


def evaluate_traces(
    s3: Any,
    ddb: Any,
    bucket: str,
    incidents_table: str,
    traces_dir: Path,
    docs_dir: Path,
    concurrency: int = 12,
) -> dict[str, Any]:
    labels = json.loads((traces_dir / "ground_truth_labels.json").read_text(encoding="utf-8"))
    call_ids = sorted(labels.keys())
    upload_times: dict[str, datetime] = {}

    def _upload_one(cid: str) -> None:
        fpath = traces_dir / f"{cid}.json"
        upload_times[cid] = datetime.now(UTC)
        s3.upload_file(str(fpath), bucket, f"traces/{cid}.json")

    print(f"Uploading {len(call_ids)} synthetic call traces to s3://{bucket}/traces/ ...")
    t_upload_start = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = [pool.submit(_upload_one, cid) for cid in call_ids]
        for fut in concurrent.futures.as_completed(futures):
            fut.result()
    print(f"Uploaded {len(call_ids)} traces in {time.time() - t_upload_start:.1f}s. Waiting for Lambda/Bedrock...")

    table = ddb.Table(incidents_table)
    deadline = time.time() + 240
    records_by_id: dict[str, dict[str, Any]] = {}
    while time.time() < deadline:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {}
        while True:
            resp = table.scan(**kwargs)
            items.extend(resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        records_by_id = {str(i["call_id"]): _clean_decimals(i) for i in items if i.get("call_id") in labels}
        print(f"  Processed: {len(records_by_id)} / {len(call_ids)}")
        if len(records_by_id) >= len(call_ids):
            break
        time.sleep(3)

    # Compute classification metrics
    classes = sorted({v["ground_truth_category"] for v in labels.values()})
    confusion: dict[str, dict[str, int]] = {c: defaultdict(int) for c in classes}
    correct = 0
    total = len(records_by_id)
    e2e_all: list[float] = []
    e2e_llm: list[float] = []
    e2e_fast: list[float] = []
    lambda_ms_all: list[float] = []
    bedrock_ms_all: list[float] = []
    total_in_tokens = 0
    total_out_tokens = 0
    llm_invoked_count = 0
    llm_fallback_count = 0
    agreed_with_rules = 0
    failed_total = 0
    failed_mapped_to_flow = 0

    for cid, rec in records_by_id.items():
        gt_cat = labels[cid]["ground_truth_category"]
        pred_cat = rec["root_cause_category"]
        confusion[gt_cat][pred_cat] += 1
        if gt_cat == pred_cat:
            correct += 1

        proc_dt = datetime.fromisoformat(rec["processed_at"])
        e2e_ms = max(0.0, (proc_dt - upload_times[cid]).total_seconds() * 1000)
        e2e_all.append(e2e_ms)
        lambda_ms_all.append(float(rec.get("processing_ms", 0)))

        if rec.get("llm_invoked"):
            llm_invoked_count += 1
            e2e_llm.append(e2e_ms)
            bedrock_ms_all.append(float(rec.get("bedrock_latency_ms", 0)))
        else:
            e2e_fast.append(e2e_ms)

        if rec.get("llm_fallback_used"):
            llm_fallback_count += 1
        if rec.get("llm_agreed_with_rules"):
            agreed_with_rules += 1

        total_in_tokens += int(rec.get("input_tokens", 0))
        total_out_tokens += int(rec.get("output_tokens", 0))

        if gt_cat != "HEALTHY":
            failed_total += 1
            if rec.get("flow_node_id"):
                failed_mapped_to_flow += 1

    per_class: dict[str, Any] = {}
    f1s: list[float] = []
    for c in classes:
        tp = confusion[c][c]
        fn = sum(confusion[c].values()) - tp
        fp = sum(confusion[other][c] for other in classes if other != c)
        m = _prf(tp, fp, fn)
        m["support"] = sum(confusion[c].values())
        per_class[c] = m
        f1s.append(m["f1"])

    # Cost calculation
    bedrock_cost = (total_in_tokens / 1_000_000) * NOVA_LITE_INPUT_PER_1M + (
        total_out_tokens / 1_000_000
    ) * NOVA_LITE_OUTPUT_PER_1M
    avg_lambda_s = (statistics.mean(lambda_ms_all) / 1000.0) if lambda_ms_all else 0.5
    lambda_cost = total * (LAMBDA_REQ_PRICE + avg_lambda_s * 0.25 * LAMBDA_GB_SEC_PRICE)
    ddb_cost = total * DDB_WRITE_PRICE
    s3_cost = (total * 2) * S3_PUT_PRICE  # 1 trace upload + 1 processed JSON write
    run_total_cost = bedrock_cost + lambda_cost + ddb_cost + s3_cost
    cost_per_1000 = (run_total_cost / total) * 1000 if total else 0.0

    # Save sample raw trace and sample processed incident to docs/
    sample_fail_id = next(
        (cid for cid, r in sorted(records_by_id.items()) if r["root_cause_category"] == "VXML_BACKEND_FETCH_ERROR"),
        call_ids[0],
    )
    (docs_dir / "sample-raw-trace.json").write_text(
        (traces_dir / f"{sample_fail_id}.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    sample_incident = dict(records_by_id[sample_fail_id])
    (docs_dir / "sample-incident.json").write_text(json.dumps(sample_incident, indent=2), encoding="utf-8")

    return {
        "total_calls_uploaded": len(call_ids),
        "total_calls_processed": total,
        "overall_accuracy": round(correct / total, 4) if total else 0.0,
        "macro_f1": round(statistics.mean(f1s), 4) if f1s else 0.0,
        "per_class_metrics": per_class,
        "confusion_matrix": {c: dict(confusion[c]) for c in classes},
        "hybrid_pipeline_stats": {
            "llm_invoked_calls": llm_invoked_count,
            "deterministic_fast_path_calls": total - llm_invoked_count,
            "llm_fallback_count": llm_fallback_count,
            "llm_rules_agreement_rate": round(agreed_with_rules / total, 4) if total else 0.0,
            "failed_calls_mapped_to_flow_node": failed_mapped_to_flow,
            "failed_calls_total": failed_total,
            "flow_node_mapping_rate": round(failed_mapped_to_flow / failed_total, 4) if failed_total else 0.0,
        },
        "latency_ms": {
            "e2e_all_p50": _percentile(e2e_all, 50),
            "e2e_all_p95": _percentile(e2e_all, 95),
            "e2e_all_p99": _percentile(e2e_all, 99),
            "e2e_llm_path_p50": _percentile(e2e_llm, 50),
            "e2e_llm_path_p95": _percentile(e2e_llm, 95),
            "e2e_fast_path_p50": _percentile(e2e_fast, 50),
            "e2e_fast_path_p95": _percentile(e2e_fast, 95),
            "lambda_processing_p50": _percentile(lambda_ms_all, 50),
            "lambda_processing_p95": _percentile(lambda_ms_all, 95),
            "bedrock_converse_p50": _percentile(bedrock_ms_all, 50),
            "bedrock_converse_p95": _percentile(bedrock_ms_all, 95),
        },
        "tokens_and_cost_usd": {
            "input_tokens": total_in_tokens,
            "output_tokens": total_out_tokens,
            "avg_input_tokens_per_llm_call": round(total_in_tokens / llm_invoked_count, 1) if llm_invoked_count else 0.0,
            "avg_output_tokens_per_llm_call": round(total_out_tokens / llm_invoked_count, 1) if llm_invoked_count else 0.0,
            "bedrock_cost_usd": round(bedrock_cost, 6),
            "lambda_cost_usd": round(lambda_cost, 6),
            "dynamodb_cost_usd": round(ddb_cost, 6),
            "s3_cost_usd": round(s3_cost, 6),
            "run_total_cost_usd": round(run_total_cost, 6),
            "estimated_cost_per_1000_calls_usd": round(cost_per_1000, 4),
        },
    }


def evaluate_queries(api_url: str, docs_dir: Path) -> dict[str, Any]:
    questions = [
        "Why did calls to billing-ivr fail between 10:00 and 11:00?",
        "What are the top failure modes and IVR flow node hotspots across all services?",
        "Summarize transfer and DTMF failures on enterprise-support-ivr.",
    ]
    results = []
    total_in = 0
    total_out = 0
    latencies = []

    for q in questions:
        t0 = time.perf_counter()
        resp = requests.post(f"{api_url.rstrip('/')}/query", json={"question": q}, timeout=30)
        resp.raise_for_status()
        ms = round((time.perf_counter() - t0) * 1000, 1)
        data = resp.json()
        data["http_latency_ms"] = ms
        results.append(data)
        total_in += int(data.get("input_tokens", 0))
        total_out += int(data.get("output_tokens", 0))
        latencies.append(ms)

    # Verify /stats and /flows/billing-ivr endpoints too
    stats_resp = requests.get(f"{api_url.rstrip('/')}/stats", timeout=30)
    stats_resp.raise_for_status()
    flow_resp = requests.get(f"{api_url.rstrip('/')}/flows/billing-ivr", timeout=30)
    flow_resp.raise_for_status()

    (docs_dir / "sample-queries.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    return {
        "queries_tested": len(results),
        "stats_endpoint_ok": stats_resp.status_code == 200,
        "flows_endpoint_ok": flow_resp.status_code == 200,
        "http_latency_p50_ms": _percentile(latencies, 50),
        "http_latency_p95_ms": _percentile(latencies, 95),
        "tokens": {"input": total_in, "output": total_out},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run end-to-end AWS evaluation for Telecom Ops Copilot")
    parser.add_argument("--infra-dir", default="infra")
    parser.add_argument("--apps-dir", default="data/ivr-apps")
    parser.add_argument("--traces-dir", default="data/traces")
    parser.add_argument("--docs-dir", default="docs")
    parser.add_argument("--out-json", default="eval/results.json")
    parser.add_argument("--region", default="us-east-1")
    args = parser.parse_args()

    outputs = get_tf_outputs(Path(args.infra_dir))
    bucket = outputs["artifacts_bucket"]
    incidents_table = outputs["incidents_table"]
    flows_table = outputs["flows_table"]
    api_url = outputs["api_url"]

    s3 = boto3.client("s3", region_name=args.region)
    ddb = boto3.resource("dynamodb", region_name=args.region)
    docs_dir = Path(args.docs_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)

    print("=== Phase 1: Evaluating IVR XML Flow Documentation Pipeline ===")
    flow_results = evaluate_flows(s3, ddb, bucket, flows_table, Path(args.apps_dir), docs_dir)
    print("Flow eval done:", json.dumps(flow_results["node_extraction"]), json.dumps(flow_results["issue_detection_overall"]))

    print("=== Phase 2: Evaluating Call-Trace Triage Pipeline (240 calls) ===")
    trace_results = evaluate_traces(s3, ddb, bucket, incidents_table, Path(args.traces_dir), docs_dir)
    print(
        f"Trace eval done: acc={trace_results['overall_accuracy']}, "
        f"p50={trace_results['latency_ms']['e2e_all_p50']}ms, "
        f"p95={trace_results['latency_ms']['e2e_all_p95']}ms, "
        f"$/1k={trace_results['tokens_and_cost_usd']['estimated_cost_per_1000_calls_usd']}"
    )

    print("=== Phase 3: Evaluating Live Query API ===")
    query_results = evaluate_queries(api_url, docs_dir)
    print("Query eval done:", json.dumps(query_results))

    # Aggregate total project Bedrock + serverless spend
    extra_in = flow_results["tokens"]["input"] + query_results["tokens"]["input"]
    extra_out = flow_results["tokens"]["output"] + query_results["tokens"]["output"]
    extra_bedrock_cost = (extra_in / 1_000_000) * NOVA_LITE_INPUT_PER_1M + (
        extra_out / 1_000_000
    ) * NOVA_LITE_OUTPUT_PER_1M
    total_project_spend = trace_results["tokens_and_cost_usd"]["run_total_cost_usd"] + extra_bedrock_cost

    summary = {
        "evaluated_at_utc": datetime.now(UTC).isoformat(),
        "aws_region": args.region,
        "bedrock_model_id": "us.amazon.nova-lite-v1:0",
        "dataset_note": "100% synthetic labeled call traces and multi-document CCXML/VoiceXML IVR apps",
        "ivr_flow_evaluation": flow_results,
        "call_trace_evaluation": trace_results,
        "query_api_evaluation": query_results,
        "total_estimated_project_spend_usd": round(total_project_spend, 6),
    }

    out_path = Path(args.out_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"Saved evaluation results to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
