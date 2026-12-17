import './styles.css'
import {
  parseApiStateResponse,
  parseDashboardPayload,
  type ActionStatus,
  type AlertStatus,
  type CleanupAction,
  type DashboardPayload,
  type EmailPreview,
  type TabName,
} from './types'

const DEMO_STORAGE_KEY = 'mail_radar_demo_state_v1'

let state: DashboardPayload | null = null
let initialDemoSnapshot: string | null = null
let csrfToken = ''
let actionFilter: 'open' | 'all' = 'open'
let alertFilter: 'open' | 'all' = 'open'
let cleanupFilter: 'all' | CleanupAction = 'all'
let searchQuery = ''
let toastTimer: number | undefined

function isSafeHttpUrl(url: string): boolean {
  if (!url.trim()) return false
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'https:' || parsed.protocol === 'http:'
  } catch {
    return false
  }
}

function fmtMoney(cents: number | null, currency: string): string {
  if (cents === null) return '—'
  const cur = currency || 'USD'
  const prefix = cur === 'USD' ? '$' : `${cur} `
  return `${prefix}${(cents / 100).toFixed(2)}`
}

function getRequiredElement(id: string): HTMLElement {
  const node = document.getElementById(id)
  if (!node) {
    throw new Error(`Missing required element #${id}`)
  }
  return node
}

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  className?: string,
  text?: string,
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag)
  if (className) node.className = className
  if (text !== undefined) node.textContent = text
  return node
}

function showToast(msg: string): void {
  const toast = getRequiredElement('toast')
  toast.textContent = msg
  toast.classList.remove('hidden')
  if (toastTimer !== undefined) {
    window.clearTimeout(toastTimer)
  }
  toastTimer = window.setTimeout(() => {
    toast.classList.add('hidden')
  }, 2400)
}

function initTheme(): void {
  const saved = localStorage.getItem('mail_radar_theme')
  const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches
  const theme = saved === 'dark' || saved === 'light' ? saved : prefersDark ? 'dark' : 'light'
  document.documentElement.setAttribute('data-theme', theme)
  getRequiredElement('theme-toggle').textContent = theme === 'dark' ? 'Light' : 'Dark'
}

function toggleTheme(): void {
  const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light'
  const next = cur === 'dark' ? 'light' : 'dark'
  document.documentElement.setAttribute('data-theme', next)
  localStorage.setItem('mail_radar_theme', next)
  getRequiredElement('theme-toggle').textContent = next === 'dark' ? 'Light' : 'Dark'
}

function matchesSearch(fields: (string | null | undefined)[]): boolean {
  if (!searchQuery) return true
  const q = searchQuery.toLowerCase()
  return fields.some((f) => (f ?? '').toLowerCase().includes(q))
}

function persistDemoState(): void {
  if (state?.mode !== 'demo') return
  try {
    localStorage.setItem(DEMO_STORAGE_KEY, JSON.stringify(state))
  } catch {
    // ignore storage quota errors
  }
}

function recomputeKpis(target: DashboardPayload): void {
  const openActions = target.action_items.filter((a) => a.status === 'open')
  const openAlerts = target.price_alerts.filter((a) => a.status === 'open')
  const allowSet = new Set(target.allowlist.map((a) => a.pattern.toLowerCase()))
  const activeCleanup = target.unsubscribe_candidates.filter(
    (c) => !allowSet.has(c.sender_domain.toLowerCase()) && !allowSet.has(c.sender_email.toLowerCase()),
  )

  let hikeDelta = 0
  for (const al of openAlerts) {
    if (
      al.old_amount_cents !== null &&
      al.new_amount_cents !== null &&
      al.new_amount_cents > al.old_amount_cents
    ) {
      hikeDelta += al.new_amount_cents - al.old_amount_cents
    }
  }

  target.kpis.open_actions = openActions.length
  target.kpis.open_price_alerts = openAlerts.length
  target.kpis.cleanup_candidates = activeCleanup.length
  target.kpis.monthly_hike_delta_cents = hikeDelta
}

async function mutateActionItem(id: number, newStatus: ActionStatus, days = 7): Promise<void> {
  if (!state) return
  if (state.mode === 'local') {
    const res = await fetch(`/api/items/${String(id)}/status`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfToken,
      },
      body: JSON.stringify({ status: newStatus, days }),
    })
    if (!res.ok) {
      showToast(`Update failed (${String(res.status)})`)
      return
    }
    await loadState()
    showToast(`Item #${String(id)} marked ${newStatus}`)
    return
  }

  const item = state.action_items.find((a) => a.id === id)
  if (!item) return
  item.status = newStatus
  if (newStatus === 'snoozed') {
    const d = new Date()
    d.setDate(d.getDate() + days)
    item.snoozed_until = d.toISOString().slice(0, 10)
  } else {
    item.snoozed_until = null
  }
  recomputeKpis(state)
  persistDemoState()
  renderAll()
  showToast(`Demo: Item #${String(id)} marked ${newStatus}`)
}

async function mutateAlert(id: number, newStatus: AlertStatus): Promise<void> {
  if (!state) return
  if (state.mode === 'local') {
    const res = await fetch(`/api/alerts/${String(id)}/status`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfToken,
      },
      body: JSON.stringify({ status: newStatus }),
    })
    if (!res.ok) {
      showToast(`Update failed (${String(res.status)})`)
      return
    }
    await loadState()
    showToast(`Alert #${String(id)} updated`)
    return
  }

  const al = state.price_alerts.find((a) => a.id === id)
  if (!al) return
  al.status = newStatus
  recomputeKpis(state)
  persistDemoState()
  renderAll()
  showToast(`Demo: Alert #${String(id)} marked ${newStatus}`)
}

async function mutateAllowlist(
  action: 'add' | 'remove',
  pattern: string,
  reason = '',
): Promise<void> {
  if (!state) return
  const norm = pattern.trim().toLowerCase()
  if (!norm) return

  if (state.mode === 'local') {
    const res = await fetch('/api/allowlist', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfToken,
      },
      body: JSON.stringify({ action, pattern: norm, reason }),
    })
    if (!res.ok) {
      showToast('Allowlist update failed')
      return
    }
    await loadState()
    showToast(action === 'add' ? `Allowlisted ${norm}` : `Removed ${norm}`)
    return
  }

  if (action === 'add') {
    if (!state.allowlist.some((a) => a.pattern === norm)) {
      state.allowlist.push({ pattern: norm, reason: reason || 'Kept via UI' })
    }
  } else {
    state.allowlist = state.allowlist.filter((a) => a.pattern !== norm)
  }
  recomputeKpis(state)
  persistDemoState()
  renderAll()
  showToast(action === 'add' ? `Demo: Allowlisted ${norm}` : `Demo: Removed ${norm}`)
}

function openPreviewModal(preview: EmailPreview): void {
  if (!state) return
  getRequiredElement('modal-title').textContent = preview.subject || 'Redacted Email Preview'
  getRequiredElement('modal-subtitle').textContent =
    `${preview.from_name} <${preview.from_email}> · ${preview.date}`

  const authRow = getRequiredElement('modal-auth')
  authRow.textContent = ''
  const authEntries: [string, string][] = [
    ['SPF', preview.auth.spf],
    ['DKIM', preview.auth.dkim],
    ['DMARC', preview.auth.dmarc],
  ]
  for (const [label, val] of authEntries) {
    const cls = val === 'pass' ? 'badge-green' : val === 'fail' ? 'badge-red' : 'badge-gray'
    authRow.appendChild(el('span', `badge ${cls}`, `${label}: ${val}`))
  }

  getRequiredElement('modal-body').textContent = preview.body_redacted || '(empty)'

  const gmailNode = document.getElementById('modal-gmail-link')
  if (gmailNode instanceof HTMLAnchorElement) {
    if (state.mode === 'local' && isSafeHttpUrl(preview.gmail_url)) {
      gmailNode.href = preview.gmail_url
      gmailNode.classList.remove('hidden')
    } else {
      gmailNode.removeAttribute('href')
      gmailNode.classList.add('hidden')
    }
  }
  getRequiredElement('modal-backdrop').classList.remove('hidden')
}

function closeModal(): void {
  getRequiredElement('modal-backdrop').classList.add('hidden')
}

function renderKpis(current: DashboardPayload): void {
  const grid = getRequiredElement('kpi-grid')
  grid.textContent = ''
  const k = current.kpis
  const skipPct = k.indexed_emails ? Math.round((k.prefilter_skipped / k.indexed_emails) * 100) : 0

  const cards = [
    {
      num: String(k.open_actions),
      label: 'Action Items Open',
      sub: k.open_actions ? 'Sorted by nearest deadline' : 'All caught up',
      ok: k.open_actions === 0,
    },
    {
      num: String(k.open_price_alerts),
      label: 'Price Hikes & Renewals',
      sub:
        k.monthly_hike_delta_cents > 0
          ? `+${fmtMoney(k.monthly_hike_delta_cents, 'USD')}/mo detected`
          : 'No hikes open',
      ok: k.monthly_hike_delta_cents === 0,
    },
    {
      num: String(k.cleanup_candidates),
      label: 'Cleanup Candidates',
      sub: 'Verified unsub vs. block/spam',
      ok: true,
    },
    {
      num: String(k.tracked_vendors),
      label: 'Tracked Subscriptions',
      sub: `${String(k.indexed_emails)} emails indexed`,
      ok: true,
    },
    {
      num: `${String(skipPct)}%`,
      label: 'Skipped Pre-LLM',
      sub: `${String(k.prefilter_skipped)} of ${String(k.indexed_emails)} zero-cost filtered`,
      ok: true,
    },
  ]

  for (const c of cards) {
    const card = el('div', 'kpi-card')
    card.appendChild(el('div', 'kpi-num', c.num))
    card.appendChild(el('div', 'kpi-label', c.label))
    card.appendChild(el('div', c.ok ? 'kpi-sub ok' : 'kpi-sub', c.sub))
    grid.appendChild(card)
  }

  getRequiredElement('tab-count-actions').textContent = String(k.open_actions)
  getRequiredElement('tab-count-prices').textContent = String(k.open_price_alerts)
  getRequiredElement('tab-count-cleanup').textContent = String(k.cleanup_candidates)
}

function renderActions(current: DashboardPayload): void {
  const container = getRequiredElement('actions-list')
  container.textContent = ''

  const filtered = current.action_items.filter((it) => {
    if (actionFilter === 'open' && it.status !== 'open') return false
    return matchesSearch([it.title, it.vendor, it.category, it.action_summary, it.due_date])
  })

  if (!filtered.length) {
    container.appendChild(
      el(
        'div',
        'empty-state',
        actionFilter === 'open' ? 'No open action items.' : 'No matching action items.',
      ),
    )
    return
  }

  for (const it of filtered) {
    const card = el('article', it.status === 'open' ? 'item-card' : 'item-card muted-card')
    const main = el('div', 'item-main')
    const top = el('div', 'item-top')

    const urgCls =
      it.urgency === 'high' ? 'badge-red' : it.urgency === 'medium' ? 'badge-amber' : 'badge-gray'
    top.appendChild(el('span', `badge ${urgCls}`, it.urgency))
    if (it.status !== 'open') {
      top.appendChild(el('span', 'badge badge-gray', it.status))
    }
    top.appendChild(el('span', 'item-title', it.title))
    main.appendChild(top)

    const dueLabel = it.due_date ? `Due ${it.due_date} (${it.due_relative})` : 'No date'
    main.appendChild(el('div', 'item-meta', `${it.vendor} · ${it.category} · ${dueLabel}`))
    if (it.action_summary) {
      main.appendChild(el('p', 'item-desc', it.action_summary))
    }

    const actions = el('div', 'item-actions')
    if (it.status === 'open') {
      const doneBtn = el('button', 'btn btn-sm btn-primary', 'Mark done')
      doneBtn.type = 'button'
      doneBtn.addEventListener('click', () => {
        void mutateActionItem(it.id, 'done')
      })
      actions.appendChild(doneBtn)

      const snoozeBtn = el('button', 'btn btn-sm', 'Snooze 7d')
      snoozeBtn.type = 'button'
      snoozeBtn.addEventListener('click', () => {
        void mutateActionItem(it.id, 'snoozed', 7)
      })
      actions.appendChild(snoozeBtn)
    } else {
      const reopenBtn = el('button', 'btn btn-sm', 'Reopen')
      reopenBtn.type = 'button'
      reopenBtn.addEventListener('click', () => {
        void mutateActionItem(it.id, 'open')
      })
      actions.appendChild(reopenBtn)
    }

    if (it.email_preview) {
      const preview = it.email_preview
      const inspectBtn = el('button', 'btn btn-sm btn-ghost', 'Inspect')
      inspectBtn.type = 'button'
      inspectBtn.addEventListener('click', () => {
        openPreviewModal(preview)
      })
      actions.appendChild(inspectBtn)
    }

    card.appendChild(main)
    card.appendChild(actions)
    container.appendChild(card)
  }
}

function renderHikeChart(current: DashboardPayload): void {
  const card = getRequiredElement('hike-chart-card')
  const chart = getRequiredElement('hike-chart')
  chart.textContent = ''

  const hikes = current.price_alerts.filter(
    (al): al is typeof al & { old_amount_cents: number; new_amount_cents: number } =>
      al.status === 'open' &&
      al.old_amount_cents !== null &&
      al.new_amount_cents !== null &&
      al.new_amount_cents > al.old_amount_cents,
  )

  if (!hikes.length) {
    card.classList.add('hidden')
    return
  }
  card.classList.remove('hidden')

  const maxCents = Math.max(...hikes.map((h) => h.new_amount_cents))
  const totalDelta = hikes.reduce((acc, h) => acc + (h.new_amount_cents - h.old_amount_cents), 0)
  getRequiredElement('hike-impact-pill').textContent = `+${fmtMoney(totalDelta, 'USD')}/mo combined`

  for (const h of hikes) {
    const row = el('div', 'bar-row')
    const nameWrap = el('div')
    nameWrap.appendChild(el('strong', undefined, h.vendor))
    nameWrap.appendChild(
      el(
        'div',
        'muted small',
        h.alert_type === 'historical_price_hike' ? 'Receipt ledger diff' : 'Renewal notice',
      ),
    )

    const tracks = el('div', 'bar-tracks')
    const oldTrack = el('div', 'bar-track')
    const oldFill = el('div', 'bar-fill-old')
    oldFill.style.width = `${String(Math.max(8, Math.round((h.old_amount_cents / maxCents) * 100)))}%`
    oldTrack.appendChild(oldFill)

    const newTrack = el('div', 'bar-track')
    const newFill = el('div', 'bar-fill-new')
    newFill.style.width = `${String(Math.max(10, Math.round((h.new_amount_cents / maxCents) * 100)))}%`
    newTrack.appendChild(newFill)

    tracks.appendChild(oldTrack)
    tracks.appendChild(newTrack)

    const right = el('div')
    right.appendChild(
      el(
        'div',
        'price-jump',
        `${fmtMoney(h.old_amount_cents, h.currency)} → ${fmtMoney(h.new_amount_cents, h.currency)}`,
      ),
    )
    if (h.pct_change !== null) {
      right.appendChild(el('div', 'price-pct', `+${h.pct_change.toFixed(1)}%`))
    }

    row.appendChild(nameWrap)
    row.appendChild(tracks)
    row.appendChild(right)
    chart.appendChild(row)
  }
}

function renderPricesAndLedger(current: DashboardPayload): void {
  renderHikeChart(current)
  const container = getRequiredElement('alerts-list')
  container.textContent = ''

  const filtered = current.price_alerts.filter((al) => {
    if (alertFilter === 'open' && al.status !== 'open') return false
    return matchesSearch([al.vendor, al.plan_name, al.alert_type, al.summary, al.effective_date])
  })

  if (!filtered.length) {
    container.appendChild(el('div', 'empty-state', 'No matching price alerts.'))
  } else {
    for (const al of filtered) {
      const card = el('article', al.status === 'open' ? 'item-card' : 'item-card muted-card')
      const main = el('div', 'item-main')
      const top = el('div', 'item-top')

      const isHike = al.alert_type.includes('hike')
      top.appendChild(
        el('span', `badge ${isHike ? 'badge-red' : 'badge-amber'}`, al.alert_type.replaceAll('_', ' ')),
      )
      if (al.status !== 'open') {
        top.appendChild(el('span', 'badge badge-gray', al.status))
      }
      top.appendChild(el('span', 'item-title', al.vendor))
      main.appendChild(top)

      const priceLine = el('div', 'item-meta')
      if (al.old_amount_cents !== null && al.new_amount_cents !== null) {
        priceLine.appendChild(
          el(
            'span',
            'price-jump',
            `${fmtMoney(al.old_amount_cents, al.currency)} → ${fmtMoney(al.new_amount_cents, al.currency)}`,
          ),
        )
        if (al.pct_change !== null) {
          priceLine.appendChild(el('span', 'price-pct', ` (+${al.pct_change.toFixed(1)}%)`))
        }
      } else {
        priceLine.appendChild(el('span', 'price-jump', fmtMoney(al.new_amount_cents, al.currency)))
      }
      if (al.effective_date) {
        priceLine.appendChild(document.createTextNode(` · Effective ${al.effective_date}`))
      }
      main.appendChild(priceLine)
      if (al.summary) {
        main.appendChild(el('p', 'item-desc', al.summary))
      }

      const actions = el('div', 'item-actions')
      if (al.status === 'open') {
        const ackBtn = el('button', 'btn btn-sm btn-primary', 'Acknowledge')
        ackBtn.type = 'button'
        ackBtn.addEventListener('click', () => {
          void mutateAlert(al.id, 'acknowledged')
        })
        actions.appendChild(ackBtn)
      } else {
        const reopenBtn = el('button', 'btn btn-sm', 'Reopen')
        reopenBtn.type = 'button'
        reopenBtn.addEventListener('click', () => {
          void mutateAlert(al.id, 'open')
        })
        actions.appendChild(reopenBtn)
      }

      if (al.email_preview) {
        const preview = al.email_preview
        const inspectBtn = el('button', 'btn btn-sm btn-ghost', 'Inspect')
        inspectBtn.type = 'button'
        inspectBtn.addEventListener('click', () => {
          openPreviewModal(preview)
        })
        actions.appendChild(inspectBtn)
      }

      card.appendChild(main)
      card.appendChild(actions)
      container.appendChild(card)
    }
  }

  const tbody = getRequiredElement('ledger-tbody')
  tbody.textContent = ''
  const subs = current.subscriptions.filter((s) => matchesSearch([s.vendor, s.plan_name, s.cadence]))
  if (!subs.length) {
    const tr = el('tr')
    const td = el('td', 'muted', 'No recurring charges logged.')
    td.colSpan = 7
    tr.appendChild(td)
    tbody.appendChild(tr)
    return
  }

  for (const s of subs) {
    const tr = el('tr')
    tr.appendChild(el('td', undefined, s.vendor))
    tr.appendChild(el('td', 'muted', s.cadence))
    tr.appendChild(el('td', 'price-jump', fmtMoney(s.latest_cents, s.currency)))
    tr.appendChild(el('td', 'muted', fmtMoney(s.prev_cents, s.currency)))

    const deltaTd = el('td')
    if (s.pct_change !== null) {
      const sign = s.pct_change > 0 ? '+' : ''
      deltaTd.appendChild(
        el('span', s.pct_change > 0 ? 'price-pct' : 'muted', `${sign}${s.pct_change.toFixed(1)}%`),
      )
    } else {
      deltaTd.appendChild(el('span', 'muted', 'Stable'))
    }
    tr.appendChild(deltaTd)
    tr.appendChild(el('td', 'muted', s.last_date || '—'))
    tr.appendChild(el('td', 'muted', s.renewal_date ?? '—'))
    tbody.appendChild(tr)
  }
}

function renderCleanup(current: DashboardPayload): void {
  const container = getRequiredElement('cleanup-list')
  container.textContent = ''

  const allowSet = new Set(current.allowlist.map((a) => a.pattern.toLowerCase()))
  const filtered = current.unsubscribe_candidates.filter((c) => {
    if (allowSet.has(c.sender_domain.toLowerCase()) || allowSet.has(c.sender_email.toLowerCase())) {
      return false
    }
    if (cleanupFilter !== 'all' && c.action !== cleanupFilter) return false
    return matchesSearch([c.sender_name, c.sender_email, c.sender_domain, c.sample_subject])
  })

  if (!filtered.length) {
    container.appendChild(el('div', 'empty-state', 'No cleanup candidates in this view.'))
  } else {
    for (const c of filtered) {
      const card = el('article', 'item-card')
      const main = el('div', 'item-main')
      const top = el('div', 'item-top')

      if (c.action === 'safe_unsubscribe') {
        top.appendChild(
          el(
            'span',
            'badge badge-green',
            c.one_click ? 'Safe Unsubscribe · 1-Click' : 'Safe Unsubscribe',
          ),
        )
      } else if (c.action === 'block_or_spam') {
        top.appendChild(el('span', 'badge badge-red', 'Block / Mark Spam'))
      } else {
        top.appendChild(el('span', 'badge badge-amber', 'Filter / Archive'))
      }

      top.appendChild(el('span', 'item-title', c.sender_name || c.sender_domain))
      main.appendChild(top)

      const pct = Math.round(c.unread_ratio * 100)
      main.appendChild(
        el(
          'div',
          'item-meta',
          `${c.sender_email} · ${String(c.unread_count)}/${String(c.total_count)} unread (${String(pct)}%)`,
        ),
      )
      main.appendChild(el('p', 'item-desc', `Latest: ${c.sample_subject}`))

      if (c.action === 'block_or_spam') {
        main.appendChild(
          el(
            'div',
            'warn-text',
            'Do NOT click unsubscribe — unauthenticated or spam-labeled sender (clicking confirms a live address).',
          ),
        )
      }

      const actions = el('div', 'item-actions')
      if (c.action === 'safe_unsubscribe' && isSafeHttpUrl(c.unsubscribe_target)) {
        if (current.mode === 'local') {
          const link = el('a', 'btn btn-sm btn-primary', 'Open unsub link')
          link.href = c.unsubscribe_target
          link.target = '_blank'
          link.rel = 'noopener noreferrer'
          actions.appendChild(link)
        } else {
          const demoUnsub = el('button', 'btn btn-sm btn-primary', 'Unsubscribe (demo)')
          demoUnsub.type = 'button'
          demoUnsub.addEventListener('click', () => {
            showToast('Verified RFC 8058 link ready (disabled in static demo)')
          })
          actions.appendChild(demoUnsub)
        }
      }

      const allowBtn = el('button', 'btn btn-sm', 'Allowlist domain')
      allowBtn.type = 'button'
      allowBtn.addEventListener('click', () => {
        void mutateAllowlist('add', c.sender_domain, 'Kept from cleanup queue')
      })
      actions.appendChild(allowBtn)

      card.appendChild(main)
      card.appendChild(actions)
      container.appendChild(card)
    }
  }

  const chips = getRequiredElement('allowlist-chips')
  chips.textContent = ''
  if (!current.allowlist.length) {
    chips.appendChild(el('span', 'muted small', 'No allowlisted domains yet.'))
    return
  }

  for (const entry of current.allowlist) {
    const pill = el('span', 'allow-pill')
    pill.appendChild(el('code', undefined, entry.pattern))
    const rmBtn = el('button', 'btn btn-sm btn-ghost', '×')
    rmBtn.type = 'button'
    rmBtn.setAttribute('aria-label', `Remove ${entry.pattern}`)
    rmBtn.addEventListener('click', () => {
      void mutateAllowlist('remove', entry.pattern)
    })
    pill.appendChild(rmBtn)
    chips.appendChild(pill)
  }
}

function renderChrome(current: DashboardPayload): void {
  const pill = getRequiredElement('mode-pill')
  const banner = getRequiredElement('demo-banner')
  const resetBtn = getRequiredElement('reset-demo-btn')

  if (current.mode === 'demo') {
    pill.textContent = 'Interactive Demo'
    pill.className = 'pill pill-info'
    banner.classList.remove('hidden')
    resetBtn.classList.remove('hidden')
  } else {
    pill.textContent = 'Local SQLite · Read-Only'
    pill.className = 'pill pill-green'
    banner.classList.add('hidden')
    resetBtn.classList.add('hidden')
  }

  getRequiredElement('footer-meta').textContent =
    `Updated ${current.generated_at} · Backend: ${current.llm_backend} · ` +
    `Backfill: ${String(current.backfill_months)}m general / ${String(current.receipt_backfill_months)}m receipts`
}

function switchTab(tabName: TabName): void {
  document.querySelectorAll<HTMLButtonElement>('.tab').forEach((btn) => {
    const isMatch = btn.dataset['tab'] === tabName
    btn.classList.toggle('active', isMatch)
    btn.setAttribute('aria-selected', isMatch ? 'true' : 'false')
  })
  document.querySelectorAll<HTMLElement>('.panel').forEach((panel) => {
    panel.classList.toggle('active', panel.id === `panel-${tabName}`)
  })
}

function renderAll(): void {
  if (!state) return
  renderChrome(state)
  renderKpis(state)
  renderActions(state)
  renderPricesAndLedger(state)
  renderCleanup(state)
}

async function loadState(): Promise<void> {
  const inlineEl = document.getElementById('embedded-radar-data')
  const inlineText = inlineEl?.textContent.trim() ?? ''
  if (inlineText) {
    const parsed = parseDashboardPayload(JSON.parse(inlineText))
    initialDemoSnapshot = JSON.stringify(parsed)
    state = parsed
    renderAll()
    return
  }

  try {
    const apiRes = await fetch('/api/state', { headers: { Accept: 'application/json' } })
    if (apiRes.ok) {
      const parsedApi = parseApiStateResponse(await apiRes.json())
      csrfToken = parsedApi.csrf_token
      state = parsedApi.payload
      renderAll()
      return
    }
  } catch {
    // fall through to static demo
  }

  const demoRes = await fetch('demo-data.json', { headers: { Accept: 'application/json' } })
  if (!demoRes.ok) {
    throw new Error('Could not load radar state or demo-data.json')
  }
  const freshDemo = parseDashboardPayload(await demoRes.json())
  initialDemoSnapshot = JSON.stringify(freshDemo)

  try {
    const saved = localStorage.getItem(DEMO_STORAGE_KEY)
    state = saved ? parseDashboardPayload(JSON.parse(saved)) : freshDemo
  } catch {
    state = freshDemo
  }
  recomputeKpis(state)
  renderAll()
}

function isTabName(val: string | undefined): val is TabName {
  return val === 'actions' || val === 'prices' || val === 'cleanup' || val === 'about'
}

function isCleanupFilter(val: string | undefined): val is 'all' | CleanupAction {
  return (
    val === 'all' ||
    val === 'safe_unsubscribe' ||
    val === 'block_or_spam' ||
    val === 'filter_archive'
  )
}

function bindEvents(): void {
  getRequiredElement('theme-toggle').addEventListener('click', toggleTheme)

  const searchNode = document.getElementById('search-input')
  if (searchNode instanceof HTMLInputElement) {
    searchNode.addEventListener('input', () => {
      searchQuery = searchNode.value.trim()
      if (!state) return
      renderActions(state)
      renderPricesAndLedger(state)
      renderCleanup(state)
    })
  }

  getRequiredElement('reset-demo-btn').addEventListener('click', () => {
    if (!initialDemoSnapshot) return
    localStorage.removeItem(DEMO_STORAGE_KEY)
    state = parseDashboardPayload(JSON.parse(initialDemoSnapshot))
    recomputeKpis(state)
    renderAll()
    showToast('Demo state reset')
  })

  getRequiredElement('banner-run-btn').addEventListener('click', () => {
    switchTab('about')
  })

  document.querySelectorAll<HTMLButtonElement>('.tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = btn.dataset['tab']
      if (isTabName(target)) {
        switchTab(target)
      }
    })
  })

  document.querySelectorAll<HTMLButtonElement>('[data-action-filter]').forEach((chip) => {
    chip.addEventListener('click', () => {
      const val = chip.dataset['actionFilter']
      if (val !== 'open' && val !== 'all') return
      actionFilter = val
      document.querySelectorAll<HTMLButtonElement>('[data-action-filter]').forEach((c) => {
        c.classList.toggle('active', c === chip)
      })
      if (state) renderActions(state)
    })
  })

  document.querySelectorAll<HTMLButtonElement>('[data-alert-filter]').forEach((chip) => {
    chip.addEventListener('click', () => {
      const val = chip.dataset['alertFilter']
      if (val !== 'open' && val !== 'all') return
      alertFilter = val
      document.querySelectorAll<HTMLButtonElement>('[data-alert-filter]').forEach((c) => {
        c.classList.toggle('active', c === chip)
      })
      if (state) renderPricesAndLedger(state)
    })
  })

  document.querySelectorAll<HTMLButtonElement>('[data-cleanup-filter]').forEach((chip) => {
    chip.addEventListener('click', () => {
      const val = chip.dataset['cleanupFilter']
      if (!isCleanupFilter(val)) return
      cleanupFilter = val
      document.querySelectorAll<HTMLButtonElement>('[data-cleanup-filter]').forEach((c) => {
        c.classList.toggle('active', c === chip)
      })
      if (state) renderCleanup(state)
    })
  })

  getRequiredElement('modal-close').addEventListener('click', closeModal)
  getRequiredElement('modal-backdrop').addEventListener('click', (ev) => {
    if (ev.target === ev.currentTarget) closeModal()
  })
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') closeModal()
  })
}

document.addEventListener('DOMContentLoaded', () => {
  initTheme()
  bindEvents()
  void loadState().catch((err: unknown) => {
    showToast(err instanceof Error ? err.message : 'Failed to load data')
  })
})
