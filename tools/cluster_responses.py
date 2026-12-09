"""Group every recorded API response into clusters, so each kind of output is handled once.

Reads observations/*/requests.jsonl (probe.py) and observations/*/edge_results.jsonl (edge_probe.py),
plus observations/*/events.json for event payloads. Writes observations/clusters.json and prints a table.

A cluster key is: endpoint + HTTP status + signature, where the signature is
  - for an error body: the message with times/numbers/ids replaced by placeholders
  - for a success body: the sorted top-level keys (the shape)
  - for a transport failure: the exception type

Usage: python tools/cluster_responses.py
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OBS = ROOT / "observations"


def endpoint(method: str, path: str) -> str:
    p = "/" + path.lstrip("/").split("?")[0].rstrip("/")
    return f"{method.upper()} {p}"


def normalise(text: str) -> str:
    text = re.sub(r"\b\d{1,2}:\d{2}(?:\s?[ap]m)?\b", "<time>", text, flags=re.I)
    text = re.sub(r"\b[BMER]\d+\b", "<id>", text)
    text = re.sub(r"\b\d+\b", "<n>", text)
    return text


def signature(status, body, error) -> str:
    if status is None:
        return f"transport: {(error or 'unknown').split(':')[0]}"
    if isinstance(body, dict) and "error" in body:
        return "error: " + normalise(str(body["error"]))
    if isinstance(body, dict):
        return "shape: {" + ", ".join(sorted(body)) + "}"
    if isinstance(body, list):
        return "shape: [list]"
    return f"raw: {str(body)[:60]}"


def records():
    for f in sorted(OBS.glob("*/requests.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            yield f.parent.name, r["method"], r["path"], r.get("body"), r.get("status"), r.get("response"), r.get("error"), r.get("ms"), None
    for f in sorted(OBS.glob("*/edge_results.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r.get("skipped"):
                continue
            req = r.get("request") or {}
            if "method" not in req:  # multi-request scenarios store a list
                continue
            yield f.parent.name, req["method"], req["path"], req.get("body"), r.get("status"), r.get("body"), r.get("error"), r.get("ms"), r.get("name")


def main() -> None:
    clusters: dict[tuple, dict] = {}
    for run, method, path, req_body, status, body, error, ms, scenario in records():
        key = (endpoint(method, path), status, signature(status, body, error))
        c = clusters.setdefault(key, {"endpoint": key[0], "status": key[1], "signature": key[2],
                                      "count": 0, "runs": set(), "scenarios": set(), "examples": [], "ms": []})
        c["count"] += 1
        c["runs"].add(run)
        if scenario:
            c["scenarios"].add(scenario)
        if ms:
            c["ms"].append(ms)
        if len(c["examples"]) < 2:
            c["examples"].append({"request": req_body, "path": path, "response": body})

    # event payload clusters
    events = defaultdict(lambda: {"count": 0, "keys": set(), "example": None})
    for f in sorted(OBS.glob("*/events.json")):
        for e in json.loads(f.read_text(encoding="utf-8")):
            ev = events[e.get("type")]
            ev["count"] += 1
            ev["keys"].add(tuple(sorted((e.get("data") or {}).keys())))
            ev["example"] = ev["example"] or e

    out = []
    for c in sorted(clusters.values(), key=lambda c: (c["endpoint"], c["status"] or 0, c["signature"])):
        ms = sorted(c.pop("ms"))
        c["ms_median"] = ms[len(ms) // 2] if ms else None
        c["runs"], c["scenarios"] = sorted(c["runs"]), sorted(c["scenarios"])
        out.append(c)
    ev_out = {t: {"count": v["count"], "data_keys": [list(k) for k in v["keys"]], "example": v["example"]} for t, v in events.items()}
    (OBS / "clusters.json").write_text(json.dumps({"responses": out, "events": ev_out}, indent=2, ensure_ascii=False), encoding="utf-8")

    width = max(len(c["endpoint"]) for c in out)
    for c in out:
        print(f"{c['endpoint']:<{width}}  {str(c['status']):>4}  x{c['count']:<4} {c['signature'][:110]}")
    print("\nEvents:")
    for t, v in ev_out.items():
        print(f"  {t:<20} x{v['count']:<4} keys={v['data_keys']}")
    print(f"\n{len(out)} response clusters -> {OBS / 'clusters.json'}")


if __name__ == "__main__":
    main()
