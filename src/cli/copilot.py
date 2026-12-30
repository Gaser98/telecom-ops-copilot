#!/usr/bin/env python3
"""CLI for querying the deployed Telecom Ops Copilot API."""

from __future__ import annotations

import argparse
import json
import os
import sys

import requests


def main() -> int:
    parser = argparse.ArgumentParser(description="Telecom Ops Copilot CLI")
    parser.add_argument(
        "--api-url",
        default=os.environ.get("COPILOT_API_URL", ""),
        help="Deployed API Gateway base URL (or set COPILOT_API_URL)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    q_cmd = sub.add_parser("query", help="Ask a natural-language ops question")
    q_cmd.add_argument("question", help="Question, e.g. 'why did calls to billing-ivr fail between 10:00 and 11:00?'")
    q_cmd.add_argument("--ivr-service", default=None)
    q_cmd.add_argument("--start-time", default=None, help="HH:MM UTC")
    q_cmd.add_argument("--end-time", default=None, help="HH:MM UTC")
    q_cmd.add_argument("--json", action="store_true", dest="as_json")

    s_cmd = sub.add_parser("stats", help="Get aggregated incident stats")
    s_cmd.add_argument("--ivr-service", default=None)

    f_cmd = sub.add_parser("flow", help="Get documented IVR call flow JSON")
    f_cmd.add_argument("app_id", help="IVR app ID, e.g. billing-ivr")

    args = parser.parse_args()
    base = args.api_url.rstrip("/")
    if not base:
        print("Error: --api-url or COPILOT_API_URL is required.", file=sys.stderr)
        return 1

    if args.command == "query":
        body = {"question": args.question}
        if args.ivr_service:
            body["ivr_service"] = args.ivr_service
        if args.start_time:
            body["start_time"] = args.start_time
        if args.end_time:
            body["end_time"] = args.end_time
        resp = requests.post(f"{base}/query", json=body, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if args.as_json:
            print(json.dumps(data, indent=2))
        else:
            print(f"Question: {data['question']}")
            print(f"Filters:  {json.dumps(data['filters'])}")
            print(f"Matched:  {data['stats']['failed_or_degraded_calls']} failed / {data['stats']['total_calls_in_window']} total calls\n")
            print(data["answer"])
        return 0

    if args.command == "stats":
        params = {"ivr_service": args.ivr_service} if args.ivr_service else {}
        resp = requests.get(f"{base}/stats", params=params, timeout=30)
        resp.raise_for_status()
        print(json.dumps(resp.json(), indent=2))
        return 0

    if args.command == "flow":
        resp = requests.get(f"{base}/flows/{args.app_id}", timeout=30)
        resp.raise_for_status()
        print(json.dumps(resp.json(), indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
