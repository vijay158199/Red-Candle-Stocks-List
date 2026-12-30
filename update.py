"""Daily job: download NSE's official end-of-day file, score old lists, re-tune, write docs/data.json.

  python update.py            normal daily run (safe to run many times)
  python update.py --offline  rebuild the page data without downloading
"""
import io
import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from engine import build_signals

ROOT = Path(__file__).parent
PX, SIG, NEW, LIVE, NAMES = (ROOT / "data" / n for n in
    ("px.csv.gz", "signals_2020_2025.csv.gz", "signals_new.csv", "live.json", "names.csv"))
OUT = ROOT / "docs" / "data.json"
IST = timezone(timedelta(hours=5, minutes=30))
HOSTS = ["https://nsearchives.nseindia.com", "https://archives.nseindia.com"]
HEAD = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
        "Accept": "*/*", "Referer": "https://www.nseindia.com/"}
KEEP_SESSIONS, KEEP_TURNOVER = 26, 2e7     # what is stored between runs

# ---- self-tuning ------------------------------------------------------------------------------
# A rule is (minimum gap up %, highest close position in the day's range, skip Mondays).
RULES = [(g, c, m) for g in (0, .25, .5) for c in (1.01, .85, .7) for m in (0, 1)]
LOOKBACK_MONTHS, MIN_RESULTS = 24, 300
FIRST_TEST_MONTH = "2022-01"


# ---- download ---------------------------------------------------------------------------------
class Refused(Exception):
    """NSE answered, but not with the file. It may be a holiday."""


def get(session, path, tries=3):
    """Returns the text, None when NSE has no such file, or raises when it cannot be had."""
    problem, answered = "", False
    for attempt in range(tries):
        for host in HOSTS:
            try:
                r = session.get(host + path, headers=HEAD, timeout=30)
            except requests.RequestException as e:
                problem = type(e).__name__
                continue
            if r.status_code == 200 and "," in r.text[:200] and "<html" not in r.text[:500].lower():
                return r.text
            if r.status_code == 404:
                return None
            problem, answered = f"HTTP {r.status_code}", True
        if attempt + 1 < tries:
            time.sleep(2 * (attempt + 1))
    raise (Refused if answered else ConnectionError)(problem)


def parse_day(text, day):
    d = pd.read_csv(io.StringIO(text), skipinitialspace=True, low_memory=False)
    d.columns = d.columns.str.strip()
    d = d[d["SERIES"].astype(str).str.strip().isin(["EQ", "BE"])]
    out = pd.DataFrame({"s": d["SYMBOL"].astype(str).str.strip(),
                        "d": pd.to_datetime(d["DATE1"].astype(str).str.strip(), format="%d-%b-%Y")})
    for k, col in dict(o="OPEN_PRICE", h="HIGH_PRICE", l="LOW_PRICE", c="CLOSE_PRICE", v="TTL_TRD_QNTY").items():
        out[k] = pd.to_numeric(d[col], errors="coerce")
    out = out.dropna()
    return out[out.d.dt.date == day].drop_duplicates("s")


def download(px):
    """Adds every missing session. Returns (prices, names, problem)."""
    s = requests.Session()
    names, problem = load_names(), ""
    try:
        t = get(s, "/content/equities/EQUITY_L.csv")
        if t:
            e = pd.read_csv(io.StringIO(t))
            e.columns = e.columns.str.strip()
            names = dict(zip(e["SYMBOL"].str.strip(), e["NAME OF COMPANY"].str.strip()))
            pd.Series(names).to_csv(NAMES, header=False)
    except (Refused, ConnectionError, KeyError, ValueError) as e:
        print("Company list not refreshed:", e)
    parts, day, today = [px], px.d.max().date() + timedelta(days=1), datetime.now(IST).date()
    refused = []
    while day <= today:
        try:
            t = get(s, f"/products/content/sec_bhavdata_full_{day:%d%m%Y}.csv", tries=1 if day.weekday() > 4 else 3)
        except Refused as e:                        # a holiday if a later day works, a block if none does
            t = None
            refused.append(f"{day}: {e}")
            if len(refused) >= 6:
                break
        except ConnectionError as e:
            problem = f"NSE could not be reached for {day}: {e}"
            break                                   # never skip a day: carry on from here next run
        if t:
            one = parse_day(t, day)
            if len(one) > 500:
                parts.append(one)
                refused = []
                print(day, len(one), "stocks")
        day += timedelta(days=1)
        time.sleep(.25)
    if len(refused) >= 3 and not problem:
        problem = "NSE refused the download for " + refused[0]
    return pd.concat(parts, ignore_index=True), names, problem


def load_names():
    if not NAMES.exists():
        return {}
    n = pd.read_csv(NAMES, header=None, keep_default_na=False)
    return dict(zip(n[0], n[1]))


FUND = re.compile(r"BEES|ETF|LIQUID|CASE$|^GOLD(?!IAM)|SILVER|NIFTY|SENSEX|ADD$|^MOM\d|^MON100|^MAFANG|^HNGS|GILT")


def only_companies(px, names):
    if len(names) > 1000:
        return px[px.s.isin(set(names)) | (px.d < "2026-01-01") & ~px.s.str.contains(FUND)]
    return px[~px.s.str.contains(FUND)]


# ---- rules ------------------------------------------------------------------------------------
def passes(q, rule):
    gap, pos, skip_monday = rule
    return (q.gap >= gap) & (q.closePos < pos) & ((q.tradeDate.dt.dayofweek != 0) | (not skip_monday))


def tune(done, month):
    """Best rule for `month`, judged only on the 24 months before it."""
    past = done[(done.m < month) & (done.m >= month - LOOKBACK_MONTHS)]
    best, top = RULES[0], -1
    for r in RULES:
        red = past.red[passes(past, r)]
        if len(red) < MIN_RESULTS:
            continue
        score = red.mean() - np.sqrt(red.mean() * (1 - red.mean()) / len(red))   # marks down small samples
        if score > top:
            best, top = r, score
    return best


def walk_forward(done, month_now):
    months, rules, last = [], [], None
    for m in pd.period_range(FIRST_TEST_MONTH, month_now, freq="M"):
        r = tune(done, m)
        if r != last:
            rules.append({"from": str(m), "gap": r[0], "pos": r[1], "skipMonday": bool(r[2])})
            last = r
        q = done[done.m == m]
        q = q[passes(q, r)]
        if len(q):
            months.append({"m": str(m), "n": int(len(q)), "red": int(q.red.sum()),
                           "move": round(float(-q.dayMove.mean()), 3)})
    return months, rules, last


# ---- page data --------------------------------------------------------------------------------
def next_weekday(d):
    d += timedelta(days=1)
    while d.weekday() > 4:
        d += timedelta(days=1)
    return d


def num(x, n=2):
    return None if pd.isna(x) else round(float(x), n)


def main():
    offline = "--offline" in sys.argv
    px = pd.read_csv(PX, parse_dates=["d"], keep_default_na=False)
    old = [pd.read_csv(f, parse_dates=["signalDate", "tradeDate"], keep_default_na=False, na_values=[""])
           for f in (SIG, NEW) if f.exists()]
    old = pd.concat([x for x in old if len(x)], ignore_index=True)      # an empty file would lose the date type
    base_end = pd.read_csv(SIG, usecols=["signalDate"], parse_dates=["signalDate"]).signalDate.max()
    live = json.loads(LIVE.read_text()) if LIVE.exists() else []
    names, problem = load_names(), ""
    if not offline:
        px, names, problem = download(px)
    px = only_companies(px.drop_duplicates(["s", "d"]), names)

    sig = build_signals(px)
    last = px.d.max()
    done_new = sig[sig.red.notna() & (sig.signalDate > old.signalDate.max())]
    done = pd.concat([old, done_new[old.columns]], ignore_index=True)
    done["red"], done["openedAbove"] = done.red.astype(int), done.openedAbove.astype(int)
    keep = sorted(px.d.unique())[-KEEP_SESSIONS:]

    done["m"] = done.tradeDate.dt.to_period("M")
    trade = next_weekday(last.date())
    months, rules, rule = walk_forward(done, pd.Period(trade, "M"))

    # results for lists that were made before the market opened
    known = {(a.strftime("%Y-%m-%d"), b): i for i, (a, b) in enumerate(zip(done.signalDate, done.symbol))}
    sessions = [pd.Timestamp(x).strftime("%Y-%m-%d") for x in sorted(px.d.unique())]
    for day in live:
        if day["done"] or day["signalDate"] >= sessions[-1]:
            continue
        actual = next((x for x in sessions if x > day["signalDate"]), None)
        if actual is None:
            continue
        day["tradeDate"], day["done"] = actual, True
        monday = date.fromisoformat(actual).weekday() == 0
        for p in day["picks"]:
            i = known.get((day["signalDate"], p["symbol"]))
            if i is None:
                continue                            # did not trade, or a split: left unscored
            r = done.iloc[i]
            valid = r.gap >= (day["rule"]["gap"] if p["strong"] else 0)
            p.update(open=num(r.nextOpen), close=num(r.nextClose), chg=num(r.chg), red=bool(r.red),
                     valid=bool(valid and not (monday and day["rule"]["skipMonday"])))

    # tonight's list
    today = sig[sig.signalDate == last].sort_values("turnover", ascending=False)
    key = last.strftime("%Y-%m-%d")
    now = datetime.now(IST)
    before_open = now < datetime(trade.year, trade.month, trade.day, 9, 15, tzinfo=IST)
    if before_open and not any(d["signalDate"] == key for d in live):
        picks = []
        for r in today.itertuples():
            strong = bool(r.closePos < rule[1])
            picks.append({"symbol": r.symbol, "name": names.get(r.symbol, ""), "strong": strong,
                          "prevClose": num(r.refClose),
                          "minOpen": num(np.ceil(r.refClose * (1 + rule[0] / 100) * 20 - 1e-6) / 20 if strong else r.refClose),
                          "chg1": num(r.signalChg), "volx": num(r.volx, 1),
                          "signals": [n for n, on in (("Breakout", r.S1), ("Volume", r.S2)) if on]})
        live.append({"signalDate": key, "tradeDate": trade.isoformat(), "done": False,
                     "rule": {"gap": rule[0], "pos": rule[1], "skipMonday": bool(rule[2])}, "picks": picks})

    done[done.signalDate > base_end].drop(columns="m").to_csv(NEW, index=False, float_format="%.4f")
    px = px[px.d.isin(keep)]
    px = px[(px.c * px.v).groupby(px.s).transform("max") > KEEP_TURNOVER]
    px.to_csv(PX, index=False, compression={"method": "gzip", "mtime": 0})
    LIVE.write_text(json.dumps(live, indent=1))
    OUT.write_text(json.dumps({
        "updated": now.strftime("%Y-%m-%d %H:%M"), "lastSession": key, "problem": problem,
        "rules": rules[::-1], "months": months, "days": live[::-1][:250]}, separators=(",", ":")))
    n, k = sum(x["n"] for x in months), sum(x["red"] for x in months)
    print(f"Last session {key}. Test {k}/{n} = {k / n:.1%}. Rule {rule}. "
          f"Tonight: {sum(p['strong'] for p in live[-1]['picks']) if live else 0} strong.")
    if problem:
        print("PROBLEM:", problem)
        sys.exit(1)


if __name__ == "__main__":
    main()
