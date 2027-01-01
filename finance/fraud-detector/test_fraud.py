import io
import zipfile
from datetime import date
from pathlib import Path

import pytest

import edinet
from detector import AMOUNTS, Company, InputError, Year, benford, evaluate, load_csv, main, rank

DEMO = Path(__file__).parent / "examples" / "demo.csv"
HEALTHY = dict(revenue=1000, cost_of_sales=700, receivables=150, inventories=80,
               net_income=50, operating_cf=70, total_assets=900)


def company(*changes, start=2021):
    return Company("1", "A", [Year(start + i, {k: v for k, v in {**HEALTHY, **c}.items() if v is not None})
                              for i, c in enumerate(changes)])


def test_healthy_company_scores_zero():
    assert evaluate(company({}, {}, {})).score == 0


def test_growth_with_collections_in_step_is_not_flagged():
    big = {k: v * 3 for k, v in HEALTHY.items()}
    assert evaluate(company({}, big)).score == 0


def test_each_problem_raises_its_own_check():
    assert evaluate(company({}, {"receivables": 300})).checks["receivables"].score == 100
    assert evaluate(company({}, {"inventories": 160})).checks["inventory"].score == 100
    assert evaluate(company({"operating_cf": -50}, {"operating_cf": -50})).checks["cash"].score == 100
    assert evaluate(company({}, {"net_income": 300, "operating_cf": 0})).checks["accruals"].score == 100


def test_one_isolated_problem_is_still_ranked_high():
    assert evaluate(company({}, {"inventories": 160})).level == "要精査"


def test_loss_makers_are_not_judged_on_cash():
    r = evaluate(company({"net_income": -50}, {"net_income": -50}))
    assert r.checks["cash"].score is None and r.score is not None


def test_missing_figures_are_not_treated_as_zero():
    r = evaluate(company(*[{k: None for k in AMOUNTS if k != "revenue"}] * 2))
    assert r.score is None and r.level == "判定不可"


def test_tiny_receivables_are_ignored():
    assert evaluate(company({"receivables": 5}, {"receivables": 30})).checks["receivables"].score == 0


def test_immaterial_balance_is_ignored():
    assert evaluate(company({"inventories": 0}, {"inventories": 20, "cost_of_sales": 100})).checks["inventory"].score == 0


def test_known_miss_alt():
    """A real fraud these checks do not catch. Documented in the README, not tuned away."""
    r = evaluate(load_csv(DEMO.with_name("known_case_alt.csv"))[0])
    assert r.level == "低"


def test_benford_needs_enough_numbers():
    c = company({})
    c.years[0].digits = [5] * 9
    assert "数値不足" in benford(c)
    c.years[0].digits = [0] * 8 + [300]
    assert "偏りあり" in benford(c)
    c.years[0].digits = [301, 176, 125, 97, 79, 67, 58, 51, 46]
    assert "偏りなし" in benford(c)


def test_demo_ranks_the_planted_problems_first():
    results = rank(load_csv(DEMO))
    assert {r.company.code for r in results[:3]} == {"X003", "X008", "X013"}
    assert all(r.level == "低" for r in results[3:])


@pytest.mark.parametrize("row, message", [
    ("1,A,2024,x,1,1,1,1,1,1", "数値ではありません"),
    ("1,A,2024,1,1,1,1,1,1,1\n1,A,2024,1,1,1,1,1,1,1", "重複"),
    (",A,2024,1,1,1,1,1,1,1", "code"),
    ("", "データがありません"),
])
def test_bad_input_is_reported(tmp_path, capsys, row, message):
    f = tmp_path / "f.csv"
    f.write_text("code,name,year," + ",".join(AMOUNTS) + "\n" + row)
    assert main([str(f)]) == 1
    assert message in capsys.readouterr().err


def test_writes_pdf(tmp_path):
    out = tmp_path / "r.pdf"
    assert main([str(DEMO), "--pdf", str(out)]) == 0
    assert out.read_bytes().startswith(b"%PDF")


# --- EDINET import. The file below is hand-made in the documented layout. ---

def report_rows(facts, end="2024-03-31", start="2023-04-01"):
    rows = [("jpdei_cor:CurrentFiscalYearEndDateDEI", "FilingDateInstant", "", end),
            ("jpdei_cor:CurrentFiscalYearStartDateDEI", "FilingDateInstant", "", start),
            ("jpdei_cor:SecurityCodeDEI", "FilingDateInstant", "", "99990"),
            ("jpdei_cor:FilerNameInJapaneseDEI", "FilingDateInstant", "", "見本株式会社")]
    rows += [(e, c, "JPY", v) for e, c, v in facts]
    return [dict(zip(("要素ID", "コンテキストID", "ユニットID", "値"), r)) for r in rows]


GROUP = [
    ("jppfs_cor:NetSales", "CurrentYearDuration", "1000"),
    ("jppfs_cor:NetSales", "Prior1YearDuration", "900"),
    ("jppfs_cor:NetSales", "CurrentYearDuration_NonConsolidatedMember", "400"),
    ("jppfs_cor:CostOfSales", "CurrentYearDuration_NonConsolidatedMember", "300"),
    ("jppfs_cor:Assets", "CurrentYearInstant", "800"),
    ("jppfs_cor:Assets", "CurrentYearInstant_NonConsolidatedMember", "500"),
    ("jppfs_cor:NotesAndAccountsReceivableTradeAndContractAssets", "CurrentYearInstant", "150"),
    ("jppfs_cor:ContractAssets", "CurrentYearInstant", "20"),
    ("jppfs_cor:ElectronicallyRecordedMonetaryClaimsOperatingCA", "CurrentYearInstant", "30"),
    ("jppfs_cor:MerchandiseAndFinishedGoods", "CurrentYearInstant", "40"),
    ("jppfs_cor:WorkInProcess", "CurrentYearInstant", "10"),
    ("jppfs_cor:ProfitLoss", "CurrentYearDuration", "－"),
]


def test_parse_uses_group_figures_only():
    out = edinet.parse_report(report_rows(GROUP))
    row = out[2024]
    assert (row["code"], row["name"], row["revenue"], row["total_assets"]) == ("9999", "見本株式会社", "1000", "800")
    assert row["receivables"] == "180"  # contract assets are already in the total
    assert row["inventories"] == "50"
    assert row["cost_of_sales"] == ""  # only the parent reports it: leave blank, do not mix
    assert row["net_income"] == ""
    assert out[2023]["revenue"] == "900"


def test_parse_falls_back_to_a_company_without_subsidiaries():
    out = edinet.parse_report(report_rows([f for f in GROUP if "NonConsolidated" in f[1]]))
    assert out[2024]["revenue"] == "400"


def test_irregular_fiscal_year_is_rejected():
    with pytest.raises(edinet.EdinetError, match="12か月"):
        edinet.parse_report(report_rows(GROUP, start="2023-10-01"))


def test_first_reported_figures_win():
    row = lambda y, v: {"code": "1", "year": y, "revenue": v}
    merged = edinet.merge([{2024: row(2024, "new"), 2023: row(2023, "restated")}, {2023: row(2023, "original")}])
    assert [r["revenue"] for r in merged] == ["original", "new"]


def test_collect_end_to_end_without_network(tmp_path, monkeypatch):
    head = ["要素ID", "項目名", "コンテキストID", "相対年度", "連結・個別", "期間・時点", "ユニットID", "単位", "値"]
    lines = [head] + [[r["要素ID"], "", r["コンテキストID"], "", "", "", r["ユニットID"], "", r["値"]] for r in report_rows(GROUP)]
    text = "\r\n".join("\t".join(f'"{v}"' for v in line) for line in lines)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("XBRL_TO_CSV/jpaud-aai-cc-001.csv", "ignored")
        z.writestr("XBRL_TO_CSV/jpcrp030000-asr-001.csv", text.encode("utf-16"))
    doc = {"docID": "S1", "docTypeCode": "120", "secCode": "99990", "csvFlag": "1", "withdrawalStatus": "0"}
    others = [{**doc, "docTypeCode": "130"}, {**doc, "secCode": None}, {**doc, "secCode": "11110"}]
    calls = []

    def fake(path, params, key):
        calls.append(path)
        return edinet.json.dumps({"results": [doc, *others]}).encode() if path == "documents.json" else buffer.getvalue()

    monkeypatch.setattr(edinet, "fetch", fake)
    monkeypatch.setattr(edinet.time, "sleep", lambda s: None)
    day = date(2024, 6, 25)
    for _ in range(2):  # the second run comes from the cache
        rows = edinet.collect({"9999"}, day, day, set(), "k", tmp_path / "cache")
        assert [r["year"] for r in rows] == [2023, 2024]
    assert calls == ["documents.json", "documents/S1"]


def test_api_error_is_shown_and_not_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(edinet, "fetch", lambda *a: b'{"statusCode": 401, "message": "Access denied"}')
    with pytest.raises(edinet.EdinetError, match="Access denied"):
        edinet.list_documents(date(2024, 6, 25), "k", tmp_path)
    assert not list(tmp_path.iterdir())
