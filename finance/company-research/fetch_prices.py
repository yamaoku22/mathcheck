"""Collect a year of daily closes for every listed company from the J-Quants API and write px/*.js.

python3 fetch_prices.py fetch CACHE_DIR   one request per trading day, resumable, 5 a minute (free plan limit)
python3 fetch_prices.py build CACHE_DIR   px/NN.js, split by the first two characters of the code

The key is added by the network proxy; set JQUANTS_API_KEY to run it elsewhere. J-Quants data is for
personal use only: px/ is git-ignored, and the page must stay private while it holds these files.
"""
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import date, timedelta
from pathlib import Path

API = "https://api.jquants.com/v2/equities/bars/daily"
HERE = Path(__file__).parent

def get(**q):
    req = urllib.request.Request(f"{API}?{urllib.parse.urlencode(q)}")
    if os.environ.get("JQUANTS_API_KEY"):
        req.add_header("x-api-key", os.environ["JQUANTS_API_KEY"])
    rows = []
    while True:
        with urllib.request.urlopen(req, timeout=60) as r:
            d = json.load(r)
        rows += d["data"]
        if not d.get("pagination_key"):
            return rows
        time.sleep(12.5)
        req.full_url = f"{API}?{urllib.parse.urlencode({**q, 'pagination_key': d['pagination_key']})}"

def last_day():
    """Newest day the plan covers, read from the message the API gives for a day outside it."""
    try:
        get(code="8058", date=date.today().isoformat())
    except urllib.error.HTTPError as e:
        m = re.search(r"~ (\d{4}-\d\d-\d\d)", e.read().decode())
        if e.code == 400 and m:
            return date.fromisoformat(m[1])
        raise
    return date.today()

def fetch(cache):
    cache.mkdir(parents=True, exist_ok=True)
    end = last_day(); time.sleep(12.5)
    days = [r["Date"] for r in get(code="8058", **{"from": (end - timedelta(days=365)).isoformat(), "to": end.isoformat()})]
    order = days[::-5] + [d for d in reversed(days) if d not in days[::-5]]  # one day a week first, so a partial run is already usable
    for n, d in enumerate(order, 1):
        f = cache / f"{d}.json"
        if f.exists():
            continue
        time.sleep(12.5)
        try:
            rows = get(date=d)
        except (urllib.error.URLError, TimeoutError) as e:
            wait = 330 if getattr(e, "code", 0) == 429 else 30
            print(d, e, f"waiting {wait}s", flush=True); time.sleep(wait)
            rows = get(date=d)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps({r["Code"][:4]: r["AdjC"] for r in rows if r["AdjC"] and r["Code"][4:] == "0"}))
        tmp.rename(f)
        if n % 10 == 0:
            print(n, "/", len(order), flush=True)
    print("done", len(order), flush=True)

def build(cache):
    text = json.loads((HERE / "companies.js").read_text().split("self.COMPANIES=")[1].strip().rstrip(";"))
    codes = sorted({c for line in text.split("\n") if (c := line.split("\t")[4])})
    files = sorted(cache.glob("????-??-??.json"))
    days, data = [f.stem for f in files], [json.loads(f.read_text()) for f in files]
    out = HERE / "px"; out.mkdir(exist_ok=True)
    shards = {}
    for c in codes:
        ys = [d.get(c) for d in data]
        if any(ys):
            shards.setdefault(c[:2], {})[c] = [int(y) if y and y == int(y) else y for y in ys]
    for k, v in shards.items():
        (out / f"{k}.js").write_text(f"(self.PX??={{}})[{json.dumps(k)}]={json.dumps({'d': days, 'c': v}, separators=(',', ':'))};\n")
    print(len(days), "days", sum(map(len, shards.values())), "companies", len(shards), "files", sum(f.stat().st_size for f in out.glob("*.js")), "bytes")

if __name__ == "__main__":
    {"fetch": fetch, "build": build}[sys.argv[1]](Path(sys.argv[2]))
