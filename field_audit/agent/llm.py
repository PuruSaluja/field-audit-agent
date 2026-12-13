"""The two LLM calls: analyze (questions / draft findings / observations) and finalize.

Structured output uses the API's JSON-schema output format (forced tool use is rejected
by claude-sonnet-5-5). Static content (system rules, then brand standards) comes first
and carries cache_control, so it is served from the prompt cache on repeat calls.
"""

import functools
import hashlib
import json
import re
from collections.abc import Callable

import anthropic
from pydantic import BaseModel, ValidationError

from field_audit.core.schemas import AnalyzeResult, Evidence, FinalizeResult, Review, TenantConfig
from field_audit.core.tenants import standards_text
from field_audit.metrics import Metrics, usage_dict
from field_audit.settings import MODEL, PROMPTS_DIR

MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"
EFFORT = {"analyze": "low", "finalize": "medium"}   # analyze is latency-sensitive (consultant waiting on site)
_VERSION_RE = re.compile(r"^<!--\s*version:\s*(\S+)\s*-->\s*\n")

OnText = Callable[[str], None]


class AgentError(RuntimeError):
    """A call that produced no usable result. `raw_outputs` keeps every attempt's raw text for the audit log."""

    def __init__(self, message: str, raw_outputs: list[dict] | None = None) -> None:
        super().__init__(message)
        self.raw_outputs = raw_outputs or []


@functools.cache
def _client() -> anthropic.Anthropic:
    """One shared client so calls reuse connections; created on first use, so a missing key fails at call time."""
    return anthropic.Anthropic()


def _ignore_text(_: str) -> None:
    """Default progress callback: do nothing with streamed text."""


def load_prompt(name: str) -> tuple[str, str]:
    """Returns (prompt text without the header line, version such as 'v1+3fa2c1d0')."""
    raw = (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
    match = _VERSION_RE.match(raw)
    label = match.group(1) if match else "unversioned"
    text = raw[match.end():] if match else raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return text.strip(), f"{label}+{digest}"


def prompt_versions() -> dict[str, str]:
    return {name: load_prompt(name)[1] for name in ("system", "analyze", "finalize")}


def _system_blocks(tenant: TenantConfig) -> list[dict]:
    system_text, _ = load_prompt("system")
    return [
        {"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}},
        {
            "type": "text",
            "text": f"<brand_standards>\n{standards_text(tenant.tenant_id)}\n</brand_standards>",
            "cache_control": {"type": "ephemeral"},
        },
    ]


def _render_visit(evidence: list[Evidence], reviews: list[Review] | None, review_sample: str) -> str:
    ev = [e.model_dump() for e in evidence]
    parts = ["<evidence>", json.dumps(ev, indent=1, ensure_ascii=False), "</evidence>"]
    if reviews is None:
        parts += ["<reviews>", "Not loaded yet for this pass.", "</reviews>"]
    else:
        rv = [{"id": r.id, "rating": r.rating, "published": r.publish_time.date().isoformat(), "text": r.text}
              for r in reviews]
        parts += [f"<reviews sample=\"{review_sample}\">", json.dumps(rv, indent=1, ensure_ascii=False), "</reviews>"]
    return "\n".join(parts)


def _stream_once(name: str, system: list[dict], content: str, schema: dict, metrics: Metrics, attempt: int,
                 on_text: OnText):
    """One streamed request; returns the final message and records usage and latency."""
    with metrics.track("llm", name, model=MODEL, attempt=attempt) as record:
        with _client().beta.messages.stream(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": EFFORT[name], "format": {"type": "json_schema", "schema": schema}},
            betas=[FALLBACK_BETA],
            fallbacks="default",
        ) as stream:
            for text in stream.text_stream:
                on_text(text)
            message = stream.get_final_message()
        record["usage"] = usage_dict(message.usage)
        record["served_by"] = message.model
        record["request_id"] = getattr(message, "_request_id", None)
    return message


def _raise_on_bad_stop(name: str, message, raw_outputs: list[dict]) -> None:
    if message.stop_reason == "refusal":
        raise AgentError(f"{name}: the model declined this request ({getattr(message, 'stop_details', None)})",
                         raw_outputs)
    if message.stop_reason == "max_tokens":
        raise AgentError(f"{name}: output hit max_tokens ({MAX_TOKENS}) before finishing", raw_outputs)


def _call[ResultT: BaseModel](
    name: str,
    output_model: type[ResultT],
    tenant: TenantConfig,
    evidence: list[Evidence],
    reviews: list[Review] | None,
    review_sample: str,
    metrics: Metrics,
    on_text: OnText | None,
) -> tuple[ResultT, list[dict]]:
    """Runs one pass; on a schema validation error, retries once with the error appended, then fails loudly."""
    instructions, _ = load_prompt(name)
    user_content = f"{instructions}\n\n{_render_visit(evidence, reviews, review_sample)}"
    system = _system_blocks(tenant)
    schema = anthropic.transform_schema(output_model)
    raw_outputs: list[dict] = []
    content = user_content

    for attempt in (1, 2):
        try:
            message = _stream_once(name, system, content, schema, metrics, attempt, on_text or _ignore_text)
        except anthropic.APIError as exc:    # network, timeout or API error, after the SDK's own retries
            raise AgentError(f"{name}: could not reach the AI service ({type(exc).__name__}). Your notes are kept; "
                             "please try again.", raw_outputs) from exc
        text = "".join(block.text for block in message.content if block.type == "text")
        raw_outputs.append({"call": name, "attempt": attempt, "model": message.model,
                            "stop_reason": message.stop_reason, "text": text})
        _raise_on_bad_stop(name, message, raw_outputs)
        try:
            return output_model.model_validate_json(text), raw_outputs
        except ValidationError as exc:
            if attempt == 2:
                raise AgentError(f"{name}: output failed validation twice: {exc}", raw_outputs) from exc
            content = (
                f"{user_content}\n\nYour previous reply failed schema validation:\n{exc}\n"
                "Return a reply that matches the schema exactly."
            )
    raise AgentError(f"{name}: no result", raw_outputs)   # unreachable


def analyze(
    tenant: TenantConfig,
    evidence: list[Evidence],
    reviews: list[Review] | None,
    review_sample: str,
    metrics: Metrics,
    on_text: OnText | None = None,
) -> tuple[AnalyzeResult, list[dict]]:
    """Call 1. `reviews=None` means the reviews fetch has not finished; they go to call 2 instead."""
    return _call("analyze", AnalyzeResult, tenant, evidence, reviews, review_sample, metrics, on_text)


def finalize(
    tenant: TenantConfig,
    evidence: list[Evidence],
    reviews: list[Review],
    review_sample: str,
    metrics: Metrics,
) -> tuple[FinalizeResult, list[dict]]:
    """Call 2. `evidence` already includes the consultant's answers (source consultant_answer)."""
    return _call("finalize", FinalizeResult, tenant, evidence, reviews, review_sample, metrics, None)
