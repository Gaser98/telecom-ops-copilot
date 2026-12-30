"""Lambda handler: S3 IVR XML app ingestion -> deterministic CCXML/VXML flow graph -> Bedrock descriptions -> S3 + DynamoDB."""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.parse
from datetime import UTC, datetime
from typing import Any

import boto3

from shared.bedrock_client import BedrockCopilotClient
from shared.flow_parser import parse_ivr_app, render_markdown, render_mermaid

logger = logging.getLogger()
logger.setLevel(logging.INFO)

FLOWS_TABLE_NAME = os.environ.get("FLOWS_TABLE_NAME", "")
BEDROCK_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "us.amazon.nova-lite-v1:0")

_s3 = boto3.client("s3", region_name=os.environ.get("AWS_REGION", "us-east-1"))
_ddb = boto3.resource("dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1"))
_bedrock: BedrockCopilotClient | None = None


def _get_bedrock() -> BedrockCopilotClient:
    global _bedrock
    if _bedrock is None:
        _bedrock = BedrockCopilotClient(model_id=BEDROCK_MODEL_ID)
    return _bedrock


def process_ivr_app_documents(
    app_id: str,
    documents: dict[str, str],
    s3_bucket: str = "",
) -> dict[str, Any]:
    """Parse multi-doc CCXML/VXML app, enrich descriptions via Bedrock, and write artifacts."""
    t_start = time.perf_counter()
    graph = parse_ivr_app(app_id, documents)

    # Bedrock ONLY adds plain-language descriptions on top of deterministically parsed nodes
    enrichment = _get_bedrock().describe_flow_graph(graph.to_dict())
    graph.app_summary = enrichment["app_summary"]
    node_descs = enrichment["node_descriptions"]
    for node in graph.nodes:
        if node.node_id in node_descs:
            node.description = node_descs[node.node_id]

    flow_json = graph.to_dict()
    flow_mmd = render_mermaid(graph)
    flow_md = render_markdown(graph)
    processing_ms = round((time.perf_counter() - t_start) * 1000, 1)
    generated_at = datetime.now(UTC).isoformat()

    flow_json["generated_at"] = generated_at
    flow_json["processing_ms"] = processing_ms
    flow_json["model_id"] = enrichment["model_id"]
    flow_json["input_tokens"] = enrichment["input_tokens"]
    flow_json["output_tokens"] = enrichment["output_tokens"]
    flow_json["bedrock_latency_ms"] = enrichment["bedrock_latency_ms"]

    if s3_bucket:
        prefix = f"flows/{app_id}"
        _s3.put_object(
            Bucket=s3_bucket,
            Key=f"{prefix}/flow.json",
            Body=json.dumps(flow_json, indent=2).encode("utf-8"),
            ContentType="application/json",
        )
        _s3.put_object(
            Bucket=s3_bucket,
            Key=f"{prefix}/flow.mmd",
            Body=flow_mmd.encode("utf-8"),
            ContentType="text/plain",
        )
        _s3.put_object(
            Bucket=s3_bucket,
            Key=f"{prefix}/flow.md",
            Body=flow_md.encode("utf-8"),
            ContentType="text/markdown",
        )

    if FLOWS_TABLE_NAME:
        node_index = {
            n.node_id: {
                "label": n.label,
                "doc_name": n.doc_name,
                "node_type": n.node_type,
                "external_fetches": n.external_fetches,
                "transfers": n.transfers,
            }
            for n in graph.nodes
        }
        _ddb.Table(FLOWS_TABLE_NAME).put_item(
            Item={
                "app_id": app_id,
                "generated_at": generated_at,
                "app_summary": graph.app_summary,
                "documents": graph.documents,
                "entry_nodes": graph.entry_nodes,
                "node_count": len(graph.nodes),
                "edge_count": len(graph.edges),
                "issue_count": len(graph.issues),
                "issues": [i.to_dict() for i in graph.issues],
                "node_index": node_index,
                "s3_prefix": f"flows/{app_id}/",
                "input_tokens": enrichment["input_tokens"],
                "output_tokens": enrichment["output_tokens"],
                "processing_ms": int(processing_ms),
            }
        )

    print(
        json.dumps(
            {
                "event": "flow_documented",
                "app_id": app_id,
                "nodes": len(graph.nodes),
                "edges": len(graph.edges),
                "issues": len(graph.issues),
                "processing_ms": processing_ms,
                "tokens": enrichment["input_tokens"] + enrichment["output_tokens"],
            }
        )
    )
    return {
        "app_id": app_id,
        "flow_json": flow_json,
        "flow_mmd": flow_mmd,
        "flow_md": flow_md,
    }


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    results = []
    for rec in event.get("Records", []):
        bucket = rec["s3"]["bucket"]["name"]
        key = urllib.parse.unquote_plus(rec["s3"]["object"]["key"])
        # Expected key: ivr-apps/<app_id>/trigger.json
        parts = key.split("/")
        if len(parts) < 3:
            continue
        app_id = parts[1]
        prefix = f"ivr-apps/{app_id}/"

        # List all .ccxml and .vxml files under this app prefix
        paginator = _s3.get_paginator("list_objects_v2")
        documents: dict[str, str] = {}
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []):
                okey = obj["Key"]
                if okey.endswith((".ccxml", ".vxml", ".xml")):
                    doc_name = okey[len(prefix) :]
                    body = _s3.get_object(Bucket=bucket, Key=okey)["Body"].read().decode("utf-8")
                    documents[doc_name] = body

        if not documents:
            logger.warning("No XML documents found under %s", prefix)
            continue

        res = process_ivr_app_documents(app_id, documents, s3_bucket=bucket)
        results.append(
            {
                "app_id": app_id,
                "nodes": res["flow_json"]["node_count"],
                "edges": res["flow_json"]["edge_count"],
                "issues": res["flow_json"]["issue_count"],
            }
        )
    return {"statusCode": 200, "apps_processed": len(results), "results": results}
