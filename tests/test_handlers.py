"""Unit tests for query filter extraction, aggregation, and handler logic."""

from __future__ import annotations

from query_lambda.handler import aggregate_incidents, extract_query_filters


def test_extract_query_filters_natural_language():
    f = extract_query_filters("Why did calls to billing-ivr fail between 10:00 and 11:00?")
    assert f["ivr_service"] == "billing-ivr"
    assert f["start_time"] == "10:00"
    assert f["end_time"] == "11:00"
    assert f["only_failures"] is True


def test_aggregate_incidents_counts_flow_nodes():
    items = [
        {
            "ivr_service": "billing-ivr",
            "root_cause_category": "VXML_BACKEND_FETCH_ERROR",
            "trunk_group": "trunk-carrier-a",
            "sbc_node": "sbc-east-01.example.net",
            "flow_node_id": "payment.vxml#pay_invoice",
        },
        {
            "ivr_service": "billing-ivr",
            "root_cause_category": "HEALTHY",
            "trunk_group": "trunk-carrier-a",
            "sbc_node": "sbc-east-01.example.net",
        },
    ]
    stats = aggregate_incidents(items)
    assert stats["total_calls_in_window"] == 2
    assert stats["failed_or_degraded_calls"] == 1
    assert stats["failure_rate_pct"] == 50.0
    assert stats["failures_by_flow_node"]["payment.vxml#pay_invoice"] == 1
