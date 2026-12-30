"""Lambda handler: S3 call-trace ingestion -> deterministic parse -> flow-node map -> Bedrock triage -> DynamoDB + S3."""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3

from shared.bedrock_client import BedrockCopilotClient
from shared.parser import parse_call_trace
from shared.taxonomy import ROOT_CAUSE_TAXONOMY

logger = logging.getLogger()
logger.setLevel(logging.INFO)

TABLE_NAME = os.environ.get("INCIDENTS_TABLE_NAME", "")
FLOWS_TABLE_NAME = os.environ.get("FLOWS_TABLE_NAME", "")
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "us.amazon.nova-lite-v1:0")
ALWAYS_INVOKE_LLM = os.environ.get("ALWAYS_INVOKE_LLM", "false").lower() == "true"

_s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION", "us-east-1"))
_ddb = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))
_bedrock: BedrockCopilotClient | None = None
_flow_cache: dict[str, dict[str, Any]] = {}


def _get_bedrock() -> BedrockCopilotClient:
    global _bedrock
    if _bedrock is None:
        _bedrock = BedrockCopilotClient(model_id=BEDROCK_MODEL_ID)
    return _bedrock


def _to_ddb(obj: Any) -> Any:
    if isinstance(obj, float):
        return Decimal(str(round(obj, 6)))
    if isinstance(obj, dict):
        return {k: _to_ddb(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_to_ddb(v) for v in obj]
    return obj


def _emit_emf_metric(ivr_service: str, category: str, latency_ms: float, llm_invoked: bool, tokens: int) -> None:
    """Emit CloudWatch Embedded Metric Format (EMF) log for zero-API-call custom metrics."""
    emf = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": "TelecomOpsCopilot",
                    "Dimensions": [["IvrService"]],
                    "Metrics": [
                        {"Name": "ProcessedCalls", "Unit": "Count"},
                        {"Name": "AnomalousCalls", "Unit": "Count"},
                        {"Name": "IngestLatencyMs", "Unit": "Milliseconds"},
                        {"Name": "BedrockTokens", "Unit": "Count"},
                    ],
                }
            ],
        },
        "IvrService": ivr_service,
        "RootCauseCategory": category,
        "ProcessedCalls": 1,
        "AnomalousCalls": 0 if category == "HEALTHY" else 1,
        "IngestLatencyMs": round(latency_ms, 1),
        "BedrockTokens": tokens,
        "LlmInvoked": llm_invoked,
    }
    print(json.dumps(emf))


def _lookup_flow_node(ivr_service: str, trace: dict[str, Any]) -> dict[str, str]:
    """Map a call trace to the IVR flow node where it failed/executed, using the parsed flow index."""
    if not FLOWS_TABLE_NAME:
        return {}
    if ivr_service not in _flow_cache:
        try:
            resp = _ddb.Table(FLOWS_TABLE_NAME).get_item(Key={"app_id": ivr_service})
            _flow_cache[ivr_service] = resp.get("Item") or {}
        except Exception:
            _flow_cache[ivr_service] = {}

    flow_item = _flow_cache.get(ivr_service) or {}
    node_index: dict[str, Any] = flow_item.get("node_index") or {}
    if not node_index:
        return {}

    # 1. Explicit flow_node_id on VXML/CCXML events or trace metadata
    explicit = trace.get("flow_node_id")
    if explicit and explicit in node_index:
        return {"flow_node_id": explicit, "flow_node_label": str(node_index[explicit].get("label", ""))}

    # 2. Match from VXML events (document/form/menu or URL)
    for ev in reversed(trace.get("vxml_events") or []):
        cand = ev.get("flow_node_id")
        if cand and cand in node_index:
            return {"flow_node_id": cand, "flow_node_label": str(node_index[cand].get("label", ""))}
        url = str(ev.get("url") or "")
        if url:
            for nid, meta in node_index.items():
                if url in (meta.get("external_fetches") or []):
                    return {"flow_node_id": nid, "flow_node_label": str(meta.get("label", ""))}

    # 3. Match from CCXML events (state)
    for ev in reversed(trace.get("ccxml_events") or []):
        cand = ev.get("flow_node_id")
        if cand and cand in node_index:
            return {"flow_node_id": cand, "flow_node_label": str(node_index[cand].get("label", ""))}
        state = str(ev.get("state") or "")
        if state:
            for nid, meta in node_index.items():
                if nid.endswith(f"#{state}"):
                    return {"flow_node_id": nid, "flow_node_label": str(meta.get("label", ""))}

    # 4. Fallback to entry node for SIP pre-dialog failures
    entry_nodes = flow_item.get("entry_nodes") or []
    if entry_nodes and entry_nodes[0] in node_index:
        en = entry_nodes[0]
        return {"flow_node_id": en, "flow_node_label": str(node_index[en].get("label", ""))}

    return {}


def process_trace(
    trace: dict[str, Any], s3_bucket: str = "", s3_key: str = "", mode: str = "hybrid"
) -> dict[str, Any]:
    """Core triage pipeline: parse -> flow-node map -> Bedrock (if anomalous) -> incident record.

    mode="hybrid" (default) is the production path. mode="rules" stores the deterministic
    candidate without calling Bedrock. mode="llm" asks Bedrock to classify the raw trace
    without any parser output or rule hints. Ablation modes write to separate partitions.
    """
    t_start = time.perf_counter()
    signals = parse_call_trace(trace)
    flow_match = _lookup_flow_node(signals.ivr_service, trace)

    if mode == "llm":
        triage = _get_bedrock().classify_raw_trace(trace)
        triage.setdefault("severity", "INFO")
        triage.setdefault("evidence", [])
        triage.setdefault("recommended_action", "")
        try:
            triage["confidence"] = float(triage.get("confidence") or 0.0)
        except (TypeError, ValueError):
            triage["confidence"] = 0.0
    elif mode == "rules":
        cand = signals.deterministic_candidate
        meta = ROOT_CAUSE_TAXONOMY[cand]
        triage = {
            "root_cause_category": cand,
            "severity": meta["severity"],
            "confidence": 1.0,
            "summary": f"Rules-only classification: {cand}.",
            "evidence": signals.evidence_lines[:4],
            "recommended_action": meta["default_action"],
            "llm_invoked": False,
            "llm_fallback_used": False,
            "model_id": "none",
            "input_tokens": 0,
            "output_tokens": 0,
            "bedrock_latency_ms": 0.0,
        }
    elif signals.is_anomalous or ALWAYS_INVOKE_LLM:
        triage = _get_bedrock().classify_and_summarize(signals)
    else:
        meta = ROOT_CAUSE_TAXONOMY["HEALTHY"]
        triage = {
            "root_cause_category": "HEALTHY",
            "severity": meta["severity"],
            "confidence": 1.0,
            "summary": f"Call {signals.call_id} on {signals.ivr_service} completed normally (SIP {signals.sip_final_status}, RTP loss {signals.rtp_packet_loss_pct:.1f}%).",
            "evidence": [f"SIP final status {signals.sip_final_status}", f"RTP packets recv={signals.rtp_packets_received}"],
            "recommended_action": meta["default_action"],
            "llm_invoked": False,
            "llm_fallback_used": False,
            "model_id": BEDROCK_MODEL_ID,
            "input_tokens": 0,
            "output_tokens": 0,
            "bedrock_latency_ms": 0.0,
        }

    processed_at = datetime.now(UTC).isoformat()
    processing_ms = round((time.perf_counter() - t_start) * 1000, 1)

    record: dict[str, Any] = {
        "ivr_service": signals.ivr_service if mode == "hybrid" else f"{mode}#{signals.ivr_service}",
        "ablation_mode": mode,
        "call_timestamp_id": f"{signals.timestamp}#{signals.call_id}",
        "call_id": signals.call_id,
        "timestamp": signals.timestamp,
        "processed_at": processed_at,
        "sbc_node": signals.sbc_node,
        "trunk_group": signals.trunk_group,
        "sip_final_status": signals.sip_final_status,
        "invite_setup_ms": signals.invite_setup_ms,
        "root_cause_category": triage["root_cause_category"],
        "deterministic_candidate": signals.deterministic_candidate,
        "llm_agreed_with_rules": triage["root_cause_category"] == signals.deterministic_candidate,
        "severity": triage["severity"],
        "confidence": triage["confidence"],
        "summary": triage["summary"],
        "evidence": triage["evidence"],
        "recommended_action": triage["recommended_action"],
        "llm_invoked": triage["llm_invoked"],
        "llm_fallback_used": triage["llm_fallback_used"],
        "model_id": triage["model_id"],
        "input_tokens": triage["input_tokens"],
        "output_tokens": triage["output_tokens"],
        "bedrock_latency_ms": triage["bedrock_latency_ms"],
        "processing_ms": processing_ms,
        "source_s3_key": s3_key,
    }
    if flow_match:
        record["flow_node_id"] = flow_match["flow_node_id"]
        record["flow_node_label"] = flow_match["flow_node_label"]

    if TABLE_NAME:
        _ddb.Table(TABLE_NAME).put_item(Item=_to_ddb(record))

    if s3_bucket:
        out_key = (
            f"processed/{signals.ivr_service}/{signals.call_id}.json"
            if mode == "hybrid"
            else f"processed-{mode}/{signals.ivr_service}/{signals.call_id}.json"
        )
        _s3.put_object(
            Bucket=s3_bucket,
            Key=out_key,
            Body=json.dumps(record, indent=2).encode("utf-8"),
            ContentType="application/json",
        )

    _emit_emf_metric(
        ivr_service=signals.ivr_service,
        category=record["root_cause_category"],
        latency_ms=processing_ms,
        llm_invoked=record["llm_invoked"],
        tokens=record["input_tokens"] + record["output_tokens"],
    )
    return record


def _mode_for_key(key: str) -> str:
    if key.startswith("ablation-rules/"):
        return "rules"
    if key.startswith("ablation-llm/"):
        return "llm"
    return "hybrid"


def _iter_objects(event: dict[str, Any]) -> list[tuple[str, str]]:
    """Yield (bucket, key) pairs from direct S3 events or S3 events wrapped by SQS."""
    out: list[tuple[str, str]] = []
    for rec in event.get("Records", []):
        if rec.get("eventSource") == "aws:sqs":
            body = json.loads(rec.get("body") or "{}")
            for s3rec in body.get("Records", []):
                out.append(
                    (
                        s3rec["s3"]["bucket"]["name"],
                        urllib.parse.unquote_plus(s3rec["s3"]["object"]["key"]),
                    )
                )
        elif "s3" in rec:
            out.append(
                (rec["s3"]["bucket"]["name"], urllib.parse.unquote_plus(rec["s3"]["object"]["key"]))
            )
    return out


def _handle_object(bucket: str, key: str) -> dict[str, Any]:
    obj = _s3.get_object(Bucket=bucket, Key=key)
    trace = json.loads(obj["Body"].read().decode("utf-8"))
    result = process_trace(trace, s3_bucket=bucket, s3_key=key, mode=_mode_for_key(key))
    return {"call_id": result["call_id"], "root_cause": result["root_cause_category"]}


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    objects = _iter_objects(event)
    if len(objects) <= 1:
        processed = [_handle_object(b, k) for b, k in objects]
    else:
        # Batches (SQS) are processed concurrently so Bedrock waits overlap inside one invocation.
        workers = min(len(objects), int(os.environ.get("BATCH_WORKERS", "10")))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            processed = list(pool.map(lambda bk: _handle_object(*bk), objects))
    return {"statusCode": 200, "processed": len(processed), "items": processed}
