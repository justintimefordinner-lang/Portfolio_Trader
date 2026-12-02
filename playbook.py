"""
playbook.py — the client hedge playbook, run on top of the long-dated SMH hedge.

The backtest's best run (148, FINAL_REPORT "Client hedge playbook, full edition")
kept the SMH long puts of suggest.H and added two things, both here:

  * the playbook's own hedge book: a dial with four settings (Calm, Uneasy,
    Stressed, Crisis) read from VXN, VIX, the VIX curve and the drawdown; a
    quarterly budget by setting under a 5% yearly cap and a 3% limit on premium
    at risk; QQQ and SMH puts, put spreads and crisis spreads bought in pieces
    with a skip line each; and a cash-in ladder on every hedge it owns;
  * the exposure ceiling: no new short puts while the account already acts like
    more stock than the VXN zone allows (70% under 15, 80% under 19, 95% under
    25, no ceiling above).

Pure: it reads what the dashboard's data folder already holds (the account
snapshot, the Hedge Desk's chains and VIX futures, the closed-trade files, what
the user set by hand on the Hedge page) and returns suggestions. Pacing that
cannot be read off the account (which Friday's third has been bought, when the
last Uneasy half went in, each fund's last close and its lowest close of the selloff) lives in ctx["pb"], which trader.py
keeps in /state/playbook.json.

Where this follows the dashboard's Hedge Desk rather than the backtest, so the
two never disagree on screen: the dial is read fresh on every pass (the backtest
set it on Fridays and moved it down only when three readings agreed), and the
budget is a share of today's account value.

Not here: VIX call spreads are sized and described but not priced (the data
folder carries no VIX option chain), so they arrive as a note and the paper
account does not trade them.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone

MULT = 100


def _flag(name: str, default: str = "1") -> bool:
    return (os.environ.get(name, default) or "").strip().lower() not in ("0", "false", "no", "off", "")


ON = _flag("TRADER_PLAYBOOK")          # the playbook's hedge book
CEILING_ON = _flag("TRADER_CEILING")   # the exposure ceiling on new puts

NAMES = ("Calm", "Uneasy", "Stressed", "Crisis")
# Share of the account per quarter, by setting (the backtest's $1,750 / $2,500 / $750 / $250 per $100k).
Q_BUDGET = (0.0175, 0.025, 0.0075, 0.0025)
CATCH_UP = 0.02        # Stressed, when the hedges owned are worth under 1% of the account
STRESS_GAP = 2         # Stressed: days between clips ("two clips 2-3 days apart")
STRESS_THIRD_DROP = 0.03   # Stressed: the third clip waits for QQQ down this much on the day, or a new low (see track_funds)
YEAR_CAP = 0.05        # of the account, net cost (the owner's reading: open premium plus closed net loss)
BOOK_CAP = 0.03        # most premium at risk in open hedges
BASE_TENOR = 150       # a put bought this many days out or more is the long-dated hedge, not the playbook's
CHAIN_MAX_AGE = 2 * 3600       # buys are priced only from a chain this fresh
FILE_MAX_AGE = 4 * 86400       # an older Hedge Desk file is from another market
INDEX_FUNDS = {"QQQ", "QQQM", "SMH", "SOXX", "SPY", "IWM", "DIA", "XLK"}
VIX_ROOTS = {"VIX", "VIXW"}
# (first day out, last, target, bought strike % below, sold strike % below or None, skip line as % of price, skip line $)
SHAPE = {
    ("far", "QQQ"): (60, 90, 75, 0.11, None, 0.014, None),       # Calm: 2-3 months, 10-12% below
    ("far", "SMH"): (60, 90, 75, 0.165, None, 0.028, None),      # Calm: 15-18% below
    ("farU", "QQQ"): (50, 80, 65, 0.12, None, 0.014, None),      # Uneasy: one far-out QQQ put
    ("spread", "QQQ"): (42, 56, 49, 0.01, 0.07, 0.021, None),    # Uneasy: 6-8 weeks, 1% / 7%
    ("spread", "SMH"): (42, 56, 49, 0.01, 0.10, 0.042, None),    # Uneasy: 1% / 10%
    ("crisis", "QQQ"): (42, 70, 56, 0.10, 0.20, 0.008, 16.0),    # Stressed: 6-10 weeks, 10% / 20%
    ("crisis", "SMH"): (42, 70, 56, 0.10, 0.20, 0.016, 16.0),
    ("floor", "QQQ"): (5, 16, 10, 0.04, None, 0.010, None),      # Crisis: 1-2 week floor, 3-5% below
}
KIND_WORDS = {"far": "far put", "farU": "far put", "spread": "put spread", "crisis": "crisis spread", "floor": "floor put", "vix": "VIX call spread"}


def _f(x, default: float = 0.0) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return v if v == v else default


def _pos(x) -> float | None:
    v = _f(x)
    return v if v > 0 else None


def _dte(exp: str, today: date) -> int:
    try:
        return (date.fromisoformat(str(exp)[:10]) - today).days
    except ValueError:
        return 0


def _money(n: float) -> str:
    return f"${round(n):,}"


def hedge_sym(symbol: str) -> str | None:
    """The hedge underlying a symbol stands for ("QQQ", "SMH", "VIX"), or None."""
    s = str(symbol or "").upper().lstrip("$")
    if s.endswith(".X"):
        s = s[:-2]
    if s in VIX_ROOTS:
        return "VIX"
    return s if s in INDEX_FUNDS else None


def tenor(o: dict, today: date) -> int:
    """Days from the purchase to expiry; with no purchase date, the days left."""
    opened = str(o.get("openedAt") or "")[:10]
    if opened:
        try:
            return (date.fromisoformat(str(o["expiration"])[:10]) - date.fromisoformat(opened)).days
        except ValueError:
            pass
    return _dte(o.get("expiration", ""), today)


def long_dated(o: dict, today: date) -> bool:
    """A long-dated hedge: an index-fund put held on its own, bought five months out or
    more. It is its own layer, outside the playbook's book and budget (the playbook's far
    puts are bought two to three months out). The one on suggest.H's fund is run by its
    ladder; the dashboard's Hedge Desk draws the same line."""
    return (hedge_sym(o.get("symbol")) not in (None, "VIX") and o.get("optionType") == "put" and o.get("side") == "long"
            and (o.get("kind") or "other") in ("leap-put-hedge", "other") and tenor(o, today) >= BASE_TENOR)


# ---- what the market says ----------------------------------------------------
def _age(doc: dict | None, now: datetime) -> float | None:
    as_of = ((doc or {}).get("meta") or {}).get("asOf")
    if not as_of:
        return None
    try:
        t = datetime.fromisoformat(str(as_of).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (now - t).total_seconds()


def _chain(c) -> dict | None:
    if not isinstance(c, dict) or _f(c.get("price")) <= 0:
        return None
    puts = [p for p in c.get("puts") or [] if isinstance(p, dict) and p.get("exp") and _f(p.get("strike")) > 0 and _f(p.get("ask")) > 0]
    return {"sym": c.get("sym"), "price": float(c["price"]), "prevClose": _pos(c.get("prevClose")), "puts": puts} if puts else None


def market(ctx: dict, now: datetime | None = None) -> dict:
    """VIX, VXN, the VIX futures pair, today's jump and the QQQ / SMH put chains, from
    the files the Hedge Desk reads: data/hedge-desk.json (the bridge) and
    data/hedge-desk-sensa.json (the dashboard, from Sensa Market). The newer file
    with a chain prices the buys."""
    now = now or datetime.now(timezone.utc)
    files = []
    for name in ("desk", "deskSensa"):
        doc = ctx.get(name)
        age = _age(doc, now)
        if isinstance(doc, dict) and age is not None and age <= FILE_MAX_AGE:
            files.append((age, name, doc))
    files.sort(key=lambda t: t[0])
    chains: dict = {"QQQ": None, "SMH": None}
    chain_age = None
    for age, _, doc in files:
        got = {s: _chain((doc.get("chains") or {}).get(s)) for s in ("QQQ", "SMH")}
        if any(got.values()):
            chains, chain_age = got, age
            break
    inputs = (ctx.get("vix") or {}).get("inputs") or {}
    sensa = next(((a, d) for a, n, d in files if n == "deskSensa"), None)
    levels = (sensa[1].get("levels") or {}) if sensa else {}
    vix = _pos(inputs.get("vix")) or _pos(levels.get("vix"))
    # The bridge carries VXN's last close; Sensa's reading is live, so it wins while it is fresh.
    vxn = (_pos(levels.get("vxn")) if sensa and sensa[0] <= 3600 else None) or _pos(inputs.get("vxn")) or _pos(levels.get("vxn"))
    front = nxt = None
    curve_from = None
    hand = (ctx.get("hedgeSettings") or {}).get("vx") or {}
    if _pos(hand.get("front")) and _pos(hand.get("next")):
        age = _age({"meta": {"asOf": hand.get("at")}}, now)
        if age is not None and age <= FILE_MAX_AGE:
            front, nxt, curve_from = float(hand["front"]), float(hand["next"]), "hand"
    if front is None:
        for _, name, doc in sorted(files, key=lambda t: t[1] != "desk"):   # the bridge's quoted futures first
            vx = doc.get("vx") or {}
            a, b = _pos((vx.get("front") or {}).get("price")), _pos((vx.get("next") or {}).get("price"))
            if a and b:
                front, nxt, curve_from = a, b, "futures" if name == "desk" else "options"
                break
    moves = [_f(v, None) for _, _, doc in files for v in ((doc.get("vol") or {}).get("vixChgPct"), (doc.get("vol") or {}).get("vxnChgPct"))]
    moves = [v for v in moves if v is not None]
    return {"vix": vix, "vxn": vxn, "front": front, "next": nxt, "vix3m": _pos(inputs.get("vix3m")), "curveFrom": curve_from,
            "jump": (max(moves) >= 15.0) if moves else False, "chains": chains, "chainAge": chain_age}


def read_dial(m: dict, drawdown: float | None) -> dict:
    """Each number votes for a setting (0 Calm … 3 Crisis); the dial sits at the highest
    setting at least two of them reach. Crisis also needs VXN over 35. The same reading
    as the dashboard's Hedge Desk."""
    r: dict[str, int] = {}
    if m.get("vxn"):
        v = m["vxn"]
        r["vxn"] = 0 if v < 22 else 1 if v < 25 else 2 if v <= 35 else 3
    if m.get("vix"):
        v = m["vix"]
        r["vix"] = 0 if v < 15 else 1 if v < 20 else 2 if v <= 30 else 3
    pair = (m["front"], m["next"]) if m.get("front") and m.get("next") else (m["vix"], m["vix3m"]) if m.get("vix") and m.get("vix3m") else None
    if pair:
        front, nxt = pair
        if nxt / front - 1 >= 0.03:
            r["curve"] = 0
        else:
            inverted = front / nxt - 1
            r["curve"] = 3 if inverted >= 0.08 else 2 if inverted >= 0.02 else 1
    if drawdown is not None:
        d = max(0.0, drawdown)
        r["drawdown"] = 0 if d < 0.05 else 1 if d < 0.10 else 2 if d <= 0.20 else 3
    ranks = sorted(r.values(), reverse=True)
    setting = None if not ranks else ranks[0] if len(ranks) == 1 else ranks[1]
    if setting == 3 and "vxn" in r and r["vxn"] != 3:
        setting = 2
    gap = m["vxn"] - m["vix"] if m.get("vxn") and m.get("vix") else None
    return {"setting": setting, "readings": r, "gap": gap}


# ---- the hedge book ------------------------------------------------------------
def _pair_legs(legs: list[dict], bought_above: bool) -> tuple[list[tuple[dict, dict]], list[dict]]:
    """Pair each sold leg with the nearest bought leg on the hedging side of it, per
    expiration: above it for a put spread, below it for a call spread."""
    groups: dict[str, list[dict]] = {}
    for o in legs:
        groups.setdefault(f"{hedge_sym(o['symbol'])}|{o['expiration']}", []).append(o)
    pairs, loose = [], []
    for group in groups.values():
        longs = [o for o in group if o["side"] == "long"]
        for s in (o for o in group if o["side"] == "short"):
            fit = [l for l in longs if (l["strike"] > s["strike"]) == bought_above and l["strike"] != s["strike"]]
            if not fit:
                continue
            l = min(fit, key=lambda x: abs(x["strike"] - s["strike"]))
            longs.remove(l)
            pairs.append((l, s))
        # A sold spread (the bought leg on the far side) is a trade, not a hedge: its bought leg is not a loose hedge either.
        paired = {id(s) for _, s in pairs}
        for s in (o for o in group if o["side"] == "short" and id(o) not in paired):
            other = next((l for l in longs if l["strike"] != s["strike"]), None)
            if other is not None:
                longs.remove(other)
        loose += longs
    return pairs, loose


def book(acct: dict, today: date) -> list[dict]:
    """Every index put, put spread and VIX call hedge in the account, apart from the
    long-dated puts (see long_dated)."""
    opts = [o for o in acct.get("options") or [] if hedge_sym(o.get("symbol")) is not None]
    raws: list[tuple[str, dict, dict | None, int]] = []
    fund_puts = [o for o in opts if hedge_sym(o["symbol"]) != "VIX" and o.get("optionType") == "put"]
    pairs, loose = _pair_legs([o for o in fund_puts if o.get("kind") == "put-spread"], True)
    raws += [("put-spread", l, s, int(min(l["qty"], s["qty"]))) for l, s in pairs]
    lone = [o for o in fund_puts if o["side"] == "long" and (o.get("kind") or "other") in ("leap-put-hedge", "other")]
    raws += [("put", o, None, int(o["qty"])) for o in loose + lone if not long_dated(o, today)]
    vix_calls = [o for o in opts if hedge_sym(o["symbol"]) == "VIX" and o.get("optionType") == "call"]
    pairs, loose = _pair_legs([o for o in vix_calls if o.get("kind") == "call-spread"], False)
    raws += [("vix-call-spread", l, s, int(min(l["qty"], s["qty"]))) for l, s in pairs]
    raws += [("vix-call", o, None, int(o["qty"])) for o in loose + [o for o in vix_calls if o["side"] == "long" and o.get("kind") != "call-spread"]]

    lots = []
    for typ, lg, sh, qty in raws:
        if qty < 1:
            continue
        sym = hedge_sym(lg["symbol"]) or lg["symbol"]
        cost = max(0.0, _f(lg.get("entryPerShare")) - (_f(sh.get("entryPerShare")) if sh else 0.0)) * MULT * qty
        value = max(0.0, _f(lg.get("mark")) - (_f(sh.get("mark")) if sh else 0.0)) * MULT * qty
        width = abs(_f(lg["strike"]) - _f(sh["strike"])) if sh else 0.0
        if typ == "put":
            kind = "floor" if tenor(lg, today) <= 21 else "far"
        elif typ == "put-spread":
            kind = "crisis" if width / _f(lg["strike"], 1.0) >= 0.10 else "spread"   # 10% / 20% below against 1% / 7-10%
        else:
            kind = "vix"
        strikes = f"{_f(lg['strike']):g}" + (f"-{_f(sh['strike']):g}" if sh else "")
        words = "put" if typ == "put" else "put spread" if typ == "put-spread" else "call spread" if typ == "vix-call-spread" else "call"
        lots.append({
            "key": f"{sym}|{strikes}|{lg['expiration']}", "type": typ, "kind": kind, "sym": sym, "symbol": lg["symbol"],
            "label": f"{sym} ${strikes.replace('-', '/')} {words}", "qty": qty, "strike": _f(lg["strike"]),
            "shortStrike": _f(sh["strike"]) if sh else None, "expiration": lg["expiration"], "dte": _dte(lg["expiration"], today),
            "cost": cost, "value": value, "width": width, "openedAt": lg.get("openedAt") or (sh.get("openedAt") if sh else None),
        })
    return sorted(lots, key=lambda l: (l["dte"], l["label"]))


# ---- the budget ------------------------------------------------------------------
def _is_hedge(symbol: str, option_type: str) -> bool:
    s = hedge_sym(symbol)
    return s is not None and (option_type == "call" if s == "VIX" else option_type == "put")


def spend(lots: list[dict], closed: dict, today: date, not_hedges: set[str]) -> dict:
    """What hedging has cost this quarter and this year, the owner's way: a hedge still
    open counts at the premium paid; closed hedges count at what they lost between them,
    winners netted against losers and never below zero. By when the hedge was opened."""
    year0 = f"{today.year}-01-01"
    quarter0 = f"{today.year}-{(today.month - 1) // 3 * 3 + 1:02d}-01"
    risk_y = risk_q = lost_y = lost_q = won_q = 0.0
    for l in lots:
        d = str(l.get("openedAt") or "")[:10]
        if not d or d >= year0:
            risk_y += l["cost"]
        if d >= quarter0:
            risk_q += l["cost"]

    def close(rid: str, opened: str, closed_at: str, pnl: float) -> None:
        nonlocal lost_y, lost_q, won_q
        if rid in not_hedges:
            return
        if not opened or opened >= year0:
            lost_y -= pnl
        if opened >= quarter0:
            lost_q -= pnl
        if closed_at >= quarter0:
            won_q += max(0.0, pnl)

    for c in closed.get("longs") or []:
        if not _is_hedge(c.get("symbol"), c.get("optionType")):
            continue
        if hedge_sym(c.get("symbol")) != "VIX" and tenor(c, today) >= BASE_TENOR:
            continue   # a long-dated hedge's round trip: not the playbook's
        close(f"long-{c.get('id')}", str(c.get("openedAt") or "")[:10], str(c.get("closedAt") or "")[:10], _f(c.get("realizedPnl")))
    for c in closed.get("spreads") or []:
        if c.get("isCredit") or not _is_hedge(c.get("symbol"), c.get("optionType")):
            continue
        close(f"spread-{c.get('id')}", str(c.get("openedAt") or "")[:10], str(c.get("closedAt") or "")[:10], _f(c.get("realizedPnl")))
    return {"year": risk_y + max(0.0, lost_y), "quarter": risk_q + max(0.0, lost_q), "wonQuarter": won_q}


def budget(setting: int, total: float, lots: list[dict], sp: dict) -> dict:
    total = max(0.0, total)
    book_cost = sum(l["cost"] for l in lots)
    book_value = sum(l["value"] for l in lots)
    catch_up = setting == 2 and book_value < 0.01 * total
    quarter = (CATCH_UP if catch_up else Q_BUDGET[setting]) * total
    q_room = quarter + sp["wonQuarter"] / 2 - sp["quarter"]     # half of every win goes back in
    y_room = YEAR_CAP * total - sp["year"]
    b_room = BOOK_CAP * total - book_cost
    room = max(0.0, min(q_room, y_room, b_room))
    limit = None
    if room < max(0.0, q_room) - 0.5:
        limit = "the 5% yearly cap" if y_room <= b_room else "the 3% limit on the hedge book"
    return {"quarter": quarter, "room": room, "bookCost": book_cost, "bookValue": book_value, "catchUp": catch_up, "limitedBy": limit}


# ---- the cash-in ladder ------------------------------------------------------------
def ladder(l: dict, vix: float | None, q0: int, rolls: bool) -> dict | None:
    """What the ladder sells from one hedge today: {"qty", "tag", "why", "roll"} or None.
    `q0` is the most contracts the lot has held, which the pieces are measured against;
    `rolls` is off outside the entry slots, so a roll's sale and its replacement go together."""
    qty, cost, value, days, kind = l["qty"], l["cost"], l["value"], l["dte"], l["kind"]
    mult = value / cost if cost > 0 else 0.0
    sold = max(0, q0 - qty)
    vix40 = vix is not None and vix >= 40
    # `basis`: on a roll, the dollars the replacement is sized to — the cost of what a cash-in due today would have left.
    out = lambda n, tag, why, roll=False, kept=None: {"qty": int(min(qty, n)), "tag": tag, "why": why, "roll": roll,
                                                      "basis": cost * (qty if kept is None else kept) / qty}
    if kind == "vix":
        if days <= 5:
            return out(qty, "settle", "VIX options are closed by the Friday before they settle")
        if vix40:
            return out(qty, "vix40", "VIX has reached 40")
        want = max(1, q0 // 2) if mult >= 2 else 0
        return out(want - sold, "x2", f"it is worth {mult:.1f}× its cost: half goes at 2×") if want > sold else None
    if kind == "floor":
        if vix40 or mult >= 2 or days <= 2:
            return out(qty, "floor", "VIX has reached 40" if vix40 else f"it is worth {mult:.1f}× its cost" if mult >= 2 else f"{days} days from expiry")
        return None
    if kind in ("spread", "crisis"):
        if vix40:
            return out(qty, "vix40", "VIX has reached 40")
        if l["width"] > 0 and value >= 0.8 * l["width"] * MULT * qty:
            return out(qty, "width", f"it is worth {value / (l['width'] * MULT * qty):.0%} of the most it can pay; the last fifth is not worth the wait")
        want = max(1, q0 // 2) if mult >= 2 else 0
        due = max(0, min(qty, want - sold))
        if days <= 10 and rolls and value >= cost > 0:
            return out(qty, "roll", f"it is paying with {days} days left: roll to a similar spread further out", True, qty - due)
        if due:
            return out(due, "x2", f"it is worth {mult:.1f}× its cost: half goes at 2×, the rest at 80% of its width or VIX 40")
        if days <= 1:
            return out(qty, "expiry", "it expires tomorrow")
        return None
    # A far put: 30% at 2x, 30% at 4x; the last 40% waits for VIX 40, or is rolled 30 days out.
    if vix40:
        return out(qty, "vix40", "VIX has reached 40, so the emergency clip is free to sell")
    piece = max(1, round(0.3 * q0))
    want = (piece if mult >= 2 else 0) + (piece if mult >= 4 else 0)
    due = max(0, min(qty, want - sold))
    if days <= 30 and rolls and value >= 0.1 * cost:
        return out(qty, "roll", f"{days} days to expiry and VIX has not reached 40: roll to a similar put further out", True, qty - due)
    if due:
        return out(due, "x4" if mult >= 4 else "x2", f"it is worth {mult:.1f}× its cost: 30% goes at 2×, another 30% at 4×, the last 40% waits for VIX 40")
    if days <= 1:
        return out(qty, "expiry", "it expires tomorrow")
    return None


# ---- what to buy ----------------------------------------------------------------------
def _buy_px(p: dict) -> float:
    return (p["bid"] + p["ask"]) / 2 + (p["ask"] - p["bid"]) / 3     # the playbook's limit: mid plus a third of the spread


def _sell_px(p: dict) -> float:
    return (p["bid"] + p["ask"]) / 2 - (p["ask"] - p["bid"]) / 3


def quote(kind: str, sym: str, chain: dict | None, dollars: float, today: date) -> dict | None:
    """The standard hedge of this kind, priced from the chain. None when the chain has no
    quote near the shape; "skipped" when it costs more than the skip line (never chase)."""
    spec = SHAPE.get((kind, sym))
    if not chain or not spec or dollars <= 0:
        return None
    lo, hi, target, long_otm, short_otm, skip_pct, skip_abs = spec
    spot = chain["price"]
    puts = [p for p in chain["puts"] if _f(p.get("bid")) > 0 and _f(p.get("ask")) > 0 and lo <= _dte(p["exp"], today) <= hi]
    if not puts:
        return None
    exp = min({p["exp"] for p in puts}, key=lambda e: (abs(_dte(e, today) - target), e))
    same = [p for p in puts if p["exp"] == exp]
    lg = min(same, key=lambda p: abs(p["strike"] - spot * (1 - long_otm)))
    if abs(lg["strike"] - spot * (1 - long_otm)) > 0.02 * spot:
        return None
    sh = None
    if short_otm:
        lower = [p for p in same if p["strike"] < lg["strike"]]
        if not lower:
            return None
        sh = min(lower, key=lambda p: abs(p["strike"] - spot * (1 - short_otm)))
        if abs(sh["strike"] - spot * (1 - short_otm)) > 0.02 * spot:
            return None
    long_px = round(_buy_px(lg), 2)
    short_px = round(_sell_px(sh), 2) if sh else 0.0
    per = round(long_px - short_px, 2)
    if per <= 0:
        return None
    limit = skip_pct * spot if skip_abs is None else min(skip_pct * spot, skip_abs)
    skipped = per > limit
    return {"kind": kind, "sym": sym, "exp": exp, "dte": _dte(exp, today), "strike": lg["strike"], "shortStrike": sh["strike"] if sh else None,
            "price": per, "longPrice": long_px, "shortPrice": short_px if sh else None, "limit": limit, "spot": spot,
            "skipped": skipped, "n": 0 if skipped else int(dollars // (per * MULT)), "dollars": dollars}


def track_funds(st: dict, chains: dict, day: str, setting: int | None) -> None:
    """QQQ's and SMH's last close, and each one's lowest close since the selloff began,
    in st["funds"]. A "new low" is the fund closing below its lowest close since the
    current selloff began: not a 52-week low, not a price touched during the day, and
    not the account's value. QQQ's low speaks for QQQ hedges and SMH's for SMH hedges.
    The selloff is the stretch since the dial last read Calm; a Calm reading clears the
    lows. A day's close is known the next market day: the feed's previous close, or
    (older feeds) the last price seen the day before."""
    funds = st.setdefault("funds", {})
    kept = st.pop("stressLow", None)   # QQQ's low from the release before this one: used once, as the starting low
    for sym in ("QQQ", "SMH"):
        c = chains.get(sym) or {}
        px = c.get("price")
        if not px:
            continue
        rec = funds.get(sym) or {}
        if rec.get("day") != day:
            close = c.get("prevClose") or rec.get("last")
            low = rec.get("low") or (kept if sym == "QQQ" else None)
            new = bool(close and low and close < low)
            if setting == 0:
                low, new = None, False
            elif close:
                low = min(low, close) if low else close
            rec = {"day": day, "close": close, "low": low, "newLow": new}
        rec["last"] = px
        funds[sym] = rec


def _quarter(today: date) -> str:
    return f"{today.year}Q{(today.month - 1) // 3 + 1}"


def round_buys(setting: int, m: dict, bud: dict, st: dict, today: date, lots: list[dict], gap: float | None) -> tuple[list[tuple[str, str, float]], float, float | None]:
    """The pieces this setting buys today, as (kind, fund, dollars), plus the dollars and
    skip line of the VIX call spread that goes with them. Moves the pacing in `st` on:
    Calm buys a third on each of three Fridays (more any week VIX is under 15), Uneasy
    two halves three days apart, Stressed two halves two days apart on any day, green ones
    included, and a third clip only on a 3% down day or a new low (track_funds says what
    a new low is; a fund's piece needs its own fund's), Crisis one floor put. In every
    setting nothing is bought on a day VIX or VXN is up 15%: buying on any day does not
    lift that."""
    qk = _quarter(today)
    if st.get("q") != qk:
        st["q"], st["calmRounds"] = qk, 0
    friday = today.weekday() == 4
    jump = bool(m.get("jump"))
    vix, front = m.get("vix"), m.get("front")
    gap_v = gap if gap is not None else 0.0
    smh = 0.6 if gap_v > 8 else 0.5            # 60/40 toward SMH when the fear is in tech
    vix_ok = gap_v <= 8 and front is not None
    room, per_q = bud["room"], bud["quarter"]
    buys: list[tuple[str, str, float]] = []
    vpart, vmax = 0.0, None
    if setting == 0:
        if friday and not jump and (int(st.get("calmRounds") or 0) < 3 or (vix is not None and vix < 15)):
            dollars = min(room, per_q / 3)
            if dollars > 0:
                st["calmRounds"] = int(st.get("calmRounds") or 0) + 1
                vpart, vmax = (0.15 * dollars, 1.50) if vix_ok and front < 19 else (0.0, None)
                main = dollars - vpart
                buys = [("far", "QQQ", main * (1 - smh)), ("far", "SMH", main * smh)]
    elif setting == 1:
        if friday and st.get("uneasyQ") != qk and room > 0:
            st["uneasyQ"], st["uneasyLeft"], st["uneasyLast"] = qk, [room / 2, room / 2], None
        last = st.get("uneasyLast")
        waited = last is None or _dte(today.isoformat(), date.fromisoformat(last)) >= 3
        if st.get("uneasyLeft") and not jump and waited:
            amt = min(st["uneasyLeft"].pop(0), room)
            st["uneasyLast"] = today.isoformat()
            if amt > 0:
                far = 0.30 * amt if gap_v < 8 else 0.0
                vpart, vmax = (0.15 * amt, 2.25) if gap_v < 8 and vix_ok else (0.0, None)
                rest = amt - far - vpart
                buys = ([("farU", "QQQ", far)] if far > 0 else []) + [("spread", "QQQ", rest * (1 - smh)), ("spread", "SMH", rest * smh)]
    elif setting == 2:
        # The Nov 30 2026 release: any day the crisis spread is under its skip line, up days
        # included (the same hedge costs less on a green day). Two clips at least STRESS_GAP
        # days apart; a third only on a 3%+ down day or a new low. A clip counts once it is
        # priced under its skip line (suggestions() moves stressClips on), so an over-priced
        # day uses nothing up. The release before it bought only on down days.
        funds = st.get("funds") or {}
        qqq = funds.get("QQQ") or {}
        px, prev = qqq.get("last"), qqq.get("close")
        if st.get("stressQ") != qk:
            st["stressQ"], st["stressClips"], st["stressLast"] = qk, 0, None
        clips = int(st.get("stressClips") or 0)
        last = st.get("stressLast")
        waited = last is None or _dte(today.isoformat(), date.fromisoformat(last)) >= STRESS_GAP
        down = bool(px and prev and px <= (1 - STRESS_THIRD_DROP) * prev)      # QQQ against yesterday's close
        hard = {s: down or bool((funds.get(s) or {}).get("newLow")) for s in ("QQQ", "SMH")}
        if not jump and waited and (clips < 2 or (clips == 2 and any(hard.values()))):
            piece = min(room, per_q / 2)
            if piece > 0:
                vpart, vmax = (0.15 * piece, 2.25) if vix_ok and front < 27 else (0.0, None)
                main = piece - vpart
                # The third clip buys a fund's share only when that fund's own day calls for it.
                buys = [("crisis", s, main * w) for s, w in (("QQQ", 1 - smh), ("SMH", smh)) if clips < 2 or hard[s]]
    elif setting == 3:
        if room > 0 and not any(l["kind"] == "floor" for l in lots):
            buys = [("floor", "QQQ", room)]
    return buys, vpart, vmax


def _buy_row(q: dict, n: int, setting: int, why: str) -> dict:
    spread = q["shortStrike"] is not None
    strikes = f"${q['strike']:g}/{q['shortStrike']:g} put spread" if spread else f"${q['strike']:g} put"
    legs = f"Buy the {q['strike']:g} at {q['longPrice']:.2f} and sell the {q['shortStrike']:g} at {q['shortPrice']:.2f}: a " if spread else "A "
    return {
        "key": f"hedge|{q['sym']}|{q['strike']:g}" + (f"-{q['shortStrike']:g}" if spread else "") + f"|{q['exp']}",
        "kind": "hedge", "book": "playbook", "pb": q["kind"], "symbol": q["sym"], "strike": q["strike"], "shortStrike": q["shortStrike"],
        "expiration": q["exp"], "qty": n, "price": q["price"], "longPrice": q["longPrice"], "shortPrice": q["shortPrice"], "dte": q["dte"],
        "title": f"Buy {n} × {q['sym']} {strikes} ({q['exp'][5:]}, {q['dte']}d) — playbook {KIND_WORDS[q['kind']]}",
        "detail": (f"{why} {legs}limit of {q['price']:.2f} a share (mid plus a third of the bid-ask spread), {_money(q['price'] * MULT * n)} in all, "
                   f"with {q['sym']} at {q['spot']:,.2f}. That is under the {q['limit']:.2f} skip line; above it the piece is not bought."),
        "amount": round(q["price"] * MULT * n, 2), "rule": f"playbook: {NAMES[setting]}",
    }


def _join(rows: list[dict], items: list[dict]) -> list[dict]:
    """The pass's rows plus the day's round, one order per contract: a roll's replacement
    and a piece of the round that land on the same contract become one buy."""
    out = list(rows)
    for item in items:
        same = next((r for r in out if r["kind"] == "hedge" and r["key"] == item["key"]), None)
        if same is None or item["kind"] != "hedge":
            out.append(dict(item))
            continue
        n = same["qty"] + item["qty"]
        same["title"] = same["title"].replace(f"Buy {same['qty']} ×", f"Buy {n} ×", 1)
        same["detail"] += f" {item['qty']} of the {n} are today's round."
        same["qty"], same["amount"] = n, round(same["price"] * MULT * n, 2)
    return out


def suggestions(ctx: dict, acct_id: str, acct: dict, high: float, today: date, entries: bool) -> list[dict]:
    """The playbook's sells (every pass) and buys (entry slots) for one account."""
    if not ON:
        return []
    m = ctx.get("market") or market(ctx)
    st = ctx.setdefault("pb", {}).setdefault(acct_id, {})
    total = _f((acct.get("summary") or {}).get("totalValue"))
    if total <= 0:
        return []
    hand = _pos(((ctx.get("hedgeSettings") or {}).get("highWater") or {}).get(acct_id))
    top = max(hand, total) if hand else max(high, total)
    dial = read_dial(m, (top - total) / top if top > 0 else None)
    setting = dial["setting"]
    lots = book(acct, today)
    seen = st.setdefault("lots", {})
    for k in [k for k in seen if k not in {l["key"] for l in lots}]:
        del seen[k]
    out: list[dict] = []
    chains = m["chains"]
    fresh = m.get("chainAge") is not None and m["chainAge"] <= CHAIN_MAX_AGE
    closed = (ctx.get("closed") or {}).get(acct_id) or {}
    not_hedges = set(((ctx.get("hedgeSettings") or {}).get("notHedges") or {}).get(acct_id) or [])
    bud = budget(setting, total, lots, spend(lots, closed, today, not_hedges)) if setting is not None else None

    # 1. The cash-in ladder. A roll sells the hedge and, short of Crisis, buys a similar one
    #    further out with the dollars it cost; the budget pays only what the sale did not cover.
    for l in lots:
        q0 = max(int((seen.get(l["key"]) or {}).get("q0") or 0), l["qty"])
        seen[l["key"]] = {"q0": q0}
        act = ladder(l, m.get("vix"), q0, rolls=entries and fresh)   # no roll without a chain to price its other half
        if not act or act["qty"] < 1:
            continue
        each = l["value"] / (MULT * l["qty"])
        out.append({
            "key": f"hedge-close|{l['key']}|{act['tag']}", "kind": "hedge-close", "book": "playbook", "symbol": l["symbol"], "strike": l["strike"],
            "shortStrike": l["shortStrike"], "expiration": l["expiration"], "qty": act["qty"], "price": round(each, 2),
            "title": f"Sell {act['qty']} × {l['label']} ({l['expiration'][5:]}) — playbook hedge",
            "detail": f"Cash-in ladder: {act['why']}. Sell {act['qty']} of {l['qty']} near {each:.2f} for {_money(each * MULT * act['qty'])}.",
            "amount": round(each * MULT * act["qty"], 2), "rule": "playbook: cash-in ladder",
        })
        if act["roll"] and setting is not None and setting < 3 and l["kind"] != "vix" and fresh and bud:
            proceeds = each * MULT * act["qty"]
            q = quote(l["kind"], l["sym"], chains.get(l["sym"]), min(act["basis"], proceeds + bud["room"]), today) if act["basis"] > 0 else None
            if q and not q["skipped"] and q["n"] >= 1:
                out.append(_buy_row(q, q["n"], setting, f"The roll's other half, sized to the {_money(act['basis'])} the old hedge cost."))

    day = today.isoformat()
    if fresh:
        track_funds(st, chains, day, setting)

    if not entries or setting is None or bud is None:
        st["dial"] = setting
        return out

    # 2. Today's round, built once a day and repeated on the day's later slots so it stands.
    plan = st.get("plan") or {}
    if plan.get("day") == day:
        return _join(out, plan.get("items") or [])
    if not fresh:
        st["dial"] = setting
        return out          # no chain to price from: try again at the next slot
    buys, vpart, vmax = round_buys(setting, m, bud, st, today, lots, dial["gap"])
    items: list[dict] = []
    why = f"The dial reads {NAMES[setting]}; this quarter's budget has {_money(bud['room'])} left" + (f" (held by {bud['limitedBy']})" if bud["limitedBy"] else "") + "."
    for kind, sym, dollars in buys:
        q = quote(kind, sym, chains.get(sym), dollars, today)
        # The budget is the only limit: like the backtest, a hedge is bought ahead of the day's
        # new puts, which are then sized with what is left.
        if not q or q["skipped"] or q["n"] < 1:
            continue
        items.append(_buy_row(q, q["n"], setting, why))
    if vpart > 0 and vmax:
        items.append({
            "key": f"note|pb-vix|{day}", "kind": "note", "book": "playbook", "symbol": "VIX",
            "title": f"VIX call spread: {_money(vpart)} of this round",
            "detail": (f"{why} 15% of the piece goes to a VIX call spread 6–10 weeks out: buy the call about 20% above the VIX future "
                       f"({m['front']:.1f}), sell the one 10 points higher, and skip it above ${vmax:.2f} a share. Not priced here: "
                       f"the data folder carries no VIX option chain."),
            "amount": round(vpart, 2), "rule": f"playbook: {NAMES[setting]}",
        })
    if setting == 2 and any(i["kind"] == "hedge" for i in items):
        st["stressClips"], st["stressLast"] = int(st.get("stressClips") or 0) + 1, day   # a clip is used once it is priced under its skip line
    st["plan"] = {"day": day, "items": items}
    st["dial"] = setting
    return _join(out, items)


# ---- the exposure ceiling ----------------------------------------------------------------
def real_exposure(acct: dict, cash_equivalents: set[str]) -> float:
    """What the account acts like in stock terms: shares, plus the sold puts and long
    calls at their delta, less the calls sold against shares. Hedges are not netted off."""
    total = sum(_f(e.get("qty")) * _f(e.get("price")) for e in acct.get("equities") or [] if e.get("symbol") not in cash_equivalents)
    for o in acct.get("options") or []:
        if hedge_sym(o.get("symbol")) == "VIX":
            continue
        spot = _pos(o.get("underlyingPrice")) or _f(o.get("strike"))
        d = abs(_f(o.get("delta")))
        delta = lambda fallback: min(1.0, d) if d > 0.005 else fallback
        kind, side = o.get("kind"), o.get("side")
        if kind == "csp" and side == "short":
            total += delta(0.3) * spot * MULT * _f(o.get("qty"))
        elif kind == "leap-call" and side == "long":
            total += delta(0.75) * spot * MULT * _f(o.get("qty"))
        elif kind == "covered-call" and side == "short":
            total -= delta(0.3) * spot * MULT * _f(o.get("qty"))
    return total


def ceiling(vxn: float | None) -> float:
    """The most real exposure, as a share of the account, by VXN zone. No reading: no ceiling."""
    if not vxn or vxn <= 0:
        return 1.0
    return 0.70 if vxn < 15 else 0.80 if vxn < 19 else 0.95 if vxn < 25 else 1.0
