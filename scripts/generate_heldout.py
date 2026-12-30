#!/usr/bin/env python3
"""Held-out, harder synthetic evaluation set (separate generator, separate seed).

This generator was written independently of scripts/generate_traces.py and
scripts/generate_ivr_apps.py. It emits messier call traces (vendor-style SIP
reason phrases, string status codes, missing/renamed fields, out-of-order and
retransmitted events, compound faults, ambiguous failures, healthy calls with
alarming-looking noise, unseen IVR app names and node ids) and three IVR apps in
a different CCXML/VoiceXML authoring style.

Ground truth is written next to the data and hashed into MANIFEST.sha256 so it
can be frozen before any evaluation run. 100% synthetic generic data.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

SEED = 20261231

APPS = ["account-mgmt-ivr", "tech-support-ivr", "loyalty-ivr"]
SBCS = ["edge-sbc-a.example.org", "edge-sbc-b.example.org"]
TRUNKS = ["tg-wholesale-7", "tg-access-3", "tg-peer-12"]

NODES = {
    "account-mgmt-ivr": {
        "entry": "controller.ccxml#idle",
        "menu": "account_menu.vxml#acctMenu",
        "fetch": "account_menu.vxml#balanceForm",
        "fetch_url": "https://svc.account.example.org/api/balance",
        "input": "pin_auth.vxml#pinEntry",
        "transfer": "controller.ccxml#xfer_agent",
        "transfer_dest": "sip:acct-agents@contact.example.org",
    },
    "tech-support-ivr": {
        "entry": "router.ccxml#start",
        "menu": "support_root.vxml#rootMenu",
        "fetch": "diag_chain.vxml#runDiag",
        "fetch_url": "https://svc.support.example.org/api/diagnostics",
        "input": "support_root.vxml#caseEntry",
        "transfer": "router.ccxml#to_tier2",
        "transfer_dest": "sip:tier2@contact.example.org",
    },
    "loyalty-ivr": {
        "entry": "loyalty_ctrl.ccxml#boot",
        "menu": "loyalty_top.vxml#topChoices",
        "fetch": "rewards.vxml#pointsLookup",
        "fetch_url": "https://svc.loyalty.example.org/api/points",
        "input": "rewards.vxml#memberId",
        "transfer": "loyalty_ctrl.ccxml#bridge_desk",
        "transfer_dest": "sip:loyalty-desk@contact.example.org",
    },
}

CLASSES = [
    "HEALTHY",
    "SIP_TRUNK_CONGESTION_503",
    "SIP_REQUEST_TIMEOUT_408",
    "SIP_USER_BUSY_486",
    "MEDIA_RTP_TIMEOUT",
    "VXML_BACKEND_FETCH_ERROR",
    "DTMF_NOINPUT_LOOP",
    "CCXML_TRANSFER_FAILURE",
]

# scenario -> (ground truth, difficulty tag, count)
SCENARIOS: list[tuple[str, str, str, int]] = [
    ("healthy_clean", "HEALTHY", "baseline", 6),
    ("healthy_recovered_503", "HEALTHY", "noisy_healthy", 4),
    ("healthy_two_noinput", "HEALTHY", "noisy_healthy", 4),
    ("healthy_bye_reason_timeout", "HEALTHY", "noisy_healthy", 3),
    ("healthy_transfer_ok_after_486", "HEALTHY", "noisy_healthy", 3),
    ("healthy_packet_loss_22", "HEALTHY", "ambiguous", 3),
    ("healthy_fetch_404_handled", "HEALTHY", "ambiguous", 3),
    ("healthy_alarm_text_in_prompt", "HEALTHY", "noisy_healthy", 4),
    ("c503_vendor_phrase", "SIP_TRUNK_CONGESTION_503", "vendor_variation", 8),
    ("c503_string_code_reason_header", "SIP_TRUNK_CONGESTION_503", "vendor_variation", 5),
    ("c503_raw_only", "SIP_TRUNK_CONGESTION_503", "missing_fields", 4),
    ("c503_with_earlier_486", "SIP_TRUNK_CONGESTION_503", "compound", 3),
    ("t408_vendor_phrase", "SIP_REQUEST_TIMEOUT_408", "vendor_variation", 7),
    ("t408_timer_text_only", "SIP_REQUEST_TIMEOUT_408", "vendor_variation", 5),
    ("t408_missing_leg", "SIP_REQUEST_TIMEOUT_408", "missing_fields", 4),
    ("t408_retransmissions_ooo", "SIP_REQUEST_TIMEOUT_408", "out_of_order", 4),
    ("b486_vendor_phrase", "SIP_USER_BUSY_486", "vendor_variation", 8),
    ("b486_q850_cause17", "SIP_USER_BUSY_486", "vendor_variation", 5),
    ("b600_busy_everywhere", "SIP_USER_BUSY_486", "ambiguous", 4),
    ("b486_duplicate_events", "SIP_USER_BUSY_486", "retransmission", 3),
    ("rtp_explicit_flag", "MEDIA_RTP_TIMEOUT", "baseline", 6),
    ("rtp_one_way_no_flag", "MEDIA_RTP_TIMEOUT", "missing_fields", 5),
    ("rtp_raw_only", "MEDIA_RTP_TIMEOUT", "missing_fields", 5),
    ("rtp_loss_38_jitter_high", "MEDIA_RTP_TIMEOUT", "ambiguous", 4),
    ("fetch_500_variant_event", "VXML_BACKEND_FETCH_ERROR", "vendor_variation", 6),
    ("fetch_raw_only", "VXML_BACKEND_FETCH_ERROR", "missing_fields", 5),
    ("fetch_timeout_no_status", "VXML_BACKEND_FETCH_ERROR", "vendor_variation", 4),
    ("fetch_then_dtmf_noise", "VXML_BACKEND_FETCH_ERROR", "compound", 3),
    ("fetch_404_fatal", "VXML_BACKEND_FETCH_ERROR", "ambiguous", 2),
    ("dtmf_three_noinput", "DTMF_NOINPUT_LOOP", "baseline", 7),
    ("dtmf_event_name_variants", "DTMF_NOINPUT_LOOP", "vendor_variation", 5),
    ("dtmf_raw_only", "DTMF_NOINPUT_LOOP", "missing_fields", 4),
    ("dtmf_two_noinput_then_max_exit", "DTMF_NOINPUT_LOOP", "ambiguous", 4),
    ("xfer_connection_failed", "CCXML_TRANSFER_FAILURE", "baseline", 7),
    ("xfer_event_name_variants", "CCXML_TRANSFER_FAILURE", "vendor_variation", 5),
    ("xfer_raw_only", "CCXML_TRANSFER_FAILURE", "missing_fields", 4),
    ("xfer_486_on_outbound_leg", "CCXML_TRANSFER_FAILURE", "compound", 4),
]


def _ts(base: datetime, sec: float) -> str:
    return (base + timedelta(seconds=sec)).isoformat().replace("+00:00", "Z")


def _mk(idx: int, scenario: str, rng: random.Random) -> dict[str, Any]:
    app = rng.choice(APPS)
    n = NODES[app]
    base = datetime(2026, 12, 29, rng.randint(6, 21), 0, 0, tzinfo=UTC) + timedelta(seconds=rng.randint(0, 3599))
    call_id = f"ho-{idx:04d}-{rng.randint(10000, 99999)}"
    sbc = rng.choice(SBCS)
    trunk = rng.choice(TRUNKS)
    t: dict[str, Any] = {
        "call_id": call_id,
        "ivr_service": app,
        "timestamp": _ts(base, 0),
        "sbc_node": sbc,
        "trunk_group": trunk,
        "caller_masked": f"+1-555-02{rng.randint(10, 99)}",
        "sip_events": [],
        "ccxml_events": [],
        "vxml_events": [],
        "rtp_stats": {
            "packets_sent": rng.randint(300, 1500),
            "packets_received": rng.randint(300, 1500),
            "packet_loss_pct": round(rng.uniform(0, 1.5), 2),
            "jitter_ms": round(rng.uniform(2, 15), 1),
            "inactivity_timeout_ms": 0,
            "media_timeout_teardown": False,
        },
        "raw_log_lines": [],
    }
    connected = [
        {"ts": _ts(base, 0), "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying"},
        {"ts": _ts(base, 0.4), "leg": "inbound", "method": "INVITE", "status_code": 183, "reason": "Session Progress"},
        {"ts": _ts(base, 1), "leg": "inbound", "method": "INVITE", "status_code": 200, "reason": "OK"},
    ]
    bye = {"ts": _ts(base, 40), "leg": "inbound", "method": "BYE", "status_code": 200, "reason": "Normal Clearing"}
    menu_ok = [
        {"ts": _ts(base, 3), "event": "input_matched", "flow_node_id": n["menu"], "detail": "dtmf=1"},
    ]
    fail_node = n["entry"]

    if scenario == "healthy_clean":
        t["sip_events"] = connected + [bye]
        t["vxml_events"] = menu_ok + [{"ts": _ts(base, 38), "event": "exit", "reason": "normal", "flow_node_id": n["menu"]}]
    elif scenario == "healthy_recovered_503":
        # first route attempt got 503, call was retried on alternate route and completed
        t["sip_events"] = [
            connected[0],
            {"ts": _ts(base, 0.3), "leg": "inbound", "method": "INVITE", "status_code": 503, "reason": "Service Unavailable", "route_attempt": 1},
            {"ts": _ts(base, 0.9), "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying (alternate route)"},
            connected[2],
            bye,
        ]
        t["vxml_events"] = menu_ok
        t["raw_log_lines"] = [f"{_ts(base, 0.3)} WARN {sbc} route 1 returned 503, rerouting {call_id} to backup route", f"{_ts(base, 1)} INFO {sbc} 200 OK on backup route"]
    elif scenario == "healthy_two_noinput":
        t["sip_events"] = connected + [bye]
        t["vxml_events"] = [
            {"ts": _ts(base, 5), "event": "noinput", "flow_node_id": n["input"], "detail": "attempt=1"},
            {"ts": _ts(base, 9), "event": "noinput", "flow_node_id": n["input"], "detail": "attempt=2"},
            {"ts": _ts(base, 13), "event": "input_matched", "flow_node_id": n["input"], "detail": "attempt=3 ok"},
            {"ts": _ts(base, 38), "event": "exit", "reason": "normal", "flow_node_id": n["menu"]},
        ]
    elif scenario == "healthy_bye_reason_timeout":
        t["sip_events"] = connected + [dict(bye, reason="Session Timeout - max call duration reached")]
        t["vxml_events"] = menu_ok
        t["raw_log_lines"] = [f"{_ts(base, 40)} INFO {sbc} {call_id} BYE reason=session-timer expiry after normal completion"]
    elif scenario == "healthy_transfer_ok_after_486":
        t["sip_events"] = connected + [
            {"ts": _ts(base, 20), "leg": "outbound", "method": "INVITE", "status_code": 486, "reason": "Busy Here"},
            {"ts": _ts(base, 24), "leg": "outbound", "method": "INVITE", "status_code": 200, "reason": "OK"},
            bye,
        ]
        t["ccxml_events"] = [
            {"ts": _ts(base, 19), "event": "createcall", "leg": "outbound", "flow_node_id": n["transfer"], "reason": n["transfer_dest"]},
            {"ts": _ts(base, 20), "event": "connection.failed", "leg": "outbound", "sip_code": 486, "reason": "agent 1 busy, trying next agent", "flow_node_id": n["transfer"]},
            {"ts": _ts(base, 24), "event": "connection.connected", "leg": "outbound", "flow_node_id": n["transfer"], "reason": "agent 2 answered"},
        ]
    elif scenario == "healthy_packet_loss_22":
        t["sip_events"] = connected + [bye]
        t["vxml_events"] = menu_ok
        t["rtp_stats"].update({"packet_loss_pct": round(rng.uniform(18, 26), 1), "jitter_ms": round(rng.uniform(30, 45), 1)})
        t["raw_log_lines"] = [f"{_ts(base, 30)} WARN media {call_id} elevated packet loss, caller completed the flow"]
    elif scenario == "healthy_fetch_404_handled":
        t["sip_events"] = connected + [bye]
        t["vxml_events"] = menu_ok + [
            {"ts": _ts(base, 8), "event": "fetch_complete", "http_status": 404, "url": n["fetch_url"] + "/promo-banner", "latency_ms": 120, "flow_node_id": n["menu"], "detail": "optional promo audio missing, default prompt played"},
        ]
    elif scenario == "healthy_alarm_text_in_prompt":
        t["sip_events"] = connected + [bye]
        t["vxml_events"] = menu_ok + [
            {"ts": _ts(base, 6), "event": "prompt_playing", "flow_node_id": n["menu"], "detail": "prompt text: 'If you are calling about a service outage or timeout, press 3'"},
        ]
        t["raw_log_lines"] = [f"{_ts(base, 6)} INFO vxml {call_id} playing prompt mentioning outage and timeout options"]
    elif scenario in ("c503_vendor_phrase", "c503_string_code_reason_header", "c503_raw_only", "c503_with_earlier_486"):
        phrase = rng.choice(["Service Unavailable", "No circuit available (trunk group full)", "Network out of order", "Gateway capacity exceeded"])
        ev = {"ts": _ts(base, 0.6), "leg": "inbound", "method": "INVITE", "status_code": 503, "reason": phrase}
        t["sip_events"] = [connected[0], ev]
        if scenario == "c503_string_code_reason_header":
            ev["status_code"] = "503"
            ev["reason"] = "Service Unavailable"
            ev["headers"] = {"Reason": 'Q.850;cause=42;text="Switching equipment congestion"', "Retry-After": "20"}
        if scenario == "c503_with_earlier_486":
            t["sip_events"] = [connected[0], {"ts": _ts(base, 0.2), "leg": "inbound", "method": "INVITE", "status_code": 486, "reason": "Busy Here (route 1)"}, dict(ev, reason="Service Unavailable (route 2, final)")]
        if scenario == "c503_raw_only":
            t["sip_events"] = []
            t["raw_log_lines"] = [
                f"{_ts(base, 0)} INFO {sbc} INVITE {call_id} trunk={trunk}",
                f"{_ts(base, 0.6)} ERR {sbc} SIP/2.0 503 {phrase} call={call_id} Retry-After: 10",
            ]
        t["rtp_stats"] = {}
    elif scenario in ("t408_vendor_phrase", "t408_timer_text_only", "t408_missing_leg", "t408_retransmissions_ooo"):
        phrase = rng.choice(["Request Timeout", "Request Timeout - no response from upstream", "Recovery on timer expiry"])
        ev = {"ts": _ts(base, 32), "leg": "inbound", "method": "INVITE", "status_code": 408, "reason": phrase}
        t["sip_events"] = [connected[0], ev]
        if scenario == "t408_timer_text_only":
            ev.pop("status_code")
            ev["reason"] = "Timer B expired, no final response from peer"
        if scenario == "t408_missing_leg":
            ev.pop("leg")
        if scenario == "t408_retransmissions_ooo":
            retr = [{"ts": _ts(base, s), "leg": "inbound", "method": "INVITE", "status_code": 100, "reason": "Trying (retransmission)"} for s in (1, 3, 7, 15)]
            t["sip_events"] = [ev] + list(reversed(retr)) + [connected[0]]
        t["rtp_stats"] = {}
    elif scenario in ("b486_vendor_phrase", "b486_q850_cause17", "b600_busy_everywhere", "b486_duplicate_events"):
        ev = {"ts": _ts(base, 3), "leg": "inbound", "method": "INVITE", "status_code": 486, "reason": rng.choice(["Busy Here", "User busy", "Busy here - queue full"])}
        t["sip_events"] = [connected[0], {"ts": _ts(base, 1), "leg": "inbound", "method": "INVITE", "status_code": 180, "reason": "Ringing"}, ev]
        if scenario == "b486_q850_cause17":
            ev.pop("status_code")
            ev["reason"] = "Released"
            ev["headers"] = {"Reason": 'Q.850;cause=17;text="User busy"'}
        if scenario == "b600_busy_everywhere":
            ev["status_code"] = 600
            ev["reason"] = "Busy Everywhere"
        if scenario == "b486_duplicate_events":
            t["sip_events"] = t["sip_events"] + [dict(ev), dict(ev)]
        t["rtp_stats"] = {}
    elif scenario in ("rtp_explicit_flag", "rtp_one_way_no_flag", "rtp_raw_only", "rtp_loss_38_jitter_high"):
        t["sip_events"] = connected + [dict(bye, reason="Media Timeout")]
        t["vxml_events"] = [{"ts": _ts(base, 3), "event": "prompt_playing", "flow_node_id": n["menu"], "detail": "welcome"}]
        fail_node = n["menu"]
        if scenario == "rtp_explicit_flag":
            t["rtp_stats"].update({"packets_received": 0, "packet_loss_pct": 100.0, "inactivity_timeout_ms": 12000, "media_timeout_teardown": True})
        elif scenario == "rtp_one_way_no_flag":
            t["rtp_stats"] = {"packets_sent": rng.randint(300, 700), "packets_received": 0, "jitter_ms": 0.0}
        elif scenario == "rtp_raw_only":
            t["rtp_stats"] = {}
            t["raw_log_lines"] = [
                f"{_ts(base, 2)} INFO media {call_id} RTP started tx=0 rx=0",
                f"{_ts(base, 14)} ERR media {call_id} RTP inactivity timeout: no packets received for 10000 ms (one-way audio), tearing down",
            ]
        else:
            t["rtp_stats"] = {"packets_sent": 800, "packets_received": 496, "packet_loss_pct": round(rng.uniform(35, 41), 1), "jitter_ms": round(rng.uniform(80, 130), 1), "inactivity_timeout_ms": 0}
            t["raw_log_lines"] = [f"{_ts(base, 30)} ERR media {call_id} call dropped by caller after severe audio breakup; MOS 1.6"]
    elif scenario in ("fetch_500_variant_event", "fetch_raw_only", "fetch_timeout_no_status", "fetch_then_dtmf_noise", "fetch_404_fatal"):
        t["sip_events"] = connected + [dict(bye, reason="Dialog Error")]
        fail_node = n["fetch"]
        code = rng.choice([500, 502, 503])
        ev = {"ts": _ts(base, 9), "event": "error.badfetch", "http_status": code, "url": n["fetch_url"], "latency_ms": rng.randint(300, 3000), "flow_node_id": n["fetch"]}
        t["vxml_events"] = menu_ok + [ev, {"ts": _ts(base, 12), "event": "exit", "reason": "error.badfetch", "flow_node_id": n["fetch"]}]
        if scenario == "fetch_500_variant_event":
            ev["event"] = rng.choice(["error.badfetch.http", "fetch.error", "document.fetch_failed"])
        if scenario == "fetch_timeout_no_status":
            ev["event"] = "fetch_timeout"
            ev.pop("http_status")
            ev["latency_ms"] = rng.choice([3200, 4100, 4800])
            t["vxml_events"][-1]["reason"] = "fetch_timeout"
        if scenario == "fetch_then_dtmf_noise":
            t["vxml_events"] = [
                {"ts": _ts(base, 4), "event": "noinput", "flow_node_id": n["menu"]},
                {"ts": _ts(base, 6), "event": "nomatch", "flow_node_id": n["menu"]},
            ] + t["vxml_events"]
        if scenario == "fetch_404_fatal":
            ev["http_status"] = 404
            ev["detail"] = "application document not found, dialog aborted"
        if scenario == "fetch_raw_only":
            t["vxml_events"] = []
            t["raw_log_lines"] = [
                f"{_ts(base, 9)} ERROR voicebrowser {call_id} error.badfetch uri={n['fetch_url']} HTTP {code}",
                f"{_ts(base, 12)} WARN voicebrowser {call_id} dialog aborted (badfetch)",
            ]
    elif scenario in ("dtmf_three_noinput", "dtmf_event_name_variants", "dtmf_raw_only", "dtmf_two_noinput_then_max_exit"):
        t["sip_events"] = connected + [dict(bye, reason="Max Retries")]
        fail_node = n["input"]
        name = "noinput"
        if scenario == "dtmf_event_name_variants":
            name = rng.choice(["noinput timeout", "NoInput", "dtmf.noinput"])
        cnt = 2 if scenario == "dtmf_two_noinput_then_max_exit" else 3
        t["vxml_events"] = [{"ts": _ts(base, 5 + 4 * i), "event": name, "flow_node_id": n["input"], "detail": f"attempt={i + 1}"} for i in range(cnt)]
        t["vxml_events"].append({"ts": _ts(base, 25), "event": "exit", "reason": "max_noinput", "flow_node_id": n["input"]})
        if scenario == "dtmf_two_noinput_then_max_exit":
            t["raw_log_lines"] = [f"{_ts(base, 12)} WARN vxml {call_id} third input attempt missing from event log (log rotation)"]
        if scenario == "dtmf_raw_only":
            t["vxml_events"] = []
            t["raw_log_lines"] = [
                f"{_ts(base, 5)} WARN vxml {call_id} noinput attempt=1 node={n['input']}",
                f"{_ts(base, 9)} WARN vxml {call_id} noinput attempt=2 node={n['input']}",
                f"{_ts(base, 13)} WARN vxml {call_id} noinput attempt=3 node={n['input']}",
                f"{_ts(base, 25)} INFO vxml {call_id} exit reason=max_noinput",
            ]
    elif scenario in ("xfer_connection_failed", "xfer_event_name_variants", "xfer_raw_only", "xfer_486_on_outbound_leg"):
        code = rng.choice([480, 487, 603, 500])
        t["sip_events"] = connected + [
            {"ts": _ts(base, 22), "leg": "outbound", "method": "INVITE", "status_code": code, "reason": "Transfer Target Failed"},
            dict(bye, reason="Transfer Failed"),
        ]
        fail_node = n["transfer"]
        t["ccxml_events"] = [
            {"ts": _ts(base, 20), "event": "createcall", "leg": "outbound", "flow_node_id": n["transfer"], "reason": n["transfer_dest"]},
            {"ts": _ts(base, 22), "event": "connection.failed", "leg": "outbound", "sip_code": code, "reason": f"transfer to {n['transfer_dest']} failed", "flow_node_id": n["transfer"]},
        ]
        if scenario == "xfer_event_name_variants":
            t["ccxml_events"][1]["event"] = rng.choice(["connection.failed.unknown", "transfer.failed.busy", "dialog.transfer.failed"])
        if scenario == "xfer_486_on_outbound_leg":
            t["sip_events"][3]["status_code"] = 486
            t["ccxml_events"][1]["sip_code"] = 486
            t["ccxml_events"][1]["reason"] = f"transfer to {n['transfer_dest']} failed: 486 Busy Here (all agents busy, overflow disabled)"
        if scenario == "xfer_raw_only":
            t["ccxml_events"] = []
            t["sip_events"] = connected + [dict(bye, reason="Transfer Failed")]
            t["raw_log_lines"] = [
                f"{_ts(base, 20)} INFO ccxml {call_id} createcall dest={n['transfer_dest']}",
                f"{_ts(base, 22)} ERROR ccxml {call_id} connection.failed on outbound transfer leg sip={code}",
            ]
    t["expected_flow_node_id"] = fail_node
    return t


# ---------------------------------------------------------------------------
# Held-out IVR apps in a different authoring style
# ---------------------------------------------------------------------------

def build_apps() -> tuple[dict[str, dict[str, str]], dict[str, Any]]:
    apps: dict[str, dict[str, str]] = {}
    gt: dict[str, Any] = {}

    # APP A: account-mgmt-ivr. CCXML states declared via statevariable attribute,
    # dialogstart with srcexpr literal, <send> transitions. VXML uses <subdialog>
    # chains, <goto expr>, <field> inside <form>, document-level handlers in a
    # <catch> with event lists, inline <script>.
    apps["account-mgmt-ivr"] = {
        "controller.ccxml": """<?xml version="1.0"?>
<ccxml version="1.0" xmlns="http://www.w3.org/2002/09/ccxml">
  <var name="session_state" expr="'idle'"/>
  <eventprocessor statevariable="session_state">
    <transition state="idle" event="connection.alerting">
      <accept/>
      <assign name="session_state" expr="'serving'"/>
    </transition>
    <transition state="serving" event="connection.connected">
      <dialogstart srcexpr="'account_menu.vxml'"/>
    </transition>
    <transition state="serving" event="dialog.exit">
      <if cond="event$.values.action == 'agent'">
        <assign name="session_state" expr="'xfer_agent'"/>
        <send targettype="'ccxml'" target="session.id" data="'transfer.go'"/>
      <else/>
        <exit/>
      </if>
    </transition>
    <transition state="xfer_agent" event="transfer.go">
      <createcall dest="'sip:acct-agents@contact.example.org'"/>
    </transition>
    <transition state="xfer_agent" event="connection.connected">
      <join id1="evt.connid" id2="session.connid"/>
    </transition>
    <transition state="xfer_agent" event="connection.disconnected">
      <exit/>
    </transition>
    <transition state="*" event="error.*">
      <exit/>
    </transition>
  </eventprocessor>
</ccxml>
""",
        "account_menu.vxml": """<?xml version="1.0"?>
<vxml version="2.1" xml:lang="en-US">
  <property name="timeout" value="5s"/>
  <catch event="noinput nomatch" count="1">
    <reprompt/>
  </catch>
  <script><![CDATA[
    var nextDoc = 'pin_auth.vxml';
    function route(x) { return nextDoc + '#pinEntry'; }
  ]]></script>
  <menu id="acctMenu">
    <prompt>Account management. Press 1 for balance, 2 to change your PIN, 3 for recent payments.</prompt>
    <choice dtmf="1" next="#balanceForm"/>
    <choice dtmf="2" expr="route(2)"/>
    <choice dtmf="3" next="payments_history.vxml#listPayments"/>
  </menu>
  <form id="balanceForm">
    <subdialog name="auth" src="pin_auth.vxml#pinEntry"/>
    <block>
      <data src="https://svc.account.example.org/api/balance"/>
      <prompt>Your balance has been read out.</prompt>
      <goto next="#acctMenu"/>
    </block>
    <catch event="error.badfetch">
      <prompt>Balance service unavailable.</prompt>
      <exit/>
    </catch>
  </form>
</vxml>
""",
        "pin_auth.vxml": """<?xml version="1.0"?>
<vxml version="2.1">
  <form id="pinEntry">
    <field name="pin" type="digits?length=4">
      <prompt>Please enter your four digit PIN.</prompt>
      <noinput>Please enter your PIN. <reprompt/></noinput>
      <nomatch>Digits only please. <reprompt/></nomatch>
      <filled>
        <if cond="pin.length == 4">
          <return namelist="pin"/>
        <else/>
          <clear namelist="pin"/>
        </if>
      </filled>
    </field>
  </form>
  <form id="pinLocked">
    <block>
      <prompt>Your PIN is locked. Goodbye.</prompt>
      <disconnect/>
    </block>
  </form>
</vxml>
""",
    }
    gt["account-mgmt-ivr"] = {
        "nodes": [
            "controller.ccxml#idle",
            "controller.ccxml#serving",
            "controller.ccxml#xfer_agent",
            "account_menu.vxml#acctMenu",
            "account_menu.vxml#balanceForm",
            "pin_auth.vxml#pinEntry",
            "pin_auth.vxml#pinLocked",
        ],
        "edges": [
            ["controller.ccxml#idle", "controller.ccxml#serving", "state_transition"],
            ["controller.ccxml#serving", "account_menu.vxml#acctMenu", "dialogstart"],
            ["controller.ccxml#serving", "controller.ccxml#xfer_agent", "state_transition"],
            ["account_menu.vxml#acctMenu", "account_menu.vxml#balanceForm", "dtmf_choice"],
            ["account_menu.vxml#acctMenu", "pin_auth.vxml#pinEntry", "dtmf_choice"],
            ["account_menu.vxml#acctMenu", "payments_history.vxml#listPayments", "dtmf_choice"],
            ["account_menu.vxml#balanceForm", "pin_auth.vxml#pinEntry", "subdialog"],
            ["account_menu.vxml#balanceForm", "account_menu.vxml#acctMenu", "goto"],
        ],
        "issues": [
            ["MISSING_ERROR_HANDLER", "controller.ccxml#xfer_agent"],
            ["BROKEN_DOCUMENT_LINK", "account_menu.vxml#acctMenu"],
            ["UNREACHABLE_STATE", "pin_auth.vxml#pinLocked"],
        ],
        "notes": "DTMF 2 uses <choice expr> computed by inline script to pin_auth.vxml#pinEntry; DTMF 3 points to missing payments_history.vxml; xfer_agent has createcall but no connection.failed handler (error.* is a different state); pinLocked unreachable.",
    }

    # APP B: tech-support-ivr. Subdialog chain across three docs, <goto expr> with
    # string concatenation, form-level grammar, handlers attached to fields.
    apps["tech-support-ivr"] = {
        "router.ccxml": """<?xml version="1.0"?>
<ccxml version="1.0">
  <var name="currentstate" expr="'start'"/>
  <eventprocessor statevariable="currentstate">
    <transition state="start" event="connection.alerting"><accept/><assign name="currentstate" expr="'dialog'"/></transition>
    <transition state="dialog" event="connection.connected"><dialogstart src="support_root.vxml"/></transition>
    <transition state="dialog" event="dialog.exit"><assign name="currentstate" expr="'to_tier2'"/></transition>
    <transition state="to_tier2" event="connection.progressing"><createcall dest="'sip:tier2@contact.example.org'"/></transition>
    <transition state="to_tier2" event="connection.failed"><exit/></transition>
    <transition state="to_tier2" event="connection.disconnected"><exit/></transition>
  </eventprocessor>
</ccxml>
""",
        "support_root.vxml": """<?xml version="1.0"?>
<vxml version="2.1">
  <var name="lang" expr="'en'"/>
  <menu id="rootMenu">
    <prompt>Technical support. Press 1 to run a line diagnostic, 2 to enter a case number, 0 for an agent.</prompt>
    <choice dtmf="1" next="diag_chain.vxml"/>
    <choice dtmf="2" next="#caseEntry"/>
    <choice dtmf="0" next="#toAgent"/>
    <noinput><reprompt/></noinput>
    <nomatch><reprompt/></nomatch>
  </menu>
  <form id="caseEntry">
    <field name="caseId" type="digits?length=8">
      <prompt>Enter your case number.</prompt>
      <filled>
        <goto expr="'case_status.vxml#status_' + caseId.substr(0, 1)"/>
      </filled>
    </field>
  </form>
  <form id="toAgent">
    <block><prompt>Hold while we connect you.</prompt><exit/></block>
  </form>
</vxml>
""",
        "diag_chain.vxml": """<?xml version="1.0"?>
<vxml version="2.1">
  <form id="runDiag">
    <subdialog name="line" src="line_test.vxml#lineTest"/>
    <block>
      <data src="https://svc.support.example.org/api/diagnostics"/>
      <goto next="#diagResult"/>
    </block>
  </form>
  <form id="diagResult">
    <block><prompt>Diagnostics complete.</prompt><disconnect/></block>
  </form>
</vxml>
""",
        "line_test.vxml": """<?xml version="1.0"?>
<vxml version="2.1">
  <form id="lineTest">
    <block><prompt>Testing your line now.</prompt><return/></block>
  </form>
</vxml>
""",
    }
    gt["tech-support-ivr"] = {
        "nodes": [
            "router.ccxml#start",
            "router.ccxml#dialog",
            "router.ccxml#to_tier2",
            "support_root.vxml#rootMenu",
            "support_root.vxml#caseEntry",
            "support_root.vxml#toAgent",
            "diag_chain.vxml#runDiag",
            "diag_chain.vxml#diagResult",
            "line_test.vxml#lineTest",
        ],
        "edges": [
            ["router.ccxml#start", "router.ccxml#dialog", "state_transition"],
            ["router.ccxml#dialog", "support_root.vxml#rootMenu", "dialogstart"],
            ["router.ccxml#dialog", "router.ccxml#to_tier2", "state_transition"],
            ["support_root.vxml#rootMenu", "diag_chain.vxml#runDiag", "dtmf_choice"],
            ["support_root.vxml#rootMenu", "support_root.vxml#caseEntry", "dtmf_choice"],
            ["support_root.vxml#rootMenu", "support_root.vxml#toAgent", "dtmf_choice"],
            ["diag_chain.vxml#runDiag", "line_test.vxml#lineTest", "subdialog"],
            ["diag_chain.vxml#runDiag", "diag_chain.vxml#diagResult", "goto"],
        ],
        "issues": [
            ["MISSING_NOINPUT_HANDLER", "support_root.vxml#caseEntry"],
            ["MISSING_NOMATCH_HANDLER", "support_root.vxml#caseEntry"],
            ["MISSING_ERROR_HANDLER", "diag_chain.vxml#runDiag"],
        ],
        "notes": "caseEntry is an input form (field type=digits) without noinput/nomatch; its <goto expr> is computed and left as an unresolved dynamic target (not counted as an edge). runDiag fetches diagnostics without an error handler. Choice to diag_chain.vxml (no fragment) enters runDiag.",
    }

    # APP C: loyalty-ivr. Namespaced VXML, <link> for global DTMF, menu choices
    # via <enumerate>, submit to local doc, catch at form level with cond.
    apps["loyalty-ivr"] = {
        "loyalty_ctrl.ccxml": """<?xml version="1.0"?>
<ccxml version="1.0">
  <var name="currentstate" expr="'boot'"/>
  <eventprocessor statevariable="currentstate">
    <transition state="boot" event="connection.alerting"><accept/><assign name="currentstate" expr="'main'"/></transition>
    <transition state="main" event="connection.connected"><dialogstart src="loyalty_top.vxml"/></transition>
    <transition state="main" event="dialog.exit"><assign name="currentstate" expr="'bridge_desk'"/></transition>
    <transition state="bridge_desk" event="connection.progressing"><createcall dest="'sip:loyalty-desk@contact.example.org'"/></transition>
    <transition state="bridge_desk" event="connection.failed"><exit/></transition>
  </eventprocessor>
</ccxml>
""",
        "loyalty_top.vxml": """<?xml version="1.0"?>
<vxml version="2.1" xmlns="http://www.w3.org/2001/vxml">
  <link dtmf="9" next="#topChoices"/>
  <menu id="topChoices">
    <prompt>Loyalty rewards. <enumerate/> To repeat this menu press 9.</prompt>
    <choice dtmf="1" next="rewards.vxml#memberId">Check points</choice>
    <choice dtmf="2" next="#redeemOffer">Redeem</choice>
    <noinput><reprompt/></noinput>
    <nomatch><reprompt/></nomatch>
  </menu>
  <form id="redeemOffer">
    <block>
      <prompt>Redeeming your offer.</prompt>
      <submit next="rewards.vxml#redeemDone"/>
    </block>
  </form>
  <form id="legacyTierInfo">
    <block><prompt>Tier information.</prompt><goto next="#topChoices"/></block>
  </form>
</vxml>
""",
        "rewards.vxml": """<?xml version="1.0"?>
<vxml version="2.1" xmlns="http://www.w3.org/2001/vxml">
  <form id="memberId">
    <field name="member" type="digits?minlength=6;maxlength=10">
      <prompt>Enter your membership number.</prompt>
      <noinput><reprompt/></noinput>
      <nomatch><reprompt/></nomatch>
      <filled>
        <data src="https://svc.loyalty.example.org/api/points"/>
        <goto next="#pointsLookup"/>
      </filled>
    </field>
    <catch event="error.badfetch error.semantic"><prompt>Sorry.</prompt><disconnect/></catch>
  </form>
  <form id="pointsLookup">
    <block><prompt>Your points balance is being read.</prompt></block>
  </form>
  <form id="redeemDone">
    <block><prompt>Done.</prompt><disconnect/></block>
  </form>
</vxml>
""",
    }
    gt["loyalty-ivr"] = {
        "nodes": [
            "loyalty_ctrl.ccxml#boot",
            "loyalty_ctrl.ccxml#main",
            "loyalty_ctrl.ccxml#bridge_desk",
            "loyalty_top.vxml#topChoices",
            "loyalty_top.vxml#redeemOffer",
            "loyalty_top.vxml#legacyTierInfo",
            "rewards.vxml#memberId",
            "rewards.vxml#pointsLookup",
            "rewards.vxml#redeemDone",
        ],
        "edges": [
            ["loyalty_ctrl.ccxml#boot", "loyalty_ctrl.ccxml#main", "state_transition"],
            ["loyalty_ctrl.ccxml#main", "loyalty_top.vxml#topChoices", "dialogstart"],
            ["loyalty_ctrl.ccxml#main", "loyalty_ctrl.ccxml#bridge_desk", "state_transition"],
            ["loyalty_top.vxml#topChoices", "rewards.vxml#memberId", "dtmf_choice"],
            ["loyalty_top.vxml#topChoices", "loyalty_top.vxml#redeemOffer", "dtmf_choice"],
            ["loyalty_top.vxml#redeemOffer", "rewards.vxml#redeemDone", "submit"],
            ["loyalty_top.vxml#legacyTierInfo", "loyalty_top.vxml#topChoices", "goto"],
            ["rewards.vxml#memberId", "rewards.vxml#pointsLookup", "goto"],
        ],
        "issues": [
            ["UNREACHABLE_STATE", "loyalty_top.vxml#legacyTierInfo"],
            ["DEAD_END_BRANCH", "rewards.vxml#pointsLookup"],
        ],
        "notes": "legacyTierInfo unreachable (only reachable via <link> is not used; nothing links to it). pointsLookup plays a prompt and ends without disconnect/exit/goto. bridge_desk has connection.failed handler so no missing error handler. memberId has form-level catch for error.badfetch.",
    }
    return apps, gt


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default="data/heldout")
    args = ap.parse_args()
    out = Path(args.out_dir)
    traces_dir = out / "traces"
    apps_dir = out / "ivr-apps"
    traces_dir.mkdir(parents=True, exist_ok=True)
    apps_dir.mkdir(parents=True, exist_ok=True)

    rng = random.Random(SEED)
    labels: dict[str, Any] = {}
    idx = 1
    for scenario, truth, tag, count in SCENARIOS:
        for _ in range(count):
            tr = _mk(idx, scenario, rng)
            node = tr.pop("expected_flow_node_id")
            cid = tr["call_id"]
            (traces_dir / f"{cid}.json").write_text(json.dumps(tr, indent=2), encoding="utf-8")
            labels[cid] = {
                "ground_truth_category": truth,
                "scenario": scenario,
                "difficulty": tag,
                "ivr_service": tr["ivr_service"],
                "expected_flow_node_id": node,
            }
            idx += 1
    (traces_dir / "ground_truth_labels.json").write_text(json.dumps(labels, indent=2), encoding="utf-8")

    apps, gt = build_apps()
    for app_id, docs in apps.items():
        d = apps_dir / app_id
        d.mkdir(parents=True, exist_ok=True)
        for name, body in docs.items():
            (d / name).write_text(body, encoding="utf-8")
        (d / "trigger.json").write_text(json.dumps({"app_id": app_id, "documents": sorted(docs)}), encoding="utf-8")
    (apps_dir / "ground_truth_flows.json").write_text(json.dumps(gt, indent=2), encoding="utf-8")

    manifest = []
    for p in sorted(out.rglob("*")):
        if p.is_file() and p.name != "MANIFEST.sha256":
            manifest.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(out)}")
    (out / "MANIFEST.sha256").write_text("\n".join(manifest) + "\n", encoding="utf-8")
    print(f"held-out traces: {len(labels)}; apps: {len(apps)}; manifest entries: {len(manifest)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
