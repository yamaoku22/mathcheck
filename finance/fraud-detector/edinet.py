"""Build the detector's input CSV from annual reports on EDINET (API v2).

    export EDINET_API_KEY=...
    python edinet.py --codes 7203,6758 --from 2021-01-01 --to 2026-07-31 --out financials.csv

Figures are taken as first reported: amended reports (訂正報告書) are ignored,
because the question is what could have been seen at the time.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, timedelta
from pathlib import Path

from detector import AMOUNTS, COLUMNS

API = "https://api.edinet-fsa.go.jp/api/v2"
ANNUAL_REPORT = "120"

# Element local names, first match wins. Japanese GAAP, then IFRS, then the
# five-year summary table as a last resort.
ELEMENTS = {
    "revenue": [
        "NetSales", "Revenue", "RevenueFromContractsWithCustomers", "OperatingRevenue1", "OperatingRevenue2",
        "NetSalesIFRS", "RevenueIFRS",
        "NetSalesSummaryOfBusinessResults", "RevenueIFRSSummaryOfBusinessResults",
    ],
    "cost_of_sales": ["CostOfSales", "CostOfSalesIFRS"],
    "net_income": [
        "ProfitLoss", "NetIncomeLoss", "ProfitLossIFRS",
        "ProfitLossAttributableToOwnersOfParent", "ProfitLossAttributableToOwnersOfParentIFRS",
        "NetIncomeLossSummaryOfBusinessResults",
    ],
    "operating_cf": [
        "NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesIFRS",
        "NetCashProvidedByUsedInOperatingActivitiesSummaryOfBusinessResults",
    ],
    "total_assets": ["Assets", "AssetsIFRS", "TotalAssetsSummaryOfBusinessResults"],
}
RECEIVABLE_TOTALS = [
    "NotesAndAccountsReceivableTradeAndContractAssets", "NotesAndAccountsReceivableTradeAndContractAssetsNet",
    "AccountsReceivableTradeAndContractAssets", "AccountsReceivableTradeAndContractAssetsNet",
    "NotesAndAccountsReceivableTrade", "NotesAndAccountsReceivableTradeNet",
    "TradeAndOtherReceivablesCAIFRS", "TradeReceivablesCAIFRS", "AccountsReceivableTradeNet",
]
RECEIVABLE_PARTS = ["NotesReceivableTrade", "AccountsReceivableTrade"]
# Listed on their own line next to either of the above.
RECEIVABLE_EXTRAS = ["ElectronicallyRecordedMonetaryClaimsOperatingCA", "ContractAssets"]
INVENTORY_TOTALS = ["Inventories", "InventoriesCAIFRS"]
INVENTORY_PARTS = [
    "MerchandiseAndFinishedGoods", "Merchandise", "FinishedGoods", "WorkInProcess",
    "RawMaterialsAndSupplies", "RawMaterials", "Supplies",
]
STATEMENT_PREFIXES = ("jppfs_cor", "jpigp_cor")


class EdinetError(RuntimeError):
    pass


def fetch(path: str, params: dict[str, str], key: str) -> bytes:
    query = urllib.parse.urlencode({**params, "Subscription-Key": key})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(f"{API}/{path}?{query}", timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            # Never put the URL in a message: it contains the key.
            if e.code not in (429, 500, 502, 503) or attempt == 3:
                raise EdinetError(f"EDINETがHTTP {e.code}を返しました ({path})") from None
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 3:
                raise EdinetError(f"EDINETに接続できません: {getattr(e, 'reason', e)}") from None
        time.sleep(2**attempt)
    raise AssertionError("unreachable")


def list_documents(day: date, key: str, cache: Path) -> list[dict]:
    file = cache / f"list-{day}.json"
    if file.exists():
        return json.loads(file.read_text("utf-8"))
    body = json.loads(fetch("documents.json", {"date": str(day), "type": "2"}, key))
    # Errors such as a bad key can arrive as JSON with HTTP status 200.
    if "results" not in body:
        message = body.get("message") or body.get("metadata", {}).get("message") or "不明なエラー"
        raise EdinetError(f"EDINETのエラー: {message}")
    if day < date.today():  # today's list is still growing
        file.write_text(json.dumps(body["results"], ensure_ascii=False), "utf-8")
    time.sleep(0.3)
    return body["results"]


def download_csv_zip(doc_id: str, key: str, cache: Path) -> bytes:
    file = cache / f"{doc_id}.zip"
    if file.exists():
        return file.read_bytes()
    data = fetch(f"documents/{doc_id}", {"type": "5"}, key)
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise EdinetError(f"{doc_id}: CSVを取得できませんでした")
    file.write_bytes(data)
    time.sleep(0.3)
    return data


def wanted(doc: dict, codes: set[str]) -> bool:
    # EDINET appends a check digit to the four-character securities code.
    return (
        doc.get("docTypeCode") == ANNUAL_REPORT
        and (doc.get("secCode") or "")[:4] in codes
        and doc.get("csvFlag") == "1"
        and doc.get("withdrawalStatus") == "0"
    )


def read_rows(data: bytes) -> list[dict[str, str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if Path(n).name.startswith("jpcrp") and n.endswith(".csv")]
        if not names:
            raise EdinetError("有価証券報告書のCSVが見つかりません")
        rows = []
        for name in names:
            text = z.read(name).decode("utf-16")
            rows += csv.DictReader(io.StringIO(text), delimiter="\t")
    return rows


def parse_report(rows: list[dict[str, str]]) -> dict[int, dict]:
    """Return {fiscal year: output row} for the current and the prior year."""
    dei: dict[str, str] = {}
    facts: dict[str, dict[str, float]] = {}  # context -> element -> value
    statement: dict[str, list[float]] = {}  # context -> figures in the statements
    for row in rows:
        prefix, _, element = row["要素ID"].partition(":")
        context, value = row["コンテキストID"], row["値"]
        if prefix == "jpdei_cor":
            dei[element] = value
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue  # text, or "－" for nothing reported
        facts.setdefault(context, {}).setdefault(element, number)
        if prefix in STATEMENT_PREFIXES and row["ユニットID"] == "JPY":
            statement.setdefault(context, []).append(number)

    end = date.fromisoformat(dei["CurrentFiscalYearEndDateDEI"])
    start = date.fromisoformat(dei["CurrentFiscalYearStartDateDEI"])
    if not 350 <= (end - start).days <= 380:
        raise EdinetError(f"決算期が12か月ではありません ({start}〜{end})")

    # Use group figures when there are any, and never mix them with the parent's.
    group = facts.get("CurrentYearInstant", {})
    suffix = "" if any(e in group for e in ELEMENTS["total_assets"]) else "_NonConsolidatedMember"

    out = {}
    for offset, period in enumerate(["CurrentYear", "Prior1Year"]):
        contexts = [f"{period}Duration{suffix}", f"{period}Instant{suffix}"]
        f: dict[str, float] = {}
        for c in contexts:
            f.update(facts.get(c, {}))
        first = lambda names: next((f[n] for n in names if n in f), None)

        def total_or_parts(totals, parts, extras=()):
            base = first(totals)
            found = [f[n] for n in parts if n in f] if base is None else [base]
            found += [f[n] for n in extras if n in f]
            return sum(found) if found else None

        values = {k: first(names) for k, names in ELEMENTS.items()}
        total_name = next((n for n in RECEIVABLE_TOTALS if n in f), "")
        extras = [n for n in RECEIVABLE_EXTRAS if n not in total_name]  # already inside the total
        values["receivables"] = total_or_parts(RECEIVABLE_TOTALS, RECEIVABLE_PARTS, extras)
        values["inventories"] = total_or_parts(INVENTORY_TOTALS, INVENTORY_PARTS)
        if all(v is None for v in values.values()):
            continue
        digits = [0] * 9
        for c in contexts:
            for number in statement.get(c, []):
                if number:
                    digits[int(f"{abs(number):e}"[0]) - 1] += 1
        out[end.year - offset] = {
            "code": dei.get("SecurityCodeDEI", "")[:4],
            "name": dei.get("FilerNameInJapaneseDEI", ""),
            "year": end.year - offset,
            **{k: "" if values[k] is None else f"{values[k]:.0f}" for k in AMOUNTS},
            **{f"d{i}": n for i, n in enumerate(digits, start=1)},
        }
    return out


def merge(reports: list[dict[int, dict]]) -> list[dict]:
    """A year's own report beats the prior-year column of the next one."""
    best: dict[tuple[str, int], tuple[int, dict]] = {}
    for report in reports:
        latest = max(report, default=0)
        for year, row in report.items():
            k = (row["code"], year)
            if k not in best or latest - year < best[k][0]:
                best[k] = (latest - year, row)
    return [best[k][1] for k in sorted(best)]


def collect(codes: set[str], start: date, end: date, months: set[int], key: str, cache: Path) -> list[dict]:
    cache.mkdir(parents=True, exist_ok=True)
    days = [start + timedelta(n) for n in range((end - start).days + 1)]
    days = [d for d in days if d.weekday() < 5 and (not months or d.month in months)]
    reports = []
    for n, day in enumerate(days, start=1):
        if n % 50 == 0:
            print(f"  {day} まで確認 ({n}/{len(days)}日)", file=sys.stderr)
        for doc in list_documents(day, key, cache):
            if not wanted(doc, codes):
                continue
            label = f"{doc.get('filerName')} {doc.get('periodEnd')}"
            try:
                reports.append(parse_report(read_rows(download_csv_zip(doc["docID"], key, cache))))
                print(f"  取得: {label}", file=sys.stderr)
            except (EdinetError, KeyError, ValueError) as e:
                print(f"  除外: {label}: {e}", file=sys.stderr)
    return merge(reports)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="EDINETの有価証券報告書から財務データCSVを作ります")
    p.add_argument("--codes", required=True, help="証券コード(カンマ区切り)")
    p.add_argument("--from", dest="start", required=True, type=date.fromisoformat, help="提出日の開始 YYYY-MM-DD")
    p.add_argument("--to", dest="end", required=True, type=date.fromisoformat, help="提出日の終了 YYYY-MM-DD")
    p.add_argument("--months", default="", help="調べる提出月 (例: 6。3月決算なら大幅に速い)")
    p.add_argument("--out", default="financials.csv")
    p.add_argument("--cache", default=".edinet-cache")
    args = p.parse_args(argv)
    key = os.environ.get("EDINET_API_KEY", "")
    if not key:
        print("エラー: 環境変数 EDINET_API_KEY を設定してください", file=sys.stderr)
        return 1
    codes = {c.strip().upper() for c in args.codes.split(",") if c.strip()}
    try:
        months = {int(m) for m in args.months.split(",") if m.strip()}
        rows = collect(codes, args.start, args.end, months, key, Path(args.cache))
    except (EdinetError, ValueError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1
    missing = codes - {r["code"] for r in rows}
    if missing:
        print(f"見つからなかった証券コード: {', '.join(sorted(missing))}", file=sys.stderr)
    if not rows:
        return 1
    with open(args.out, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(rows)
    print(f"{args.out}: {len({r['code'] for r in rows})}社 {len(rows)}年分")
    return 0


if __name__ == "__main__":
    sys.exit(main())
