"""Generate demo.csv: 20 invented companies, 4 of them with a planted problem.

It shows what the tool does. It is not evidence that the tool finds real fraud.
"""
import csv
import math
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from detector import COLUMNS

PLANTED = {3: "fake_sales", 8: "channel_stuffing", 13: "hidden_stock", 17: "fast_growth"}
rng = random.Random(7)
benford = [math.log10(1 + 1 / d) for d in range(1, 10)]
rows = []
for i in range(1, 21):
    kind = PLANTED.get(i)
    revenue = rng.uniform(50, 900) * 1e8
    margin, cost = rng.uniform(0.03, 0.08), rng.uniform(0.6, 0.8)
    dso, dio = rng.uniform(45, 80), rng.uniform(30, 70)
    growth = {"fake_sales": 1.35, "fast_growth": 1.4}.get(kind, rng.uniform(0.98, 1.08))
    for n, year in enumerate(range(2021, 2026)):
        if n:
            revenue *= growth * rng.uniform(0.98, 1.02)
            dso *= {"fake_sales": 1.35, "channel_stuffing": 1.5 if n == 4 else 1}.get(kind, rng.uniform(0.96, 1.04))
            dio *= 1.3 if kind == "hidden_stock" else rng.uniform(0.95, 1.05)
        profit = revenue * margin * rng.uniform(0.85, 1.15)
        cash = profit * rng.uniform(1.1, 1.7)
        if kind == "fake_sales":
            cash = profit * (0.6 - 0.4 * n)
        elif kind == "channel_stuffing" and n == 4:
            cash = -profit * 0.5
        elif kind == "hidden_stock":
            cash = profit * 0.5
        elif kind == "fast_growth":
            cash = profit * 0.7
        digits = [0] * 9
        for d in rng.choices(range(9), benford, k=90):
            digits[d] += 1
        rows.append([
            f"X{i:03}", f"架空企業{i:02}", year, *(round(v, -6) for v in (
                revenue, revenue * cost, revenue * dso / 365, revenue * cost * dio / 365, profit, cash,
                revenue * rng.uniform(0.9, 1.0),
            )), *digits,
        ])
with open(Path(__file__).with_name("demo.csv"), "w", encoding="utf-8", newline="") as f:
    w = csv.writer(f)
    w.writerow(COLUMNS)
    w.writerows([[f"{v:.0f}" if isinstance(v, float) else v for v in r] for r in rows])
