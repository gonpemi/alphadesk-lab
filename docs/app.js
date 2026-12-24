const state = {
  desk: null,
  backtest: null,
  smartMoney: null,
  news: null,
  stocks: null,
  chartMode: "paper",
  allocMode: "capital",
  hoverIdx: null,
  staticMode: false,
};

const DONUT_COLORS = ["#253bbd", "#4d8fe4", "#33e0c1", "#59e184", "#7e51fd", "#4db5e4"];

const fmtEur = (n) => `${Number(n || 0).toFixed(2)} €`;
const fmtPct = (n) => `${Number(n || 0) >= 0 ? "+" : ""}${Number(n || 0).toFixed(2)}%`;
const fmtUsd = (n) => {
  const v = Number(n || 0);
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(1)}M`;
  if (v >= 1_000) return `$${(v / 1_000).toFixed(1)}k`;
  return `$${v.toFixed(0)}`;
};
const fmtTime = (tsSec) =>
  new Date(tsSec * 1000).toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function setSplitBalance(elId, value) {
  const el = document.getElementById(elId);
  if (!el) return;
  const [intPart, decPart] = Number(value || 0).toFixed(2).split(".");
  el.innerHTML = `<span class="currency">€</span><span class="int">${Number(intPart).toLocaleString("es-ES")}</span><span class="dec">.${decPart}</span>`;
}

async function fetchJSON(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(txt || `HTTP ${res.status}`);
  }
  return res.json();
}

function renderTickers(prices) {
  const el = document.getElementById("ticker-strip");
  const entries = Object.entries(prices || {});
  if (!entries.length) {
    el.innerHTML = `<span class="ticker-item muted">Sin precios en vivo</span>`;
    return;
  }
  el.innerHTML = entries
    .map(([sym, info]) => {
      const chg = Number(info.change_24h_pct || 0);
      const cls = chg >= 0 ? "pos" : "neg";
      return `<span class="ticker-item"><strong>${sym.replace("USDT", "")}</strong> $${Number(info.price).toLocaleString("en-US", { maximumFractionDigits: 3 })} <span class="${cls}">${fmtPct(chg)}</span></span>`;
    })
    .join("");
}

function updateHeroMetric() {
  const badge = document.getElementById("chart-context-badge");
  const deltaEl = document.getElementById("hero-delta");
  const benchEl = document.getElementById("hero-benchmark");

  if (state.chartMode === "backtest" && state.backtest?.primary) {
    const p = state.backtest.primary;
    setSplitBalance("hero-balance", p.final_capital);
    const arrow = p.total_return_pct >= 0 ? "↗" : "↘";
    deltaEl.textContent = `${arrow} ${fmtPct(p.total_return_pct)} (${p.net_pnl_eur >= 0 ? "+" : ""}${fmtEur(p.net_pnl_eur)})`;
    deltaEl.className = `delta-pill ${p.total_return_pct >= 0 ? "pos" : "neg"}`;
    benchEl.textContent = `vs Buy & Hold 365d: ${fmtPct(p.buy_and_hold_avg_pct)}`;
    badge.textContent = `${state.backtest.days}d · ${state.backtest.walk_forward?.selected_in_sample_session || "Bidireccional"}`;
  } else if (state.chartMode === "paper" && state.desk?.account) {
    const a = state.desk.account;
    setSplitBalance("hero-balance", a.equity);
    const arrow = a.return_pct >= 0 ? "↗" : "↘";
    deltaEl.textContent = `${arrow} ${fmtPct(a.return_pct)} (${a.net_pnl_eur >= 0 ? "+" : ""}${fmtEur(a.net_pnl_eur)})`;
    deltaEl.className = `delta-pill ${a.return_pct >= 0 ? "pos" : "neg"}`;
    benchEl.textContent = `Paper Trading en vivo · ${a.cycles_run} ciclos`;
    badge.textContent = "PAPER CRIPTO · LIVE";
  } else {
    const cEq = state.desk?.account?.equity ?? 200;
    const sEq = state.stocks?.paper_portfolio?.equity ?? 200;
    const total = cEq + sEq;
    const pnl = total - 400;
    const pct = (pnl / 400) * 100;
    setSplitBalance("hero-balance", total);
    deltaEl.textContent = `${pnl >= 0 ? "↗" : "↘"} ${fmtPct(pct)} (${pnl >= 0 ? "+" : ""}${fmtEur(pnl)})`;
    deltaEl.className = `delta-pill ${pnl >= 0 ? "pos" : "neg"}`;
    benchEl.textContent = `Cripto (${fmtEur(cEq)}) + Acciones (${fmtEur(sEq)})`;
    badge.textContent = "AGREGADO · 400€ BASE";
  }
}

function renderAllocationDonut() {
  const svg = document.getElementById("allocation-donut");
  const list = document.getElementById("alloc-list");
  const labelEl = document.getElementById("donut-label");
  const valEl = document.getElementById("donut-value");

  let segments = [];
  if (state.allocMode === "capital") {
    const cCash = state.desk?.account?.cash ?? 200;
    const cPos = (state.desk?.open_positions || []).reduce((s, p) => s + Number(p.position_value_eur || 0), 0);
    const sCash = state.stocks?.paper_portfolio?.cash ?? 200;
    const sPos = (state.stocks?.paper_portfolio?.positions || []).reduce((s, p) => s + Number(p.current_value_eur || 0), 0);
    const total = Math.max(cCash + cPos + sCash + sPos, 0.01);
    labelEl.textContent = "Valor total";
    valEl.textContent = fmtEur(total);
    segments = [
      { name: "Caja Cripto (EUR)", value: cCash },
      { name: "Caja Acciones (EUR)", value: sCash },
      { name: "Posiciones Cripto", value: cPos },
      { name: "Acciones Fracc.", value: sPos },
    ].filter((x) => x.value > 0.01);
  } else {
    const assets = state.smartMoney?.assets || {};
    const items = Object.entries(assets).map(([coin, info]) => ({
      name: `${coin} (${info.bias})`,
      value: Number(info.long_notional_usd || 0) + Number(info.short_notional_usd || 0),
    })).filter((x) => x.value > 0);
    const totalUsd = items.reduce((s, x) => s + x.value, 0);
    labelEl.textContent = "Exposición HL";
    valEl.textContent = fmtUsd(totalUsd);
    segments = items.sort((a, b) => b.value - a.value).slice(0, 5);
  }

  const total = segments.reduce((s, x) => s + x.value, 0) || 1;
  const r = 68;
  const circ = 2 * Math.PI * r;
  const gap = segments.length > 1 ? 4 : 0;
  let offset = 0;

  svg.innerHTML = segments
    .map((seg, i) => {
      const frac = seg.value / total;
      const dash = Math.max(frac * circ - gap, 2);
      const color = DONUT_COLORS[i % DONUT_COLORS.length];
      const circle = `<circle cx="90" cy="90" r="${r}" fill="none" stroke="${color}" stroke-width="22" stroke-dasharray="${dash} ${circ - dash}" stroke-dashoffset="${-offset}" />`;
      offset += frac * circ;
      return circle;
    })
    .join("");

  list.innerHTML = segments
    .map((seg, i) => {
      const pct = (seg.value / total) * 100;
      const color = DONUT_COLORS[i % DONUT_COLORS.length];
      return `<div class="alloc-row">
        <div class="alloc-row-top">
          <span class="alloc-name"><span class="alloc-swatch" style="background:${color}"></span>${escapeHtml(seg.name)}</span>
          <strong>${pct.toFixed(1)}%</strong>
        </div>
        <div class="alloc-bar-track"><div class="alloc-bar-fill" style="width:${pct}%;background:${color}"></div></div>
      </div>`;
    })
    .join("");
}

function renderPerfBars(sweep) {
  const wrap = document.getElementById("perf-bars");
  if (!sweep || !sweep.length) return;
  const maxAbs = Math.max(...sweep.map((r) => Math.abs(r.total_return_pct)), 5);
  const shortNames = {
    "24/7 (Sin filtro)": "24/7",
    "Asia (00-08 UTC)": "Asia",
    "Europa / Londres (07-13 UTC)": "EU/LDN",
    "Pre-NY + Apertura NY (12-17 UTC)": "Pre-NY",
    "Sesión NY Completa (12-20 UTC)": "NY",
    "NY Tarde / Cierre (16-22 UTC)": "NY PM",
  };
  wrap.innerHTML = sweep
    .map((r) => {
      const hPct = Math.max((Math.abs(r.total_return_pct) / maxAbs) * 100, 12);
      const up = r.total_return_pct >= 0;
      return `<div class="perf-col" title="${escapeHtml(r.session)}: ${fmtPct(r.total_return_pct)}">
        <span class="perf-val ${up ? "pos" : "neg"}">${fmtPct(r.total_return_pct)}</span>
        <div class="perf-bar-box"><div class="perf-bar ${up ? "up" : "down"}" style="height:${hPct}%"></div></div>
        <span class="perf-lbl">${shortNames[r.session] || r.session.slice(0, 6)}</span>
      </div>`;
    })
    .join("");
}

function renderDesk(desk) {
  state.desk = desk;
  renderTickers(desk.prices);

  const a = desk.account;
  document.getElementById("kpi-equity").textContent = fmtEur(a.equity);
  const pnlEl = document.getElementById("kpi-pnl");
  pnlEl.textContent = `${a.net_pnl_eur >= 0 ? "+" : ""}${fmtEur(a.net_pnl_eur)} (${fmtPct(a.return_pct)})`;
  pnlEl.className = `stat-sub ${a.net_pnl_eur >= 0 ? "pos" : "neg"}`;

  document.getElementById("kpi-cash").textContent = fmtEur(a.cash);
  document.getElementById("kpi-open-count").textContent = `${desk.open_positions.length} / ${desk.config.max_open_positions} abiertas`;

  document.getElementById("kpi-dd").textContent = `-${a.drawdown_pct.toFixed(2)}%`;
  const cbEl = document.getElementById("kpi-cb");
  cbEl.textContent = a.total_halted || a.daily_halted ? "PAUSADO (Circuit Breaker)" : "Operativo (-6% día / -15% tot)";
  cbEl.className = `stat-sub ${a.total_halted || a.daily_halted ? "neg" : "pos"}`;

  document.getElementById("cycle-meta").textContent = `Ciclos: ${a.cycles_run} · Última act.: ${fmtTime(a.updated_at)}`;

  const latestByAgent = {};
  for (const log of desk.agent_logs || []) {
    if (!latestByAgent[log.agent]) latestByAgent[log.agent] = log.message;
  }
  for (const ag of ["SCOUT", "FILTER", "SMART_MONEY", "NEWS_SENTINEL", "ANALYST", "EXECUTOR", "RISK"]) {
    const node = document.getElementById(`agent-${ag}`);
    if (node) node.textContent = latestByAgent[ag] || "En espera del próximo ciclo";
  }

  const posBody = document.getElementById("open-pos-body");
  if (!desk.open_positions.length) {
    posBody.innerHTML = `<tr><td colspan="6" class="muted">Sin posiciones abiertas. El motor espera confluencia L/S + ADX + Smart Money.</td></tr>`;
  } else {
    posBody.innerHTML = desk.open_positions
      .map(
        (p) => `<tr>
          <td><strong>${p.symbol}</strong></td>
          <td><span class="${p.side === "LONG" ? "pill-pos" : "pill-neg"}">${p.side}</span></td>
          <td>$${Number(p.entry_price).toFixed(2)}</td>
          <td>$${Number(p.live_price).toFixed(2)}</td>
          <td>$${Number(p.stop_price).toFixed(2)}</td>
          <td class="${p.unrealized_pnl_eur >= 0 ? "pos" : "neg"}">${fmtEur(p.unrealized_pnl_eur)} (${fmtPct(p.unrealized_pct)})</td>
        </tr>`
      )
      .join("");
  }

  renderLogs();
  updateHeroMetric();
  renderAllocationDonut();
  drawEquityChart();
}

function renderLogs() {
  const feed = document.getElementById("log-feed");
  const filter = document.getElementById("log-filter").value;
  const logs = (state.desk?.agent_logs || []).filter((l) => filter === "ALL" || l.agent === filter);
  if (!logs.length) {
    feed.innerHTML = `<div class="muted">Sin eventos para este filtro.</div>`;
    return;
  }
  feed.innerHTML = logs
    .map(
      (l) => `<div class="log-row level-${l.level}">
        <span class="muted">[${fmtTime(l.ts)}]</span> <strong>${l.agent}</strong> · ${escapeHtml(l.message)}
      </div>`
    )
    .join("");
}

function renderSmartMoney(sm) {
  state.smartMoney = sm;
  document.getElementById("sm-meta").textContent =
    sm.status === "ok"
      ? `Hyperliquid Mainnet · ${sm.traders_scanned} top traders consistentes analizados`
      : `Modo degradado (${sm.error || "sin conexión"})`;

  document.getElementById("sm-grid").innerHTML = Object.entries(sm.assets || {})
    .slice(0, 6)
    .map(([coin, info]) => {
      const pill = info.bias === "BULLISH" ? "pill-pos" : info.bias === "BEARISH" ? "pill-neg" : "pill-neu";
      return `<div class="sm-card">
        <div class="sm-coin"><span>${coin}</span><span class="${pill}">${info.bias}</span></div>
        <div class="sm-meta-line">Score ${info.consensus_score >= 0 ? "+" : ""}${info.consensus_score}</div>
        <div class="sm-meta-line">L:${info.long_traders} (${fmtUsd(info.long_notional_usd)}) · S:${info.short_traders} (${fmtUsd(info.short_notional_usd)})</div>
      </div>`;
    })
    .join("");

  if (state.allocMode === "smartmoney") renderAllocationDonut();
}

function renderCryptoNews(news) {
  state.news = news;
  const badge = document.getElementById("news-alert-badge");
  badge.textContent = news?.alert_level || "NORMAL";
  badge.className = `micro-badge ${news?.alert_level === "HIGH_RISK" ? "neg" : "pos"}`;
  document.getElementById("news-meta").textContent = `Sentimiento: ${Number(news?.sentiment_score || 0) >= 0 ? "+" : ""}${news?.sentiment_score || 0} · ${(news?.headlines || []).length} titulares`;

  const rows = news?.headlines || [];
  document.getElementById("crypto-news-list").innerHTML = rows.length
    ? rows
        .slice(0, 5)
        .map(
          (h) => `<div class="news-item sent-${h.sentiment}">
            <a href="${escapeHtml(h.link)}" target="_blank" rel="noopener noreferrer">${escapeHtml(h.title)}</a>
            <span class="muted">${escapeHtml(h.source)} · ${h.sentiment}</span>
          </div>`
        )
        .join("")
    : `<div class="muted">Sin titulares recientes.</div>`;
}

function renderBacktest(bt) {
  if (!bt || bt.status === "empty") return;
  state.backtest = bt;
  const p = bt.primary;

  document.getElementById("kpi-pf").textContent = `PF ${p.profit_factor} · ${p.total_trades}t`;
  document.getElementById("kpi-bt-meta").textContent = `Win ${p.win_rate_pct}% · Fees ${fmtEur(p.total_fees_eur)}`;

  const wf = bt.walk_forward;
  document.getElementById("wf-bar").innerHTML = `
    <span>IS: <strong class="${wf.in_sample.total_return_pct >= 0 ? "pos" : "neg"}">${fmtPct(wf.in_sample.total_return_pct)}</strong></span>
    <span>OOS: <strong class="${wf.out_of_sample.total_return_pct >= 0 ? "pos" : "neg"}">${fmtPct(wf.out_of_sample.total_return_pct)}</strong> (B&H ${fmtPct(wf.out_of_sample.buy_and_hold_avg_pct)})</span>
  `;

  document.getElementById("sweep-meta").textContent = `${bt.days} días · ${bt.symbols.length} activos líquidos · Capital base ${fmtEur(bt.initial_capital)}`;
  document.getElementById("sweep-body").innerHTML = (bt.session_sweep || [])
    .map(
      (r) => `<tr>
        <td><strong>${escapeHtml(r.session)}</strong></td>
        <td>${fmtEur(r.final_capital)}</td>
        <td class="${r.total_return_pct >= 0 ? "pos" : "neg"}">${fmtPct(r.total_return_pct)}</td>
        <td class="neg">-${r.max_drawdown_pct.toFixed(2)}%</td>
        <td>${r.total_trades} (${r.long_trades || 0}L/${r.short_trades || 0}S)</td>
        <td>${r.win_rate_pct.toFixed(1)}%</td>
        <td>${r.profit_factor.toFixed(2)}</td>
        <td>${fmtEur(r.total_fees_eur)}</td>
      </tr>`
    )
    .join("");

  renderPerfBars(bt.session_sweep);
  updateHeroMetric();
  drawEquityChart();
}

function renderStocks(data) {
  state.stocks = data;
  renderStockPortfolio(data.paper_portfolio);

  document.getElementById("sector-cards").innerHTML = (data.sectors || [])
    .map((sec) => {
      const pill = sec.status === "DEMANDA ALTA" ? "pill-pos" : sec.status === "PRECAUCIÓN" ? "pill-neg" : "pill-neu";
      const newsHtml = (sec.headlines || [])
        .slice(0, 3)
        .map(
          (h) => `<div class="news-item sent-${h.sentiment}">
            <a href="${escapeHtml(h.link)}" target="_blank" rel="noopener noreferrer">${escapeHtml(h.title)}</a>
            <span class="muted">${escapeHtml(h.source)}</span>
          </div>`
        )
        .join("");
      return `<article class="sector-card">
        <div class="sector-head">
          <h3>${escapeHtml(sec.label)}</h3>
          <span class="${pill}">${sec.status} (${sec.catalyst_score >= 0 ? "+" : ""}${sec.catalyst_score})</span>
        </div>
        <div class="news-list">${newsHtml || '<span class="muted">Sin titulares recientes</span>'}</div>
      </article>`;
    })
    .join("");

  document.getElementById("stock-opp-body").innerHTML = (data.top_opportunities || [])
    .map((s) => {
      const sigCls =
        s.signal === "CATALIZADOR + TENDENCIA" ? "pill-pos" : s.signal === "EVITAR / DEBILIDAD" ? "pill-neg" : "pill-neu";
      return `<tr>
        <td><strong>${escapeHtml(s.ticker)}</strong></td>
        <td>${escapeHtml(s.name)} <span class="muted">· ${escapeHtml(s.role)}</span></td>
        <td>$${Number(s.price_usd).toFixed(2)}</td>
        <td class="${s.return_20d_pct >= 0 ? "pos" : "neg"}">${fmtPct(s.return_20d_pct)}</td>
        <td>${s.rsi_14}</td>
        <td>${s.trend}</td>
        <td><strong>${s.composite_score}</strong></td>
        <td><span class="${sigCls}">${s.signal}</span></td>
        <td><button type="button" class="btn btn-buy btn-sm btn-buy-stock" data-ticker="${escapeHtml(s.ticker)}" data-thesis="${escapeHtml(s.sector + " - " + s.signal)}">+ 40€</button></td>
      </tr>`;
    })
    .join("");

  document.querySelectorAll(".btn-buy-stock").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const pf = await fetchJSON("/api/stocks/buy", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ticker: btn.dataset.ticker, amount_eur: 40, thesis: btn.dataset.thesis }),
        });
        renderStockPortfolio(pf);
      } catch (err) {
        alert(`No se pudo simular compra: ${err.message}`);
      } finally {
        btn.disabled = false;
      }
    });
  });

  renderAllocationDonut();
  updateHeroMetric();
}

function renderStockPortfolio(pf) {
  if (!pf) return;
  setSplitBalance("stock-balance", pf.equity);
  const pnlEl = document.getElementById("stock-pnl");
  pnlEl.textContent = `${pf.net_pnl_eur >= 0 ? "↗ +" : "↘ "}${fmtEur(pf.net_pnl_eur)} (${fmtPct(pf.return_pct)})`;
  pnlEl.className = `delta-pill ${pf.net_pnl_eur >= 0 ? "pos" : "neg"}`;
  document.getElementById("stock-cash").textContent = fmtEur(pf.cash);
  document.getElementById("stock-pos-count").textContent = `${(pf.positions || []).length} activas`;

  const tbody = document.getElementById("stock-port-body");
  if (!pf.positions || !pf.positions.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted">Sin posiciones todavía. Pulsa «+ 40€» en cualquier acción del radar.</td></tr>`;
    return;
  }
  tbody.innerHTML = pf.positions
    .map(
      (p) => `<tr>
        <td><strong>${escapeHtml(p.ticker)}</strong></td>
        <td>${escapeHtml(p.sector)}</td>
        <td>${fmtEur(p.cost_eur)}</td>
        <td>$${Number(p.avg_price_usd).toFixed(2)}</td>
        <td>$${Number(p.live_price_usd).toFixed(2)}</td>
        <td class="${p.pnl_eur >= 0 ? "pos" : "neg"}">${fmtEur(p.pnl_eur)} (${fmtPct(p.return_pct)})</td>
        <td>${escapeHtml(p.thesis)}</td>
        <td><button type="button" class="btn btn-danger btn-sm btn-sell-stock" data-ticker="${escapeHtml(p.ticker)}">Vender</button></td>
      </tr>`
    )
    .join("");

  document.querySelectorAll(".btn-sell-stock").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const pfNew = await fetchJSON(`/api/stocks/sell/${encodeURIComponent(btn.dataset.ticker)}`, { method: "POST" });
        renderStockPortfolio(pfNew);
        renderAllocationDonut();
      } finally {
        btn.disabled = false;
      }
    });
  });
}

function getActiveSeries() {
  if (state.chartMode === "backtest") return state.backtest?.primary?.equity_curve || [];
  if (state.chartMode === "paper") return state.desk?.equity_history || [];
  const sEq = state.stocks?.paper_portfolio?.equity ?? 200;
  return (state.desk?.equity_history || [{ ts: Date.now(), equity: 200 }]).map((pt) => ({
    ts: pt.ts,
    equity: Number(pt.equity) + sEq,
  }));
}

function drawEquityChart() {
  const canvas = document.getElementById("equity-canvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  const series = getActiveSeries();
  if (series.length < 2) {
    ctx.fillStyle = "#787885";
    ctx.font = "13px Inter, sans-serif";
    ctx.fillText("Ejecuta un ciclo o selecciona Backtest 365d para ver la curva.", 12, h / 2);
    return;
  }

  const values = series.map((p) => Number(p.equity));
  const base = values[0];
  const minV = Math.min(...values, base) * 0.992;
  const maxV = Math.max(...values, base) * 1.008;
  const span = Math.max(maxV - minV, 1);

  const padL = 12;
  const padR = 54;
  const padT = 26;
  const padB = 22;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const yOf = (v) => padT + plotH - ((v - minV) / span) * plotH;
  const xOf = (idx) => padL + (idx / (series.length - 1)) * plotW;

  // Minimal getquin dotted baseline (no heavy gridlines)
  ctx.save();
  ctx.setLineDash([3, 5]);
  ctx.strokeStyle = "#2b2b34";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(padL, yOf(base));
  ctx.lineTo(w - padR, yOf(base));
  ctx.stroke();
  ctx.restore();

  const isUp = values[values.length - 1] >= base;
  const strokeColor = isUp ? "#59e184" : "#f13824";

  // Crisp 1.8px emerald/coral line
  ctx.beginPath();
  series.forEach((pt, idx) => {
    const x = xOf(idx);
    const y = yOf(pt.equity);
    if (idx === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = strokeColor;
  ctx.lineWidth = 1.9;
  ctx.stroke();

  // Subtle ambient fade under line
  ctx.lineTo(xOf(series.length - 1), h - padB);
  ctx.lineTo(xOf(0), h - padB);
  ctx.closePath();
  const grad = ctx.createLinearGradient(0, padT, 0, h - padB);
  grad.addColorStop(0, isUp ? "rgba(89, 225, 132, 0.18)" : "rgba(241, 56, 36, 0.18)");
  grad.addColorStop(1, "rgba(0, 0, 0, 0)");
  ctx.fillStyle = grad;
  ctx.fill();

  // Vertical "Live" / Hover crosshair + glowing terminal dot
  const focusIdx = state.hoverIdx !== null ? state.hoverIdx : series.length - 1;
  const fx = xOf(focusIdx);
  const fy = yOf(series[focusIdx].equity);

  ctx.save();
  ctx.strokeStyle = "#2e2e38";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(fx, padT - 4);
  ctx.lineTo(fx, h - padB);
  ctx.stroke();
  ctx.restore();

  ctx.fillStyle = "#787885";
  ctx.font = "11px Inter, sans-serif";
  ctx.textAlign = "center";
  ctx.fillText(state.hoverIdx === null ? "Live" : "", fx, padT - 10);

  // Glowing dot
  ctx.beginPath();
  ctx.arc(fx, fy, 7, 0, Math.PI * 2);
  ctx.fillStyle = isUp ? "rgba(89, 225, 132, 0.22)" : "rgba(241, 56, 36, 0.22)";
  ctx.fill();
  ctx.beginPath();
  ctx.arc(fx, fy, 3.5, 0, Math.PI * 2);
  ctx.fillStyle = strokeColor;
  ctx.fill();

  // Right-side clean price labels (min / max)
  ctx.fillStyle = "#787885";
  ctx.font = "11px JetBrains Mono, monospace";
  ctx.textAlign = "left";
  ctx.fillText(`${maxV.toFixed(0)}€`, w - padR + 8, padT + 4);
  ctx.fillText(`${minV.toFixed(0)}€`, w - padR + 8, h - padB);
}

function setupChartHover() {
  const canvas = document.getElementById("equity-canvas");
  const tooltip = document.getElementById("chart-tooltip");
  canvas.addEventListener("mousemove", (e) => {
    const series = getActiveSeries();
    if (series.length < 2) return;
    const rect = canvas.getBoundingClientRect();
    const relX = (e.clientX - rect.left) / rect.width;
    const idx = Math.max(0, Math.min(series.length - 1, Math.round(relX * (series.length - 1))));
    state.hoverIdx = idx;
    const pt = series[idx];
    const dateStr = new Date(pt.ts).toLocaleDateString("es-ES", { day: "2-digit", month: "short", year: "2-digit" });
    tooltip.textContent = `${dateStr} · ${fmtEur(pt.equity)}`;
    tooltip.hidden = false;
    drawEquityChart();
  });
  canvas.addEventListener("mouseleave", () => {
    state.hoverIdx = null;
    tooltip.hidden = true;
    drawEquityChart();
  });
}

async function init() {
  // Primary nav tabs
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".nav-tab").forEach((b) => b.setAttribute("aria-selected", "false"));
      btn.setAttribute("aria-selected", "true");
      const target = btn.dataset.tab;
      document.getElementById("tab-crypto").hidden = target !== "crypto";
      document.getElementById("tab-stocks").hidden = target !== "stocks";
      if (target === "stocks" && !state.stocks) {
        fetchJSON("/api/stocks").then(renderStocks).catch(console.error);
      }
    });
  });

  // Chart sub-tabs
  document.querySelectorAll("[data-chart]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-chart]").forEach((b) => b.setAttribute("aria-selected", "false"));
      btn.setAttribute("aria-selected", "true");
      state.chartMode = btn.dataset.chart;
      state.hoverIdx = null;
      updateHeroMetric();
      drawEquityChart();
    });
  });

  // Allocation sub-tabs
  document.querySelectorAll("[data-alloc]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-alloc]").forEach((b) => b.setAttribute("aria-selected", "false"));
      btn.setAttribute("aria-selected", "true");
      state.allocMode = btn.dataset.alloc;
      renderAllocationDonut();
    });
  });

  document.getElementById("log-filter").addEventListener("change", renderLogs);
  setupChartHover();

  document.getElementById("btn-cycle").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const desk = await fetchJSON("/api/cycle", { method: "POST" });
      renderDesk(desk);
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("btn-backtest").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Calculando...";
    try {
      const bt = await fetchJSON("/api/backtest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days: 365, initial_capital: 200 }),
      });
      renderBacktest(bt);
    } finally {
      btn.disabled = false;
      btn.textContent = "Backtest 365d";
    }
  });

  document.getElementById("btn-reset").addEventListener("click", async () => {
    const desk = await fetchJSON("/api/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ initial_capital: 200 }),
    });
    renderDesk(desk);
  });

  document.getElementById("btn-refresh-sm").addEventListener("click", async () => {
    const [sm, news] = await Promise.all([
      fetchJSON("/api/smart-money?refresh=true"),
      fetchJSON("/api/news?refresh=true"),
    ]);
    renderSmartMoney(sm);
    renderCryptoNews(news);
  });

  document.getElementById("btn-refresh-stocks").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const data = await fetchJSON("/api/stocks?refresh=true");
      renderStocks(data);
    } finally {
      btn.disabled = false;
    }
  });

  try {
    const [desk, sm, bt, news] = await Promise.all([
      fetchJSON("/api/state"),
      fetchJSON("/api/smart-money"),
      fetchJSON("/api/backtest"),
      fetchJSON("/api/news"),
    ]);
    renderDesk(desk);
    renderSmartMoney(sm);
    renderBacktest(bt);
    renderCryptoNews(news);
    fetchJSON("/api/stocks").then(renderStocks).catch(console.error);
  } catch (_err) {
    // Fallback for static hosting (e.g. GitHub Pages) without Python backend
    state.staticMode = true;
    const snap = await fetchJSON("./data/live_state.json");
    if (snap.desk) renderDesk(snap.desk);
    if (snap.smart_money) renderSmartMoney(snap.smart_money);
    if (snap.backtest) renderBacktest(snap.backtest);
    if (snap.news) renderCryptoNews(snap.news);
    if (snap.stocks) renderStocks(snap.stocks);
    if (snap.challenge) {
      const badge = document.getElementById("chart-context-badge");
      if (badge) badge.textContent = `NUBE 24/7 · Día ${snap.challenge.day}/${snap.challenge.total_days}`;
    }
    ["btn-cycle", "btn-backtest", "btn-reset", "btn-refresh-sm", "btn-refresh-stocks"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.hidden = true;
    });
  }
}

init().catch((err) => console.error("AlphaDesk init error:", err));
