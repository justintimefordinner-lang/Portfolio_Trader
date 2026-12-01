"""
paper.py — the "Auto Trader" paper account: the rules, traded for real-looking
money that isn't real.

A manual account (the dashboard's hand-tracked kind, priced by the bridge every
cycle) named Auto Trader is created in data/manual_positions.json with
PAPER_CASH (default $400,000). Every pass the trader applies the same rules it
applies to the live account, but to this one, and books the trades itself:

  * new CSP   → a short put row; cash drops by the collateral (the dashboard's
                manual model carries a short put as collateral + P/L, so the
                premium collected shows there, not in cash; the dashboard's
                uncommitted cash adds it back, and so does the sizing here)
  * close 50% → the row goes; cash gets the collateral back plus the realized
                credit − cost; a round-trip is written to data/manual/csp-closed.json
  * covered call → a short call row (its premium shows as P/L until it ends)
  * expiry    → settled on the first pass after: an in-the-money put is assigned
                (100 shares per contract at strike − premium, cash gets the
                premium); an out-of-the-money one expires (cash gets collateral +
                premium); an in-the-money call is called away at the strike;
                each writes the matching closed record

  * hedges    -> the long-dated SMH puts and the playbook's puts are long put rows paid
                for from cash; a playbook put spread is two rows sharing a pair id,
                paid for at its debit, sold or settled as one position; each sale
                writes data/manual/leaps-closed.json or spreads-closed.json

  * LEAPS     -> one long call per 100 assigned shares (suggest.py step 1e), paid for from
                cash plus the VIX margin allowance; sold when the shares are gone or it is
                within 90 days. `paper.py leaps-book` books ones dated in the past.

So the account's value, open P/L, realized P/L and history all appear in the
dashboard like any other account, filtered to Auto Trader. The dashboard's
Trader page shows the trade log (data/trader-paper.json). Nothing here touches
a broker.

Entries follow the live account's timing (the entry window, or Run now) and
happen at most once a day; closes and expiries are checked every pass.
"""
from __future__ import annotations

import json
import os
import time
from datetime import date, datetime, timezone

import suggest

PAPER_ID = "manual-auto-trader"
LABEL = os.environ.get("PAPER_LABEL", "Auto Trader")
CASH = float(os.environ.get("PAPER_CASH", "400000"))
ENABLED = (os.environ.get("TRADER_PAPER", "1") or "").strip().lower() not in ("0", "false", "no", "off", "")
MANUAL_FILE = "manual_positions.json"
MANUAL_SNAPSHOT = os.path.join("manual", "snapshot.json")
MANUAL_DIR = "manual"
LOG_FILE = "trader-paper.json"
KEEP = 500
MULT = 100


def _read(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def _write(path: str, payload) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)


def _new_id() -> str:
    return f"{int(time.time() * 1000):x}-{os.urandom(3).hex()}"


def _r2(n: float) -> float:
    return round(n * 100) / 100


def _r4(n: float) -> float:
    return round(n * 10_000) / 10_000


def _days(opened: str | None, closed: str) -> int:
    try:
        d = (date.fromisoformat(closed) - date.fromisoformat(opened or closed)).days
    except ValueError:
        d = 1
    return max(1, d)


# ---- the manual file --------------------------------------------------------------
def ensure_account(data_dir: str) -> dict:
    """The Auto Trader account in data/manual_positions.json, created on first use."""
    path = os.path.join(data_dir, MANUAL_FILE)
    doc = _read(path, None) or {"version": 1, "accounts": []}
    if not isinstance(doc.get("accounts"), list):
        doc["accounts"] = []
    acct = next((a for a in doc["accounts"] if a.get("id") == PAPER_ID), None)
    if acct is None:
        acct = {"id": PAPER_ID, "label": LABEL, "cash": CASH, "positions": [], "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "paper": True}
        doc["accounts"].append(acct)
        _write(path, doc)
    return acct


def save_account(data_dir: str, acct: dict) -> None:
    """Write the account back, re-reading the file so other accounts' edits made meanwhile survive."""
    path = os.path.join(data_dir, MANUAL_FILE)
    doc = _read(path, None) or {"version": 1, "accounts": []}
    acct["updatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    acct["cash"] = _r2(acct["cash"])
    accounts = [a for a in doc.get("accounts", []) if a.get("id") != PAPER_ID]
    accounts.append(acct)
    _write(path, {"version": 1, "accounts": accounts})


def snapshot_account(data_dir: str) -> dict | None:
    """The bridge's priced view of the account (None before its first cycle)."""
    doc = _read(os.path.join(data_dir, MANUAL_SNAPSHOT), None) or {}
    return (doc.get("data") or {}).get(PAPER_ID)


def _synthetic(acct: dict) -> dict:
    """What the account looks like before the bridge has priced it: cash only."""
    return {"summary": {"totalValue": acct["cash"], "equityValue": 0, "cryptoValue": 0, "cash": acct["cash"]},
            "equities": [], "options": [], "valueHistory": []}


def credits(acct: dict) -> float:
    """Premium collected on the open short options. In the manual model it lives in
    the options' P/L, not in `cash`; at a broker it is cash, and the backtest spent it."""
    return sum(p["premium"] * MULT * p["qty"] for p in acct["positions"] if p.get("type") == "option" and p.get("side") == "short" and not p.get("pair"))


def capacity(acct: dict, snap_acct: dict | None, vix: float | None, sz: dict | None = None) -> dict:
    """Free cash the way the dashboard and the backtest count it: cash beyond the
    collateral, plus the premiums collected (the dashboard's uncommitted cash).
    `sz` is suggest.sizing() for this account: the VIX margin toggle, the VIX cash
    reserve toggle and any extra margin, the same as every other account."""
    sz = sz or {"vixMargin": True, "vixCash": False, "extraMargin": 0.0}
    total = float(((snap_acct or {}).get("summary") or {}).get("totalValue") or acct["cash"])
    margin = suggest.vix_margin(vix if sz["vixMargin"] else None)
    extra = sz["extraMargin"]
    collateral = sum(p["strike"] * MULT * p["qty"] for p in acct["positions"] if p.get("type") == "option" and p.get("side") == "short" and p.get("optionType") == "put" and not p.get("pair"))
    free = float(acct["cash"]) + credits(acct) + margin * total + extra
    if sz["vixCash"]:
        free = max(0.0, free - suggest.vix_reserve(vix) * total)
    return {"totalValue": total, "margin": margin, "extraMargin": extra, "buyingPower": total * (1 + margin) + extra,
            "freeCash": free, "putObligations": collateral}


# ---- closed records, in the dashboard's shapes ------------------------------------
def _append_closed(data_dir: str, file: str, rec: dict) -> None:
    path = os.path.join(data_dir, MANUAL_DIR, file)
    doc = _read(path, None)
    if not doc or not isinstance(doc.get("closed"), list):
        doc = {"meta": {"generatedAt": "", "source": "manual", "note": "Closed by the Auto Trader paper account"}, "closed": []}
    doc["closed"].append(rec)
    doc["meta"]["generatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _write(path, doc)


def _closed_csp(data_dir: str, o: dict, close_price: float, closed_at: str, outcome: str) -> dict:
    credit = o["premium"] * MULT * o["qty"]
    cost = close_price * MULT * o["qty"]
    collateral = o["strike"] * MULT * o["qty"]
    days = _days(o.get("openedAt"), closed_at)
    realized = 0.0 if outcome == "assigned" else credit - cost
    roc = 0.0 if outcome == "assigned" or not collateral else realized / collateral
    rec = {"id": f"manual:{o['id']}", "symbol": o["symbol"], "name": f"{o['symbol']} · {LABEL}", "accountId": PAPER_ID,
           "strike": o["strike"], "expiration": o["expiration"], "openedAt": o.get("openedAt") or closed_at, "closedAt": closed_at,
           "contracts": o["qty"], "creditPerShare": _r2(o["premium"]), "creditReceived": _r2(credit), "costToClose": _r2(cost),
           "realizedPnl": _r2(realized), "outcome": outcome, "daysHeld": days, "collateral": _r2(collateral),
           "returnOnCollateral": _r4(roc), "annualized": _r4(roc * 365 / days)}
    _append_closed(data_dir, "csp-closed.json", rec)
    return rec


def _closed_call(data_dir: str, o: dict, close_price: float, closed_at: str, outcome: str) -> dict:
    credit = o["premium"] * MULT * o["qty"]
    cost = 0.0 if outcome in ("expired", "assigned") else close_price * MULT * o["qty"]
    notional = o["strike"] * MULT * o["qty"]
    days = _days(o.get("openedAt"), closed_at)
    realized = credit - cost
    ret = realized / notional if notional else 0.0
    rec = {"id": f"manual:{o['id']}", "symbol": o["symbol"], "name": f"{o['symbol']} · {LABEL}", "accountId": PAPER_ID,
           "strike": o["strike"], "expiration": o["expiration"], "openedAt": o.get("openedAt") or closed_at, "closedAt": closed_at,
           "contracts": o["qty"], "creditPerShare": _r2(o["premium"]), "creditReceived": _r2(credit), "costToClose": _r2(cost),
           "realizedPnl": _r2(realized), "outcome": "expired" if outcome == "assigned" else outcome, "daysHeld": days,
           "returnOnNotional": _r4(ret), "annualized": _r4(ret * 365 / days)}
    _append_closed(data_dir, "covered-closed.json", rec)
    return rec


def _closed_long(data_dir: str, o: dict, close_price: float, closed_at: str, outcome: str, qty: int | None = None) -> dict:
    """A long option round-trip -> leaps-closed.json (the dashboard's file for any long option).
    `qty` books part of the lot (a ladder's piece); the record then gets an id of its own."""
    part = qty is not None and qty < o["qty"]
    o = {**o, "qty": qty, "id": f"{o['id']}-{_new_id()[-6:]}"} if part else o
    cost = o["premium"] * MULT * o["qty"]
    proceeds = close_price * MULT * o["qty"]
    days = _days(o.get("openedAt"), closed_at)
    realized = proceeds - cost
    ret = realized / cost if cost else 0.0
    rec = {"id": f"manual:{o['id']}", "symbol": o["symbol"], "name": f"{o['symbol']} · {LABEL}", "accountId": PAPER_ID,
           "optionType": o["optionType"], "strike": o["strike"], "expiration": o["expiration"], "openedAt": o.get("openedAt") or closed_at, "closedAt": closed_at,
           "contracts": o["qty"], "entryPerShare": _r2(o["premium"]), "costBasis": _r2(cost), "proceeds": _r2(proceeds),
           "realizedPnl": _r2(realized), "outcome": outcome, "daysHeld": days, "returnPct": _r4(ret), "annualized": _r4(ret * 365 / days)}
    _append_closed(data_dir, "leaps-closed.json", rec)
    return rec


def _closed_spread(data_dir: str, lg: dict, sh: dict, qty: int, close_per_share: float, closed_at: str, outcome: str) -> dict:
    """A bought spread's round-trip -> spreads-closed.json, in the dashboard's shape."""
    debit = (lg["premium"] - sh["premium"]) * MULT * qty
    back = close_per_share * MULT * qty
    days = _days(lg.get("openedAt"), closed_at)
    realized = back - debit
    ret = realized / debit if debit > 0 else 0.0
    rec = {"id": f"manual:{lg['id']}-{_new_id()[-6:]}", "symbol": lg["symbol"], "name": f"{lg['symbol']} · {LABEL}", "accountId": PAPER_ID,
           "optionType": lg["optionType"], "shortStrike": sh["strike"], "longStrike": lg["strike"], "width": _r2(abs(lg["strike"] - sh["strike"])),
           "expiration": lg["expiration"], "openedAt": lg.get("openedAt") or closed_at, "closedAt": closed_at, "contracts": qty, "isCredit": False,
           "netCreditPerShare": _r2(sh["premium"] - lg["premium"]), "netOpen": _r2(-debit), "netClose": _r2(back), "realizedPnl": _r2(realized),
           "maxRisk": _r2(debit), "outcome": outcome, "daysHeld": days, "returnOnRisk": _r4(ret), "annualized": _r4(ret * 365 / days)}
    _append_closed(data_dir, "spreads-closed.json", rec)
    return rec


def _closed_stock(data_dir: str, s: dict, shares: int, price: float, closed_at: str) -> dict:
    cost = s["avgCost"] * shares
    proceeds = price * shares
    realized = proceeds - cost
    days = _days(s.get("openedAt"), closed_at)
    ret = realized / cost if cost else 0.0
    rec = {"id": f"manual:{s['id']}:{closed_at}", "symbol": s["symbol"], "name": f"{s['symbol']} · {LABEL}", "accountId": PAPER_ID,
           "side": "long", "shares": shares, "avgOpen": _r4(s["avgCost"]), "avgClose": _r4(price), "costBasis": _r2(cost), "proceeds": _r2(proceeds),
           "realizedPnl": _r2(realized), "outcome": "closed_profit" if realized >= 0 else "closed_loss",
           "openedAt": s.get("openedAt") or closed_at, "closedAt": closed_at, "daysHeld": days, "returnPct": _r4(ret), "annualized": _r4(ret * 365 / days)}
    _append_closed(data_dir, "stocks-closed.json", rec)
    return rec


# ---- settlement and trades ---------------------------------------------------------
def _underlying(snap_acct: dict | None, o: dict) -> float | None:
    """The underlying's price for a manual option row, from the bridge's priced view."""
    want = f"{PAPER_ID}:{o['id']}"
    for row in (snap_acct or {}).get("options") or []:
        if row.get("id") == want and row.get("underlyingPrice") is not None:
            return float(row["underlyingPrice"])
    for e in (snap_acct or {}).get("equities") or []:
        if e.get("symbol") == o["symbol"] and e.get("price"):
            return float(e["price"])
    return None


def _entry(kind: str, text: str, amount: float | None, when: str, **extra) -> dict:
    return {"at": when, "kind": kind, "text": text, "amount": None if amount is None else _r2(amount), **extra}


def settle_expired(data_dir: str, acct: dict, snap_acct: dict | None, today: date, when: str) -> list[dict]:
    """Options past expiry: assign, call away or expire, using the last underlying price the bridge saw."""
    out: list[dict] = []
    keep: list[dict] = []
    stocks = [p for p in acct["positions"] if p.get("type") == "stock"]
    # A bought put spread (the playbook's) settles as one position: worth how far the price
    # is under the bought strike, up to the width. Its sold leg is never assigned on its own.
    pairs: dict[str, list[dict]] = {}
    for p in acct["positions"]:
        if p.get("type") == "option" and p.get("pair"):
            pairs.setdefault(p["pair"], []).append(p)
    settled: set[int] = set()
    for legs in pairs.values():
        lg = next((x for x in legs if x["side"] == "long"), None)
        sh = next((x for x in legs if x["side"] == "short"), None)
        if not lg or not sh or lg.get("expiration", "9999") >= today.isoformat():
            continue
        px = _underlying(snap_acct, lg)
        if px is None:
            px = _underlying(snap_acct, sh)
        if px is None:
            continue  # no price yet: settle on a later pass
        qty = int(min(lg["qty"], sh["qty"]))
        each = max(0.0, min(lg["strike"] - px, lg["strike"] - sh["strike"]))
        proceeds = each * MULT * qty
        debit = (lg["premium"] - sh["premium"]) * MULT * qty
        acct["cash"] += proceeds
        _closed_spread(data_dir, lg, sh, qty, each, lg["expiration"], "expired" if proceeds <= 0 else ("closed_profit" if proceeds >= debit else "closed_loss"))
        out.append(_entry("expired", f"{lg['symbol']} ${lg['strike']:g}/{sh['strike']:g} put spread expired at {px:.2f}: {'+' if proceeds else ''}{proceeds:,.0f}", proceeds - debit, when, symbol=lg["symbol"], book="playbook"))
        settled.update((id(lg), id(sh)))
    for p in acct["positions"]:
        if id(p) in settled:
            continue
        if p.get("type") != "option" or p.get("pair") or p.get("expiration", "9999") >= today.isoformat():
            keep.append(p)
            continue
        px = _underlying(snap_acct, p)
        if px is None:
            keep.append(p)  # no price yet: settle on a later pass
            continue
        exp = p["expiration"]
        if p["side"] == "short" and p["optionType"] == "put":
            if px < p["strike"]:
                basis = _r2(p["strike"] - p["premium"])
                shares = {"id": _new_id(), "type": "stock", "symbol": p["symbol"], "qty": MULT * p["qty"], "avgCost": basis, "openedAt": exp}
                keep.append(shares)
                stocks.append(shares)
                acct["cash"] += p["premium"] * MULT * p["qty"]
                _closed_csp(data_dir, p, p["strike"] - px, exp, "assigned")
                out.append(_entry("assigned", f"{p['symbol']} ${p['strike']:g} put assigned at {px:.2f}: {MULT * p['qty']} shares at {basis:.2f}", -basis * MULT * p["qty"], when, symbol=p["symbol"]))
            else:
                acct["cash"] += (p["strike"] + p["premium"]) * MULT * p["qty"]
                _closed_csp(data_dir, p, 0.0, exp, "expired")
                out.append(_entry("expired", f"{p['symbol']} ${p['strike']:g} put expired worthless at {px:.2f}: +{p['premium'] * MULT * p['qty']:,.0f}", p["premium"] * MULT * p["qty"], when, symbol=p["symbol"]))
        elif p["side"] == "short" and p["optionType"] == "call":
            if px > p["strike"]:
                to_sell = MULT * p["qty"]
                for s in stocks:
                    if to_sell <= 0:
                        break
                    if s["symbol"] != p["symbol"] or s["qty"] <= 0:
                        continue
                    n = min(s["qty"], to_sell)
                    _closed_stock(data_dir, s, n, p["strike"], exp)
                    s["qty"] -= n
                    to_sell -= n
                    acct["cash"] += p["strike"] * n
                acct["cash"] += p["premium"] * MULT * p["qty"]
                _closed_call(data_dir, p, 0.0, exp, "assigned")
                out.append(_entry("called", f"{p['symbol']} called away at ${p['strike']:g} (price {px:.2f}): +{p['premium'] * MULT * p['qty']:,.0f} premium", p["strike"] * MULT * p["qty"], when, symbol=p["symbol"]))
            else:
                acct["cash"] += p["premium"] * MULT * p["qty"]
                _closed_call(data_dir, p, 0.0, exp, "expired")
                out.append(_entry("expired", f"{p['symbol']} ${p['strike']:g} call expired worthless at {px:.2f}: +{p['premium'] * MULT * p['qty']:,.0f}", p["premium"] * MULT * p["qty"], when, symbol=p["symbol"]))
        elif p["side"] == "long":
            # A long option past expiry: worth its intrinsic value, else nothing (the hedge
            # rule closes 60 days out, so this is a backstop for a lot the view never priced).
            intrinsic = max(0.0, (p["strike"] - px) if p["optionType"] == "put" else (px - p["strike"]))
            proceeds = intrinsic * MULT * p["qty"]
            acct["cash"] += proceeds
            _closed_long(data_dir, p, intrinsic, exp, "expired" if proceeds <= 0 else ("closed_profit" if proceeds >= p["premium"] * MULT * p["qty"] else "closed_loss"))
            out.append(_entry("expired", f"{p['symbol']} ${p['strike']:g} {p['optionType']} (long) expired at {px:.2f}: {'+' if proceeds else ''}{proceeds:,.0f}", proceeds - p["premium"] * MULT * p["qty"], when, symbol=p["symbol"]))
        else:
            keep.append(p)  # anything else: leave it to the Settings page
    acct["positions"] = [p for p in keep if not (p.get("type") == "stock" and p.get("qty", 0) <= 0)]
    return out


def _find_put(acct: dict, s: dict) -> dict | None:
    for p in acct["positions"]:
        if p.get("type") == "option" and not p.get("pair") and p["side"] == "short" and p["optionType"] == "put" and p["symbol"] == s["symbol"] \
                and abs(float(p["strike"]) - float(s["strike"])) < 1e-6 and p["expiration"] == s["expiration"]:
            return p
    return None


def _find_long_put(acct: dict, s: dict, lone: bool = False) -> dict | None:
    """The long put a suggestion names. `lone` leaves out a spread's bought leg."""
    for p in acct["positions"]:
        if p.get("type") == "option" and p["side"] == "long" and p["optionType"] == "put" and p["symbol"] == s["symbol"] \
                and abs(float(p["strike"]) - float(s["strike"])) < 1e-6 and p["expiration"] == s["expiration"] and not (lone and p.get("pair")):
            return p
    return None


def _find_long_call(acct: dict, symbol: str, s: dict | None = None) -> dict | None:
    """A long call on the name (a LEAPS); with `s`, the one at that strike and expiration."""
    for p in acct["positions"]:
        if p.get("type") == "option" and not p.get("pair") and p["side"] == "long" and p["optionType"] == "call" and p["symbol"] == symbol \
                and (s is None or (abs(float(p["strike"]) - float(s["strike"])) < 1e-6 and p["expiration"] == s["expiration"])):
            return p
    return None


def _find_pair(acct: dict, s: dict) -> tuple[dict | None, dict | None]:
    """Both legs of the bought put spread a suggestion names."""
    for lg in acct["positions"]:
        if lg.get("type") == "option" and lg.get("pair") and lg["side"] == "long" and lg["symbol"] == s["symbol"] \
                and abs(float(lg["strike"]) - float(s["strike"])) < 1e-6 and lg["expiration"] == s["expiration"]:
            sh = next((x for x in acct["positions"] if x.get("pair") == lg["pair"] and x["side"] == "short"
                       and abs(float(x["strike"]) - float(s["shortStrike"])) < 1e-6), None)
            if sh is not None:
                return lg, sh
    return None, None


def apply(data_dir: str, acct: dict, suggestions: list[dict], today: date, when: str, traded_today: set[str] | None = None) -> list[dict]:
    """Book each suggestion as a trade in the paper account. With hourly entry
    slots, a name gets at most one new put a day (the backtest added daily)."""
    out: list[dict] = []
    traded_today = traded_today if traded_today is not None else set()
    for s in suggestions:
        k = s["kind"]
        if k == "csp":
            if _find_put(acct, s) or s["symbol"] in traded_today:
                continue  # already on (the bridge's view lagged a pass), or sold one earlier today
            traded_today.add(s["symbol"])
            collateral = s["strike"] * MULT * s["qty"]
            if collateral > acct["cash"] + credits(acct):
                continue  # the premiums collected count as spendable, as at a broker; cash may dip below zero by at most that much
            acct["positions"].append({"id": _new_id(), "type": "option", "symbol": s["symbol"], "optionType": "put", "side": "short",
                                      "qty": s["qty"], "strike": s["strike"], "expiration": s["expiration"], "premium": s["price"], "openedAt": today.isoformat()})
            acct["cash"] -= collateral
            out.append(_entry("csp", f"Sold {s['qty']} × {s['symbol']} ${s['strike']:g} put ({s['expiration']}) at {s['price']:.2f}", s["price"] * MULT * s["qty"], when, symbol=s["symbol"], rule=s.get("rule")))
        elif k == "close":
            p = _find_put(acct, s)
            if not p:
                continue
            price = float(s["price"])
            realized = (p["premium"] - price) * MULT * p["qty"]
            acct["cash"] += p["strike"] * MULT * p["qty"] + realized
            _closed_csp(data_dir, p, price, today.isoformat(), "closed_profit" if realized >= 0 else "closed_loss")
            acct["positions"] = [x for x in acct["positions"] if x is not p]
            out.append(_entry("close", f"Bought back {p['qty']} × {p['symbol']} ${p['strike']:g} put at {price:.2f}: {'+' if realized >= 0 else '−'}{abs(realized):,.0f}", realized, when, symbol=p["symbol"], rule=s.get("rule")))
        elif k == "cc-close":
            p = next((x for x in acct["positions"] if x.get("type") == "option" and not x.get("pair") and x["side"] == "short" and x["optionType"] == "call"
                      and x["symbol"] == s["symbol"] and abs(float(x["strike"]) - float(s["strike"])) < 1e-6 and x["expiration"] == s["expiration"]), None)
            if not p:
                continue  # already bought back (the bridge's view lagged a pass)
            price = float(s["price"])
            realized = (p["premium"] - price) * MULT * p["qty"]
            acct["cash"] += realized   # a call's credit reaches cash when it ends, as at expiry
            _closed_call(data_dir, p, price, today.isoformat(), "closed_profit" if realized >= 0 else "closed_loss")
            acct["positions"] = [x for x in acct["positions"] if x is not p]
            out.append(_entry("cc-close", f"Bought back {p['qty']} × {p['symbol']} ${p['strike']:g} call at {price:.2f}: {'+' if realized >= 0 else '−'}{abs(realized):,.0f}", realized, when, symbol=p["symbol"], rule=s.get("rule")))
        elif k == "cc":
            if any(p.get("type") == "option" and p["side"] == "short" and p["optionType"] == "call" and p["symbol"] == s["symbol"] for p in acct["positions"]):
                continue
            exp = s.get("expiration") or (date.fromordinal(today.toordinal() + int(s.get("dte") or 14))).isoformat()
            acct["positions"].append({"id": _new_id(), "type": "option", "symbol": s["symbol"], "optionType": "call", "side": "short",
                                      "qty": s["qty"], "strike": s["strike"], "expiration": exp, "premium": s["price"], "openedAt": today.isoformat()})
            out.append(_entry("cc", f"Sold {s['qty']} × {s['symbol']} ${s['strike']:g} call ({exp}) at {s['price']:.2f}", s["price"] * MULT * s["qty"], when, symbol=s["symbol"], rule=s.get("rule")))
        elif k == "leaps":
            if _find_long_call(acct, s["symbol"]):
                continue  # already bought (the bridge's view lagged a pass)
            cost = float(s["price"]) * MULT * s["qty"]
            acct["positions"].append({"id": _new_id(), "type": "option", "symbol": s["symbol"], "optionType": "call", "side": "long",
                                      "qty": s["qty"], "strike": s["strike"], "expiration": s["expiration"], "premium": float(s["price"]), "openedAt": today.isoformat()})
            acct["cash"] -= cost   # sized by the rule against free cash, which includes the VIX margin allowance: cash may go below zero
            out.append(_entry("leaps", f"Bought {s['qty']} × {s['symbol']} ${s['strike']:g} call ({s['expiration']}) at {float(s['price']):.2f} — LEAPS on shares", -cost, when,
                              symbol=s["symbol"], rule=s.get("rule")))
        elif k == "leaps-close":
            p = _find_long_call(acct, s["symbol"], s)
            if not p:
                continue
            price = float(s["price"])
            proceeds = price * MULT * p["qty"]
            realized = proceeds - p["premium"] * MULT * p["qty"]
            _closed_long(data_dir, p, price, today.isoformat(), "closed_profit" if realized >= 0 else "closed_loss")
            acct["cash"] += proceeds
            acct["positions"] = [x for x in acct["positions"] if x is not p]
            out.append(_entry("leaps-close", f"Sold {p['qty']} × {p['symbol']} ${p['strike']:g} call at {price:.2f} — LEAPS, {s.get('reason') or 'rule'}: {'+' if realized >= 0 else '−'}{abs(realized):,.0f}",
                              realized, when, symbol=p["symbol"], rule=s.get("rule")))
        elif k == "hedge":
            # The long-dated hedge buys once a day; each of the playbook's pieces once (by its key).
            pb = s.get("book") == "playbook"
            token = f"pb|{s['key']}" if pb else "hedge"
            if token in traded_today or (not pb and _find_long_put(acct, s)):
                continue  # already bought today; or the lot is already on (the bridge's view lagged a pass)
            cost = float(s["price"]) * MULT * s["qty"]
            if not pb and cost > acct["cash"] + credits(acct):
                continue  # the playbook's pieces are bounded by its budget instead: cash may dip, and the next puts are sized with less
            traded_today.add(token)
            base = {"type": "option", "symbol": s["symbol"], "optionType": "put", "qty": s["qty"], "expiration": s["expiration"],
                    "openedAt": today.isoformat(), **({"book": "playbook"} if pb else {})}
            spread = s.get("shortStrike") is not None
            what = f"${s['strike']:g}/{s['shortStrike']:g} put spread" if spread else f"${s['strike']:g} put"
            # A playbook contract already on the book (bought on an earlier day) takes the new
            # contracts into the same rows at the average price, so each contract stays one position.
            held = [x for x in (_find_pair(acct, s) if spread else (_find_long_put(acct, s, lone=True),)) if x is not None] if pb else []
            added = len(held) == (2 if spread else 1) and all(x.get("book") == "playbook" for x in held)
            if added:
                for leg, px in zip(held, (float(s["longPrice"]), float(s["shortPrice"])) if spread else (float(s["price"]),)):
                    leg["premium"] = _r4((leg["premium"] * leg["qty"] + px * s["qty"]) / (leg["qty"] + s["qty"]))
                    leg["qty"] += s["qty"]
                rows = held
            elif spread:
                # A put spread: two rows that share a pair id. The bridge prices them as one vertical.
                pair = _new_id()
                rows = [{**base, "id": _new_id(), "side": "long", "strike": s["strike"], "premium": float(s["longPrice"]), "pair": pair},
                        {**base, "id": _new_id(), "side": "short", "strike": s["shortStrike"], "premium": float(s["shortPrice"]), "pair": pair}]
                acct["positions"] += rows
            else:
                rows = [{**base, "id": _new_id(), "side": "long", "strike": s["strike"], "premium": float(s["price"])}]
                acct["positions"] += rows
            acct["cash"] -= cost
            out.append(_entry("hedge", f"Bought {s['qty']} × {s['symbol']} {what} ({s['expiration']}) at {s['price']:.2f} — {'playbook ' if pb else ''}hedge", -cost, when,
                              symbol=s["symbol"], rule=s.get("rule"), key=s["key"], rows=[r["id"] for r in rows], **({"book": "playbook"} if pb else {}), **({"added": True} if pb and added else {})))
        elif k == "hedge-close":
            # A ladder sells in pieces: each piece (its key names the step) is booked once.
            token = f"sold|{s['key']}"
            if token in traded_today:
                continue
            price = float(s["price"])
            if s.get("shortStrike") is not None:
                lg, sh = _find_pair(acct, s)
                if lg is None or sh is None:
                    continue
                n = int(min(s["qty"], lg["qty"], sh["qty"]))
                if n < 1:
                    continue
                proceeds = price * MULT * n
                realized = proceeds - (lg["premium"] - sh["premium"]) * MULT * n
                _closed_spread(data_dir, lg, sh, n, price, today.isoformat(), "closed_profit" if realized >= 0 else "closed_loss")
                whole = n >= lg["qty"]
                lg["qty"] -= n
                sh["qty"] -= n
                what = f"${lg['strike']:g}/{sh['strike']:g} put spread"
                sym = lg["symbol"]
            else:
                p = _find_long_put(acct, s, lone=True)
                if not p:
                    continue
                n = int(min(s["qty"], p["qty"]))
                if n < 1:
                    continue
                proceeds = price * MULT * n
                realized = proceeds - p["premium"] * MULT * n
                whole = n >= p["qty"]
                _closed_long(data_dir, p, price, today.isoformat(), "closed_profit" if realized >= 0 else "closed_loss", n)
                p["qty"] -= n
                what = f"${p['strike']:g} put"
                sym = p["symbol"]
            traded_today.add(token)
            acct["cash"] += proceeds
            acct["positions"] = [x for x in acct["positions"] if not (x.get("type") == "option" and x.get("qty", 0) <= 0)]
            pb = s.get("book") == "playbook"
            out.append(_entry("hedge-close", f"Sold {n} × {sym} {what} at {price:.2f} — {'playbook ' if pb else ''}hedge: {'+' if realized >= 0 else '−'}{abs(realized):,.0f}", realized, when,
                              symbol=sym, rule=s.get("rule"), key=s["key"], **({"book": "playbook"} if pb else {}), **({} if whole else {"partial": True})))
    return out


def run(ctx: dict, data_dir: str, entries: bool, today: date, vix: float | None, market_open: bool = True) -> dict:
    """One pass over the paper account. Returns the summary written to the log's meta.
    Nothing is booked outside market hours — not even on Run now — since a fill at
    3 a.m. is not a fill; the log's meta just notes the pass was skipped."""
    when = datetime.now(timezone.utc).isoformat(timespec="seconds")
    acct = ensure_account(data_dir)
    log_path = os.path.join(data_dir, LOG_FILE)
    log = _read(log_path, None) or {"trades": []}
    if not market_open:
        meta = {**(log.get("meta") or {}), "skipped": f"market closed at {when}", "entries": False}
        _write(log_path, {"meta": meta, "trades": list(log.get("trades") or [])[-KEEP:]})
        return meta
    snap_acct = snapshot_account(data_dir)
    trades: list[dict] = list(log.get("trades") or [])

    trades += settle_expired(data_dir, acct, snap_acct, today, when)
    view = snap_acct or _synthetic(acct)
    ctx_paper = {**ctx, "snapshot": {"data": {PAPER_ID: view}}, "paper": True}   # "paper": this account trades its LEAPS
    # The paper book's high-water mark starts at its starting cash, so a book that has not
    # yet beaten what it was funded with is not "at a high" (its view has little history).
    ctx.setdefault("hwm", {}).setdefault(PAPER_ID, {"high": CASH, "at": when, "source": "starting cash"})
    cap = capacity(acct, snap_acct, vix, suggest.sizing(ctx, PAPER_ID))
    sug = suggest.build(ctx_paper, PAPER_ID, today=today, entries=entries, cap=cap)
    traded_today = {t.get("symbol") for t in trades if t.get("kind") == "csp" and str(t.get("at", ""))[:10] == today.isoformat()}
    for t in trades:   # what the hedges already did today: the day's one long-dated buy, each playbook piece, each ladder step
        if str(t.get("at", ""))[:10] != today.isoformat():
            continue
        if t.get("kind") == "hedge":
            traded_today.add(f"pb|{t.get('key')}" if t.get("book") == "playbook" else "hedge")
        elif t.get("kind") == "hedge-close" and t.get("key"):
            traded_today.add(f"sold|{t['key']}")
    trades += apply(data_dir, acct, [s for s in sug if s["kind"] in ("csp", "close", "cc-close", "cc", "leaps", "leaps-close", "hedge", "hedge-close")], today, when, traded_today)
    save_account(data_dir, acct)

    opts = [p for p in acct["positions"] if p.get("type") == "option"]
    meta = {"asOf": when, "accountId": PAPER_ID, "label": LABEL, "startingCash": CASH, "cash": _r2(acct["cash"]),
            "totalValue": _r2(float((view.get("summary") or {}).get("totalValue") or acct["cash"])),
            "puts": sum(1 for p in opts if p["optionType"] == "put"), "calls": sum(1 for p in opts if p["optionType"] == "call" and p["side"] == "short"),
            "leaps": sum(1 for p in opts if p["optionType"] == "call" and p["side"] == "long"),
            "shareLots": sum(1 for p in acct["positions"] if p.get("type") == "stock"),
            "priced": snap_acct is not None, "entries": entries, "trades": len(trades)}
    _write(log_path, {"meta": meta, "trades": trades[-KEEP:]})
    return meta


# ---- undo ----------------------------------------------------------------------------
def undo(data_dir: str, since: str, until: str | None = None) -> list[str]:
    """Reverse the paper trades booked between two UTC timestamps (ISO, prefix match
    is fine: "2026-10-02T08:5"). Sales and closes are unwound and dropped from the
    log; settlements (assigned / called / expired) are left alone, since the
    expiry really happened. Returns one line per trade for the terminal.

        docker compose exec trader python /opt/trader/paper.py undo 2026-10-02T08:50 2026-10-02T09:00
    """
    acct = ensure_account(data_dir)
    log_path = os.path.join(data_dir, LOG_FILE)
    log = _read(log_path, None) or {"trades": []}
    trades = list(log.get("trades") or [])
    hit = [t for t in trades if since <= str(t.get("at", "")) and (until is None or str(t.get("at", "")) <= until)]
    out: list[str] = []
    keep_ids: set[int] = set()
    for t in reversed(hit):  # newest first, so a close undone before the sale it followed
        kind, sym = t.get("kind"), t.get("symbol")
        text = t.get("text", "")
        if kind == "hedge" and t.get("book") == "playbook" and t.get("added"):
            out.append(f"kept  {text} (added to a position already held, not undone)")
            keep_ids.add(id(t))
        elif kind == "hedge" and t.get("book") == "playbook":
            ids = set(t.get("rows") or [])
            rows = [p for p in acct["positions"] if p.get("id") in ids]
            if not rows or len(rows) != len(ids):
                out.append(f"skip  {text} (position no longer whole on the book)")
                keep_ids.add(id(t))
                continue
            acct["positions"] = [p for p in acct["positions"] if p.get("id") not in ids]
            acct["cash"] -= float(t.get("amount") or 0)   # the entry's amount is the cost, negative
            out.append(f"undid {text}")
        elif kind == "hedge-close" and (t.get("book") == "playbook" or t.get("partial")):
            out.append(f"kept  {text} (a ladder sale, not undone)")
            keep_ids.add(id(t))
        elif kind in ("csp", "cc"):
            ot = "put" if kind == "csp" else "call"
            rows = [p for p in acct["positions"] if p.get("type") == "option" and p["side"] == "short" and p["optionType"] == ot and p["symbol"] == sym]
            row = max(rows, key=lambda p: p.get("openedAt") or "") if rows else None
            if not row:
                out.append(f"skip  {text} (position no longer on the book)")
                keep_ids.add(id(t))
                continue
            acct["positions"] = [p for p in acct["positions"] if p is not row]
            if kind == "csp":
                acct["cash"] += row["strike"] * MULT * row["qty"]
            out.append(f"undid {text}")
        elif kind == "close":
            path = os.path.join(data_dir, MANUAL_DIR, "csp-closed.json")
            doc = _read(path, None) or {"closed": []}
            recs = [r for r in doc.get("closed", []) if r.get("symbol") == sym and r.get("accountId") == PAPER_ID and r.get("outcome") in ("closed_profit", "closed_loss")]
            rec = max(recs, key=lambda r: r.get("closedAt") or "") if recs else None
            if not rec:
                out.append(f"skip  {text} (closed record not found)")
                keep_ids.add(id(t))
                continue
            doc["closed"] = [r for r in doc["closed"] if r is not rec]
            _write(path, doc)
            acct["positions"].append({"id": rec["id"].split(":", 1)[1] if ":" in rec["id"] else _new_id(), "type": "option", "symbol": sym, "optionType": "put", "side": "short",
                                      "qty": rec["contracts"], "strike": rec["strike"], "expiration": rec["expiration"], "premium": rec["creditPerShare"], "openedAt": rec.get("openedAt")})
            acct["cash"] -= rec["collateral"] + rec["realizedPnl"]
            out.append(f"undid {text}")
        elif kind == "cc-close":
            path = os.path.join(data_dir, MANUAL_DIR, "covered-closed.json")
            doc = _read(path, None) or {"closed": []}
            recs = [r for r in doc.get("closed", []) if r.get("symbol") == sym and r.get("accountId") == PAPER_ID and r.get("outcome") in ("closed_profit", "closed_loss")]
            rec = max(recs, key=lambda r: r.get("closedAt") or "") if recs else None
            if not rec:
                out.append(f"skip  {text} (closed record not found)")
                keep_ids.add(id(t))
                continue
            doc["closed"] = [r for r in doc["closed"] if r is not rec]
            _write(path, doc)
            acct["positions"].append({"id": rec["id"].split(":", 1)[1] if ":" in rec["id"] else _new_id(), "type": "option", "symbol": sym, "optionType": "call", "side": "short",
                                      "qty": rec["contracts"], "strike": rec["strike"], "expiration": rec["expiration"], "premium": rec["creditPerShare"], "openedAt": rec.get("openedAt")})
            acct["cash"] -= rec["realizedPnl"]
            out.append(f"undid {text}")
        elif kind == "leaps":
            row = _find_long_call(acct, sym)
            if not row:
                out.append(f"skip  {text} (position no longer on the book)")
                keep_ids.add(id(t))
                continue
            acct["positions"] = [p for p in acct["positions"] if p is not row]
            acct["cash"] += row["premium"] * MULT * row["qty"]
            out.append(f"undid {text}")
        elif kind == "hedge":
            rows = [p for p in acct["positions"] if p.get("type") == "option" and p["side"] == "long" and p["optionType"] == "put" and p["symbol"] == sym]
            row = max(rows, key=lambda p: p.get("openedAt") or "") if rows else None
            if not row:
                out.append(f"skip  {text} (position no longer on the book)")
                keep_ids.add(id(t))
                continue
            acct["positions"] = [p for p in acct["positions"] if p is not row]
            acct["cash"] += row["premium"] * MULT * row["qty"]
            out.append(f"undid {text}")
        elif kind in ("hedge-close", "leaps-close"):
            path = os.path.join(data_dir, MANUAL_DIR, "leaps-closed.json")
            doc = _read(path, None) or {"closed": []}
            recs = [r for r in doc.get("closed", []) if r.get("symbol") == sym and r.get("accountId") == PAPER_ID and r.get("outcome") in ("closed_profit", "closed_loss")]
            rec = max(recs, key=lambda r: r.get("closedAt") or "") if recs else None
            if not rec:
                out.append(f"skip  {text} (closed record not found)")
                keep_ids.add(id(t))
                continue
            doc["closed"] = [r for r in doc["closed"] if r is not rec]
            _write(path, doc)
            acct["positions"].append({"id": rec["id"].split(":", 1)[1] if ":" in rec["id"] else _new_id(), "type": "option", "symbol": sym, "optionType": rec.get("optionType", "put"), "side": "long",
                                      "qty": rec["contracts"], "strike": rec["strike"], "expiration": rec["expiration"], "premium": rec["entryPerShare"], "openedAt": rec.get("openedAt")})
            acct["cash"] -= rec["proceeds"]
            out.append(f"undid {text}")
        else:
            out.append(f"kept  {text} (a settlement, not undone)")
            keep_ids.add(id(t))
    hit_ids = {id(t) for t in hit} - keep_ids
    save_account(data_dir, acct)
    _write(log_path, {"meta": {**(log.get("meta") or {}), "cash": _r2(acct["cash"]), "undoneAt": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                      "trades": [t for t in trades if id(t) not in hit_ids]})
    return out or ["nothing in that window"]


# ---- LEAPS dated in the past ---------------------------------------------------------
def book_leaps(data_dir: str, specs: list[str]) -> list[str]:
    """Book LEAPS purchases dated in the past: what the rule would have bought on the day
    shares were assigned, at that day's price (the trader has no option prices for past days,
    so these come from outside). One purchase per argument, SYMBOL:STRIKE:EXPIRATION:QTY:PRICE:DATE.
    A name that already has a long call is left alone, so the same line run twice changes
    nothing; `undo` reverses these like any other trade. Returns one line per purchase.

        docker compose exec trader python /opt/trader/paper.py leaps-book INTC:55:2028-01-21:4:17.35:2026-11-02
    """
    acct = ensure_account(data_dir)
    log_path = os.path.join(data_dir, LOG_FILE)
    log = _read(log_path, None) or {"trades": []}
    when = datetime.now(timezone.utc).isoformat(timespec="seconds")
    out: list[str] = []
    new: list[dict] = []
    for spec in specs:
        try:
            sym, strike_s, exp, qty_s, price_s, day = spec.split(":")
            sym, strike, qty, price = sym.strip().upper(), float(strike_s), int(qty_s), float(price_s)
            date.fromisoformat(exp)
            date.fromisoformat(day)
            if not sym or qty < 1 or price <= 0 or strike <= 0:
                raise ValueError(spec)
        except ValueError:
            out.append(f"skip  {spec} (expected SYMBOL:STRIKE:EXPIRATION:QTY:PRICE:DATE)")
            continue
        if _find_long_call(acct, sym):
            out.append(f"skip  {sym} (already has a long call)")
            continue
        shares = sum(p.get("qty", 0) for p in acct["positions"] if p.get("type") == "stock" and p.get("symbol") == sym)
        if shares < MULT * qty:
            out.append(f"skip  {sym} ({shares:g} shares on the book, {qty} contracts asked)")
            continue
        cost = price * MULT * qty
        acct["positions"].append({"id": _new_id(), "type": "option", "symbol": sym, "optionType": "call", "side": "long",
                                  "qty": qty, "strike": strike, "expiration": exp, "premium": price, "openedAt": day})
        acct["cash"] -= cost
        text = f"Bought {qty} × {sym} ${strike:g} call ({exp}) at {price:.2f} — LEAPS on shares, back-dated to {day}"
        new.append(_entry("leaps", text, -cost, when, symbol=sym, rule="LEAPS on shares", backdated=day))
        out.append(f"booked {text}: -{cost:,.0f}")
    if new:
        save_account(data_dir, acct)
        _write(log_path, {"meta": {**(log.get("meta") or {}), "cash": _r2(acct["cash"])}, "trades": (list(log.get("trades") or []) + new)[-KEEP:]})
        out.append(f"cash now {acct['cash']:,.2f}")
    return out or ["nothing to book"]


if __name__ == "__main__":
    import sys

    _data = os.environ.get("APP_DATA_DIR", "/app/data")
    if len(sys.argv) >= 3 and sys.argv[1] == "undo":
        for line in undo(_data, sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None):
            print(line)
    elif len(sys.argv) >= 3 and sys.argv[1] == "leaps-book":
        for line in book_leaps(_data, sys.argv[2:]):
            print(line)
    else:
        print("usage: paper.py undo <since-iso-utc> [until-iso-utc]")
        print("       paper.py leaps-book SYMBOL:STRIKE:EXPIRATION:QTY:PRICE:DATE [...]")
