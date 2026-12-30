# AGENTS.md

**Single source of truth:** Read [`README.md`](./README.md) before making any changes.

## Key Conventions for AI Agents
- **Architecture:** Hybrid deterministic + AWS Bedrock (`us.amazon.nova-lite-v1:0`). Deterministic parsers (`src/shared/parser.py`, `src/shared/flow_parser.py`) extract all structure, telemetry, graph nodes/edges, and static issues. Bedrock is strictly constrained to root-cause summarization/classification over parsed evidence, plain-language flow descriptions (never inventing nodes/edges), and grounded Q&A over DynamoDB aggregations.
- **Data hygiene:** 100% synthetic generic telecom data only (RFC 5737 IPs, RFC 2606 domains, `+1-555-01xx` numbers). Never add real carrier logs, proprietary scripts, AWS account IDs, ARNs with account numbers, or secrets.
- **Packaging:** `src/` is zipped directly by Terraform (`archive_file`) for Python 3.12 Lambda using only stdlib + Lambda's built-in `boto3`. Do not add third-party runtime dependencies to `src/ingest_lambda`, `src/flow_lambda`, or `src/query_lambda` without adding a Lambda layer.
- **Verification commands:**
  - Lint: `ruff check src scripts tests`
  - Tests: `PYTHONPATH=src:. pytest -v`
  - Terraform: `cd infra && terraform fmt -check -recursive && terraform validate`
- **Resource tagging & teardown:** Every AWS resource must carry `Project=telecom-ops-copilot` and `Owner=gaser-portfolio` (via Terraform `default_tags`). Always run `terraform destroy` when finished testing.
