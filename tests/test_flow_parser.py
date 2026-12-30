"""Unit tests for deterministic CCXML/VoiceXML multi-document flow parser and issue detector."""

from __future__ import annotations

from scripts.generate_ivr_apps import build_synthetic_apps
from shared.flow_parser import parse_ivr_app, render_markdown, render_mermaid


def test_flow_parser_matches_ground_truth_for_all_four_apps():
    apps, gt = build_synthetic_apps()
    for app_id, docs in apps.items():
        graph = parse_ivr_app(app_id, docs)
        expected = gt[app_id]

        actual_nodes = {n.node_id for n in graph.nodes}
        assert actual_nodes == set(expected["nodes"]), f"{app_id} node mismatch: {actual_nodes}"

        actual_edges = {(e.source, e.target, e.edge_type) for e in graph.edges}
        assert actual_edges == {tuple(e) for e in expected["edges"]}, f"{app_id} edge mismatch: {actual_edges}"

        actual_issues = {(i.issue_type, i.node_id) for i in graph.issues}
        assert actual_issues == {tuple(i) for i in expected["issues"]}, f"{app_id} issue mismatch: {actual_issues}"

        mmd = render_mermaid(graph)
        assert mmd.startswith("flowchart TD")
        md = render_markdown(graph)
        assert f"# IVR Call Flow: `{app_id}`" in md
