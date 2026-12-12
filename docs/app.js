/* TRACE24 Free GitHub Analyst Studio — Static Client (Zero Server Required) */

const state = { overview: null, tickerFilter: "all" };

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function fetchJson(relPath) {
  const r = await fetch(`${relPath}?t=${Date.now()}`);
  return await r.json();
}

function switchScreen(name) {
  document.querySelectorAll(".screen").forEach((el) => el.classList.remove("active"));
  document.getElementById(`screen-${name}`)?.classList.add("active");
  document.querySelectorAll(".tab-btn, .m-tab").forEach((b) =>
    b.classList.toggle("active", b.dataset.screen === name)
  );
  if (name === "trace") loadTrace();
  if (name === "sources") loadSources();
}

function renderMeter(m) {
  if (!m) return;
  const dPct = Math.min(100, m.daily_pct_used || 0);
  const rCap = m.single_run_cap_usd || 0;
  const rPct = rCap > 0 ? Math.min(100, (m.projected_run_cost_usd / rCap) * 100) : 0;
  const cPct = Math.min(100, m.context_pct_used || 0);

  document.getElementById("meter-daily-text").textContent =
    `$${m.daily_spent_usd.toFixed(3)} / $${m.daily_cap_usd.toFixed(2)} (${dPct.toFixed(1)}%)`;
  document.getElementById("meter-daily-bar").style.width = `${dPct}%`;
  document.getElementById("meter-run-text").textContent =
    `$${m.projected_run_cost_usd.toFixed(3)} / $${rCap.toFixed(2)} (${m.projected_run_pct_of_daily.toFixed(1)}% daily)`;
  document.getElementById("meter-run-bar").style.width = `${rPct}%`;
  document.getElementById("meter-ctx-text").textContent =
    `${(m.context_tokens_used / 1000).toFixed(1)}k / ${Math.round(m.context_window_limit / 1000)}k tok (${cPct.toFixed(1)}%)`;
  document.getElementById("meter-ctx-bar").style.width = `${cPct}%`;
}

function renderSignalCard(rec, rank, isAlert = false) {
  const dirClass = rec.direction === "bullish" ? "pill-bull" : rec.direction === "bearish" ? "pill-bear" : "pill-warn";
  const prefix = rank ? `[${rank}]` : "[ALERT]";
  const line = `${prefix} ${rec.asset.ticker} · ${rec.direction} · ${rec.confidence} · ${Math.round(rec.opportunity_score)}/${Math.round(rec.risk_score)} · ${rec.catalyst.summary}`;
  const priceText = rec.reference_price.value !== null
    ? `${rec.reference_price.value} ${rec.reference_price.currency}`
    : `Redacted on public feed (${rec.reference_price.redacted_reason || rec.reference_price.missing_reason || "§5"})`;

  return `
    <article class="signal-card ${isAlert ? "alert-card" : ""}">
      <button class="signal-summary-btn" type="button" onclick="this.nextElementSibling.classList.toggle('hidden')">
        <div class="signal-top">
          <div><strong>${esc(rec.asset.ticker)}</strong> <span class="muted">${esc(rec.asset.name)} (${esc(rec.asset.class)})</span></div>
          <div>
            <span class="pill ${dirClass}">${esc(rec.classification)}</span>
            <span class="pill pill-neutral">Opp ${Math.round(rec.opportunity_score)} · Risk ${Math.round(rec.risk_score)}</span>
          </div>
        </div>
        <div class="ticker-line">${esc(line)}</div>
      </button>
      <div class="signal-body hidden">
        <p>${esc(rec.summary)}</p>
        <div class="kv-grid">
          <div><strong>ID:</strong> ${esc(rec.id)}</div>
          <div><strong>Ref Price:</strong> ${esc(priceText)}</div>
          <div><strong>Session:</strong> ${esc(rec.session_status)}</div>
          <div><strong>Data As Of:</strong> ${esc(rec.data_as_of)}</div>
          <div><strong>Expires:</strong> ${esc(rec.expires_at)}</div>
        </div>
        <p><strong>Supporting:</strong></p>
        <ul class="compact">${(rec.supporting || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
        <p><strong>Contradicting / Risk:</strong></p>
        <ul class="compact">${(rec.contradicting || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li>None flagged</li>"}</ul>
        <p><strong>Invalidation:</strong></p>
        <ul class="compact">${(rec.invalidation || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
        <p><strong>Sources:</strong></p>
        <ul class="compact">${(rec.sources || []).map((s) => `<li><a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.title)}</a></li>`).join("")}</ul>
        <p class="muted">${esc(rec.notice)}</p>
      </div>
    </article>`;
}

async function loadOverview() {
  const data = await fetchJson("./data/overview.json");
  state.overview = data;
  document.getElementById("preset-pill").textContent = `Preset: ${data.liquidity_floor?.label || "Moderate"}`;
  renderMeter(data.budget_meter);

  const brief = data.brief;
  document.getElementById("market-context-lines").innerHTML = brief?.market_context?.length
    ? brief.market_context.map((l) => `<p>${esc(l)}</p>`).join("")
    : `<p class="muted">Run the GitHub Action workflow to generate today's brief.</p>`;
  if (brief) {
    document.getElementById("brief-meta").textContent =
      `Brief ${brief.date_key} · ${brief.generated_at} · Provider: ${brief.ai_provider}`;
  }

  const agg = data.aggregate_eval || {};
  document.getElementById("yesterday-stats").innerHTML = `
    <div class="kpi"><span class="k-label">Signals</span><span class="k-val">${agg.total_signals ?? 0}</span></div>
    <div class="kpi"><span class="k-label">Dir Accuracy</span><span class="k-val">${agg.direction_accuracy_pct != null ? agg.direction_accuracy_pct + "%" : "—"}</span></div>
    <div class="kpi"><span class="k-label">Avg vs Bench</span><span class="k-val">${agg.avg_relative_return_pct ?? 0}%</span></div>
    <div class="kpi"><span class="k-label">Invalidated</span><span class="k-val">${agg.invalidated_signals ?? 0}</span></div>
  `;

  const tEl = document.getElementById("targets-container");
  if (brief?.no_strong_signals && !(data.targets || []).length) {
    tEl.innerHTML = `<article class="card"><strong>No strong signals today.</strong><p class="muted">${esc(brief.no_signal_reason)}</p></article>`;
  } else {
    tEl.innerHTML = (data.targets || []).length
      ? data.targets.map((t, i) => renderSignalCard(t, i + 1, false)).join("")
      : `<article class="card muted">No published research targets yet.</article>`;
  }

  document.getElementById("alerts-container").innerHTML = (data.risk_alerts || []).length
    ? data.risk_alerts.map((a) => renderSignalCard(a, null, true)).join("")
    : `<article class="card muted">No active Risk Alerts.</article>`;

  renderTicker();
}

function renderTicker() {
  const items = state.overview?.ticker || [];
  const filtered = state.tickerFilter === "all" ? items : items.filter((i) => i.bucket === state.tickerFilter);
  document.getElementById("ticker-list").innerHTML = filtered.length
    ? filtered.map((it) => renderSignalCard(it.record, it.rank, it.bucket === "risk_alerts")).join("")
    : `<article class="card muted">No ticker items.</article>`;
}

async function loadTrace() {
  const data = await fetchJson("./data/trace.json");
  const agg = data.aggregate || {};
  document.getElementById("trace-agg-stats").innerHTML = `
    <div class="kpi"><span class="k-label">Tracked</span><span class="k-val">${agg.total_signals ?? 0}</span></div>
    <div class="kpi"><span class="k-label">Scored</span><span class="k-val">${agg.scored_signals ?? 0}</span></div>
    <div class="kpi"><span class="k-label">Direction Acc</span><span class="k-val">${agg.direction_accuracy_pct != null ? agg.direction_accuracy_pct + "%" : "—"}</span></div>
    <div class="kpi"><span class="k-label">MFE / MAE</span><span class="k-val">${agg.avg_mfe_pct ?? 0}% / ${agg.avg_mae_pct ?? 0}%</span></div>
  `;
  document.getElementById("trace-signals").innerHTML = (data.signals || []).length
    ? data.signals.map((s) => renderSignalCard(s, null, s._feed_bucket === "risk_alerts")).join("")
    : `<article class="card muted">No signals in current 7-day rolling window.</article>`;
}

async function loadSources() {
  const data = await fetchJson("./data/sources.json");
  const c = data.config_summary || {};
  document.getElementById("config-summary").innerHTML = `
    <div><strong>Schedule:</strong> ${esc(c.brief_time)} ${esc(c.timezone)} (GitHub Actions)</div>
    <div><strong>Liquidity Preset:</strong> ${esc(c.liquidity_preset?.label)}</div>
    <div><strong>Daily AI Cap:</strong> $${Number(c.daily_ai_cost_cap_usd ?? 5).toFixed(2)} (max ${c.single_run_cap_pct ?? 30}%/run)</div>
    <div><strong>Watchlist:</strong> ${esc((c.watchlist || []).join(", ") || "Full universe")}</div>
  `;
  document.getElementById("source-register-list").innerHTML = (data.sources || [])
    .map((src) => {
      const h = data.latest_health?.[src.source_id];
      const stPill = !h
        ? `<span class="pill pill-neutral">Inactive</span>`
        : h.status === "ok"
          ? `<span class="pill pill-bull">OK · ${h.item_count} items</span>`
          : `<span class="pill pill-bear">${esc(h.status)}</span>`;
      const redPill = src.redistribution_allowed
        ? `<span class="pill pill-bull">Redistributable</span>`
        : `<span class="pill pill-warn">Raw Redacted on Public Pages (§5)</span>`;
      return `
        <article class="card">
          <div class="signal-top">
            <div><strong>${esc(src.name)}</strong> <span class="muted">(${esc(src.category)} · ${esc(src.reliability_tier)})</span></div>
            <div>${redPill} ${stPill}</div>
          </div>
          <p class="muted">${esc(src.cost)} · ${esc(src.rate_limit_description)} · ${esc(src.licence_terms)}</p>
        </article>`;
    })
    .join("");
}

document.querySelectorAll(".tab-btn, .m-tab").forEach((b) =>
  b.addEventListener("click", () => switchScreen(b.dataset.screen))
);
document.querySelectorAll("[data-ticker-filter]").forEach((c) =>
  c.addEventListener("click", () => {
    document.querySelectorAll("[data-ticker-filter]").forEach((x) => x.classList.remove("active"));
    c.classList.add("active");
    state.tickerFilter = c.dataset.tickerFilter;
    renderTicker();
  })
);

loadOverview();
