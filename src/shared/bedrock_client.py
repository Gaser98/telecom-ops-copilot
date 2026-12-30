"""AWS Bedrock Converse client for grounded telecom root-cause triage and ops Q&A."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import boto3

from shared.parser import ParsedSignals
from shared.taxonomy import ROOT_CAUSE_TAXONOMY, VALID_CATEGORIES

DEFAULT_MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "us.amazon.nova-lite-v1:0")


def _extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first JSON object from an LLM response, tolerating markdown fences."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _taxonomy_prompt_block() -> str:
    lines = []
    for cat, meta in ROOT_CAUSE_TAXONOMY.items():
        lines.append(f"- {cat} ({meta['severity']}): {meta['description']}")
    return "\n".join(lines)


class BedrockCopilotClient:
    def __init__(self, model_id: str | None = None, region_name: str | None = None) -> None:
        self.model_id = model_id or DEFAULT_MODEL_ID
        self.region_name = region_name or os.environ.get("AWS_REGION", "us-east-1")
        self._client = boto3.client("bedrock-runtime", region_name=self.region_name)

    def classify_and_summarize(self, signals: ParsedSignals) -> dict[str, Any]:
        """Classify a call's root cause and generate a grounded incident summary."""
        system_prompt = (
            "You are a senior Telecom IVR/SIP Operations Engineer analyzing call traces "
            "(SIP signaling, CCXML session control, VoiceXML dialogs, and RTP media stats). "
            "Your job is to classify the exact primary root cause from the allowed taxonomy and "
            "produce a concise, strictly grounded incident summary. Never invent log lines, "
            "IPs, status codes, or URLs not present in the trace. Return ONLY valid JSON."
        )

        user_prompt = (
            f"Classify this telecom call trace into EXACTLY ONE category from the taxonomy:\n"
            f"{_taxonomy_prompt_block()}\n\n"
            f"Call Metadata:\n"
            f"- call_id: {signals.call_id}\n"
            f"- ivr_service: {signals.ivr_service}\n"
            f"- timestamp: {signals.timestamp}\n"
            f"- sbc_node: {signals.sbc_node}\n"
            f"- trunk_group: {signals.trunk_group}\n\n"
            f"Extracted Evidence Signals:\n"
            f"{json.dumps(signals.evidence_lines, indent=2)}\n\n"
            f"Normalized Call Timeline:\n"
            f"{signals.timeline_text}\n\n"
            "Respond with ONLY a JSON object matching this schema:\n"
            "{\n"
            '  "root_cause_category": "<one of the taxonomy keys>",\n'
            '  "severity": "INFO | WARN | CRITICAL",\n'
            '  "confidence": 0.0,\n'
            '  "summary": "<1-2 sentence grounded root-cause explanation citing exact codes/events>",\n'
            '  "evidence": ["<exact signal or log excerpt 1>", "<exact signal or log excerpt 2>"],\n'
            '  "recommended_action": "<concrete L1/L2 telecom ops remediation step>"\n'
            "}"
        )

        t0 = time.perf_counter()
        response = self._client.converse(
            modelId=self.model_id,
            system=[{"text": system_prompt}],
            messages=[{"role": "user", "content": [{"text": user_prompt}]}],
            inferenceConfig={"maxTokens": 384, "temperature": 0.0},
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)

        text = response["output"]["message"]["content"][0]["text"]
        usage = response.get("usage", {})
        input_tokens = int(usage.get("inputTokens", 0))
        output_tokens = int(usage.get("outputTokens", 0))

        try:
            parsed = _extract_json_object(text)
        except Exception:
            parsed = {}

        category = str(parsed.get("root_cause_category", "")).strip().upper()
        fallback_used = False
        if category not in VALID_CATEGORIES:
            category = signals.deterministic_candidate
            fallback_used = True

        meta = ROOT_CAUSE_TAXONOMY[category]
        severity = str(parsed.get("severity", meta["severity"])).upper()
        if severity not in ("INFO", "WARN", "CRITICAL"):
            severity = meta["severity"]

        try:
            confidence = max(0.0, min(1.0, float(parsed.get("confidence", 0.85))))
        except (TypeError, ValueError):
            confidence = 0.85

        summary = str(parsed.get("summary") or "").strip()
        if not summary:
            summary = f"{category} detected on {signals.ivr_service} ({signals.trunk_group})."

        evidence = parsed.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            evidence = signals.evidence_lines[:4]
        else:
            evidence = [str(e) for e in evidence[:5]]

        recommended_action = str(parsed.get("recommended_action") or meta["default_action"]).strip()

        return {
            "root_cause_category": category,
            "severity": severity,
            "confidence": round(confidence, 3),
            "summary": summary,
            "evidence": evidence,
            "recommended_action": recommended_action,
            "llm_invoked": True,
            "llm_fallback_used": fallback_used,
            "model_id": self.model_id,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "bedrock_latency_ms": latency_ms,
        }

    def answer_ops_query(
        self,
        question: str,
        filter_context: dict[str, Any],
        stats: dict[str, Any],
        sample_incidents: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Generate a grounded natural-language answer to an ops query using DynamoDB facts."""
        system_prompt = (
            "You are a Telecom Ops Copilot answering questions for on-call IVR/SIP engineers. "
            "Base your answer STRICTLY on the provided incident statistics and sample incidents "
            "retrieved from DynamoDB. Cite exact counts, root-cause categories, affected trunk "
            "groups/SBCs, timestamps, and sample call_ids. If no incidents match, state that clearly. "
            "Be concise, structured, and actionable."
        )

        user_prompt = (
            f"Operator Question: {question}\n\n"
            f"Query Filter Applied:\n{json.dumps(filter_context, indent=2)}\n\n"
            f"Exact Aggregated Statistics:\n{json.dumps(stats, indent=2)}\n\n"
            f"Representative Failed/Degraded Incidents (up to 8):\n"
            f"{json.dumps(sample_incidents[:8], indent=2)}\n\n"
            "Provide:\n"
            "1. Direct answer with exact incident counts and dominant root causes.\n"
            "2. Key affected components (trunk groups, SBC nodes, VXML endpoints) and sample call_ids.\n"
            "3. Immediate recommended ops actions."
        )

        t0 = time.perf_counter()
        response = self._client.converse(
            modelId=self.model_id,
            system=[{"text": system_prompt}],
            messages=[{"role": "user", "content": [{"text": user_prompt}]}],
            inferenceConfig={"maxTokens": 512, "temperature": 0.0},
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)

        text = response["output"]["message"]["content"][0]["text"].strip()
        usage = response.get("usage", {})
        return {
            "answer": text,
            "model_id": self.model_id,
            "input_tokens": int(usage.get("inputTokens", 0)),
            "output_tokens": int(usage.get("outputTokens", 0)),
            "bedrock_latency_ms": latency_ms,
        }


    def describe_flow_graph(self, graph_dict: dict[str, Any]) -> dict[str, Any]:
        """Add plain-language descriptions ONLY for deterministically parsed nodes. Never invents nodes."""
        node_summaries = [
            {
                "node_id": n["node_id"],
                "node_type": n["node_type"],
                "prompts": n.get("prompts", [])[:2],
                "dtmf_choices": [c.get("dtmf") + ":" + c.get("label", "") for c in n.get("dtmf_choices", [])],
                "external_fetches": n.get("external_fetches", []),
                "transfers": n.get("transfers", []),
                "events_handled": n.get("events_handled", []),
            }
            for n in graph_dict.get("nodes", [])
        ]
        valid_ids = {n["node_id"] for n in node_summaries}

        system_prompt = (
            "You are a Telecom IVR technical writer documenting a deterministically parsed "
            "CCXML/VoiceXML call flow. Write a concise 2-sentence app_summary and a 1-sentence "
            "plain-language description for EACH provided node_id. NEVER invent new node_ids, "
            "edges, or features not present in the input. Return ONLY valid JSON."
        )
        user_prompt = (
            f"App ID: {graph_dict['app_id']}\n"
            f"Documents: {graph_dict['documents']}\n"
            f"Nodes (ONLY describe these exact node_ids):\n"
            f"{json.dumps(node_summaries, indent=2)}\n\n"
            "Return ONLY a JSON object with this schema:\n"
            "{\n"
            '  "app_summary": "<2-sentence overview of what this IVR app does>",\n'
            '  "node_descriptions": {\n'
            '    "<exact node_id>": "<1-sentence plain-language description>"\n'
            "  }\n"
            "}"
        )

        t0 = time.perf_counter()
        response = self._client.converse(
            modelId=self.model_id,
            system=[{"text": system_prompt}],
            messages=[{"role": "user", "content": [{"text": user_prompt}]}],
            inferenceConfig={"maxTokens": 1024, "temperature": 0.0},
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)

        text = response["output"]["message"]["content"][0]["text"]
        usage = response.get("usage", {})
        try:
            parsed = _extract_json_object(text)
        except Exception:
            parsed = {}

        raw_descs = parsed.get("node_descriptions") or {}
        # Strictly filter to deterministically parsed node_ids only
        safe_descs = {
            nid: str(desc).strip()
            for nid, desc in raw_descs.items()
            if nid in valid_ids and isinstance(desc, str) and desc.strip()
        }

        return {
            "app_summary": str(parsed.get("app_summary") or "").strip(),
            "node_descriptions": safe_descs,
            "model_id": self.model_id,
            "input_tokens": int(usage.get("inputTokens", 0)),
            "output_tokens": int(usage.get("outputTokens", 0)),
            "bedrock_latency_ms": latency_ms,
        }


    def classify_raw_trace(self, trace: dict[str, Any]) -> dict[str, Any]:
        """LLM-only ablation: classify from the raw trace JSON with no parser output or rule hints."""
        system_prompt = (
            "You are a senior Telecom IVR/SIP Operations Engineer analyzing raw call traces "
            "(SIP signaling, CCXML session control, VoiceXML dialogs, RTP media stats, log lines). "
            "Classify the primary root cause from the allowed taxonomy. If several faults appear, "
            "choose the one that caused the call to fail. A call that ultimately completed "
            "successfully is HEALTHY even if it contains warnings or recovered errors. "
            "Return ONLY valid JSON."
        )
        user_prompt = (
            "Classify this raw telecom call trace into EXACTLY ONE category from the taxonomy:\n"
            f"{_taxonomy_prompt_block()}\n\n"
            "Raw trace JSON:\n"
            f"{json.dumps(trace, indent=1)}\n\n"
            "Respond with ONLY a JSON object:\n"
            "{\n"
            '  "root_cause_category": "<one of the taxonomy keys>",\n'
            '  "confidence": 0.0,\n'
            '  "summary": "<1-2 sentence explanation citing exact codes/events>"\n'
            "}"
        )
        t0 = time.perf_counter()
        response = self._client.converse(
            modelId=self.model_id,
            system=[{"text": system_prompt}],
            messages=[{"role": "user", "content": [{"text": user_prompt}]}],
            inferenceConfig={"maxTokens": 300, "temperature": 0.0},
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        text = response["output"]["message"]["content"][0]["text"]
        usage = response.get("usage", {})
        try:
            parsed = _extract_json_object(text)
        except Exception:
            parsed = {}
        category = str(parsed.get("root_cause_category", "")).strip().upper()
        invalid = category not in VALID_CATEGORIES
        return {
            "root_cause_category": "UNPARSEABLE" if invalid else category,
            "confidence": parsed.get("confidence"),
            "summary": str(parsed.get("summary") or "").strip(),
            "llm_invoked": True,
            "llm_fallback_used": invalid,
            "model_id": self.model_id,
            "input_tokens": int(usage.get("inputTokens", 0)),
            "output_tokens": int(usage.get("outputTokens", 0)),
            "bedrock_latency_ms": latency_ms,
        }
