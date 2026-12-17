(function () {
  "use strict";

  const DEMO_STORAGE_KEY = "mail_radar_demo_state_v1";
  let state = null;
  let initialDemoSnapshot = null;
  let csrfToken = "";
  let activeTab = "actions";
  let actionFilter = "open";
  let alertFilter = "open";
  let cleanupFilter = "all";
  let searchQuery = "";
  let toastTimer = null;

  function isSafeHttpUrl(url) {
    if (typeof url !== "string" || !url.trim()) return false;
    try {
      const parsed = new URL(url);
      return parsed.protocol === "https:" || parsed.protocol === "http:";
    } catch (_err) {
      return false;
    }
  }

  function fmtMoney(cents, currency) {
    if (cents === null || cents === undefined) return "—";
    const cur = currency || "USD";
    const prefix = cur === "USD" ? "$" : cur + " ";
    return prefix + (cents / 100).toFixed(2);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function showToast(msg) {
    const toast = document.getElementById("toast");
    toast.textContent = msg;
    toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      toast.classList.add("hidden");
    }, 2400);
  }

  function initTheme() {
    const saved = localStorage.getItem("mail_radar_theme");
    const prefersDark =
      window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const theme = saved || (prefersDark ? "dark" : "light");
    document.documentElement.setAttribute("data-theme", theme);
    document.getElementById("theme-toggle").textContent = theme === "dark" ? "Light" : "Dark";
  }

  function toggleTheme() {
    const cur = document.documentElement.getAttribute("data-theme") || "light";
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("mail_radar_theme", next);
    document.getElementById("theme-toggle").textContent = next === "dark" ? "Light" : "Dark";
  }

  function matchesSearch(fields) {
    if (!searchQuery) return true;
    const q = searchQuery.toLowerCase();
    return fields.some(function (f) {
      return String(f || "").toLowerCase().includes(q);
    });
  }

  function persistDemoState() {
    if (!state || state.mode !== "demo") return;
    try {
      localStorage.setItem(DEMO_STORAGE_KEY, JSON.stringify(state));
    } catch (_err) {
      // ignore storage quota errors
    }
  }

  function recomputeKpis() {
    const openActions = state.action_items.filter(function (a) {
      return a.status === "open";
    });
    const openAlerts = state.price_alerts.filter(function (a) {
      return a.status === "open";
    });
    const allowSet = new Set(
      state.allowlist.map(function (a) {
        return a.pattern.toLowerCase();
      })
    );
    const activeCleanup = state.unsubscribe_candidates.filter(function (c) {
      return !allowSet.has(c.sender_domain.toLowerCase()) && !allowSet.has(c.sender_email.toLowerCase());
    });
    let hikeDelta = 0;
    openAlerts.forEach(function (al) {
      if (al.old_amount_cents && al.new_amount_cents && al.new_amount_cents > al.old_amount_cents) {
        hikeDelta += al.new_amount_cents - al.old_amount_cents;
      }
    });
    state.kpis.open_actions = openActions.length;
    state.kpis.open_price_alerts = openAlerts.length;
    state.kpis.cleanup_candidates = activeCleanup.length;
    state.kpis.monthly_hike_delta_cents = hikeDelta;
  }

  async function mutateActionItem(id, newStatus, days) {
    if (state.mode === "local") {
      const res = await fetch("/api/items/" + encodeURIComponent(id) + "/status", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify({ status: newStatus, days: days || 7 }),
      });
      if (!res.ok) {
        showToast("Update failed (" + res.status + ")");
        return;
      }
      await loadState();
      showToast("Item #" + id + " marked " + newStatus);
      return;
    }

    const item = state.action_items.find(function (a) {
      return a.id === id;
    });
    if (!item) return;
    item.status = newStatus;
    if (newStatus === "snoozed") {
      const d = new Date();
      d.setDate(d.getDate() + (days || 7));
      item.snoozed_until = d.toISOString().slice(0, 10);
    } else {
      item.snoozed_until = null;
    }
    recomputeKpis();
    persistDemoState();
    renderAll();
    showToast("Demo: Item #" + id + " marked " + newStatus);
  }

  async function mutateAlert(id, newStatus) {
    if (state.mode === "local") {
      const res = await fetch("/api/alerts/" + encodeURIComponent(id) + "/status", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify({ status: newStatus }),
      });
      if (!res.ok) {
        showToast("Update failed (" + res.status + ")");
        return;
      }
      await loadState();
      showToast("Alert #" + id + " updated");
      return;
    }

    const al = state.price_alerts.find(function (a) {
      return a.id === id;
    });
    if (!al) return;
    al.status = newStatus;
    recomputeKpis();
    persistDemoState();
    renderAll();
    showToast("Demo: Alert #" + id + " marked " + newStatus);
  }

  async function mutateAllowlist(action, pattern, reason) {
    const norm = String(pattern || "").trim().toLowerCase();
    if (!norm) return;
    if (state.mode === "local") {
      const res = await fetch("/api/allowlist", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify({ action: action, pattern: norm, reason: reason || "" }),
      });
      if (!res.ok) {
        showToast("Allowlist update failed");
        return;
      }
      await loadState();
      showToast(action === "add" ? "Allowlisted " + norm : "Removed " + norm);
      return;
    }

    if (action === "add") {
      if (!state.allowlist.some(function (a) { return a.pattern === norm; })) {
        state.allowlist.push({ pattern: norm, reason: reason || "Kept via UI" });
      }
    } else {
      state.allowlist = state.allowlist.filter(function (a) {
        return a.pattern !== norm;
      });
    }
    recomputeKpis();
    persistDemoState();
    renderAll();
    showToast(action === "add" ? "Demo: Allowlisted " + norm : "Demo: Removed " + norm);
  }

  function openPreviewModal(preview) {
    if (!preview) return;
    document.getElementById("modal-title").textContent = preview.subject || "Redacted Email Preview";
    document.getElementById("modal-subtitle").textContent =
      (preview.from_name || "") + " <" + (preview.from_email || "") + "> · " + (preview.date || "");

    const authRow = document.getElementById("modal-auth");
    authRow.textContent = "";
    ["spf", "dkim", "dmarc"].forEach(function (k) {
      const val = (preview.auth && preview.auth[k]) || "none";
      const cls = val === "pass" ? "badge-green" : val === "fail" ? "badge-red" : "badge-gray";
      authRow.appendChild(el("span", "badge " + cls, k.toUpperCase() + ": " + val));
    });

    document.getElementById("modal-body").textContent = preview.body_redacted || "(empty)";

    const gmailLink = document.getElementById("modal-gmail-link");
    if (state.mode === "local" && isSafeHttpUrl(preview.gmail_url)) {
      gmailLink.href = preview.gmail_url;
      gmailLink.classList.remove("hidden");
    } else {
      gmailLink.removeAttribute("href");
      gmailLink.classList.add("hidden");
    }
    document.getElementById("modal-backdrop").classList.remove("hidden");
  }

  function closeModal() {
    document.getElementById("modal-backdrop").classList.add("hidden");
  }

  function renderKpis() {
    const grid = document.getElementById("kpi-grid");
    grid.textContent = "";
    const k = state.kpis;
    const skipPct = k.indexed_emails
      ? Math.round((k.prefilter_skipped / k.indexed_emails) * 100)
      : 0;

    const cards = [
      {
        num: String(k.open_actions),
        label: "Action Items Open",
        sub: k.open_actions ? "Sorted by nearest deadline" : "All caught up",
        ok: k.open_actions === 0,
      },
      {
        num: String(k.open_price_alerts),
        label: "Price Hikes & Renewals",
        sub:
          k.monthly_hike_delta_cents > 0
            ? "+" + fmtMoney(k.monthly_hike_delta_cents, "USD") + "/mo detected"
            : "No hikes open",
        ok: k.monthly_hike_delta_cents === 0,
      },
      {
        num: String(k.cleanup_candidates),
        label: "Cleanup Candidates",
        sub: "Verified unsub vs. block/spam",
        ok: true,
      },
      {
        num: String(k.tracked_vendors),
        label: "Tracked Subscriptions",
        sub: k.indexed_emails + " emails indexed",
        ok: true,
      },
      {
        num: skipPct + "%",
        label: "Skipped Pre-LLM",
        sub: k.prefilter_skipped + " of " + k.indexed_emails + " zero-cost filtered",
        ok: true,
      },
    ];

    cards.forEach(function (c) {
      const card = el("div", "kpi-card");
      card.appendChild(el("div", "kpi-num", c.num));
      card.appendChild(el("div", "kpi-label", c.label));
      card.appendChild(el("div", "kpi-sub" + (c.ok ? " ok" : ""), c.sub));
      grid.appendChild(card);
    });

    document.getElementById("tab-count-actions").textContent = String(k.open_actions);
    document.getElementById("tab-count-prices").textContent = String(k.open_price_alerts);
    document.getElementById("tab-count-cleanup").textContent = String(k.cleanup_candidates);
  }

  function renderActions() {
    const container = document.getElementById("actions-list");
    container.textContent = "";

    const filtered = state.action_items.filter(function (it) {
      if (actionFilter === "open" && it.status !== "open") return false;
      return matchesSearch([it.title, it.vendor, it.category, it.action_summary, it.due_date]);
    });

    if (!filtered.length) {
      container.appendChild(
        el("div", "empty-state", actionFilter === "open" ? "No open action items." : "No matching action items.")
      );
      return;
    }

    filtered.forEach(function (it) {
      const card = el("article", "item-card" + (it.status !== "open" ? " muted-card" : ""));
      const main = el("div", "item-main");
      const top = el("div", "item-top");

      const urgCls = it.urgency === "high" ? "badge-red" : it.urgency === "medium" ? "badge-amber" : "badge-gray";
      top.appendChild(el("span", "badge " + urgCls, it.urgency));
      if (it.status !== "open") {
        top.appendChild(el("span", "badge badge-gray", it.status));
      }
      top.appendChild(el("span", "item-title", it.title));
      main.appendChild(top);

      const dueLabel = it.due_date ? "Due " + it.due_date + " (" + it.due_relative + ")" : "No date";
      main.appendChild(el("div", "item-meta", it.vendor + " · " + it.category + " · " + dueLabel));
      if (it.action_summary) {
        main.appendChild(el("p", "item-desc", it.action_summary));
      }

      const actions = el("div", "item-actions");
      if (it.status === "open") {
        const doneBtn = el("button", "btn btn-sm btn-primary", "Mark done");
        doneBtn.type = "button";
        doneBtn.addEventListener("click", function () {
          void mutateActionItem(it.id, "done");
        });
        actions.appendChild(doneBtn);

        const snoozeBtn = el("button", "btn btn-sm", "Snooze 7d");
        snoozeBtn.type = "button";
        snoozeBtn.addEventListener("click", function () {
          void mutateActionItem(it.id, "snoozed", 7);
        });
        actions.appendChild(snoozeBtn);
      } else {
        const reopenBtn = el("button", "btn btn-sm", "Reopen");
        reopenBtn.type = "button";
        reopenBtn.addEventListener("click", function () {
          void mutateActionItem(it.id, "open");
        });
        actions.appendChild(reopenBtn);
      }

      if (it.email_preview) {
        const inspectBtn = el("button", "btn btn-sm btn-ghost", "Inspect");
        inspectBtn.type = "button";
        inspectBtn.addEventListener("click", function () {
          openPreviewModal(it.email_preview);
        });
        actions.appendChild(inspectBtn);
      }

      card.appendChild(main);
      card.appendChild(actions);
      container.appendChild(card);
    });
  }

  function renderHikeChart() {
    const card = document.getElementById("hike-chart-card");
    const chart = document.getElementById("hike-chart");
    chart.textContent = "";

    const hikes = state.price_alerts.filter(function (al) {
      return (
        al.status === "open" &&
        al.old_amount_cents &&
        al.new_amount_cents &&
        al.new_amount_cents > al.old_amount_cents
      );
    });

    if (!hikes.length) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");

    const maxCents = Math.max.apply(
      null,
      hikes.map(function (h) {
        return h.new_amount_cents;
      })
    );
    const totalDelta = hikes.reduce(function (acc, h) {
      return acc + (h.new_amount_cents - h.old_amount_cents);
    }, 0);
    document.getElementById("hike-impact-pill").textContent =
      "+" + fmtMoney(totalDelta, "USD") + "/mo combined";

    hikes.forEach(function (h) {
      const row = el("div", "bar-row");
      const nameWrap = el("div");
      nameWrap.appendChild(el("strong", "", h.vendor));
      nameWrap.appendChild(
        el(
          "div",
          "muted small",
          h.alert_type === "historical_price_hike" ? "Receipt ledger diff" : "Renewal notice"
        )
      );

      const tracks = el("div", "bar-tracks");
      const oldTrack = el("div", "bar-track");
      const oldFill = el("div", "bar-fill-old");
      oldFill.style.width = Math.max(8, Math.round((h.old_amount_cents / maxCents) * 100)) + "%";
      oldTrack.appendChild(oldFill);

      const newTrack = el("div", "bar-track");
      const newFill = el("div", "bar-fill-new");
      newFill.style.width = Math.max(10, Math.round((h.new_amount_cents / maxCents) * 100)) + "%";
      newTrack.appendChild(newFill);

      tracks.appendChild(oldTrack);
      tracks.appendChild(newTrack);

      const right = el("div");
      right.appendChild(
        el(
          "div",
          "price-jump",
          fmtMoney(h.old_amount_cents, h.currency) + " → " + fmtMoney(h.new_amount_cents, h.currency)
        )
      );
      if (h.pct_change) {
        right.appendChild(el("div", "price-pct", "+" + h.pct_change.toFixed(1) + "%"));
      }

      row.appendChild(nameWrap);
      row.appendChild(tracks);
      row.appendChild(right);
      chart.appendChild(row);
    });
  }

  function renderPricesAndLedger() {
    renderHikeChart();
    const container = document.getElementById("alerts-list");
    container.textContent = "";

    const filtered = state.price_alerts.filter(function (al) {
      if (alertFilter === "open" && al.status !== "open") return false;
      return matchesSearch([al.vendor, al.plan_name, al.alert_type, al.summary, al.effective_date]);
    });

    if (!filtered.length) {
      container.appendChild(el("div", "empty-state", "No matching price alerts."));
    } else {
      filtered.forEach(function (al) {
        const card = el("article", "item-card" + (al.status !== "open" ? " muted-card" : ""));
        const main = el("div", "item-main");
        const top = el("div", "item-top");

        const isHike = al.alert_type.includes("hike");
        top.appendChild(
          el("span", "badge " + (isHike ? "badge-red" : "badge-amber"), al.alert_type.replace(/_/g, " "))
        );
        if (al.status !== "open") {
          top.appendChild(el("span", "badge badge-gray", al.status));
        }
        top.appendChild(el("span", "item-title", al.vendor));
        main.appendChild(top);

        const priceLine = el("div", "item-meta");
        if (al.old_amount_cents && al.new_amount_cents) {
          priceLine.appendChild(
            el(
              "span",
              "price-jump",
              fmtMoney(al.old_amount_cents, al.currency) + " → " + fmtMoney(al.new_amount_cents, al.currency)
            )
          );
          if (al.pct_change) {
            priceLine.appendChild(el("span", "price-pct", " (+" + al.pct_change.toFixed(1) + "%)"));
          }
        } else {
          priceLine.appendChild(el("span", "price-jump", fmtMoney(al.new_amount_cents, al.currency)));
        }
        if (al.effective_date) {
          priceLine.appendChild(document.createTextNode(" · Effective " + al.effective_date));
        }
        main.appendChild(priceLine);
        if (al.summary) {
          main.appendChild(el("p", "item-desc", al.summary));
        }

        const actions = el("div", "item-actions");
        if (al.status === "open") {
          const ackBtn = el("button", "btn btn-sm btn-primary", "Acknowledge");
          ackBtn.type = "button";
          ackBtn.addEventListener("click", function () {
            void mutateAlert(al.id, "acknowledged");
          });
          actions.appendChild(ackBtn);
        } else {
          const reopenBtn = el("button", "btn btn-sm", "Reopen");
          reopenBtn.type = "button";
          reopenBtn.addEventListener("click", function () {
            void mutateAlert(al.id, "open");
          });
          actions.appendChild(reopenBtn);
        }

        if (al.email_preview) {
          const inspectBtn = el("button", "btn btn-sm btn-ghost", "Inspect");
          inspectBtn.type = "button";
          inspectBtn.addEventListener("click", function () {
            openPreviewModal(al.email_preview);
          });
          actions.appendChild(inspectBtn);
        }

        card.appendChild(main);
        card.appendChild(actions);
        container.appendChild(card);
      });
    }

    // Subscription ledger table
    const tbody = document.getElementById("ledger-tbody");
    tbody.textContent = "";
    const subs = state.subscriptions.filter(function (s) {
      return matchesSearch([s.vendor, s.plan_name, s.cadence]);
    });
    if (!subs.length) {
      const tr = el("tr");
      const td = el("td", "muted", "No recurring charges logged.");
      td.colSpan = 7;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    subs.forEach(function (s) {
      const tr = el("tr");
      tr.appendChild(el("td", "", s.vendor));
      tr.appendChild(el("td", "muted", s.cadence));
      tr.appendChild(el("td", "price-jump", fmtMoney(s.latest_cents, s.currency)));
      tr.appendChild(el("td", "muted", fmtMoney(s.prev_cents, s.currency)));

      const deltaTd = el("td");
      if (s.pct_change !== null && s.pct_change !== undefined) {
        const sign = s.pct_change > 0 ? "+" : "";
        deltaTd.appendChild(
          el("span", s.pct_change > 0 ? "price-pct" : "muted", sign + s.pct_change.toFixed(1) + "%")
        );
      } else {
        deltaTd.appendChild(el("span", "muted", "Stable"));
      }
      tr.appendChild(deltaTd);
      tr.appendChild(el("td", "muted", s.last_date || "—"));
      tr.appendChild(el("td", "muted", s.renewal_date || "—"));
      tbody.appendChild(tr);
    });
  }

  function renderCleanup() {
    const container = document.getElementById("cleanup-list");
    container.textContent = "";

    const allowSet = new Set(
      state.allowlist.map(function (a) {
        return a.pattern.toLowerCase();
      })
    );

    const filtered = state.unsubscribe_candidates.filter(function (c) {
      if (allowSet.has(c.sender_domain.toLowerCase()) || allowSet.has(c.sender_email.toLowerCase())) {
        return false;
      }
      if (cleanupFilter !== "all" && c.action !== cleanupFilter) return false;
      return matchesSearch([c.sender_name, c.sender_email, c.sender_domain, c.sample_subject]);
    });

    if (!filtered.length) {
      container.appendChild(el("div", "empty-state", "No cleanup candidates in this view."));
    } else {
      filtered.forEach(function (c) {
        const card = el("article", "item-card");
        const main = el("div", "item-main");
        const top = el("div", "item-top");

        if (c.action === "safe_unsubscribe") {
          top.appendChild(
            el(
              "span",
              "badge badge-green",
              c.one_click ? "Safe Unsubscribe · 1-Click" : "Safe Unsubscribe"
            )
          );
        } else if (c.action === "block_or_spam") {
          top.appendChild(el("span", "badge badge-red", "Block / Mark Spam"));
        } else {
          top.appendChild(el("span", "badge badge-amber", "Filter / Archive"));
        }

        top.appendChild(el("span", "item-title", c.sender_name || c.sender_domain));
        main.appendChild(top);

        const pct = Math.round(c.unread_ratio * 100);
        main.appendChild(
          el(
            "div",
            "item-meta",
            c.sender_email + " · " + c.unread_count + "/" + c.total_count + " unread (" + pct + "%)"
          )
        );
        main.appendChild(el("p", "item-desc", "Latest: " + c.sample_subject));

        if (c.action === "block_or_spam") {
          main.appendChild(
            el(
              "div",
              "warn-text",
              "Do NOT click unsubscribe — unauthenticated or spam-labeled sender (clicking confirms a live address)."
            )
          );
        }

        const actions = el("div", "item-actions");
        if (c.action === "safe_unsubscribe" && isSafeHttpUrl(c.unsubscribe_target)) {
          if (state.mode === "local") {
            const link = el("a", "btn btn-sm btn-primary", "Open unsub link");
            link.href = c.unsubscribe_target;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            actions.appendChild(link);
          } else {
            const demoUnsub = el("button", "btn btn-sm btn-primary", "Unsubscribe (demo)");
            demoUnsub.type = "button";
            demoUnsub.addEventListener("click", function () {
              showToast("Verified RFC 8058 link ready (disabled in static demo)");
            });
            actions.appendChild(demoUnsub);
          }
        }

        const allowBtn = el("button", "btn btn-sm", "Allowlist domain");
        allowBtn.type = "button";
        allowBtn.addEventListener("click", function () {
          void mutateAllowlist("add", c.sender_domain, "Kept from cleanup queue");
        });
        actions.appendChild(allowBtn);

        card.appendChild(main);
        card.appendChild(actions);
        container.appendChild(card);
      });
    }

    // Allowlist chips
    const chips = document.getElementById("allowlist-chips");
    chips.textContent = "";
    if (!state.allowlist.length) {
      chips.appendChild(el("span", "muted small", "No allowlisted domains yet."));
      return;
    }
    state.allowlist.forEach(function (entry) {
      const pill = el("span", "allow-pill");
      pill.appendChild(el("code", "", entry.pattern));
      const rmBtn = el("button", "btn btn-sm btn-ghost", "×");
      rmBtn.type = "button";
      rmBtn.setAttribute("aria-label", "Remove " + entry.pattern);
      rmBtn.addEventListener("click", function () {
        void mutateAllowlist("remove", entry.pattern);
      });
      pill.appendChild(rmBtn);
      chips.appendChild(pill);
    });
  }

  function renderChrome() {
    const pill = document.getElementById("mode-pill");
    const banner = document.getElementById("demo-banner");
    const resetBtn = document.getElementById("reset-demo-btn");

    if (state.mode === "demo") {
      pill.textContent = "Interactive Demo";
      pill.className = "pill pill-info";
      banner.classList.remove("hidden");
      resetBtn.classList.remove("hidden");
    } else {
      pill.textContent = "Local SQLite · Read-Only";
      pill.className = "pill pill-green";
      banner.classList.add("hidden");
      resetBtn.classList.add("hidden");
    }

    document.getElementById("footer-meta").textContent =
      "Updated " + state.generated_at + " · Backend: " + state.llm_backend +
      " · Backfill: " + state.backfill_months + "m general / " + state.receipt_backfill_months + "m receipts";
  }

  function switchTab(tabName) {
    activeTab = tabName;
    document.querySelectorAll(".tab").forEach(function (btn) {
      const isMatch = btn.getAttribute("data-tab") === tabName;
      btn.classList.toggle("active", isMatch);
      btn.setAttribute("aria-selected", isMatch ? "true" : "false");
    });
    document.querySelectorAll(".panel").forEach(function (p) {
      p.classList.toggle("active", p.id === "panel-" + tabName);
    });
  }

  function renderAll() {
    if (!state) return;
    renderChrome();
    renderKpis();
    renderActions();
    renderPricesAndLedger();
    renderCleanup();
  }

  async function loadState() {
    // 1) Try embedded inline JSON (used for single-file previews)
    const inlineEl = document.getElementById("embedded-radar-data");
    if (inlineEl && inlineEl.textContent.trim()) {
      const parsed = JSON.parse(inlineEl.textContent);
      initialDemoSnapshot = JSON.stringify(parsed);
      state = parsed;
      renderAll();
      return;
    }

    // 2) Try local API first; fall back to static demo-data.json
    try {
      const apiRes = await fetch("/api/state", { headers: { Accept: "application/json" } });
      if (apiRes.ok) {
        const data = await apiRes.json();
        csrfToken = data.csrf_token || "";
        state = data.payload;
        renderAll();
        return;
      }
    } catch (_err) {
      // fall through to static demo
    }

    const demoRes = await fetch("demo-data.json", { headers: { Accept: "application/json" } });
    if (!demoRes.ok) {
      throw new Error("Could not load radar state or demo-data.json");
    }
    const freshDemo = await demoRes.json();
    initialDemoSnapshot = JSON.stringify(freshDemo);

    try {
      const saved = localStorage.getItem(DEMO_STORAGE_KEY);
      state = saved ? JSON.parse(saved) : freshDemo;
    } catch (_err) {
      state = freshDemo;
    }
    recomputeKpis();
    renderAll();
  }

  function bindEvents() {
    document.getElementById("theme-toggle").addEventListener("click", toggleTheme);

    document.getElementById("search-input").addEventListener("input", function (ev) {
      searchQuery = ev.target.value.trim();
      renderActions();
      renderPricesAndLedger();
      renderCleanup();
    });

    document.getElementById("reset-demo-btn").addEventListener("click", function () {
      if (!initialDemoSnapshot) return;
      localStorage.removeItem(DEMO_STORAGE_KEY);
      state = JSON.parse(initialDemoSnapshot);
      recomputeKpis();
      renderAll();
      showToast("Demo state reset");
    });

    document.getElementById("banner-run-btn").addEventListener("click", function () {
      switchTab("about");
    });

    document.querySelectorAll(".tab").forEach(function (btn) {
      btn.addEventListener("click", function () {
        switchTab(btn.getAttribute("data-tab"));
      });
    });

    document.querySelectorAll("[data-action-filter]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        actionFilter = chip.getAttribute("data-action-filter");
        document.querySelectorAll("[data-action-filter]").forEach(function (c) {
          c.classList.toggle("active", c === chip);
        });
        renderActions();
      });
    });

    document.querySelectorAll("[data-alert-filter]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        alertFilter = chip.getAttribute("data-alert-filter");
        document.querySelectorAll("[data-alert-filter]").forEach(function (c) {
          c.classList.toggle("active", c === chip);
        });
        renderPricesAndLedger();
      });
    });

    document.querySelectorAll("[data-cleanup-filter]").forEach(function (chip) {
      chip.addEventListener("click", function () {
        cleanupFilter = chip.getAttribute("data-cleanup-filter");
        document.querySelectorAll("[data-cleanup-filter]").forEach(function (c) {
          c.classList.toggle("active", c === chip);
        });
        renderCleanup();
      });
    });

    document.getElementById("modal-close").addEventListener("click", closeModal);
    document.getElementById("modal-backdrop").addEventListener("click", function (ev) {
      if (ev.target === ev.currentTarget) closeModal();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") closeModal();
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    initTheme();
    bindEvents();
    loadState().catch(function (err) {
      showToast(err.message || "Failed to load data");
    });
  });
})();
