// Pure calculations, no page access. Mirrors rebalance.py and detector.py.
(function (root) {
  const EPS = 1e-9;

  // items: {id, value, price, lot, target, all}. Money in yen, target 0..1.
  // all: may be sold down to nothing even when the holding is not a whole number of lots.
  function plan(items, cash, cashTarget, opt = {}) {
    const { deposit = 0, band = 0, noSell = false } = opt;
    const money = cash + deposit;
    const total = items.reduce((s, i) => s + i.value, money);
    if (!(total > 0)) return null;
    let ideal = items.map((i) => {
      const gap = i.target * total - i.value;
      return Math.abs(gap) / total < band - EPS || (gap < 0 && noSell) ? 0 : gap;
    });
    const sum = (f) => ideal.reduce((s, g) => s + f(g), 0);
    const wanted = sum((g) => Math.max(g, 0)), proceeds = sum((g) => Math.max(-g, 0));
    const available = Math.max(0, money + proceeds - cashTarget * total);
    if (wanted > available) ideal = ideal.map((g) => (g > 0 ? (g * available) / wanted : g));
    const qty = items.map((i, n) => {
      const lots = ideal[n] / i.price / i.lot;
      if (lots >= 0) return Math.floor(lots + 0.5 + EPS) * i.lot;
      if (i.all && i.target === 0) return -i.value / i.price;
      return -Math.min(Math.floor(-lots + 0.5 + EPS), Math.floor(i.value / i.price / i.lot + EPS)) * i.lot;
    });
    const after = () => money - items.reduce((s, i, n) => s + qty[n] * i.price, 0);
    while (after() < -1e-6) {
      let worst = -1, over = -Infinity;
      items.forEach((i, n) => {
        const d = qty[n] * i.price - ideal[n];
        if (qty[n] > EPS && d > over) { over = d; worst = n; }
      });
      qty[worst] -= items[worst].lot;
    }
    const lines = items.map((i, n) => ({
      id: i.id, qty: qty[n], amount: qty[n] * i.price, target: i.target,
      before: i.value / total, after: (i.value + qty[n] * i.price) / total,
    }));
    return { total, cashAfter: Math.max(0, after()), cashBefore: money / total, cashTarget, lines };
  }

  const WEIGHTS = { receivables: 0.3, cash: 0.3, accruals: 0.2, inventory: 0.2 };
  const ramp = (x, lo, hi) => 100 * Math.min(1, Math.max(0, (x - lo) / (hi - lo)));
  const has = (v) => typeof v === "number" && Number.isFinite(v);

  function daysCheck(years, stock, flow) {
    const days = years.filter((y) => has(y[stock]) && y[flow] > 0).map((y) => [y.year, (y[stock] / y[flow]) * 365]);
    if (days.length < 2) return { score: null, why: "missing" };
    const shares = years.filter((y) => has(y[stock]) && y.total_assets > 0).map((y) => y[stock] / y.total_assets);
    const share = Math.max(...shares);
    if (shares.length && share < 0.03) return { score: 0, why: "small", share };
    const grow = (a, b) => Math.max(b, 15) / Math.max(a, 15);
    const c = [];
    for (let n = 1; n < days.length; n++) {
      const [y0, a] = days[n - 1], [y1, b] = days[n];
      if (y1 - y0 === 1) c.push({ score: ramp(grow(a, b), 1.15, 1.6), y0, a, y1, b });
    }
    const [y0, a] = days[0], [y1, b] = days[days.length - 1];
    const whole = { score: ramp(grow(a, b), 1.3, 2.5), y0, a, y1, b };
    c.push(whole);
    const best = c.reduce((m, x) => (x.score > m.score ? x : m));
    return { why: "days", ...(best.score === 0 ? whole : best) };
  }

  function cashCheck(years) {
    const ys = years.filter((y) => has(y.net_income) && has(y.operating_cf));
    if (ys.length < 2) return { score: null, why: "missing" };
    const profit = ys.reduce((s, y) => s + y.net_income, 0), cash = ys.reduce((s, y) => s + y.operating_cf, 0);
    if (profit <= 0) return { score: null, why: "loss" };
    return { score: 100 * Math.min(1, Math.max(0, (0.8 - cash / profit) / 0.8)), why: "ratio", ratio: cash / profit, n: ys.length };
  }

  function accrualsCheck(years) {
    let worst = null, prev = null;
    for (const y of years) {
      if (has(y.net_income) && has(y.operating_cf) && y.total_assets > 0) {
        const base = prev && prev.year === y.year - 1 && prev.total_assets > 0 ? (y.total_assets + prev.total_assets) / 2 : y.total_assets;
        const value = (y.net_income - y.operating_cf) / base;
        if (!worst || value > worst.value) worst = { value, year: y.year };
      }
      prev = y;
    }
    return worst ? { score: ramp(worst.value, 0.05, 0.2), why: "accruals", ...worst } : { score: null, why: "missing" };
  }

  function judge(input) {
    const years = [...input].sort((a, b) => a.year - b.year);
    const checks = {
      receivables: daysCheck(years, "receivables", "revenue"),
      cash: cashCheck(years),
      accruals: accrualsCheck(years),
      inventory: daysCheck(years, "inventories", "cost_of_sales"),
    };
    const usable = Object.keys(checks).filter((k) => checks[k].score !== null);
    const coverage = usable.reduce((s, k) => s + WEIGHTS[k], 0);
    let score = null;
    if (coverage >= 0.5 - EPS) {
      const avg = usable.reduce((s, k) => s + WEIGHTS[k] * checks[k].score, 0) / coverage;
      score = (avg + Math.max(...usable.map((k) => checks[k].score))) / 2;
    }
    return { score, checks };
  }

  // "1,234" "１２３４" "△56" "▲56" "(56)" → number; blank → null; anything else → NaN
  function num(text) {
    let t = String(text ?? "").normalize("NFKC").replace(/[,\s円口株¥$%]/g, "");
    if (!t) return null;
    t = t.replace(/^[△▲−–]/, "-").replace(/^\((.+)\)$/, "-$1");
    return /^-?(\d+\.?\d*|\.\d+)$/.test(t) ? Number(t) : NaN;
  }

  const api = { plan, judge, num };
  if (typeof module !== "undefined") module.exports = api;
  root.Logic = api;
})(typeof self !== "undefined" ? self : globalThis);
