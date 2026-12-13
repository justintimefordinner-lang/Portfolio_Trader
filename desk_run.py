"""
desk_run.py — the Spread Desk: same-day SPX credit spreads on two $50,000 PAPER accounts.

  rules    trades whatever the tested setups propose, at the size the risk rules allow
  agents   the same proposals, but the market agent may shrink or block each one

Prices come from desk_feed.py, which runs alongside it and can only read Schwab's market
data. Nothing in this program can place an order. desk_web.py serves its page.
Runs as its own container (docker-compose.desk.yml), so the Auto Trader is not involved.

Each entry hour (10:00 to 15:00 Eastern): watchers -> setup book -> spread -> risk rules.
The rules account is filled at the hour's prices. The agent account is filled at the first
prices quoted AFTER its agent has decided, so the time the agent takes is paid for. Every
proposal is kept with what it would have made, whether or not anyone traded it, along with
what a stop at half and at one times the credit would have done.

  python desk_run.py            run
  python desk_run.py status     results so far
  python desk_run.py check      are Schwab's prices getting through? (works on closed days too)
  python desk_run.py pause      no new trades in either account (open ones run to the close)
  python desk_run.py resume     trade again, also after the 10% drawdown stop
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

import desk  # noqa: E402
import desk_agents  # noqa: E402
import notify  # noqa: E402
from trader import to_et  # noqa: E402

STATE_DIR = os.environ.get("TRADER_STATE_DIR", ".")
STATE_FILE = "desk-state.json"
PAUSE_FILE = "desk-paused"
CASH = float(os.environ.get("DESK_CASH") or 50_000)
DELTA = float(os.environ.get("DESK_DELTA") or 0.15)  # the middle of the tested 10 to 20
PUSH = (os.environ.get("DESK_PUSH") or "1").strip() != "0"
ENTRY_MIN = 10  # minutes after the hour in which its prices still count
FILL_MIN = 10  # minutes after the hour's prices by which the agent account must be filled
AGENT_SEC = 240
PORT = 8080  # inside the container; DESK_PORT in the stack's .env is the one you browse to
NAMES = {"rules": "Rules only", "agents": "Rules + agents"}
RISK = desk.Risk()
_setups: list = []


def setups() -> list[dict]:
    if not _setups:
        _setups.extend(desk.load_setups())
    return _setups


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] desk: {msg}", flush=True)


def read(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write(path: str, payload) -> None:
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=1)
    os.replace(path + ".tmp", path)


def clock() -> datetime:
    return to_et()


def fresh_state() -> dict:
    def book():
        return {"equity": CASH, "full": CASH, "high": CASH, "peak": CASH, "drop": 0.0, "day": CASH, "stopped": False, "open": [], "closed": []}

    return {"version": 1, "date": None, "done": [], "proposals": [], "pending": [], "books": {k: book() for k in NAMES},
            "notes": [], "suggestions": [], "review": None, "reviews": [], "today": []}


# ---------------------------------------------------------------- reading the feed

def age(stamp: str | None, now: datetime) -> float:
    try:
        return (now - datetime.fromisoformat(stamp)).total_seconds()
    except (TypeError, ValueError):
        return 1e9


def day_prices(feed: dict, now: datetime) -> list[float]:
    """Every minute's SPX close from the open to now. Raises when too much of it is missing.
    Schwab's minute bars if they reach this hour, otherwise the desk's own once-a-minute samples."""
    opened = datetime.fromisoformat(feed["open"])
    first, hour = opened.hour * 60 + opened.minute, now.hour * 60
    bars = feed.get("minutes") or {}
    for rows in (bars.get("bars") if bars.get("hour") == now.hour else None, feed.get("samples")):
        got = {int(m): float(p) for m, p in rows or [] if first < m <= hour + ENTRY_MIN and p}
        if got and sum(m <= hour for m in got) >= 0.95 * (hour - first) and min(got) <= first + 2 and max(got) >= hour - 2:
            return [got[m] for m in sorted(got)]
    raise ValueError("today's SPX minutes are incomplete")


def measure(feed: dict, now: datetime) -> dict:
    """The readings for this hour, or ValueError saying what is missing."""
    idx = feed["index"]
    closes = [v for d, v in sorted((feed.get("closes") or {}).items()) if d < feed["date"]]
    prev, at = idx["SPX"].get("prevClose"), idx["SPX"].get("time")
    if not closes or not prev or abs(closes[-1] / prev - 1) > 0.0002:  # a missing day would shift every average
        raise ValueError(f"yesterday's SPX close does not line up (history {closes[-1] if closes else 'none'}, quote {prev})")
    if at and now.timestamp() - at / 1000 > RISK.max_age:
        raise ValueError("the SPX price is old")
    return desk.readings(desk.day_stats(day_prices(feed, now)), closes, idx["VIX"].get("prevClose"), idx["VIX3M"].get("prevClose"))


def legs_of(feed: dict, chain: dict) -> dict:
    """Prices by option symbol: this hour's whole chain, plus the legs priced this minute."""
    return {**{v[2]: [v[0], v[1]] for side in ("put", "call") for v in chain[side].values()}, **(feed.get("legs") or {})}


def legs_wanted(state: dict, extra=()) -> list[str]:
    """The option symbols desk_feed.py should price every minute."""
    s = [p["spread"] for p in state["proposals"] if p["result"] is None and p["date"] == state["date"]]
    s += [t["spread"] for b in state["books"].values() for t in b["open"]]
    s += [x["small"] for x in state["pending"] if x["small"]] + list(extra)
    return sorted({x for a in s for x in (a["sym_short"], a["sym_long"])})


# ---------------------------------------------------------------- the books

def value(s: dict, legs: dict) -> dict | None:
    """What a spread is worth now: in the middle, sold (credit, full) and bought back (cost)."""
    a, b = legs.get(s["sym_short"]), legs.get(s["sym_long"])
    if not a or not b or a[1] < a[0] or b[1] < b[0]:
        return None
    mid, gap = (sum(a) - sum(b)) / 2, (a[1] - a[0]) + (b[1] - b[0])
    return {"mid": mid, "credit": mid - desk.FILL_EDGE * gap, "cost": mid + desk.FILL_EDGE * gap, "full": mid - gap / 2}


def mark(book: dict, legs: dict) -> float:
    """Equity with the open spreads at their middle price; one without a price counts at what it was sold for."""
    e = book["equity"]
    for t in book["open"]:
        v = value(t["spread"], legs)
        if v:
            e += (t["spread"]["credit"] - v["mid"]) * 100 * t["n"]
    return e


def size(book: dict, s: dict, legs: dict, paused: bool, old: float) -> tuple[int, str]:
    return RISK.size(equity=mark(book, legs), high=book["high"], day_start=book["day"], risk=s["risk"], age=old, paused=paused or book["stopped"],
                     open_risk=sum(t["spread"]["risk"] * t["n"] for t in book["open"]))


def narrower(s: dict, quotes: dict) -> dict | None:
    """The same spread at half the width: how a single contract is shrunk."""
    w = s["width"] / 2
    k = s["short"] - w if s["side"] == "put" else s["short"] + w
    return {**s, "long": k, "width": w, "sym_long": quotes[f"{k:g}"][2]} if f"{k:g}" in quotes else None


def settle(state: dict, day: str, close: float) -> list[dict]:
    """Close everything that expired on `day` at `close`. Returns the trades closed."""
    out = []
    for p in state["proposals"]:
        if p["date"] == day and p["result"] is None:
            p.update(close=close, result=desk.settle(p["spread"], close), result_full=desk.settle(p["spread"], close, True))
            p["stops"] = {k: p["result"] if v is None else v for k, v in p["stops"].items()}
    for name, b in state["books"].items():
        for t in [t for t in b["open"] if t["date"] == day]:
            t["result"] = round(desk.settle(t["spread"], close) * t["n"], 2)
            b["equity"] = round(b["equity"] + t["result"], 2)
            b["full"] = round(b["full"] + desk.settle(t["spread"], close, True) * t["n"], 2)
            b["open"].remove(t)
            b["closed"].append(t)
            out.append({**t, "book": name})
        b["high"], b["peak"] = max(b["high"], b["equity"]), max(b["peak"], b["equity"])
        b["drop"] = max(b["drop"], 1 - b["equity"] / b["peak"])
        b["stopped"] = b["stopped"] or b["equity"] <= b["high"] * (1 - RISK.drawdown_stop)
    return out


def shadow_stops(state: dict, legs: dict) -> None:
    """What a stop at 0.5x and 1x the credit would have cost, at the first minute it was hit."""
    for p in state["proposals"]:
        if p["result"] is None and p["date"] == state["date"]:
            v, credit = value(p["spread"], legs), p["spread"]["credit"]
            for k in p["stops"] if v else ():
                if p["stops"][k] is None and v["cost"] - credit >= float(k) * credit:
                    p["stops"][k] = round((credit - v["cost"]) * 100 - 4 * desk.FEE, 2)


# ---------------------------------------------------------------- what the agents and the phone are shown

def describe(s: dict) -> str:
    return f"{s['short']:g}/{s['long']:g} {s['side']} spread"


def describe_market(r: dict, spx: float) -> str:
    def on(watcher):
        return ", ".join(k for k, v in watcher(r).items() if v) or "nothing notable"

    return (f"SPX {spx:.2f}. Moves below are in units of a normal day's move ({r['vix'] / 16:.2f}%).\n"
            f"Trend watcher: {on(desk.watch_trend)}. Yesterday {r['prev']:+.2f}. Versus the 20-day average {r['t20']:+.1%}, 50-day {r['t50']:+.1%}, 200-day {r['t200']:+.1%}.\n"
            f"Volatility watcher: {on(desk.watch_volatility)}. VIX {r['vix']:.1f} at yesterday's close, {r['curve']:.2f} of 3-month VIX (above 1 means stress).\n"
            f"Intraday watcher: {on(desk.watch_intraday)}. Gap {r['gap']:+.2f}, since the open {r['day']:+.2f}, since yesterday {r['net']:+.2f}, "
            f"range {r['range']:.2f}, last 30 minutes {r['last30']:+.2f}, place in today's range {r['pos']:.0%}.")


def record(state: dict) -> str:
    """The desk's results so far, as both agents and `status` show them."""
    done = [p for p in state["proposals"] if p["result"] is not None]
    if not done:
        return "No finished trades yet."

    def avg(x):
        return f"{len(x)} trades, {sum(v > 0 for v in x) / len(x):.0%} won, average ${sum(x) / len(x):+.0f} per spread"

    lines = [f"{NAMES[k]}: ${b['equity']:,.0f} from ${CASH:,.0f}, {len(b['closed'])} trades, biggest drop {b['drop']:.1%}" for k, b in state["books"].items()]
    lines.append("What the proposals made, by the market agent's decision (blocked ones show what they would have made):")
    for a in ("approve", "shrink", "block", "no answer", "not asked"):
        x = [p["result"] for p in done if p["action"] == a]
        if x:
            lines.append(f"  {a}: {avg(x)}")
    lines.append("By setup:")
    for k in sorted({n for p in done for n in p["setups"]}):
        lines.append(f"  {k}: {avg([p['result'] for p in done if k in p['setups']])}")
    for k in ("0.5", "1.0"):
        lines.append(f"With a stop at {k}x the credit, all proposals: {avg([p['stops'][k] for p in done])}")
    return "\n".join(lines)


def day_report(state: dict, day: str) -> str:
    rows = [p for p in state["proposals"] if p["date"] == day]
    out = [f"{len(rows)} proposals."]
    for p in rows:
        s = p["spread"]
        who = [f"{NAMES[k]} (${t['result']:+,.0f})" for k, b in state["books"].items() for t in b["closed"] if t["id"] == p["id"]]
        out.append(f"{p['hour']}:00 ET {describe(s)}, credit {s['credit']:.2f}, SPX {p['spx']:.0f} then and {p['close']:.0f} at the close. "
                   f"Setups: {', '.join(p['setups'])}. Market agent: {p['action']}: {p['reason']} "
                   f"Outcome per spread ${p['result']:+.0f}. Traded by: {', '.join(who) or 'nobody'}.")
    return "\n".join(out)


def end_of_day(state: dict, day: str, closed: list[dict]) -> str:
    out = []
    for k, b in state["books"].items():
        x = [t["result"] for t in closed if t["book"] == k]
        out.append(f"{NAMES[k]}: {len(x)} trades, ${sum(x):+,.0f} today. Account ${b['equity']:,.0f}."
                   + (" STOPPED: 10% below its high. It stays off until you resume it." if b["stopped"] else ""))
    blocked = [p["result"] for p in state["proposals"] if p["date"] == day and p["action"] == "block"]
    if blocked:
        out.append(f"The agent blocked {len(blocked)}. One spread of each would have made ${sum(blocked):+,.0f} in all.")
    return "\n".join(out)


# ---------------------------------------------------------------- one pass

def step(state: dict, feed: dict | None, now: datetime, paused: bool, save, want_legs, push, decide=None, review=None) -> None:
    """Everything that is due at `now` (Eastern). The state is saved before anything slow or
    outward, so a restart can lose a trade but never repeat one."""
    if not feed or not feed.get("date"):
        return
    today = now.date().isoformat()
    # Settle first, including days that ended while this program was down.
    known = {**(feed.get("closes") or {}), **({feed["final"]["date"]: feed["final"]["close"]} if feed.get("final") else {})}
    for day in sorted({p["date"] for p in state["proposals"] if p["result"] is None} & set(known)):
        state["pending"] = [x for x in state["pending"] if not x["id"].startswith(day)]
        closed = settle(state, day, known[day])
        state["review"] = {"day": day, "next": now.isoformat()}
        save(state)
        log(f"settled {day} at {known[day]}: " + (", ".join(f"{t['book']} {t['result']:+.0f}" for t in closed) or "no trades"))
        push("Spread Desk: day finished", end_of_day(state, day, closed))
    if feed["date"] == today and state["date"] != today:
        state.update(date=today, done=[], pending=[], today=[])
        for b in state["books"].values():
            b["day"] = b["equity"]
        save(state)

    if feed["date"] == today and age(feed.get("asOf"), now) <= RISK.max_age and now < datetime.fromisoformat(feed["close"]):
        shadow_stops(state, feed.get("legs") or {})
        fill_pending(state, feed, now, paused)
        c = feed.get("chain") or {}
        if (c.get("hour") == now.hour and now.hour in desk.HOURS and now.minute < ENTRY_MIN and now.hour not in state["done"]
                and age(c.get("at"), now) <= RISK.max_age):
            state["done"].append(now.hour)
            save(state)  # an hour is tried once, whatever happens next
            try:
                propose(state, feed, c, now, paused, save, want_legs, push, decide or desk_agents.market_agent)
            except (ValueError, KeyError, TypeError) as exc:
                log(f"{now.hour}:00 no trade: {exc}")
                state["today"].append({"hour": now.hour, "text": f"no trade: {exc}"})
        save(state)
    else:
        night(state, now, save, push, review or desk_agents.review_agent)


def propose(state, feed, c, now, paused, save, want_legs, push, decide) -> None:
    r = measure(feed, now)
    seen, spx, legs, old = desk.watch(r), feed["index"]["SPX"]["last"], legs_of(feed, c), age(c["at"], now)
    found = desk.matches(setups(), now.hour, seen)
    if not found:
        log(f"{now.hour}:00 no setup fits ({', '.join(k for k, v in seen.items() if v)})")
        state["today"].append({"hour": now.hour, "text": "no tested setup fits"})
        return
    todo = []
    for side, hits in found.items():
        s = desk.pick_spread({float(k): (v[0], v[1]) for k, v in c[side].items()}, spx, side, DELTA)
        if not s:
            log(f"{now.hour}:00 a {side} setup fits, but no suitable spread is quoted")
            state["today"].append({"hour": now.hour, "text": f"a {side} setup fits, but no suitable spread is quoted"})
            continue
        s |= {"sym_short": c[side][f"{s['short']:g}"][2], "sym_long": c[side][f"{s['long']:g}"][2]}
        p = {"id": f"{state['date']}-{now.hour}-{side}", "date": state["date"], "hour": now.hour, "side": side, "spx": spx,
             "setups": [f"{side}s at {h['hourET']}:00, {h['when']}" for h in hits], "spread": s,
             "action": None, "reason": None, "stops": {"0.5": None, "1.0": None}, "result": None}
        state["proposals"].append(p)
        n, why = size(state["books"]["rules"], s, legs, paused, old)
        if n:
            state["books"]["rules"]["open"].append({"id": p["id"], "date": p["date"], "n": n, "spread": s})
        log(f"{p['id']} {describe(s)} for {s['credit']:.2f} ({'; '.join(p['setups'])}); rules account: {f'sold {n}' if n else why}")
        todo.append((p, hits, narrower(s, c[side]), f"sold {n}" if n else f"no trade ({why})"))
    want_legs(legs_wanted(state, [x[2] for x in todo if x[2]]))
    save(state)
    for p, hits, small, did in todo:
        s = p["spread"]
        head, intro = f"Paper: SPX {describe(s)}", f"{'; '.join(p['setups'])}. Credit {s['credit']:.2f}.\nRules account: {did}."
        n, why = size(state["books"]["agents"], s, legs, paused, old)
        if not n:
            p.update(action="not asked", reason=why)
            save(state)
            push(head, f"{intro}\nAgent account: no trade ({why}).")
            continue
        try:
            d = decide(task_text(p, hits, n, r, feed), describe_market(r, spx), now, state["notes"], record(state), AGENT_SEC)
            p.update(action=d["action"], reason=d["reason"])
        except desk_agents.AgentError as exc:
            p.update(action="no answer", reason=str(exc))
        except Exception as exc:  # noqa: BLE001 — whatever went wrong in the agent, the answer is no trade
            p.update(action="no answer", reason=f"error: {str(exc)[:100]}")
        if p["action"] in ("approve", "shrink"):
            state["pending"].append({"id": p["id"], "after": clock().isoformat(), "shrink": p["action"] == "shrink", "spread": s, "small": small,
                                     "until": (datetime.fromisoformat(c["at"]) + timedelta(minutes=FILL_MIN)).isoformat()})
        save(state)
        log(f"{p['id']} agent: {p['action']}: {p['reason']}")
        said = {"approve": "Agent approved it", "shrink": "Agent cut the size", "block": "Agent BLOCKED it", "no answer": "Agent gave no answer, so no agent trade"}
        push(head, f"{intro}\n{said[p['action']]}: {p['reason']}")


def task_text(p: dict, hits: list[dict], n: int, r: dict, feed: dict) -> str:
    s, spx = p["spread"], p["spx"]
    away = abs(spx - s["short"]) / spx
    return (f"Proposed: sell {n} SPX {describe(s)}, expiring at today's close ({feed['close'][11:16]} ET), for a credit of {s['credit']:.2f}. "
            f"SPX is {spx:.2f}, so the short strike is {away:.2%} away ({away * 1600 / r['vix']:.2f} normal days). Most it can lose: ${s['risk'] * n:,.0f}.\n"
            + "\n".join(f"Setup: sell {h['side']}s at {h['hourET']}:00 when '{h['when']}'. Tested on {h['days']} days, average gain {h['avgPct']}% of the risk per trade; "
                        "these spreads win roughly nine times in ten." for h in hits))


def fill_pending(state: dict, feed: dict, now: datetime, paused: bool) -> None:
    """Agent-approved trades, at the first prices quoted after the agent decided."""
    book, legs, old = state["books"]["agents"], feed.get("legs") or {}, age(feed["asOf"], now)
    for x in list(state["pending"]):
        if now > datetime.fromisoformat(x["until"]):
            state["pending"].remove(x)
            log(f"{x['id']} agent account: no price in time, skipped")
            continue
        s, v = x["spread"], value(x["spread"], legs)
        if datetime.fromisoformat(feed["asOf"]) <= datetime.fromisoformat(x["after"]) or not v:
            continue
        state["pending"].remove(x)
        s = reprice(s, v)
        n, why = size(book, s, legs, paused, old) if s else (0, "the price was gone")
        if n and x["shrink"]:
            if n > 1:
                n //= 2
            else:  # one contract can't be halved, so its width is
                v = value(x["small"], legs) if x["small"] else None
                s = reprice(x["small"], v) if v else None
                n, why = (1, "ok") if s else (0, "no narrower spread is quoted")
        if n:
            book["open"].append({"id": x["id"], "date": state["date"], "n": n, "spread": s})
        log(f"{x['id']} agent account: " + (f"sold {n} {describe(s)} for {s['credit']:.2f}" if n else why))


def reprice(s: dict, v: dict) -> dict | None:
    if v["credit"] <= 0 or v["mid"] >= 0.7 * s["width"]:
        return None
    return {**s, "mid": round(v["mid"], 3), "credit": round(v["credit"], 3), "credit_full": round(v["full"], 3),
            "risk": round((s["width"] - v["credit"]) * 100 + 2 * desk.FEE, 2)}


def night(state: dict, now: datetime, save, push, review) -> None:
    """The review agent, once per trading day. Tried every 20 minutes until 9:00 the next morning."""
    job = state["review"]
    if not job or now < datetime.fromisoformat(job["next"]):
        return
    if now.date().isoformat() > job["day"] and now.hour >= 9:
        state["review"] = None
        save(state)
        log(f"review of {job['day']} given up: the model never answered")
        return
    job["next"] = (now + timedelta(minutes=20)).isoformat()
    save(state)
    done = sum(p["result"] is not None for p in state["proposals"])
    try:
        r = review(day_report(state, job["day"]), record(state), state["notes"], job["day"], done)
    except desk_agents.AgentError as exc:
        log(f"review not done yet: {exc}")
        return
    state.update(notes=r["notes"], review=None)
    state["suggestions"] += r["proposals"]
    state["reviews"].append({"day": job["day"], "summary": r["summary"]})
    save(state)
    log(f"review of {job['day']}: {r['summary']}")
    push("Spread Desk: nightly review", r["summary"] + "".join(f"\n\nSuggested change (yours to decide): {x['change']}\nWhy: {x['evidence']}" for x in r["proposals"]))


# ---------------------------------------------------------------- the program

def status(state: dict) -> str:
    held = [f"{NAMES[k]} {t['n']} x {describe(t['spread'])}" for k, b in state["books"].items() for t in b["open"]]
    out = [record(state), "", "Open now: " + ("; ".join(held) or "nothing"), "", "The agents' notes:", desk_agents.show_notes(state["notes"])]
    out += [f"\nStopped at its 10% limit: {NAMES[k]}" for k, b in state["books"].items() if b["stopped"]]
    out += [f"\nSuggested {x['date']}: {x['change']} ({x['evidence']})" for x in state["suggestions"][-5:]]
    return "\n".join(out)


def view(state: dict, feed: dict | None, now: datetime) -> dict:
    """What the desk's own page shows."""
    feed = feed or {}
    legs = feed.get("legs") or {}
    books = []
    for k, b in state["books"].items():
        held = []
        for t in b["open"]:
            v = value(t["spread"], legs)
            held.append({"text": describe(t["spread"]), "n": t["n"], "credit": t["spread"]["credit"],
                         "pnl": round((t["spread"]["credit"] - v["mid"]) * 100 * t["n"], 2) if v else None})
        books.append({"id": k, "name": NAMES[k], "equity": round(mark(b, legs), 2), "trades": len(b["closed"]), "wins": sum(t["result"] > 0 for t in b["closed"]),
                      "drop": round(b["drop"], 4), "stopped": b["stopped"], "open": held})

    def traded(p, k):
        b = state["books"][k]
        t = next((t for t in b["closed"] + b["open"] if t["id"] == p["id"]), None)
        return {"n": t["n"], "result": t.get("result")} if t else None

    rows = [{"id": p["id"], "date": p["date"], "hour": p["hour"], "text": describe(p["spread"]), "credit": p["spread"]["credit"], "setups": p["setups"],
             "action": p["action"], "reason": p["reason"], "result": p["result"], "rules": traded(p, "rules"), "agents": traded(p, "agents")}
            for p in state["proposals"][-40:]]
    return {"asOf": now.isoformat(timespec="minutes"), "feedAsOf": feed.get("asOf"), "model": bool(desk_agents.URL), "startingCash": CASH,
            "date": state["date"], "today": state["today"], "books": books, "proposals": rows, "review": state["reviews"][-1] if state["reviews"] else None,
            "notes": [n["text"] for n in state["notes"]], "suggestions": state["suggestions"][-5:]}


def press(word: str, flag: str) -> bool:
    """Pause or resume, from the page or the command line. The running desk acts within seconds."""
    if word not in ("pause", "resume"):
        return False
    if word == "pause":
        if os.path.exists(flag + "-off"):
            os.remove(flag + "-off")
        open(flag, "w").close()
    else:
        open(flag + "-off", "w").close()
    return True


def is_paused(flag: str) -> bool:
    return os.path.exists(flag) and not os.path.exists(flag + "-off")


def resume(state: dict, flag: str) -> None:
    for b in state["books"].values():
        if b["stopped"]:
            b.update(stopped=False, high=b["equity"])
    for f in (flag, flag + "-off"):
        if os.path.exists(f):
            os.remove(f)


def main() -> int:
    path, flag = os.path.join(STATE_DIR, STATE_FILE), os.path.join(STATE_DIR, PAUSE_FILE)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "status":
        print(status(read(path, None) or fresh_state()) + ("\n\nPAUSED" if os.path.exists(flag) else ""))
        return 0
    if cmd == "check":
        import desk_feed

        return min(desk_feed.check(), 1)
    if cmd in ("pause", "resume"):
        press(cmd, flag)
        print("Paused: no new trades. Open ones run to the close." if cmd == "pause" else "Trading again within a few seconds.")
        return 0
    if cmd != "run":
        print(__doc__)
        return 2
    if os.path.exists(path) and read(path, None) is None:
        raise SystemExit(f"{path} can't be read. Not starting over on top of it; move it away to begin fresh.")
    import desk_feed
    import desk_web

    phone = notify.config()
    phone["app_url"] = desk_web.address(os.environ.get("DESK_URL"), phone["app_url"])  # tapping a message opens the desk
    state, asked, last = read(path, None) or fresh_state(), None, None

    shown: dict = {}

    def show():
        shown["view"] = view(state, read(os.path.join(STATE_DIR, "desk-feed.json"), None), clock()) | {"problem": desk_feed.problem}

    def save(s):
        write(path, s)
        show()

    def push(title, body):
        if PUSH:
            notify.push_text(title, body, phone)

    def want_legs(symbols):
        nonlocal asked
        if symbols != asked:
            write(os.path.join(STATE_DIR, "desk-legs.json"), {"symbols": symbols})
            asked = symbols

    log(f"started, PAPER only: {len(setups())} setups, two ${CASH:,.0f} accounts, agents " + (f"on ({desk_agents.MODEL})" if desk_agents.URL else "OFF (set DESK_MODEL_URL)"))
    show()
    threading.Thread(target=desk_feed.run, args=(STATE_DIR, log), daemon=True).start()
    desk_web.serve(PORT, lambda: {**shown["view"], "paused": is_paused(flag)}, lambda word: press(word, flag))
    while True:
        try:
            if os.path.exists(flag + "-off"):
                resume(state, flag)
                save(state)
                log("resumed")
            now, feed = clock(), read(os.path.join(STATE_DIR, "desk-feed.json"), None)
            key = ((feed or {}).get("asOf"), now.strftime("%H:%M"))
            if key != last:
                last = key
                step(state, feed, now, is_paused(flag), save, want_legs, push)
                want_legs(legs_wanted(state))
            show()
        except Exception as exc:  # noqa: BLE001 — one bad pass must not stop the desk
            log(f"ERROR {type(exc).__name__}: {exc}")
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
