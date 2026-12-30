#!/usr/bin/env python3
"""Messy synthetic traces for the fictional Northline Mobile services.

Separate from the other generators. Labels are written to ground_truth_labels.json
and frozen (hashed) before evaluation. 100% fictional.
"""
from __future__ import annotations

import hashlib
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

SEED = 771203
OUT = Path(__file__).resolve().parent / "traces"

APPS = {
    "northline-selfservice": {
        "entry": "session.ccxml#ringing",
        "menu": "selfservice_root.vxml#mainMenu",
        "fetch": "balance.vxml#balanceCheck",
        "url": "https://api.northline.example.invalid/v2/balance",
        "input": "recharge.vxml#rechargeStart",
        "transfer": "session.ccxml#queue_agent",
        "dest": "sip:care-queue@cc.northline.example.invalid",
    },
    "northline-sim-services": {
        "entry": "session.ccxml#new_call",
        "menu": "sim_root.vxml#simMenu",
        "fetch": "puk.vxml#pukLookup",
        "url": "https://api.northline.example.invalid/v2/sim/puk",
        "input": "identity.vxml#otpCheck",
        "transfer": "session.ccxml#swap_desk",
        "dest": "sip:sim-desk@cc.northline.example.invalid",
    },
    "northline-care": {
        "entry": "care_session.ccxml#start",
        "menu": "care_root.vxml#careMenu",
        "fetch": "complaint.vxml#complaintStatus",
        "url": "https://api.northline.example.invalid/v2/complaints/status",
        "input": "callback.vxml#callbackRequest",
        "transfer": "care_session.ccxml#complaint_queue",
        "dest": "sip:complaints@cc.northline.example.invalid",
    },
}

# (scenario, truth, count)
PLAN = [
    ("ok", "HEALTHY", 4),
    ("ok_retry_503_then_200", "HEALTHY", 2),
    ("ok_two_noinput", "HEALTHY", 2),
    ("c503", "SIP_TRUNK_CONGESTION_503", 3),
    ("c503_reason_header_only", "SIP_TRUNK_CONGESTION_503", 2),
    ("t408", "SIP_REQUEST_TIMEOUT_408", 3),
    ("t408_ooo", "SIP_REQUEST_TIMEOUT_408", 2),
    ("b486", "SIP_USER_BUSY_486", 3),
    ("b486_dup", "SIP_USER_BUSY_486", 2),
    ("rtp", "MEDIA_RTP_TIMEOUT", 3),
    ("rtp_raw", "MEDIA_RTP_TIMEOUT", 2),
    ("fetch", "VXML_BACKEND_FETCH_ERROR", 3),
    ("fetch_variant", "VXML_BACKEND_FETCH_ERROR", 2),
    ("dtmf", "DTMF_NOINPUT_LOOP", 3),
    ("dtmf_variant", "DTMF_NOINPUT_LOOP", 2),
    ("xfer", "CCXML_TRANSFER_FAILURE", 3),
    ("xfer_outbound_486", "CCXML_TRANSFER_FAILURE", 2),
]


def ts(base, s):
    return (base + timedelta(seconds=s)).isoformat().replace("+00:00", "Z")


def main():
    rng = random.Random(SEED)
    OUT.mkdir(parents=True, exist_ok=True)
    labels = {}
    i = 1
    for scenario, truth, count in PLAN:
        for _ in range(count):
            app = rng.choice(list(APPS))
            n = APPS[app]
            base = datetime(2026, 12, 28, rng.randint(7, 20), rng.randint(0, 59), rng.randint(0, 59), tzinfo=UTC)
            cid = f"nl-{i:03d}-{rng.randint(1000, 9999)}"
            t = {
                "call_id": cid,
                "ivr_service": app,
                "timestamp": ts(base, 0),
                "sbc_node": rng.choice(["sbc-nl-1.example.invalid", "sbc-nl-2.example.invalid"]),
                "trunk_group": rng.choice(["tg-nl-a", "tg-nl-b"]),
                "sip_events": [],
                "ccxml_events": [],
                "vxml_events": [],
                "rtp_stats": {"packets_sent": rng.randint(300, 900), "packets_received": rng.randint(300, 900), "packet_loss_pct": round(rng.uniform(0, 1.2), 2), "jitter_ms": 8.0, "inactivity_timeout_ms": 0, "media_timeout_teardown": False},
                "raw_log_lines": [],
            }
            conn = [
                {"ts": ts(base, 0), "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
                {"ts": ts(base, 1), "leg": "inbound", "method": "INVITE", "status_code": 200, "reason": "OK"},
            ]
            bye = {"ts": ts(base, 45), "leg": "inbound", "method": "BYE", "status_code": 200, "reason": "Normal Clearing"}
            node = n["entry"]
            if scenario == "ok":
                t["sip_events"] = conn + [bye]
                t["vxml_events"] = [{"ts": ts(base, 4), "event": "input_matched", "flow_node_id": n["menu"]}]
            elif scenario == "ok_retry_503_then_200":
                t["sip_events"] = [conn[0], {"ts": ts(base, 0.4), "leg": "inbound", "method": "INVITE", "status_code": 503, "reason": "Service Unavailable"}, conn[1], bye]
                t["raw_log_lines"] = [f"{ts(base, 0.4)} WARN first route 503, retried on secondary route, call completed"]
            elif scenario == "ok_two_noinput":
                t["sip_events"] = conn + [bye]
                t["vxml_events"] = [
                    {"ts": ts(base, 5), "event": "noinput", "flow_node_id": n["input"]},
                    {"ts": ts(base, 9), "event": "noinput", "flow_node_id": n["input"]},
                    {"ts": ts(base, 12), "event": "input_matched", "flow_node_id": n["input"]},
                ]
            elif scenario in ("c503", "c503_reason_header_only"):
                ev = {"ts": ts(base, 0.5), "leg": "inbound", "method": "INVITE", "status_code": 503, "reason": rng.choice(["Service Unavailable", "No circuit/channel available"])}
                if scenario == "c503_reason_header_only":
                    ev.pop("status_code")
                    ev["headers"] = {"Reason": 'Q.850;cause=34;text="no circuit available"'}
                    ev["status_code"] = "503"
                t["sip_events"] = [conn[0], ev]
                t["rtp_stats"] = {}
            elif scenario in ("t408", "t408_ooo"):
                ev = {"ts": ts(base, 32), "leg": "inbound", "method": "INVITE", "status_code": 408, "reason": "Request Timeout"}
                t["sip_events"] = [conn[0], ev]
                if scenario == "t408_ooo":
                    t["sip_events"] = [ev, {"ts": ts(base, 4), "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying (retransmission)"}, conn[0]]
                t["rtp_stats"] = {}
            elif scenario in ("b486", "b486_dup"):
                ev = {"ts": ts(base, 3), "leg": "inbound", "method": "INVITE", "status_code": 486, "reason": "Busy Here"}
                t["sip_events"] = [conn[0], ev] + ([dict(ev)] if scenario == "b486_dup" else [])
                t["rtp_stats"] = {}
            elif scenario in ("rtp", "rtp_raw"):
                t["sip_events"] = conn + [dict(bye, reason="Media Timeout")]
                node = n["menu"]
                if scenario == "rtp":
                    t["rtp_stats"].update({"packets_received": 0, "packet_loss_pct": 100.0, "inactivity_timeout_ms": 10000, "media_timeout_teardown": True})
                else:
                    t["rtp_stats"] = {}
                    t["raw_log_lines"] = [f"{ts(base, 15)} ERR media rtp timeout, no inbound packets for 10s, call={cid}"]
            elif scenario in ("fetch", "fetch_variant"):
                t["sip_events"] = conn + [dict(bye, reason="Dialog Error")]
                node = n["fetch"]
                ev = {"ts": ts(base, 8), "event": "error.badfetch", "http_status": rng.choice([500, 502, 503]), "url": n["url"], "latency_ms": 900, "flow_node_id": n["fetch"]}
                if scenario == "fetch_variant":
                    ev["event"] = "error.badfetch.http"
                t["vxml_events"] = [{"ts": ts(base, 3), "event": "input_matched", "flow_node_id": n["menu"]}, ev, {"ts": ts(base, 10), "event": "exit", "reason": "error.badfetch", "flow_node_id": n["fetch"]}]
            elif scenario in ("dtmf", "dtmf_variant"):
                t["sip_events"] = conn + [dict(bye, reason="Max Retries")]
                node = n["input"]
                name = "noinput" if scenario == "dtmf" else "noinput timeout"
                t["vxml_events"] = [{"ts": ts(base, 5 + 4 * k), "event": name, "flow_node_id": n["input"]} for k in range(3)]
                t["vxml_events"].append({"ts": ts(base, 20), "event": "exit", "reason": "max_noinput", "flow_node_id": n["input"]})
            elif scenario in ("xfer", "xfer_outbound_486"):
                code = 486 if scenario == "xfer_outbound_486" else rng.choice([480, 603])
                t["sip_events"] = conn + [{"ts": ts(base, 22), "leg": "outbound", "method": "INVITE", "status_code": code, "reason": "Transfer target failed"}, dict(bye, reason="Transfer Failed")]
                node = n["transfer"]
                t["ccxml_events"] = [
                    {"ts": ts(base, 20), "event": "createcall", "leg": "outbound", "flow_node_id": n["transfer"], "reason": n["dest"]},
                    {"ts": ts(base, 22), "event": "connection.failed", "leg": "outbound", "sip_code": code, "reason": "transfer failed", "flow_node_id": n["transfer"]},
                ]
            (OUT / f"{cid}.json").write_text(json.dumps(t, indent=2) + "\n", encoding="utf-8")
            labels[cid] = {"ground_truth_category": truth, "scenario": scenario, "ivr_service": app, "expected_flow_node_id": node}
            i += 1
    (OUT / "ground_truth_labels.json").write_text(json.dumps(labels, indent=2) + "\n", encoding="utf-8")
    print(len(labels))


if __name__ == "__main__":
    main()
