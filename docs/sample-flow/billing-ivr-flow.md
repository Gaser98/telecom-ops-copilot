# IVR Call Flow: `billing-ivr`

The billing-ivr application allows users to interact with a voice interface for billing-related tasks. It provides options to check account balance, pay invoices, and speak with an agent.

## Overview
- **Documents (3):** `entry.ccxml`, `main_menu.vxml`, `payment.vxml`
- **Entry points:** `entry.ccxml#init`
- **Nodes:** 9 | **Edges:** 8 | **Detected Issues:** 2

## Flowchart

```mermaid
flowchart TD
    entry_ccxml_init(["ENTRY: init (entry.ccxml)"])
    entry_ccxml_ivr_active["ivr_active (entry.ccxml)"]
    entry_ccxml_transfer_agent(["transfer_agent (entry.ccxml) [EXIT]"])
    main_menu_vxml_main_menu{"main_menu (main_menu.vxml)"}
    main_menu_vxml_balance_lookup["balance_lookup (main_menu.vxml)"]
    main_menu_vxml_agent_handoff(["agent_handoff (main_menu.vxml) [EXIT]"])
    payment_vxml_pay_invoice["pay_invoice (payment.vxml)"]
    payment_vxml_payment_confirm(["payment_confirm (payment.vxml) [EXIT]"])
    payment_vxml_legacy_check_promo(["legacy_check_promo (payment.vxml) [EXIT]"])
    entry_ccxml_init -->|"on connection.alerting"| entry_ccxml_ivr_active
    entry_ccxml_ivr_active -->|"on connection.connected: dialogstart"| main_menu_vxml_main_menu
    entry_ccxml_ivr_active -->|"on dialog.exit"| entry_ccxml_transfer_agent
    main_menu_vxml_main_menu -->|"DTMF 1: Check Balance"| main_menu_vxml_balance_lookup
    main_menu_vxml_main_menu -->|"DTMF 2: Pay Invoice"| payment_vxml_pay_invoice
    main_menu_vxml_main_menu -->|"DTMF 0: Speak to Agent"| main_menu_vxml_agent_handoff
    main_menu_vxml_balance_lookup -->|"goto"| payment_vxml_payment_confirm
    payment_vxml_pay_invoice -->|"goto"| payment_vxml_payment_confirm
```

## Steps & Branches

### `entry.ccxml#init` (ccxml_state) [ENTRY]
Initial state of the IVR system, handling connection alerting events.
- **Handlers:** `connection.alerting`
- **Outgoing:** `state_transition` -> `entry.ccxml#ivr_active` (on connection.alerting)

### `entry.ccxml#ivr_active` (ccxml_state)
Active state of the IVR system, handling connection events and dialog exits.
- **Handlers:** `connection.connected`, `dialog.exit`
- **Outgoing:** `dialogstart` -> `main_menu.vxml#main_menu` (on connection.connected: dialogstart); `state_transition` -> `entry.ccxml#transfer_agent` (on dialog.exit)

### `entry.ccxml#transfer_agent` (ccxml_state) [TERMINAL]
State for transferring the call to a billing agent, handling transfer and connection events.
- **Transfers:** `sip:billing-queue@acd.example.net`
- **Handlers:** `transfer.start`, `connection.failed`, `connection.disconnected`

### `main_menu.vxml#main_menu` (vxml_menu)
Main menu prompt, guiding users to check balance, pay an invoice, or speak to an agent.
- **Prompts:** "Welcome to Billing Support. Press 1 to check your balance, 2 to pay an invoice, or 0 for an agent." | "Invalid selection."
- **DTMF Choices:** DTMF `1` -> `#balance_lookup` (Check Balance), DTMF `2` -> `payment.vxml#pay_invoice` (Pay Invoice), DTMF `0` -> `#agent_handoff` (Speak to Agent)
- **Handlers:** `noinput`, `nomatch`
- **Outgoing:** `dtmf_choice` -> `main_menu.vxml#balance_lookup` (DTMF 1: Check Balance); `dtmf_choice` -> `payment.vxml#pay_invoice` (DTMF 2: Pay Invoice); `dtmf_choice` -> `main_menu.vxml#agent_handoff` (DTMF 0: Speak to Agent)

### `main_menu.vxml#balance_lookup` (vxml_form)
State for fetching the user's account balance, making an external API call.
- **Prompts:** "Fetching your current account balance."
- **External Fetches:** `https://api.billing.example.com/v1/balance`
- **Outgoing:** `goto` -> `payment.vxml#payment_confirm` (goto)

### `main_menu.vxml#agent_handoff` (vxml_form) [TERMINAL]
State for transferring the call to a billing specialist.
- **Prompts:** "Transferring you to a billing specialist."

### `payment.vxml#pay_invoice` (vxml_form)
State for processing invoice payment, prompting the user to enter the last 4 digits of their payment card.
- **Prompts:** "Enter the last 4 digits of your saved payment card."
- **External Fetches:** `https://api.billing.example.com/v1/pay`
- **Handlers:** `noinput`, `nomatch`
- **Outgoing:** `goto` -> `payment.vxml#payment_confirm` (goto)

### `payment.vxml#payment_confirm` (vxml_form) [TERMINAL]
State confirming the completion of the billing request.
- **Prompts:** "Your billing request is complete. Goodbye."

### `payment.vxml#legacy_check_promo` (vxml_form) [TERMINAL]
State for checking legacy promotional discounts.
- **Prompts:** "Legacy promotional discount check."

## Static Analysis Issues

| Severity | Issue Type | Node | Details |
|---|---|---|---|
| WARN | `UNREACHABLE_STATE` | `payment.vxml#legacy_check_promo` | Node 'payment.vxml#legacy_check_promo' (vxml_form) is unreachable from app entry points ['entry.ccxml#init']. |
| CRITICAL | `MISSING_ERROR_HANDLER` | `payment.vxml#pay_invoice` | Node 'payment.vxml#pay_invoice' performs external fetch/transfer without an error or failure handler. |
