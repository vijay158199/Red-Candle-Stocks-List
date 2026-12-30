"""Signal maths. The backtest and the daily update both use this file."""
import numpy as np
import pandas as pd

BREAKOUT_DAYS, BREAKOUT_VOL, SPIKE_VOL = 20, 1.5, 3.0
MIN_TURNOVER = 50e7            # rupees a day, 20-day average (Rs 50 crore)
CORP_ACTION_GAP = 0.25         # an open this far from the last close is a split, bonus or similar


def build_signals(px):
    """px: s(symbol) d(date) o h l c v, one row per stock per day.
    Returns one row per signal, with the next session's result where it is known."""
    p = px.sort_values(["s", "d"]).reset_index(drop=True)
    g = p.groupby("s", sort=False)
    prev = g.c.shift()
    ratio = p.o / prev
    f = ratio.where((ratio - 1).abs() > CORP_ACTION_GAP, 1.0).fillna(1.0)
    split = f.ne(1.0)
    cum = f.groupby(p.s, sort=False).cumprod()     # puts all prices of a stock on one scale
    for k in "ohlc":
        p["a" + k] = p[k] / cum
    p["av"] = p.v * cum
    g = p.groupby("s", sort=False)
    roll = lambda col, fn: getattr(g[col].rolling(BREAKOUT_DAYS), fn)().reset_index(level=0, drop=True)
    p["top"], p["vavg"] = roll("ah", "max"), roll("av", "mean")
    g = p.groupby("s", sort=False)
    ptop, pvavg, pclose = g.top.shift(), g.vavg.shift(), g.ac.shift()
    liquid = pvavg * pclose > MIN_TURNOVER
    p["S1"] = liquid & (p.ac > ptop) & (p.av > BREAKOUT_VOL * pvavg)
    p["S2"] = liquid & (p.ac > pclose) & (p.av > SPIKE_VOL * p.vavg)
    p["signalChg"] = (p.ac / pclose - 1) * 100
    rng = (p.h - p.l).replace(0, np.nan)
    p["closePos"] = ((p.c - p.l) / rng).fillna(1.0)
    p["volx"] = p.av / pvavg
    p["turnover"] = pvavg * pclose
    for k in "docl":
        p["n" + k] = g[k].shift(-1)
    p["nsplit"] = split.groupby(p.s, sort=False).shift(-1, fill_value=False)
    x = p[(p.S1 | p.S2) & ~split].copy()
    sessions = sorted(p.d.unique())
    nxt = dict(zip(sessions[:-1], sessions[1:]))
    x["tradeDate"] = x.d.map(nxt)
    ok = x.nd.eq(x.tradeDate) & ~x.nsplit           # it traded on the very next session
    x["openedAbove"] = (x.no >= x.c).where(ok)
    x["red"] = (x.nc < x.no).where(ok)
    x["chg"] = ((x.nc / x.c - 1) * 100).where(ok)
    x["dayMove"] = ((x.nc / x.no - 1) * 100).where(ok)
    x["gap"] = ((x.no / x.c - 1) * 100).where(ok)
    x["nextOpen"], x["nextClose"] = x.no.where(ok), x.nc.where(ok)
    x = x.rename(columns={"s": "symbol", "d": "signalDate", "c": "refClose"})
    return x[["signalDate", "tradeDate", "symbol", "refClose", "signalChg", "S1", "S2", "closePos", "volx",
              "turnover", "nextOpen", "nextClose", "openedAbove", "red", "chg", "dayMove", "gap"]].reset_index(drop=True)
