import random
from decimal import Decimal as D
from pathlib import Path

import pytest

from rebalance import CASH, Holding, InputError, load_csv, main, make_plan

EXAMPLES = Path(__file__).parent / "examples"


def cash(value, target):
    return Holding(CASH, "", D(value), D(target))


def quantities(plan):
    return {l.holding.ticker: l.quantity for l in plan.trades}


def test_matches_the_reel():
    plan = make_plan(load_csv(EXAMPLES / "us_etf.csv"))
    assert plan.total == 248630
    assert quantities(plan) == {"VOO": -55, "GLD": -25, "BND": 409, "VXUS": 201}
    assert (plan.sold, plan.bought) == (35825, 43525)
    assert plan.max_drift_before == D("0.12")


def test_round_lots():
    plan = make_plan(load_csv(EXAMPLES / "japan_lots.csv"))
    assert quantities(plan)["B002"] == 28
    assert "A001" not in quantities(plan)  # 16.8 shares over, less than half a lot


def test_band_leaves_small_drift_alone():
    plan = make_plan(load_csv(EXAMPLES / "us_etf.csv"), band=D("0.05"))
    assert set(quantities(plan)) == {"VOO", "BND", "VXUS"}


def test_no_sell_spends_only_spare_cash():
    plan = make_plan(load_csv(EXAMPLES / "us_etf.csv"), deposit=D(10000), allow_sell=False)
    assert plan.sold == 0 and plan.bought > 0
    target_cash = plan.total * D("0.05")
    assert abs(plan.cash_after - target_cash) < 73 + 68


def test_sell_out_completely():
    plan = make_plan([Holding("A", "", D(1000), D(0), D(10)), cash(0, 1)])
    assert quantities(plan) == {"A": -100} and plan.cash_after == 1000


def test_cash_row_is_optional():
    plan = make_plan([Holding("A", "", D(600), D("0.5"), D(1)), Holding("B", "", D(400), D("0.5"), D(1))])
    assert quantities(plan) == {"A": -100, "B": 100}


def test_random_portfolios_never_overspend_or_oversell():
    rng = random.Random(1)
    for _ in range(3000):
        n = rng.randint(1, 6)
        cuts = sorted(rng.randint(0, 100) for _ in range(n))
        targets = [D(b - a) / 100 for a, b in zip([0, *cuts], [*cuts, 100])]
        holdings = [
            Holding(f"T{i}", "", D(rng.randint(0, 50000)), targets[i],
                    D(rng.randint(1, 90000)) / 100, D(rng.choice(["1", "10", "100", "0.001"])))
            for i in range(n)
        ] + [cash(rng.randint(1, 20000), targets[n])]
        plan = make_plan(holdings, D(rng.randint(0, 5000)), D(rng.randint(0, 10)) / 100, rng.random() < 0.5)
        assert plan.cash_after >= 0
        assert abs(sum(l.weight_after for l in plan.lines) - 1) < D("1e-20")
        for l in plan.lines:
            assert l.weight_after >= 0
            assert l.quantity % l.holding.lot == 0


@pytest.mark.parametrize("body, message", [
    ("A,10,1,50\nCASH,10,,40", "100%"),
    ("A,10,1,50\nA,10,1,50", "複数行"),
    ("A,10,0,100", "0より大きく"),
    ("A,10,abc,100", "数値ではありません"),
    ("A,-10,1,100", "0以上"),
    ("A,nan,1,100", "0以上"),
    ("A,0,1,100", "合計が0"),
    ("A,,1,100", "value がありません"),
])
def test_bad_input_is_reported(tmp_path, capsys, body, message):
    path = tmp_path / "p.csv"
    path.write_text("ticker,value,price,target\n" + body)
    assert main([str(path)]) == 1
    assert message in capsys.readouterr().err


def test_writes_pdf(tmp_path):
    out = tmp_path / "plan.pdf"
    assert main([str(EXAMPLES / "us_etf.csv"), "--pdf", str(out)]) == 0
    assert out.read_bytes().startswith(b"%PDF")
