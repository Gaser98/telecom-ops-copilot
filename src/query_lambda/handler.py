"""Lambda handler: API Gateway HTTP API for natural-language telecom ops queries, stats, and flow docs."""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

from shared.bedrock_client import BedrockCopilotClient

TABLE_NAME = os.environ.get("INCIDENTS_TABLE_NAME", "")
FLOWS_TABLE_NAME = os.environ.get("FLOWS_TABLE_NAME", "")
BUCKET_NAME = os.environ.get("ARTIFACTS_BUCKET_NAME", "")
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "us.amazon.nova-lite-v1:0")

KNOWN_IVR_SERVICES = (
    "billing-ivr",
    "prepaid-recharge-ivr",
    "roaming-ivr",
    "enterprise-support-ivr",
)

_ddb = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))
_s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION", "us-east-1"))
_bedrock: BedrockCopilotClient | None = None


def _get_bedrock() -> BedrockCopilotClient:
    global _bedrock
    if _bedrock is None:
        _bedrock = BedrockCopilotClient(model_id=BEDROCK_MODEL_ID)
    return _bedrock


def _clean_decimals(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return int(obj) if obj == int(obj) else float(obj)
    if isinstance(obj, dict):
        return {k: _clean_decimals(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean_decimals(v) for v in obj]
    return obj


def extract_query_filters(question: str, explicit: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministically extract ivr_service and time window from a natural-language ops question."""
    explicit = explicit or {}
    q_lower = question.lower()

    ivr_service = explicit.get("ivr_service")
    if not ivr_service:
        for svc in KNOWN_IVR_SERVICES:
            if svc in q_lower or svc.replace("-ivr", "") in q_lower:
                ivr_service = svc
                break

    start_time = explicit.get("start_time")
    end_time = explicit.get("end_time")

    if not start_time or not end_time:
        # Match "between HH:MM and HH:MM" or "from HH:MM to HH:MM"
        m = re.search(r"(?:between|from)\s+(\d{1,2}:\d{2})\s+(?:and|to|-)\s+(\d{1,2}:\d{2})", q_lower)
        if m:
            h1, h2 = m.group(1).zfill(5), m.group(2).zfill(5)
            start_time = start_time or h1
            end_time = end_time or h2

    return {
        "ivr_service": ivr_service,
        "start_time": start_time,
        "end_time": end_time,
        "only_failures": explicit.get("only_failures", "healthy" not in q_lower),
    }


def _time_in_window(ts: str, start_hhmm: str | None, end_hhmm: str | None) -> bool:
    if not start_hhmm and not end_hhmm:
        return True
    # Extract HH:MM from ISO8601 timestamp like 2026-12-30T10:23:45Z
    m = re.search(r"T(\d{2}:\d{2})", ts)
    if not m:
        return True
    hhmm = m.group(1)
    if start_hhmm and hhmm < start_hhmm:
        return False
    if end_hhmm and hhmm > end_hhmm:
        return False
    return True


def _fetch_incidents(filters: dict[str, Any]) -> list[dict[str, Any]]:
    table = _ddb.Table(TABLE_NAME)
    items: list[dict[str, Any]] = []
    if filters.get("ivr_service"):
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("ivr_service").eq(filters["ivr_service"])
        }
        while True:
            resp = table.query(**kwargs)
            items.extend(resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    else:
        kwargs = {}
        while True:
            resp = table.scan(**kwargs)
            items.extend(resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    cleaned = [_clean_decimals(i) for i in items]
    return [
        i
        for i in cleaned
        if _time_in_window(str(i.get("timestamp", "")), filters.get("start_time"), filters.get("end_time"))
    ]


def aggregate_incidents(items: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(items)
    failures = [i for i in items if i.get("root_cause_category") != "HEALTHY"]
    by_root_cause = Counter(i.get("root_cause_category", "UNKNOWN") for i in items)
    by_service = Counter(i.get("ivr_service", "unknown") for i in failures)
    by_trunk = Counter(i.get("trunk_group", "unknown") for i in failures)
    by_sbc = Counter(i.get("sbc_node", "unknown") for i in failures)
    by_flow_node = Counter(i.get("flow_node_id") for i in failures if i.get("flow_node_id"))

    return {
        "total_calls_in_window": total,
        "failed_or_degraded_calls": len(failures),
        "failure_rate_pct": round((len(failures) / total) * 100, 2) if total else 0.0,
        "counts_by_root_cause": dict(by_root_cause.most_common()),
        "failures_by_ivr_service": dict(by_service.most_common()),
        "failures_by_trunk_group": dict(by_trunk.most_common(5)),
        "failures_by_sbc_node": dict(by_sbc.most_common(5)),
        "failures_by_flow_node": dict(by_flow_node.most_common(8)),
    }


def _json_response(status: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    method = (event.get("requestContext", {}).get("http", {}).get("method") or "POST").upper()
    path = event.get("rawPath") or "/query"

    if method == "GET" and path.startswith("/flows/"):
        app_id = path.split("/flows/", 1)[1].strip("/")
        if not app_id:
            return _json_response(400, {"error": "Missing app_id"})
        try:
            flow_json = json.loads(
                _s3.get_object(Bucket=BUCKET_NAME, Key=f"flows/{app_id}/flow.json")["Body"].read().decode("utf-8")
            )
            return _json_response(200, flow_json)
        except Exception as exc:
            return _json_response(404, {"error": f"Flow not found for {app_id}", "detail": str(exc)})

    if method == "GET" and path == "/stats":
        qs = event.get("queryStringParameters") or {}
        filters = extract_query_filters("", explicit=qs)
        items = _fetch_incidents(filters)
        return _json_response(200, {"filters": filters, "stats": aggregate_incidents(items)})

    # Default: POST /query
    try:
        payload = json.loads(event.get("body") or "{}") if isinstance(event.get("body"), str) else (event.get("body") or {})
    except Exception:
        return _json_response(400, {"error": "Invalid JSON body"})

    question = str(payload.get("question") or "").strip()
    if not question:
        return _json_response(400, {"error": "Field 'question' is required"})

    filters = extract_query_filters(question, explicit=payload)
    items = _fetch_incidents(filters)
    stats = aggregate_incidents(items)
    failures = [i for i in items if i.get("root_cause_category") != "HEALTHY"]

    sample_incidents = [
        {
            "call_id": i.get("call_id"),
            "timestamp": i.get("timestamp"),
            "ivr_service": i.get("ivr_service"),
            "root_cause_category": i.get("root_cause_category"),
            "trunk_group": i.get("trunk_group"),
            "sbc_node": i.get("sbc_node"),
            "flow_node_id": i.get("flow_node_id"),
            "summary": i.get("summary"),
            "recommended_action": i.get("recommended_action"),
        }
        for i in failures[:8]
    ]

    llm_resp = _get_bedrock().answer_ops_query(question, filters, stats, sample_incidents)
    return _json_response(
        200,
        {
            "question": question,
            "filters": filters,
            "stats": stats,
            "answer": llm_resp["answer"],
            "sample_call_ids": [i["call_id"] for i in sample_incidents],
            "model_id": llm_resp["model_id"],
            "input_tokens": llm_resp["input_tokens"],
            "output_tokens": llm_resp["output_tokens"],
            "bedrock_latency_ms": llm_resp["bedrock_latency_ms"],
        },
    )
