"""
desk.py — the Spread Desk's watchers and rules: same-day SPX credit spreads, paper only.

Pure functions, no network, no files, no broker client. What each part does:

  day_stats   one-minute SPX prices -> the five numbers the day is judged on
  readings    those, plus daily closes and VIX -> measurements scaled to a normal day's move
  watch_*     the three watchers: plain yes/no statements about the market
  matches     which tested setups fit this hour
  pick_spread the spread to sell, from live bid/ask prices
  Risk        how many, or why not. No setup and no agent can change these limits.

The definitions are the backtest's (QuantConnect, 2022-01 to 2026-11) and must stay
identical to it: a setup's record means nothing if "up day" is measured differently here.
desk_selftest.py holds the checks.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from math import erf, log, sqrt

OPEN_MIN, CLOSE_MIN = 570, 960          # minutes after midnight, New York
HOURS = (10, 11, 12, 13, 14, 15)
WIDTH = 10.0
DELTAS = (0.10, 0.20)
FILL_EDGE = 1 / 3                       # each leg fills this share of its bid-ask past the middle
FEE = 1.30                              # dollars per contract


# ---------------------------------------------------------------- measurements

def day_stats(prices: list[float]) -> dict:
    """`prices`: the close of every one-minute bar since the open, oldest first."""
    if not prices or min(prices) <= 0:
        raise ValueError("no SPX prices today")
    return {"px": prices[-1], "open": prices[0], "high": max(prices), "low": min(prices),
            "ago30": prices[-31] if len(prices) > 30 else prices[0]}


def readings(day: dict, closes: list[float], vix: float, vix3m: float) -> dict:
    """`closes`: SPX daily closes up to YESTERDAY, oldest first (200 or more).
    `vix`, `vix3m`: yesterday's closes. Moves are in units of a normal day (VIX / 16 percent)."""
    if len(closes) < 200:
        raise ValueError(f"need 200 daily closes, have {len(closes)}")
    if not (vix and vix3m and vix > 0 and vix3m > 0):
        raise ValueError("no VIX")
    pc, unit = closes[-1], vix / 1600
    avg = lambda n: sum(closes[-n:]) / n
    px, op, hi, lo = day["px"], day["open"], day["high"], day["low"]
    return {"gap": (op / pc - 1) / unit, "day": (px / op - 1) / unit, "net": (px / pc - 1) / unit, "range": (hi / lo - 1) / unit,
            "last30": (px / day["ago30"] - 1) / unit, "pos": (px - lo) / max(hi - lo, 0.01), "prev": (pc / closes[-2] - 1) / unit,
            "t20": pc / avg(20) - 1, "t50": pc / avg(50) - 1, "t200": pc / avg(200) - 1, "vix": vix, "curve": vix / vix3m}


# ---------------------------------------------------------------- the three watchers

def watch_trend(r: dict) -> dict[str, bool]:
    return {"prev up": r["prev"] > .7, "prev down": r["prev"] < -.7, "uptrend": r["t50"] > 0 and r["t200"] > 0, "downtrend": r["t50"] < 0 and r["t200"] < 0,
            "above20": r["t20"] > 0, "below20": r["t20"] < 0, "dip": r["t200"] > 0 and r["t20"] < 0}


def watch_volatility(r: dict) -> dict[str, bool]:
    v = r["vix"]
    return {"vix<15": v < 15, "vix15-20": 15 <= v < 20, "vix20-25": 20 <= v < 25, "vix>25": v >= 25, "curve low": r["curve"] < .87, "curve high": r["curve"] > .95}


def watch_intraday(r: dict) -> dict[str, bool]:
    return {"gap up": r["gap"] > .5, "gap down": r["gap"] < -.5, "up day": r["day"] > .5, "down day": r["day"] < -.5, "flat day": abs(r["day"]) < .25,
            "net up": r["net"] > 1, "net down": r["net"] < -1, "range small": r["range"] < .6, "range big": r["range"] > 1.2,
            "near high": r["pos"] > .9, "near low": r["pos"] < .1, "mid range": .35 < r["pos"] < .65,
            "last30 up": r["last30"] > .25, "last30 down": r["last30"] < -.25, "last30 quiet": abs(r["last30"]) < .08}


WATCHERS = {"trend": watch_trend, "volatility": watch_volatility, "intraday": watch_intraday}


def watch(r: dict) -> dict[str, bool]:
    return {k: v for f in WATCHERS.values() for k, v in f(r).items()}


# ---------------------------------------------------------------- the setup book

def load_setups(path: str | None = None) -> list[dict]:
    with open(path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "desk_setups.json"), encoding="utf-8") as f:
        rows = json.load(f)["setups"]
    known = set(watch(dict.fromkeys(("gap", "day", "net", "range", "last30", "pos", "prev", "t20", "t50", "t200", "vix", "curve"), 1.0)))
    for s in rows:
        if s["side"] not in ("put", "call") or s["hourET"] not in HOURS or s["when"] not in known:
            raise ValueError(f"setup not understood: {s}")
    return rows


def matches(setups: list[dict], hour: int, seen: dict[str, bool]) -> dict[str, list[dict]]:
    """{side: [setups that fit]}. Several setups agreeing is still one trade on that side."""
    out: dict[str, list[dict]] = {}
    for s in setups:
        if s["hourET"] == hour and seen[s["when"]]:
            out.setdefault(s["side"], []).append(s)
    return out


# ---------------------------------------------------------------- choosing the spread

def _cdf(x: float) -> float:
    return 0.5 * (1 + erf(x / sqrt(2)))


def delta_from_price(spx: float, strike: float, mid: float, put: bool) -> float | None:
    """Absolute delta implied by the option's own middle price, the way the backtest measured it."""
    if mid <= (max(strike - spx, 0) if put else max(spx - strike, 0)):
        return None
    lo, hi = 0.0001, 0.5
    for _ in range(28):
        w = (lo + hi) / 2
        d1 = log(spx / strike) / w + w / 2
        p = strike * _cdf(w - d1) - spx * _cdf(-d1) if put else spx * _cdf(d1) - strike * _cdf(d1 - w)
        lo, hi = (w, hi) if p < mid else (lo, w)
    d1 = log(spx / strike) / w + w / 2
    return _cdf(-d1) if put else _cdf(d1)


def pick_spread(quotes: dict[float, tuple[float, float]], spx: float, side: str, target: float, width: float = WIDTH) -> dict | None:
    """`quotes`: {strike: (bid, ask)} for today's expiry on one side. None when nothing suitable is quoted."""
    put = side == "put"
    good = {k: (b, a) for k, (b, a) in quotes.items() if a and a > 0 and a >= b >= 0}
    found = []
    for k, (b, a) in good.items():
        mid = (b + a) / 2
        if (k < spx if put else k > spx) and mid >= 0.03:
            d = delta_from_price(spx, k, mid, put)
            if d:
                found.append((d, k))
    if len(found) < 4:
        return None
    d, short = min(found, key=lambda x: abs(x[0] - target))
    long = short - width if put else short + width
    if abs(d - target) > 0.35 * target or long not in good:
        return None
    (sb, sa), (lb, la) = good[short], good[long]
    mid, gap = (sb + sa - lb - la) / 2, (sa - sb) + (la - lb)
    credit = mid - FILL_EDGE * gap
    if not 0 < mid < 0.7 * width or credit <= 0:
        return None
    return {"side": side, "short": short, "long": long, "width": width, "delta": round(d, 3), "mid": round(mid, 3), "credit": round(credit, 3),
            "credit_full": round(mid - gap / 2, 3), "risk": round((width - credit) * 100 + 2 * FEE, 2)}


def settle(spread: dict, close: float, full: bool = False) -> float:
    """Dollars made or lost per spread at the close. `full`: as if sold at the full bid/ask."""
    s, l = spread["short"], spread["long"]
    owed = max(s - close, 0) - max(l - close, 0) if spread["side"] == "put" else max(close - s, 0) - max(close - l, 0)
    return round((spread["credit_full" if full else "credit"] - owed) * 100 - 2 * FEE, 2)


# ---------------------------------------------------------------- the risk manager

@dataclass(frozen=True)
class Risk:
    per_trade: float = 0.02         # most one trade can lose, share of equity
    at_once: float = 0.10           # most all open trades can lose together
    day_stop: float = 0.04          # down this much today: no new trades
    drawdown_stop: float = 0.10     # this far below the high: paused until the user restarts it
    max_age: int = 180              # seconds; older prices mean no trade

    def size(self, *, equity: float, high: float, day_start: float, open_risk: float, risk: float, age: float, paused: bool = False, traded: bool = False) -> tuple[int, str]:
        """(contracts, reason). Zero contracts always comes with the reason."""
        if paused:
            return 0, "paused"
        if age < 0 or age > self.max_age:
            return 0, "prices are too old"
        if traded:
            return 0, "already traded this hour"
        if equity <= 0 or risk <= 0:
            return 0, "bad numbers"
        if equity <= high * (1 - self.drawdown_stop):
            return 0, "account is down too far from its high"
        if equity <= day_start * (1 - self.day_stop):
            return 0, "daily loss limit reached"
        n = int(min(equity * self.per_trade, equity * self.at_once - open_risk) // risk)
        if n < 1:
            return 0, "total risk limit reached" if equity * self.at_once - open_risk < risk <= equity * self.per_trade else "one spread is too big for the per-trade limit"
        return n, "ok"
