"""Rank companies by accounting red flags in several years of financials.

    python detector.py examples/demo.csv --pdf fraud_risk_ranking.pdf

A high score means "read the filings", never "this company committed fraud".
All checks are fixed formulas: no AI guesses and no network access.
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from dataclasses import dataclass, field

AMOUNTS = [
    "revenue", "cost_of_sales", "receivables", "inventories",
    "net_income", "operating_cf", "total_assets",
]
DIGITS = [f"d{i}" for i in range(1, 10)]
COLUMNS = ["code", "name", "year", *AMOUNTS, *DIGITS]

# Share of the total each check carries.
WEIGHTS = {"receivables": 0.3, "cash": 0.3, "accruals": 0.2, "inventory": 0.2}
LABELS = {
    "receivables": "売上債権", "cash": "利益と現金",
    "accruals": "会計発生高", "inventory": "棚卸資産",
}
MIN_COVERAGE = 0.5  # below this share of usable checks a company is not ranked
HIGH, MEDIUM = 60, 30
MIN_BENFORD_NUMBERS = 100
MATERIAL = 0.03  # a balance below this share of total assets cannot hide much


class InputError(ValueError):
    """The financials file cannot be used as given."""


@dataclass
class Year:
    year: int
    values: dict[str, float]  # a missing figure is absent, never zero
    digits: list[int] | None = None

    def get(self, key: str) -> float | None:
        return self.values.get(key)


@dataclass
class Company:
    code: str
    name: str
    years: list[Year] = field(default_factory=list)


@dataclass(frozen=True)
class Check:
    score: float | None  # 0..100, None = cannot be judged
    evidence: str


@dataclass(frozen=True)
class Result:
    company: Company
    score: float | None
    checks: dict[str, Check]
    benford: str  # shown for reference, not scored

    @property
    def level(self) -> str:
        if self.score is None:
            return "判定不可"
        return "要精査" if self.score >= HIGH else "注意" if self.score >= MEDIUM else "低"


def load_csv(path: str) -> list[Company]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = {"code", "name", "year", *AMOUNTS} - set(reader.fieldnames or [])
        if missing:
            raise InputError(f"列がありません: {', '.join(sorted(missing))}")
        rows = list(reader)
    companies: dict[str, Company] = {}
    for n, row in enumerate(rows, start=2):
        code = (row["code"] or "").strip()
        if not code:
            raise InputError(f"{n}行目: code がありません")

        def number(column: str) -> float | None:
            text = (row.get(column) or "").strip().replace(",", "")
            if not text:
                return None
            try:
                value = float(text)
            except ValueError:
                value = math.nan
            if not math.isfinite(value):
                raise InputError(f"{n}行目 ({code}) {column}: 数値ではありません: {text!r}")
            return value

        year = number("year")
        if year is None or year != int(year):
            raise InputError(f"{n}行目 ({code}): year は西暦の整数にしてください")
        company = companies.setdefault(code, Company(code, (row["name"] or "").strip()))
        if any(y.year == year for y in company.years):
            raise InputError(f"{n}行目 ({code}): {int(year)}年が重複しています")
        digits = [number(d) for d in DIGITS]
        company.years.append(Year(
            int(year),
            {k: v for k in AMOUNTS if (v := number(k)) is not None},
            None if None in digits else [int(d) for d in digits],
        ))
    if not companies:
        raise InputError("データがありません")
    for c in companies.values():
        c.years.sort(key=lambda y: y.year)
    return list(companies.values())


def ramp(x: float, low: float, high: float) -> float:
    """0 at `low`, 100 at `high`, straight line between. Works downwards too."""
    return 100 * min(1.0, max(0.0, (x - low) / (high - low)))


def days_check(c: Company, stock: str, flow: str, what: str) -> Check:
    """Does a balance (receivables, stock) grow faster than the sales behind it?"""
    days = [
        (y.year, y.get(stock) / y.get(flow) * 365)
        for y in c.years
        if y.get(stock) is not None and (y.get(flow) or 0) > 0
    ]
    if len(days) < 2:
        return Check(None, f"{what}の日数を2年分計算できません")
    shares = [
        y.get(stock) / y.get("total_assets")
        for y in c.years
        if y.get(stock) is not None and (y.get("total_assets") or 0) > 0
    ]
    if shares and max(shares) < MATERIAL:
        return Check(0, f"{what}: 残高が最大でも総資産の{max(shares) * 100:.1f}%と小さい")
    # Under 15 days the ratio jumps around on amounts that do not matter.
    floor = 15
    candidates = []
    for (y0, a), (y1, b) in zip(days, days[1:]):
        if y1 - y0 == 1:
            candidates.append((ramp(max(b, floor) / max(a, floor), 1.15, 1.6), y0, a, y1, b))
    (y0, a), (y1, b) = days[0], days[-1]
    candidates.append((ramp(max(b, floor) / max(a, floor), 1.3, 2.5), y0, a, y1, b))
    score, y0, a, y1, b = max(candidates, key=lambda t: t[0])
    if score == 0:
        y0, a, y1, b = *days[0], *days[-1]
    return Check(score, f"{what} {a:.0f}日 → {b:.0f}日 ({y0}→{y1})")


def cash_check(c: Company) -> Check:
    """Over the whole period, how much of the reported profit arrived as cash?"""
    years = [y for y in c.years if y.get("net_income") is not None and y.get("operating_cf") is not None]
    if len(years) < 2:
        return Check(None, "利益と営業CFが2年分ありません")
    profit = sum(y.get("net_income") for y in years)
    cash = sum(y.get("operating_cf") for y in years)
    if profit <= 0:
        return Check(None, "累計が赤字のため比較できません")
    ratio = cash / profit
    return Check(ramp(ratio, 0.8, 0.0), f"{len(years)}年累計で営業CFは純利益の{ratio:.2f}倍")


def accruals_check(c: Company) -> Check:
    """Profit not backed by cash, relative to assets, in the worst year."""
    worst = None
    previous = None
    for y in c.years:
        ni, cf, assets = y.get("net_income"), y.get("operating_cf"), y.get("total_assets")
        if None not in (ni, cf, assets) and assets > 0:
            base = assets
            if previous and previous.year == y.year - 1 and (previous.get("total_assets") or 0) > 0:
                base = (assets + previous.get("total_assets")) / 2
            value = (ni - cf) / base
            if worst is None or value > worst[0]:
                worst = (value, y.year)
        previous = y
    if worst is None:
        return Check(None, "利益・営業CF・総資産が揃いません")
    value, year = worst
    return Check(ramp(value, 0.05, 0.20), f"現金の裏付けがない利益は最大で総資産の{value * 100:.1f}% ({year})")


def benford(c: Company) -> str:
    """Chi-square test of leading digits. Reference only.

    One company's filings hold a few hundred related numbers, far too few and
    too dependent for this to count as evidence on its own.
    """
    counts = [sum(col) for col in zip(*(y.digits for y in c.years if y.digits))]
    n = sum(counts)
    if n < MIN_BENFORD_NUMBERS:
        return f"数値不足 ({n}個)"
    expected = [n * math.log10(1 + 1 / d) for d in range(1, 10)]
    half = sum((o - e) ** 2 / e for o, e in zip(counts, expected)) / 2
    p = math.exp(-half) * sum(half**k / math.factorial(k) for k in range(4))  # 8 d.o.f.
    return f"{'偏りあり' if p < 0.01 else '偏りなし'} (p={p:.3f}, {n}個)"


def evaluate(c: Company) -> Result:
    checks = {
        "receivables": days_check(c, "receivables", "revenue", "売上債権の回収"),
        "cash": cash_check(c),
        "accruals": accruals_check(c),
        "inventory": days_check(c, "inventories", "cost_of_sales", "在庫の回転"),
    }
    usable = {k: v.score for k, v in checks.items() if v.score is not None}
    coverage = sum(WEIGHTS[k] for k in usable)
    score = None
    if coverage >= MIN_COVERAGE - 1e-9:
        average = sum(WEIGHTS[k] * s for k, s in usable.items()) / coverage
        # Manipulation often shows in one place only, so an average would hide it.
        score = (average + max(usable.values())) / 2
    return Result(c, score, checks, benford(c))


def rank(companies: list[Company]) -> list[Result]:
    return sorted(
        map(evaluate, companies),
        key=lambda r: (r.score is None, -(r.score or 0), r.company.code),
    )


def text_report(results: list[Result]) -> str:
    out = []
    for i, r in enumerate(results, start=1):
        score = "  -" if r.score is None else f"{r.score:3.0f}"
        out.append(f"{i:>3}. {score}点 [{r.level}] {r.company.code} {r.company.name}")
        if r.score is None or r.score >= MEDIUM:
            for k, check in r.checks.items():
                if check.score is None or check.score > 0:
                    s = "  -" if check.score is None else f"{check.score:3.0f}"
                    out.append(f"          {s}  {LABELS[k]}: {check.evidence}")
    out += ["", "点数は「決算書を詳しく読むべき順」です。不正を示すものではありません。"]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="決算の不自然さで企業を順位付けします")
    p.add_argument("csv", help="財務データのCSV")
    p.add_argument("--pdf", help="PDFレポートの出力先")
    p.add_argument("--note", default="", help="PDFの冒頭に載せる注記")
    args = p.parse_args(argv)
    try:
        results = rank(load_csv(args.csv))
        print(text_report(results))
        if args.pdf:
            from report import write_pdf

            write_pdf(results, args.pdf, args.note)
            print(f"\nPDF: {args.pdf}")
    except (InputError, OSError, UnicodeDecodeError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
