"""The page's JavaScript must give the same answers as the tested Python."""
import json
import random
import subprocess
import sys
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).parent
for folder in ("portfolio-rebalancer", "fraud-detector"):
    sys.path.insert(0, str(HERE.parent / folder))
from detector import AMOUNTS, Company, Year, evaluate, load_csv
from rebalance import CASH, Holding, make_plan


def js(code, data):
    script = f"const L=require({json.dumps(str(HERE / 'logic.js'))});const d=JSON.parse(require('fs').readFileSync(0));console.log(JSON.stringify(d.map({code})))"
    out = subprocess.run(["node", "-e", script], input=json.dumps(data), capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_plan_matches_python():
    rng = random.Random(3)
    cases, want = [], []
    for _ in range(3000):
        n = rng.randint(1, 6)
        cuts = sorted(rng.randint(0, 100) for _ in range(n))
        targets = [b - a for a, b in zip([0, *cuts], [*cuts, 100])]
        rows = [(rng.randint(0, 900000), targets[i], rng.randint(1, 9000), rng.choice([1, 10, 100])) for i in range(n)]
        cash, deposit, band, no_sell = rng.randint(1, 300000), rng.randint(0, 50000), rng.randint(0, 10), rng.random() < .5
        p = make_plan([Holding(f"T{i}", "", D(v), D(t) / 100, D(pr), D(l)) for i, (v, t, pr, l) in enumerate(rows)]
                      + [Holding(CASH, "", D(cash), D(targets[n]) / 100)], D(deposit), D(band) / 100, not no_sell)
        want.append([float(l.quantity) for l in p.lines[:-1]] + [float(p.cash_after)])
        cases.append(dict(items=[dict(id=i, value=v, target=t / 100, price=pr, lot=l) for i, (v, t, pr, l) in enumerate(rows)],
                          cash=cash, ct=targets[n] / 100, opt=dict(deposit=deposit, band=band / 100, noSell=no_sell)))
    got = js("c=>{const p=L.plan(c.items,c.cash,c.ct,c.opt);return [...p.lines.map(l=>l.qty),p.cashAfter]}", cases)
    bad = [i for i, (a, b) in enumerate(zip(got, want)) if any(abs(x - y) > 1e-4 for x, y in zip(a, b))]
    assert not bad, (len(bad), cases[bad[0]], got[bad[0]], want[bad[0]])


def test_judge_matches_python():
    rng = random.Random(4)
    companies = load_csv(HERE.parent / "fraud-detector/examples/demo.csv") + load_csv(HERE.parent / "fraud-detector/examples/known_case_alt.csv")
    for i in range(1500):
        years = []
        for y in range(2020, 2020 + rng.randint(1, 5)):
            values = {k: float(rng.randint(1, 1000)) for k in AMOUNTS if rng.random() > .1}
            for k in ("net_income", "operating_cf"):
                if k in values:
                    values[k] = float(rng.randint(-200, 300))
            years.append(Year(y, values))
        companies.append(Company(str(i), "", years))
    got = js("ys=>{const r=L.judge(ys);return [r.score,...Object.values(r.checks).map(c=>c.score)]}",
             [[{"year": y.year, **y.values} for y in c.years] for c in companies])
    for c, g in zip(companies, got):
        r = evaluate(c)
        for a, b in zip(g, [r.score, *(k.score for k in r.checks.values())]):
            assert (a is None) == (b is None) and (a is None or abs(a - b) < 1e-6), c


def test_numbers_as_written_in_japanese_filings():
    texts = ["1,234", "１，２３４", "△56", "▲56", "(56)", "", "abc", "12.5%", "-3", "1.2.3"]
    assert js("t=>{const n=L.num(t);return Number.isNaN(n)?'NaN':n}", texts) == [1234, 1234, -56, -56, -56, None, "NaN", 12.5, -3, "NaN"]


def test_fund_with_zero_target_is_sold_completely():
    item = dict(id=1, value=12345.6, price=1, lot=100, target=0, all=True)
    assert js("i=>{const p=L.plan([i],0,1);return [p.lines[0].qty,p.cashAfter]}", [item]) == [[-12345.6, 12345.6]]
