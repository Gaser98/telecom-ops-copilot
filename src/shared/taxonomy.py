"""Root-cause taxonomy and severity/runbook definitions for Telecom Ops Copilot."""

from __future__ import annotations

ROOT_CAUSE_TAXONOMY: dict[str, dict[str, str]] = {
    "HEALTHY": {
        "severity": "INFO",
        "description": "Call connected normally (SIP 200 OK), IVR flow completed without fatal errors, healthy RTP media, and clean disconnect.",
        "default_action": "No action required.",
    },
    "SIP_TRUNK_CONGESTION_503": {
        "severity": "CRITICAL",
        "description": "Upstream carrier or SBC SIP trunk returned 503 Service Unavailable (capacity exhaustion, circuit busy, or Retry-After throttling).",
        "default_action": "Verify SIP trunk group channel utilization on the SBC, check carrier interconnect health, and shift traffic to secondary trunk route.",
    },
    "SIP_REQUEST_TIMEOUT_408": {
        "severity": "CRITICAL",
        "description": "SIP INVITE or mid-dialog transaction timed out with 408 Request Timeout or Timer B/F expiry (unreachable peer or signaling blackhole).",
        "default_action": "Check SIP OPTIONS keepalives, SBC-to-media-server routing/firewall rules, and network path latency to the target peer.",
    },
    "SIP_USER_BUSY_486": {
        "severity": "WARN",
        "description": "Destination endpoint or contact-center route returned 486 Busy Here (queue/agent saturation or called party busy).",
        "default_action": "Check ACD/contact-center queue saturation, hunt-group capacity, and overflow routing rules for the affected IVR.",
    },
    "MEDIA_RTP_TIMEOUT": {
        "severity": "CRITICAL",
        "description": "SIP signaling succeeded (200 OK), but RTP media timed out, had zero received packets (one-way audio), or exceeded severe packet loss thresholds.",
        "default_action": "Inspect SBC media anchoring, NAT/firewall UDP RTP port ranges, and media server DSP/codec negotiation.",
    },
    "VXML_BACKEND_FETCH_ERROR": {
        "severity": "CRITICAL",
        "description": "VoiceXML interpreter failed to fetch dynamic VXML, grammar, or audio from backend application server (error.badfetch, HTTP 5xx, or fetch timeout).",
        "default_action": "Check backend IVR application server health, API gateway/LB 5xx logs, and database/CRM latency for the failing endpoint.",
    },
    "DTMF_NOINPUT_LOOP": {
        "severity": "WARN",
        "description": "Caller hit repeated VoiceXML noinput/nomatch retries (>=3 consecutive) leading to forced IVR disconnect (often RFC2833 DTMF relay mismatch or broken prompt/grammar).",
        "default_action": "Verify RFC2833/inband DTMF payload negotiation on the SBC trunk and test the affected VoiceXML menu grammar and audio prompts.",
    },
    "CCXML_TRANSFER_FAILURE": {
        "severity": "CRITICAL",
        "description": "Initial IVR call leg succeeded, but CCXML outbound transfer (<createcall>/<join>) to an agent/ACD failed (connection.failed, conference.error, or outbound leg 480/487/603).",
        "default_action": "Inspect CCXML session bridge logs, outbound ACD/CTI routing targets, and SIP Refer/Re-INVITE handling on the SBC.",
    },
}

VALID_CATEGORIES = tuple(ROOT_CAUSE_TAXONOMY.keys())
FAILURE_CATEGORIES = tuple(c for c in VALID_CATEGORIES if c != "HEALTHY")
