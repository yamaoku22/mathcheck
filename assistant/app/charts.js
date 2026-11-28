/* Voice Secretary charts: portfolio donut, balance trend line, monthly spending bars.
   Plain SVG, no library. Colors come from CSS custom properties (--s1..--s7, --sx, --chart-*),
   so the page that includes this file owns the palette. Shared by the phone app and the desktop page. */
(function () {
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const S = (tag, attrs = {}, ...kids) => {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) if (v != null) el.setAttribute(k, v);
    for (const c of kids.flat()) if (c != null) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    return el;
  };
  const H = (tag, cls, text) => { const el = document.createElement(tag); if (cls) el.className = cls; if (text != null) el.textContent = text; return el; };
  const yen = n => (n < 0 ? "-" : "") + "¥" + Math.abs(Math.round(n || 0)).toLocaleString("ja-JP");
  const yenShort = n => {
    const a = Math.abs(n), sg = n < 0 ? "-" : "";
    if (a >= 1e8) return sg + (a / 1e8).toFixed(a >= 1e9 ? 0 : 1).replace(/\.0$/, "") + "億";
    if (a >= 1e4) return sg + (a / 1e4).toFixed(a >= 1e5 ? 0 : 1).replace(/\.0$/, "") + "万";
    return sg + Math.round(a).toLocaleString("ja-JP");
  };

  // Asset kinds keep the same color wherever they appear (color follows the entity, never its rank).
  const KINDS = {
    bank: { label: "銀行", color: "var(--s1)" }, securities: { label: "証券", color: "var(--s2)" },
    cash: { label: "現金", color: "var(--s3)" }, emoney: { label: "電子マネー・QR", color: "var(--s4)" },
    point: { label: "ポイント", color: "var(--s5)" }, pension: { label: "年金", color: "var(--s6)" },
    crypto: { label: "暗号資産", color: "var(--s7)" }, insurance: { label: "保険", color: "var(--sx)" },
    other: { label: "その他", color: "var(--sx)" }, card: { label: "カード（未払い）", color: "var(--sx)" },
    loan: { label: "ローン", color: "var(--sx)" },
  };
  const ORDER = ["bank", "securities", "cash", "emoney", "point", "pension", "crypto", "insurance", "other"];

  function niceTicks(min, max, count = 4) {
    if (min === max) { const d = Math.abs(min) * 0.1 || 1; min -= d; max += d; }
    const raw = (max - min) / count, mag = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / mag;
    const step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * mag;
    const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step, ticks = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.round(v));
    return { lo, hi, ticks };
  }
  function tooltip(box) {
    let tip = box.querySelector(":scope > .vs-tip");
    if (!tip) {
      tip = H("div", "vs-tip"); tip.hidden = true; box.append(tip);
      document.addEventListener("pointerdown", e => { if (!box.contains(e.target)) { tip.hidden = true; box.dispatchEvent(new Event("vs-clear")); } });
    }
    return tip;
  }
  const isMouse = e => !e.pointerType || e.pointerType === "mouse";
  function placeTip(box, tip, x, y, lines) {
    tip.replaceChildren(...lines.map((l, i) => H("div", i ? "vs-tip-v" : "vs-tip-k", l)));
    tip.hidden = false;
    const bw = box.clientWidth, tw = tip.offsetWidth;
    tip.style.left = Math.max(4, Math.min(bw - tw - 4, x - tw / 2)) + "px";
    tip.style.top = Math.max(0, y - tip.offsetHeight - 10) + "px";
  }

  /* Portfolio donut. accounts: [{kind, balance, name}] — only positive balances are assets. */
  function portfolio(box, accounts) {
    const totals = {};
    for (const a of accounts) if (a.balance > 0) { const k = KINDS[a.kind] && ORDER.includes(a.kind) ? a.kind : "other"; totals[k] = (totals[k] || 0) + a.balance; }
    const segs = ORDER.filter(k => totals[k] > 0).map(k => ({ key: k, label: KINDS[k].label, value: totals[k], color: KINDS[k].color }));
    const total = segs.reduce((s, x) => s + x.value, 0);
    box.replaceChildren();
    if (!total) { box.append(H("div", "empty", "資産の内訳は、口座の残高を登録すると表示されます。")); return; }
    const wrap = H("div", "vs-pf");
    const r = 76, w = 20, c = 90;
    const svg = S("svg", { viewBox: "0 0 180 180", class: "vs-donut", role: "img", "aria-label": "資産の内訳: " + segs.map(s => `${s.label} ${Math.round(s.value / total * 100)}%`).join("、") });
    const c1 = S("text", { x: c, y: c - 4, "text-anchor": "middle", class: "vs-dc1" }, "資産合計");
    const c2 = S("text", { x: c, y: c + 18, "text-anchor": "middle", class: "vs-dc2" }, yenShort(total));
    const reset = () => { c1.textContent = "資産合計"; c2.textContent = yenShort(total); svg.querySelectorAll("path").forEach(p => p.classList.remove("on", "dim")); };
    let a0 = -Math.PI / 2;
    const legend = H("ul", "vs-legend");
    for (const s of segs) {
      let a1 = a0 + s.value / total * Math.PI * 2;
      if (a1 - a0 >= Math.PI * 2 - 1e-6) a1 = a0 + Math.PI * 2 - 1e-4;
      const r0 = r - w, big = a1 - a0 > Math.PI ? 1 : 0, P = (rr, a) => `${(c + rr * Math.cos(a)).toFixed(2)} ${(c + rr * Math.sin(a)).toFixed(2)}`;
      const path = S("path", { d: `M${P(r, a0)}A${r} ${r} 0 ${big} 1 ${P(r, a1)}L${P(r0, a1)}A${r0} ${r0} 0 ${big} 0 ${P(r0, a0)}Z`, fill: s.color, class: "vs-seg", tabindex: "0" });
      const pct = (s.value / total * 100).toFixed(1).replace(/\.0$/, "") + "%";
      const show = () => { c1.textContent = s.label; c2.textContent = `${yenShort(s.value)}・${pct}`; svg.querySelectorAll("path").forEach(p => p.classList.toggle("dim", p !== path)); path.classList.add("on"); };
      path.addEventListener("pointerenter", show); path.addEventListener("focus", show); path.addEventListener("click", show);
      path.addEventListener("pointerleave", e => { if (isMouse(e)) reset(); }); path.addEventListener("blur", reset);
      svg.append(path);
      const li = H("li");
      const sw = H("i"); sw.style.background = s.color;
      li.append(sw, H("span", "n", s.label), H("span", "p", pct), H("span", "v", yen(s.value)));
      li.addEventListener("pointerenter", show); li.addEventListener("click", show); li.addEventListener("pointerleave", e => { if (isMouse(e)) reset(); });
      legend.append(li);
      a0 = a1;
    }
    svg.append(c1, c2);
    box.addEventListener("vs-clear", reset);
    document.addEventListener("pointerdown", e => { if (!box.contains(e.target)) reset(); });
    wrap.append(svg, legend);
    box.append(wrap);
  }

  /* Balance trend (step line: a balance holds until the next record). points: [{date:"YYYY-MM-DD", value}] */
  function trend(box, points, opts = {}) {
    box.replaceChildren();
    const pts = points.filter(p => p && p.date && Number.isFinite(p.value)).sort((a, b) => a.date.localeCompare(b.date));
    if (pts.length < 2) { box.append(H("div", "empty", opts.empty || "推移は、残高を2日以上記録すると表示されます。")); return; }
    const W = Math.max(260, box.clientWidth || 320), Ht = opts.height || 180, L = 46, R = 14, T = 14, B = 26;
    const t = d => new Date(d + "T00:00").getTime();
    const x0 = t(pts[0].date), x1 = t(pts[pts.length - 1].date) || x0 + 1;
    const vals = pts.map(p => p.value), yt = niceTicks(Math.min(...vals), Math.max(...vals), 3);
    const X = ms => L + (W - L - R) * (ms - x0) / Math.max(1, x1 - x0), Y = v => T + (Ht - T - B) * (1 - (v - yt.lo) / Math.max(1, yt.hi - yt.lo));
    const svg = S("svg", { viewBox: `0 0 ${W} ${Ht}`, width: "100%", class: "vs-line", role: "img", "aria-label": `${opts.label || "残高の推移"}: ${pts[0].date} ${yen(pts[0].value)} から ${pts[pts.length - 1].date} ${yen(pts[pts.length - 1].value)}` });
    const grid = S("g", { class: "vs-grid" });
    for (const v of yt.ticks) { grid.append(S("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v) }), S("text", { x: L - 6, y: Y(v) + 4, "text-anchor": "end" }, yenShort(v))); }
    const fmt = d => { const [, m, dd] = d.split("-"); return `${+m}/${+dd}`; };
    grid.append(S("text", { x: L, y: Ht - 6, "text-anchor": "start" }, fmt(pts[0].date)), S("text", { x: W - R, y: Ht - 6, "text-anchor": "end" }, fmt(pts[pts.length - 1].date)));
    let d = `M${X(t(pts[0].date))} ${Y(pts[0].value)}`;
    for (let i = 1; i < pts.length; i++) d += `H${X(t(pts[i].date))}V${Y(pts[i].value)}`;
    const gid = "g" + Math.random().toString(36).slice(2, 8);
    const defs = S("defs", {}, S("linearGradient", { id: gid, x1: 0, y1: 0, x2: 0, y2: 1 }, S("stop", { offset: "0", "stop-color": "var(--chart-line)", "stop-opacity": ".28" }), S("stop", { offset: "1", "stop-color": "var(--chart-line)", "stop-opacity": "0" })));
    const area = S("path", { d: `${d}V${Y(yt.lo)}H${X(x0)}Z`, fill: `url(#${gid})` });
    const line = S("path", { d, fill: "none", stroke: "var(--chart-line)", "stroke-width": 2, "stroke-linejoin": "round" });
    const last = pts[pts.length - 1];
    const end = S("circle", { cx: X(t(last.date)), cy: Y(last.value), r: 4, fill: "var(--chart-line)", stroke: "var(--surface)", "stroke-width": 2 });
    const cross = S("g", { class: "vs-cross", visibility: "hidden" }, S("line", { y1: T, y2: Ht - B }), S("circle", { r: 4.5, fill: "var(--chart-line)", stroke: "var(--surface)", "stroke-width": 2 }));
    const hit = S("rect", { x: L, y: T, width: W - L - R, height: Ht - T - B, fill: "transparent" });
    svg.append(defs, grid, area, line, end, cross, hit);
    box.append(svg);
    const tip = tooltip(box);
    const move = ev => {
      const rect = svg.getBoundingClientRect(), mx = (ev.clientX - rect.left) * W / rect.width, ms = x0 + (mx - L) / (W - L - R) * (x1 - x0);
      let p = pts[0]; for (const q of pts) if (t(q.date) <= ms) p = q;
      const px = Math.max(L, Math.min(W - R, mx)), py = Y(p.value);
      cross.setAttribute("visibility", "visible"); cross.firstChild.setAttribute("x1", px); cross.firstChild.setAttribute("x2", px);
      cross.lastChild.setAttribute("cx", px); cross.lastChild.setAttribute("cy", py);
      const dt = new Date(ms); const ds = `${dt.getMonth() + 1}/${dt.getDate()}`;
      placeTip(box, tip, px * rect.width / W, py * rect.height / Ht, [ds, yen(p.value)]);
    };
    hit.addEventListener("pointermove", move); hit.addEventListener("pointerdown", move);
    const clear = () => { cross.setAttribute("visibility", "hidden"); tip.hidden = true; };
    hit.addEventListener("pointerleave", e => { if (isMouse(e)) clear(); });
    box.addEventListener("vs-clear", clear);
  }

  /* Monthly spending bars with an optional budget line. months: [{month:"YYYY-MM", expense, income, top_category}] */
  function spending(box, months, budget, current) {
    box.replaceChildren();
    if (!months.length || !months.some(m => m.expense > 0)) { box.append(H("div", "empty", "支出を記録すると、月ごとの推移が表示されます。")); return; }
    const W = Math.max(260, box.clientWidth || 320), Ht = 170, L = 40, R = 10, T = 12, B = 24;
    const maxV = Math.max(...months.map(m => m.expense), budget || 0), yt = niceTicks(0, maxV, 3);
    const Y = v => T + (Ht - T - B) * (1 - v / Math.max(1, yt.hi)), slot = (W - L - R) / months.length, bw = Math.min(28, slot * 0.6);
    const svg = S("svg", { viewBox: `0 0 ${W} ${Ht}`, width: "100%", class: "vs-bars", role: "img", "aria-label": "月ごとの支出: " + months.map(m => `${+m.month.slice(5)}月 ${yen(m.expense)}`).join("、") });
    const grid = S("g", { class: "vs-grid" });
    for (const v of yt.ticks) grid.append(S("line", { x1: L, x2: W - R, y1: Y(v), y2: Y(v) }), S("text", { x: L - 6, y: Y(v) + 4, "text-anchor": "end" }, yenShort(v)));
    svg.append(grid);
    const tip = tooltip(box);
    months.forEach((m, i) => {
      const cx = L + slot * (i + .5), top = Y(m.expense), base = Y(0), h = Math.max(0, base - top), r = Math.min(4, h, bw / 2);
      const x = cx - bw / 2, isCur = m.month === current;
      const d = h > 0 ? `M${x} ${base}V${top + r}Q${x} ${top} ${x + r} ${top}H${x + bw - r}Q${x + bw} ${top} ${x + bw} ${top + r}V${base}Z` : "";
      const g = S("g", { class: "vs-bar" + (isCur ? " cur" : ""), tabindex: "0" },
        S("rect", { x: cx - slot / 2, y: T, width: slot, height: Ht - T - B, fill: "transparent" }),
        d ? S("path", { d, class: "vs-barfill" }) : null,
        S("text", { x: cx, y: Ht - 6, "text-anchor": "middle", class: "vs-xl" }, (+m.month.slice(5)) + "月"));
      const show = () => placeTip(box, tip, cx * box.clientWidth / W, top * (svg.getBoundingClientRect().height || Ht) / Ht,
        [`${m.month.replace("-", "年")}月`, `支出 ${yen(m.expense)}`, `収入 ${yen(m.income)}`].concat(m.top_category ? [`一番多い: ${m.top_category}`] : []));
      g.addEventListener("pointerenter", show); g.addEventListener("pointerdown", show); g.addEventListener("focus", show);
      g.addEventListener("pointerleave", e => { if (isMouse(e)) tip.hidden = true; }); g.addEventListener("blur", () => tip.hidden = true);
      svg.append(g);
    });
    if (budget) svg.append(S("line", { x1: L, x2: W - R, y1: Y(budget), y2: Y(budget), class: "vs-budget" }), S("text", { x: L + 4, y: Y(budget) - 5, "text-anchor": "start", class: "vs-budget-l" }, "予算 " + yenShort(budget)));
    box.append(svg);
  }

  // Net-worth series for a range, carrying the last value before the range in, and ending today.
  function series(history, currentValue, days, today) {
    const pts = (history || []).map(h => ({ date: h.date, value: h.net_worth }));
    if (!pts.length) return [];
    const from = days ? new Date(new Date(today + "T00:00").getTime() - days * 864e5) : null;
    const fromS = from ? `${from.getFullYear()}-${String(from.getMonth() + 1).padStart(2, "0")}-${String(from.getDate()).padStart(2, "0")}` : null;
    let out = fromS ? pts.filter(p => p.date >= fromS) : pts.slice();
    const before = fromS ? pts.filter(p => p.date < fromS).pop() : null;
    if (before) out.unshift({ date: fromS, value: before.value });
    if (!out.length || out[out.length - 1].date < today) out.push({ date: today, value: currentValue });
    return out;
  }

  /* Money calendar: one month grid, each day shows spending (−) and income (+); deeper fill = more spent.
     opts: {month:"YYYY-MM", items:[{date,type,amount,category,memo}], events:[{date}], today:"YYYY-MM-DD",
            selected, onSelect(date), compact} */
  function calendar(box, opts) {
    const [y, m] = opts.month.split("-").map(Number), first = new Date(y, m - 1, 1), days = new Date(y, m, 0).getDate();
    const byDay = {};
    for (const x of opts.items || []) {
      if (!x.date || x.date.slice(0, 7) !== opts.month) continue;
      const d = byDay[x.date] || (byDay[x.date] = { inc: 0, out: 0, n: 0 });
      if (x.type === "income") d.inc += Number(x.amount) || 0; else d.out += Number(x.amount) || 0;
      d.n++;
    }
    const evs = {};
    for (const e of opts.events || []) if (e.date) evs[e.date] = (evs[e.date] || 0) + 1;
    const maxOut = Math.max(1, ...Object.values(byDay).map(d => d.out));
    const grid = H("div", "vs-cal" + (opts.compact ? " compact" : ""));
    grid.setAttribute("role", "grid"); grid.setAttribute("aria-label", `${y}年${m}月の収支カレンダー`);
    ["日", "月", "火", "水", "木", "金", "土"].forEach((w, i) => grid.append(H("div", "vs-cal-h" + (i === 0 ? " sun" : i === 6 ? " sat" : ""), w)));
    for (let i = 0; i < first.getDay(); i++) grid.append(H("div", "vs-cal-pad"));
    const fmt = n => opts.compact || n >= 1e5 ? yenShort(n) : Math.round(n).toLocaleString("ja-JP");
    for (let d = 1; d <= days; d++) {
      const ds = `${opts.month}-${String(d).padStart(2, "0")}`, v = byDay[ds], wd = (first.getDay() + d - 1) % 7;
      const cell = document.createElement("button");
      cell.type = "button";
      cell.className = "vs-cal-d" + (ds === opts.today ? " today" : "") + (ds === opts.selected ? " sel" : "") + (ds > opts.today ? " future" : "") + (wd === 0 ? " sun" : wd === 6 ? " sat" : "");
      if (v && v.out) cell.style.setProperty("--heat", (0.08 + 0.42 * Math.sqrt(v.out / maxOut)).toFixed(3));
      const label = [`${m}月${d}日`, v && v.out ? `支出 ${yen(v.out)}` : "", v && v.inc ? `収入 ${yen(v.inc)}` : "", evs[ds] ? `予定 ${evs[ds]}件` : ""].filter(Boolean).join("、");
      cell.setAttribute("aria-label", label);
      cell.append(H("span", "dn", String(d)));
      if (evs[ds]) cell.append(H("i", "ev"));
      if (v && v.out) cell.append(H("span", "out", "−" + fmt(v.out)));
      if (v && v.inc) cell.append(H("span", "inc", "+" + fmt(v.inc)));
      cell.addEventListener("click", () => opts.onSelect && opts.onSelect(ds === opts.selected ? null : ds));
      grid.append(cell);
    }
    box.replaceChildren(grid);
    return byDay;
  }

  window.VSCharts = { portfolio, trend, spending, series, calendar, yen, yenShort, KINDS };
})();
