"""Work out the exact trades that bring a portfolio back to its target weights.

    python rebalance.py examples/us_etf.csv --pdf rebalance_plan.pdf

All arithmetic is plain Decimal code: no AI guesses and no network access.
"""
from __future__ import annotations

import argparse
import csv
import sys
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

ZERO = Decimal(0)
CASH = "CASH"


class InputError(ValueError):
    """The portfolio file or an option cannot be used as given."""


@dataclass(frozen=True)
class Holding:
    ticker: str
    name: str
    value: Decimal
    target: Decimal  # fraction, 0..1
    price: Decimal = Decimal(1)
    lot: Decimal = Decimal(1)  # smallest tradable quantity

    @property
    def is_cash(self) -> bool:
        return self.ticker == CASH


@dataclass(frozen=True)
class Line:
    holding: Holding
    weight_before: Decimal
    weight_after: Decimal
    quantity: Decimal  # positive = buy, negative = sell; 0 for cash
    amount: Decimal  # signed cash value of the trade; change in balance for cash

    @property
    def drift_before(self) -> Decimal:
        return self.weight_before - self.holding.target

    @property
    def drift_after(self) -> Decimal:
        return self.weight_after - self.holding.target


@dataclass(frozen=True)
class Plan:
    total: Decimal
    cash_after: Decimal
    lines: list[Line]

    @property
    def trades(self) -> list[Line]:
        return [l for l in self.lines if l.quantity]

    @property
    def bought(self) -> Decimal:
        return sum((l.amount for l in self.trades if l.quantity > 0), ZERO)

    @property
    def sold(self) -> Decimal:
        return -sum((l.amount for l in self.trades if l.quantity < 0), ZERO)

    @property
    def max_drift_before(self) -> Decimal:
        return max(abs(l.drift_before) for l in self.lines)

    @property
    def max_drift_after(self) -> Decimal:
        return max(abs(l.drift_after) for l in self.lines)


def parse_number(text: str, what: str) -> Decimal:
    cleaned = text.strip().replace(",", "").lstrip("$\u00a5\uffe5").rstrip("%")
    try:
        number = Decimal(cleaned)
    except InvalidOperation:
        raise InputError(f"{what}: 数値ではありません: {text!r}") from None
    if not number.is_finite() or number < 0:
        raise InputError(f"{what}: 0以上の数値にしてください: {text!r}")
    return number


def load_csv(path: str) -> list[Holding]:
    """Columns: ticker, target (%), price, and shares or value. Optional: name, lot."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    holdings = []
    for number, raw in enumerate(rows, start=2):
        row = {(k or "").strip().lower(): v.strip() for k, v in raw.items() if isinstance(v, str)}
        ticker = row.get("ticker", "").upper()
        if not ticker:
            raise InputError(f"{number}行目: ticker がありません")

        def get(column: str) -> Decimal:
            if not row.get(column):
                raise InputError(f"{number}行目 ({ticker}): {column} がありません")
            return parse_number(row[column], f"{number}行目 ({ticker}) {column}")

        target = get("target") / 100
        name = row.get("name", "")
        if ticker == CASH:
            holdings.append(Holding(CASH, name or "現金", get("value"), target))
            continue
        price = get("price")
        lot = get("lot") if row.get("lot") else Decimal(1)
        if not price or not lot:
            raise InputError(f"{number}行目 ({ticker}): price と lot は0より大きくしてください")
        if row.get("shares") and row.get("value"):
            raise InputError(f"{number}行目 ({ticker}): shares と value はどちらか一方だけにしてください")
        value = get("shares") * price if row.get("shares") else get("value")
        holdings.append(Holding(ticker, name, value, target, price, lot))
    return holdings


def round_to_lot(quantity: Decimal, lot: Decimal, rounding=ROUND_HALF_UP) -> Decimal:
    return (quantity / lot).quantize(Decimal(1), rounding=rounding) * lot


def make_plan(
    holdings: list[Holding],
    deposit: Decimal = ZERO,
    band: Decimal = ZERO,
    allow_sell: bool = True,
) -> Plan:
    """band is a fraction: holdings that drifted by less than it are left alone."""
    tickers = [h.ticker for h in holdings]
    duplicates = sorted({t for t in tickers if tickers.count(t) > 1})
    if duplicates:
        raise InputError(f"同じ銘柄が複数行あります: {', '.join(duplicates)}")
    target_sum = sum((h.target for h in holdings), ZERO)
    if target_sum != 1:
        raise InputError(f"target の合計が100%ではありません: {target_sum * 100:f}%")
    if CASH not in tickers:
        holdings = [*holdings, Holding(CASH, "現金", ZERO, ZERO)]

    total = sum((h.value for h in holdings), ZERO) + deposit
    if total <= 0:
        raise InputError("資産の合計が0です")
    cash_row = next(h for h in holdings if h.is_cash)
    cash = cash_row.value + deposit

    # Ideal trade per holding in money, before rounding to tradable lots.
    ideal: dict[str, Decimal] = {}
    for h in holdings:
        gap = h.target * total - h.value
        if h.is_cash or abs(gap) / total < band or (gap < 0 and not allow_sell):
            gap = ZERO
        ideal[h.ticker] = gap

    # Skipped sells leave less to spend: share what there is between the buys.
    wanted = sum((g for g in ideal.values() if g > 0), ZERO)
    proceeds = -sum((g for g in ideal.values() if g < 0), ZERO)
    available = max(ZERO, cash + proceeds - cash_row.target * total)
    if wanted > available:
        ideal = {t: g * available / wanted if g > 0 else g for t, g in ideal.items()}

    quantity: dict[str, Decimal] = {}
    for h in holdings:
        q = round_to_lot(ideal[h.ticker] / h.price, h.lot)
        if q < 0:  # rounding up must never sell more than is held
            q = -min(-q, round_to_lot(h.value / h.price, h.lot, ROUND_DOWN))
        quantity[h.ticker] = q

    def cash_after() -> Decimal:
        return cash - sum((quantity[h.ticker] * h.price for h in holdings), ZERO)

    # Rounding can overspend: take lots off the buy that exceeds its ideal the most.
    while cash_after() < 0:
        h = max(
            (h for h in holdings if quantity[h.ticker] > 0),
            key=lambda h: quantity[h.ticker] * h.price - ideal[h.ticker],
        )
        quantity[h.ticker] -= h.lot

    lines = []
    for h in holdings:
        before = cash if h.is_cash else h.value
        after = cash_after() if h.is_cash else h.value + quantity[h.ticker] * h.price
        lines.append(Line(h, before / total, after / total, quantity[h.ticker], after - before))
    return Plan(total, cash_after(), lines)


def money(amount: Decimal, currency: str) -> str:
    return f"{currency}{amount.quantize(Decimal(1), rounding=ROUND_HALF_UP):,}"


def quantity_text(quantity: Decimal) -> str:
    text = f"{abs(quantity):,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def text_report(plan: Plan, currency: str) -> str:
    out = [
        f"総資産 {money(plan.total, currency)}   "
        f"最大のズレ {plan.max_drift_before * 100:.1f}% → {plan.max_drift_after * 100:.1f}%",
        "",
    ]
    for l in plan.lines:
        out.append(
            f"  {l.holding.ticker:<8}{l.weight_before * 100:6.1f}% → {l.weight_after * 100:5.1f}%"
            f"   (目標 {l.holding.target * 100:.1f}%)"
        )
    out.append("")
    for l in sorted(plan.trades, key=lambda l: l.quantity > 0):
        side = "買い" if l.quantity > 0 else "売り"
        out.append(
            f"  {side}  {l.holding.ticker:<8}{quantity_text(l.quantity):>10} × "
            f"{currency}{l.holding.price:,f} = {money(abs(l.amount), currency)}"
        )
    if not plan.trades:
        out.append("  売買は不要です")
    out += [
        "",
        f"  売却計 {money(plan.sold, currency)}   購入計 {money(plan.bought, currency)}"
        f"   売買後の現金 {money(plan.cash_after, currency)}",
    ]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="目標比率に戻すための売買を計算します")
    p.add_argument("csv", help="保有銘柄のCSV")
    p.add_argument("--pdf", help="PDFレポートの出力先")
    p.add_argument("--deposit", default="0", help="追加で入金する額")
    p.add_argument("--band", default="0", help="ズレがこの%%ポイント未満の銘柄は売買しない")
    p.add_argument("--no-sell", action="store_true", help="売却せず、買いだけで近づける")
    p.add_argument("--currency", default="$", help="通貨記号 (既定: $)")
    args = p.parse_args(argv)
    try:
        plan = make_plan(
            load_csv(args.csv),
            deposit=parse_number(args.deposit, "--deposit"),
            band=parse_number(args.band, "--band") / 100,
            allow_sell=not args.no_sell,
        )
        print(text_report(plan, args.currency))
        if args.pdf:
            from report import write_pdf

            write_pdf(plan, args.pdf, args.currency)
            print(f"\nPDF: {args.pdf}")
    except (InputError, OSError, UnicodeDecodeError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
