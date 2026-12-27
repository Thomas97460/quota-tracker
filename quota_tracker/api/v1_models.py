"""The models of the versioned API (``/api/v1``), for clients such as a server's cockpit.

Its schema is committed in ``docs/api/openapi-v1.json`` and a test fails when it
is stale: a change to these models is a change of the API's contract. Within v1,
fields are only ever added.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

LabelKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
LabelValue = Annotated[str, StringConstraints(min_length=1, max_length=200)]
GroupBy = Literal["total", "day", "hour", "provider", "model", "conversation", "subagent", "label"]


class LabelsIn(BaseModel):
    """The labels of one conversation, replacing those it had."""

    labels: Annotated[
        dict[LabelKey, Annotated[list[LabelValue], Field(max_length=50)]],
        Field(max_length=20),
    ]


class Labels(LabelsIn):
    """One conversation's labels."""

    provider_id: str
    conversation_id: str


class UsageBucket(BaseModel):
    """What a set of model requests used, at API prices.

    The token kinds add up to ``total_tokens``: the uncached input, the cache
    read, the cache written for 5 minutes or 1 hour, and the output, of which
    ``reasoning_tokens`` were spent reasoning (thinking).
    """

    key: str | None
    provider_id: str | None = None
    labels: dict[str, list[str]] | None = None
    requests: int
    input_tokens: int
    cache_read_tokens: int
    cache_write_5m_tokens: int
    cache_write_1h_tokens: int
    output_tokens: int
    reasoning_tokens: int
    total_tokens: int
    web_search_requests: int
    fast_requests: int
    cost_usd: float
    first_at: str | None
    last_at: str | None


class UsageReport(BaseModel):
    """Usage grouped one way, with the total of everything that matched."""

    group_by: GroupBy
    total: UsageBucket
    items: list[UsageBucket]


class QuotaPoint(BaseModel):
    """One reading of a quota window."""

    timestamp: str
    used_percent: float
    resets_at: str | None
    source: str


class QuotaWindow(BaseModel):
    """One quota window, its latest reading and its history."""

    provider_id: str
    quota_name: str
    window_minutes: int | None
    latest: QuotaPoint
    points: list[QuotaPoint]


class QuotaReport(BaseModel):
    """Every quota window read in a time range."""

    windows: list[QuotaWindow]


class ProviderStatus(BaseModel):
    """When a provider's transcripts and quotas were last read."""

    id: str
    enabled: bool
    last_scan_at: str | None
    last_probe_at: str | None
    probe_error: str | None


class Status(BaseModel):
    """The daemon, its version, its scheduler and its providers.

    ``scheduler`` is whether the loop that reads the providers is alive;
    ``scheduler_error`` is why its last run failed, null once one succeeds.
    """

    api: Literal["v1"] = "v1"
    version: str
    scheduler: bool
    scheduler_error: str | None
    providers: list[ProviderStatus]
