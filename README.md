# Telecom Ops Copilot

An FDE-style serverless AWS deployment for telecom IVR/SIP operations — inspired by experience operating carrier IVR platforms. It combines **deterministic protocol/XML parsing** with **AWS Bedrock (`us.amazon.nova-lite-v1:0`)** to:

1. **Ingest & document multi-document CCXML + VoiceXML IVR applications** into Mermaid flowcharts, human-readable Markdown docs, and machine-readable JSON graphs while statically flagging unreachable states, missing `<noinput>`/`<nomatch>`/`<error>` handlers, dead-end branches, and broken cross-document links.
2. **Triage SIP/CCXML/VoiceXML/RTP call traces** dropped into S3, classify root causes across an 8-class taxonomy, map failed calls directly onto the exact IVR flow node where they failed, and store grounded incident summaries in DynamoDB and S3.
3. **Answer natural-language ops questions** (e.g., *"Why did calls to billing-ivr fail between 10:00 and 11:00?"*) via an HTTP API and CLI grounded strictly in DynamoDB aggregations and incident records.

> **Synthetic Data Notice:** Every CCXML/VoiceXML application, call trace, SBC hostname (`*.example.net`), API URL (`*.example.com`), IP address (RFC 5737 `198.51.100.x` / `203.0.113.x`), and phone number (`+1-555-01xx`) in this repository is **100% synthetic** and generated from scratch by `scripts/generate_ivr_apps.py` and `scripts/generate_traces.py`.

---

## Results (lead with held-out evaluation)

The first evaluation used traces generated from the same templates the rules were written against, and scored 100%. That result is **in-distribution** and is kept below only as a baseline. The headline numbers are from a **held-out** set built by a separate generator and seed, with messier traces, plus a separate **realistic fictional operator** set (Northline Mobile). Ground truth for both was frozen (SHA-256 manifests) before the runs. Each set was then regenerated with a **second seed** (same scenarios, different call ids, timings, and wording) to check that the result is not an accident of one draw.

| Set | Mode | Accuracy | Macro F1 | Cost / 1,000 calls |
|---|---|---:|---:|---:|
| Held-out (170 traces) | Rules only | 0.641 | 0.698 | $0.0002 |
| Held-out (170 traces) | LLM only (raw trace, no rule hints) | 0.871 | 0.875 | $0.0884 |
| Held-out (170 traces) | Hybrid (deployed default) | 0.647 | 0.694 | $0.0615 |
| Held-out, second seed (170 traces) | Rules only | 0.641 | 0.698 | $0.0002 |
| Held-out, second seed (170 traces) | LLM only | 0.859 | 0.864 | $0.0886 |
| Held-out, second seed (170 traces) | Hybrid | 0.647 | 0.694 | $0.0616 |
| Fictional operator (43 traces) | Rules only | 0.860 | 0.877 | $0.0002 |
| Fictional operator (43 traces) | LLM only | 0.860 | 0.865 | $0.0817 |
| Fictional operator (43 traces) | Hybrid | 0.860 | 0.877 | $0.0806 |
| Fictional operator, second seed (43 traces) | Rules only | 0.860 | 0.877 | $0.0002 |
| Fictional operator, second seed (43 traces) | LLM only | 0.907 | 0.915 | $0.0818 |
| Fictional operator, second seed (43 traces) | Hybrid | 0.860 | 0.877 | $0.0805 |
| In-distribution baseline (240 traces) | Hybrid | 1.000 | 1.000 | $0.1149 |

**Repeated runs (same frozen traces, 3 repeats on the deployed stack).** Rules and hybrid were identical across repeats. LLM-only moved slightly: held-out accuracy mean 0.863, standard deviation 0.003 (range 0.859 to 0.865); fictional accuracy mean 0.876, standard deviation 0.013 (range 0.860 to 0.884). Raw runs are in `eval/repeat_runs.json`.

On the held-out set the LLM-only path beat the hybrid path on both seeds, because the hybrid path skips the LLM whenever the rules see no anomaly, and the rules miss failures that appear only in raw log lines, string status codes, Reason headers, or unfamiliar event names. Hybrid is therefore not better than rules on this set. The rules were **not** changed after seeing these results. Details, per-class scores, and confusion matrices are in `eval/heldout_results.json`, `eval/heldout_seed2_results.json`, `eval/fictional_results.json`, and `eval/fictional_seed2_results.json`.

Flow extraction on the held-out apps, after generic parser fixes: nodes F1 1.000, edges F1 0.979 (23/24, one `<choice expr>` computed by script is missed), issue detection precision 0.625 and recall 0.625. On the fictional operator apps: nodes F1 1.000, edges F1 0.985, issue detection precision 0.571 and recall 0.500. The first deployed runs, before those fixes, are kept in `eval/heldout_results.json` and `eval/fictional_results.json`.

Burst latency for 240 files uploaded in about 1 second, measured repeatedly on this deployment:

| Configuration | Run | p50 | p95 | p99 |
|---|---|---:|---:|---:|
| Before: direct S3 to Lambda | 1 | 43.7 s | 67.5 s | 71.4 s |
| Before: direct S3 to Lambda | 2 | 35.3 s | 64.3 s | 68.0 s |
| After: S3 to SQS to batched Lambda (batch 10, concurrent inside the batch) | 1 | 4.7 s | 9.7 s | 25.4 s |
| After: S3 to SQS to batched Lambda | 2 | 5.0 s | 11.7 s | 13.1 s |
| After: S3 to SQS to batched Lambda | 3 | 5.1 s | 8.7 s | 28.7 s |

The account Lambda concurrency limit is 10, which is why the direct path queued. One direct-path retest recorded 0 of 240 files because it started about 20 seconds after the S3 notification was switched from SQS back to Lambda, before events were delivered. It was discarded and rerun after a 90 second wait; only the successful rerun is kept. Raw files: `eval/latency_before.json`, `eval/latency_before_retest.json`, `eval/latency_after.json`, `eval/latency_after_retest.json`, `eval/latency_after_retest2.json`.

The parser was calibrated against real production IVR applications privately; none of that material is included.

### Evaluation caveats

- All published data is synthetic or fictional. No real operator traces or scripts are in this repository.
- The held-out set has 170 traces and the fictional set has 43, so per-class rates move by several points per call. The second seed adds another draw of each, not new scenarios.
- Held-out and fictional labels were written by the same author as the generators, so they reflect one person's judgment of the primary cause in compound or ambiguous calls.
- Real traffic would add vendor dialects, truncated logs, multi-fault cascades, and runtime-generated VoiceXML. The private calibration showed platform dialects that these samples still do not fully cover, especially script-driven navigation and CCXML without explicit states.
- Issue detection has low precision because unreachable-state and missing-handler checks do not model every navigation mechanism or inherited handler.
- The hybrid design is weaker than LLM-only on the held-out set. Changing the routing so that a rules verdict of healthy is confirmed by the model is a next step. It has not been applied, so these numbers stay the pre-change measurement.

## Problem & Customer Framing

Carrier and enterprise IVR operations teams face two recurring operational bottlenecks:

- **Undocumented, drifting IVR call flows:** Multi-document CCXML/VoiceXML apps accumulate dead-end branches, orphaned forms, broken `<goto>`/`<subdialog>` links, and missing `<noinput>`/`<nomatch>`/`<error>` handlers. On-call engineers waste time tracing XML files by hand during incidents.
- **Slow, noisy call-trace triage:** When an IVR failure spike hits, L1/L2 engineers correlate SIP signaling ladders (`503`, `408`, `486`), RTP media timeouts, VoiceXML `error.badfetch` / DTMF retry loops, and CCXML transfer failures across raw logs to isolate which trunk, SBC, or IVR menu node is failing.

Pure-LLM log analysis is brittle and expensive (it hallucinates SIP codes, invents call-flow nodes, and wastes tokens on healthy calls). This project uses a **hybrid architecture**: deterministic parsers extract exact structure, telemetry, and static defects first; Bedrock adds grounded incident summaries, plain-language flow documentation, and natural-language Q&A strictly over verified facts.

---

## Architecture

```mermaid
flowchart LR
    subgraph Inputs["Ops / CI Inputs (S3)"]
        XML["CCXML + VoiceXML Apps<br/>s3://bucket/ivr-apps/&lt;app&gt;/"]
        TR["Raw Call Traces<br/>s3://bucket/traces/*.json"]
    end

    subgraph FlowPipe["1. IVR Flow Documentation Pipeline"]
        FL["flow_lambda (Python 3.12)<br/>Deterministic XML Parser +<br/>Static Issue Detector"]
        BR1["AWS Bedrock<br/>us.amazon.nova-lite-v1:0<br/>(Plain-language descriptions only)"]
    end

    subgraph TracePipe["2. Call-Trace Triage Pipeline"]
        IL["ingest_lambda (Python 3.12)<br/>Deterministic SIP/RTP/VXML/CCXML<br/>Parser + Flow-Node Mapper"]
        BR2["AWS Bedrock<br/>us.amazon.nova-lite-v1:0<br/>(Anomalous calls only)"]
    end

    subgraph Store["Storage & Observability"]
        S3Out["S3 Artifacts<br/>flows/&lt;app&gt;/flow.{md,mmd,json}<br/>processed/&lt;svc&gt;/&lt;call_id&gt;.json"]
        DDBF["DynamoDB: flows<br/>(Flow graph + node index)"]
        DDBI["DynamoDB: incidents<br/>(PK: ivr_service, SK: ts#call_id<br/>GSI: by-root-cause)"]
        CW["CloudWatch Logs, EMF Metrics<br/>&amp; Error Alarms"]
    end

    subgraph Query["3. Ops Query Interface"]
        APIGW["API Gateway HTTP API<br/>POST /query | GET /stats<br/>GET /flows/{app_id}"]
        QL["query_lambda<br/>Filter + Aggregate + Bedrock Q&amp;A"]
        CLI["Ops CLI / HTTP Client"]
    end

    XML -->|"trigger.json S3 Event"| FL
    FL --> BR1
    FL --> S3Out
    FL --> DDBF

    TR -->|"S3 ObjectCreated"| IL
    DDBF -.->|"Node index lookup"| IL
    IL -->|"Anomalous calls"| BR2
    IL --> DDBI
    IL --> S3Out
    IL --> CW
    FL --> CW

    CLI --> APIGW --> QL
    QL --> DDBI
    QL --> S3Out
    QL --> BR2
```

---

## Design Decisions & Trade-Offs

| Decision | Choice Made | Why / Trade-Off |
|---|---|---|
| **Hybrid Deterministic + LLM** | Parse SIP/RTP/VXML/CCXML and XML graphs deterministically; use Bedrock only for anomalous call triage, plain-language node descriptions, and Q&A. | Eliminates hallucinated flow nodes and status codes; fast-paths healthy calls without LLM cost (~40–90% savings in production traffic). |
| **Bedrock Model** | `us.amazon.nova-lite-v1:0` (US cross-region inference profile) | Tested live in `us-east-1`; requires no third-party use-case form, follows strict JSON schemas reliably, ~1.26s p50 latency, and costs $0.06 / 1M input + $0.24 / 1M output tokens. |
| **Atomic Multi-Doc XML Ingestion** | Trigger `flow_lambda` on `ivr-apps/<app_id>/trigger.json` after uploading all `.ccxml`/`.vxml` files. | Avoids race conditions where per-file S3 events trigger before sibling XML docs arrive and falsely report broken cross-document links. |
| **Zero-Dependency Lambda Bundle** | Pure Python 3.12 stdlib (`xml.etree.ElementTree`) + built-in `boto3`. | Sub-second packaging via Terraform `archive_file`, no Docker/layer build overhead, fast cold starts. |
| **Serverless On-Demand Stack** | S3 + Lambda + DynamoDB `PAY_PER_REQUEST` + API Gateway HTTP API (no VPC/NAT/ECS). | Zero idle cost when no traces arrive; keeps total evaluation spend under $0.05. |
| **Direct S3 -> Lambda vs SQS** | Direct S3 event notifications to Lambda. | Leanest architecture for moderate volume; under a 240-file burst in 1.2s, Lambda account burst/retry queueing raised end-to-end p50 to 35.6s even though Lambda execution p50 was 1.23s. Production high-burst deployments should insert an SQS buffer with reserved concurrency. |

---

## Quickstart

### Prerequisites
- Python 3.12+ (with `uv` or `pip`), Terraform >= 1.6, AWS CLI v2 configured for `us-east-1` with Bedrock access to `us.amazon.nova-lite-v1:0`.

### 1. Setup & Local Verification
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

ruff check src scripts tests
PYTHONPATH=src:. pytest -v
```

### 2. Generate Synthetic IVR Apps & Labeled Call Traces
```bash
python scripts/generate_ivr_apps.py --out-dir data/ivr-apps
python scripts/generate_traces.py --per-class 30 --seed 42 --out-dir data/traces
```

### 3. Deploy to AWS (`us-east-1`)
```bash
cd infra
terraform init
terraform apply -auto-approve
cd ..
```

### 4. Run End-to-End Evaluation (Flows + 240 Call Traces + Live API)
```bash
python scripts/run_eval.py   --infra-dir infra   --apps-dir data/ivr-apps   --traces-dir data/traces   --docs-dir docs   --out-json eval/results.json   --region us-east-1
```

### 5. Query the Live Copilot via CLI
```bash
export COPILOT_API_URL=$(cd infra && terraform output -raw api_url)

python src/cli/copilot.py query "Why did calls to billing-ivr fail between 10:00 and 11:00?"
python src/cli/copilot.py stats --ivr-service billing-ivr
python src/cli/copilot.py flow billing-ivr
```

### 6. Tear Down All AWS Resources
```bash
cd infra
terraform destroy -auto-approve
```

---

## Repository Layout

```text
telecom-ops-copilot/
├── README.md                          # Single source of truth (humans & agents)
├── AGENTS.md                          # Agent quick-reference pointing to README.md
├── pyproject.toml                     # Python dependencies, pytest & ruff config
├── .github/workflows/ci-cd.yml        # CI/CD pipeline (validated locally; not run on GitHub)
├── infra/
│   ├── versions.tf                    # Provider constraints & Project/Owner default_tags
│   ├── variables.tf                   # Region, model_id, log retention
│   ├── main.tf                        # S3, DynamoDB, 3 Lambdas, HTTP API, IAM, CloudWatch alarms
│   └── outputs.tf                     # Bucket, tables, API URL, Lambda & alarm names
├── src/
│   ├── shared/
│   │   ├── taxonomy.py                # 8 root-cause classes, severities, default runbooks
│   │   ├── parser.py                  # Deterministic SIP/CCXML/VoiceXML/RTP trace parser
│   │   ├── flow_parser.py             # Deterministic CCXML/VXML graph builder, linter, Mermaid/MD renderer
│   │   └── bedrock_client.py          # Bedrock Converse client (triage, flow descriptions, Q&A)
│   ├── ingest_lambda/handler.py       # S3 trace event -> parse -> flow-node map -> Bedrock -> DDB/S3 + EMF
│   ├── flow_lambda/handler.py         # S3 XML app event -> graph + issues -> Bedrock descriptions -> S3/DDB
│   ├── query_lambda/handler.py        # API Gateway HTTP API (/query, /stats, /flows/{app_id})
│   └── cli/copilot.py                 # Operator CLI
├── scripts/
│   ├── generate_ivr_apps.py           # Generates 4 multi-doc synthetic CCXML/VXML apps + ground truth
│   ├── generate_traces.py             # Generates 240 labeled synthetic call traces across 8 classes
│   └── run_eval.py                    # End-to-end AWS evaluation & metrics capture harness
├── tests/                             # Unit tests (parser, flow_parser, query/aggregation handlers)
├── docs/
│   ├── sample-flow/                   # Real AWS-generated billing-ivr flow.{md,mmd,json}
│   ├── sample-incident.json           # Real AWS-processed incident JSON with flow-node mapping
│   ├── sample-raw-trace.json          # Example synthetic raw call trace
│   └── sample-queries.json            # Real AWS API Gateway Q&A responses
└── eval/
    └── results.json                   # Complete raw measured results from the live AWS run
```

---

## Evaluation Method & Real Measured Results

All numbers below come directly from a live AWS deployment in `us-east-1` on **2026-12-30** using Bedrock `us.amazon.nova-lite-v1:0`. Raw JSON output is checked into [`eval/results.json`](./eval/results.json).

### 1. IVR XML Call-Flow Extraction & Static Issue Detection (4 Multi-Doc Apps, 12 XML Files)

Evaluated against `ground_truth_flows.json` covering `billing-ivr`, `prepaid-recharge-ivr`, `roaming-ivr`, and `enterprise-support-ivr`:

| Metric | TP | FP | FN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|
| **Node Extraction** (0 hallucinated nodes) | 27 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| **Edge Extraction** (`<goto>`, `<dialogstart>`, DTMF, transitions) | 24 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| **Static Issue Detection (Overall)** | 10 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| — `BROKEN_DOCUMENT_LINK` | 2 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| — `DEAD_END_BRANCH` | 1 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| — `MISSING_ERROR_HANDLER` | 2 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| — `MISSING_NOINPUT_HANDLER` | 1 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| — `MISSING_NOMATCH_HANDLER` | 2 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| — `UNREACHABLE_STATE` | 2 | 0 | 0 | 1.000 | 1.000 | 1.000 |

- **Flow doc generation latency:** p50 = **3,942 ms**, p95 = **4,139 ms** (27/27 nodes enriched with plain-language Bedrock descriptions; 3,245 input / 1,033 output tokens across all 4 apps).
- Sample generated flow artifacts are saved in [`docs/sample-flow/billing-ivr-flow.md`](./docs/sample-flow/billing-ivr-flow.md), [`billing-ivr-flow.mmd`](./docs/sample-flow/billing-ivr-flow.mmd), and [`billing-ivr-flow.json`](./docs/sample-flow/billing-ivr-flow.json).

### 2. Call-Trace Root-Cause Classification & Flow-Node Mapping (240 Synthetic Calls)

| Root-Cause Class | Support | Precision | Recall | F1 |
|---|---:|---:|---:|---:|
| `HEALTHY` (deterministic fast-path) | 30 | 1.000 | 1.000 | 1.000 |
| `SIP_TRUNK_CONGESTION_503` | 30 | 1.000 | 1.000 | 1.000 |
| `SIP_REQUEST_TIMEOUT_408` | 30 | 1.000 | 1.000 | 1.000 |
| `SIP_USER_BUSY_486` | 30 | 1.000 | 1.000 | 1.000 |
| `MEDIA_RTP_TIMEOUT` | 30 | 1.000 | 1.000 | 1.000 |
| `VXML_BACKEND_FETCH_ERROR` | 30 | 1.000 | 1.000 | 1.000 |
| `DTMF_NOINPUT_LOOP` | 30 | 1.000 | 1.000 | 1.000 |
| `CCXML_TRANSFER_FAILURE` | 30 | 1.000 | 1.000 | 1.000 |
| **Overall / Macro Average** | **240** | **1.000** | **1.000** | **1.000** |

- **Hybrid pipeline behavior:** 210 anomalous calls invoked Bedrock; 30 healthy calls fast-pathed deterministically (0 LLM JSON fallbacks; 100% agreement between Bedrock and deterministic rules).
- **Trace-to-flow-node mapping:** **210 / 210 (100.0%)** of failed calls were automatically mapped to the exact IVR flow node where they failed (e.g., `payment.vxml#pay_invoice`, `entry.ccxml#transfer_agent`, `main_menu.vxml#main_menu`).
- **Measured Latency:**
  - Lambda execution duration: **p50 = 1,231.5 ms**, **p95 = 1,851.5 ms** (Bedrock Converse: **p50 = 1,264.2 ms**, **p95 = 1,872.8 ms**).
  - End-to-end S3 upload -> DynamoDB write under a 240-object burst in 1.2s: **p50 = 35,643.6 ms**, **p95 = 64,921.6 ms**, **p99 = 70,218.4 ms** (dominated by S3->Lambda async concurrency queueing during the burst).
- **Live Query API (`POST /query`, `GET /stats`, `GET /flows/{app_id}`):** 3 natural-language ops queries tested end-to-end; HTTP latency **p50 = 2,614.1 ms**, **p95 = 3,885.1 ms**. See real responses in [`docs/sample-queries.json`](./docs/sample-queries.json).

### 3. Honest Business Outcome Framing (Assumption, Not Measured)

*The following is an illustrative operational estimate based on assumptions, not a measured customer study:*
If an L1/L2 telecom ops engineer spends an average of **8–12 minutes** manually correlating SBC SIP traces, VoiceXML browser logs, and CCXML XML files to isolate a single incident pattern, automating first-pass classification, flow-node attribution, and time-window aggregation could realistically cut initial triage to **~1–2 minutes** per incident (~75–85% reduction in initial triage effort) while surfacing latent IVR XML defects before they reach production.

---

## Cost Breakdown

Calculated from actual measured token usage and AWS on-demand pricing in `us-east-1` (Amazon Nova Lite: $0.06 / 1M input tokens, $0.24 / 1M output tokens; Lambda x86_64 256MB; DynamoDB on-demand; S3 PUTs):

| Component | Measured Usage (Eval Run) | Estimated Cost (USD) |
|---|---|---:|
| Bedrock (`us.amazon.nova-lite-v1:0`) — 240 call traces (210 LLM calls) | 217,901 in / 44,769 out tokens | $0.023819 |
| Bedrock — 4 IVR XML flow docs | 3,245 in / 1,033 out tokens | $0.000443 |
| Bedrock — 3 live Query API calls | 6,829 in / 1,536 out tokens | $0.000778 |
| AWS Lambda + DynamoDB + S3 (eval run) | 240 traces + 4 apps + 5 API calls | $0.003755 |
| **Total Measured Project Spend** | **Full deployment + eval** | **$0.0288 (~$0.03)** |
| **Unit Economics (Eval Mix: 87.5% failed)** | **Per 1,000 calls** | **$0.1149 / 1,000 calls** |
| **Projected Production Mix (10% failed, 90% fast-path)** | **Per 1,000 calls** | **~$0.016 / 1,000 calls** |

---

## CI/CD (verified on GitHub)

Verified on GitHub-hosted runners on 2026-12-31 (Cairo time, UTC+2). The deploy job assumes the shared IAM role `gaser-portfolio-github-actions` through GitHub OIDC (`secrets.AWS_ROLE_ARN`, masked in logs together with the account ID). Its telecom policy is limited to `telecom-ops-copilot-*` resources and the `telecom-ops-copilot/` state key in the shared S3 backend (`vars.TF_STATE_BUCKET`).

| Run | Trigger | Conclusion | Duration | What it proved |
|---|---|---|---|---|
| [CI on push](https://github.com/Gaser98/telecom-ops-copilot/actions/runs/52870518428) | push | failure | 23s | Found a real bug: `pytest` (console script) did not put the repo root on `sys.path`, so tests importing `scripts.*` failed to collect. Fixed by adding `.` to `pythonpath`. |
| [Deploy attempt](https://github.com/Gaser98/telecom-ops-copilot/actions/runs/52871303261) | `workflow_dispatch` apply | failure | 42s | Found a second bug: Terraform 1.9.8 rejects `use_lockfile` for the S3 backend. Workflow now uses Terraform 1.10.5. |
| [CI on push](https://github.com/Gaser98/telecom-ops-copilot/actions/runs/52871608504) | push | success | 51s | ruff, 5 unit tests, `terraform fmt` and `validate` pass. |
| [Deploy + smoke test](https://github.com/Gaser98/telecom-ops-copilot/actions/runs/52871610589) | `workflow_dispatch` apply | success | 3m 24s | Tests passed, Terraform created 29 resources. Smoke test uploaded the fictional `northline-care` CCXML/VoiceXML app plus its trigger and one labeled trace: `GET /flows/northline-care` returned 200 with the generated flow, and `GET /stats` reported 1 ingested call. |
| [Destroy](https://github.com/Gaser98/telecom-ops-copilot/actions/runs/52872407098) | `workflow_dispatch` destroy | success | 1m 29s | Terraform destroyed all 29 resources. A later check found no remaining Lambda, DynamoDB, SQS, S3 or log resources for the project. |

## Limitations & Next Steps

1. **Synthetic benchmark ceiling:** The 100% in-distribution classification and flow-extraction accuracy reflects a cleanly structured synthetic dataset. The held-out numbers above are the ones to judge the system by. Real carrier traces introduce multi-fault cascades, truncated SBC logs, proprietary SIP Reason headers, and dynamic server-generated VXML (JSP/PHP) where static XML parsing cannot resolve runtime-computed URLs without runtime instrumentation.
2. **Burst queueing latency:** Direct S3 -> Lambda event notifications experienced 35–65s queueing delays when 240 files were uploaded in about 1s. This is now buffered through SQS (batch size 10, DLQ, concurrent processing inside each batch), which brought p95 to about 9–12s across three runs. The p99 still reaches 25–29s, so a tail remains.
3. **API authentication:** The HTTP API Gateway endpoint has no auth for quick portfolio demo testing; production deployments should enable IAM auth, Cognito JWT authorizer, or private API Gateway.
4. **CI/CD validation status:** `.github/workflows/ci-cd.yml` has been executed on GitHub Actions, including deploy, smoke test and destroy (see **CI/CD (verified on GitHub)**).

---

## Agent Notes

- **Entry point for modifying trace logic:** `src/shared/parser.py` (deterministic signals) and `src/shared/taxonomy.py` (root-cause classes). Update `scripts/generate_traces.py` and `tests/test_parser.py` in lockstep if adding new classes.
- **Entry point for modifying IVR XML flow logic:** `src/shared/flow_parser.py`. Keep all node/edge/issue extraction strictly deterministic; Bedrock (`BedrockCopilotClient.describe_flow_graph`) must only populate `app_summary` and `node.description` for existing `node_id`s.
- **Terraform state:** Local state (`infra/terraform.tfstate`) is gitignored. Never commit state files, `.tfvars`, or AWS account identifiers.
