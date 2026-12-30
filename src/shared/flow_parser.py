"""Deterministic CCXML and VoiceXML multi-document parser, flow graph builder, and static analyzer."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    return tag.lower()


def _clean_text(elem: ET.Element) -> str:
    parts = [t.strip() for t in elem.itertext() if t and t.strip()]
    return " ".join(parts)



def _is_external_target(target: str) -> bool:
    """Runtime/server targets: absolute URLs, server paths, or query strings."""
    t = target.strip().strip("'\"")
    return t.startswith(("http://", "https://")) or t.startswith("/") or "?" in t


def _is_dynamic_target(target: str) -> bool:
    """ECMAScript expressions cannot be resolved statically."""
    t = target.strip()
    if (t.startswith("'") and t.endswith("'")) or (t.startswith('"') and t.endswith('"')):
        return False
    return any(ch in t for ch in "()+ ")


def _normalize_target(current_doc: str, target: str) -> tuple[str, str]:
    """Resolve a relative VXML/CCXML target like '#menu2' or 'pay.vxml#confirm' -> (doc, node_local_id)."""
    t = target.strip()
    if t.startswith("#"):
        return current_doc, t[1:]
    if "#" in t:
        doc_part, frag = t.split("#", 1)
        return doc_part.lstrip("./"), frag
    return t.lstrip("./"), "__entry__"


@dataclass
class FlowNode:
    node_id: str          # e.g. "billing_main.vxml#main_menu"
    doc_name: str
    local_id: str
    node_type: str        # ccxml_state | vxml_menu | vxml_form | external_fetch | transfer | exit
    label: str
    prompts: list[str] = field(default_factory=list)
    dtmf_choices: list[dict[str, str]] = field(default_factory=list)
    grammars: list[str] = field(default_factory=list)
    events_handled: list[str] = field(default_factory=list)
    external_fetches: list[str] = field(default_factory=list)
    transfers: list[str] = field(default_factory=list)
    is_entry: bool = False
    is_terminal: bool = False
    dynamic_targets: list[str] = field(default_factory=list)
    description: str = ""  # Enriched by Bedrock (plain-language only; never invents nodes)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FlowEdge:
    source: str
    target: str
    edge_type: str        # goto | subdialog | submit | dtmf_choice | dialogstart | state_transition | transfer | error_handler
    label: str = ""
    resolved: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FlowIssue:
    issue_type: str       # UNREACHABLE_STATE | MISSING_NOINPUT_HANDLER | MISSING_NOMATCH_HANDLER | MISSING_ERROR_HANDLER | DEAD_END_BRANCH | BROKEN_DOCUMENT_LINK
    severity: str         # WARN | CRITICAL
    node_id: str
    doc_name: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AppFlowGraph:
    app_id: str
    documents: list[str]
    entry_nodes: list[str]
    nodes: list[FlowNode]
    edges: list[FlowEdge]
    issues: list[FlowIssue]
    app_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "app_id": self.app_id,
            "app_summary": self.app_summary,
            "documents": self.documents,
            "entry_nodes": self.entry_nodes,
            "node_count": len(self.nodes),
            "edge_count": len(self.edges),
            "issue_count": len(self.issues),
            "nodes": [n.to_dict() for n in self.nodes],
            "edges": [e.to_dict() for e in self.edges],
            "issues": [i.to_dict() for i in self.issues],
        }


def _parse_ccxml_doc(
    doc_name: str,
    root: ET.Element,
    nodes: dict[str, FlowNode],
    raw_edges: list[tuple[str, str, str, str]],
    doc_entry_map: dict[str, str],
    doc_level_events: dict[str, set[str]],
) -> None:
    """Parse a CCXML document into state nodes and transition/dialogstart/createcall edges."""
    initial_state = "init"
    state_vars = {"currentstate", "state", "initstate"}
    for ep in root.iter():
        if _strip_ns(ep.tag) == "eventprocessor" and ep.attrib.get("statevariable"):
            state_vars.add(ep.attrib["statevariable"].strip().lower())
    for child in root:
        if _strip_ns(child.tag) == "var":
            name = (child.attrib.get("name") or "").lower()
            expr = (child.attrib.get("expr") or "").strip("'\" ")
            if name in state_vars and expr:
                initial_state = expr

    transitions = [el for el in root.iter() if _strip_ns(el.tag) == "transition"]
    seen_states: list[str] = []
    doc_events: set[str] = set()

    for tr in transitions:
        state = (tr.attrib.get("state") or "*").strip()
        event = (tr.attrib.get("event") or "*").strip()
        doc_events.add(event)
        if state == "*":
            continue
        if state not in seen_states:
            seen_states.append(state)

        nid = f"{doc_name}#{state}"
        if nid not in nodes:
            nodes[nid] = FlowNode(
                node_id=nid,
                doc_name=doc_name,
                local_id=state,
                node_type="ccxml_state",
                label=f"CCXML State: {state}",
                is_entry=(state == initial_state),
            )
        node = nodes[nid]
        if event not in node.events_handled:
            node.events_handled.append(event)

        for action in tr.iter():
            tag = _strip_ns(action.tag)
            if tag == "dialogstart":
                src = (action.attrib.get("src") or action.attrib.get("srcexpr") or "").strip("'\" ")
                if src:
                    raw_edges.append((nid, src, "dialogstart", f"on {event}: dialogstart"))
            elif tag == "createcall":
                dest = (action.attrib.get("dest") or "").strip("'\" ")
                if dest and dest not in node.transfers:
                    node.transfers.append(dest)
            elif tag == "assign":
                aname = (action.attrib.get("name") or "").lower()
                aexpr = (action.attrib.get("expr") or "").strip("'\" ")
                if aname in state_vars and aexpr and aexpr != state:
                    raw_edges.append((nid, f"#{aexpr}", "state_transition", f"on {event}"))
            elif tag in ("exit", "disconnect"):
                node.is_terminal = True

    if not seen_states and transitions:
        # Event-driven CCXML with no state attribute: model the document as one session node.
        nid = f"{doc_name}#__session__"
        node = FlowNode(
            node_id=nid,
            doc_name=doc_name,
            local_id="__session__",
            node_type="ccxml_state",
            label=f"CCXML Session: {doc_name}",
            is_entry=True,
        )
        for tr in transitions:
            ev = (tr.attrib.get("event") or "*").strip()
            if ev not in node.events_handled:
                node.events_handled.append(ev)
            for action in tr.iter():
                tag = _strip_ns(action.tag)
                if tag == "dialogstart":
                    src = (action.attrib.get("src") or action.attrib.get("srcexpr") or "").strip("'\" ")
                    if src:
                        raw_edges.append((nid, src, "dialogstart", f"on {ev}: dialogstart"))
                elif tag == "createcall":
                    dest = (action.attrib.get("dest") or action.attrib.get("destexpr") or "").strip("'\" ")
                    if dest and dest not in node.transfers:
                        node.transfers.append(dest)
                elif tag in ("exit", "disconnect"):
                    node.is_terminal = True
        nodes[nid] = node
        seen_states.append("__session__")
        initial_state = "__session__"

    doc_level_events[doc_name] = doc_events
    entry_nid = f"{doc_name}#{initial_state}"
    if entry_nid in nodes:
        nodes[entry_nid].is_entry = True
        doc_entry_map[doc_name] = entry_nid
    elif seen_states:
        first_nid = f"{doc_name}#{seen_states[0]}"
        nodes[first_nid].is_entry = True
        doc_entry_map[doc_name] = first_nid


def _parse_vxml_doc(
    doc_name: str,
    root: ET.Element,
    nodes: dict[str, FlowNode],
    raw_edges: list[tuple[str, str, str, str]],
    doc_entry_map: dict[str, str],
    doc_level_events: dict[str, set[str]],
    application_refs: dict[str, str],
) -> None:
    """Parse a VoiceXML document into form/menu nodes, DTMF choices, prompts, fetches, and handlers."""
    doc_events: set[str] = set()
    for child in root:
        ctag = _strip_ns(child.tag)
        if ctag in ("noinput", "nomatch", "error"):
            doc_events.add(ctag)
        elif ctag == "catch":
            ev = (child.attrib.get("event") or "").strip()
            if ev:
                doc_events.add(ev)
    doc_level_events[doc_name] = doc_events
    app_ref = (root.attrib.get("application") or "").strip()
    if app_ref:
        application_refs[doc_name] = app_ref.split("#")[0].lstrip("./")

    first_dialog_nid: str | None = None
    for child in root:
        ctag = _strip_ns(child.tag)
        if ctag not in ("form", "menu"):
            continue
        local_id = (child.attrib.get("id") or f"{ctag}_{len(nodes)}").strip()
        nid = f"{doc_name}#{local_id}"
        if first_dialog_nid is None:
            first_dialog_nid = nid

        node = FlowNode(
            node_id=nid,
            doc_name=doc_name,
            local_id=local_id,
            node_type=f"vxml_{ctag}",
            label=f"{'Menu' if ctag == 'menu' else 'Form'}: {local_id}",
        )
        nodes[nid] = node

        for elem in child.iter():
            etag = _strip_ns(elem.tag)
            if etag == "prompt":
                txt = _clean_text(elem)
                if txt and txt not in node.prompts:
                    node.prompts.append(txt[:160])
            elif etag == "choice":
                dtmf = (elem.attrib.get("dtmf") or "").strip()
                nxt = (elem.attrib.get("next") or "").strip()
                if not nxt and elem.attrib.get("expr"):
                    cand = (elem.attrib.get("expr") or "").strip()
                    if _is_dynamic_target(cand):
                        node.dynamic_targets.append(cand)
                    else:
                        nxt = cand.strip("'\"")
                label = _clean_text(elem) or f"DTMF {dtmf}"
                node.dtmf_choices.append({"dtmf": dtmf, "label": label, "next": nxt})
                if nxt:
                    raw_edges.append((nid, nxt, "dtmf_choice", f"DTMF {dtmf}: {label}"))
            elif etag == "grammar":
                gsrc = elem.attrib.get("src") or elem.attrib.get("type") or _clean_text(elem)[:60]
                if gsrc and gsrc not in node.grammars:
                    node.grammars.append(gsrc)
            elif etag == "goto":
                nxt = (elem.attrib.get("next") or elem.attrib.get("expr") or "").strip()
                if nxt:
                    if _is_external_target(nxt):
                        if nxt not in node.external_fetches:
                            node.external_fetches.append(nxt)
                    elif _is_dynamic_target(nxt):
                        node.dynamic_targets.append(nxt)
                    else:
                        raw_edges.append((nid, nxt, "goto", "goto"))
            elif etag == "subdialog":
                src = (elem.attrib.get("src") or "").strip()
                if src:
                    if src.startswith("http://") or src.startswith("https://"):
                        if src not in node.external_fetches:
                            node.external_fetches.append(src)
                    else:
                        raw_edges.append((nid, src, "subdialog", f"subdialog {elem.attrib.get('name', '')}".strip()))
            elif etag == "submit":
                nxt = (elem.attrib.get("next") or "").strip()
                if nxt:
                    if nxt.startswith("http://") or nxt.startswith("https://"):
                        if nxt not in node.external_fetches:
                            node.external_fetches.append(nxt)
                    else:
                        raw_edges.append((nid, nxt, "submit", "submit"))
            elif etag == "data":
                src = (elem.attrib.get("src") or "").strip()
                if src and src not in node.external_fetches:
                    node.external_fetches.append(src)
            elif etag == "transfer":
                dest = (elem.attrib.get("dest") or elem.attrib.get("destexpr") or "agent_queue").strip()
                if dest not in node.transfers:
                    node.transfers.append(dest)
                node.is_terminal = True
            elif etag in ("noinput", "nomatch", "error"):
                if etag not in node.events_handled:
                    node.events_handled.append(etag)
            elif etag == "catch":
                ev = (elem.attrib.get("event") or "").strip()
                if ev and ev not in node.events_handled:
                    node.events_handled.append(ev)
            elif etag in ("disconnect", "exit", "return"):
                node.is_terminal = True

    if first_dialog_nid:
        doc_entry_map[doc_name] = first_dialog_nid


def parse_ivr_app(app_id: str, documents: dict[str, str]) -> AppFlowGraph:
    """Parse a multi-document CCXML + VoiceXML app into a flow graph and detect static issues."""
    nodes: dict[str, FlowNode] = {}
    raw_edges: list[tuple[str, str, str, str]] = []
    doc_entry_map: dict[str, str] = {}
    doc_level_events: dict[str, set[str]] = {}
    doc_types: dict[str, str] = {}
    application_refs: dict[str, str] = {}

    sorted_doc_names = sorted(documents.keys())
    for doc_name in sorted_doc_names:
        xml_text = documents[doc_name]
        root = ET.fromstring(xml_text)
        root_tag = _strip_ns(root.tag)
        doc_types[doc_name] = root_tag
        if root_tag == "ccxml":
            _parse_ccxml_doc(doc_name, root, nodes, raw_edges, doc_entry_map, doc_level_events)
        elif root_tag == "vxml":
            _parse_vxml_doc(
                doc_name, root, nodes, raw_edges, doc_entry_map, doc_level_events, application_refs
            )

    # Determine app entry points: CCXML entry states if present, otherwise first VXML doc entry
    ccxml_entries = [
        doc_entry_map[d] for d in sorted_doc_names if doc_types.get(d) == "ccxml" and d in doc_entry_map
    ]
    if ccxml_entries:
        entry_nodes = ccxml_entries
    else:
        vxml_entries = [
            doc_entry_map[d] for d in sorted_doc_names if doc_types.get(d) == "vxml" and d in doc_entry_map
        ]
        entry_nodes = vxml_entries[:1]

    for en in entry_nodes:
        if en in nodes:
            nodes[en].is_entry = True

    # Resolve edges and flag BROKEN_DOCUMENT_LINK
    edges: list[FlowEdge] = []
    issues: list[FlowIssue] = []
    outgoing_map: dict[str, list[FlowEdge]] = {nid: [] for nid in nodes}
    seen_edges: set[tuple[str, str, str, str]] = set()

    for src_nid, raw_target, edge_type, label in raw_edges:
        src_doc = nodes[src_nid].doc_name
        tgt_doc, tgt_local = _normalize_target(src_doc, raw_target)
        if tgt_local == "__entry__":
            resolved_nid = doc_entry_map.get(tgt_doc)
        else:
            candidate = f"{tgt_doc}#{tgt_local}"
            resolved_nid = candidate if candidate in nodes else None

        if resolved_nid is None:
            target_display = f"{tgt_doc}#{tgt_local}" if tgt_local != "__entry__" else tgt_doc
            edge_key = (src_nid, target_display, edge_type, label)
            if edge_key not in seen_edges:
                seen_edges.add(edge_key)
                edge = FlowEdge(
                    source=src_nid,
                    target=target_display,
                    edge_type=edge_type,
                    label=label,
                    resolved=False,
                )
                edges.append(edge)
                outgoing_map[src_nid].append(edge)
            issues.append(
                FlowIssue(
                    issue_type="BROKEN_DOCUMENT_LINK",
                    severity="CRITICAL",
                    node_id=src_nid,
                    doc_name=src_doc,
                    message=f"Broken {edge_type} link from {src_nid} to missing target '{raw_target}'.",
                )
            )
        else:
            edge_key = (src_nid, resolved_nid, edge_type, label)
            if edge_key not in seen_edges:
                seen_edges.add(edge_key)
                edge = FlowEdge(
                    source=src_nid,
                    target=resolved_nid,
                    edge_type=edge_type,
                    label=label,
                    resolved=True,
                )
                edges.append(edge)
                outgoing_map[src_nid].append(edge)

    # Reachability BFS from entry_nodes -> flag UNREACHABLE_STATE
    visited: set[str] = set()
    queue: deque[str] = deque(entry_nodes)
    while queue:
        curr = queue.popleft()
        if curr in visited or curr not in nodes:
            continue
        visited.add(curr)
        for edge in outgoing_map.get(curr, []):
            if edge.resolved and edge.target not in visited:
                queue.append(edge.target)

    for nid, node in nodes.items():
        if nid not in visited:
            issues.append(
                FlowIssue(
                    issue_type="UNREACHABLE_STATE",
                    severity="WARN",
                    node_id=nid,
                    doc_name=node.doc_name,
                    message=f"Node '{nid}' ({node.node_type}) is unreachable from app entry points {entry_nodes}.",
                )
            )

    # Check handlers and dead-end branches per node
    for nid, node in nodes.items():
        doc_ev = set(doc_level_events.get(node.doc_name, set()))
        app_doc = application_refs.get(node.doc_name)
        if app_doc:
            doc_ev |= doc_level_events.get(app_doc, set())
        all_ev = set(node.events_handled) | doc_ev
        is_interactive = node.node_type == "vxml_menu" or bool(node.grammars)

        if is_interactive:
            if "noinput" not in all_ev:
                issues.append(
                    FlowIssue(
                        issue_type="MISSING_NOINPUT_HANDLER",
                        severity="WARN",
                        node_id=nid,
                        doc_name=node.doc_name,
                        message=f"Interactive node '{nid}' has no <noinput> handler locally or at document scope.",
                    )
                )
            if "nomatch" not in all_ev:
                issues.append(
                    FlowIssue(
                        issue_type="MISSING_NOMATCH_HANDLER",
                        severity="WARN",
                        node_id=nid,
                        doc_name=node.doc_name,
                        message=f"Interactive node '{nid}' has no <nomatch> handler locally or at document scope.",
                    )
                )

        # Missing error handler on nodes performing external fetches or CCXML transfers
        has_error_handler = any(
            e == "error" or e.startswith("error.") or e in ("connection.failed", "conference.error")
            for e in all_ev
        )
        if (node.external_fetches or (node.node_type == "ccxml_state" and node.transfers)) and not has_error_handler:
            issues.append(
                FlowIssue(
                    issue_type="MISSING_ERROR_HANDLER",
                    severity="CRITICAL",
                    node_id=nid,
                    doc_name=node.doc_name,
                    message=f"Node '{nid}' performs external fetch/transfer without an error or failure handler.",
                )
            )

        # Dead-end branch: non-terminal node with zero outgoing edges and no external fetch/transfer
        if not node.is_terminal and not outgoing_map.get(nid) and not node.transfers:
            issues.append(
                FlowIssue(
                    issue_type="DEAD_END_BRANCH",
                    severity="WARN",
                    node_id=nid,
                    doc_name=node.doc_name,
                    message=f"Node '{nid}' has no outgoing transitions and no <disconnect>/<exit>/<transfer>.",
                )
            )

    return AppFlowGraph(
        app_id=app_id,
        documents=sorted_doc_names,
        entry_nodes=entry_nodes,
        nodes=list(nodes.values()),
        edges=edges,
        issues=issues,
    )


def _mermaid_id(node_id: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in node_id)


def render_mermaid(graph: AppFlowGraph) -> str:
    """Render a deterministic Mermaid flowchart for the parsed IVR app graph."""
    lines = ["flowchart TD"]
    for node in graph.nodes:
        mid = _mermaid_id(node.node_id)
        safe_label = f"{node.local_id} ({node.doc_name})".replace('"', "'")
        if node.is_entry:
            lines.append(f'    {mid}(["ENTRY: {safe_label}"])')
        elif node.node_type == "vxml_menu":
            lines.append(f'    {mid}{{"{safe_label}"}}')
        elif node.is_terminal:
            lines.append(f'    {mid}(["{safe_label} [EXIT]"])')
        else:
            lines.append(f'    {mid}["{safe_label}"]')

    for edge in graph.edges:
        src = _mermaid_id(edge.source)
        tgt = _mermaid_id(edge.target)
        lbl = (edge.label or edge.edge_type).replace('"', "'")
        if not edge.resolved:
            lines.append(f'    {tgt}["MISSING: {edge.target}"]:::broken')
            lines.append(f'    {src} -. "{lbl} (BROKEN)" .-> {tgt}')
        else:
            lines.append(f'    {src} -->|"{lbl}"| {tgt}')

    if any(not e.resolved for e in graph.edges):
        lines.append("    classDef broken fill:#fee2e2,stroke:#dc2626,color:#991b1b;")

    return "\n".join(lines) + "\n"


def render_markdown(graph: AppFlowGraph) -> str:
    """Render a human-readable Markdown call-flow document from the parsed graph."""
    lines: list[str] = [
        f"# IVR Call Flow: `{graph.app_id}`",
        "",
    ]
    if graph.app_summary:
        lines.extend([graph.app_summary, ""])

    lines.extend([
        "## Overview",
        f"- **Documents ({len(graph.documents)}):** " + ", ".join(f"`{d}`" for d in graph.documents),
        "- **Entry points:** " + ", ".join(f"`{e}`" for e in graph.entry_nodes),
        f"- **Nodes:** {len(graph.nodes)} | **Edges:** {len(graph.edges)} | **Detected Issues:** {len(graph.issues)}",
        "",
        "## Flowchart",
        "",
        "```mermaid",
        render_mermaid(graph).rstrip(),
        "```",
        "",
        "## Steps & Branches",
        "",
    ])

    edges_by_src: dict[str, list[FlowEdge]] = {}
    for e in graph.edges:
        edges_by_src.setdefault(e.source, []).append(e)

    for node in graph.nodes:
        badges = []
        if node.is_entry:
            badges.append("ENTRY")
        if node.is_terminal:
            badges.append("TERMINAL")
        badge_str = f" [{' / '.join(badges)}]" if badges else ""
        lines.append(f"### `{node.node_id}` ({node.node_type}){badge_str}")
        if node.description:
            lines.append(f"{node.description}")
        if node.prompts:
            lines.append("- **Prompts:** " + " | ".join(f'"{p}"' for p in node.prompts))
        if node.dtmf_choices:
            choices_str = ", ".join(
                f"DTMF `{c['dtmf']}` -> `{c['next']}` ({c['label']})" for c in node.dtmf_choices
            )
            lines.append(f"- **DTMF Choices:** {choices_str}")
        if node.external_fetches:
            lines.append("- **External Fetches:** " + ", ".join(f"`{u}`" for u in node.external_fetches))
        if node.transfers:
            lines.append("- **Transfers:** " + ", ".join(f"`{t}`" for t in node.transfers))
        if node.events_handled:
            lines.append("- **Handlers:** " + ", ".join(f"`{e}`" for e in node.events_handled))
        outs = edges_by_src.get(node.node_id, [])
        if outs:
            out_str = "; ".join(
                f"`{e.edge_type}` -> `{e.target}` ({e.label or 'next'})"
                + (" **[BROKEN]**" if not e.resolved else "")
                for e in outs
            )
            lines.append(f"- **Outgoing:** {out_str}")
        lines.append("")

    lines.append("## Static Analysis Issues")
    lines.append("")
    if not graph.issues:
        lines.append("No static flow issues detected.")
    else:
        lines.append("| Severity | Issue Type | Node | Details |")
        lines.append("|---|---|---|---|")
        for iss in graph.issues:
            lines.append(f"| {iss.severity} | `{iss.issue_type}` | `{iss.node_id}` | {iss.message} |")
    lines.append("")
    return "\n".join(lines)
