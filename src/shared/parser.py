"""Deterministic telecom call-trace parser for SIP, CCXML, VoiceXML, and RTP logs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ParsedSignals:
    call_id: str
    ivr_service: str
    timestamp: str
    sbc_node: str
    trunk_group: str
    sip_final_status: int
    sip_error_codes: list[int] = field(default_factory=list)
    sip_retry_after: int | None = None
    has_timer_expiry: bool = False
    invite_setup_ms: int = 0
    rtp_packets_sent: int = 0
    rtp_packets_received: int = 0
    rtp_packet_loss_pct: float = 0.0
    rtp_jitter_ms: float = 0.0
    rtp_timeout_ms: int = 0
    rtp_timeout_detected: bool = False
    vxml_badfetch_count: int = 0
    vxml_http_errors: list[dict[str, Any]] = field(default_factory=list)
    vxml_noinput_count: int = 0
    vxml_nomatch_count: int = 0
    vxml_max_consecutive_input_errors: int = 0
    vxml_exit_reason: str = "normal"
    ccxml_transfer_attempted: bool = False
    ccxml_transfer_failed: bool = False
    ccxml_transfer_error_code: int | None = None
    ccxml_failure_reason: str = ""
    is_anomalous: bool = False
    deterministic_candidate: str = "HEALTHY"
    evidence_lines: list[str] = field(default_factory=list)
    timeline_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_call_trace(trace: dict[str, Any]) -> ParsedSignals:
    """Parse a structured/semi-structured telecom call trace into normalized signals."""
    call_id = str(trace.get("call_id", "unknown"))
    ivr_service = str(trace.get("ivr_service", "unknown-ivr"))
    timestamp = str(trace.get("timestamp", ""))
    sbc_node = str(trace.get("sbc_node", "unknown-sbc"))
    trunk_group = str(trace.get("trunk_group", "unknown-trunk"))

    sip_events = trace.get("sip_events") or []
    ccxml_events = trace.get("ccxml_events") or []
    vxml_events = trace.get("vxml_events") or []
    rtp_stats = trace.get("rtp_stats") or {}
    raw_logs = trace.get("raw_log_lines") or []

    evidence: list[str] = []
    timeline_parts: list[str] = []

    # 1. SIP layer analysis (distinguish primary inbound leg vs outbound transfer leg)
    sip_final_status = 200
    primary_error_codes: list[int] = []
    all_error_codes: list[int] = []
    sip_retry_after: int | None = None
    has_timer_expiry = False
    invite_setup_ms = int(trace.get("invite_setup_ms", 0) or 0)

    for ev in sip_events:
        leg = str(ev.get("leg", "inbound"))
        status = ev.get("status_code")
        method = str(ev.get("method", ""))
        reason = str(ev.get("reason", ""))
        ts = str(ev.get("ts", ""))
        timeline_parts.append(
            f"[{ts}] SIP({leg}) {method} {status or ''} {reason}".strip()
        )
        if ev.get("retry_after") is not None:
            sip_retry_after = int(ev["retry_after"])
        if "timer b" in reason.lower() or "timer f" in reason.lower() or "timeout" in reason.lower():
            if leg == "inbound" or status == 408:
                has_timer_expiry = True
        if isinstance(status, int):
            if leg == "inbound":
                sip_final_status = status
            if status >= 400:
                all_error_codes.append(status)
                if leg == "inbound":
                    primary_error_codes.append(status)
                evidence.append(f"SIP {leg} leg returned {status} {reason} ({method})".strip())

    # 2. RTP / media layer analysis
    rtp_sent = int(rtp_stats.get("packets_sent", 0) or 0)
    rtp_recv = int(rtp_stats.get("packets_received", 0) or 0)
    rtp_loss = float(rtp_stats.get("packet_loss_pct", 0.0) or 0.0)
    rtp_jitter = float(rtp_stats.get("jitter_ms", 0.0) or 0.0)
    rtp_timeout_ms = int(rtp_stats.get("inactivity_timeout_ms", 0) or 0)
    media_teardown = bool(rtp_stats.get("media_timeout_teardown", False))

    # Only flag RTP timeout if call actually established media (SIP 200) or media_teardown set
    rtp_timeout_detected = bool(
        media_teardown
        or rtp_timeout_ms >= 5000
        or (sip_final_status == 200 and rtp_sent > 20 and rtp_recv == 0)
        or (sip_final_status == 200 and rtp_loss >= 45.0)
    )
    if rtp_timeout_detected:
        evidence.append(
            f"RTP media anomaly: sent={rtp_sent}, recv={rtp_recv}, "
            f"loss={rtp_loss:.1f}%, jitter={rtp_jitter:.1f}ms, timeout={rtp_timeout_ms}ms"
        )
    timeline_parts.append(
        f"[RTP] sent={rtp_sent} recv={rtp_recv} loss={rtp_loss:.1f}% "
        f"jitter={rtp_jitter:.1f}ms timeout_ms={rtp_timeout_ms}"
    )

    # 3. VoiceXML layer analysis
    vxml_badfetch_count = 0
    vxml_http_errors: list[dict[str, Any]] = []
    vxml_noinput_count = 0
    vxml_nomatch_count = 0
    consecutive_input_errors = 0
    max_consecutive_input_errors = 0
    vxml_exit_reason = "normal"

    for ev in vxml_events:
        ev_type = str(ev.get("event", ""))
        ts = str(ev.get("ts", ""))
        http_status = ev.get("http_status")
        url = str(ev.get("url", ""))
        latency_ms = int(ev.get("latency_ms", 0) or 0)
        detail = str(ev.get("detail", ""))

        timeline_parts.append(
            f"[{ts}] VXML {ev_type} {f'http={http_status}' if http_status else ''} "
            f"{url} {detail}".strip()
        )

        if ev_type == "error.badfetch" or (isinstance(http_status, int) and http_status >= 500) or (
            ev_type == "fetch_timeout" and latency_ms >= 5000
        ):
            vxml_badfetch_count += 1
            vxml_http_errors.append(
                {"http_status": http_status, "url": url, "latency_ms": latency_ms, "detail": detail}
            )
            evidence.append(
                f"VXML fetch failure: event={ev_type} http={http_status} url={url} latency={latency_ms}ms"
            )
            consecutive_input_errors = 0
        elif ev_type == "noinput":
            vxml_noinput_count += 1
            consecutive_input_errors += 1
            max_consecutive_input_errors = max(max_consecutive_input_errors, consecutive_input_errors)
        elif ev_type == "nomatch":
            vxml_nomatch_count += 1
            consecutive_input_errors += 1
            max_consecutive_input_errors = max(max_consecutive_input_errors, consecutive_input_errors)
        elif ev_type in ("input_matched", "menu_selected", "transfer_requested"):
            consecutive_input_errors = 0
        elif ev_type == "exit":
            vxml_exit_reason = str(ev.get("reason", "normal"))

    if max_consecutive_input_errors >= 3 or vxml_exit_reason in ("max_noinput", "max_nomatch"):
        evidence.append(
            f"VXML DTMF input loop: noinput={vxml_noinput_count}, nomatch={vxml_nomatch_count}, "
            f"max_consecutive={max_consecutive_input_errors}, exit_reason={vxml_exit_reason}"
        )

    # 4. CCXML layer analysis
    ccxml_transfer_attempted = False
    ccxml_transfer_failed = False
    ccxml_transfer_error_code: int | None = None
    ccxml_failure_reason = ""

    for ev in ccxml_events:
        ev_name = str(ev.get("event", ""))
        ts = str(ev.get("ts", ""))
        reason = str(ev.get("reason", ""))
        sip_code = ev.get("sip_code")
        timeline_parts.append(
            f"[{ts}] CCXML {ev_name} {f'sip={sip_code}' if sip_code else ''} {reason}".strip()
        )
        if ev_name in ("createcall", "transfer.start", "join.start"):
            ccxml_transfer_attempted = True
        if ev_name in ("connection.failed", "conference.error", "transfer.failed"):
            if ccxml_transfer_attempted or ev.get("leg") == "outbound":
                ccxml_transfer_failed = True
                ccxml_failure_reason = reason or ev_name
                if isinstance(sip_code, int):
                    ccxml_transfer_error_code = sip_code
                evidence.append(
                    f"CCXML transfer failure: event={ev_name} sip_code={sip_code} reason={reason}"
                )

    # 5. Deterministic candidate classification (precedence order matches telecom root-cause hierarchy)
    candidate = "HEALTHY"
    if 503 in primary_error_codes:
        candidate = "SIP_TRUNK_CONGESTION_503"
    elif 408 in primary_error_codes or (has_timer_expiry and sip_final_status >= 400):
        candidate = "SIP_REQUEST_TIMEOUT_408"
    elif 486 in primary_error_codes:
        candidate = "SIP_USER_BUSY_486"
    elif ccxml_transfer_failed:
        candidate = "CCXML_TRANSFER_FAILURE"
    elif vxml_badfetch_count > 0:
        candidate = "VXML_BACKEND_FETCH_ERROR"
    elif rtp_timeout_detected:
        candidate = "MEDIA_RTP_TIMEOUT"
    elif max_consecutive_input_errors >= 3 or vxml_exit_reason in ("max_noinput", "max_nomatch"):
        candidate = "DTMF_NOINPUT_LOOP"

    is_anomalous = candidate != "HEALTHY" or bool(primary_error_codes)

    if raw_logs:
        timeline_parts.append("--- RAW LOG EXCERPTS ---")
        timeline_parts.extend(str(line) for line in raw_logs[:10])

    return ParsedSignals(
        call_id=call_id,
        ivr_service=ivr_service,
        timestamp=timestamp,
        sbc_node=sbc_node,
        trunk_group=trunk_group,
        sip_final_status=sip_final_status,
        sip_error_codes=all_error_codes,
        sip_retry_after=sip_retry_after,
        has_timer_expiry=has_timer_expiry,
        invite_setup_ms=invite_setup_ms,
        rtp_packets_sent=rtp_sent,
        rtp_packets_received=rtp_recv,
        rtp_packet_loss_pct=rtp_loss,
        rtp_jitter_ms=rtp_jitter,
        rtp_timeout_ms=rtp_timeout_ms,
        rtp_timeout_detected=rtp_timeout_detected,
        vxml_badfetch_count=vxml_badfetch_count,
        vxml_http_errors=vxml_http_errors,
        vxml_noinput_count=vxml_noinput_count,
        vxml_nomatch_count=vxml_nomatch_count,
        vxml_max_consecutive_input_errors=max_consecutive_input_errors,
        vxml_exit_reason=vxml_exit_reason,
        ccxml_transfer_attempted=ccxml_transfer_attempted,
        ccxml_transfer_failed=ccxml_transfer_failed,
        ccxml_transfer_error_code=ccxml_transfer_error_code,
        ccxml_failure_reason=ccxml_failure_reason,
        is_anomalous=is_anomalous,
        deterministic_candidate=candidate,
        evidence_lines=evidence,
        timeline_text="\n".join(timeline_parts),
    )
