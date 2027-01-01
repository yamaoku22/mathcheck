"""Collect full-year results (kessan tanshin) of every listed company from the J-Quants API and write fs.js.

python3 fetch_financials.py fetch CACHE_DIR [all]   by disclosure day, resumable; without "all" only the newest year and the May peak before it
python3 fetch_financials.py build CACHE_DIR         fs.js: {code: [[year, sales, operating, ordinary, net, assets, equity, equity ratio %, operating cash flow, cash, period end], ...]}

Amounts in fs.js are in 100 million yen. Like px/, fs.js is for personal use only and git-ignored.
"""
import json, sys, time, urllib.error
from datetime import date, timedelta
from pathlib import Path
import fetch_prices as fp

KEYS = ("Sales", "OP", "OdP", "NP", "TA", "ShEq", "EqAR", "CFO", "CashEq")

def fetch(cache, everything):
    fp.API = "https://api.jquants.com/v2/equities/bars/daily"
    cache.mkdir(parents=True, exist_ok=True)
    end = fp.last_day(); time.sleep(12.5)
    fp.API = "https://api.jquants.com/v2/fins/summary"
    days = [end - timedelta(days=n) for n in range(728)]
    days = [d for d in days if d.weekday() < 5]
    peak = lambda d: (4, 24) <= (d.month, d.day) <= (5, 20)
    new = [d for d in days if (end - d).days <= 366]
    order = [d for d in new if peak(d)] + [d for d in days if d not in new and peak(d)] + [d for d in new if not peak(d) and d.month in (2, 8, 11)] + new + (days if everything else [])
    order = list(dict.fromkeys(order))
    for n, d in enumerate(order, 1):
        f = cache / f"{d}.json"
        if f.exists():
            continue
        time.sleep(12.5)
        try:
            rows = fp.get(date=d.isoformat())
        except (urllib.error.URLError, TimeoutError) as e:
            wait = 330 if getattr(e, "code", 0) == 429 else 30
            print(d, e, f"waiting {wait}s", flush=True); time.sleep(wait)
            rows = fp.get(date=d.isoformat())
        keep = [{k: r.get(k, "") for k in ("Code", "DiscNo", "DocType", "CurPerEn", *KEYS)} for r in rows if r["DocType"].startswith("FYFinancial") and r["Code"][4:] == "0"]
        tmp = f.with_suffix(".tmp"); tmp.write_text(json.dumps(keep)); tmp.rename(f)
        if n % 10 == 0:
            print(n, "/", len(order), flush=True)
    print("done", len(order), flush=True)

def build(cache):
    got = {}
    for f in sorted(cache.glob("????-??-??.json")):
        for r in json.loads(f.read_text()):
            if r["CurPerEn"] and r["TA"]:
                old = got.setdefault(r["Code"][:4], {}).get(r["CurPerEn"], {})  # a later correction may leave fields blank
                got[r["Code"][:4]][r["CurPerEn"]] = {**old, **{k: v for k, v in r.items() if v != ""}}
    def num(v, unit=1e8):
        return None if v in (None, "") else round(float(v) / unit, 2 if abs(float(v)) < 1e10 and unit > 1 else 1)
    out = {}
    for code, per in got.items():
        rows = []
        for end, r in sorted(per.items()):
            rows.append([int(end[:4]), *[num(r.get(k)) for k in ("Sales", "OP", "OdP", "NP", "TA", "ShEq")], num(r.get("EqAR"), 0.01), num(r.get("CFO")), num(r.get("CashEq")), end[:7]])
        out[code] = rows
    (fp.HERE / "fs.js").write_text(f"self.FS={json.dumps(out, separators=(',', ':'))};\n")
    print(len(out), "companies", sum(map(len, out.values())), "years", (fp.HERE / "fs.js").stat().st_size, "bytes")

if __name__ == "__main__":
    c = Path(sys.argv[2])
    fetch(c, "all" in sys.argv[3:]) if sys.argv[1] == "fetch" else build(c)
