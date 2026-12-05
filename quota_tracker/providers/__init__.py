"""Provider package: contract, normalization, and concrete implementations."""

from quota_tracker.providers.antigravity import AntigravityProvider
from quota_tracker.providers.base import (
    PassiveSyncResult,
    Provider,
    ProviderMetadata,
    TokenDetail,
    normalize_quota,
    normalize_session,
    normalize_token_usage,
)
from quota_tracker.providers.claude_ai import ClaudeAiProvider
from quota_tracker.providers.codex import CodexProvider
from quota_tracker.providers.copilot import CopilotProvider
from quota_tracker.providers.gemini import GeminiProvider

__all__ = [
    "AntigravityProvider",
    "ClaudeAiProvider",
    "CodexProvider",
    "CopilotProvider",
    "GeminiProvider",
    "PassiveSyncResult",
    "Provider",
    "ProviderMetadata",
    "TokenDetail",
    "normalize_quota",
    "normalize_session",
    "normalize_token_usage",
]
