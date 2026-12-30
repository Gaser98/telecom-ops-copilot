"""Unit tests for deterministic telecom call-trace parser."""

from __future__ import annotations

import random

from scripts.generate_traces import CATEGORIES, _make_trace
from shared.parser import parse_call_trace


def test_parser_classifies_all_eight_synthetic_categories():
    rng = random.Random(123)
    for idx, cat in enumerate(CATEGORIES, start=1):
        trace = _make_trace(idx, cat, rng)
        signals = parse_call_trace(trace)
        assert signals.deterministic_candidate == cat, f"Expected {cat}, got {signals.deterministic_candidate}"
        if cat == "HEALTHY":
            assert not signals.is_anomalous
        else:
            assert signals.is_anomalous
            assert len(signals.evidence_lines) >= 1


def test_benign_single_noinput_is_still_healthy():
    trace = {
        "call_id": "call-benign-1",
        "ivr_service": "billing-ivr",
        "timestamp": "2026-12-30T10:05:00Z",
        "sbc_node": "sbc-east-01.example.net",
        "trunk_group": "trunk-carrier-a",
        "sip_events": [
            {"ts": "2026-12-30T10:05:00Z", "leg": "inbound", "method": "INVITE", "status_code": 200, "reason": "OK"},
        ],
        "vxml_events": [
            {"ts": "2026-12-30T10:05:02Z", "event": "noinput", "detail": "attempt=1"},
            {"ts": "2026-12-30T10:05:04Z", "event": "input_matched", "detail": "dtmf=1"},
            {"ts": "2026-12-30T10:05:08Z", "event": "exit", "reason": "normal"},
        ],
        "rtp_stats": {"packets_sent": 500, "packets_received": 498, "packet_loss_pct": 0.4},
    }
    signals = parse_call_trace(trace)
    assert signals.deterministic_candidate == "HEALTHY"
    assert not signals.is_anomalous
