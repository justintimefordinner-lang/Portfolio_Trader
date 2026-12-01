"""
suggest.py — turn what the bridge already knows into trade suggestions.

Pure: reads the dashboard's data folder (snapshot, quant scan, Morning Brief,
VIX), applies the same rules the dashboard's Quant pages apply, and returns a
list of suggestions. Nothing here talks to a broker or a phone.

The rules (the wheel study's combo 87 with 0.75-delta LEAPS):
  * new CSP: the scan's `study` pick (lowest delta paying 4% per 30 days, ≤0.35Δ,
    in the expiration closest to 35 days) for every name that qualifies (no cap
    on how many, like the backtest), sized against this account — the smallest
    of free cash, room under the per-name cap (10%, one contract may stretch to
    15%) and room under buying power, in whole contracts. Built only in the entry
    window (trader.py). When cash is short, rank() decides who gets it.
  * sizing follows the Quant page's Settings (sizing()): per-name cap and stretch,
    the VIX margin allowance and cash reserve toggles, and each account's extra
    margin — the same numbers the scan page and the portfolio check use
  * close a short put once 50% of its credit is captured
  * on 100+ shares with no call: a 7–21 day call at or above cost, the furthest
    strike still paying 0.5% of basis a week (from the bridge's ladder)
  * on 100+ shares with no long call: the ~0.75Δ call 420–480 days out, from the bridge's
    long-dated calls (`leapsChain`). The paper account buys it (with free cash, which includes
    the VIX margin allowance) and sells it when the shares are gone or it is within 90 days;
    for every other account it is a note, priced when the bridge sent the list
  * notes: a name over its cap, collateral beyond cash and the VIX allowance
  * on 100+ shares the call comes from the bridge's full list of strikes (`callChain`) when it
    is there, as the backtest searched every strike; else from its four 0.30-delta rows
  * the portfolio hedge (H below): SMH puts bought at highs, the whole lot sold at 2.5x its
    cost or 60 days out
  * on top of it, the client hedge playbook (playbook.py): a dial, a budget, QQQ / SMH puts
    and put spreads, a cash-in ladder; and its exposure ceiling on new puts
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone

import playbook

MULT = 100
CASH_EQUIVALENTS = {"SWVXX", "SNVXX", "SNSXX", "SNOXX", "SWGXX", "SNAXX", "SGUXX", "SNRXX", "SUTXX", "SWPXX"}
R = {
    "closeAt": 0.5, "maxPerTicker": 0.10, "tickerBand": 0.05,
    "callMinDte": 7, "callMaxDte": 21, "callWeeklyMin": 0.005,
    # A covered call that has given up this much of its credit is bought back, but only when the
    # rule has another call to sell in its place (backtest 165: +2.3 points a year against never
    # closing, same drawdown; at 90% it made no difference, so 80%).
    "callBuyBack": 0.80,
    # LEAPS on assigned shares (the study's file 23): one call per 100 shares, the strike nearest
    # 0.75 delta in the expiration nearest 450 days out (420-480 only), bought at the ask with
    # free cash, which includes the VIX margin allowance; sold when the shares are gone or it
    # gets within 90 days.
    "leapsDelta": 0.75, "leapsDte": 450, "leapsWindow": 30, "leapsMinHold": 90,
}
# Who gets capital first (the user's picks, 2026-10-03). Every pick already pays
# the 4% target; the score says how good a trade it is:
#   liquidity — bid/ask spread as a share of the mid (0% best, 30%+ worst), plus open interest
#   cushion   — the delta it takes to reach 4% (0.10 best, the 0.35 cap worst)
#   vrp       — the Brief's implied ÷ realized volatility (0.9 worst, 1.3 best; unknown = middle)
# Names with a report inside the put's life queue after those without one.
# (Backtested 2026-10-04: queuing contracts over a third of the free cash behind
# smaller ones changed nothing at $800k and cost a little at $150k, so it's out.)
RANK = {
    "spreadZero": 30.0, "oiFull": 500, "deltaBest": 0.10, "deltaCap": 0.35,
    "vrpLo": 0.9, "vrpHi": 1.3,
    "w": {"liquidity": 0.40, "cushion": 0.35, "vrp": 0.25},
    "perRound": ((80, 3), (65, 2)),   # score at/above -> contracts per round (else 1)
}


# The portfolio hedge (backtested 2026-10-14, runs 125 and 133): SMH puts ~10% below spot,
# 6-12 months out (SMH tracks a chip-heavy book; QQQ did less), notional half of committed, bought when the account is
# at (within 5% of) its high with the VIX under 20 and at least a quarter invested;
# held; the whole lot sold at 2.5x its cost or inside 60 days of expiry; nothing is rebought
# until the next high. Selling in three pieces (30% at 2x, 30% at 2.5x, the rest at 3x) won
# for the SMH puts alone (run 160: 31.8% a year against 30.0%) but lost once the playbook ran
# on top (run 161: 30.3% against 31.5% for run 148), which is what the trader runs, so the
# ladder is off unless HEDGE_LADDER=1 (user decision, 2026-11-30). Env overrides:
# TRADER_HEDGE=0 turns it off; HEDGE_SYM (QQQ for a broader book), HEDGE_FRAC/OTM/VIX_MAX/MIN_INVESTED/
# BAND/DTE_LO/DTE_HI/CLOSE_DTE/TP tune it; HEDGE_LADDER=1 sells in three pieces at HEDGE_T1/T2/T3.
def _envf(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


H = {
    "on": (os.environ.get("TRADER_HEDGE", "1") or "").strip().lower() not in ("0", "false", "no", "off", ""),
    "sym": (os.environ.get("HEDGE_SYM") or "SMH").strip().upper(), "frac": _envf("HEDGE_FRAC", 0.5), "otm": _envf("HEDGE_OTM", 0.10), "tp": _envf("HEDGE_TP", 2.5),
    "vixMax": _envf("HEDGE_VIX_MAX", 20.0), "minInvested": _envf("HEDGE_MIN_INVESTED", 0.25), "band": _envf("HEDGE_BAND", 0.05),
    "dteLo": int(_envf("HEDGE_DTE_LO", 180)), "dteHi": int(_envf("HEDGE_DTE_HI", 365)), "closeDte": int(_envf("HEDGE_CLOSE_DTE", 60)),
    # Off by default: the whole lot goes at HEDGE_TP. HEDGE_LADDER=1 turns the exit ladder on
    # (backtest run 160): 30% of the lot at t1 x its cost, 30% at t2, the rest at t3.
    "ladder": (os.environ.get("HEDGE_LADDER", "0") or "").strip().lower() not in ("0", "false", "no", "off", ""),
    "t1": _envf("HEDGE_T1", 2.0), "t2": _envf("HEDGE_T2", 2.5), "t3": _envf("HEDGE_T3", 3.0),
}


def _read(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def load_snapshots(data_dir: str) -> dict | None:
    """Every account the dashboard shows: the base snapshot plus each bridge's
    subfolder (data/acct2/, data/manual/ …), merged the way the app merges them."""
    merged: dict = {"meta": {}, "accounts": [], "data": {}}
    found = False
    dirs = [data_dir]
    try:
        dirs += sorted(os.path.join(data_dir, d) for d in os.listdir(data_dir) if os.path.isdir(os.path.join(data_dir, d)))
    except OSError:
        pass
    seen: set[str] = set()
    for d in dirs:
        snap = _read(os.path.join(d, "snapshot.json"))
        if not snap or not isinstance(snap.get("data"), dict):
            continue
        found = True
        if not merged["meta"]:
            merged["meta"] = snap.get("meta") or {}
        for a in snap.get("accounts") or []:
            if a.get("id") in seen:
                continue
            seen.add(a["id"])
            merged["accounts"].append(a)
        merged["data"].update(snap["data"])
    return merged if found else None


def account_label(acct: dict) -> str:
    """What the dashboard calls the account: its nickname, else type and masked number."""
    return str(acct.get("nickname") or f"{acct.get('type') or 'Account'} {acct.get('mask') or ''}".strip())


def load_closed(data_dir: str) -> dict:
    """Closed long options and spreads by account id, from every bridge's folder: the
    playbook's budget counts what closed hedges lost. A record carries its account, or
    takes the one account of the folder it sits in."""
    out: dict[str, dict] = {}
    dirs = [data_dir]
    try:
        dirs += sorted(os.path.join(data_dir, d) for d in os.listdir(data_dir) if os.path.isdir(os.path.join(data_dir, d)))
    except OSError:
        pass
    for d in dirs:
        snap = _read(os.path.join(d, "snapshot.json"))
        listed = snap.get("accounts") or [] if isinstance(snap, dict) else []
        ids = [a.get("id") for a in listed if isinstance(a, dict) and a.get("id")]
        only = ids[0] if len(ids) == 1 and os.path.basename(d) != "manual" else None
        for name, key in (("leaps-closed.json", "longs"), ("spreads-closed.json", "spreads")):
            doc = _read(os.path.join(d, name))
            for rec in (doc.get("closed") or [] if isinstance(doc, dict) else []):
                aid = (rec.get("accountId") or only) if isinstance(rec, dict) else None
                if aid:
                    out.setdefault(aid, {"longs": [], "spreads": []})[key].append(rec)
    return out


GROUPS_FILE = "trader-groups.json"  # the Trader page writes it: {"groups": [{"id", "label", "accounts": [ids]}]}


def combine_accounts(parts: list[dict], manual: list[bool]) -> dict:
    """Several accounts' data as one book, the way the dashboard's Combined View merges them
    (lib/combine.ts): dollar figures summed, positions side by side, the value history summed
    per date with an account's last value carried over a date it has no point for. `parts`
    is kept so capacity can be worked out per account (a manual account counts cash its own way)."""
    summary: dict = {}
    for p in parts:
        for k, v in (p.get("summary") or {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                summary[k] = summary.get(k, 0) + v
    options: list[dict] = []
    seen: dict = {}
    for p in parts:
        for o in p.get("options") or []:
            n = seen[o.get("id")] = seen.get(o.get("id"), 0) + 1
            options.append(o if n == 1 else {**o, "id": f"{o.get('id')}#{n}"})  # one contract held in two accounts
    maps = [{pt.get("label"): pt.get("value") for pt in (p.get("valueHistory") or []) if isinstance(pt, dict) and pt.get("label")} for p in parts]
    carry = [0.0] * len(maps)
    history = []
    for label in sorted({lb for m in maps for lb in m}):
        for i, m in enumerate(maps):
            if isinstance(m.get(label), (int, float)):
                carry[i] = float(m[label])
        history.append({"label": label, "value": round(sum(carry), 2)})
    return {"summary": summary, "equities": [e for p in parts for e in p.get("equities") or []], "options": options,
            "valueHistory": history, "parts": [{"manual": m, "data": p} for p, m in zip(parts, manual)]}


def apply_groups(ctx: dict) -> dict:
    """Accounts combined on the Trader page run as one book. Each group becomes one account in
    the snapshot, in its first member's place, with its members' positions, closed hedges and
    per-account settings put together; the members stop running on their own. A group with
    fewer than two of its accounts on file is left alone, so what is left runs as before."""
    snap, doc = ctx.get("snapshot"), ctx.get("groups")
    if not snap or not isinstance(doc, dict):
        return ctx
    data = snap["data"]
    listed = [a for a in snap.get("accounts") or [] if isinstance(a, dict) and a.get("id")] or [{"id": k} for k in data]
    used: set[str] = set()
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
    for g in doc.get("groups") or []:
        if not isinstance(g, dict):
            continue
        label = str(g.get("label") or "").strip()
        ids = [i for i in dict.fromkeys(x for x in (g.get("accounts") or []) if isinstance(x, str)) if i in data and i not in used and "parts" not in data[i]]
        gid = str(g.get("id") or "group-" + ("".join(ch if ch.isalnum() else "-" for ch in label.lower()).strip("-") or "accounts"))
        if not label or len(ids) < 2 or gid in data:
            continue
        used.update(ids)
        data[gid] = combine_accounts([data[i] for i in ids], [i.startswith("manual-") for i in ids])
        at = next(n for n, a in enumerate(listed) if a["id"] in ids) if any(a["id"] in ids for a in listed) else len(listed)
        listed = [a for a in listed if a["id"] not in ids]
        listed.insert(at, {"id": gid, "nickname": label, "mask": f"{len(ids)} accounts", "type": "combined", "members": ids})
        s = ctx.get("settings")
        if isinstance(s, dict) and isinstance(s.get("extraMargin"), dict):
            ctx["settings"] = {**s, "extraMargin": {**s["extraMargin"], gid: sum(v for v in (s["extraMargin"].get(i) for i in ids) if num(v) and v > 0)}}
        closed = ctx.get("closed") or {}
        closed[gid] = {k: [r for i in ids for r in (closed.get(i) or {}).get(k, [])] for k in ("longs", "spreads")}
        ctx["closed"] = closed
        hs = ctx.get("hedgeSettings")
        if isinstance(hs, dict):
            skip = hs.get("notHedges") if isinstance(hs.get("notHedges"), dict) else {}
            high = hs.get("highWater") if isinstance(hs.get("highWater"), dict) else {}
            marks = [high.get(i) for i in ids]
            ctx["hedgeSettings"] = {**hs, "notHedges": {**skip, gid: [x for i in ids for x in (skip.get(i) or [])]},
                                    "highWater": {**high, **({gid: sum(marks)} if all(num(m) and m > 0 for m in marks) else {})}}
    snap["accounts"] = listed
    return ctx


def load_context(data_dir: str) -> dict:
    """Everything the rules need, read fresh. Missing files are None."""
    return apply_groups({
        "groups": _read(os.path.join(data_dir, GROUPS_FILE)),
        "snapshot": load_snapshots(data_dir),
        "scan": _read(os.path.join(data_dir, "quant-scan.json")),
        "report": _read(os.path.join(data_dir, "am_report.json")),
        "vix": _read(os.path.join(data_dir, "vix.json")),
        "settings": _read(os.path.join(data_dir, "quant-settings.json")),
        # The Hedge Desk's inputs, for the playbook: chains and VIX futures from the bridge and
        # from Sensa Market, what the user set by hand on the Hedge page, and the closed hedges.
        "desk": _read(os.path.join(data_dir, "hedge-desk.json")),
        "deskSensa": _read(os.path.join(data_dir, "hedge-desk-sensa.json")),
        "hedgeSettings": _read(os.path.join(data_dir, "hedge-settings.json")),
        "closed": load_closed(data_dir),
    })


# The VIX page's cash reserve per band (lib/vix.ts GUIDE): the midpoint is held back
# when the Quant Settings' "follow the VIX cash allocation" is on.
VIX_CASH = ((12, 0.40, 0.50), (15, 0.30, 0.40), (20, 0.20, 0.25), (25, 0.10, 0.15), (30, 0.05, 0.10), (float("inf"), 0.0, 0.05))


def vix_reserve(vix: float | None) -> float:
    if vix is None:
        return 0.0
    for top, lo, hi in VIX_CASH:
        if vix < top:
            return round((lo + hi) / 2, 4)
    return 0.025


def sizing(ctx: dict, account_id: str | None) -> dict:
    """The Quant page's sizing Settings (data/quant-settings.json), which the scan
    page, the portfolio check and the trader all follow: per-name cap and stretch,
    the VIX margin allowance and cash reserve toggles, and this account's extra
    margin. Out-of-range values fall back to the study's. The PICK rule is not
    here: the trader always sells the scan's `study` pick."""
    s = ctx.get("settings") or {}

    def num(key: str, lo: float, hi: float, default: float) -> float:
        v = s.get(key)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi else default

    extra = (s.get("extraMargin") or {}).get(account_id or "") if isinstance(s.get("extraMargin"), dict) else None
    return {
        "maxPerTicker": num("maxPerTicker", 0.01, 0.5, R["maxPerTicker"]),
        "tickerBand": num("tickerBand", 0.0, 0.25, R["tickerBand"]),
        "vixMargin": s.get("vixMargin", True) is not False,
        "vixCash": s.get("vixCash") is True,
        "extraMargin": float(extra) if isinstance(extra, (int, float)) and not isinstance(extra, bool) and extra > 0 else 0.0,
    }


# ---- capital, the way the dashboard counts it ---------------------------------
def _dte(exp: str, today: date | None = None) -> int:
    today = today or date.today()
    try:
        return (date.fromisoformat(exp[:10]) - today).days
    except ValueError:
        return 0


def _spread_pairs(options: list[dict]):
    groups: dict[str, list[dict]] = {}
    for o in options:
        if o.get("kind") in ("put-spread", "call-spread"):
            groups.setdefault(f"{o['symbol']}|{o['optionType']}|{o['expiration']}", []).append(o)
    for legs in groups.values():
        shorts = [o for o in legs if o["side"] == "short"]
        longs = [o for o in legs if o["side"] == "long"]
        for s in shorts:
            match = next((l for l in longs if l["strike"] != s["strike"]), None)
            if not match:
                continue
            longs.remove(match)
            yield s, match


def spread_risk(options: list[dict]) -> float:
    """Capital at risk: width − credit for a credit spread, the debit for a debit spread."""
    total = 0.0
    for s, l in _spread_pairs(options):
        qty = min(s["qty"], l["qty"])
        net = s["entryPerShare"] - l["entryPerShare"]
        width = abs(s["strike"] - l["strike"])
        total += (max(width - net, 0) if net >= 0 else -net) * MULT * qty
    return total


def spread_cash_requirement(options: list[dict]) -> float:
    """What the broker holds: full width for a credit spread, nothing for a debit."""
    total = 0.0
    for s, l in _spread_pairs(options):
        if s["entryPerShare"] - l["entryPerShare"] < 0:
            continue
        total += abs(s["strike"] - l["strike"]) * MULT * min(s["qty"], l["qty"])
    return total


def csp_collateral(options: list[dict]) -> float:
    return sum(o["strike"] * MULT * o["qty"] for o in options if o.get("kind") == "csp" and o["side"] == "short")


def vix_margin(vix: float | None) -> float:
    if vix is None or vix < 20:
        return 0.0
    return min(0.35, 0.05 * int(vix // 5))


def capacity(acct: dict, vix: float | None, manual: bool = False, extra: float = 0.0) -> dict:
    """Free cash and buying power. A broker account's total is liquidation value, so
    cash is backed out of it; a manual account (hand-entered or imported) carries
    its own `cash`, already net of what secures its puts. `extra` is the account's
    extra margin from the Quant Settings, added to buying power and free cash."""
    s, eq, opts = acct["summary"], acct["equities"], acct["options"]
    margin = vix_margin(vix)
    extra = max(0.0, extra)
    if manual:
        free = max(0.0, float(s.get("cash") or 0))
    else:
        options_net = sum((1 if o["side"] == "long" else -1) * o["mark"] * MULT * o["qty"] for o in opts)
        cash = s["totalValue"] - s["equityValue"] - s.get("cryptoValue", 0) - options_net
        money_market = sum(e["qty"] * e["price"] for e in eq if e["symbol"] in CASH_EQUIVALENTS)
        free = max(0.0, cash + money_market - csp_collateral(opts) - spread_cash_requirement(opts))
    return {
        "totalValue": s["totalValue"], "margin": margin, "extraMargin": extra,
        "buyingPower": s["totalValue"] * (1 + margin) + extra,
        "freeCash": free + margin * s["totalValue"] + extra,
        "putObligations": csp_collateral(opts) + spread_cash_requirement(opts),
    }


def account_capacity(acct: dict, acct_id: str, vix: float | None, extra: float = 0.0) -> dict:
    """capacity() for one account, or for combined accounts the sum of each member's own
    (so a manual member's cash and a broker member's are each counted their own way)."""
    parts = acct.get("parts")
    if not parts:
        return capacity(acct, vix, manual=acct_id.startswith("manual-"), extra=extra)
    caps = [capacity(p["data"], vix, manual=p["manual"]) for p in parts]
    extra = max(0.0, extra)
    total = {k: sum(c[k] for c in caps) for k in ("totalValue", "buyingPower", "freeCash", "putObligations")}
    return {**total, "margin": caps[0]["margin"], "extraMargin": extra, "buyingPower": total["buyingPower"] + extra, "freeCash": total["freeCash"] + extra}


def committed(sym: str, acct: dict) -> float:
    opts = [o for o in acct["options"] if o["symbol"] == sym]
    longs = sum(o["mark"] * MULT * o["qty"] for o in opts if o["side"] == "long" and o.get("kind") in ("leap-call", "leap-put-hedge", "other"))
    shares = sum(e["qty"] * e["price"] for e in acct["equities"] if e["symbol"] == sym)
    return csp_collateral(opts) + spread_risk(opts) + longs + shares


def committed_total(acct: dict) -> float:
    syms = {o["symbol"] for o in acct["options"]} | {e["symbol"] for e in acct["equities"]}
    return sum(committed(s, acct) for s in syms)


def study_pick(row: dict) -> dict | None:
    """The put the BACKTEST's rule picks for a scan row. The dashboard's Quant
    settings can move the scan's `pick`; the trader stays on the study's rule
    (the user's call), which the bridge writes alongside as `study`."""
    p = row.get("study", row.get("pick"))
    return p if isinstance(p, dict) else None


def fit(pick: dict, sym: str, acct: dict, cap: dict, taken: float = 0.0, taken_sym: float = 0.0, stretch: bool = True) -> dict:
    """How many contracts the rules allow, plus the flags the dashboard shows.
    `taken` is collateral already handed out in this pass; `taken_sym` the part of
    it that went to this name. `stretch` allows the one-contract overshoot."""
    c = committed(sym, acct) + taken_sym
    per_name = cap.get("maxPerTicker", R["maxPerTicker"])
    per_cap = per_name * cap["buyingPower"]
    room_ticker = per_cap - c
    room_total = cap["buyingPower"] - committed_total(acct) - taken
    room = min(room_ticker, room_total, cap["freeCash"])
    contracts = int(room // pick["collateral"]) if room > 0 else 0
    if contracts < 1 and room_ticker > 0 and stretch:
        cap_hi = (per_name + cap.get("tickerBand", R["tickerBand"])) * cap["buyingPower"] - c
        if cap_hi >= pick["collateral"] and min(room_total, cap["freeCash"]) >= pick["collateral"]:
            contracts = 1
    return {"contracts": contracts, "held": c > 0, "full": c >= per_cap, "cashShort": cap["freeCash"] < pick["collateral"], "committed": c, "perTickerCap": per_cap}


def _unit(x: float) -> float:
    return max(0.0, min(1.0, x))


def rank(pick: dict, vrp_ratio: float | None) -> dict:
    """0-100 score for a pick that already pays the target, with its parts (0-1)."""
    sp = pick.get("spreadPct")
    spread = _unit(1 - sp / RANK["spreadZero"]) if sp is not None else 0.5
    liquidity = 0.75 * spread + 0.25 * _unit((pick.get("oi") or 0) / RANK["oiFull"])
    cushion = _unit((RANK["deltaCap"] - abs(pick["delta"])) / (RANK["deltaCap"] - RANK["deltaBest"]))
    vrp = _unit((vrp_ratio - RANK["vrpLo"]) / (RANK["vrpHi"] - RANK["vrpLo"])) if vrp_ratio else 0.5
    w = RANK["w"]
    score = 100 * (w["liquidity"] * liquidity + w["cushion"] * cushion + w["vrp"] * vrp)
    per_round = next((n for lo, n in RANK["perRound"] if score >= lo), 1)
    return {"score": round(score, 1), "liquidity": round(liquidity, 2), "cushion": round(cushion, 2),
            "vrp": round(vrp, 2), "vrpRatio": vrp_ratio, "spreadPct": sp, "perRound": per_round}


def _rank_text(rk: dict, pick: dict) -> str:
    parts = [f"spread {rk['spreadPct']:.0f}% of mid" if rk["spreadPct"] is not None else "spread unknown",
             f"{abs(pick['delta']):.2f}Δ to reach the target",
             f"IV/RV {rk['vrpRatio']:.2f}" if rk["vrpRatio"] else "IV/RV unknown"]
    return f" Rank {round(rk['score'])} ({', '.join(parts)})."


# ---- the suggestions ---------------------------------------------------------
def _money(n: float) -> str:
    return f"${round(n):,}"


def _px(p: dict) -> float:
    """The price the scan judged this put at: mid, a quarter up from the bid, or the bid, by spread width."""
    return float(p.get("fill", p["mark"]))


def _basis(p: dict) -> str:
    b = p.get("basis")
    return "bid" if b == "bid" else "¼ up from the bid" if b == "quarter" else "mid"


SWAP_EDGE = 1.0  # points of yield per 30 days a new put must beat the closed puts by


def swap_plan(sym: str, p: dict, acct: dict, cap: dict, room: float, today: date) -> dict | None:
    """The cheapest way to fund one contract of an out-of-reach pick: close the open
    puts with the least left to earn on their collateral (winners only, lowest
    remaining yield per 30 days first). Mirrors the dashboard's lib/quant-swap.ts.
    None when the name is over its own per-name cap, where no swap helps."""
    need = p["collateral"]
    short_by = need - room
    per_name = cap.get("maxPerTicker", R["maxPerTicker"]) + cap.get("tickerBand", R["tickerBand"])
    if per_name * cap["buyingPower"] - committed(sym, acct) < need:
        return None
    cands = []
    for o in acct["options"]:
        if o.get("kind") != "csp" or o["side"] != "short" or o["symbol"] == sym or not o.get("entryPerShare"):
            continue
        dte = _dte(o["expiration"], today)
        captured = (o["entryPerShare"] - o["mark"]) / o["entryPerShare"]
        if dte <= 0 or captured <= 0:
            continue  # winners only
        y = (o["mark"] / o["strike"]) * (30 / max(1, dte)) * 100 if o["strike"] else 0.0
        cands.append((y, -captured, o, dte, captured))
    cands.sort(key=lambda c: (c[0], c[1]))
    legs, freed, give, coll = [], 0.0, 0.0, 0.0
    for y, _, o, dte, captured in cands:
        if freed >= short_by:
            break
        per = (o["strike"] - o["mark"]) * MULT
        if per <= 0:
            continue
        k = int(min(o["qty"], -(-(short_by - freed) // per)))
        legs.append(f"{k} × {o['symbol']} ${o['strike']:g} ({round(captured * 100)}% captured, {dte}d, {y:.1f}%/30d left)")
        freed += per * k
        give += (y / 100) * o["strike"] * MULT * k
        coll += o["strike"] * MULT * k
    gain = (p["yield30"] / 100) * need
    if not legs:
        text = "No winning puts to close; it needs new cash or expiries."
    elif freed < short_by:
        text = f"Closing every winning put ({', '.join(legs)}) frees {_money(freed)}, still {_money(short_by - freed)} short."
    else:
        closed_y = (give / coll) * 100 if coll else 0.0
        pays = p["yield30"] >= closed_y + SWAP_EDGE and gain > give
        text = (f"To fund it: close {', '.join(legs)}; frees {_money(freed)}. Gives up about {_money(give)} per 30 days ({closed_y:.1f}%) "
                f"for {_money(gain)} ({p['yield30']:.1f}%): " + ("pays, about +" + _money(gain - give) + " per 30 days." if pays else "doesn't pay at these prices.")
                + " Information, not a rule: the backtest found swapping neutral.")
    return {"shortBy": short_by, "text": text}


def _replacement(o: dict, picks: list, acct: dict, cap: dict) -> dict | None:
    """What to sell with the collateral a closing put frees: the same name's pick
    when it still pays, otherwise the best-ranked name with room. Sized to the
    freed collateral (a replacement, not an add)."""
    freed = o["strike"] * MULT * o["qty"]
    cap2 = {**cap, "freeCash": cap["freeCash"] + freed}
    acct2 = {**acct, "options": [x for x in acct["options"] if x is not o]}  # the closing put no longer counts
    ordered = [t for t in picks if t[1]["sym"] == o["symbol"]] + [t for t in picks if t[1]["sym"] != o["symbol"]]
    for _, row, p, rk in ordered:
        f = fit(p, row["sym"], acct2, cap2)
        if f["contracts"] < 1 or f["full"]:
            continue
        n = max(1, min(f["contracts"], int(freed // p["collateral"])))
        return {"symbol": row["sym"], "strike": p["strike"], "expiration": p["exp"], "dte": p["dte"], "qty": n,
                "price": _px(p), "yield30": p["yield30"], "delta": p["delta"], "collateral": p["collateral"] * n,
                "score": rk["score"]}
    return None


def leaps_pick(lots: list[dict], today: date) -> dict | None:
    """The call the study buys on assigned shares, from the bridge's long-dated calls
    (`leapsChain` on a 100-share holding): the expiration nearest 450 days out, 420-480 only,
    and in it the strike nearest 0.75 delta. None when the bridge sent no list, or no
    expiration is in the window today."""
    rows = next((e.get("leapsChain") for e in lots if e.get("leapsChain")), None) or []
    ok = [c for c in rows if c.get("ask") and c.get("delta") is not None and c.get("exp")
          and abs(_dte(c["exp"], today) - R["leapsDte"]) <= R["leapsWindow"]]
    if not ok:
        return None
    exp = min({c["exp"] for c in ok}, key=lambda e: (abs(_dte(e, today) - R["leapsDte"]), e))
    return min((c for c in ok if c["exp"] == exp), key=lambda c: (abs(c["delta"] - R["leapsDelta"]), c["strike"]))


def hedge_lots(acct: dict, today: date | None = None) -> list[dict]:
    """The account's long-dated hedge: puts on the hedge symbol held on their own and bought
    five months out or more. A spread's long leg is not it, and neither is one of the
    playbook's two-to-three-month puts on the same fund."""
    today = today or date.today()
    return [o for o in acct["options"] if o.get("symbol") == H["sym"] and playbook.long_dated(o, today)]


def hedge_high(ctx: dict, acct_id: str, acct: dict, tpv: float) -> float:
    """The account's high-water mark: the best of the value history the bridge keeps, the
    mark stored from earlier passes (ctx["hwm"], persisted by trader.py) and today. The
    history is what makes it a real high and not the day the trader was installed: the
    first version seeded the mark at that day's value, so an account 20% under its true
    high hedged at once. With no history at all the mark starts at today's value."""
    hwm = ctx.setdefault("hwm", {})
    stored = float((hwm.get(acct_id) or {}).get("high") or 0)
    hist = max((float(p.get("value") or 0) for p in (acct.get("valueHistory") or []) if isinstance(p, dict)), default=0.0)
    high = max(stored, hist, tpv)
    if high > stored:
        hwm[acct_id] = {"high": round(high, 2), "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "source": "history" if hist >= tpv and hist > stored else "today"}
    return high


def hedge_suggestions(ctx: dict, acct_id: str, acct: dict, cap: dict, vix: float | None, today: date, entries: bool) -> list[dict]:
    """Exits every pass (the ladder: 30% at 2x cost, 30% at 2.5x, the rest at 3x; or inside
    60 days of expiry); a buy in the entry window when the account is near its high with
    cheap vol and a real book."""
    if not H["on"]:
        return []
    out: list[dict] = []
    lots = hedge_lots(acct, today)
    # The ladder is measured on the whole hedge, against the most contracts it has held
    # (kept in the trader's state), and each piece is taken from every lot in proportion.
    st = ctx.setdefault("pb", {}).setdefault(acct_id, {})
    held = sum(int(o["qty"]) for o in lots)
    cost = sum(float(o.get("entryPerShare") or 0) * MULT * o["qty"] for o in lots)
    value = sum(float(o.get("mark") or 0) * MULT * o["qty"] for o in lots)
    ratio = value / cost if cost > 0 else 0.0
    sell, tag, why = 0, "", ""
    if not lots:
        st.pop("base", None)
    else:
        q0 = max(int((st.get("base") or {}).get("q0") or 0), held)
        st["base"] = {"q0": q0}
        piece, sold = max(1, round(0.3 * q0)), q0 - held
        steps = f"30% goes at {H['t1']:g}×, 30% at {H['t2']:g}×, the rest at {H['t3']:g}×"
        if not H["ladder"]:
            if ratio >= H["tp"]:
                sell, tag, why = held, "tp", f"worth {ratio:.1f}× its cost (the rule sells at {H['tp']:g}×)"
        elif ratio >= H["t3"]:
            sell, tag, why = held, "t3", f"worth {ratio:.1f}× its cost: the rest of it goes at {H['t3']:g}×"
        elif ratio >= H["t2"] and sold < 2 * piece:
            sell, tag, why = min(held, 2 * piece - sold), "t2", f"worth {ratio:.1f}× its cost ({steps})"
        elif ratio >= H["t1"] and sold < piece:
            sell, tag, why = min(held, piece - sold), "t1", f"worth {ratio:.1f}× its cost ({steps})"
    for o in lots:
        mark = float(o.get("mark") or 0)
        dte = _dte(o["expiration"], today)
        n, t, reason = 0, tag, why
        if 0 <= dte <= H["closeDte"]:
            n, t, reason = int(o["qty"]), "dte", f"{dte} days from expiry (the rule closes inside {H['closeDte']})"
        elif sell > 0:
            n = int(o["qty"]) if sell >= held else min(int(o["qty"]), max(1, round(o["qty"] * sell / held)))
        if n < 1:
            continue
        out.append({"key": f"hedge-close|{o['symbol']}|{o['strike']}|{o['expiration']}|{t}", "kind": "hedge-close", "symbol": o["symbol"],
                    "strike": o["strike"], "expiration": o["expiration"], "qty": n, "price": round(mark, 2),
                    "title": f"Sell {n} × {o['symbol']} ${o['strike']:g} put ({o['expiration'][5:]}) — hedge",
                    "detail": f"The portfolio hedge is {reason}; sell {n} of {o['qty']} near {mark:.2f} for {_money(mark * MULT * n)}. "
                              f"Nothing is rebought until the account makes a new high.",
                    "amount": round(mark * MULT * n, 2), "rule": "hedge exit"})
    tpv = float((acct.get("summary") or {}).get("totalValue") or 0)
    if tpv <= 0:
        return out
    high = hedge_high(ctx, acct_id, acct, tpv)
    if not entries:
        return out
    dd = (tpv - high) / high if high > 0 else 0.0
    comm = committed_total(acct) - sum(float(o.get("mark") or 0) * MULT * o["qty"] for o in lots)   # the hedge is not what it insures
    invested = comm / tpv
    if not (dd >= -H["band"] and vix is not None and vix < H["vixMax"] and invested >= H["minInvested"]):
        return out
    hedge = (ctx.get("scan") or {}).get("hedge") or {}
    spot = float(hedge.get("price") or 0)
    puts = [p for p in hedge.get("puts") or [] if H["dteLo"] <= _dte(p["exp"], today) <= H["dteHi"] and float(p.get("ask") or 0) > 0]
    if spot <= 0 or not puts:
        return out
    live = sum(o["qty"] for o in lots if _dte(o["expiration"], today) > H["closeDte"]) * MULT * spot
    n = int((H["frac"] * comm - live) // (MULT * spot))
    if n < 1:
        return out
    want = spot * (1 - H["otm"])
    mid = (H["dteLo"] + H["dteHi"]) / 2
    best = min(puts, key=lambda p: (abs(p["strike"] - want), abs(_dte(p["exp"], today) - mid)))
    ask = float(best["ask"])
    if ask * MULT * n > max(0.0, cap["freeCash"]):
        n = int(max(0.0, cap["freeCash"]) // (ask * MULT))
    if n < 1:
        return out
    dte = _dte(best["exp"], today)
    standing = "at a new high" if dd >= 0 else f"{-dd * 100:.1f}% under its high"
    out.append({"key": f"hedge|{H['sym']}|{best['strike']}|{best['exp']}", "kind": "hedge", "symbol": H["sym"],
                "strike": best["strike"], "expiration": best["exp"], "qty": n, "price": round(ask, 2), "dte": dte,
                "title": f"Buy {n} × {H['sym']} ${best['strike']:g} put ({best['exp'][5:]}, {dte}d) — portfolio hedge",
                "detail": (f"The account is {standing} ({_money(tpv)} vs {_money(high)}) with the VIX at {vix:g} and {invested * 100:.0f}% invested: "
                           f"the rule holds {H['sym']} puts ~{H['otm'] * 100:.0f}% below spot ({spot:,.2f}), {H['dteLo']}–{H['dteHi']} days out, "
                           f"covering {H['frac'] * 100:.0f}% of the {_money(comm)} committed" + (f" ({_money(live)} already on)" if live else "")
                           + f". Cost {_money(ask * MULT * n)} at the {ask:.2f} ask. "
                           + (f"Sell 30% at {H['t1']:g}× cost, 30% at {H['t2']:g}× and the rest at {H['t3']:g}×" if H["ladder"] else f"Sell the lot at {H['tp']:g}× cost")
                           + f", or {H['closeDte']} days before expiry; buy again only after the next new high."),
                "amount": round(ask * MULT * n, 2), "rule": "hedge at highs"})
    return out


def build(ctx: dict, account_id: str | None = None, today: date | None = None, entries: bool = True, cap: dict | None = None) -> list[dict]:
    """All suggestions, or with entries=False just the closes (what runs outside the entry window).
    `cap` overrides the capacity worked out from the snapshot (the paper account keeps its own)."""
    snap = ctx.get("snapshot")
    if not snap or not snap.get("data"):
        return []
    acct_id = account_id or next(iter(snap["data"]))
    acct = snap["data"].get(acct_id)
    if not acct:
        return []
    vix = ((ctx.get("vix") or {}).get("inputs") or {}).get("vix")
    sz = sizing(ctx, acct_id)
    if cap is None:
        cap = account_capacity(acct, acct_id, vix if sz["vixMargin"] else None, extra=sz["extraMargin"])
        if sz["vixCash"]:
            cap["freeCash"] = max(0.0, cap["freeCash"] - vix_reserve(vix) * cap["totalValue"])
    cap = {"maxPerTicker": sz["maxPerTicker"], "tickerBand": sz["tickerBand"], **cap}
    today = today or date.today()
    out: list[dict] = []
    mkt = ctx.get("market") or playbook.market(ctx)

    # The scan's candidates under the STUDY's rule, in queue order: names without a
    # report inside the put's life first, then by rank() (yield, then symbol, break ties).
    scan = ctx.get("scan") or {}
    report = ctx.get("report") or {}
    scored = {r["sym"]: r for r in (report.get("screened") or report.get("board") or [])}
    picks = []
    for row in scan.get("rows") or []:
        p = study_pick(row)
        if not p:
            continue
        if _dte(p["exp"], today) < 20:
            continue  # a stale scan: the contract is no longer in the window
        er_days = row.get("erDays")
        rk = rank(p, (scored.get(row["sym"]) or {}).get("vrpRatio"))
        rk["earnings"] = er_days if er_days is not None and 0 <= er_days <= p["dte"] else None
        picks.append(((rk["earnings"] is not None, -rk["score"], -p["yield30"], row["sym"]), row, p, rk))
    picks.sort(key=lambda t: t[0])

    # 1. Close at 50% — paired with the replacement the rule would sell with the
    #    freed collateral: the same name if it still pays, else the best-ranked one.
    for o in acct["options"]:
        if o.get("kind") != "csp" or o["side"] != "short" or not o.get("entryPerShare"):
            continue
        captured = (o["entryPerShare"] - o["mark"]) / o["entryPerShare"]
        dte = _dte(o["expiration"], today)
        if captured >= R["closeAt"] and dte > 0:
            rep = _replacement(o, picks, acct, cap)
            out.append({
                "key": f"close|{o['symbol']}|{o['strike']}|{o['expiration']}",
                "kind": "close", "symbol": o["symbol"], "strike": o["strike"], "expiration": o["expiration"],
                "qty": o["qty"], "price": round(o["mark"], 2),
                "title": f"Close {o['qty']} × {o['symbol']} ${o['strike']:g} put ({o['expiration'][5:]})",
                "detail": (f"{round(captured * 100)}% of the {o['entryPerShare']:.2f} credit captured; buy back near {o['mark']:.2f} with {dte} days left. The study closes here every time."
                           + (f" Replace with: sell {rep['qty']} × {rep['symbol']} ${rep['strike']:g} put ({rep['expiration'][5:]}, {rep['dte']}d) at {rep['price']:.2f}, "
                              f"{rep['yield30']:.1f}% per 30 days, {rep['delta']:.2f}Δ{' — same name still pays' if rep['symbol'] == o['symbol'] else ''}." if rep
                              else " Nothing in the scan pays the target for the freed collateral right now.")),
                "amount": round(o["mark"] * MULT * o["qty"], 2),
                "rule": "close at 50%",
                "replacement": rep,
            })

    # 1b. The portfolio hedge: its exits every pass; a buy in the entry window, which
    #     takes its cash before the new puts are sized (the backtest hedged first).
    hedged = hedge_suggestions(ctx, acct_id, acct, cap, vix, today, entries)
    out += hedged
    cap = {**cap, "freeCash": cap["freeCash"] - sum(s["amount"] for s in hedged if s["kind"] == "hedge")}

    # 1c. The playbook's hedge book on top of it: its cash-in ladder every pass, its buys in
    #     the entry window, paid for before the new puts are sized.
    tpv = float((acct.get("summary") or {}).get("totalValue") or 0)
    pb = playbook.suggestions({**ctx, "market": mkt}, acct_id, acct, hedge_high(ctx, acct_id, acct, tpv) if tpv > 0 else 0.0, today, entries)
    out += pb
    # Its pieces are small and bounded by its budget, so cash does not gate them; the puts
    # below get what is left (never less than nothing because of a hedge not yet bought).
    cap = {**cap, "freeCash": min(cap["freeCash"], max(0.0, cap["freeCash"] - sum(s["amount"] for s in pb if s["kind"] == "hedge")))}

    # 1d. LEAPS on assigned shares. Only the paper account trades them (`ctx["paper"]`): for any
    #     other account a long call may be a position of the user's own, so nothing is said about
    #     selling one, and the buy below stays a note. The exit runs every pass: sold when the
    #     shares are gone (called away) or the call gets within 90 days.
    by_sym: dict[str, list[dict]] = {}
    for e in acct["equities"]:
        by_sym.setdefault(e["symbol"], []).append(e)
    if ctx.get("paper"):
        for o in acct["options"]:
            if o["side"] != "long" or o["optionType"] != "call" or o.get("mark") is None:
                continue
            left = _dte(o["expiration"], today)
            gone = sum(e["qty"] for e in by_sym.get(o["symbol"], [])) <= 0
            if not gone and left > R["leapsMinHold"]:
                continue
            px = round(float(o["mark"]), 2)
            out.append({
                "key": f"leaps-close|{o['symbol']}|{o['strike']}|{o['expiration']}",
                "kind": "leaps-close", "symbol": o["symbol"], "strike": o["strike"], "expiration": o["expiration"], "qty": o["qty"], "price": px,
                "title": f"Sell {o['qty']} × {o['symbol']} ${o['strike']:g} call ({o['expiration']})",
                "detail": ("The shares it was bought on are gone." if gone else f"{left} days left: the study sells a LEAPS once it is within {R['leapsMinHold']} days.")
                          + f" Sell near {px:.2f}.",
                "amount": round(px * MULT * o["qty"], 2),
                "rule": "LEAPS on shares",
                "reason": "shares gone" if gone else "near expiration",
            })

    if not entries:
        for s in out:
            s["accountId"] = acct_id
        return out

    # 1e. The buy: one call per 100 shares on a name with no long call, the strike nearest 0.75
    #     delta in the expiration nearest 450 days (420-480 only), at the ask. Bought before the
    #     new puts are sized, as the backtest did, with free cash, which includes the VIX margin
    #     allowance. Not enough for all of them buys what fits; the rest is tried again each day.
    long_calls = {o["symbol"] for o in acct["options"] if o["side"] == "long" and o["optionType"] == "call"}
    leaps_spent = 0.0
    for sym, lots in by_sym.items():
        shares = sum(e["qty"] for e in lots)
        if shares < 100 or sym in long_calls or sym in CASH_EQUIVALENTS:
            continue
        n = int(shares // 100)
        pick = leaps_pick(lots, today)
        why = ""
        if pick:
            each = pick["ask"] * MULT
            left = _dte(pick["exp"], today)
            quote = f"the ${pick['strike']:g} call ({pick['exp']}, {left}d) is {pick['delta']:.2f}Δ at {pick['ask']:.2f}, {_money(each)} a contract"
            if ctx.get("paper"):
                room = cap["freeCash"] - leaps_spent
                k = min(n, int(room // each)) if room > 0 else 0
                if k >= 1:
                    out.append({
                        "key": f"leaps|{sym}|{pick['strike']}|{pick['exp']}",
                        "kind": "leaps", "symbol": sym, "strike": pick["strike"], "expiration": pick["exp"], "qty": k, "price": pick["ask"],
                        "delta": pick["delta"], "dte": left,
                        "title": f"Buy {k} × {sym} ${pick['strike']:g} call ({pick['exp']}, {left}d)",
                        "detail": f"{shares:g} shares with no long call under them: {quote}." + (f" Cash covers {k} of {n}." if k < n else ""),
                        "amount": round(each * k, 2),
                        "rule": "LEAPS on shares",
                    })
                    leaps_spent += each * k
                    continue
                why = f" Today {quote}; free cash is {_money(max(room, 0.0))}, so it waits."
            else:
                why = f" Today {quote}."
        elif any(e.get("leapsChain") for e in lots):
            why = " No expiration is 420–480 days out today, so there is nothing to buy yet."
        out.append({"key": f"note|leaps|{sym}", "kind": "note", "symbol": sym,
                    "title": f"Buy {n} × {sym} ~0.75Δ LEAPS call, ~450 days out",
                    "detail": f"{shares:g} shares with no long call under them. The study pairs each 100 shares with a deep call "
                              f"(0.75 delta, 420–480 days) bought right away — waiting for a MACD turn did worse — and sells it "
                              f"when the shares are called away or it gets within 90 days. Skip this for shares you hold long-term." + why,
                    "rule": "LEAPS on shares"})
    cap = {**cap, "freeCash": cap["freeCash"] - leaps_spent}

    # 2. New CSPs from the scan: every name that qualifies, in queue order.
    # Capital goes in weighted rounds — each round a name takes 1 contract, 2 at
    # rank 65+, 3 at rank 80+ — until the cash or every
    # name's room is used. Plenty of cash: everyone fills to the cap as before;
    # short cash: the better trades get it first, still spread over several names.
    # The playbook's exposure ceiling (backtest run 148): no new put while the account already
    # acts like more stock than the VXN zone allows. Each contract handed out adds its delta.
    ceil = playbook.ceiling(mkt.get("vxn")) if playbook.CEILING_ON else 1.0
    expo = playbook.real_exposure(acct, CASH_EQUIVALENTS) if ceil < 1.0 else 0.0
    acct_value = float(cap.get("totalValue") or 0)
    capped = False
    alloc: dict[str, int] = {}
    spent = 0.0
    progress = True
    while progress:
        progress = False
        for _, row, p, rk in picks:
            sym = row["sym"]
            for _ in range(rk["perRound"]):
                if ceil < 1.0 and acct_value > 0 and expo / acct_value >= ceil:
                    capped = True
                    break
                f = fit(p, sym, acct, {**cap, "freeCash": cap["freeCash"] - spent}, spent, alloc.get(sym, 0) * p["collateral"], stretch=sym not in alloc)
                if f["contracts"] < 1 or f["full"]:
                    break
                alloc[sym] = alloc.get(sym, 0) + 1
                spent += p["collateral"]
                expo += abs(float(p.get("delta") or 0.3)) * float(row.get("price") or p["strike"]) * MULT
                progress = True
    for _, row, p, rk in picks:
        n = alloc.get(row["sym"], 0)
        if n < 1:
            continue
        f = fit(p, row["sym"], acct, cap)  # for the flags (held / adds)
        out.append({
            "key": f"csp|{row['sym']}|{p['strike']}|{p['exp']}",
            "kind": "csp", "symbol": row["sym"], "strike": p["strike"], "expiration": p["exp"],
            "qty": n, "price": _px(p), "delta": p["delta"], "yield30": p["yield30"],
            "title": f"Sell {n} × {row['sym']} ${p['strike']:g} put ({p['exp'][5:]}, {p['dte']}d)",
            "detail": (f"{p['yield30']:.1f}% per 30 days at {_px(p):.2f}, the {_basis(p)} ({p['bid']:.2f}–{p['ask']:.2f}), {p['delta']:.2f}Δ, "
                       f"{p['belowSpotPct']:.1f}% below ${row['price']:.2f}. {_money(p['collateral'] * n)} collateral, {_money(_px(p) * MULT * n)} credit."
                       + _rank_text(rk, p)
                       + (f" Earnings in {rk['earnings']}d — queued after names without a report." if rk["earnings"] is not None else "")
                       + (" Already held — this adds." if f["held"] else "")),
            "amount": round(_px(p) * MULT * n, 2),
            "rule": "4% target",
            "rank": rk["score"],
        })

    # 2b. Out of reach: the best-ranked pick that pays the target but needs more than
    #     the room left, with the cheapest way to fund it (the Quant scan's "Out of
    #     reach" section). A note, not a trade: the backtest found swapping neutral.
    room = max(0.0, min(cap["freeCash"] - spent, cap["buyingPower"] - committed_total(acct) - spent))
    for _, row, p, rk in picks:
        if alloc.get(row["sym"], 0) > 0 or rk["earnings"] is not None or p["collateral"] <= room:
            continue
        plan = swap_plan(row["sym"], p, acct, cap, room, today)
        if plan is None:
            continue  # over its own cap: no swap can help
        out.append({
            "key": f"note|reach|{row['sym']}|{p['strike']}|{p['exp']}",
            "kind": "note", "symbol": row["sym"], "strike": p["strike"], "expiration": p["exp"],
            "title": f"Out of reach: {row['sym']} ${p['strike']:g} put pays {p['yield30']:.1f}%, needs {_money(p['collateral'])}",
            "detail": (f"Rank {round(rk['score'])}, {p['delta']:.2f}Δ, {p['exp'][5:]} ({p['dte']}d). One contract needs {_money(p['collateral'])}; "
                       f"room is {_money(room)}, short by {_money(plan['shortBy'])}. " + plan["text"]),
            "amount": round(p["collateral"], 2),
            "rule": "out of reach",
            "rank": rk["score"],
        })
        break  # one per account: the best-ranked

    # 3. Covered calls on 100+ shares with no call on. And a call that is on but has given up
    #    80% of its credit: bought back and replaced, only when the rule has a call to replace it with.
    called = {o["symbol"] for o in acct["options"] if o["side"] == "short" and o["optionType"] == "call"}
    for sym, lots in by_sym.items():
        shares = sum(e["qty"] for e in lots)
        if shares < 100 or sym in CASH_EQUIVALENTS:
            continue
        basis = sum(e["qty"] * e["avgCost"] for e in lots) / shares
        spent_calls: list[dict] = []
        if sym in called:
            on = [o for o in acct["options"] if o["symbol"] == sym and o["side"] == "short" and o["optionType"] == "call"]
            # Only the plain case: every call sold on the name is a covered call, and every one is spent.
            if any(o.get("kind") != "covered-call" or not o.get("entryPerShare") or o.get("mark") is None
                   or _dte(o["expiration"], today) <= 0
                   or (o["entryPerShare"] - o["mark"]) / o["entryPerShare"] < R["callBuyBack"] for o in on):
                continue
            spent_calls = on
        # Every strike the bridge priced (callChain) when it sent them, as the backtest searched the
        # whole chain; its four 0.30-delta rows otherwise. Those four sit below cost once the
        # shares are under water, which left such shares with no call at all.
        quotes = next((e.get("callChain") for e in lots if e.get("callChain")), None) or lots[0].get("coveredCalls") or []
        ladder = [c for c in quotes if c.get("mark") and R["callMinDte"] <= c["dte"] <= R["callMaxDte"] and c["strike"] >= basis]
        ok = [c for c in ladder if (c["mark"] / basis) / (c["dte"] / 7) >= R["callWeeklyMin"]]
        # A replacement is another contract, never the spent call itself.
        ok = [c for c in ok if not any(abs(c["strike"] - o["strike"]) < 1e-6 and (c.get("exp") == o["expiration"] if c.get("exp") else c["dte"] == _dte(o["expiration"], today))
                                       for o in spent_calls)]
        if not ok:
            continue
        top = max(c["strike"] for c in ok)
        pick = max((c for c in ok if c["strike"] == top), key=lambda c: (c["mark"] / basis) / (c["dte"] / 7))
        n = int(shares // 100)
        for o in spent_calls:
            px = max(0.01, round(float(o["mark"]), 2))
            captured = (o["entryPerShare"] - o["mark"]) / o["entryPerShare"]
            out.append({
                "key": f"cc-close|{sym}|{o['strike']}|{o['expiration']}",
                "kind": "cc-close", "symbol": sym, "strike": o["strike"], "expiration": o["expiration"], "qty": o["qty"], "price": px,
                "title": f"Buy back {o['qty']} × {sym} ${o['strike']:g} call ({o['expiration'][5:]})",
                "detail": (f"{round(captured * 100)}% of the {o['entryPerShare']:.2f} credit is in with {_dte(o['expiration'], today)} days left; buy back near {px:.2f} "
                           f"and sell the ${pick['strike']:g} call ({pick['dte']}d) at {pick['mark']:.2f} in its place. "
                           f"The rule buys a call back at {round(R['callBuyBack'] * 100)}% only when another one pays {R['callWeeklyMin'] * 100:.1f}% of basis a week."),
                "amount": round(px * MULT * o["qty"], 2),
                "rule": f"call buy-back at {round(R['callBuyBack'] * 100)}%",
            })
        out.append({
            "key": f"cc|{sym}|{pick['strike']}|{pick['dte']}",
            "kind": "cc", "symbol": sym, "strike": pick["strike"], "qty": n, "price": pick["mark"], "dte": pick["dte"],
            "title": f"Sell {n} × {sym} ${pick['strike']:g} call, {pick['dte']}d",
            "detail": (f"Furthest strike at or above your ${basis:.2f} basis paying {(pick['mark'] / basis) / (pick['dte'] / 7) * 100:.2f}% of basis a week ({pick['mark']:.2f} × 100 × {n})."
                       + (" Sell it after buying back the call that is on now." if spent_calls else "")),
            "amount": round(pick["mark"] * MULT * n, 2),
            "rule": "covered call",
            **({"expiration": pick["exp"]} if pick.get("exp") else {}),   # the full list carries the real date
        })

    # 4. (LEAPS on assigned shares are step 1e, ahead of the new puts.)

    # 5. Notes: outside the rules.
    if capped:
        out.append({"key": "note|ceiling", "kind": "note", "symbol": "—",
                    "title": f"Exposure ceiling: no more new puts at VXN {mkt['vxn']:.1f}",
                    "detail": f"The account acts like {_money(expo)} of stock (shares, sold puts and long calls at their delta, less covered calls), "
                              f"{expo / acct_value * 100:.0f}% of its {_money(acct_value)}. With VXN at {mkt['vxn']:.1f} the playbook's ceiling is {ceil * 100:.0f}%, "
                              f"so puts that would add to it wait. The ceiling is 70% under VXN 15, 80% under 19, 95% under 25, and none above.",
                    "amount": round(expo, 2), "rule": "exposure ceiling"})
    if cap["freeCash"] < 0:
        out.append({"key": "note|cash", "kind": "note", "symbol": "—",
                    "title": f"Collateral exceeds cash by {_money(-cap['freeCash'])}",
                    "detail": f"{_money(cap['putObligations'])} pledged; margin allowance {round(cap['margin'] * 100)}% at VIX {vix if vix is not None else '?'}"
                              + (f", plus {_money(cap['extraMargin'])} extra margin." if cap.get("extraMargin") else "."),
                    "amount": round(-cap["freeCash"], 2), "rule": "cash-secured"})
    per_name = cap["maxPerTicker"]
    cap_lo = per_name * cap["buyingPower"]
    cap_hi = (per_name + cap["tickerBand"]) * cap["buyingPower"]
    for sym in sorted({o["symbol"] for o in acct["options"]} | {e["symbol"] for e in acct["equities"]}):
        c = committed(sym, acct)
        if c > cap_hi:
            out.append({"key": f"note|cap|{sym}", "kind": "note", "symbol": sym,
                        "title": f"{sym} is {_money(c - cap_lo)} over its cap",
                        "detail": f"{_money(c)} in {sym} against a {_money(cap_lo)} {round(per_name * 100)}% cap ({_money(cap_hi)} stretch).",
                        "amount": round(c - cap_lo, 2), "rule": f"{round(per_name * 100)}% per name"})

    for s in out:
        s["accountId"] = acct_id
    return out
