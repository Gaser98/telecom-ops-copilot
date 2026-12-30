#!/usr/bin/env python3
"""Generate 4 synthetic multi-document CCXML + VoiceXML IVR apps with ground-truth flow manifests.

100% synthetic generic telecom data (RFC 2606 domains, 555 numbers).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def build_synthetic_apps() -> tuple[dict[str, dict[str, str]], dict[str, Any]]:
    apps: dict[str, dict[str, str]] = {}
    ground_truth: dict[str, Any] = {}

    # ------------------------------------------------------------------
    # APP 1: billing-ivr (3 docs: entry.ccxml, main_menu.vxml, payment.vxml)
    # Injected issues:
    #   - UNREACHABLE_STATE: payment.vxml#legacy_check_promo
    #   - MISSING_ERROR_HANDLER: payment.vxml#pay_invoice (external fetch without error handler)
    # ------------------------------------------------------------------
    apps["billing-ivr"] = {
        "entry.ccxml": """<?xml version="1.0" encoding="UTF-8"?>
<ccxml version="1.0">
  <var name="currentstate" expr="'init'"/>
  <eventprocessor statevariable="currentstate">
    <transition state="init" event="connection.alerting">
      <accept/>
      <assign name="currentstate" expr="'ivr_active'"/>
    </transition>
    <transition state="ivr_active" event="connection.connected">
      <dialogstart src="main_menu.vxml"/>
    </transition>
    <transition state="ivr_active" event="dialog.exit">
      <assign name="currentstate" expr="'transfer_agent'"/>
    </transition>
    <transition state="transfer_agent" event="transfer.start">
      <createcall dest="sip:billing-queue@acd.example.net"/>
    </transition>
    <transition state="transfer_agent" event="connection.failed">
      <disconnect/>
      <exit/>
    </transition>
    <transition state="transfer_agent" event="connection.disconnected">
      <exit/>
    </transition>
  </eventprocessor>
</ccxml>
""",
        "main_menu.vxml": """<?xml version="1.0" encoding="UTF-8"?>
<vxml version="2.1">
  <catch event="error.badfetch">
    <prompt>We are experiencing a temporary billing system issue. Please try again later.</prompt>
    <disconnect/>
  </catch>
  <menu id="main_menu">
    <prompt>Welcome to Billing Support. Press 1 to check your balance, 2 to pay an invoice, or 0 for an agent.</prompt>
    <choice dtmf="1" next="#balance_lookup">Check Balance</choice>
    <choice dtmf="2" next="payment.vxml#pay_invoice">Pay Invoice</choice>
    <choice dtmf="0" next="#agent_handoff">Speak to Agent</choice>
    <noinput><reprompt/></noinput>
    <nomatch><prompt>Invalid selection.</prompt><reprompt/></nomatch>
  </menu>
  <form id="balance_lookup">
    <block>
      <prompt>Fetching your current account balance.</prompt>
      <data src="https://api.billing.example.com/v1/balance"/>
      <goto next="payment.vxml#payment_confirm"/>
    </block>
  </form>
  <form id="agent_handoff">
    <block>
      <prompt>Transferring you to a billing specialist.</prompt>
      <exit/>
    </block>
  </form>
</vxml>
""",
        "payment.vxml": """<?xml version="1.0" encoding="UTF-8"?>
<vxml version="2.1">
  <form id="pay_invoice">
    <field name="card_last4">
      <grammar type="application/srgs+xml">digits?length=4</grammar>
      <prompt>Enter the last 4 digits of your saved payment card.</prompt>
      <noinput><reprompt/></noinput>
      <nomatch><reprompt/></nomatch>
      <filled>
        <submit next="https://api.billing.example.com/v1/pay"/>
        <goto next="#payment_confirm"/>
      </filled>
    </field>
  </form>
  <form id="payment_confirm">
    <block>
      <prompt>Your billing request is complete. Goodbye.</prompt>
      <disconnect/>
    </block>
  </form>
  <form id="legacy_check_promo">
    <block>
      <prompt>Legacy promotional discount check.</prompt>
      <disconnect/>
    </block>
  </form>
</vxml>
""",
    }
    ground_truth["billing-ivr"] = {
        "nodes": [
            "entry.ccxml#init",
            "entry.ccxml#ivr_active",
            "entry.ccxml#transfer_agent",
            "main_menu.vxml#main_menu",
            "main_menu.vxml#balance_lookup",
            "main_menu.vxml#agent_handoff",
            "payment.vxml#pay_invoice",
            "payment.vxml#payment_confirm",
            "payment.vxml#legacy_check_promo",
        ],
        "edges": [
            ("entry.ccxml#init", "entry.ccxml#ivr_active", "state_transition"),
            ("entry.ccxml#ivr_active", "main_menu.vxml#main_menu", "dialogstart"),
            ("entry.ccxml#ivr_active", "entry.ccxml#transfer_agent", "state_transition"),
            ("main_menu.vxml#main_menu", "main_menu.vxml#balance_lookup", "dtmf_choice"),
            ("main_menu.vxml#main_menu", "payment.vxml#pay_invoice", "dtmf_choice"),
            ("main_menu.vxml#main_menu", "main_menu.vxml#agent_handoff", "dtmf_choice"),
            ("main_menu.vxml#balance_lookup", "payment.vxml#payment_confirm", "goto"),
            ("payment.vxml#pay_invoice", "payment.vxml#payment_confirm", "goto"),
        ],
        "issues": [
            ("UNREACHABLE_STATE", "payment.vxml#legacy_check_promo"),
            ("MISSING_ERROR_HANDLER", "payment.vxml#pay_invoice"),
        ],
    }

    # ------------------------------------------------------------------
    # APP 2: prepaid-recharge-ivr (3 docs: entry.ccxml, recharge_menu.vxml, voucher.vxml)
    # Injected issues:
    #   - MISSING_NOINPUT_HANDLER: recharge_menu.vxml#recharge_menu
    #   - MISSING_NOMATCH_HANDLER: recharge_menu.vxml#recharge_menu
    #   - BROKEN_DOCUMENT_LINK: recharge_menu.vxml#recharge_menu -> loyalty.vxml#bonus
    # ------------------------------------------------------------------
    apps["prepaid-recharge-ivr"] = {
        "entry.ccxml": """<?xml version="1.0" encoding="UTF-8"?>
<ccxml version="1.0">
  <var name="currentstate" expr="'init'"/>
  <eventprocessor statevariable="currentstate">
    <transition state="init" event="connection.alerting">
      <accept/>
      <assign name="currentstate" expr="'menu_dialog'"/>
    </transition>
    <transition state="menu_dialog" event="connection.connected">
      <dialogstart src="recharge_menu.vxml"/>
    </transition>
    <transition state="menu_dialog" event="dialog.exit">
      <disconnect/>
      <exit/>
    </transition>
  </eventprocessor>
</ccxml>
""",
        "recharge_menu.vxml": """<?xml version="1.0" encoding="UTF-8"?>
<vxml version="2.1">
  <error><prompt>System error.</prompt><disconnect/></error>
  <menu id="recharge_menu">
    <prompt>Prepaid Recharge. Press 1 to redeem a voucher, or 2 for loyalty bonus.</prompt>
    <choice dtmf="1" next="voucher.vxml#redeem_pin">Redeem Voucher</choice>
    <choice dtmf="2" next="loyalty.vxml#bonus">Loyalty Bonus</choice>
  </menu>
</vxml>
""",
        "voucher.vxml": """<?xml version="1.0" encoding="UTF-8"?>
<vxml version="2.1">
  <catch event="error.badfetch"><prompt>Voucher service unavailable.</prompt><disconnect/></catch>
  <form id="redeem_pin">
    <field name="pin">
      <grammar type="application/srgs+xml">digits?length=12</grammar>
      <prompt>Enter your 12-digit voucher PIN.</prompt>
      <noinput><reprompt/></noinput>
      <nomatch><reprompt/></nomatch>
      <filled>
        <submit next="https://api.prepaid.example.com/v1/redeem"/>
        <goto next="#redeem_done"/>
      </filled>
    </field>
  </form>
  <form id="redeem_done">
    <block>
      <prompt>Your prepaid balance has been updated. Thank you.</prompt>
      <disconnect/>
    </block>
  </form>
</vxml>
""",
    }
    ground_truth["prepaid-recharge-ivr"] = {
        "nodes": [
            "entry.ccxml#init",
            "entry.ccxml#menu_dialog",
            "recharge_menu.vxml#recharge_menu",
            "voucher.vxml#redeem_pin",
            "voucher.vxml#redeem_done",
        ],
        "edges": [
            ("entry.ccxml#init", "entry.ccxml#menu_dialog", "state_transition"),
            ("entry.ccxml#menu_dialog", "recharge_menu.vxml#recharge_menu", "dialogstart"),
            ("recharge_menu.vxml#recharge_menu", "voucher.vxml#redeem_pin", "dtmf_choice"),
            ("recharge_menu.vxml#recharge_menu", "loyalty.vxml#bonus", "dtmf_choice"),
            ("voucher.vxml#redeem_pin", "voucher.vxml#redeem_done", "goto"),
        ],
        "issues": [
            ("BROKEN_DOCUMENT_LINK", "recharge_menu.vxml#recharge_menu"),
            ("MISSING_NOINPUT_HANDLER", "recharge_menu.vxml#recharge_menu"),
            ("MISSING_NOMATCH_HANDLER", "recharge_menu.vxml#recharge_menu"),
        ],
    }

    # ------------------------------------------------------------------
    # APP 3: roaming-ivr (3 docs: entry.ccxml, roaming_main.vxml, packs.vxml)
    # Injected issues:
    #   - MISSING_ERROR_HANDLER: entry.ccxml#transfer_roaming (createcall without connection.failed)
    #   - DEAD_END_BRANCH: packs.vxml#pack_summary (no goto/disconnect/exit)
    # ------------------------------------------------------------------
    apps["roaming-ivr"] = {
        "entry.ccxml": """<?xml version="1.0" encoding="UTF-8"?>
<ccxml version="1.0">
  <var name="currentstate" expr="'init'"/>
  <eventprocessor statevariable="currentstate">
    <transition state="init" event="connection.alerting">
      <accept/>
      <assign name="currentstate" expr="'roaming_dialog'"/>
    </transition>
    <transition state="roaming_dialog" event="connection.connected">
      <dialogstart src="roaming_main.vxml"/>
    </transition>
    <transition state="roaming_dialog" event="dialog.exit">
      <assign name="currentstate" expr="'transfer_roaming'"/>
    </transition>
    <transition state="transfer_roaming" event="transfer.start">
      <createcall dest="sip:roaming-desk@acd.example.net"/>
      <exit/>
    </transition>
  </eventprocessor>
</ccxml>
""",
        "roaming_main.vxml": """<?xml version="1.0" encoding="UTF-8"?>
<vxml version="2.1">
  <catch event="error"><prompt>Roaming service error.</prompt><disconnect/></catch>
  <menu id="roaming_menu">
    <prompt>International Roaming. Press 1 to activate a travel pass or 2 for roaming rates.</prompt>
    <choice dtmf="1" next="packs.vxml#activate_pack">Activate Travel Pass</choice>
    <choice dtmf="2" next="packs.vxml#pack_summary">Roaming Rates</choice>
    <noinput><reprompt/></noinput>
    <nomatch><reprompt/></nomatch>
  </menu>
</vxml>
""",
        "packs.vxml": """<?xml version="1.0" encoding="UTF-8"?>
<vxml version="2.1">
  <catch event="error.badfetch"><prompt>Unable to reach roaming catalog.</prompt><disconnect/></catch>
  <form id="activate_pack">
    <block>
      <data src="https://api.roaming.example.com/v1/activate"/>
      <prompt>Your travel pass is now active.</prompt>
      <disconnect/>
    </block>
  </form>
  <form id="pack_summary">
    <block>
      <prompt>Standard roaming rates apply in Zone 1 destinations.</prompt>
    </block>
  </form>
</vxml>
""",
    }
    ground_truth["roaming-ivr"] = {
        "nodes": [
            "entry.ccxml#init",
            "entry.ccxml#roaming_dialog",
            "entry.ccxml#transfer_roaming",
            "roaming_main.vxml#roaming_menu",
            "packs.vxml#activate_pack",
            "packs.vxml#pack_summary",
        ],
        "edges": [
            ("entry.ccxml#init", "entry.ccxml#roaming_dialog", "state_transition"),
            ("entry.ccxml#roaming_dialog", "roaming_main.vxml#roaming_menu", "dialogstart"),
            ("entry.ccxml#roaming_dialog", "entry.ccxml#transfer_roaming", "state_transition"),
            ("roaming_main.vxml#roaming_menu", "packs.vxml#activate_pack", "dtmf_choice"),
            ("roaming_main.vxml#roaming_menu", "packs.vxml#pack_summary", "dtmf_choice"),
        ],
        "issues": [
            ("MISSING_ERROR_HANDLER", "entry.ccxml#transfer_roaming"),
            ("DEAD_END_BRANCH", "packs.vxml#pack_summary"),
        ],
    }

    # ------------------------------------------------------------------
    # APP 4: enterprise-support-ivr (3 docs: entry.ccxml, support_menu.vxml, ticket.vxml)
    # Injected issues:
    #   - BROKEN_DOCUMENT_LINK: support_menu.vxml#support_menu -> sla_check.vxml#verify
    #   - UNREACHABLE_STATE: ticket.vxml#deprecated_fax_route
    #   - MISSING_NOMATCH_HANDLER: ticket.vxml#ticket_lookup
    # ------------------------------------------------------------------
    apps["enterprise-support-ivr"] = {
        "entry.ccxml": """<?xml version="1.0" encoding="UTF-8"?>
<ccxml version="1.0">
  <var name="currentstate" expr="'init'"/>
  <eventprocessor statevariable="currentstate">
    <transition state="init" event="connection.alerting">
      <accept/>
      <assign name="currentstate" expr="'support_dialog'"/>
    </transition>
    <transition state="support_dialog" event="connection.connected">
      <dialogstart src="support_menu.vxml"/>
    </transition>
    <transition state="support_dialog" event="dialog.exit">
      <assign name="currentstate" expr="'escalate_noc'"/>
    </transition>
    <transition state="escalate_noc" event="transfer.start">
      <createcall dest="sip:noc-tier2@acd.example.net"/>
    </transition>
    <transition state="escalate_noc" event="connection.failed">
      <disconnect/>
      <exit/>
    </transition>
  </eventprocessor>
</ccxml>
""",
        "support_menu.vxml": """<?xml version="1.0" encoding="UTF-8"?>
<vxml version="2.1">
  <error><prompt>Support IVR error.</prompt><disconnect/></error>
  <menu id="support_menu">
    <prompt>Enterprise Support. Press 1 for ticket status, 2 for SLA verification, or 3 for NOC escalation.</prompt>
    <choice dtmf="1" next="ticket.vxml#ticket_lookup">Ticket Status</choice>
    <choice dtmf="2" next="sla_check.vxml#verify">SLA Verification</choice>
    <choice dtmf="3" next="#noc_transfer">NOC Escalation</choice>
    <noinput><reprompt/></noinput>
    <nomatch><reprompt/></nomatch>
  </menu>
  <form id="noc_transfer">
    <block>
      <prompt>Connecting you to the Network Operations Center.</prompt>
      <transfer dest="sip:noc-tier2@acd.example.net"/>
    </block>
  </form>
</vxml>
""",
        "ticket.vxml": """<?xml version="1.0" encoding="UTF-8"?>
<vxml version="2.1">
  <catch event="error.badfetch"><prompt>Ticket portal unreachable.</prompt><disconnect/></catch>
  <form id="ticket_lookup">
    <field name="ticket_id">
      <grammar type="application/srgs+xml">digits?length=6</grammar>
      <prompt>Enter your 6-digit enterprise ticket ID.</prompt>
      <noinput><reprompt/></noinput>
      <filled>
        <data src="https://api.support.example.com/v1/tickets"/>
        <disconnect/>
      </filled>
    </field>
  </form>
  <form id="deprecated_fax_route">
    <block>
      <prompt>Fax routing has been retired.</prompt>
      <disconnect/>
    </block>
  </form>
</vxml>
""",
    }
    ground_truth["enterprise-support-ivr"] = {
        "nodes": [
            "entry.ccxml#init",
            "entry.ccxml#support_dialog",
            "entry.ccxml#escalate_noc",
            "support_menu.vxml#support_menu",
            "support_menu.vxml#noc_transfer",
            "ticket.vxml#ticket_lookup",
            "ticket.vxml#deprecated_fax_route",
        ],
        "edges": [
            ("entry.ccxml#init", "entry.ccxml#support_dialog", "state_transition"),
            ("entry.ccxml#support_dialog", "support_menu.vxml#support_menu", "dialogstart"),
            ("entry.ccxml#support_dialog", "entry.ccxml#escalate_noc", "state_transition"),
            ("support_menu.vxml#support_menu", "ticket.vxml#ticket_lookup", "dtmf_choice"),
            ("support_menu.vxml#support_menu", "sla_check.vxml#verify", "dtmf_choice"),
            ("support_menu.vxml#support_menu", "support_menu.vxml#noc_transfer", "dtmf_choice"),
        ],
        "issues": [
            ("BROKEN_DOCUMENT_LINK", "support_menu.vxml#support_menu"),
            ("UNREACHABLE_STATE", "ticket.vxml#deprecated_fax_route"),
            ("MISSING_NOMATCH_HANDLER", "ticket.vxml#ticket_lookup"),
        ],
    }

    return apps, ground_truth


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate synthetic multi-document CCXML/VXML IVR apps")
    parser.add_argument("--out-dir", default="data/ivr-apps", help="Output directory")
    args = parser.parse_args()

    out_root = Path(args.out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    apps, gt = build_synthetic_apps()

    for app_id, docs in apps.items():
        app_dir = out_root / app_id
        app_dir.mkdir(parents=True, exist_ok=True)
        for doc_name, xml_body in docs.items():
            (app_dir / doc_name).write_text(xml_body, encoding="utf-8")
        (app_dir / "trigger.json").write_text(
            json.dumps({"app_id": app_id, "documents": sorted(docs.keys())}, indent=2),
            encoding="utf-8",
        )

    gt_path = out_root / "ground_truth_flows.json"
    gt_path.write_text(json.dumps(gt, indent=2), encoding="utf-8")
    total_docs = sum(len(d) for d in apps.values())
    total_nodes = sum(len(v["nodes"]) for v in gt.values())
    total_edges = sum(len(v["edges"]) for v in gt.values())
    total_issues = sum(len(v["issues"]) for v in gt.values())
    print(
        f"Generated {len(apps)} IVR apps ({total_docs} XML docs, {total_nodes} nodes, "
        f"{total_edges} edges, {total_issues} injected issues) in {out_root}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
