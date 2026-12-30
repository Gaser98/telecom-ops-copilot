#!/usr/bin/env python3
"""Generate labeled synthetic telecom SIP/CCXML/VoiceXML/RTP call traces for evaluation.

100% synthetic generic telecom data (RFC 5737 IPs, RFC 2606 domains, 555 numbers).
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

IVR_SERVICES = [
    "billing-ivr",
    "prepaid-recharge-ivr",
    "roaming-ivr",
    "enterprise-support-ivr",
]

SBC_NODES = [
    "sbc-east-01.example.net",
    "sbc-east-02.example.net",
    "sbc-west-01.example.net",
]

TRUNK_GROUPS = [
    "trunk-carrier-a",
    "trunk-carrier-b",
    "trunk-sip-core-01",
]

SERVICE_NODES: dict[str, dict[str, str]] = {
    "billing-ivr": {
        "entry": "entry.ccxml#init",
        "menu": "main_menu.vxml#main_menu",
        "fetch": "payment.vxml#pay_invoice",
        "fetch_url": "https://api.billing.example.com/v1/pay",
        "transfer": "entry.ccxml#transfer_agent",
        "transfer_dest": "sip:billing-queue@acd.example.net",
    },
    "prepaid-recharge-ivr": {
        "entry": "entry.ccxml#init",
        "menu": "recharge_menu.vxml#recharge_menu",
        "fetch": "voucher.vxml#redeem_pin",
        "fetch_url": "https://api.prepaid.example.com/v1/redeem",
        "transfer": "entry.ccxml#menu_dialog",
        "transfer_dest": "sip:prepaid-queue@acd.example.net",
    },
    "roaming-ivr": {
        "entry": "entry.ccxml#init",
        "menu": "roaming_main.vxml#roaming_menu",
        "fetch": "packs.vxml#activate_pack",
        "fetch_url": "https://api.roaming.example.com/v1/activate",
        "transfer": "entry.ccxml#transfer_roaming",
        "transfer_dest": "sip:roaming-desk@acd.example.net",
    },
    "enterprise-support-ivr": {
        "entry": "entry.ccxml#init",
        "menu": "support_menu.vxml#support_menu",
        "fetch": "ticket.vxml#ticket_lookup",
        "fetch_url": "https://api.support.example.com/v1/tickets",
        "transfer": "entry.ccxml#escalate_noc",
        "transfer_dest": "sip:noc-tier2@acd.example.net",
    },
}

CATEGORIES = [
    "HEALTHY",
    "SIP_TRUNK_CONGESTION_503",
    "SIP_REQUEST_TIMEOUT_408",
    "SIP_USER_BUSY_486",
    "MEDIA_RTP_TIMEOUT",
    "VXML_BACKEND_FETCH_ERROR",
    "DTMF_NOINPUT_LOOP",
    "CCXML_TRANSFER_FAILURE",
]


def _make_trace(idx: int, category: str, rng: random.Random) -> dict[str, Any]:
    # Create a realistic incident cluster on billing-ivr between 10:00 and 11:00 UTC
    if category in ("SIP_TRUNK_CONGESTION_503", "VXML_BACKEND_FETCH_ERROR") and rng.random() < 0.55:
        ivr_service = "billing-ivr"
        base_dt = datetime(2026, 12, 30, 10, 0, 0, tzinfo=UTC) + timedelta(
            seconds=rng.randint(0, 3599)
        )
        trunk = "trunk-carrier-a" if category == "SIP_TRUNK_CONGESTION_503" else rng.choice(TRUNK_GROUPS)
    else:
        ivr_service = rng.choice(IVR_SERVICES)
        base_dt = datetime(2026, 12, 30, 9, 0, 0, tzinfo=UTC) + timedelta(
            seconds=rng.randint(0, 4 * 3600 - 1)
        )
        trunk = rng.choice(TRUNK_GROUPS)

    sbc = rng.choice(SBC_NODES)
    smeta = SERVICE_NODES[ivr_service]
    call_id = f"call-{idx:04d}-{rng.randint(1000, 9999)}"
    ts0 = base_dt.isoformat().replace("+00:00", "Z")
    ts1 = (base_dt + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    ts2 = (base_dt + timedelta(seconds=4)).isoformat().replace("+00:00", "Z")
    ts3 = (base_dt + timedelta(seconds=12)).isoformat().replace("+00:00", "Z")
    src_ip = f"198.51.100.{rng.randint(10, 90)}"
    media_ip = f"203.0.113.{rng.randint(10, 50)}"

    trace: dict[str, Any] = {
        "call_id": call_id,
        "ivr_service": ivr_service,
        "timestamp": ts0,
        "sbc_node": sbc,
        "trunk_group": trunk,
        "caller_masked": f"+1-555-01{rng.randint(10, 99)}",
        "invite_setup_ms": rng.randint(120, 480),
        "sip_events": [],
        "ccxml_events": [],
        "vxml_events": [],
        "rtp_stats": {
            "packets_sent": rng.randint(400, 1200),
            "packets_received": rng.randint(395, 1190),
            "packet_loss_pct": round(rng.uniform(0.0, 1.2), 2),
            "jitter_ms": round(rng.uniform(2.0, 14.0), 1),
            "inactivity_timeout_ms": 0,
            "media_timeout_teardown": False,
        },
        "raw_log_lines": [],
    }

    if category == "HEALTHY":
        trace["sip_events"] = [
            {"ts": ts0, "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
            {"ts": ts1, "leg": "inbound", "method": "INVITE", "status_code": 200, "reason": "OK"},
            {"ts": ts3, "leg": "inbound", "method": "BYE", "status_code": 200, "reason": "Normal Clearing"},
        ]
        trace["ccxml_events"] = [
            {"ts": ts1, "event": "connection.connected", "state": "init", "flow_node_id": smeta["entry"]},
        ]
        # Add realistic benign 1-retry DTMF noise on ~30% of healthy calls
        vxml_evs: list[dict[str, Any]] = []
        if rng.random() < 0.30:
            vxml_evs.append({"ts": ts2, "event": "noinput", "flow_node_id": smeta["menu"], "detail": "attempt=1"})
        vxml_evs.extend([
            {"ts": ts2, "event": "input_matched", "flow_node_id": smeta["menu"], "detail": "dtmf=1"},
            {"ts": ts3, "event": "exit", "reason": "normal", "flow_node_id": smeta["menu"]},
        ])
        trace["vxml_events"] = vxml_evs
        trace["raw_log_lines"] = [
            f"{ts0} INFO {sbc} SIP INVITE {call_id} from {src_ip} via {trunk}",
            f"{ts3} INFO {sbc} Call {call_id} cleared normally (Q.850 cause 16)",
        ]

    elif category == "SIP_TRUNK_CONGESTION_503":
        retry_after = rng.choice([5, 10, 15, 30])
        trace["invite_setup_ms"] = rng.randint(60, 250)
        trace["sip_events"] = [
            {"ts": ts0, "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
            {
                "ts": ts1,
                "leg": "inbound",
                "method": "INVITE",
                "status_code": 503,
                "reason": "Service Unavailable - Trunk Group Capacity Exhausted",
                "retry_after": retry_after,
            },
        ]
        trace["rtp_stats"] = {
            "packets_sent": 0,
            "packets_received": 0,
            "packet_loss_pct": 0.0,
            "jitter_ms": 0.0,
            "inactivity_timeout_ms": 0,
            "media_timeout_teardown": False,
        }
        trace["flow_node_id"] = smeta["entry"]
        trace["raw_log_lines"] = [
            f"{ts0} INFO {sbc} SIP INVITE {call_id} trunk={trunk} src={src_ip}",
            f"{ts1} ERROR {sbc} SIP 503 Service Unavailable trunk={trunk} Retry-After={retry_after} active_channels=480/480",
        ]

    elif category == "SIP_REQUEST_TIMEOUT_408":
        trace["invite_setup_ms"] = rng.randint(8000, 32000)
        trace["sip_events"] = [
            {"ts": ts0, "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
            {
                "ts": ts3,
                "leg": "inbound",
                "method": "INVITE",
                "status_code": 408,
                "reason": "Request Timeout (SIP Timer B expired)",
            },
        ]
        trace["rtp_stats"] = {
            "packets_sent": 0,
            "packets_received": 0,
            "packet_loss_pct": 0.0,
            "jitter_ms": 0.0,
            "inactivity_timeout_ms": 0,
            "media_timeout_teardown": False,
        }
        trace["flow_node_id"] = smeta["entry"]
        trace["raw_log_lines"] = [
            f"{ts0} INFO {sbc} SIP INVITE {call_id} forwarded to media-peer {media_ip}:5060",
            f"{ts3} ERROR {sbc} SIP 408 Request Timeout on {call_id} - Timer B expired after 6 retransmissions",
        ]

    elif category == "SIP_USER_BUSY_486":
        trace["invite_setup_ms"] = rng.randint(90, 400)
        trace["sip_events"] = [
            {"ts": ts0, "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
            {"ts": ts1, "leg": "inbound", "method": "INVITE", "status_code": 180, "reason": "Ringing"},
            {"ts": ts2, "leg": "inbound", "method": "INVITE", "status_code": 486, "reason": "Busy Here"},
        ]
        trace["rtp_stats"] = {
            "packets_sent": 0,
            "packets_received": 0,
            "packet_loss_pct": 0.0,
            "jitter_ms": 0.0,
            "inactivity_timeout_ms": 0,
            "media_timeout_teardown": False,
        }
        trace["flow_node_id"] = smeta["entry"]
        trace["raw_log_lines"] = [
            f"{ts0} INFO {sbc} SIP INVITE {call_id} to {ivr_service} via {trunk}",
            f"{ts2} WARN {sbc} SIP 486 Busy Here on {call_id} (Q.850 cause 17 - hunt group saturated)",
        ]

    elif category == "MEDIA_RTP_TIMEOUT":
        one_way = rng.random() < 0.6
        trace["sip_events"] = [
            {"ts": ts0, "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
            {"ts": ts1, "leg": "inbound", "method": "INVITE", "status_code": 200, "reason": "OK"},
            {"ts": ts3, "leg": "inbound", "method": "BYE", "status_code": 200, "reason": "Media Timeout"},
        ]
        trace["ccxml_events"] = [
            {"ts": ts1, "event": "connection.connected", "state": "init", "flow_node_id": smeta["entry"]},
        ]
        trace["vxml_events"] = [
            {"ts": ts2, "event": "prompt_playing", "flow_node_id": smeta["menu"], "detail": "welcome_prompt"},
        ]
        trace["rtp_stats"] = {
            "packets_sent": rng.randint(250, 600),
            "packets_received": 0 if one_way else rng.randint(20, 60),
            "packet_loss_pct": 100.0 if one_way else round(rng.uniform(58.0, 88.0), 1),
            "jitter_ms": round(rng.uniform(45.0, 120.0), 1),
            "inactivity_timeout_ms": rng.choice([10000, 15000, 20000]),
            "media_timeout_teardown": True,
        }
        trace["raw_log_lines"] = [
            f"{ts1} INFO {sbc} RTP media anchored on {media_ip}:16420 (PCMU/8000)",
            f"{ts3} ERROR {sbc} RTP inactivity timeout ({trace['rtp_stats']['inactivity_timeout_ms']}ms) on {call_id}; sending BYE",
        ]

    elif category == "VXML_BACKEND_FETCH_ERROR":
        http_code = rng.choice([500, 502, 503, 504])
        lat = rng.randint(5200, 10500) if http_code == 504 else rng.randint(350, 2400)
        trace["sip_events"] = [
            {"ts": ts0, "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
            {"ts": ts1, "leg": "inbound", "method": "INVITE", "status_code": 200, "reason": "OK"},
            {"ts": ts3, "leg": "inbound", "method": "BYE", "status_code": 200, "reason": "Dialog Error"},
        ]
        trace["vxml_events"] = [
            {"ts": ts1, "event": "input_matched", "flow_node_id": smeta["menu"], "detail": "dtmf=2"},
            {
                "ts": ts2,
                "event": "error.badfetch",
                "http_status": http_code,
                "url": smeta["fetch_url"],
                "latency_ms": lat,
                "flow_node_id": smeta["fetch"],
                "detail": f"Upstream HTTP {http_code}",
            },
            {"ts": ts3, "event": "exit", "reason": "error.badfetch", "flow_node_id": smeta["fetch"]},
        ]
        trace["raw_log_lines"] = [
            f"{ts2} ERROR vxml-browser {call_id} error.badfetch GET/POST {smeta['fetch_url']} status={http_code} latency={lat}ms",
            f"{ts3} WARN vxml-browser {call_id} terminating dialog after backend fetch failure",
        ]

    elif category == "DTMF_NOINPUT_LOOP":
        err_ev = rng.choice(["noinput", "nomatch"])
        trace["sip_events"] = [
            {"ts": ts0, "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
            {"ts": ts1, "leg": "inbound", "method": "INVITE", "status_code": 200, "reason": "OK"},
            {"ts": ts3, "leg": "inbound", "method": "BYE", "status_code": 200, "reason": "Max Retries"},
        ]
        trace["vxml_events"] = [
            {"ts": ts1, "event": err_ev, "flow_node_id": smeta["menu"], "detail": "attempt=1"},
            {"ts": ts2, "event": err_ev, "flow_node_id": smeta["menu"], "detail": "attempt=2"},
            {"ts": ts2, "event": err_ev, "flow_node_id": smeta["menu"], "detail": "attempt=3"},
            {"ts": ts3, "event": "exit", "reason": f"max_{err_ev}", "flow_node_id": smeta["menu"]},
        ]
        trace["raw_log_lines"] = [
            f"{ts2} WARN vxml-browser {call_id} 3 consecutive {err_ev} events on {smeta['menu']} (RFC2833 payload=101)",
            f"{ts3} INFO vxml-browser {call_id} disconnecting caller after max_{err_ev} threshold",
        ]

    elif category == "CCXML_TRANSFER_FAILURE":
        out_code = rng.choice([480, 487, 603])
        trace["sip_events"] = [
            {"ts": ts0, "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
            {"ts": ts1, "leg": "inbound", "method": "INVITE", "status_code": 200, "reason": "OK"},
            {"ts": ts2, "leg": "outbound", "method": "INVITE", "status_code": out_code, "reason": "Transfer Target Failed"},
            {"ts": ts3, "leg": "inbound", "method": "BYE", "status_code": 200, "reason": "Transfer Failed"},
        ]
        trace["ccxml_events"] = [
            {"ts": ts1, "event": "connection.connected", "state": "init", "flow_node_id": smeta["entry"]},
            {"ts": ts2, "event": "createcall", "leg": "outbound", "reason": smeta["transfer_dest"], "flow_node_id": smeta["transfer"]},
            {
                "ts": ts2,
                "event": "connection.failed",
                "leg": "outbound",
                "sip_code": out_code,
                "reason": f"Outbound transfer to {smeta['transfer_dest']} failed",
                "flow_node_id": smeta["transfer"],
            },
        ]
        trace["raw_log_lines"] = [
            f"{ts2} INFO ccxml-engine {call_id} <createcall> dest={smeta['transfer_dest']}",
            f"{ts2} ERROR ccxml-engine {call_id} connection.failed sip_code={out_code} on transfer leg",
        ]

    return trace


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate labeled synthetic telecom call traces")
    parser.add_argument("--per-class", type=int, default=30, help="Calls per root-cause class (default: 30 -> 240 total)")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed for reproducibility")
    parser.add_argument("--out-dir", default="data/traces", help="Output directory")
    args = parser.parse_args()

    rng = random.Random(args.seed)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    labels: dict[str, dict[str, str]] = {}
    idx = 1
    for cat in CATEGORIES:
        for _ in range(args.per_class):
            trace = _make_trace(idx, cat, rng)
            call_id = trace["call_id"]
            (out_dir / f"{call_id}.json").write_text(json.dumps(trace, indent=2), encoding="utf-8")
            labels[call_id] = {
                "ground_truth_category": cat,
                "ivr_service": trace["ivr_service"],
                "timestamp": trace["timestamp"],
            }
            idx += 1

    (out_dir / "ground_truth_labels.json").write_text(json.dumps(labels, indent=2), encoding="utf-8")
    print(f"Generated {len(labels)} synthetic traces ({args.per_class} x {len(CATEGORIES)} classes) in {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
