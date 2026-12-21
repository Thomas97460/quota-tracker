"""Configuration schema, persistence, and sanitization helpers."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from quota_tracker.paths import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_DB_PATH,
    DEFAULT_WEB_HOST,
    DEFAULT_WEB_PORT,
)


class ProviderConfig(BaseModel):
    """Provider-specific safe configuration."""

    enabled: bool = True
    home_path: str
    active_probe_enabled: bool = True
    passive_sync_enabled: bool = True
    safe_options: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class ModelPricing(BaseModel):
    """Token pricing per 1M tokens in USD.

    ``cached_1m`` prices cache reads. The optional prices default by provider
    (``resolved``): cache writes at 1.25x (5 minutes) and 2x (1 hour) the input
    price for Anthropic models, the input price elsewhere; fast mode at 6x for
    Anthropic models, 1x elsewhere.
    """

    input_1m: float = 0.0
    output_1m: float = 0.0
    cached_1m: float = 0.0
    cache_write_5m_1m: float | None = None
    cache_write_1h_1m: float | None = None
    fast_multiplier: float | None = None

    def resolved(self, provider_id: str) -> ResolvedPricing:
        """Return every price, the optional ones defaulted for this provider."""

        anthropic = provider_id == "claude"
        return ResolvedPricing(
            input_1m=self.input_1m,
            output_1m=self.output_1m,
            cache_read_1m=self.cached_1m,
            cache_write_5m_1m=(
                self.cache_write_5m_1m
                if self.cache_write_5m_1m is not None
                else self.input_1m * (1.25 if anthropic else 1.0)
            ),
            cache_write_1h_1m=(
                self.cache_write_1h_1m
                if self.cache_write_1h_1m is not None
                else self.input_1m * (2.0 if anthropic else 1.0)
            ),
            fast_multiplier=(
                self.fast_multiplier
                if self.fast_multiplier is not None
                else (6.0 if anthropic else 1.0)
            ),
        )


class ResolvedPricing(BaseModel):
    """Every price of one model, per 1M tokens in USD, nothing left to default."""

    input_1m: float
    output_1m: float
    cache_read_1m: float
    cache_write_5m_1m: float
    cache_write_1h_1m: float
    fast_multiplier: float


def get_default_pricing() -> dict[str, ModelPricing]:
    """Return default standard/default-tier pricing as of 2026-12-21."""

    # Key format: "provider_id:model_name"
    # Prices are per 1M tokens in USD.
    defaults = {
        # Short-context text rates from developers.openai.com/api/docs/pricing.
        # Codex transcripts record cache writes in the first bucket, priced at 30m.
        "codex:gpt-6.3-astra": ModelPricing(
            input_1m=8.00,
            cached_1m=0.40,
            output_1m=40.00,
            cache_write_5m_1m=10.00,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6.2-astra": ModelPricing(
            input_1m=8.00,
            cached_1m=0.4,
            output_1m=40.00,
            cache_write_5m_1m=10.00,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6.2-sol": ModelPricing(
            input_1m=2.00,
            cached_1m=0.1,
            output_1m=10.00,
            cache_write_5m_1m=2.50,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6.1-terra": ModelPricing(
            input_1m=1.00,
            cached_1m=0.05,
            output_1m=5.00,
            cache_write_5m_1m=1.25,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6.1-sol": ModelPricing(
            input_1m=2.00,
            cached_1m=0.10,
            output_1m=10.00,
            cache_write_5m_1m=2.50,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6-astra": ModelPricing(
            input_1m=10.00,
            cached_1m=1.00,
            output_1m=50.00,
            cache_write_5m_1m=12.50,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6-sol": ModelPricing(
            input_1m=2.00,
            cached_1m=0.20,
            output_1m=10.00,
            cache_write_5m_1m=2.50,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6-luna": ModelPricing(
            input_1m=0.10,
            cached_1m=0.01,
            output_1m=0.50,
            cache_write_5m_1m=0.125,
            fast_multiplier=2.0,
        ),
        "codex:gpt-reserve": ModelPricing(input_1m=0.10, cached_1m=0.01, output_1m=0.50),
        "codex:gpt-5.6": ModelPricing(
            input_1m=5.00,
            cached_1m=0.5,
            output_1m=30.00,
            cache_write_5m_1m=6.25,
            fast_multiplier=2.0,
        ),
        "codex:gpt-5.6-sol": ModelPricing(
            input_1m=5.00,
            cached_1m=0.5,
            output_1m=30.00,
            cache_write_5m_1m=6.25,
            fast_multiplier=2.0,
        ),
        "codex:gpt-5.6-terra": ModelPricing(
            input_1m=2.00,
            cached_1m=0.20,
            output_1m=12.00,
            cache_write_5m_1m=2.50,
            fast_multiplier=2.0,
        ),
        "codex:gpt-5.6-luna": ModelPricing(
            input_1m=0.20,
            cached_1m=0.02,
            output_1m=1.20,
            cache_write_5m_1m=0.25,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6.3-astra-law": ModelPricing(
            input_1m=8.00, cached_1m=0.40, output_1m=40.00, cache_write_5m_1m=10.00
        ),
        "codex:gpt-6.2-astra-law": ModelPricing(
            input_1m=8.00, cached_1m=0.4, output_1m=40.00, cache_write_5m_1m=10.00
        ),
        "codex:gpt-6-astra-law": ModelPricing(input_1m=10.00, cached_1m=1, output_1m=50.00),
        "codex:gpt-6.3-astra-healthcare": ModelPricing(
            input_1m=8.00,
            cached_1m=0.40,
            output_1m=40.00,
            cache_write_5m_1m=10.00,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6.2-astra-healthcare": ModelPricing(
            input_1m=8.00,
            cached_1m=0.40,
            output_1m=40.00,
            cache_write_5m_1m=10.00,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6.2-sol-healthcare": ModelPricing(
            input_1m=2.00,
            cached_1m=0.10,
            output_1m=10.00,
            cache_write_5m_1m=2.50,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6-astra-healthcare": ModelPricing(
            input_1m=10.00, cached_1m=1.00, output_1m=50.00, fast_multiplier=2.0
        ),
        "codex:gpt-6.1-sol-healthcare": ModelPricing(
            input_1m=2.00, cached_1m=0.10, output_1m=10.00, fast_multiplier=2.0
        ),
        "codex:gpt-6.1-terra-healthcare": ModelPricing(
            input_1m=1.00,
            cached_1m=0.05,
            output_1m=5.00,
            cache_write_5m_1m=1.25,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6-luna-healthcare": ModelPricing(
            input_1m=0.10,
            cached_1m=0.01,
            output_1m=0.50,
            cache_write_5m_1m=0.125,
            fast_multiplier=2.0,
        ),
        "codex:gpt-6-rosalind": ModelPricing(
            input_1m=10.00, cached_1m=1, output_1m=50.00, cache_write_5m_1m=12.50
        ),
        "codex:gpt-rosalind-research": ModelPricing(input_1m=5.00, cached_1m=0.5, output_1m=25.00),
        "codex:gpt-rosalind-discovery": ModelPricing(input_1m=5.00, cached_1m=0.5, output_1m=25.00),
        "codex:gpt-6.2-cyber": ModelPricing(
            input_1m=40.00, cached_1m=2.00, output_1m=200.00, cache_write_5m_1m=50.00
        ),
        "codex:gpt-6-cyber": ModelPricing(
            input_1m=20.00, cached_1m=2, output_1m=100.00, cache_write_5m_1m=25.00
        ),
        "codex:gpt-5.6-cyber": ModelPricing(
            input_1m=12.50, cached_1m=1.25, output_1m=75.00, cache_write_5m_1m=15.625
        ),
        "codex:gpt-5.5-cyber-preview": ModelPricing(
            input_1m=12.50, cached_1m=1.25, output_1m=75.00
        ),
        "codex:gpt-daybreak-red-latest": ModelPricing(
            input_1m=12.50, cached_1m=1.25, output_1m=75.00, cache_write_5m_1m=15.625
        ),
        "codex:gpt-daybreak-blue-latest": ModelPricing(
            input_1m=5.00, cached_1m=0.5, output_1m=30.00, cache_write_5m_1m=6.25
        ),
        "codex:gpt-5.3-chat-latest": ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.00),
        "codex:daybreak-blue": ModelPricing(input_1m=5.00, cached_1m=0.5, output_1m=30.00),
        "codex:daybreak-red": ModelPricing(input_1m=12.50, cached_1m=1.25, output_1m=75.00),
        "codex:gpt-5.5-rosalind": ModelPricing(input_1m=5.00, cached_1m=0.5, output_1m=25.00),
        "codex:gpt-5.5": ModelPricing(
            input_1m=5.00, cached_1m=0.50, output_1m=30.00, fast_multiplier=2.5
        ),
        "codex:gpt-5.5-pro": ModelPricing(input_1m=30.00, output_1m=180.00),
        "codex:gpt-5.4": ModelPricing(
            input_1m=2.50, cached_1m=0.25, output_1m=15.00, fast_multiplier=2.0
        ),
        "codex:gpt-5.4-mini": ModelPricing(
            input_1m=0.75, cached_1m=0.075, output_1m=4.50, fast_multiplier=2.0
        ),
        "codex:gpt-5.4-nano": ModelPricing(input_1m=0.20, cached_1m=0.02, output_1m=1.25),
        "codex:gpt-5.4-pro": ModelPricing(input_1m=30.00, output_1m=180.00),
        "codex:gpt-5.3-codex": ModelPricing(
            input_1m=1.75, cached_1m=0.175, output_1m=14.00, fast_multiplier=2.0
        ),
        "codex:gpt-5.3-instant": ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.00),
        "codex:gpt-5.2-codex": ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.00),
        "codex:gpt-5.2": ModelPricing(
            input_1m=1.75, cached_1m=0.175, output_1m=14.00, fast_multiplier=2.0
        ),
        "codex:gpt-5.2-pro": ModelPricing(input_1m=21.00, output_1m=168.00),
        "codex:gpt-5.1-codex": ModelPricing(input_1m=1.25, cached_1m=0.125, output_1m=10.00),
        "codex:gpt-5.1-codex-max": ModelPricing(input_1m=1.25, cached_1m=0.125, output_1m=10.00),
        "codex:gpt-5.1-codex-mini": ModelPricing(input_1m=0.25, cached_1m=0.025, output_1m=2.00),
        "codex:gpt-5.1": ModelPricing(
            input_1m=1.25, cached_1m=0.125, output_1m=10.00, fast_multiplier=2.0
        ),
        "codex:gpt-5-codex": ModelPricing(input_1m=1.25, cached_1m=0.125, output_1m=10.00),
        "codex:gpt-5": ModelPricing(input_1m=1.25, cached_1m=0.125, output_1m=10.00),
        "codex:gpt-4.1": ModelPricing(
            input_1m=2.00, cached_1m=0.50, output_1m=8.00, fast_multiplier=1.75
        ),
        "codex:gpt-4.1-mini": ModelPricing(
            input_1m=0.40, cached_1m=0.10, output_1m=1.60, fast_multiplier=1.75
        ),
        "codex:gpt-4o": ModelPricing(
            input_1m=2.50, cached_1m=1.25, output_1m=10.00, fast_multiplier=1.7
        ),
        "codex:gpt-4o-mini": ModelPricing(
            input_1m=0.15, cached_1m=0.075, output_1m=0.60, fast_multiplier=5 / 3
        ),
        "codex:chat-latest": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=30.00),
        "codex:gpt-5-search-api": ModelPricing(input_1m=1.25, cached_1m=0.125, output_1m=10.00),
        # Anthropic (platform.claude.com/docs/en/about-claude/pricing).
        "claude:claude-fable-5.2": ModelPricing(
            input_1m=8.00, cached_1m=0.2, output_1m=40.00, fast_multiplier=2.0
        ),
        "claude:claude-fable-5-2": ModelPricing(
            input_1m=8.00, cached_1m=0.2, output_1m=40.00, fast_multiplier=2.0
        ),
        "claude:claude-mythos-5.2": ModelPricing(
            input_1m=8.00, cached_1m=0.2, output_1m=40.00, fast_multiplier=2.0
        ),
        "claude:claude-mythos-5-2": ModelPricing(
            input_1m=8.00, cached_1m=0.2, output_1m=40.00, fast_multiplier=2.0
        ),
        "claude:claude-mythos-5.1": ModelPricing(input_1m=10.00, cached_1m=0.25, output_1m=50.00),
        "claude:claude-mythos-5-1": ModelPricing(input_1m=10.00, cached_1m=0.25, output_1m=50.00),
        "claude:claude-fable-5.1": ModelPricing(input_1m=10.00, cached_1m=0.25, output_1m=50.00),
        "claude:claude-fable-5-1": ModelPricing(input_1m=10.00, cached_1m=0.25, output_1m=50.00),
        "claude:claude-fable-5": ModelPricing(input_1m=10.00, cached_1m=1.00, output_1m=50.00),
        "claude:claude-mythos-5": ModelPricing(input_1m=10.00, cached_1m=1.00, output_1m=50.00),
        "claude:claude-opus-5-6": ModelPricing(
            input_1m=4.00, cached_1m=0.20, output_1m=20.00, fast_multiplier=2.0
        ),
        "claude:claude-opus-5.5": ModelPricing(
            input_1m=4.00, cached_1m=0.20, output_1m=20.00, fast_multiplier=2.0
        ),
        "claude:claude-opus-5-5": ModelPricing(
            input_1m=4.00, cached_1m=0.20, output_1m=20.00, fast_multiplier=2.0
        ),
        "claude:claude-opus-5": ModelPricing(
            input_1m=5.00, cached_1m=0.50, output_1m=25.00, fast_multiplier=2.0
        ),
        # Fast is retired on Opus 4.8; the published rate applies to its history.
        "claude:claude-opus-4-8": ModelPricing(
            input_1m=5.00, cached_1m=0.50, output_1m=25.00, fast_multiplier=2.0
        ),
        "claude:claude-opus-4-7": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "claude:claude-opus-4-6": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "claude:claude-opus-4-5": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "claude:claude-opus-4-1": ModelPricing(input_1m=15.00, cached_1m=1.50, output_1m=75.00),
        "claude:claude-sonnet-5-6": ModelPricing(input_1m=2.00, cached_1m=0.10, output_1m=10.00),
        "claude:claude-sonnet-5.5": ModelPricing(input_1m=2.00, cached_1m=0.1, output_1m=10.00),
        "claude:claude-sonnet-5-5": ModelPricing(input_1m=2.00, cached_1m=0.1, output_1m=10.00),
        "claude:claude-sonnet-5": ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=10.00),
        "claude:claude-sonnet-4-6": ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),
        "claude:claude-sonnet-4-5": ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),
        "claude:claude-sonnet-4": ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),
        "claude:claude-haiku-5.5": ModelPricing(input_1m=0.10, cached_1m=0.01, output_1m=0.50),
        "claude:claude-haiku-5-5": ModelPricing(input_1m=0.10, cached_1m=0.01, output_1m=0.50),
        "claude:claude-haiku-4-5": ModelPricing(input_1m=1.00, cached_1m=0.10, output_1m=5.00),
        "claude:claude-haiku-3.5": ModelPricing(input_1m=0.80, cached_1m=0.08, output_1m=4.00),
        "claude:claude-haiku-3": ModelPricing(input_1m=0.25, cached_1m=0.03, output_1m=1.25),
        # Anthropic snapshot IDs used in transcripts.
        "claude:claude-opus-4-5-20251101": ModelPricing(input_1m=5, cached_1m=0.5, output_1m=25),
        "claude:claude-opus-4-1-20250805": ModelPricing(input_1m=15, cached_1m=1.5, output_1m=75),
        "claude:claude-opus-4-20250514": ModelPricing(input_1m=15, cached_1m=1.5, output_1m=75),
        "claude:claude-sonnet-4-5-20250929": ModelPricing(input_1m=3, cached_1m=0.3, output_1m=15),
        "claude:claude-sonnet-4-20250514": ModelPricing(input_1m=3, cached_1m=0.3, output_1m=15),
        "claude:claude-haiku-4-5-20251001": ModelPricing(input_1m=1, cached_1m=0.1, output_1m=5),
        # Google Gemini (aistudio.google.com/docs/pricing)
        "gemini:gemini-4-carbon": ModelPricing(input_1m=4.00, cached_1m=0.2, output_1m=20.00),
        "gemini:gemini-4-argon": ModelPricing(input_1m=4.00, cached_1m=0.2, output_1m=20.00),
        "gemini:gemini-4-neon": ModelPricing(input_1m=3.00, cached_1m=0.15, output_1m=15.00),
        "gemini:gemini-4-hydrogen": ModelPricing(input_1m=1.50, cached_1m=0.075, output_1m=7.50),
        "gemini:gemini-3.8-flash": ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=3.75),
        "gemini:gemini-3.1-pro-preview": ModelPricing(
            input_1m=2.00, cached_1m=0.20, output_1m=12.00
        ),
        "gemini:gemini-3-pro-preview": ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=12.00),
        "gemini:gemini-3-flash-preview": ModelPricing(
            input_1m=0.50, cached_1m=0.05, output_1m=3.00
        ),
        "gemini:gemini-3.1-flash-lite-preview": ModelPricing(
            input_1m=0.25, cached_1m=0.025, output_1m=1.50
        ),
        "gemini:gemini-3.7-flash": ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=3.75),
        "gemini:gemini-3.6-flash": ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=3.75),
        "gemini:gemini-3.5-flash": ModelPricing(input_1m=1.50, cached_1m=0.15, output_1m=9.00),
        "gemini:gemini-3.5-flash-lite": ModelPricing(input_1m=0.30, cached_1m=0.03, output_1m=2.50),
        "gemini:gemini-3.1-flash-lite": ModelPricing(
            input_1m=0.25, cached_1m=0.025, output_1m=1.50
        ),
        "gemini:gemini-2.5-pro": ModelPricing(input_1m=1.25, cached_1m=0.125, output_1m=10.00),
        "gemini:gemini-2.5-flash": ModelPricing(input_1m=0.30, cached_1m=0.03, output_1m=2.50),
        "gemini:gemini-2.5-flash-lite": ModelPricing(input_1m=0.10, cached_1m=0.01, output_1m=0.40),
        "antigravity:gemini-4-carbon": ModelPricing(input_1m=4.00, cached_1m=0.2, output_1m=20.00),
        "antigravity:gemini-4-argon": ModelPricing(input_1m=4.00, cached_1m=0.2, output_1m=20.00),
        "antigravity:gemini-4-neon": ModelPricing(input_1m=3.00, cached_1m=0.15, output_1m=15.00),
        "antigravity:gemini-4-hydrogen": ModelPricing(
            input_1m=1.50, cached_1m=0.075, output_1m=7.50
        ),
        "antigravity:gemini-3.8-flash": ModelPricing(
            input_1m=0.75, cached_1m=0.075, output_1m=3.75
        ),
        "antigravity:gemini-3.1-pro-preview": ModelPricing(
            input_1m=2.00, cached_1m=0.20, output_1m=12.00
        ),
        "antigravity:gemini-3.1-pro": ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=12.00),
        "antigravity:gemini-3-pro-preview": ModelPricing(
            input_1m=2.00, cached_1m=0.20, output_1m=12.00
        ),
        "antigravity:gemini-3-flash-preview": ModelPricing(
            input_1m=0.50, cached_1m=0.05, output_1m=3.00
        ),
        "antigravity:gemini-3.7-flash": ModelPricing(
            input_1m=0.75, cached_1m=0.075, output_1m=3.75
        ),
        "antigravity:gemini-3.6-flash": ModelPricing(
            input_1m=0.75, cached_1m=0.075, output_1m=3.75
        ),
        "antigravity:gemini-3.5-flash": ModelPricing(input_1m=1.50, cached_1m=0.15, output_1m=9.00),
        "antigravity:gemini-3.5-flash-lite": ModelPricing(
            input_1m=0.30, cached_1m=0.03, output_1m=2.50
        ),
        "antigravity:gemini-3.1-flash-lite": ModelPricing(
            input_1m=0.25, cached_1m=0.025, output_1m=1.50
        ),
        "antigravity:gemini-3.1-flash-lite-preview": ModelPricing(
            input_1m=0.25, cached_1m=0.025, output_1m=1.50
        ),
        "antigravity:gemini-2.5-pro": ModelPricing(input_1m=1.25, cached_1m=0.125, output_1m=10.00),
        "antigravity:gemini-2.5-flash": ModelPricing(input_1m=0.30, cached_1m=0.03, output_1m=2.50),
        "antigravity:gemini-2.5-flash-lite": ModelPricing(
            input_1m=0.10, cached_1m=0.01, output_1m=0.40
        ),
        "antigravity:claude-fable-5.2": ModelPricing(input_1m=8.00, cached_1m=0.2, output_1m=40.00),
        "antigravity:claude-mythos-5.2": ModelPricing(
            input_1m=8.00, cached_1m=0.2, output_1m=40.00
        ),
        "antigravity:claude-mythos-5.1": ModelPricing(
            input_1m=10.00, cached_1m=0.25, output_1m=50.00
        ),
        "antigravity:claude-fable-5.1": ModelPricing(
            input_1m=10.00, cached_1m=0.25, output_1m=50.00
        ),
        "antigravity:claude-fable-5": ModelPricing(input_1m=10.00, cached_1m=1.00, output_1m=50.00),
        "antigravity:claude-mythos-5": ModelPricing(
            input_1m=10.00, cached_1m=1.00, output_1m=50.00
        ),
        "antigravity:claude-opus-5.5": ModelPricing(input_1m=4.00, cached_1m=0.20, output_1m=20.00),
        "antigravity:claude-opus-5": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "antigravity:claude-opus-4.6": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "antigravity:claude-opus-4.7": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "antigravity:claude-opus-4.8": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "antigravity:claude-sonnet-4": ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),
        "antigravity:claude-sonnet-5.5": ModelPricing(
            input_1m=2.00, cached_1m=0.1, output_1m=10.00
        ),
        "antigravity:claude-sonnet-5": ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=10.00),
        "antigravity:gpt-oss": ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=8.00),
        # GitHub Copilot (docs.github.com/en/copilot/reference/copilot-billing/models-and-pricing)
        "copilot:gpt-6.2-astra": ModelPricing(input_1m=8.00, cached_1m=0.4, output_1m=40.00),
        "copilot:gpt-6.2-sol": ModelPricing(input_1m=2.00, cached_1m=0.1, output_1m=10.00),
        "copilot:gpt-6.1-terra": ModelPricing(input_1m=1.00, cached_1m=0.05, output_1m=5.00),
        "copilot:gpt-6.1-sol": ModelPricing(input_1m=2.00, cached_1m=0.10, output_1m=10.00),
        "copilot:gpt-6-astra": ModelPricing(input_1m=10.00, cached_1m=1.00, output_1m=50.00),
        "copilot:gpt-6-sol": ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=10.00),
        "copilot:gpt-6-luna": ModelPricing(input_1m=0.10, cached_1m=0.01, output_1m=0.50),
        "copilot:gpt-4.1": ModelPricing(input_1m=2.00, cached_1m=0.50, output_1m=8.00),
        "copilot:gpt-5-mini": ModelPricing(input_1m=0.25, cached_1m=0.025, output_1m=2.00),
        "copilot:gpt-5.2": ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.00),
        "copilot:gpt-5.2-codex": ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.00),
        "copilot:gpt-5.3-codex": ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.00),
        "copilot:gpt-5.4": ModelPricing(input_1m=2.50, cached_1m=0.25, output_1m=15.00),
        "copilot:gpt-5.4-mini": ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=4.50),
        "copilot:gpt-5.4-nano": ModelPricing(input_1m=0.20, cached_1m=0.02, output_1m=1.25),
        "copilot:gpt-5.5": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=30.00),
        "copilot:gpt-5.6-luna": ModelPricing(input_1m=0.20, cached_1m=0.02, output_1m=1.20),
        "copilot:gpt-5.6-sol": ModelPricing(input_1m=4.00, cached_1m=0.40, output_1m=20.00),
        "copilot:gpt-5.6-terra": ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=12.00),
        "copilot:claude-haiku-5.5": ModelPricing(input_1m=0.10, cached_1m=0.01, output_1m=0.50),
        "copilot:claude-haiku-4-5": ModelPricing(input_1m=1.00, cached_1m=0.10, output_1m=5.00),
        "copilot:claude-sonnet-4": ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),
        "copilot:claude-sonnet-4-5": ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),
        "copilot:claude-sonnet-4-6": ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),
        "copilot:claude-sonnet-5.5": ModelPricing(input_1m=2.00, cached_1m=0.1, output_1m=10.00),
        "copilot:claude-sonnet-5": ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=10.00),
        "copilot:claude-fable-5.2": ModelPricing(input_1m=8.00, cached_1m=0.2, output_1m=40.00),
        "copilot:claude-fable-5.1": ModelPricing(input_1m=10.00, cached_1m=0.25, output_1m=50.00),
        "copilot:claude-fable-5": ModelPricing(input_1m=10.00, cached_1m=1.00, output_1m=50.00),
        "copilot:claude-mythos-5": ModelPricing(input_1m=10.00, cached_1m=1.00, output_1m=50.00),
        "copilot:claude-opus-5.5": ModelPricing(input_1m=4.00, cached_1m=0.20, output_1m=20.00),
        "copilot:claude-opus-4-8": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "copilot:claude-opus-4-5": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "copilot:claude-opus-4-6": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "copilot:claude-opus-4-7": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "copilot:claude-opus-4-8-fast": ModelPricing(
            input_1m=10.00, cached_1m=1.00, output_1m=50.00
        ),
        "copilot:claude-opus-5": ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),
        "copilot:gemini-2.5-pro": ModelPricing(input_1m=1.25, cached_1m=0.125, output_1m=10.00),
        "copilot:gemini-3-flash": ModelPricing(input_1m=0.50, cached_1m=0.05, output_1m=3.00),
        "copilot:gemini-3.1-pro": ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=12.00),
        "copilot:gemini-3.5-flash": ModelPricing(input_1m=1.50, cached_1m=0.15, output_1m=9.00),
        "copilot:gemini-3.6-flash": ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=3.75),
        "copilot:gemini-3.7-flash": ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=3.75),
        "copilot:gemini-4-carbon": ModelPricing(input_1m=4.00, cached_1m=0.2, output_1m=20.00),
        "copilot:gemini-4-argon": ModelPricing(input_1m=4.00, cached_1m=0.2, output_1m=20.00),
        "copilot:gemini-4-neon": ModelPricing(input_1m=3.00, cached_1m=0.15, output_1m=15.00),
        "copilot:gemini-4-hydrogen": ModelPricing(input_1m=1.50, cached_1m=0.075, output_1m=7.50),
        "copilot:gemini-3.8-flash": ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=3.75),
        "copilot:raptor-mini": ModelPricing(input_1m=0.25, cached_1m=0.025, output_1m=2.00),
        "copilot:mai-code-1-flash": ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=4.50),
        "copilot:mai-code-2": ModelPricing(input_1m=0.50, cached_1m=0.025, output_1m=2.50),
        "copilot:mai-code-2-flash": ModelPricing(input_1m=0.05, cached_1m=0.005, output_1m=0.25),
        "copilot:mai-code-1.1-flash": ModelPricing(input_1m=0.20, cached_1m=0.02, output_1m=1.20),
        "copilot:grok-4.5": ModelPricing(input_1m=2.00, cached_1m=0.50, output_1m=6.00),
        "copilot:grok-4.6": ModelPricing(input_1m=2.00, cached_1m=0.50, output_1m=6.00),
        "copilot:grok-4.7": ModelPricing(input_1m=2.00, cached_1m=0.5, output_1m=6.00),
        "copilot:kimi-k2.7-code": ModelPricing(input_1m=0.95, cached_1m=0.19, output_1m=4.00),
        "copilot:kimi-k3": ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),
    }

    return defaults


_REPLACED_DEFAULT_PRICES: dict[str, tuple[ModelPricing, ...]] = {
    "copilot:gemini-4-argon": (ModelPricing(input_1m=2.0, cached_1m=0.1, output_1m=10.0),),
    "copilot:gemini-4-carbon": (ModelPricing(input_1m=2.0, cached_1m=0.1, output_1m=10.0),),
    "antigravity:gemini-4-argon": (ModelPricing(input_1m=2.0, cached_1m=0.1, output_1m=10.0),),
    "antigravity:gemini-4-carbon": (ModelPricing(input_1m=2.0, cached_1m=0.1, output_1m=10.0),),
    "gemini:gemini-4-argon": (ModelPricing(input_1m=2.0, cached_1m=0.1, output_1m=10.0),),
    "gemini:gemini-4-carbon": (ModelPricing(input_1m=2.0, cached_1m=0.1, output_1m=10.0),),
    "codex:gpt-5.1-codex-mini": (ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=4.5),),
    "codex:gpt-5.1-codex-max": (ModelPricing(input_1m=3.5, cached_1m=0.35, output_1m=28.0),),
    "codex:gpt-5.1-codex": (ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.0),),
    "codex:gpt-5-codex": (ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.0),),
    "codex:gpt-5.3-instant": (ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=4.5),),
    "codex:gpt-5.5-rosalind": (ModelPricing(input_1m=12.5, cached_1m=1.25, output_1m=75.0),),
    "codex:daybreak-blue": (ModelPricing(input_1m=4.0, cached_1m=0.4, output_1m=20.0),),
    "codex:gpt-5.6": (
        ModelPricing(input_1m=4.0, cached_1m=0.4, output_1m=20.0),
        ModelPricing(input_1m=5.00, cached_1m=0.5, output_1m=30.00),
    ),
    "codex:gpt-5.6-sol": (
        ModelPricing(input_1m=4.0, cached_1m=0.4, output_1m=20.0),
        ModelPricing(input_1m=5.00, cached_1m=0.5, output_1m=30.00),
    ),
    "codex:gpt-5.6-terra": (
        ModelPricing(input_1m=2.50, cached_1m=0.25, output_1m=15.00),
        ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=12.00),
    ),
    "codex:gpt-5.6-luna": (
        ModelPricing(input_1m=1.00, cached_1m=0.10, output_1m=6.00),
        ModelPricing(input_1m=0.20, cached_1m=0.02, output_1m=1.20),
    ),
    "codex:gpt-5.2": (
        ModelPricing(input_1m=2.50, cached_1m=0.25, output_1m=15.00),
        ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.00),
    ),
    "codex:gpt-5": (ModelPricing(input_1m=2.50, cached_1m=0.25, output_1m=15.00),),
    "claude:claude-sonnet-5": (ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),),
    "gemini:gemini-3.1-pro-preview": (
        ModelPricing(input_1m=3.60, cached_1m=0.36, output_1m=21.60),
    ),
    "gemini:gemini-3-pro-preview": (ModelPricing(input_1m=3.60, cached_1m=0.36, output_1m=21.60),),
    "gemini:gemini-3-flash-preview": (ModelPricing(input_1m=0.90, cached_1m=0.09, output_1m=5.40),),
    "gemini:gemini-3.1-flash-lite-preview": (
        ModelPricing(input_1m=0.45, cached_1m=0.045, output_1m=2.70),
    ),
    "gemini:gemini-3.6-flash": (ModelPricing(input_1m=1.50, cached_1m=0.15, output_1m=7.50),),
    "gemini:gemini-2.5-pro": (ModelPricing(input_1m=2.25, cached_1m=0.23, output_1m=18.00),),
    "gemini:gemini-2.5-flash": (ModelPricing(input_1m=0.54, cached_1m=0.05, output_1m=4.50),),
    "gemini:gemini-2.5-flash-lite": (ModelPricing(input_1m=0.18, cached_1m=0.02, output_1m=0.72),),
    "antigravity:gemini-3.1-pro-preview": (
        ModelPricing(input_1m=3.60, cached_1m=0.36, output_1m=21.60),
    ),
    "antigravity:gemini-3.1-pro": (ModelPricing(input_1m=3.60, cached_1m=0.36, output_1m=21.60),),
    "antigravity:gemini-3-pro-preview": (
        ModelPricing(input_1m=3.60, cached_1m=0.36, output_1m=21.60),
    ),
    "antigravity:gemini-3-flash-preview": (
        ModelPricing(input_1m=0.90, cached_1m=0.09, output_1m=5.40),
    ),
    "antigravity:gemini-3.1-flash-lite-preview": (
        ModelPricing(input_1m=0.45, cached_1m=0.045, output_1m=2.70),
    ),
    "antigravity:gemini-3.6-flash": (ModelPricing(input_1m=1.50, cached_1m=0.15, output_1m=7.50),),
    "antigravity:gemini-2.5-pro": (ModelPricing(input_1m=2.25, cached_1m=0.23, output_1m=18.00),),
    "antigravity:gemini-2.5-flash": (ModelPricing(input_1m=0.54, cached_1m=0.05, output_1m=4.50),),
    "antigravity:gemini-2.5-flash-lite": (
        ModelPricing(input_1m=0.18, cached_1m=0.02, output_1m=0.72),
    ),
    "antigravity:claude-sonnet-5": (ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),),
    "copilot:claude-sonnet-5": (ModelPricing(input_1m=3.00, cached_1m=0.30, output_1m=15.00),),
    "copilot:gpt-5.6-sol": (ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=10.00),),
    "codex:gpt-5.1": (ModelPricing(input_1m=1.25, cached_1m=0.125, output_1m=10.00),),
    "codex:gpt-5.3-codex": (ModelPricing(input_1m=1.75, cached_1m=0.175, output_1m=14.00),),
    "codex:gpt-5.4": (ModelPricing(input_1m=2.50, cached_1m=0.25, output_1m=15.00),),
    "codex:gpt-5.4-mini": (ModelPricing(input_1m=0.75, cached_1m=0.075, output_1m=4.50),),
    "codex:gpt-5.5": (ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=30.00),),
    "codex:gpt-5.6-cyber": (ModelPricing(input_1m=12.50, cached_1m=1.25, output_1m=75.00),),
    "codex:gpt-6-astra": (ModelPricing(input_1m=10.00, cached_1m=1.00, output_1m=50.00),),
    "codex:gpt-6-cyber": (ModelPricing(input_1m=20.00, cached_1m=2, output_1m=100.00),),
    "codex:gpt-6-luna": (ModelPricing(input_1m=0.10, cached_1m=0.01, output_1m=0.50),),
    "codex:gpt-6-rosalind": (ModelPricing(input_1m=10.00, cached_1m=1, output_1m=50.00),),
    "codex:gpt-6-sol": (ModelPricing(input_1m=2.00, cached_1m=0.20, output_1m=10.00),),
    "codex:gpt-6.1-sol": (ModelPricing(input_1m=2.00, cached_1m=0.10, output_1m=10.00),),
    "codex:gpt-6.1-terra": (ModelPricing(input_1m=1.00, cached_1m=0.05, output_1m=5.00),),
    "codex:gpt-6.2-astra": (ModelPricing(input_1m=8.00, cached_1m=0.4, output_1m=40.00),),
    "codex:gpt-6.2-astra-law": (ModelPricing(input_1m=8.00, cached_1m=0.4, output_1m=40.00),),
    "codex:gpt-6.2-sol": (ModelPricing(input_1m=2.00, cached_1m=0.1, output_1m=10.00),),
    "codex:gpt-daybreak-blue-latest": (
        ModelPricing(input_1m=5.00, cached_1m=0.5, output_1m=30.00),
    ),
    "codex:gpt-daybreak-red-latest": (
        ModelPricing(input_1m=12.50, cached_1m=1.25, output_1m=75.00),
    ),
    "claude:claude-fable-5-2": (ModelPricing(input_1m=8.00, cached_1m=0.2, output_1m=40.00),),
    "claude:claude-fable-5.2": (ModelPricing(input_1m=8.00, cached_1m=0.2, output_1m=40.00),),
    "claude:claude-mythos-5-2": (ModelPricing(input_1m=8.00, cached_1m=0.2, output_1m=40.00),),
    "claude:claude-mythos-5.2": (ModelPricing(input_1m=8.00, cached_1m=0.2, output_1m=40.00),),
    "claude:claude-opus-4-8": (ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),),
    "claude:claude-opus-5": (ModelPricing(input_1m=5.00, cached_1m=0.50, output_1m=25.00),),
    "claude:claude-opus-5-5": (ModelPricing(input_1m=4.00, cached_1m=0.20, output_1m=20.00),),
    "claude:claude-opus-5.5": (ModelPricing(input_1m=4.00, cached_1m=0.20, output_1m=20.00),),
}


def _is_replaced_default(key: str, pricing: ModelPricing) -> bool:
    """Match any superseded default, including its optional pricing fields."""

    return pricing in _REPLACED_DEFAULT_PRICES.get(key, ())


class DaemonConfig(BaseModel):
    """Global daemon settings."""

    sync_interval_minutes: int = 5
    active_probe_interval_minutes: int = 5
    passive_sync_interval_minutes: int = 15
    web_host: str = DEFAULT_WEB_HOST
    web_port: int = DEFAULT_WEB_PORT
    database_path: str = str(DEFAULT_DB_PATH)
    log_level: str = "INFO"


class AppConfig(BaseModel):
    """Root application configuration."""

    daemon: DaemonConfig = Field(default_factory=DaemonConfig)
    gemini: ProviderConfig = Field(default_factory=lambda: ProviderConfig(home_path="~/.gemini"))
    codex: ProviderConfig = Field(default_factory=lambda: ProviderConfig(home_path="~/.codex"))
    copilot: ProviderConfig = Field(default_factory=lambda: ProviderConfig(home_path="~/.copilot"))
    claude: ProviderConfig = Field(default_factory=lambda: ProviderConfig(home_path="~/.claude"))
    antigravity: ProviderConfig = Field(
        default_factory=lambda: ProviderConfig(home_path="~/.gemini/antigravity-cli")
    )
    pricing: dict[str, ModelPricing] = Field(default_factory=get_default_pricing)


def _force_active_probe_enabled(config: AppConfig) -> AppConfig:
    """Keep active quota probes mandatory for every provider."""

    for provider in ("gemini", "codex", "copilot", "claude", "antigravity"):
        getattr(config, provider).active_probe_enabled = True
    return config


def default_config_json() -> str:
    """Return the default JSON config content."""

    return _force_active_probe_enabled(AppConfig()).model_dump_json(indent=2)


def config_file_path() -> str:
    """Return the default config file path."""

    return str(DEFAULT_CONFIG_PATH)


def load_config(path: str | None = None) -> AppConfig:
    """Load config from disk or return defaults when absent."""

    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if not config_path.exists():
        return _force_active_probe_enabled(AppConfig())
    data = json.loads(config_path.read_text())
    config = _force_active_probe_enabled(AppConfig.model_validate(data))
    # A saved config persists an explicit pricing map, which would otherwise
    # shadow models added to the defaults in later releases. Backfill missing
    # models so newly-supported ones get prices after an upgrade. Preserve
    # custom prices while replacing exact defaults superseded by a later release.
    merged = get_default_pricing()
    merged.update(
        (key, pricing)
        for key, pricing in config.pricing.items()
        if not _is_replaced_default(key, pricing)
    )
    config.pricing = merged
    return config


def save_config(config: AppConfig, path: str | None = None) -> None:
    """Persist config to disk."""

    config_path = Path(path) if path else DEFAULT_CONFIG_PATH
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(_force_active_probe_enabled(config).model_dump_json(indent=2) + "\n")


def sanitized_config_json(config: AppConfig) -> str:
    """Return sanitized config JSON for CLI/API display."""

    return _force_active_probe_enabled(config).model_dump_json(indent=2)
