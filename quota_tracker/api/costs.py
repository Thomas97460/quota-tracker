"""What a token row would cost at API prices, as SQL over ``token_usage_history``.

One definition for every route: the input, the cache (reads, 5-minute and
1-hour writes, each at its own price) and the billed output (Codex's reasoning
is kept apart from its output, so it is added back), times the fast-mode
multiplier for fast requests.
"""

from __future__ import annotations

from quota_tracker.config import ModelPricing, ResolvedPricing

# Thinking-level variants the Antigravity CLI records in the model ID.
_ANTIGRAVITY_EFFORT_MODELS = {
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-hydrogen",
    "gemini-4-argon",
}
_EFFORTS = ("low", "medium", "high", "xhigh")
PARTS = ("input", "cached", "output")


def billed_output(t: str = "") -> str:
    """SQL for the output tokens a row is billed for (``t``: the table's prefix)."""

    return (
        f"({t}output_tokens + CASE WHEN {t}provider_id = 'codex' "
        f"THEN {t}reasoning_tokens ELSE 0 END)"
    )


def _part_sql(part: str, p: ResolvedPricing, t: str) -> str:
    """SQL for one part of a row's cost, in USD per token times 1M."""

    if part == "input":
        return f"{t}input_tokens * {p.input_1m}"
    if part == "cached":
        return (
            f"(({t}cached_tokens - {t}cache_write_5m_tokens - {t}cache_write_1h_tokens) "
            f"* {p.cache_read_1m} + "
            f"{t}cache_write_5m_tokens * {p.cache_write_5m_1m} + "
            f"{t}cache_write_1h_tokens * {p.cache_write_1h_1m})"
        )
    return f"{billed_output(t)} * {p.output_1m}"


def _condition(key: str, configured: set[str], t: str) -> str | None:
    """SQL condition matching the rows one ``provider:model`` price applies to."""

    if ":" not in key:
        return None
    pid, model = key.split(":", 1)
    m_esc = model.replace("'", "''").lower()
    p_esc = pid.replace("'", "''").lower()
    names = [f"'{m_esc}'"]
    if p_esc == "antigravity" and m_esc in _ANTIGRAVITY_EFFORT_MODELS:
        names.extend(
            f"'{m_esc}-{effort}'"
            for effort in _EFFORTS
            if f"{p_esc}:{m_esc}-{effort}" not in configured
        )
    return (
        f"WHEN LOWER({t}provider_id) = '{p_esc}' "
        f"AND LOWER({t}model_name) IN ({', '.join(names)}) THEN "
    )


def row_cost(pricing: dict[str, ModelPricing], part: str | None = None, t: str = "") -> str:
    """SQL for what one row costs in USD: one part of it, or all of it (``part=None``)."""

    configured = {key.lower() for key in pricing}
    cases = []
    for key, model_pricing in pricing.items():
        condition = _condition(key, configured, t)
        if condition is None:
            continue
        p = model_pricing.resolved(key.split(":", 1)[0])
        body = " + ".join(_part_sql(name, p, t) for name in (PARTS if part is None else (part,)))
        speed = f"CASE WHEN {t}speed = 'fast' THEN {p.fast_multiplier} ELSE 1.0 END"
        cases.append(f"{condition} ({body}) * {speed} / 1000000.0")
    if not cases:
        return "0.0"
    return "CASE " + " ".join(cases) + " ELSE 0.0 END"
