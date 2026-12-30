# Northline Mobile (fictional operator)

Northline Mobile is a fictional mobile operator written from scratch for this project. Nothing here is copied or adapted from a real operator.

It contains three multi-document IVR applications in a production-like style:

- `northline-selfservice/`: balance, bundles, and recharge, with shared root documents and a subdialog chain.
- `northline-sim-services/`: SIM swap and PUK handling, with dynamic navigation targets and inline scripts.
- `northline-care/`: roaming, complaint routing, and outbound callback, with catch hierarchies and submits to `example.invalid`.

`traces/` holds 43 labeled call traces with realistic messiness (missing lines, vendor-style reason phrases, compound faults). `ground_truth_flows.json` and `traces/ground_truth_labels.json` are the frozen labels. `MANIFEST.sha256` records their hashes.

Regenerate the traces with:

```bash
python samples/fictional-operator/generate_traces.py
```

Evaluate on the deployed stack with:

```bash
PYTHONPATH=scripts python scripts/run_holdout_eval.py --set fictional --out eval/fictional_results.json
```

All hostnames use `example.net`, `example.com`, or `example.invalid`. Phone numbers and addresses are reserved documentation ranges.
