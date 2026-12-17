export type DashboardMode = 'local' | 'demo'
export type ActionStatus = 'open' | 'done' | 'snoozed' | 'dismissed'
export type AlertStatus = 'open' | 'acknowledged' | 'dismissed'
export type CleanupAction = 'safe_unsubscribe' | 'block_or_spam' | 'filter_archive'
export type TabName = 'actions' | 'prices' | 'cleanup' | 'about'

export interface EmailAuthResults {
  spf: string
  dkim: string
  dmarc: string
}

export interface EmailPreview {
  id: string
  date: string
  from_name: string
  from_email: string
  subject: string
  body_redacted: string
  auth: EmailAuthResults
  gmail_url: string
}

export interface ActionItem {
  id: number
  title: string
  vendor: string
  category: string
  due_date: string | null
  due_relative: string
  urgency: string
  action_summary: string
  status: ActionStatus
  snoozed_until: string | null
  source_gmail_url: string
  email_preview: EmailPreview | null
}

export interface PriceAlert {
  id: number
  vendor: string
  plan_name: string
  alert_type: string
  old_amount_cents: number | null
  new_amount_cents: number | null
  currency: string
  pct_change: number | null
  effective_date: string | null
  summary: string
  status: AlertStatus
  source_gmail_url: string
  email_preview: EmailPreview | null
}

export interface SubscriptionSummary {
  vendor: string
  plan_name: string
  cadence: string
  latest_cents: number
  prev_cents: number | null
  pct_change: number | null
  currency: string
  last_date: string
  renewal_date: string | null
  count: number
  gmail_url: string
}

export interface UnsubscribeCandidate {
  sender_email: string
  sender_domain: string
  sender_name: string
  total_count: number
  unread_count: number
  unread_ratio: number
  action: CleanupAction
  one_click: boolean
  unsubscribe_target: string
  auth_trusted: boolean
  in_spam: boolean
  sample_subject: string
  sample_gmail_url: string
  score: number
}

export interface AllowlistEntry {
  pattern: string
  reason: string
}

export interface DashboardKpis {
  open_actions: number
  open_price_alerts: number
  tracked_vendors: number
  cleanup_candidates: number
  indexed_emails: number
  prefilter_skipped: number
  monthly_hike_delta_cents: number
}

export interface DashboardPayload {
  mode: DashboardMode
  generated_at: string
  today: string
  llm_backend: string
  backfill_months: number
  receipt_backfill_months: number
  kpis: DashboardKpis
  action_items: ActionItem[]
  price_alerts: PriceAlert[]
  subscriptions: SubscriptionSummary[]
  unsubscribe_candidates: UnsubscribeCandidate[]
  allowlist: AllowlistEntry[]
}

export interface ApiStateResponse {
  csrf_token: string
  payload: DashboardPayload
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

function asNullableString(value: unknown): string | null {
  return typeof value === 'string' ? value : null
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function asNullableNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function asBoolean(value: unknown, fallback = false): boolean {
  return typeof value === 'boolean' ? value : fallback
}

function asActionStatus(value: unknown): ActionStatus {
  if (value === 'open' || value === 'done' || value === 'snoozed' || value === 'dismissed') {
    return value
  }
  return 'open'
}

function asAlertStatus(value: unknown): AlertStatus {
  if (value === 'open' || value === 'acknowledged' || value === 'dismissed') {
    return value
  }
  return 'open'
}

function asCleanupAction(value: unknown): CleanupAction {
  if (value === 'safe_unsubscribe' || value === 'block_or_spam' || value === 'filter_archive') {
    return value
  }
  return 'filter_archive'
}

function parseEmailPreview(value: unknown): EmailPreview | null {
  if (!isRecord(value)) return null
  const authRaw = isRecord(value['auth']) ? value['auth'] : {}
  return {
    id: asString(value['id']),
    date: asString(value['date']),
    from_name: asString(value['from_name']),
    from_email: asString(value['from_email']),
    subject: asString(value['subject']),
    body_redacted: asString(value['body_redacted']),
    auth: {
      spf: asString(authRaw['spf'], 'none'),
      dkim: asString(authRaw['dkim'], 'none'),
      dmarc: asString(authRaw['dmarc'], 'none'),
    },
    gmail_url: asString(value['gmail_url']),
  }
}

export function parseDashboardPayload(raw: unknown): DashboardPayload {
  if (!isRecord(raw)) {
    throw new Error('Invalid dashboard payload')
  }
  const kpisRaw = isRecord(raw['kpis']) ? raw['kpis'] : {}

  const rawActions = Array.isArray(raw['action_items']) ? raw['action_items'] : []
  const action_items: ActionItem[] = []
  for (const entry of rawActions) {
    if (!isRecord(entry)) continue
    action_items.push({
      id: asNumber(entry['id']),
      title: asString(entry['title']),
      vendor: asString(entry['vendor']),
      category: asString(entry['category'], 'other'),
      due_date: asNullableString(entry['due_date']),
      due_relative: asString(entry['due_relative'], 'No date'),
      urgency: asString(entry['urgency'], 'medium'),
      action_summary: asString(entry['action_summary']),
      status: asActionStatus(entry['status']),
      snoozed_until: asNullableString(entry['snoozed_until']),
      source_gmail_url: asString(entry['source_gmail_url']),
      email_preview: parseEmailPreview(entry['email_preview']),
    })
  }

  const rawAlerts = Array.isArray(raw['price_alerts']) ? raw['price_alerts'] : []
  const price_alerts: PriceAlert[] = []
  for (const entry of rawAlerts) {
    if (!isRecord(entry)) continue
    price_alerts.push({
      id: asNumber(entry['id']),
      vendor: asString(entry['vendor']),
      plan_name: asString(entry['plan_name']),
      alert_type: asString(entry['alert_type'], 'price_hike_notice'),
      old_amount_cents: asNullableNumber(entry['old_amount_cents']),
      new_amount_cents: asNullableNumber(entry['new_amount_cents']),
      currency: asString(entry['currency'], 'USD'),
      pct_change: asNullableNumber(entry['pct_change']),
      effective_date: asNullableString(entry['effective_date']),
      summary: asString(entry['summary']),
      status: asAlertStatus(entry['status']),
      source_gmail_url: asString(entry['source_gmail_url']),
      email_preview: parseEmailPreview(entry['email_preview']),
    })
  }

  const rawSubs = Array.isArray(raw['subscriptions']) ? raw['subscriptions'] : []
  const subscriptions: SubscriptionSummary[] = []
  for (const entry of rawSubs) {
    if (!isRecord(entry)) continue
    subscriptions.push({
      vendor: asString(entry['vendor']),
      plan_name: asString(entry['plan_name']),
      cadence: asString(entry['cadence'], 'unknown'),
      latest_cents: asNumber(entry['latest_cents']),
      prev_cents: asNullableNumber(entry['prev_cents']),
      pct_change: asNullableNumber(entry['pct_change']),
      currency: asString(entry['currency'], 'USD'),
      last_date: asString(entry['last_date']),
      renewal_date: asNullableString(entry['renewal_date']),
      count: asNumber(entry['count'], 1),
      gmail_url: asString(entry['gmail_url']),
    })
  }

  const rawCleanup = Array.isArray(raw['unsubscribe_candidates']) ? raw['unsubscribe_candidates'] : []
  const unsubscribe_candidates: UnsubscribeCandidate[] = []
  for (const entry of rawCleanup) {
    if (!isRecord(entry)) continue
    unsubscribe_candidates.push({
      sender_email: asString(entry['sender_email']),
      sender_domain: asString(entry['sender_domain']),
      sender_name: asString(entry['sender_name']),
      total_count: asNumber(entry['total_count']),
      unread_count: asNumber(entry['unread_count']),
      unread_ratio: asNumber(entry['unread_ratio']),
      action: asCleanupAction(entry['action']),
      one_click: asBoolean(entry['one_click']),
      unsubscribe_target: asString(entry['unsubscribe_target']),
      auth_trusted: asBoolean(entry['auth_trusted']),
      in_spam: asBoolean(entry['in_spam']),
      sample_subject: asString(entry['sample_subject']),
      sample_gmail_url: asString(entry['sample_gmail_url']),
      score: asNumber(entry['score']),
    })
  }

  const rawAllow = Array.isArray(raw['allowlist']) ? raw['allowlist'] : []
  const allowlist: AllowlistEntry[] = []
  for (const entry of rawAllow) {
    if (!isRecord(entry)) continue
    const pattern = asString(entry['pattern'])
    if (pattern) {
      allowlist.push({ pattern, reason: asString(entry['reason']) })
    }
  }

  return {
    mode: raw['mode'] === 'local' ? 'local' : 'demo',
    generated_at: asString(raw['generated_at']),
    today: asString(raw['today']),
    llm_backend: asString(raw['llm_backend'], 'claude'),
    backfill_months: asNumber(raw['backfill_months'], 4),
    receipt_backfill_months: asNumber(raw['receipt_backfill_months'], 14),
    kpis: {
      open_actions: asNumber(kpisRaw['open_actions']),
      open_price_alerts: asNumber(kpisRaw['open_price_alerts']),
      tracked_vendors: asNumber(kpisRaw['tracked_vendors']),
      cleanup_candidates: asNumber(kpisRaw['cleanup_candidates']),
      indexed_emails: asNumber(kpisRaw['indexed_emails']),
      prefilter_skipped: asNumber(kpisRaw['prefilter_skipped']),
      monthly_hike_delta_cents: asNumber(kpisRaw['monthly_hike_delta_cents']),
    },
    action_items,
    price_alerts,
    subscriptions,
    unsubscribe_candidates,
    allowlist,
  }
}

export function parseApiStateResponse(raw: unknown): ApiStateResponse {
  if (!isRecord(raw)) {
    throw new Error('Invalid API state response')
  }
  return {
    csrf_token: asString(raw['csrf_token']),
    payload: parseDashboardPayload(raw['payload']),
  }
}
