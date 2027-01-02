"""Weekly update: collect what is new from J-Quants, then rebuild px/ and fs.js.

python3 update.py   exit 0 = complete and checked. Resumable: after a stop, run it again.

Days already in cache/ are skipped, so a week takes a few minutes. Without cache/ everything is
collected again (about 3 hours). cache/ is git-ignored: the repository is public, the data is not.
"""
import json, sys, time
from datetime import date, timedelta
import fetch_prices as fp
import fetch_financials as ff

CACHE = fp.HERE / "cache"
PRICES = fp.API

def rescale(days, newest):
    """A split changes every earlier adjusted close. Compare the newest cached day with the API and scale the cache."""
    files = sorted(days.glob("????-??-??.json"))
    if not files:
        return {}
    old = json.loads(files[-1].read_text())
    ratio = {c: newest[c] / y for c, y in old.items() if y and newest.get(c) and abs(newest[c] / y - 1) > 0.005}
    if ratio:
        done = []
        for f in files:
            d = json.loads(f.read_text())
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({c: round(y * ratio[c], 2) if c in ratio else y for c, y in d.items()}))
            done.append((tmp, f))
        for tmp, f in done:
            tmp.rename(f)
    return ratio

def main():
    days, fins = CACHE / "days", CACHE / "fins"
    days.mkdir(parents=True, exist_ok=True)
    files = sorted(days.glob("????-??-??.json"))
    if files:
        rows = fp.get(date=files[-1].stem); time.sleep(12.5)
        r = rescale(days, {x["Code"][:4]: x["AdjC"] for x in rows if x["AdjC"] and x["Code"][4:] == "0"})
        print("rescaled", r, flush=True)
    fp.fetch(days); time.sleep(12.5)
    ff.fetch(fins, True)
    fp.API = PRICES
    files = sorted(days.glob("????-??-??.json"))
    newest = date.fromisoformat(files[-1].stem)
    for f in files:
        if date.fromisoformat(f.stem) < newest - timedelta(days=366):
            f.unlink()
    fp.build(days); ff.build(fins)
    n = len(list(days.glob("????-??-??.json")))
    prices = json.loads(files[-1].read_text())
    results = json.loads((fp.HERE / "fs.js").read_text().split("self.FS=")[1].strip().rstrip(";"))
    age = (date.today() - newest).days
    print("newest close", newest, "days", n, "prices", len(prices), "results", len(results))
    bad = [w for w, x in (("too few days", n < 230), ("too few prices", len(prices) < 3500), ("too few results", len(results) < 3800), ("newest close is old", age > 100)) if x]
    sys.exit("NOT OK: " + ", ".join(bad) if bad else 0)

if __name__ == "__main__":
    main()
