"""One JSON log per run: what the agent looked at, what it wrote, what it cost.

Written to agent/drafts/<run_id>/run_log.json after every event, so a crash or Ctrl-C still
leaves a log of everything up to that point.
"""

import json
import time
from datetime import datetime, timezone

# USD per million tokens. Prompt cache writes (5-minute TTL) cost 1.25x input; reads are
# the cached rate. Source: Anthropic pricing, checked 2026-12-14.
PRICES = {
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
}


def cost_usd(model, usage):
    p = PRICES.get(model)
    if p is None:
        return None    # a model we have no price for (e.g. a fallback): log tokens, flag cost
    return round((
        usage.get("input_tokens", 0) * p["input"]
        + usage.get("output_tokens", 0) * p["output"]
        + usage.get("cache_creation_input_tokens", 0) * p["cache_write"]
        + usage.get("cache_read_input_tokens", 0) * p["cache_read"]
    ) / 1_000_000, 6)


class RunLog:
    def __init__(self, path, **meta):
        self.path = path
        self.started = time.monotonic()
        self.data = {
            "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **meta,
            "events": [],
            "totals": {"api_calls": 0, "input_tokens": 0, "output_tokens": 0,
                       "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0,
                       "cost_usd": 0.0},
            "outcome": "running",
        }
        self._write()

    def event(self, kind, **fields):
        self.data["events"].append({"t": round(time.monotonic() - self.started, 1),
                                    "type": kind, **fields})
        self._write()

    def api_call(self, response):
        usage = {k: getattr(response.usage, k, 0) or 0 for k in
                 ("input_tokens", "output_tokens", "cache_creation_input_tokens",
                  "cache_read_input_tokens")}
        cost = cost_usd(response.model, usage)
        totals = self.data["totals"]
        totals["api_calls"] += 1
        for k, v in usage.items():
            totals[k] += v
        if cost is None:
            totals["cost_incomplete"] = True
        else:
            totals["cost_usd"] = round(totals["cost_usd"] + cost, 6)
        thinking = [b.thinking for b in response.content
                    if b.type == "thinking" and getattr(b, "thinking", "")]
        text = [b.text for b in response.content if b.type == "text"]
        self.event("api_call", model=response.model, request_id=response._request_id,
                   stop_reason=response.stop_reason, usage=usage, cost_usd=cost,
                   thinking_summary=thinking, text=text)

    def finish(self, outcome, **fields):
        self.data["outcome"] = outcome
        self.data["duration_s"] = round(time.monotonic() - self.started, 1)
        self.data.update(fields)
        self._write()

    def _write(self):
        self.path.write_text(json.dumps(self.data, indent=2, default=str))
