(() => {
  'use strict';
  const $ = (s) => document.querySelector(s);
  const TZ = -new Date().getTimezoneOffset() * 60; // hiển thị theo giờ máy người xem
  const C = { up: '#3FB950', down: '#F85149', amber: '#F7931A', amber2: '#F7B955', blue: '#58A6FF', muted: '#9AA4B2', grid: '#1E252F', line: '#232A34', panel: '#12161D', bg: '#0B0E13' };

  const fmt = (v, d = 1) => (v == null || isNaN(v) ? '—' : Number(v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d }));
  const sign = (v, d = 2) => (v == null || isNaN(v) ? '—' : (v > 0 ? '+' : v < 0 ? '−' : '') + fmt(Math.abs(v), d));
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const tm = (ts) => (ts ? new Date(ts * 1000).toLocaleString('vi-VN', { hour: '2-digit', minute: '2-digit', day: '2-digit', month: '2-digit' }) : '—');
  const cls = (v) => (v > 0 ? 'up' : v < 0 ? 'down' : '');
  const store = { get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } }, set(k, v) { try { localStorage.setItem(k, v); } catch {} } };

  function toast(msg) {
    const t = $('#toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => t.classList.remove('show'), 3500);
  }

  // ---------------------------------------------------------------- chart
  const LW = window.LightweightCharts;
  const chart = LW.createChart($('#chart'), {
    autoSize: true,
    layout: { background: { color: C.panel }, textColor: C.muted, fontFamily: 'JetBrains Mono, monospace', fontSize: 11 },
    grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
    rightPriceScale: { borderColor: C.line },
    timeScale: { borderColor: C.line, timeVisible: true, secondsVisible: false },
    crosshair: { mode: 0 },
  });
  const candleS = chart.addCandlestickSeries({ upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up, wickDownColor: C.down });
  const volS = chart.addHistogramSeries({ priceFormat: { type: 'volume' }, priceScaleId: 'vol', lastValueVisible: false, priceLineVisible: false });
  chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  const ema20S = chart.addLineSeries({ color: C.amber2, lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  const ema50S = chart.addLineSeries({ color: C.blue, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });

  let bar = store.get('bar', '1H');
  let candles = []; // [t,o,h,l,c,v]
  let priceLines = [];

  const emaArr = (vals, n) => { const k = 2 / (n + 1); let e = null; return vals.map((v) => (e = e == null ? v : v * k + e * (1 - k))); };
  function rsi(cl, n = 14) {
    if (cl.length < n + 1) return null;
    let g = 0, l = 0;
    for (let i = 1; i <= n; i++) { const d = cl[i] - cl[i - 1]; g += Math.max(d, 0); l += Math.max(-d, 0); }
    let ag = g / n, al = l / n;
    for (let i = n + 1; i < cl.length; i++) { const d = cl[i] - cl[i - 1]; ag = (ag * (n - 1) + Math.max(d, 0)) / n; al = (al * (n - 1) + Math.max(-d, 0)) / n; }
    return al === 0 ? 100 : 100 - 100 / (1 + ag / al);
  }
  const toBar = (c) => ({ time: c[0] + TZ, open: c[1], high: c[2], low: c[3], close: c[4] });
  const toVol = (c) => ({ time: c[0] + TZ, value: c[5], color: c[4] >= c[1] ? 'rgba(63,185,80,.35)' : 'rgba(248,81,73,.35)' });

  function updateIndicators(full) {
    const cl = candles.map((c) => c[4]);
    const e20 = emaArr(cl, 20), e50 = emaArr(cl, 50);
    if (full) {
      ema20S.setData(candles.map((c, i) => ({ time: c[0] + TZ, value: e20[i] })));
      ema50S.setData(candles.map((c, i) => ({ time: c[0] + TZ, value: e50[i] })));
    } else if (candles.length) {
      const t = candles[candles.length - 1][0] + TZ;
      ema20S.update({ time: t, value: e20[e20.length - 1] });
      ema50S.update({ time: t, value: e50[e50.length - 1] });
    }
    $('#ind-ema').textContent = fmt(e20[e20.length - 1], 1);
    $('#ind-ema50').textContent = fmt(e50[e50.length - 1], 1);
    const r = rsi(cl);
    $('#ind-rsi').textContent = r == null ? '—' : r.toFixed(1);
  }

  async function loadBar(b) {
    bar = b;
    store.set('bar', b);
    document.querySelectorAll('#tf-tabs button').forEach((x) => x.setAttribute('aria-selected', String(x.dataset.bar === b)));
    try {
      const r = await fetch('/api/candles?bar=' + encodeURIComponent(b));
      const j = await r.json();
      candles = j.candles || [];
      candleS.setData(candles.map(toBar));
      volS.setData(candles.map(toVol));
      updateIndicators(true);
      chart.timeScale().fitContent();
      if (candles.length > 150) chart.timeScale().setVisibleLogicalRange({ from: candles.length - 150, to: candles.length + 5 });
    } catch (e) {
      toast('Không tải được dữ liệu nến');
    }
  }
  document.querySelectorAll('#tf-tabs button').forEach((btn) => btn.addEventListener('click', () => loadBar(btn.dataset.bar)));

  function onCandle(b, c) {
    if (b !== bar) return;
    const last = candles[candles.length - 1];
    if (last && last[0] === c[0]) candles[candles.length - 1] = c;
    else if (!last || c[0] > last[0]) candles.push(c);
    else return;
    candleS.update(toBar(c));
    volS.update(toVol(c));
    updateIndicators(false);
  }

  function drawPositionLines(strategies) {
    priceLines.forEach((pl) => candleS.removePriceLine(pl));
    priceLines = [];
    strategies.filter((s) => s.status === 'open').forEach((s) => {
      const tag = s.timeframe + ' ' + (s.side === 'long' ? 'L' : 'S');
      const add = (price, color, title, style = 2) => price && priceLines.push(candleS.createPriceLine({ price, color, lineWidth: 1, lineStyle: style, axisLabelVisible: true, title: `${tag} ${title}` }));
      add(s.entry_price, C.blue, 'Vào', 0);
      if (!s.tp1_hit) add(s.tp1, C.up, 'TP1');
      add(s.tp2, C.up, 'TP2');
      add(s.sl, C.down, s.tp1_hit ? 'SL (hoà vốn)' : 'SL');
    });
  }

  // ---------------------------------------------------------------- equity chart
  const eqChart = LW.createChart($('#equity'), {
    autoSize: true,
    layout: { background: { color: C.bg }, textColor: C.muted, fontFamily: 'JetBrains Mono, monospace', fontSize: 11 },
    grid: { vertLines: { visible: false }, horzLines: { color: C.grid } },
    rightPriceScale: { borderColor: C.line },
    timeScale: { borderColor: C.line, timeVisible: true },
    handleScroll: false, handleScale: false,
  });
  const eqS = eqChart.addBaselineSeries({
    baseValue: { type: 'price', price: 1000 },
    topLineColor: C.up, topFillColor1: 'rgba(63,185,80,.25)', topFillColor2: 'rgba(63,185,80,.02)',
    bottomLineColor: C.down, bottomFillColor1: 'rgba(248,81,73,.02)', bottomFillColor2: 'rgba(248,81,73,.25)',
    lineWidth: 2, priceLineVisible: false,
  });
  let lastCurveKey = '';

  // ---------------------------------------------------------------- render state
  const STATUS = {
    pending: ['Chờ khớp lệnh', 'st-pending'],
    open: ['Đang giữ lệnh', 'st-open'],
    expired: ['Hết hạn, không khớp', 'st-other'],
    cancelled: ['Đã thay bằng đề xuất mới', 'st-other'],
  };
  const RESULT = { TP2: 'Chốt TP2', BE: 'TP1 + hoà vốn', SL: 'Dính SL', LIQ: 'Bị thanh lý', TIMEOUT: 'Hết thời gian giữ' };
  const SRC = { gemini: 'Gemini', rule: 'Quy tắc' };

  function renderTicker(t) {
    if (!t || t.last == null) return;
    $('#price').textContent = fmt(t.last, 1);
    const ch = $('#chg');
    ch.textContent = t.change24h == null ? '—' : (t.change24h >= 0 ? '▲ ' : '▼ ') + sign(t.change24h) + '%';
    ch.className = 'mono ' + cls(t.change24h);
    $('#hl24').textContent = fmt(t.high24h, 0) + ' / ' + fmt(t.low24h, 0);
    document.title = `${fmt(t.last, 1)} · BTC Futures AI`;
  }

  function renderMacro(m, meta, cfg) {
    if (!m) { $('#macro-summary').textContent = 'Đang thu thập tin tức…'; return; }
    const s = m.score ?? 50;
    const bias = $('#bias');
    if (m.source !== 'gemini') { bias.textContent = '— Chưa có AI'; bias.className = 'bias'; }
    else if (s >= 55) { bias.textContent = '▲ Nghiêng TĂNG'; bias.className = 'bias up'; }
    else if (s <= 45) { bias.textContent = '▼ Nghiêng GIẢM'; bias.className = 'bias down'; }
    else { bias.textContent = '◆ Trung lập'; bias.className = 'bias'; }
    $('#score').textContent = s;
    $('#gauge-mark').style.left = s + '%';
    $('#macro-summary').textContent = m.summary || '';
    let metaTxt = `Cập nhật ${tm(m.created_at)} · mỗi ${cfg.macro_interval} phút`;
    if (meta.running) metaTxt = 'Đang phân tích…';
    if (meta.error) metaTxt += ` · Lỗi lần gần nhất: ${meta.error}`;
    $('#macro-meta').textContent = metaTxt;
    const W = { strong: 'Mạnh', medium: 'Vừa', weak: 'Nhẹ' };
    $('#factors').innerHTML = (m.factors || []).map((f) => `
      <li><div class="f-body"><b>${esc(f.name)}</b><span class="f-note">${esc(f.note)}</span></div>
      <span class="tag ${f.direction === 'up' ? 'up' : 'down'}">${f.direction === 'up' ? '▲' : '▼'} ${W[f.weight] || ''}</span></li>`).join('');
    const hl = m.headlines || [];
    $('#news-count').textContent = hl.length;
    $('#headlines').innerHTML = hl.map((h) => {
      const safe = /^https?:\/\//.test(h.link || '') ? esc(h.link) : '#';
      return `<li><a href="${safe}" target="_blank" rel="noopener noreferrer">${esc(h.title)}</a> <span class="muted">· ${esc(h.source)} · ${tm(h.ts)}</span></li>`;
    }).join('');
  }

  function rr(s) {
    const mid = (s.entry_low + s.entry_high) / 2;
    const risk = Math.abs(mid - s.init_sl), rew = Math.abs(s.tp1 - mid);
    return risk ? (rew / risk).toFixed(1) : '—';
  }

  function distText(s, price) {
    if (!price) return '';
    if (price >= s.entry_low && price <= s.entry_high) return 'Giá đang trong vùng vào — sẽ khớp ngay';
    const target = price < s.entry_low ? s.entry_low : s.entry_high;
    const d = target - price;
    return `Giá cần ${d > 0 ? 'tăng' : 'giảm'} ${fmt(Math.abs(d), 0)} (${(Math.abs(d) / price * 100).toFixed(2)}%) để khớp`;
  }

  // Ước tính tiền theo đúng quy tắc giả lập: TP1 chốt 50%, TP2 chốt 50% còn lại, phí 2 chiều
  function money(s, fee) {
    const entry = s.entry_price || (s.entry_low + s.entry_high) / 2;
    const notional = s.margin * s.leverage;
    const d = s.side === 'long' ? 1 : -1;
    const pnl = (exit, frac) => notional * frac * ((exit - entry) / entry * d) - notional * frac * fee * (1 + exit / entry);
    const sl = pnl(s.init_sl || s.sl, 1);
    const tp1 = pnl(s.tp1, 0.5);
    const tpAll = tp1 + pnl(s.tp2, 0.5);
    return { entry, notional, qty: notional / entry, sl, tp1, tpAll };
  }

  function moneyBlock(s, fee) {
    const m = money(s, fee);
    const pct = (v) => sign(v / s.margin * 100, 1) + '%';
    const riskLine = s.risk_pct != null
      ? `<div class="money-risk">Rủi ro: <b>${fmt(s.risk_pct, 2)}% vốn</b> (${fmt(s.risk_usdt, 2)} USDT nếu dính SL)${sizingMode === 'risk' ? ' · AI đề xuất theo rủi ro' : ''}</div>`
      : '';
    return `<div class="money">
      ${riskLine}
      <div class="money-top">
        <div><small>Số tiền ký quỹ</small><b>${fmt(s.margin, 0)} USDT</b></div>
        <div><small>Đòn bẩy</small><b class="lev">${s.leverage}x</b></div>
        <div><small>Giá trị vị thế</small><b>${fmt(m.notional, 0)} USDT</b><small class="mono">≈ ${m.qty.toFixed(4)} BTC</small></div>
      </div>
      <div class="money-out">
        <span>Dính SL: <b class="down">${sign(m.sl)} USDT</b> <small>(${pct(m.sl)})</small></span>
        <span>Chạm TP1 (50%): <b class="up">${sign(m.tp1)}</b></span>
        <span>Chạm TP2 (cả lệnh): <b class="up">${sign(m.tpAll)} USDT</b> <small>(${pct(m.tpAll)})</small></span>
      </div>
    </div>`;
  }

  function stratCard(s, price, fee) {
    const long = s.side === 'long';
    let [stTxt, stCls] = STATUS[s.status] || ['—', 'st-other'];
    if (s.status === 'closed') { stTxt = RESULT[s.result] || s.result; stCls = 'st-other'; }
    if (s.status === 'open' && s.tp1_hit) stTxt = 'Đã chốt TP1 · giữ 50%';
    let foot = '<span class="muted">—</span>';
    if (s.status === 'open') {
      const now = (s.realized || 0) + (s.unrealized || 0);
      foot = `<b class="${cls(now)}">${sign(now / s.margin * 100)}% · ${sign(now)} USDT</b>`;
    } else if (s.status === 'closed') {
      foot = `<b class="${cls(s.realized)}">${sign(s.realized / s.margin * 100)}% · ${sign(s.realized)} USDT</b>`;
    } else if (s.status === 'pending') {
      foot = `<span class="muted">Chờ tới ${tm(s.valid_until)}</span>`;
    }
    const typeTxt = s.entry_type === 'market' ? 'Vào ngay (market)' : 'Lệnh chờ (limit)';
    const noFunds = s.status === 'pending' && freeBalance != null && freeBalance < 1 ? ' · Số dư khả dụng không đủ để vào lệnh' : '';
    const dist = s.status === 'pending' ? `<div class="dist">${esc(distText(s, price) + noFunds)}</div>` : '';
    const dim = ['expired', 'cancelled'].includes(s.status) ? ' is-dim' : '';
    return `<article class="strat${s.status === 'open' ? ' is-open' : ''}${dim}">
      <div class="s-head"><div class="l"><span class="side ${long ? 'long' : 'short'}">${long ? '▲ LONG' : '▼ SHORT'}</span><b>${esc(s.name)}</b></div>
      <span class="status ${stCls}">${esc(stTxt)}</span></div>
      <div class="s-grid">
        <div><small>${s.entry_price ? 'Giá vào · đã khớp' : typeTxt}</small>${s.entry_price ? fmt(s.entry_price, 1) : fmt(s.entry_low, 0) + ' – ' + fmt(s.entry_high, 0)}</div>
        <div><small>Cắt lỗ${s.tp1_hit ? ' (đã dời)' : ''}</small><span class="down">${fmt(s.sl, 0)}</span></div>
        <div><small>Chốt lời TP1</small><span class="up">${fmt(s.tp1, 0)}</span></div>
        <div><small>Chốt lời TP2</small><span class="up">${fmt(s.tp2, 0)}</span></div>
      </div>
      ${moneyBlock(s, fee)}
      ${dist}
      <div class="s-row"><span>R:R 1 : ${rr(s)}</span><span>${esc(s.timeframe)} · ${SRC[s.source] || s.source} · độ tin cậy ${s.confidence}%</span></div>
      <div class="bar" aria-hidden="true"><i style="width:${Math.max(0, Math.min(100, s.confidence))}%"></i></div>
      ${(s.reasons || []).length ? `<ul class="reasons">${s.reasons.map((r) => `<li>${esc(r)}</li>`).join('')}</ul>` : ''}
      <div class="s-foot"><span class="muted sm">${s.status === 'closed' || s.status === 'open' ? 'PnL (ký quỹ ' + fmt(s.margin, 0) + ' USDT)' : 'Tạo lúc ' + tm(s.created_at)}</span>${foot}</div>
    </article>`;
  }

  let freeBalance = null, sizingMode = 'risk';
  function renderStrategies(st) {
    const meta = st.meta.strategy, cfg = st.config, b = st.batch;
    freeBalance = st.stats ? st.stats.free : null;
    sizingMode = cfg.sizing_mode;
    $('#market-view').textContent = b ? b.market_view || '' : '';
    let txt = b ? `Lần cuối ${tm(b.created_at)} · ${SRC[b.source] || b.source} · tự chạy mỗi ${cfg.strategy_interval} phút · vào lệnh: ${cfg.entry_mode === 'market' ? 'luôn market' : 'AI tự chọn'}` :'Chưa có chiến thuật — đang chờ lần phân tích đầu tiên';
    if (meta.rejected) txt += ` · đã loại ${meta.rejected} đề xuất không hợp lệ`;
    if (meta.running) txt = 'AI đang phân tích…';
    $('#strat-meta').textContent = txt;
    $('#btn-strat').disabled = !!meta.running;
    $('#btn-macro').disabled = !!st.meta.macro.running;
    const list = st.strategies || [];
    $('#strategies').innerHTML = list.length ? list.map((s) => stratCard(s, st.ticker && st.ticker.last, cfg.fee)).join('') : '<p class="empty">AI khuyến nghị đứng ngoài ở thời điểm này.</p>';
    drawPositionLines(list);
  }

  function renderStats(st) {
    const s = st.stats, cfg = st.config;
    $('#paper-cfg').textContent = `Giao dịch giấy · phí ${(cfg.fee * 100).toFixed(3)}%/chiều · TP1 chốt 50% rồi dời SL về hoà vốn`;
    fillForm(cfg);
    const tile = (label, val, sub, c = '') => `<div class="stat"><span>${label}</span><b class="${c}">${val}</b><span>${sub}</span></div>`;
    $('#stats').innerHTML = [
      tile('Số dư khả dụng', `${fmt(s.free, 2)} USDT`, `vốn ${fmt(s.capital, 2)} · đang ký quỹ ${fmt(s.used_margin, 2)}`),
      tile('Tổng PnL đã chốt', `${sign(s.total_pnl)} USDT`, `${sign(s.total_pct)}% vốn · vốn hiện ${fmt(s.equity, 2)}`, cls(s.total_pnl)),
      tile('Tỉ lệ thắng', s.win_rate == null ? '—' : s.win_rate + '%', `${s.wins} thắng / ${s.losses} thua`),
      tile('Profit factor', s.profit_factor == null ? '—' : s.profit_factor, 'lãi gộp / lỗ gộp'),
      tile('Sụt giảm tối đa', s.max_drawdown ? '−' + fmt(s.max_drawdown, 2) + '%' : '0%', 'max drawdown', s.max_drawdown ? 'down' : ''),
      tile('Đang mở', `${s.open_count} lệnh`, `${sign(s.unrealized)} USDT chưa chốt`, cls(s.unrealized)),
    ].join('');

    const curve = s.curve || [];
    const key = curve.map((p) => p.t + ':' + p.v).join('|');
    if (key !== lastCurveKey) {
      lastCurveKey = key;
      let prevT = 0;
      eqS.applyOptions({ baseValue: { type: 'price', price: s.capital } });
      eqS.setData(curve.map((p) => { let t = p.t + TZ; if (t <= prevT) t = prevT + 1; prevT = t; return { time: t, value: p.v }; }));
      eqChart.timeScale().fitContent();
    }
    $('#eq-range').textContent = `${fmt(s.capital, 0)} → ${fmt(s.equity, 2)} USDT`;

    const rows = st.trades || [];
    $('#trades').innerHTML = rows.length ? rows.map((t) => {
      const long = t.side === 'long';
      return `<tr>
        <td class="muted">${tm(t.closed_at)}</td><td>${esc(t.name)} <span class="muted">${esc(t.timeframe)}</span></td>
        <td class="muted">${SRC[t.source] || esc(t.source)}</td>
        <td class="${long ? 'up' : 'down'}"><b>${long ? 'LONG' : 'SHORT'}</b></td>
        <td class="mono">${fmt(t.entry_price, 1)}</td><td class="mono">${fmt(t.exit_price, 1)}</td><td class="mono">${t.leverage}x</td>
        <td class="mono ${cls(t.realized)}"><b>${sign(t.realized)} USDT</b></td>
        <td class="mono ${cls(t.realized)}">${sign(t.realized / t.margin * 100)}%</td>
        <td>${esc(RESULT[t.result] || t.result)}</td></tr>`;
    }).join('') : '<tr><td colspan="10" class="empty">Chưa có lệnh nào được đóng. Lệnh sẽ được giả lập khi giá chạm vùng vào.</td></tr>';
  }

  // ---------------------------------------------------------------- hiệu suất theo nhóm + baseline backtest
  const MIN_SAMPLE = 20;
  const cell = (g, k, f) => (g && g[k] != null ? f(g[k]) : '—');
  const rCls = (g) => (g && g.avg_r != null ? cls(g.avg_r) : '');
  const rFmt = (v) => sign(v, 2);

  function renderCompare(st) {
    const bt = st.backtest || {};
    const res = bt.result, bd = (st.stats || {}).breakdown || { timeframe: {}, side: {}, confidence: {}, all: {} };
    $('#btn-bt').disabled = !!bt.running;
    $('#btn-bt').textContent = bt.running ? 'Đang chạy…' : (res ? 'Chạy lại backtest' : 'Chạy backtest');
    $('#bt-meta').textContent = bt.running ? bt.progress
      : bt.error ? 'Lỗi: ' + bt.error
      : res ? `chạy lúc ${tm(res.created_at)} · phí ${(res.config.fee * 100).toFixed(3)}%, trượt giá ${(res.config.slippage * 100).toFixed(2)}%` : 'chưa chạy';
    const row = (label, b, l, total) => `<tr class="${total ? 'tot' : ''}"><td>${label}</td>
      <td class="mono sep">${cell(b, 'n', (v) => v)}</td><td class="mono">${cell(b, 'win_rate', (v) => v + '%')}</td>
      <td class="mono ${rCls(b)}">${cell(b, 'avg_r', rFmt)}</td><td class="mono">${cell(b, 'profit_factor', (v) => v)}</td><td class="mono">${cell(b, 'max_dd_r', (v) => '−' + v)}</td>
      <td class="mono sep">${cell(l, 'n', (v) => v)}</td><td class="mono">${cell(l, 'win_rate', (v) => v + '%')}</td>
      <td class="mono ${rCls(l)}">${cell(l, 'avg_r', rFmt)}</td><td class="mono">${cell(l, 'profit_factor', (v) => v)}</td>
      <td class="mono ${cls(l && l.pnl)}">${l && l.n ? sign(l.pnl) : '—'}</td></tr>`;
    const tfs = ['5m', '15m', '1H', '4H', '1D'];
    $('#cmp-body').innerHTML = tfs.map((tf) => row(tf, res && res.by_tf[tf], bd.timeframe[tf])).join('')
      + row('Tất cả', res && res.all, bd.all, true);

    const live = bd.all || {};
    let note = '';
    if (!res) note = 'Bấm "Chạy backtest" để có mốc so sánh: bộ quy tắc EMA/ATR đơn giản chạy trên dữ liệu lịch sử.';
    else if (!live.n || live.n < MIN_SAMPLE) note = `Mẫu của AI còn nhỏ (${live.n || 0}/${MIN_SAMPLE} lệnh) — chưa đủ để kết luận AI hơn hay kém baseline.`;
    else if (live.avg_r != null && res.all.avg_r != null) {
      const d = live.avg_r - res.all.avg_r;
      note = d > 0.05 ? `AI đang hơn baseline ${fmt(d, 2)} R/lệnh.` : d < -0.05 ? `AI đang kém baseline ${fmt(-d, 2)} R/lệnh — AI chưa tạo thêm giá trị so với quy tắc đơn giản.` : 'AI và baseline xấp xỉ nhau.';
      note += ' Lưu ý: backtest chạy trên giai đoạn lịch sử, chưa tính funding và vĩ mô.';
    }
    $('#cmp-note').textContent = note;

    const g = (label, x) => `<tr><td>${label}</td><td class="mono">${cell(x, 'n', (v) => v)}</td><td class="mono">${cell(x, 'win_rate', (v) => v + '%')}</td>
      <td class="mono ${rCls(x)}">${cell(x, 'avg_r', rFmt)}</td><td class="mono">${cell(x, 'profit_factor', (v) => v)}</td>
      <td class="mono ${cls(x && x.pnl)}">${x && x.n ? sign(x.pnl) : '—'}</td></tr>`;
    $('#grp-body').innerHTML = [
      g('LONG', bd.side.long), g('SHORT', bd.side.short),
      g('Confidence ≥ 70', bd.confidence['70+']), g('Confidence 50–69', bd.confidence['50-69']), g('Confidence < 50', bd.confidence['<50']),
    ].join('');
  }

  // ---------------------------------------------------------------- nhật ký gọi AI
  let aiLastId = -1;
  async function loadAiCalls() {
    try {
      const j = await (await fetch('/api/ai-calls?limit=20')).json();
      const KIND = { macro: 'Vĩ mô', strategy: 'Chiến thuật' };
      $('#ai-calls').innerHTML = j.calls.length ? j.calls.map((c) => `<tr>
        <td class="muted">${tm(c.created_at)}</td><td>${KIND[c.kind] || esc(c.kind)}</td><td class="mono">${esc(c.model)}</td>
        <td class="${c.ok ? 'up' : 'down'}">${c.ok ? 'OK' : 'Lỗi'}${c.error ? ' <span class="muted sm">' + esc(c.error.slice(0, 90)) + '</span>' : ''}</td>
        <td class="mono">${c.total_tokens == null ? '—' : fmt(c.total_tokens, 0)}</td><td class="mono">${c.latency_ms == null ? '—' : fmt(c.latency_ms / 1000, 1) + 's'}</td>
        <td>${c.has_text ? `<button class="btn ghost sm-btn" data-call="${c.id}" type="button">Xem prompt</button>` : '<span class="muted sm">đã dọn</span>'}</td></tr>`).join('')
        : '<tr><td colspan="7" class="empty">Chưa có lượt gọi nào.</td></tr>';
    } catch { /* bỏ qua, thử lại lần sau */ }
  }
  $('#ai-calls').addEventListener('click', async (e) => {
    const b = e.target.closest('[data-call]');
    if (!b) return;
    const box = $('#ai-detail');
    try {
      const c = await (await fetch('/api/ai-calls/' + b.dataset.call)).json();
      box.textContent = `# Prompt gửi đi\n${c.prompt || '(đã dọn)'}\n\n# Phản hồi thô\n${c.response || '(trống)'}`;
      box.hidden = false;
      box.scrollIntoView({ block: 'nearest' });
    } catch { toast('Không tải được nội dung'); }
  });
  function renderAi(st) {
    const a = st.ai || {};
    $('#ai-usage').textContent = a.calls_24h
      ? `24h qua: ${a.calls_24h} lượt (${a.ok_24h} OK) · ${fmt(a.tokens_24h, 0)} token · TB ${a.avg_ms ? fmt(a.avg_ms / 1000, 1) + 's' : '—'}`
      : 'chưa có lượt gọi nào';
    if (a.last_id !== aiLastId) { aiLastId = a.last_id; loadAiCalls(); }
  }

  function renderState(st) {
    renderTicker(st.ticker);
    const m = st.market || {};
    $('#funding').textContent = m.funding == null ? '—' : (m.funding * 100).toFixed(4) + '%';
    $('#oi').textContent = m.oi_ccy == null ? '—' : fmt(m.oi_ccy, 0) + ' BTC';
    $('#ls').textContent = m.ls_ratio == null ? '—' : m.ls_ratio.toFixed(2);
    $('#inst').textContent = 'OKX · ' + st.config.inst;
    const ok = st.ws.public && st.ws.business;
    $('#ws-dot').className = 'dot ' + (ok ? 'ok' : 'bad');
    $('#ws-text').textContent = ok ? 'OKX WebSocket · live' : 'OKX đang kết nối lại…';
    $('#ai-text').textContent = st.config.ai_enabled ? 'Gemini · ' + st.config.model : 'Chưa có Gemini key · chế độ quy tắc';
    renderMacro(st.macro, st.meta.macro, st.config);
    renderStrategies(st);
    renderStats(st);
    renderCompare(st);
    renderAi(st);
    checkRuns(st);
  }

  // ---------------------------------------------------------------- analysis log
  const TRIGGER = { schedule: 'Tự động 15p', manual: 'Bấm tay', startup: 'Khởi động', reset: 'Đặt lại vốn', 'macro-refresh': 'Làm mới vĩ mô' };
  const CODE = { entered: 'Đã vào lệnh', pending: 'Lệnh chờ', holding: 'Đang giữ', no_trade: 'Không vào', blocked: 'Bị chặn', rejected: 'Bị loại', no_funds: 'Thiếu số dư' };
  let lastRunId = 0, runs = [], oldestRunId = null;

  function runHtml(r) {
    const sumCls = r.entered > 0 ? 'in' : 'out';
    const rows = (r.decisions || []).map((d) => `<tr>
      <td>${esc(d.timeframe)}</td>
      <td><span class="code c-${esc(d.code)}">${CODE[d.code] || esc(d.code)}</span>${d.side ? ` <span class="${d.side === 'long' ? 'up' : 'down'}">${d.side === 'long' ? 'Long' : 'Short'}</span>` : ''}</td>
      <td>${esc(d.reason)}</td>
      <td class="o">${esc(d.outcome)}</td></tr>`).join('');
    return `<details class="run">
      <summary>
        <span class="r-time">${tm(r.created_at)}</span>
        <span class="r-meta">${TRIGGER[r.trigger] || esc(r.trigger)} · ${SRC[r.source] || esc(r.source)} · giá ${fmt(r.price, 1)}${r.macro_score != null ? ' · vĩ mô ' + r.macro_score : ''}</span>
        <span class="r-sum ${sumCls}">${esc(r.summary)}</span>
      </summary>
      <div class="run-body">
        ${r.error ? `<p class="run-err">Gemini lỗi, đã dùng bộ quy tắc: ${esc(r.error)}</p>` : ''}
        <p class="run-view">${esc(r.market_view)}</p>
        <div class="table-wrap"><table class="dec"><tbody>${rows}</tbody></table></div>
      </div>
    </details>`;
  }
  function renderRuns() {
    const box = $('#runs');
    const openIds = new Set([...box.querySelectorAll('details[open]')].map((d) => d.dataset.id));
    box.innerHTML = runs.length ? runs.map(runHtml).join('') : '<p class="empty">Chưa có lần phân tích nào.</p>';
    box.querySelectorAll('details').forEach((d, i) => {
      d.dataset.id = runs[i].id;
      if (openIds.has(String(runs[i].id))) d.open = true;
    });
  }
  async function loadRuns(more = false) {
    try {
      const q = more && oldestRunId ? `&before_id=${oldestRunId}` : '';
      const j = await (await fetch('/api/analyses?limit=30' + q)).json();
      runs = more ? runs.concat(j.runs) : j.runs;
      oldestRunId = runs.length ? runs[runs.length - 1].id : null;
      $('#btn-more-runs').hidden = j.runs.length < 30;
      renderRuns();
    } catch { /* thử lại ở lần cập nhật sau */ }
  }
  $('#btn-more-runs').addEventListener('click', () => loadRuns(true));
  function checkRuns(st) {
    if (st.last_run_id !== lastRunId) {
      lastRunId = st.last_run_id;
      loadRuns(false);
    }
  }

  // ---------------------------------------------------------------- capital form
  const form = $('#cap-form');
  const fCap = $('#f-capital'), fMargin = $('#f-margin'), fLev = $('#f-lev'), fReset = $('#f-reset');
  const fSizing = $('#f-sizing'), fRisk = $('#f-risk');
  let formDirty = false;

  function marginHint() {
    const c = parseFloat(fCap.value), m = parseFloat(fMargin.value), r = parseFloat(fRisk.value);
    const risk = fSizing.value === 'risk';
    $('#risk-field').hidden = !risk;
    $('#f-margin-label').textContent = risk ? 'Ký quỹ tối đa mỗi lệnh (USDT)' : 'Tiền mỗi lệnh (USDT ký quỹ)';
    $('#f-margin-hint').textContent = c > 0 && m > 0 ? `= ${(m / c * 100).toFixed(1)}% vốn${risk ? ' — trần cho 1 lệnh' : ' mỗi lệnh'}` : '';
    $('#f-risk-hint').textContent = c > 0 && r > 0 ? `Dính cắt lỗ mất tối đa ${fmt(c * r / 100, 2)} USDT/lệnh — AI chọn mức thấp hơn khi kém chắc chắn` : '';
  }
  function fillForm(cfg) {
    if (formDirty || form.contains(document.activeElement)) return; // không ghi đè khi đang nhập
    fCap.value = cfg.capital;
    fMargin.value = cfg.margin;
    fLev.value = cfg.max_leverage;
    fSizing.value = cfg.sizing_mode;
    fRisk.value = cfg.max_risk_pct;
    marginHint();
  }
  [fCap, fMargin, fLev, fRisk, fSizing].forEach((el) => el.addEventListener('input', () => { formDirty = true; el.removeAttribute('aria-invalid'); marginHint(); }));

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const capital = parseFloat(fCap.value), margin = parseFloat(fMargin.value), lev = parseInt(fLev.value, 10);
    const sizing = fSizing.value, riskPct = parseFloat(fRisk.value);
    let err = '';
    if (sizing === 'risk' && !(riskPct > 0 && riskPct <= 20)) { err = 'Rủi ro tối đa mỗi lệnh từ 0.1% đến 20%'; fRisk.setAttribute('aria-invalid', 'true'); }
    if (err) { /* đã có lỗi rủi ro */ }
    else if (!(capital > 0)) { err = 'Vốn phải lớn hơn 0'; fCap.setAttribute('aria-invalid', 'true'); }
    else if (!(margin > 0)) { err = 'Tiền mỗi lệnh phải lớn hơn 0'; fMargin.setAttribute('aria-invalid', 'true'); }
    else if (margin > capital) { err = 'Tiền mỗi lệnh không được lớn hơn vốn'; fMargin.setAttribute('aria-invalid', 'true'); }
    else if (!(lev >= 1 && lev <= 125)) { err = 'Đòn bẩy tối đa từ 1 đến 125'; fLev.setAttribute('aria-invalid', 'true'); }
    if (err) { toast(err); return; }
    const reset = fReset.checked;
    if (reset && !confirm('Xoá toàn bộ lịch sử lệnh giả lập và bắt đầu lại từ ' + capital + ' USDT?')) return;
    const btn = $('#btn-save');
    btn.disabled = true;
    try {
      const r = await authFetch('/api/settings', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ capital, margin, max_leverage: lev, sizing_mode: sizing, max_risk_pct: riskPct > 0 ? riskPct : 2, reset }),
      });
      const j = await r.json();
      toast(j.message || j.detail || (r.ok ? 'Đã lưu' : 'Lỗi khi lưu'));
      if (r.ok) { formDirty = false; fReset.checked = false; lastCurveKey = ''; }
    } catch { toast('Không lưu được cài đặt'); }
    btn.disabled = false;
  });

  // ---------------------------------------------------------------- actions
  // gửi kèm API token (nếu máy chủ yêu cầu); hỏi người dùng nhập khi bị 401
  async function authFetch(url, opts = {}, retry = true) {
    const token = store.get('api_token', '');
    const headers = { ...(opts.headers || {}), ...(token ? { Authorization: 'Bearer ' + token } : {}) };
    const r = await fetch(url, { ...opts, headers });
    if (r.status === 401 && retry) {
      const t = window.prompt('Máy chủ yêu cầu API token (API_TOKEN trong .env):');
      if (!t) return r;
      store.set('api_token', t.trim());
      return authFetch(url, opts, false);
    }
    return r;
  }

  async function post(url, btn) {
    btn.disabled = true;
    try {
      const r = await authFetch(url, { method: 'POST' });
      const j = await r.json();
      toast(j.message || j.detail || (r.ok ? 'OK' : 'Lỗi'));
    } catch { toast('Không gửi được yêu cầu'); }
    setTimeout(() => (btn.disabled = false), 3000);
  }
  $('#btn-strat').addEventListener('click', (e) => post('/api/strategies/refresh', e.currentTarget));
  $('#btn-bt').addEventListener('click', (e) => post('/api/backtest', e.currentTarget));
  $('#btn-macro').addEventListener('click', (e) => post('/api/macro/refresh', e.currentTarget));

  // ---------------------------------------------------------------- websocket
  let wsRetry = 1000;
  function connect() {
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
    ws.onopen = () => { wsRetry = 1000; loadBar(bar); };
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.type === 'ticker') renderTicker(m);
      else if (m.type === 'candle') onCandle(m.bar, m.c);
      else if (m.type === 'state') renderState(m);
    };
    ws.onclose = () => {
      $('#ws-dot').className = 'dot bad';
      $('#ws-text').textContent = 'Mất kết nối máy chủ…';
      setTimeout(connect, wsRetry);
      wsRetry = Math.min(wsRetry * 2, 15000);
    };
  }
  loadBar(bar);
  connect();
})();
