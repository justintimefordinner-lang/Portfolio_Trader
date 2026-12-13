"""
desk_feed.py — the Spread Desk's market data, straight from Schwab.

Runs inside the desk's own container, once a minute from the open until 20 minutes after
the close, and writes desk-feed.json next to the desk's other state. Market data only:
quotes, option chains, price history and trading hours. There is no account or order call.

It borrows the bridge's Schwab sign-in by reading token.json, which the bridge renews well
before it runs out. It never writes or renews that file, and needs no app key or secret.

Schwab calls: one small quote request a minute; at each entry hour (10:00 to 15:00
Eastern) one option chain and one minute-price request; once a day the trading hours
and the daily closes.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

OUT_FILE = "desk-feed.json"
LEGS_FILE = "desk-legs.json"        # written by the desk: the option symbols it wants priced each minute
ET = ZoneInfo("America/New_York")
HOURS = range(10, 16)
WINDOW_MIN = 10                     # minutes after the hour in which its chain may be fetched
MAX_LEGS = 40
LEG = re.compile(r"^SPXW\s+\d{6}[PC]\d{8}$")
INDEXES = ("$SPX", "$VIX", "$VIX3M")

TOKEN = os.environ.get("SCHWAB_TOKEN_PATH") or "/schwab/token.json"
URL = "https://api.schwabapi.com/marketdata/v1/"

_day: dict = {}                     # what has been fetched today; rebuilt after a restart
problem: str | None = None          # why the last pass failed, for the desk's page


class Schwab:
    """Schwab's market data over plain GET requests, with the bridge's current token."""

    def get(self, what: str, **params) -> dict:
        import requests

        try:
            with open(TOKEN, encoding="utf-8") as f:
                token = json.load(f)
            token = token.get("token", token)
            key, until = token["access_token"], float(token.get("expires_at") or 0)
        except (OSError, ValueError, KeyError, AttributeError):
            raise RuntimeError("no Schwab sign-in found. Reconnect Schwab on the dashboard's Settings page") from None
        if until and until < time.time():
            raise RuntimeError("the Schwab sign-in has run out. Is the bridge running, and Schwab still connected?")
        r = requests.get(URL + what, params=params, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"}, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"Schwab answered {r.status_code} for {what}")
        return r.json() or {}


def ms(d: datetime) -> int:
    return int(d.timestamp() * 1000)


def session(c, now: datetime) -> tuple[datetime, datetime] | None:
    """Today's (open, close), or None on a closed day. Knows holidays and half days."""
    for kind in (c.get("markets", markets="equity", date=now.date().isoformat()).get("equity") or {}).values():
        if kind.get("isOpen"):
            for s in (kind.get("sessionHours") or {}).get("regularMarket") or []:
                return tuple(datetime.fromisoformat(s[k]).astimezone(ET) for k in ("start", "end"))
    return None


def daily_closes(c, now: datetime) -> dict[str, float]:
    """{date: SPX close} for finished days, oldest first."""
    r = c.get("pricehistory", symbol="$SPX", periodType="year", period=20, frequencyType="daily", frequency=1,
              startDate=ms(now - timedelta(days=420)), endDate=ms(now), needExtendedHoursData="false")
    out = {}
    for x in r.get("candles") or []:
        d = datetime.fromtimestamp(x["datetime"] / 1000, ET).date()
        if d < now.date() and x.get("close"):
            out[d.isoformat()] = x["close"]
    return dict(sorted(out.items()))


def minute_prices(c, start: datetime, now: datetime) -> list[list]:
    """[[minute the bar ended, close], ...] since the open. The bar still forming is left out."""
    r = c.get("pricehistory", symbol="$SPX", periodType="day", period=1, frequencyType="minute", frequency=1,
              startDate=ms(start), endDate=ms(now), needExtendedHoursData="false")
    out = []
    for x in r.get("candles") or []:
        end = datetime.fromtimestamp(x["datetime"] / 1000, ET) + timedelta(minutes=1)
        if start < end <= now and x.get("close"):
            out.append([end.hour * 60 + end.minute, x["close"]])
    return sorted(out)


def chain(c, now: datetime) -> dict:
    """{"put": {strike: [bid, ask, symbol]}, "call": ...} for SPXW options expiring today."""
    d = c.get("chains", symbol="$SPX", contractType="ALL", strikeCount=160, fromDate=now.date().isoformat(), toDate=now.date().isoformat())
    out: dict = {"put": {}, "call": {}}
    if d.get("isDelayed"):
        raise RuntimeError("option prices are delayed")
    for side in out:
        for strikes in (d.get(side + "ExpDateMap") or {}).values():
            for rows in strikes.values():
                for o in rows:
                    if LEG.match(str(o.get("symbol", ""))) and o.get("ask"):
                        out[side][f"{o['strikePrice']:g}"] = [o.get("bid") or 0, o["ask"], o["symbol"]]
    return out


def _wanted(data_dir: str) -> list[str]:
    try:
        with open(os.path.join(data_dir, LEGS_FILE), encoding="utf-8") as f:
            return [s for s in json.load(f).get("symbols", []) if isinstance(s, str) and LEG.match(s)][:MAX_LEGS]
    except (OSError, ValueError, AttributeError):
        return []


def step(c, now: datetime, data_dir: str) -> dict | None:
    """One pass. Returns what was written, or None when there was nothing to do."""
    today = now.date().isoformat()
    mins = now.hour * 60 + now.minute
    if now.weekday() >= 5 or not 565 <= mins < 985:
        return None
    if _day.get("date") != today:
        hours = session(c, now)
        _day.clear()
        _day.update(date=today, hours=hours, closes=None, chain=None, minutes=None, samples=[], final=None)
    if not _day["hours"]:
        return None
    start, end = _day["hours"]
    if not start <= now < end + timedelta(minutes=20) or (_day["final"] and now >= end + timedelta(minutes=10)):
        return None

    errors = []
    r = c.get("quotes", symbols=",".join([*INDEXES, *_wanted(data_dir)]))
    quotes = {k: (v or {}).get("quote") or {} for k, v in r.items() if isinstance(v, dict)}
    spx = quotes.get("$SPX") or {}
    if now < end and spx.get("lastPrice"):
        _day["samples"].append([mins, spx["lastPrice"]])
    if _day["closes"] is None:
        try:
            _day["closes"] = daily_closes(c, now)
        except Exception as exc:  # noqa: BLE001 — tried again next minute; the desk does not trade without it
            errors.append(f"daily closes: {exc}")
    if now.hour in HOURS and now.minute < WINDOW_MIN and now < end and (_day["chain"] or {}).get("hour") != now.hour:
        try:
            got = chain(c, now)
            if got["put"] and got["call"]:
                _day["chain"] = {"hour": now.hour, "at": now.isoformat(timespec="seconds"), **got}
        except Exception as exc:  # noqa: BLE001
            errors.append(f"options: {exc}")
        try:
            _day["minutes"] = {"hour": now.hour, "bars": minute_prices(c, start, now)}
        except Exception as exc:  # noqa: BLE001 — the desk falls back on the once-a-minute samples
            errors.append(f"minute prices: {exc}")
    if now >= end + timedelta(minutes=5) and spx.get("lastPrice") and not _day["final"]:
        _day["final"] = {"date": today, "close": spx["lastPrice"]}

    out = {
        "asOf": now.isoformat(timespec="seconds"), "date": today, "open": start.isoformat(), "close": end.isoformat(),
        "index": {k[1:]: {"last": quotes.get(k, {}).get("lastPrice"), "prevClose": quotes.get(k, {}).get("closePrice"),
                          "time": quotes.get(k, {}).get("tradeTime") or quotes.get(k, {}).get("quoteTime")} for k in INDEXES},
        "legs": {k: [q.get("bidPrice") or 0, q["askPrice"]] for k, q in quotes.items() if k not in INDEXES and q.get("askPrice")},
        "closes": _day["closes"] or {}, "chain": _day["chain"], "minutes": _day["minutes"], "samples": _day["samples"],
        "final": _day["final"], "errors": [str(e)[:160] for e in errors],
    }
    path = os.path.join(data_dir, OUT_FILE)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(out, f)
    os.replace(path + ".tmp", path)
    return out


def check(c=None) -> int:
    """One live look at everything the desk needs from Schwab, market open or not. Writes nothing."""
    c, now, bad = c or Schwab(), datetime.now(ET), 0

    def quotes():
        q = c.get("quotes", symbols=",".join(INDEXES))
        return ", ".join(f"{s[1:]} {q[s]['quote']['lastPrice']} (close before: {q[s]['quote']['closePrice']})" for s in INDEXES)

    def days():
        got = daily_closes(c, now)
        if len(got) < 210:
            raise RuntimeError(f"only {len(got)} days")
        return f"{len(got)} days, last {list(got.items())[-1]}"

    def minutes():
        day = next(now - timedelta(days=i) for i in range(1, 6) if (now - timedelta(days=i)).weekday() < 5)
        got = minute_prices(c, day.replace(hour=9, minute=30, second=0, microsecond=0), day.replace(hour=16, minute=0, second=0, microsecond=0))
        if len(got) < 200:
            raise RuntimeError(f"only {len(got)} minutes on {day:%b %d}")
        return f"{len(got)} on {day:%b %d}"

    def hours():
        s = session(c, now)
        return f"open today until {s[1]:%H:%M} ET" if s else "closed today"

    for name, look in (("Index prices", quotes), ("Daily closes", days), ("Minute prices", minutes), ("Trading hours", hours)):
        try:
            print(f"  ok    {name}: {look()}")
        except Exception as exc:  # noqa: BLE001
            bad += 1
            print(f"  FAIL  {name}: {type(exc).__name__}: {exc}")
    print("ALL GOOD" if not bad else f"{bad} PROBLEM(S)")
    return bad


def run(data_dir: str, log) -> None:
    """Once a minute, for as long as the desk runs. A failed pass is tried again the next minute."""
    global problem
    while True:
        was = problem
        try:
            out = step(Schwab(), datetime.now(ET), data_dir)
            problem = "; ".join(out["errors"]) or None if out else None
        except Exception as exc:  # noqa: BLE001 — without prices the desk simply doesn't trade
            problem = str(exc)[:200]
        if problem != was:
            log(f"prices: {problem or 'working again'}")
        time.sleep(61 - time.time() % 60)
