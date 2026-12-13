"""Token, cost and latency tracking for LLM calls and Google Places requests."""

import time
from contextlib import contextmanager

# USD per million tokens. Cache write = 5-minute TTL rate.
PRICING = {
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
}
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens")


def llm_cost(model: str, usage: dict) -> float | None:
    price = PRICING.get(model)
    if price is None:
        return None
    return (
        usage.get("input_tokens", 0) * price["input"]
        + usage.get("output_tokens", 0) * price["output"]
        + usage.get("cache_write_tokens", 0) * price["cache_write"]
        + usage.get("cache_read_tokens", 0) * price["cache_read"]
    ) / 1_000_000


def usage_dict(usage) -> dict:
    """Normalizes an Anthropic usage object."""
    return {
        "input_tokens": getattr(usage, "input_tokens", 0) or 0,
        "output_tokens": getattr(usage, "output_tokens", 0) or 0,
        "cache_write_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
        "cache_read_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
    }


def llm_records(records: list[dict]) -> list[dict]:
    """LLM call records that carry token usage (a call that failed before a response has none)."""
    return [r for r in records if r["kind"] == "llm" and "usage" in r]


def error_text(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


class Metrics:
    def __init__(self) -> None:
        self.records: list[dict] = []

    @contextmanager
    def track(self, kind: str, name: str, **fields):
        """Times the block. The caller adds fields (usage, cache_hit, ...) to the yielded dict."""
        record = {"kind": kind, "name": name, **fields}
        start = time.perf_counter()
        try:
            yield record
        except Exception as exc:
            record["error"] = error_text(exc)
            raise
        finally:
            record["latency_ms"] = round((time.perf_counter() - start) * 1000)
            if kind == "llm" and "usage" in record:
                cost = llm_cost(record.get("model", ""), record["usage"])
                record["cost_usd"] = round(cost, 6) if cost is not None else None
            self.records.append(record)

    def record(self, kind: str, name: str, **fields) -> None:
        """An untimed event, e.g. why the reviews step fell back to the snapshot."""
        self.records.append({"kind": kind, "name": name, **fields})

    def summary(self) -> dict:
        llm = llm_records(self.records)
        places = [r for r in self.records if r["kind"] == "places"]
        return {
            "llm_calls": len(llm),
            **{field: sum(r["usage"].get(field, 0) for r in llm) for field in TOKEN_FIELDS},
            "llm_cost_usd": round(sum(r.get("cost_usd") or 0 for r in llm), 5),
            "llm_latency_ms": sum(r["latency_ms"] for r in llm),
            "places_requests": sum(1 for r in places if not r.get("cache_hit")),
            "places_cache_hits": sum(1 for r in places if r.get("cache_hit")),
            "places_latency_ms": sum(r["latency_ms"] for r in places),
        }

    def format_summary(self) -> str:
        s = self.summary()
        return (
            f"LLM calls: {s['llm_calls']} | tokens in {s['input_tokens']} / out {s['output_tokens']} "
            f"/ cache write {s['cache_write_tokens']} / cache read {s['cache_read_tokens']} | "
            f"cost ${s['llm_cost_usd']:.4f} | LLM time {s['llm_latency_ms'] / 1000:.1f}s | "
            f"Places: {s['places_requests']} request(s), {s['places_cache_hits']} cache hit(s), "
            f"{s['places_latency_ms'] / 1000:.1f}s"
        )
