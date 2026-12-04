import React from "react"
import type { ProviderId, QuotaRow } from "../../types"
import { formatDate } from "../../utils"

interface QuotaPanelProps {
  providerId: ProviderId
  /** Already deduped to latest row per quota_name */
  latest: QuotaRow[]
  /** CSS color value for the provider (e.g. "var(--gemini)") */
  providerColor?: string
}

function inferredWindowMinutes(providerId: ProviderId, quotaName: string): number | null {
  const lower = quotaName.toLowerCase()

  // Provider-specific known keys.
  if (providerId === "codex") {
    if (lower === "secondary") return 60 * 24 * 7 // weekly
  }
  if (providerId === "copilot") {
    if (lower.includes("premium_interactions") || lower.includes("premium-interactions")) {
      return 60 * 24 * 30
    }
  }

  // Generic inference from quota name.
  if (lower.includes("month")) return 60 * 24 * 30
  if (lower.includes("week")) return 60 * 24 * 7
  if (lower.includes("day")) return 60 * 24
  if (lower.includes("hour") || lower.includes("hr")) return 60
  if (lower.includes("session")) return 0
  return null
}

function sortQuotasBiggestFirst(providerId: ProviderId, rows: QuotaRow[]): QuotaRow[] {
  const scored = rows.map((q, idx) => {
    const win =
      typeof q.window_minutes === "number"
        ? q.window_minutes
        : inferredWindowMinutes(providerId, q.quota_name)
    return { q, idx, win }
  })
  scored.sort((a, b) => {
    const aw = a.win ?? -1
    const bw = b.win ?? -1
    if (bw !== aw) return bw - aw
    return a.idx - b.idx
  })
  return scored.map((s) => s.q)
}

/** Filter Copilot quotas to only premium_interactions, weekly, and credits keys. */
export function filterCopilotQuotas(rows: QuotaRow[]): QuotaRow[] {
  return rows.filter(
    (q) =>
      q.quota_name.includes("premium-interactions") ||
      q.quota_name.includes("premium_interactions") ||
      q.quota_name.includes("weekly") ||
      q.quota_name.includes("credits") ||
      q.quota_name.includes("allotment"),
  )
}

/** Filter Claude quotas to only "weekly" and "5h" for the card display. Weekly first. */
export function filterClaudeQuotas(rows: QuotaRow[]): QuotaRow[] {
  const ORDER: Record<string, number> = { weekly: 0, "5h": 1 }
  return rows
    .filter((q) => q.quota_name === "weekly" || q.quota_name === "5h")
    .sort((a, b) => (ORDER[a.quota_name] ?? 99) - (ORDER[b.quota_name] ?? 99))
}

/** Keep only the quota windows returned by the most-recent Codex probe. */
export function filterCodexQuotas(rows: QuotaRow[]): QuotaRow[] {
  if (rows.length === 0) return rows
  const latestTimestamp = rows.reduce(
    (latest, row) => (row.timestamp > latest ? row.timestamp : latest),
    rows[0].timestamp,
  )
  return rows.filter((row) => row.timestamp === latestTimestamp)
}

// Gemini family order for display (most important first).
const GEMINI_4_MODELS = ["gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-argon"] as const
const GEMINI_FAMILY_ORDER = [...GEMINI_4_MODELS, "pro", "flash", "flash-lite"] as const
type GeminiFamily = (typeof GEMINI_FAMILY_ORDER)[number]

function geminiFamily(quotaName: string): GeminiFamily | null {
  const lower = quotaName.toLowerCase()
  const model = lower.split("/")[0]
  const gemini4 = GEMINI_4_MODELS.find((id) => id === model)
  if (gemini4) return gemini4
  if (lower.includes("flash-lite")) return "flash-lite"
  if (lower.includes("flash")) return "flash"
  if (lower.includes("pro")) return "pro"
  return null
}

const GEMINI_FAMILY_LABEL: Record<GeminiFamily, string> = {
  "gemini-4-neon": "Gemini 4 Neon",
  "gemini-4-carbon": "Gemini 4 Carbon",
  "gemini-4-hydrogen": "Gemini 4 Hydrogen",
  "gemini-4-argon": "Gemini 4 Argon",
  pro: "Pro",
  flash: "Flash",
  "flash-lite": "Flash-Lite",
}

/**
 * Collapse granular Gemini (model_id/token_type) rows into one representative
 * row per model family, picking the most restrictive token bucket.
 */
export function rollupGeminiQuotas(rows: QuotaRow[]): QuotaRow[] {
  const best: Partial<Record<GeminiFamily, QuotaRow>> = {}
  const others: QuotaRow[] = []
  for (const row of rows) {
    const family = geminiFamily(row.quota_name)
    if (!family) {
      others.push(row)
      continue
    }
    const prev = best[family]
    const used = row.used_percent
    if (!prev || (used !== null && (prev.used_percent === null || used > prev.used_percent))) {
      best[family] = { ...row, quota_name: family }
    }
  }
  const rolled = GEMINI_FAMILY_ORDER.flatMap((f) => (best[f] ? [best[f]!] : []))
  return [...rolled, ...others]
}

/** Filter and sort Antigravity quotas in fixed order (Gemini models first, then 3P models). */
export function filterAntigravityQuotas(rows: QuotaRow[]): QuotaRow[] {
  const ORDER: Record<string, number> = {
    "gemini-weekly": 1,
    "gemini-5h": 2,
    "3p-weekly": 3,
    "3p-5h": 4,
  }
  return rows
    .sort((a, b) => (ORDER[a.quota_name] ?? 5) - (ORDER[b.quota_name] ?? 5))
}

/** Map raw quota_name and window duration to a human-friendly display label. */
export function displayLabel(
  providerId: ProviderId,
  quotaName: string,
  windowMinutes: number | null = null,
): string {
  if (providerId === "copilot") {
    if (quotaName.includes("premium_interactions") || quotaName.includes("premium-interactions"))
      return "Monthly"
    if (quotaName.includes("monthly")) return "Monthly"
    if (quotaName.includes("weekly")) return "Weekly"
    if (quotaName.includes("ai_credits") || quotaName.includes("ai-credits")) return "AI Credits"
    if (quotaName.includes("base_credits") || quotaName.includes("base-credits")) return "Base Credits"
    if (quotaName.includes("flex_allotment") || quotaName.includes("flex-allotment")) return "Flex Allotment"
    if (quotaName.includes("credits")) return "Credits"
    return quotaName
  }
  if (providerId === "codex") {
    if (windowMinutes === 60 * 24 * 7) return "Weekly"
    if (windowMinutes === 60 * 5) return "5 hours"
    if (quotaName === "secondary") return "Weekly"
    if (quotaName === "primary") return "Primary"
    return quotaName
  }
  if (providerId === "gemini") {
    const label = GEMINI_FAMILY_LABEL[quotaName as GeminiFamily]
    if (label) return label
    const lower = quotaName.toLowerCase()
    if (lower.includes("opus")) return "Claude Opus"
    if (lower.includes("sonnet")) return "Claude Sonnet"
    if (lower.includes("gpt-oss") || lower.includes("gpt_oss")) return "GPT OSS"
    if (lower.includes("gpt")) return "GPT"
    return quotaName
  }
  if (providerId === "antigravity") {
    if (quotaName === "gemini-weekly") return "Gemini (Pro/Flash) · Weekly"
    if (quotaName === "gemini-5h") return "Gemini (Pro/Flash) · 5 Hours"
    if (quotaName === "3p-weekly") return "Claude & GPT-OSS · Weekly"
    if (quotaName === "3p-5h") return "Claude & GPT-OSS · 5 Hours"
    return quotaName
  }
  if (providerId === "claude") {
    if (quotaName === "seven_day_omelette") return "Claude Design"
    if (quotaName === "weekly") return "Weekly"
    if (quotaName === "5h") return "5h"
    return quotaName
  }
  return quotaName
}

function statusFor(pct: number): "crit" | "warn" | "ok" {
  if (pct >= 95) return "crit"
  if (pct >= 70) return "warn"
  return "ok"
}

export function formatRequestQuota(q: QuotaRow): string | null {
  const rd = q.raw_data || {}
  if (q.provider_id === "copilot" && rd.entitlement_requests !== undefined) {
    const limit = Number(rd.entitlement_requests)
    if (limit <= 0) return null
    const isCredit =
      q.quota_name.includes("credit") || q.quota_name.includes("allotment")
    if (isCredit) {
      if (limit >= 100) {
        const usdLimit = limit / 100
        const usdUsed = usdLimit * ((q.used_percent ?? 0) / 100)
        return `$${usdUsed.toFixed(2)} / $${usdLimit.toFixed(2)}`
      } else {
        const usdUsed = limit * ((q.used_percent ?? 0) / 100)
        return `$${usdUsed.toFixed(2)} / $${limit.toFixed(2)}`
      }
    }
    const used = Math.round(limit * ((q.used_percent ?? 0) / 100))
    return `${used} / ${limit} requests`
  }
  return null
}

export function QuotaPanel({
  providerId,
  latest,
  providerColor,
}: QuotaPanelProps): React.JSX.Element {
  let visible: QuotaRow[]
  if (providerId === "copilot") {
    visible = sortQuotasBiggestFirst(providerId, filterCopilotQuotas(latest))
  } else if (providerId === "gemini") {
    visible = rollupGeminiQuotas(latest)
  } else if (providerId === "antigravity") {
    visible = filterAntigravityQuotas(latest)
  } else if (providerId === "codex") {
    visible = sortQuotasBiggestFirst(providerId, filterCodexQuotas(latest))
  } else if (providerId === "claude") {
    visible = filterClaudeQuotas(latest)
  } else {
    visible = latest
  }

  if (visible.length === 0) {
    return (
      <div className="quota-card-body">
        <p style={{ color: "var(--fg-3)", fontSize: 12 }}>No quota data</p>
      </div>
    )
  }

  const color = providerColor ?? "var(--accent)"

  return (
    <div className="quota-card-body">
      {visible.map((q) => {
        const pct = q.used_percent ?? 0
        const status = statusFor(pct)
        const label = displayLabel(providerId, q.quota_name, q.window_minutes)
        const reqStr = formatRequestQuota(q)
        return (
          <div key={q.quota_name}>
            <div className="quota-row">
              <div className="quota-row-label">{label}</div>
              <div
                className={`qbar${status === "crit" ? " crit" : status === "warn" ? " warn" : ""}`}
                style={
                  {
                    "--w": pct + "%",
                    "--c": color,
                  } as React.CSSProperties
                }
              >
                <i></i>
              </div>
              <div
                className={`quota-row-pct${status === "crit" ? " crit" : status === "warn" ? " warn" : ""}`}
              >
                {q.used_percent !== null ? `${pct.toFixed(1)}%` : "n/a"}
              </div>
            </div>
            <div className="quota-meta" style={{ marginTop: 4 }}>
              <span>{reqStr || ""}</span>
              {q.resets_at && (
                <span
                  className={
                    status === "crit"
                      ? "quota-meta-crit"
                      : status === "warn"
                        ? "quota-meta-warn"
                        : ""
                  }
                >
                  resets {formatDate(q.resets_at)}
                </span>
              )}
            </div>
          </div>
        )
      })}
    </div>
  )
}
