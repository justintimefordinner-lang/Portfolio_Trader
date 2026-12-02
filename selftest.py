"""selftest.py — offline checks: rules, sizing, dedupe and the file the app reads.
No network: ntfy is replaced with a fake. Exit 0 = all passed."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok    " if cond else "  FAIL  ") + name + (f"  [{detail}]" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def main() -> int:
    work = tempfile.mkdtemp(prefix="trader-selftest-")
    data = os.path.join(work, "data")
    os.makedirs(data)
    os.environ["APP_DATA_DIR"] = data
    os.environ["TRADER_STATE_DIR"] = work
    os.environ["NTFY_TOPIC"] = "selftest"
    os.environ["APP_URL"] = "http://pi:3000"
    import notify
    import suggest
    import trader

    far = (date.today() + timedelta(days=35)).isoformat()
    soon = (date.today() + timedelta(days=12)).isoformat()
    snap = {"data": {"ACC1": {
        "summary": {"totalValue": 1_000_000, "equityValue": 110_000, "cryptoValue": 0, "cash": 0},
        "equities": [
            {"symbol": "AAPL", "qty": 200.0, "avgCost": 180, "price": 200, "coveredCalls": [
                {"targetDte": 14, "dte": 14, "strike": 210, "delta": 0.3, "mark": 2.4, "premPct": 1.2, "annPct": 31, "oi": 100},
                {"targetDte": 21, "dte": 21, "strike": 215, "delta": 0.25, "mark": 2.5, "premPct": 1.25, "annPct": 22, "oi": 100},
                {"targetDte": 30, "dte": 30, "strike": 220, "delta": 0.2, "mark": 3.0, "premPct": 1.5, "annPct": 18, "oi": 100}]},
            {"symbol": "SWVXX", "qty": 70_000, "avgCost": 1, "price": 1},
        ],
        "options": [
            # winner: 60% captured
            {"id": "a", "kind": "csp", "symbol": "HOOD", "optionType": "put", "side": "short", "qty": 2, "strike": 90, "expiration": far, "entryPerShare": 2.0, "mark": 0.8, "delta": -0.1, "theta": 0, "iv": 0.5, "breakeven": 88},
            # not yet
            {"id": "b", "kind": "csp", "symbol": "SOFI", "optionType": "put", "side": "short", "qty": 10, "strike": 16, "expiration": far, "entryPerShare": 0.7, "mark": 0.5, "delta": -0.2, "theta": 0, "iv": 0.5, "breakeven": 15.3},
            # debit spread: must not count as collateral
            {"id": "c", "kind": "put-spread", "symbol": "SMH", "optionType": "put", "side": "short", "qty": 6, "strike": 580, "expiration": far, "entryPerShare": 26.3, "mark": 26.6, "delta": -0.3, "theta": 0, "iv": 0.3, "breakeven": 0},
            {"id": "d", "kind": "put-spread", "symbol": "SMH", "optionType": "put", "side": "long", "qty": 6, "strike": 610, "expiration": far, "entryPerShare": 39.05, "mark": 39.67, "delta": -0.4, "theta": 0, "iv": 0.3, "breakeven": 0},
        ],
        "valueHistory": []}}}
    # Two accounts, named the way the dashboard names them; the second is small.
    snap["accounts"] = [{"id": "ACC1", "nickname": "Trading", "mask": "1234", "type": "MARGIN", "isDefault": True},
                        {"id": "ACC2", "nickname": "Roth", "mask": "5678", "type": "IRA"}]
    snap["data"]["ACC2"] = {"summary": {"totalValue": 50_000, "equityValue": 0, "cryptoValue": 0, "cash": 50_000}, "equities": [], "valueHistory": [],
                            "options": [{"id": "r", "kind": "csp", "symbol": "HOOD", "optionType": "put", "side": "short", "qty": 1, "strike": 80, "expiration": far, "entryPerShare": 1.5, "mark": 0.4, "delta": -0.1, "theta": 0, "iv": 0.5, "breakeven": 78.5}]}
    json.dump(snap, open(os.path.join(data, "snapshot.json"), "w"))
    pick = lambda strike, dte, exp, mark, y, delta, coll: {"exp": exp, "dte": dte, "strike": strike, "bid": mark - 0.05, "ask": mark + 0.05, "mark": mark, "delta": delta, "yield30": y, "annPct": y * 12, "premium": mark * 100, "collateral": coll, "oi": 1000, "volume": 100, "spreadPct": 2.0, "iv": 0.5, "belowSpotPct": 8.0}
    scan = {"meta": {"asOf": "x", "qualifying": 3, "universe": 5, "params": {}}, "rows": [
        {"sym": "KLAC", "price": 200, "pick": pick(185, 35, far, 8.85, 4.8, 0.34, 18_500), "best": None, "reason": "ok", "erDate": None, "erDays": None, "erInWindow": False},
        {"sym": "MU", "price": 1000, "pick": pick(900, 35, far, 45.0, 5.0, 0.33, 90_000), "best": None, "reason": "ok", "erDate": soon, "erDays": 12, "erInWindow": True},
        {"sym": "FTNT", "price": 185, "pick": pick(170, 30, far, 7.0, 4.1, 0.30, 17_000), "best": None, "reason": "ok", "erDate": None, "erDays": None, "erInWindow": False},
        {"sym": "BIG", "price": 2000, "pick": pick(1900, 35, far, 80.0, 4.2, 0.3, 190_000), "best": None, "reason": "ok", "erDate": None, "erDays": None, "erInWindow": False},
    ] + [  # six more that qualify: the backtest took every name with room, so must we
        {"sym": f"X{i}", "price": 50, "pick": pick(45, 35, far, 2.0, 4.4, 0.30, 4_500), "best": None, "reason": "ok", "erDate": None, "erDays": None, "erInWindow": False}
        for i in range(6)
    ] + [  # the page's custom settings moved this pick; the trader must take the study's
        {"sym": "STU", "price": 50, "pick": pick(48, 35, far, 2.5, 5.2, 0.45, 4_800), "study": {**pick(44, 35, far, 1.8, 4.1, 0.28, 4_400), "fill": 1.7, "basis": "quarter"}, "best": None, "reason": "ok", "erDate": None, "erDays": None, "erInWindow": False}
    ]}
    json.dump(scan, open(os.path.join(data, "quant-scan.json"), "w"))
    json.dump({"board": [], "screened": [{"sym": "FTNT", "score": 50, "tier": "S", "vrpRatio": 1.3}, {"sym": "KLAC", "score": 90, "tier": "A", "vrpRatio": 1.0}]}, open(os.path.join(data, "am_report.json"), "w"))
    json.dump({"inputs": {"vix": 16.3}}, open(os.path.join(data, "vix.json"), "w"))

    print("capacity")
    acct = snap["data"]["ACC1"]
    cap = suggest.capacity(acct, 16.3)
    # cash = 1,000,000 − 110,000 − optionsNet(2×−80 ... ) ; collateral 18,000+16,000; debit spread holds nothing
    options_net = (-0.8 * 200) + (-0.5 * 1000) + (-26.6 * 600) + (39.67 * 600)
    expect = (1_000_000 - 110_000 - options_net) + 70_000 - (18_000 + 16_000)
    check("free cash backs the short book out once and holds nothing for a debit spread", abs(cap["freeCash"] - expect) < 1, f"{cap['freeCash']:.0f} vs {expect:.0f}")
    check("no margin allowance under VIX 20", cap["margin"] == 0)
    check("VIX 27 -> 25% allowance", suggest.vix_margin(27) == 0.25)

    print("suggestions")
    sug = suggest.build(suggest.load_context(data), None, today=date.today())
    kinds = {(s["kind"], s["symbol"]) for s in sug}
    check("HOOD put at 60% -> close", ("close", "HOOD") in kinds)
    check("SOFI put at 29% -> no close", ("close", "SOFI") not in kinds)
    check("BIG skipped: one contract is over the per-name cap", ("csp", "BIG") not in kinds)
    csps = [s for s in sug if s["kind"] == "csp"]
    check("every qualifying name is suggested — no cap on the count", len(csps) == 10, str([s["symbol"] for s in csps]))
    mu = next((s for s in csps if s["symbol"] == "MU"), None)
    check("MU (earnings inside the put) is not skipped: queued last and says why", mu is not None and csps[-1]["symbol"] == "MU" and "Earnings in 12d" in mu["detail"], str([s["symbol"] for s in csps]))

    print("ranking")
    base = pick(170, 30, far, 7.0, 4.1, 0.30, 17_000)
    rk = suggest.rank(base, 1.3)
    check("rank: 2% spread, deep OI, 0.30Δ, IV/RV 1.3 -> 70, two contracts a round", rk["score"] == 70.0 and rk["perRound"] == 2, str(rk))
    check("rank: a 20% spread scores lower than a 2% one", suggest.rank({**base, "spreadPct": 20.0}, 1.3)["score"] < rk["score"])
    check("rank: reaching 4% at 0.15Δ beats reaching it at 0.30Δ", suggest.rank({**base, "delta": 0.15}, 1.3)["score"] > rk["score"])
    check("rank: unknown IV/RV counts as the middle", suggest.rank(base, None)["vrp"] == 0.5)
    stu = next((s for s in csps if s["symbol"] == "STU"), None)
    check("the trader takes the study's pick, not the page's custom one", stu is not None and stu["strike"] == 44, str(stu and (stu["strike"], stu["qty"])))
    check("the suggestion prices at the scan's assumed fill and names the band", stu is not None and stu["price"] == 1.7 and "at 1.70, the ¼ up from the bid (1.75–1.85)" in stu["detail"] and stu["amount"] == round(1.7 * 100 * stu["qty"], 2), str(stu and (stu["price"], stu["amount"], stu["detail"][:80])))
    hood_close = next(s for s in sug if s["kind"] == "close" and s["symbol"] == "HOOD")
    rep = hood_close.get("replacement")
    check("a close is paired with the best-ranked replacement, sized to the freed collateral", rep is not None and rep["symbol"] == "FTNT" and rep["qty"] == 1 and "Replace with: sell 1 × FTNT $170 put" in hood_close["detail"], str(rep))
    order = [s["symbol"] for s in csps]
    check("queue follows the rank, not the Brief score: FTNT (70) first, KLAC (0.34Δ, IV/RV 1.0) after the X names", order[0] == "FTNT" and order.index("KLAC") > order.index("X5"), str(order))
    ftnt = next(s for s in csps if s["symbol"] == "FTNT")
    check("the detail explains the rank", "Rank 70 (spread 2% of mid, 0.30Δ to reach the target, IV/RV 1.30)" in ftnt["detail"] and ftnt["rank"] == 70.0, ftnt["detail"])
    tight = {s["symbol"]: s["qty"] for s in suggest.build(suggest.load_context(data), None, today=date.today(), cap={**cap, "freeCash": 20_000}) if s["kind"] == "csp"}
    check("$20k: room for one put — the best-ranked name (FTNT) gets it", tight == {"FTNT": 1}, str(tight))
    reach = [s for s in suggest.build(suggest.load_context(data), None, today=date.today(), cap={**cap, "freeCash": 20_000}) if s["rule"] == "out of reach"]
    check("$20k: one out-of-reach note, the best-ranked name that didn't fit (STU), funded by closing the HOOD winner", len(reach) == 1 and reach[0]["symbol"] == "STU" and "close 1 × HOOD $90" in reach[0]["detail"] and "pays, about +" in reach[0]["detail"], str([(s["symbol"], s["detail"][:160]) for s in reach]))
    rr = {s["symbol"]: s["qty"] for s in suggest.build(suggest.load_context(data), None, today=date.today(), cap={**cap, "freeCash": 60_000}) if s["kind"] == "csp"}
    check("$60k: FTNT (rank 70) takes two in its round, then one each down the queue", rr == {"FTNT": 2, "STU": 1, "X0": 1, "X1": 1, "X2": 1, "X3": 1}, str(rr))
    closes_only = suggest.build(suggest.load_context(data), None, today=date.today(), entries=False)
    check("outside the window only closes are built", {s["kind"] for s in closes_only} == {"close"}, str({s["kind"] for s in closes_only}))
    klac = next(s for s in csps if s["symbol"] == "KLAC")
    check("KLAC sized to 5 contracts under the $100k per-name cap", klac["qty"] == 5, str(klac["qty"]))
    cc = next((s for s in sug if s["kind"] == "cc"), None)
    # 215/21d pays 2.5/180/3 = 0.46%/wk, under the floor; 210/14d pays 0.67%/wk. 30d is outside 7–21.
    check("AAPL covered call: furthest strike paying 0.5%/wk, 7-21d", cc is not None and cc["strike"] == 210 and cc["qty"] == 2, json.dumps(cc)[:120] if cc else "none")
    # With the bridge's full list of strikes the pick is the furthest one that pays, not the furthest of four:
    # 225/14d pays 1.9/180/2 = 0.53%/wk and wins; 230/14d pays 0.33%; 240/21d has no quote.
    snap_cc = json.loads(json.dumps(snap))
    snap_cc["data"]["ACC1"]["equities"][0]["callChain"] = [
        {"dte": 14, "exp": soon, "strike": 210, "bid": 2.3, "mark": 2.4}, {"dte": 14, "exp": soon, "strike": 225, "bid": 1.8, "mark": 1.9},
        {"dte": 14, "exp": soon, "strike": 230, "bid": 1.1, "mark": 1.2}, {"dte": 21, "exp": soon, "strike": 240, "bid": 0.0, "mark": 0.0},
        {"dte": 5, "exp": soon, "strike": 235, "bid": 3.0, "mark": 3.0}]
    cc2 = next((s for s in suggest.build({**suggest.load_context(data), "snapshot": {**suggest.load_context(data)["snapshot"], "data": snap_cc["data"]}}, "ACC1", today=date.today()) if s["kind"] == "cc"), None)
    check("with every strike on file the call is the furthest one paying 0.5%/wk: 225, not the 0.30-delta 210", cc2 is not None and cc2["strike"] == 225 and cc2["price"] == 1.9, json.dumps(cc2)[:160] if cc2 else "none")

    # A covered call that has given up 80% of its credit is bought back, when another call pays.
    def with_call(mark: float, kind: str = "covered-call", quotes: bool = True) -> list[dict]:
        d = json.loads(json.dumps(snap))
        d["data"]["ACC1"]["options"].append({"id": "k", "kind": kind, "symbol": "AAPL", "optionType": "call", "side": "short", "qty": 2, "strike": 205, "expiration": soon,
                                             "entryPerShare": 2.0, "mark": mark, "delta": 0.1, "theta": 0, "iv": 0.3, "breakeven": 0})
        if not quotes:
            d["data"]["ACC1"]["equities"][0]["coveredCalls"] = []
        base = suggest.load_context(data)
        return [s for s in suggest.build({**base, "snapshot": {**base["snapshot"], "data": d["data"]}}, "ACC1", today=date.today()) if s["kind"] in ("cc", "cc-close")]
    bb = with_call(0.3)
    check("a call 85% spent is bought back, and the 210 call is sold in its place, in that order",
          [(s["kind"], s["strike"]) for s in bb] == [("cc-close", 205), ("cc", 210)] and bb[0]["price"] == 0.3 and bb[0]["qty"] == 2 and bb[0]["amount"] == 60.0
          and bb[0]["rule"] == "call buy-back at 80%" and "85% of the 2.00 credit" in bb[0]["detail"] and "sell the $210 call (14d) at 2.40" in bb[0]["detail"]
          and "after buying back" in bb[1]["detail"], str([(s["kind"], s.get("strike"), s["detail"][:120]) for s in bb]))
    check("a call 75% spent stays on, and no second call is sold over it", with_call(0.5) == [], str(with_call(0.5)))
    check("a spent call with nothing to replace it stays on", with_call(0.3, quotes=False) == [])
    check("a spread's sold call is never bought back on its own", with_call(0.3, kind="call-spread") == [])

    print("LEAPS on shares")
    lx = lambda d: (date.today() + timedelta(days=d)).isoformat()
    lrow = lambda d, strike, ask, delta: {"exp": lx(d), "dte": d, "strike": strike, "bid": ask - 1.0, "ask": ask, "mark": ask - 0.5, "delta": delta, "iv": 0.4}
    lchain = [lrow(445, 150, 56.0, 0.82), lrow(445, 160, 49.0, 0.76), lrow(445, 170, 43.0, 0.70), lrow(400, 165, 41.0, 0.75)]
    lcall = lambda d: {"id": "L1", "kind": "leap-call", "symbol": "AAPL", "optionType": "call", "side": "long", "qty": 3, "strike": 160, "expiration": lx(d),
                       "entryPerShare": 49.0, "mark": 50.0, "delta": 0.76, "theta": 0, "iv": 0.4, "breakeven": 0}

    def lbuild(free: float, rows: list | None = lchain, paper_acct: bool = True, shares: int = 300, opts: list | None = None, entries: bool = True) -> list[dict]:
        acct_l = {"summary": {"totalValue": 500_000, "equityValue": shares * 200, "cryptoValue": 0, "cash": 100_000}, "valueHistory": [], "options": opts or [],
                  "equities": [{"symbol": "AAPL", "qty": shares, "avgCost": 180, "price": 200, **({"leapsChain": rows} if rows else {})}] if shares else []}
        lctx = {**suggest.load_context(data), "snapshot": {"data": {"LP": acct_l}}, **({"paper": True} if paper_acct else {})}
        lcap = {"totalValue": 500_000, "margin": 0.0, "extraMargin": 0.0, "buyingPower": 500_000, "freeCash": free, "putObligations": 0.0}
        return [s for s in suggest.build(lctx, "LP", today=date.today(), entries=entries, cap=lcap) if s["kind"] in ("leaps", "leaps-close") or s["key"].startswith("note|leaps|")]
    l1 = lbuild(200_000)
    check("paper: 300 shares, no long call -> 3 of the 0.76-delta call in the 445-day expiration, at the ask",
          len(l1) == 1 and l1[0]["kind"] == "leaps" and l1[0]["strike"] == 160 and l1[0]["expiration"] == lx(445) and l1[0]["qty"] == 3 and l1[0]["price"] == 49.0 and l1[0]["amount"] == 14_700.0, str(l1))
    l2 = lbuild(10_000)
    check("paper: cash for two of the three buys two and says so", len(l2) == 1 and l2[0]["kind"] == "leaps" and l2[0]["qty"] == 2 and "Cash covers 2 of 3." in l2[0]["detail"], str(l2))
    l3 = lbuild(3_000)
    check("paper: cash for none leaves a note that it waits", len(l3) == 1 and l3[0]["kind"] == "note" and "so it waits" in l3[0]["detail"], str(l3))
    l4 = lbuild(200_000, paper_acct=False)
    check("any other account: a note that names the contract, never a trade", len(l4) == 1 and l4[0]["kind"] == "note" and l4[0]["key"] == "note|leaps|AAPL" and "the $160 call" in l4[0]["detail"], str(l4))
    l5 = lbuild(200_000, rows=[lrow(400, 165, 41.0, 0.75)])
    check("no expiration 420-480 days out: nothing bought, and the note says why", len(l5) == 1 and l5[0]["kind"] == "note" and "No expiration is 420–480 days out today" in l5[0]["detail"], str(l5))
    check("a name that has its call gets neither a buy nor a note, and a far-dated call is kept", lbuild(200_000, opts=[lcall(430)]) == [])
    l6 = lbuild(200_000, shares=0, opts=[lcall(430)], entries=False)
    check("paper: shares gone -> the call is sold, on any pass", len(l6) == 1 and l6[0]["kind"] == "leaps-close" and l6[0]["reason"] == "shares gone" and l6[0]["price"] == 50.0 and l6[0]["qty"] == 3, str(l6))
    l7 = lbuild(200_000, opts=[lcall(80)], entries=False)
    check("paper: within 90 days -> the call is sold", len(l7) == 1 and l7[0]["kind"] == "leaps-close" and l7[0]["reason"] == "near expiration", str(l7))
    check("any other account is never told to sell a long call", lbuild(200_000, paper_acct=False, shares=0, opts=[lcall(80)], entries=False) == [])
    under = json.loads(json.dumps(snap_cc))
    under["data"]["ACC1"]["equities"][0].update({"avgCost": 228, "price": 200})
    cc3 = next((s for s in suggest.build({**suggest.load_context(data), "snapshot": {**suggest.load_context(data)["snapshot"], "data": under["data"]}}, "ACC1", today=date.today()) if s["kind"] == "cc"), None)
    check("shares under water: no strike at or above cost pays 0.5%/wk, so no call is sold below cost", cc3 is None, json.dumps(cc3)[:160] if cc3 else "none")
    leaps = [s for s in sug if s["key"].startswith("note|leaps|")]
    check("AAPL 200 shares, no long call: a note to buy 2 ~0.75Δ ~450-day LEAPS", [s["symbol"] for s in leaps] == ["AAPL"] and leaps[0]["title"].startswith("Buy 2 × AAPL ~0.75Δ LEAPS"), str([s["title"] for s in leaps]))
    check("no other notes when inside the rules", not [s for s in sug if s["kind"] == "note" and not s["key"].startswith("note|leaps|")])

    print("sizing settings (shared with the Quant pages)")
    sz0 = suggest.sizing(suggest.load_context(data), "ACC2")
    check("no settings file: the study's sizing", sz0 == {"maxPerTicker": 0.10, "tickerBand": 0.05, "vixMargin": True, "vixCash": False, "extraMargin": 0.0}, str(sz0))
    acct2 = snap["data"]["ACC2"]
    base2 = suggest.capacity(acct2, None)
    more2 = suggest.capacity(acct2, None, extra=20_000)
    check("extra margin adds to buying power and free cash alike", more2["buyingPower"] - base2["buyingPower"] == 20_000 and more2["freeCash"] - base2["freeCash"] == 20_000, f"{base2} -> {more2}")
    json.dump({"maxPerTicker": 0.2, "vixMargin": False, "vixCash": True, "extraMargin": {"ACC2": 25_000, "ACC1": "junk"}}, open(os.path.join(data, "quant-settings.json"), "w"))
    ctx_s = suggest.load_context(data)
    sz2 = suggest.sizing(ctx_s, "ACC2")
    check("settings file read: 20% per name, VIX margin off, cash reserve on, $25k extra for ACC2 only", sz2["maxPerTicker"] == 0.2 and not sz2["vixMargin"] and sz2["vixCash"] and sz2["extraMargin"] == 25_000 and suggest.sizing(ctx_s, "ACC1")["extraMargin"] == 0.0, str(sz2))
    check("VIX cash reserve: band midpoint (16.3 -> 22.5%)", suggest.vix_reserve(16.3) == 0.225)
    # ACC2: $50k account. 20% cap with $25k extra = $15k per name; reserve 22.5% of $50k held back.
    sug_s = suggest.build(ctx_s, "ACC2", today=date.today())
    ftnt2 = next((s for s in sug_s if s["kind"] == "csp" and s["symbol"] == "FTNT"), None)
    check("ACC2 with extra margin and a 20% cap now fits FTNT's $17k put (it couldn't at $5k a name)", ftnt2 is not None and ftnt2["qty"] == 1, str([(s["symbol"], s["qty"]) for s in sug_s if s["kind"] == "csp"]))
    os.remove(os.path.join(data, "quant-settings.json"))

    print("pushes + the file")
    sent_bodies: list[dict] = []
    notify.push = lambda s, cfg=None, timeout=15.0: (sent_bodies.append(s) or True)  # type: ignore[assignment]
    mkt = datetime(2026, 10, 1, 18, 0, tzinfo=timezone.utc)  # a Thursday, 14:00 ET: the paper book only trades in market hours
    sug2 = suggest.build(suggest.load_context(data), "ACC2", today=date.today())
    check("second account: its own close, and one-lot puts under its smaller cap", len([s for s in sug2 if s["kind"] == "csp"]) == 7 and ("close", "HOOD") in {(s["kind"], s["symbol"]) for s in sug2}, str([(s["kind"], s["symbol"], s.get("qty")) for s in sug2]))
    total = len(sug) + len(sug2)
    json.dump({"csp|KLAC|185|" + far: {"at": time.time(), "price": 8.85}}, open(trader.SENT_FILE, "w"))  # a receipt from before accounts were named
    r1 = trader.run_once(force=True, now=time.time(), entries=True, when=mkt)
    check("first pass pushes every new suggestion for every account (one old receipt migrated)", r1["pushed"] == total - 1 and r1["accounts"] == 2, f"{r1} vs {total}")
    check("every push names its account; keys carry the account", all(b.get("account") in ("Trading", "Roth") for b in sent_bodies) and all(b["key"].startswith(("ACC1|", "ACC2|")) for b in sent_bodies), str([(b.get("account"), b["key"]) for b in sent_bodies][:3]))
    r2 = trader.run_once(force=True, now=time.time() + 60, entries=True, when=mkt)
    check("second pass a minute later pushes nothing", r2["pushed"] == 0, str(r2))
    # 10:00 ET, before the window: closes only, and the morning's puts are NOT expired by their absence
    before = datetime(2026, 10, 1, 14, 0, tzinfo=timezone.utc)
    r2b = trader.run_once(force=True, now=time.time() + 120, when=before)
    doc = json.load(open(os.path.join(data, "trade-suggestions.json")))
    check("before the window: closes only, puts from the window still stand", r2b["entries"] is False and all(s["status"] == "new" for s in doc["suggestions"] if s["kind"] == "csp"), str(r2b))
    # 11:30 ET, the 11:00 slot, with a scan that is not fresh: wait, and ask the bridge for one
    trader.INBOX_DIR = os.path.join(work, "inbox")
    os.makedirs(trader.INBOX_DIR)
    inwin = datetime(2026, 10, 1, 15, 30, tzinfo=timezone.utc)
    r2c = trader.run_once(force=True, now=time.time() + 180, when=inwin)
    check("in a slot with a stale scan: waiting, scan requested", r2c.get("waiting") == "scan" and os.path.exists(os.path.join(trader.INBOX_DIR, "quant_scan")), str(r2c))
    check("while waiting, a stale scan has not landed", not trader.scan_landed(inwin))
    scan["meta"]["asOf"] = "2026-10-01T15:05:00+00:00"
    json.dump(scan, open(os.path.join(data, "quant-scan.json"), "w"))
    check("the requested scan lands: the waiting loop sees it before the next tick", trader.scan_landed(inwin))
    r2d = trader.run_once(force=True, now=time.time() + 240, when=inwin)
    check("in a slot with a fresh scan: entries built", r2d["entries"] is True, str(r2d))
    check("once the slot is served, the scan no longer counts as landed", not trader.scan_landed(inwin))
    r2e = trader.run_once(force=True, now=time.time() + 300, when=datetime(2026, 10, 1, 15, 40, tzinfo=timezone.utc))
    check("later in the same slot: closes only (a slot is served once)", r2e["entries"] is False and not r2e.get("waiting"), str(r2e))
    r2f = trader.run_once(force=True, now=time.time() + 360, when=datetime(2026, 10, 1, 16, 5, tzinfo=timezone.utc))
    check("the 12:00 slot wants a scan of its own: waiting again", r2f.get("waiting") == "scan", str(r2f))
    r3 = trader.run_once(force=True, now=time.time() + 25 * 3600, entries=True, when=mkt)
    check("a day later, still-standing suggestions are re-sent for every account", r3["pushed"] == total, f"{r3} vs {total}")
    open(os.path.join(data, "trader-run"), "w").close()
    sent_bodies.clear()
    check("Run now: marker consumed, full pass", trader.run_requested() and not os.path.exists(os.path.join(data, "trader-run")) and json.load(open(os.path.join(data, "trade-suggestions.json")))["meta"]["lastPass"] == "run now")
    doc = json.load(open(os.path.join(data, "trade-suggestions.json")))
    check("file lists them as new with pushedAt", all(s["status"] == "new" and s.get("pushedAt") for s in doc["suggestions"]))
    acc1_puts = sorted((s for s in doc["suggestions"] if s["kind"] == "csp" and s["key"].startswith("ACC1|")), key=lambda s: s["seq"])
    check("each row carries its build position; ACC1's puts by seq are the ranked queue (FTNT first, MU last)", acc1_puts and acc1_puts[0]["symbol"] == "FTNT" and acc1_puts[-1]["symbol"] == "MU", str([(s["symbol"], s.get("seq")) for s in acc1_puts]))
    # the app marks one as done; the trader respects it and stops pushing it
    json.dump({klac["key"]: {"status": "done", "at": datetime.now().isoformat()}}, open(os.path.join(data, "trade-feedback.json"), "w"))
    sent_bodies.clear()
    trader.run_once(force=True, now=time.time() + 50 * 3600, entries=True, when=mkt)
    doc = json.load(open(os.path.join(data, "trade-suggestions.json")))
    kkey = "ACC1|" + klac["key"]  # the verdict was written with the old key; it is migrated too
    check("app's verdict wins and silences the push", next(s for s in doc["suggestions"] if s["key"] == kkey)["status"] == "done" and not any(b["key"] == kkey for b in sent_bodies))
    # a suggestion that stops applying is marked expired, not deleted
    scan["rows"] = [r for r in scan["rows"] if r["sym"] != "FTNT"]
    json.dump(scan, open(os.path.join(data, "quant-scan.json"), "w"))
    trader.run_once(force=True, now=time.time() + 50 * 3600, entries=True, when=mkt)
    doc = json.load(open(os.path.join(data, "trade-suggestions.json")))
    check("gone from the scan -> expired, kept in the log", next(s for s in doc["suggestions"] if s["symbol"] == "FTNT" and s["kind"] == "csp")["status"] == "expired")
    # the pass log the Trader page shows
    trader.note_pass("auto", {"skipped": "market closed"})
    trader.note_pass("auto", {"skipped": "market closed"})
    trader.note_pass("auto", {"active": 3, "pushed": 1, "entries": False, "waiting": "scan", "accounts": 2})
    trader.note_pass("run now", {"active": 3, "pushed": 0, "entries": True})
    plog = json.load(open(os.path.join(data, "trade-suggestions.json")))["meta"].get("passes") or []
    check("pass log: repeated skips collapse; waiting and run-now passes are recorded", [(p["kind"], p.get("skipped"), p.get("count"), p.get("waiting"), p.get("entries")) for p in plog[-3:]] == [("auto", "market closed", 2, None, None), ("auto", None, None, "scan", False), ("run now", None, None, None, True)], str(plog))
    open(os.path.join(work, "paused"), "w").close()
    sent_bodies.clear()
    trader.run_once(force=True, now=time.time() + 80 * 3600, entries=True, when=mkt)
    check("paused: nothing pushed", not sent_bodies)

    print("paper account")
    import paper
    paper.ENABLED = True
    pday = date(2026, 10, 1)
    paper.run(suggest.load_context(data), data, entries=True, today=pday, vix=16.3)
    mdoc = json.load(open(os.path.join(data, "manual_positions.json")))
    pacct = next(a for a in mdoc["accounts"] if a["id"] == paper.PAPER_ID)
    puts = [p for p in pacct["positions"] if p["type"] == "option" and p["optionType"] == "put"]
    # (the passes above already ran the paper book, so FTNT was sold before it left the scan)
    check("Auto Trader created with $400k and every qualifying put sold", pacct["label"] == "Auto Trader" and len(puts) == 9, f"{len(puts)} puts: {[p['symbol'] for p in puts]}")
    coll = sum(p["strike"] * 100 * p["qty"] for p in puts)
    check("cash dropped by the collateral (manual model: a put is collateral + P/L)", abs(pacct["cash"] - (400_000 - coll)) < 1, f"{pacct['cash']:.0f} vs {400_000 - coll:.0f}")
    paper.run(suggest.load_context(data), data, entries=True, today=pday, vix=16.3)
    pacct = next(a for a in json.load(open(os.path.join(data, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    check("a second entries pass the same day adds nothing (bridge view lagging)", len(pacct["positions"]) == 9, str(len(pacct["positions"])))
    # Expiry and a 50% close, driven by the bridge's priced view of the account.
    klac = next(p for p in pacct["positions"] if p["symbol"] == "KLAC")
    pacct["positions"] += [
        {"id": "exp1", "type": "option", "symbol": "HOOD", "optionType": "put", "side": "short", "qty": 1, "strike": 90, "expiration": "2026-09-25", "premium": 2.0, "openedAt": "2026-09-01"},
        {"id": "exp2", "type": "option", "symbol": "SOFI", "optionType": "put", "side": "short", "qty": 2, "strike": 16, "expiration": "2026-09-25", "premium": 0.7, "openedAt": "2026-09-01"},
    ]
    paper.save_account(data, pacct)
    cash0 = pacct["cash"]
    opt = lambda pid, sym, strike, exp, entry, mark, under, qty: {"id": f"{paper.PAPER_ID}:{pid}", "kind": "csp", "symbol": sym, "optionType": "put", "side": "short", "qty": qty, "strike": strike, "expiration": exp, "entryPerShare": entry, "mark": mark, "delta": -0.2, "theta": 0, "iv": 0.5, "breakeven": 0, "underlyingPrice": under}
    view = {"data": {paper.PAPER_ID: {"summary": {"totalValue": 401_000, "equityValue": 0, "cryptoValue": 0, "cash": cash0}, "equities": [], "valueHistory": [], "options": [
        opt("exp1", "HOOD", 90, "2026-09-25", 2.0, 5.0, 85.0, 1),
        opt("exp2", "SOFI", 16, "2026-09-25", 0.7, 0.0, 17.0, 2),
        opt(klac["id"], "KLAC", 185, klac["expiration"], 8.85, 4.0, 200.0, klac["qty"]),
    ]}}}
    os.makedirs(os.path.join(data, "manual"), exist_ok=True)
    json.dump(view, open(os.path.join(data, "manual", "snapshot.json"), "w"))
    pm = paper.run(suggest.load_context(data), data, entries=False, today=pday, vix=16.3)
    pacct = next(a for a in json.load(open(os.path.join(data, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    hood_shares = next((p for p in pacct["positions"] if p["type"] == "stock" and p["symbol"] == "HOOD"), None)
    check("ITM put assigned: 100 shares at strike − premium", hood_shares is not None and hood_shares["qty"] == 100 and hood_shares["avgCost"] == 88.0, str(hood_shares))
    check("OTM put expired, KLAC closed at 50%: both gone", not any(p.get("id") in ("exp1", "exp2", klac["id"]) for p in pacct["positions"]))
    expect_cash = cash0 + 2.0 * 100 + (16 + 0.7) * 100 * 2 + 185 * 100 * klac["qty"] + (8.85 - 4.0) * 100 * klac["qty"]
    check("cash: premium kept on assignment, collateral + premium on expiry, collateral + gain on the close", abs(pacct["cash"] - expect_cash) < 1, f"{pacct['cash']:.0f} vs {expect_cash:.0f}")
    closed = json.load(open(os.path.join(data, "manual", "csp-closed.json")))["closed"]
    check("three CSP round-trips booked to the paper account", len(closed) == 3 and all(r["accountId"] == paper.PAPER_ID for r in closed) and {r["outcome"] for r in closed} == {"assigned", "expired", "closed_profit"}, str([(r["symbol"], r["outcome"], r["realizedPnl"]) for r in closed]))
    plog = json.load(open(os.path.join(data, "trader-paper.json")))
    check("trade log written with a summary", plog["meta"]["label"] == "Auto Trader" and len(plog["trades"]) == 9 + 3 and pm["shareLots"] == 1 and pm["puts"] == 8, str(plog["meta"]))
    before = json.load(open(os.path.join(data, "manual_positions.json")))
    pm2 = paper.run(suggest.load_context(data), data, entries=True, today=pday, vix=16.3, market_open=False)
    check("market closed: the paper book is untouched, pass noted as skipped", pm2.get("skipped") and json.load(open(os.path.join(data, "manual_positions.json"))) == before, str(pm2.get("skipped")))
    # Undo everything booked in the last minute: the sales come off and the cash comes back; settlements stay.
    cash_before_undo = pacct["cash"]
    since = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(timespec="seconds")
    lines = paper.undo(data, since)
    pacct = next(a for a in json.load(open(os.path.join(data, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    puts_left = [p for p in pacct["positions"] if p["type"] == "option" and p["optionType"] == "put"]
    check("undo: the window's put sales are unwound, collateral returned, settlements kept", not puts_left and pacct["cash"] > cash_before_undo and any(l.startswith("kept") for l in lines) and sum(1 for l in lines if l.startswith("undid")) >= 8, f"{len(puts_left)} puts left; {lines[:3]}")

    print("portfolio hedge")
    H0 = dict(suggest.H)
    hx = (date.today() + timedelta(days=270)).isoformat()
    hy = (date.today() + timedelta(days=200)).isoformat()
    hz = (date.today() + timedelta(days=400)).isoformat()
    hput = lambda exp, dte, strike, ask: {"exp": exp, "dte": dte, "strike": strike, "bid": ask - 1, "ask": ask, "mark": ask - 0.5, "delta": -0.2, "oi": 1000, "belowSpotPct": round((1 - strike / 600) * 100, 1)}
    hedge_chain = {"sym": "SMH", "price": 600.0, "puts": [hput(hy, 200, 545, 15.0), hput(hx, 270, 540, 21.0), hput(hx, 270, 520, 14.0), hput(hz, 400, 540, 30.0)]}
    hacct = lambda tpv, opts=(): {"summary": {"totalValue": tpv, "equityValue": 900_000, "cryptoValue": 0, "cash": 0}, "valueHistory": [],
                                  "equities": [{"symbol": "NVDA", "qty": 5000, "avgCost": 150, "price": 180}],
                                  "options": [{"id": "h1", "kind": "csp", "symbol": "MU", "optionType": "put", "side": "short", "qty": 10, "strike": 100, "expiration": far, "entryPerShare": 4.0, "mark": 3.5, "delta": -0.3, "theta": 0, "iv": 0.5, "breakeven": 96}] + list(opts)}
    hctx = lambda tpv, vix=16.3, opts=(): {"snapshot": {"data": {"HED": hacct(tpv, opts)}, "accounts": [{"id": "HED", "nickname": "Hedge", "mask": "0001", "type": "MARGIN"}]},
                                            "scan": {**scan, "hedge": hedge_chain}, "report": None, "vix": {"inputs": {"vix": vix}}, "settings": None, "hwm": {}}
    ctx1 = hctx(2_000_000)
    h = [s for s in suggest.build(ctx1, "HED", today=date.today(), entries=True) if s["kind"] == "hedge"]
    # committed: $900k of shares + $100k of collateral = $1.0M; half = $500k; / (600 x 100) = 8 contracts
    check("at a new high, VIX 16, 50% invested: buy 8 x SMH 540 put ~270d (10% OTM, nearest the 180-365 midpoint)", len(h) == 1 and h[0]["qty"] == 8 and h[0]["strike"] == 540 and h[0]["expiration"] == hx and h[0]["price"] == 21.0 and h[0]["amount"] == 16_800, str(h))
    check("the high-water mark is recorded", ctx1["hwm"]["HED"]["high"] == 2_000_000, str(ctx1.get("hwm")))
    ctx2 = {**hctx(1_850_000), "hwm": {"HED": {"high": 2_000_000}}}
    check("7.5% under the high: no hedge, and the mark stands", not [s for s in suggest.build(ctx2, "HED", today=date.today(), entries=True) if s["kind"] == "hedge"] and ctx2["hwm"]["HED"]["high"] == 2_000_000)
    ctx3 = {**hctx(1_950_000), "hwm": {"HED": {"high": 2_000_000}}}
    check("2.5% under the high: near enough to hedge", any(s["kind"] == "hedge" for s in suggest.build(ctx3, "HED", today=date.today(), entries=True)))
    ctx_h = hctx(2_000_000)
    ctx_h["snapshot"]["data"]["HED"]["valueHistory"] = [{"label": "2026-01-05", "value": 2_400_000}, {"label": "2026-06-01", "value": 2_100_000}]
    check("the value history sets the mark: $2.0M today is 16.7% under a $2.4M high -> no hedge, mark $2.4M", not [s for s in suggest.build(ctx_h, "HED", today=date.today(), entries=True) if s["kind"] == "hedge"] and ctx_h["hwm"]["HED"]["high"] == 2_400_000 and ctx_h["hwm"]["HED"]["source"] == "history", str(ctx_h.get("hwm")))
    ctx_s = {**hctx(2_000_000), "hwm": {"HED": {"high": 1_900_000}}}
    ctx_s["snapshot"]["data"]["HED"]["valueHistory"] = [{"label": "x", "value": 2_300_000}]
    check("a stored mark below the history is raised to it (the install-day seed is forgotten)", not [s for s in suggest.build(ctx_s, "HED", today=date.today(), entries=True) if s["kind"] == "hedge"] and ctx_s["hwm"]["HED"]["high"] == 2_300_000, str(ctx_s.get("hwm")))
    check("VIX 22: no hedge", not [s for s in suggest.build(hctx(2_000_000, vix=22.0), "HED", today=date.today(), entries=True) if s["kind"] == "hedge"])
    check("outside the entry window: no hedge buy", not [s for s in suggest.build(hctx(2_000_000), "HED", today=date.today(), entries=False) if s["kind"] == "hedge"])
    lot = lambda mark, exp, qty=4: {"id": "hl", "kind": "other", "symbol": "SMH", "optionType": "put", "side": "long", "qty": qty, "strike": 540, "expiration": exp, "entryPerShare": 20.0, "mark": mark, "delta": -0.2, "theta": 0, "iv": 0.2, "breakeven": 520, "underlyingPrice": 600,
                                    "openedAt": (date.today() - timedelta(days=120)).isoformat()}
    h4 = [s for s in suggest.build(hctx(2_000_000, opts=[lot(22.0, hx)]), "HED", today=date.today(), entries=True) if s["kind"].startswith("hedge")]
    check("4 contracts already on: top up to the half with 4 more, no exit yet", [(s["kind"], s["qty"]) for s in h4] == [("hedge", 4)], str(h4))
    h5w = [s for s in suggest.build(hctx(2_000_000, opts=[lot(42.0, hx, qty=10)]), "HED", today=date.today(), entries=False) if s["kind"] == "hedge-close"]
    check("by default the hedge is one lot: at 2.1x nothing is sold yet", not suggest.H["ladder"] and not h5w, str(h5w))
    suggest.H["ladder"] = True   # HEDGE_LADDER=1: the three-piece exit
    h5 = [s for s in suggest.build(hctx(2_000_000, opts=[lot(52.0, hx)]), "HED", today=date.today(), entries=False) if s["kind"] == "hedge-close"]
    check("HEDGE_LADDER=1, the hedge at 2.6x its cost: the ladder's first two pieces go (2 of 4), checked every pass", len(h5) == 1 and h5[0]["qty"] == 2 and h5[0]["price"] == 52.0 and "2.6×" in h5[0]["detail"] and h5[0]["key"].endswith("|t2"), str(h5))
    h5a = [s for s in suggest.build(hctx(2_000_000, opts=[lot(42.0, hx, qty=10)]), "HED", today=date.today(), entries=False) if s["kind"] == "hedge-close"]
    check("ten contracts at 2.1x: 30% goes (3), the rest waits for 2.5x and 3x", len(h5a) == 1 and h5a[0]["qty"] == 3 and h5a[0]["key"].endswith("|t1"), str(h5a))
    h5b = {**hctx(2_000_000, opts=[lot(42.0, hx, qty=7)]), "pb": {"HED": {"base": {"q0": 10}}}}
    check("with those 3 already sold, 2.1x asks for nothing more", not [s for s in suggest.build(h5b, "HED", today=date.today(), entries=False) if s["kind"] == "hedge-close"])
    h5c = [s for s in suggest.build(hctx(2_000_000, opts=[lot(61.0, hx, qty=4)]), "HED", today=date.today(), entries=False) if s["kind"] == "hedge-close"]
    check("at 3x the whole lot goes", len(h5c) == 1 and h5c[0]["qty"] == 4 and h5c[0]["key"].endswith("|t3"), str(h5c))
    suggest.H["ladder"] = False
    h5d = [s for s in suggest.build(hctx(2_000_000, opts=[lot(52.0, hx)]), "HED", today=date.today(), entries=False) if s["kind"] == "hedge-close"]
    check("the default again: the whole lot at 2.5x", len(h5d) == 1 and h5d[0]["qty"] == 4, str(h5d))
    suggest.H.update(H0)
    h6 = [s for s in suggest.build(hctx(2_000_000, opts=[lot(10.0, (date.today() + timedelta(days=45)).isoformat())]), "HED", today=date.today(), entries=False) if s["kind"] == "hedge-close"]
    check("45 days from expiry: sell it", len(h6) == 1 and "45 days" in h6[0]["detail"], str(h6))
    suggest.H["minInvested"] = 0.80
    check("under the invested floor: no hedge", not [s for s in suggest.build(hctx(2_000_000), "HED", today=date.today(), entries=True) if s["kind"] == "hedge"])
    suggest.H.update(H0)
    # The paper account buys the hedge, then sells it when the view prices it at 2.9x.
    json.dump({**scan, "hedge": hedge_chain}, open(os.path.join(data, "quant-scan.json"), "w"))
    pacct = next(a for a in json.load(open(os.path.join(data, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    pacct["positions"] = [{"id": "pp1", "type": "option", "symbol": "MU", "optionType": "put", "side": "short", "qty": 30, "strike": 100, "expiration": far, "premium": 4.0, "openedAt": "2026-10-01"}]
    pacct["cash"] = 100_000
    paper.save_account(data, pacct)
    pview = {"data": {paper.PAPER_ID: {"summary": {"totalValue": 400_000, "equityValue": 0, "cryptoValue": 0, "cash": 100_000}, "equities": [], "valueHistory": [],
                                       "options": [opt("pp1", "MU", 100, far, 4.0, 3.5, 110.0, 30)]}}}
    json.dump(pview, open(os.path.join(data, "manual", "snapshot.json"), "w"))
    paper.run(suggest.load_context(data), data, entries=True, today=pday, vix=16.3)
    pacct = next(a for a in json.load(open(os.path.join(data, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    hl = next((p for p in pacct["positions"] if p["type"] == "option" and p["side"] == "long" and p["symbol"] == "SMH"), None)
    check("paper: 2 x SMH 540 put bought for the hedge ($300k committed, half = $150k = 2 contracts)", hl is not None and hl["qty"] == 2 and hl["premium"] == 21.0, str(hl))
    plog = json.load(open(os.path.join(data, "trader-paper.json")))
    check("paper: the purchase is logged at -$4,200", any(t["kind"] == "hedge" and t["amount"] == -4200 for t in plog["trades"]), str([t for t in plog["trades"] if t["kind"] == "hedge"]))
    pview["data"][paper.PAPER_ID]["options"].append({"id": f"{paper.PAPER_ID}:{hl['id']}", "kind": "other", "symbol": "SMH", "optionType": "put", "side": "long", "qty": 2, "strike": 540, "expiration": hx, "entryPerShare": 21.0, "mark": 60.0, "delta": -0.6, "theta": 0, "iv": 0.3, "breakeven": 519, "underlyingPrice": 520})
    json.dump(pview, open(os.path.join(data, "manual", "snapshot.json"), "w"))
    cash_h = pacct["cash"]
    paper.run(suggest.load_context(data), data, entries=False, today=pday, vix=16.3)
    pacct = next(a for a in json.load(open(os.path.join(data, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    lrec = json.load(open(os.path.join(data, "manual", "leaps-closed.json")))["closed"]
    check("paper: sold at 2.9x, +$7,800 booked to leaps-closed.json, cash up by the proceeds", not any(p.get("id") == hl["id"] for p in pacct["positions"]) and abs(pacct["cash"] - (cash_h + 12_000)) < 1 and len(lrec) == 1 and lrec[0]["realizedPnl"] == 7800 and lrec[0]["optionType"] == "put", f"{pacct['cash']:.0f} vs {cash_h + 12_000:.0f}; {lrec}")
    hlines = paper.undo(data, (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(timespec="seconds"))
    pacct = next(a for a in json.load(open(os.path.join(data, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    check("paper: undo reverses the hedge sale and purchase", not any(p.get("symbol") == "SMH" for p in pacct["positions"]) and sum(1 for l in hlines if l.startswith("undid") and "hedge" in l) == 2, str(hlines))

    print("playbook: dial, budget, ladder")
    import playbook
    mk = lambda **kw: {"vix": None, "vxn": None, "front": None, "next": None, "vix3m": None, "jump": False, "chains": {"QQQ": None, "SMH": None}, "chainAge": None, **kw}
    d1 = playbook.read_dial(mk(vxn=33.3, vix=23.8, front=22.79, next=22.71), 0.12)
    check("dial: VXN 33, VIX 24 and a 12% drawdown read Stressed (the flat curve alone says Uneasy)", d1["setting"] == 2 and d1["readings"]["curve"] == 1 and abs(d1["gap"] - 9.5) < 1e-6, str(d1))
    check("dial: Crisis needs VXN over 35, whatever the others say", playbook.read_dial(mk(vxn=30.0, vix=35.0), 0.25)["setting"] == 2 and playbook.read_dial(mk(vxn=36.0, vix=35.0), 0.02)["setting"] == 3)
    check("dial: one bad reading does not move it", playbook.read_dial(mk(vxn=18.0, vix=13.0, front=15.0, next=16.0), 0.25)["setting"] == 0)
    far_lot = lambda qty, value, dte=50: {"qty": qty, "cost": 500.0 * qty, "value": value, "dte": dte, "kind": "far", "width": 0.0}
    a1 = playbook.ladder(far_lot(10, 11_000), 20.0, 10, False)
    check("ladder: a far put at 2.2x sells 30% of the lot", a1 is not None and a1["qty"] == 3 and a1["tag"] == "x2", str(a1))
    check("ladder: with that 30% gone, 2.2x asks for nothing more", playbook.ladder(far_lot(7, 7_700), 20.0, 10, False) is None)
    a2 = playbook.ladder(far_lot(7, 14_350), 20.0, 10, False)
    check("ladder: at 4.1x another 30% goes; the last 40% waits for VIX 40", a2 is not None and a2["qty"] == 3 and a2["tag"] == "x4" and playbook.ladder(far_lot(4, 8_200), 41.0, 10, False)["qty"] == 4, str(a2))
    a3 = playbook.ladder(far_lot(4, 1_000, dte=28), 20.0, 4, True)
    check("ladder: a far put 28 days out is rolled, in an entry slot only", a3 is not None and a3["roll"] and a3["qty"] == 4 and playbook.ladder(far_lot(4, 1_000, dte=28), 20.0, 4, False) is None, str(a3))
    sp_lot = lambda qty, value, dte=40: {"qty": qty, "cost": 1000.0 * qty, "value": value, "dte": dte, "kind": "spread", "width": 40.0}
    a4 = playbook.ladder(sp_lot(4, 8_400), 20.0, 4, False)
    check("ladder: a spread at 2.1x sells half; at 80% of its width, all of it", a4 is not None and a4["qty"] == 2 and playbook.ladder(sp_lot(4, 13_000), 20.0, 4, False)["qty"] == 4, str(a4))
    pfri = date(2026, 12, 4)  # a Friday
    q_open = "2026-10-15"
    closed_pb = {"longs": [{"id": "L1", "symbol": "SMH", "optionType": "put", "strike": 400, "expiration": "2027-06-18", "openedAt": q_open, "closedAt": "2026-11-20", "realizedPnl": -9_000},
                           {"id": "L2", "symbol": "QQQ", "optionType": "put", "strike": 580, "expiration": "2026-12-18", "openedAt": q_open, "closedAt": "2026-11-20", "realizedPnl": 1_000},
                           {"id": "L3", "symbol": "NVDA", "optionType": "call", "strike": 100, "expiration": "2027-12-17", "openedAt": q_open, "closedAt": "2026-11-20", "realizedPnl": -5_000}],
                 "spreads": [{"id": "S1", "symbol": "QQQ", "optionType": "put", "isCredit": False, "openedAt": q_open, "closedAt": "2026-11-10", "realizedPnl": -3_000},
                             {"id": "S2", "symbol": "QQQ", "optionType": "put", "isCredit": False, "openedAt": "2026-08-03", "closedAt": "2026-10-20", "realizedPnl": -2_000},
                             {"id": "S3", "symbol": "SPY", "optionType": "put", "isCredit": True, "openedAt": q_open, "closedAt": "2026-11-10", "realizedPnl": -4_000}]}
    spn = playbook.spend([], closed_pb, pfri, set())
    # quarter: S1 -3,000 and L2 +1,000 net to 2,000 lost; year adds S2's 2,000. The long-dated SMH put, the NVDA call and the sold spread are not the playbook's.
    check("budget counts net cost: winners offset losers, by when the hedge was opened", spn["quarter"] == 2_000 and spn["year"] == 4_000 and spn["wonQuarter"] == 1_000, str(spn))
    check("a closed trade marked 'not a hedge' counts toward nothing", playbook.spend([], closed_pb, pfri, {"spread-S1"})["quarter"] == 0)
    b1 = playbook.budget(1, 1_000_000, [], spn)
    check("Uneasy budget: 2.5% of the account a quarter, less the 2,000 lost, plus half the 1,000 won", abs(b1["room"] - (25_000 - 2_000 + 500)) < 1e-6, str(b1))
    check("the 3% limit on the hedge book binds", abs(playbook.budget(1, 1_000_000, [{"cost": 28_000.0, "value": 28_000.0}], {"year": 28_000.0, "quarter": 0.0, "wonQuarter": 0.0})["room"] - 2_000) < 1e-6)

    print("playbook: what it buys")
    ex = lambda n: (pfri + timedelta(days=n)).isoformat()
    row = lambda n, strike, bid, ask: {"exp": ex(n), "dte": n, "strike": strike, "bid": bid, "ask": ask}
    qqq_chain = {"sym": "QQQ", "price": 650.0, "puts": [row(49, 645, 14.0, 14.6), row(49, 605, 5.0, 5.3), row(63, 570, 4.0, 4.3), row(56, 585, 6.6, 6.9), row(56, 520, 0.9, 1.2)]}
    smh_chain = {"sym": "SMH", "price": 440.0, "puts": [row(49, 435, 16.0, 16.6), row(49, 395, 5.0, 5.3)]}
    q1 = playbook.quote("spread", "QQQ", qqq_chain, 5_000, pfri)
    check("QQQ put spread 1% / 7% below, 49 days out: 14.50 less 5.05 = 9.45, five contracts for $5,000", q1 is not None and (q1["strike"], q1["shortStrike"], q1["price"], q1["n"], q1["skipped"]) == (645, 605, 9.45, 5, False), str(q1))
    q2 = playbook.quote("crisis", "QQQ", qqq_chain, 5_000, pfri)
    check("a crisis spread over its skip line (0.8% of the price) is not bought", q2 is not None and q2["skipped"] and q2["n"] == 0, str(q2))
    check("no quote near the shape: nothing", playbook.quote("floor", "QQQ", qqq_chain, 5_000, pfri) is None)
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    pctx = lambda vix=17.0, vxn=23.0, opts=(): {
        "snapshot": {"data": {"PB1": {"summary": {"totalValue": 1_000_000, "equityValue": 0, "cryptoValue": 0, "cash": 1_000_000}, "equities": [], "options": list(opts), "valueHistory": []}},
                     "accounts": [{"id": "PB1", "nickname": "Hedged", "mask": "0002", "type": "MARGIN"}]},
        "scan": None, "report": None, "settings": None, "hwm": {}, "pb": {}, "closed": {}, "hedgeSettings": None, "deskSensa": None,
        "vix": {"inputs": {"vix": vix, "vxn": vxn}},
        "desk": {"meta": {"asOf": now_iso}, "chains": {"QQQ": qqq_chain, "SMH": smh_chain}, "vx": {"front": {"price": 18.0}, "next": {"price": 18.2}}, "vol": {"vixChgPct": 1.0, "vxnChgPct": 2.0}}}
    c1 = pctx()
    check("nothing is started on a Thursday (an Uneasy round opens on a Friday)", not suggest.build(pctx(), "PB1", today=pfri - timedelta(days=1), entries=True))
    r1 = suggest.build(c1, "PB1", today=pfri, entries=True)
    buys1 = {(s["symbol"], s.get("pb")): s for s in r1 if s["kind"] == "hedge"}
    # Uneasy, $1M: 2.5% = $25,000 in two halves. First half $12,500: 30% a far QQQ put, 15% a VIX call spread, the rest in QQQ and SMH put spreads.
    check("Uneasy on a Friday: the first half buys 8 far QQQ puts and 3 put spreads on each fund",
          {k: v["qty"] for k, v in buys1.items()} == {("QQQ", "farU"): 8, ("QQQ", "spread"): 3, ("SMH", "spread"): 3} and all(s.get("book") == "playbook" for s in buys1.values()), str([(s["title"], s.get("qty")) for s in r1]))
    sq = buys1.get(("QQQ", "spread")) or {}
    check("the spread carries both legs and its limit: key, strikes, 9.45 a share, $2,835", sq.get("key") == f"hedge|QQQ|645-605|{ex(49)}" and sq.get("shortStrike") == 605 and sq.get("price") == 9.45 and sq.get("longPrice") == 14.5 and sq.get("shortPrice") == 5.05 and sq.get("amount") == 2835.0 and "skip line" in sq.get("detail", ""), str(sq))
    vnote = next((s for s in r1 if s["key"].startswith("note|pb-vix|")), None)
    check("the VIX call spread's 15% arrives as a note with its skip line, not a priced order", vnote is not None and vnote["amount"] == 1875.0 and "$2.25" in vnote["detail"], str(vnote))
    r1b = suggest.build(c1, "PB1", today=pfri, entries=True)
    check("a later slot the same day repeats the round, it does not buy the second half", [s["key"] for s in r1b] == [s["key"] for s in r1] and len(c1["pb"]["PB1"]["uneasyLeft"]) == 1, str(c1["pb"]["PB1"]))
    check("outside the entry slots the playbook buys nothing", not [s for s in suggest.build(pctx(), "PB1", today=pfri, entries=False) if s["kind"] == "hedge"])
    r2 = suggest.build(c1, "PB1", today=pfri + timedelta(days=3), entries=True)
    r3 = suggest.build(c1, "PB1", today=pfri + timedelta(days=4), entries=True)
    check("three days later the second half goes in; after that the round is done", len([s for s in r2 if s["kind"] == "hedge"]) == 3 and not [s for s in r3 if s["kind"] == "hedge"] and not c1["pb"]["PB1"]["uneasyLeft"], str([s["title"] for s in r2 + r3]))
    cj = pctx()
    cj["desk"]["vol"]["vxnChgPct"] = 16.0
    check("never on a day VIX or VXN is up 15%", not [s for s in suggest.build(cj, "PB1", today=pfri, entries=True) if s["kind"] == "hedge"])
    # Stressed (VXN 33, VIX 24), $1M with no hedges on: the catch-up budget is 2% = $20,000, in two halves of $10,000.
    # The Nov 30 2026 release buys the crisis spread on any day it is under its skip line; the QQQ one is at 4.30 (line 5.20), SMH at 5.80 (line 7.04).
    def sctx(px=650.0):
        c = pctx(vix=24.0, vxn=33.0)
        c["desk"]["chains"] = {"QQQ": {"sym": "QQQ", "price": px, "puts": [row(56, 585, 5.0, 5.3), row(56, 520, 0.9, 1.2)]},
                               "SMH": {"sym": "SMH", "price": 440.0, "puts": [row(56, 395, 7.0, 7.3), row(56, 350, 1.4, 1.7)]}}
        return c
    c5 = sctx()
    pmon = pfri + timedelta(days=3)   # a Monday: Stressed does not wait for a Friday
    hb = lambda r: sorted((s["symbol"], s.get("pb"), s["qty"]) for s in r if s["kind"] == "hedge")
    g1 = suggest.build(c5, "PB1", today=pmon, entries=True)
    check("Stressed buys its first clip on a flat or green day: crisis spreads on QQQ and SMH, no down day needed",
          [x[:2] for x in hb(g1)] == [("QQQ", "crisis"), ("SMH", "crisis")] and c5["pb"]["PB1"]["stressClips"] == 1, str([(s["title"], s.get("qty")) for s in g1]))
    c5["desk"]["chains"]["QQQ"]["price"] = 655.0   # up the next day
    check("the next day is too soon for the second clip (two days apart)", not hb(suggest.build(c5, "PB1", today=pmon + timedelta(days=1), entries=True)))
    g2 = suggest.build(c5, "PB1", today=pmon + timedelta(days=2), entries=True)
    check("two days later the second clip goes in, on an up day", bool(hb(g2)) and c5["pb"]["PB1"]["stressClips"] == 2, str([(s["title"], s.get("qty")) for s in g2]))
    c5["desk"]["chains"]["QQQ"]["price"] = 652.0
    check("a third clip does not go in on an ordinary day", not hb(suggest.build(c5, "PB1", today=pmon + timedelta(days=4), entries=True)) and c5["pb"]["PB1"]["stressClips"] == 2)
    st5 = {"q": "2026Q4", "stressQ": "2026Q4", "stressClips": 2, "stressLast": pmon.isoformat(), "funds": {"QQQ": {"last": 630.0, "close": 652.0, "low": 640.0, "newLow": False}, "SMH": {"last": 430.0, "close": 432.0, "low": 420.0, "newLow": False}}}
    bud5 = {"room": 5_000.0, "quarter": 20_000.0}
    m5 = mk(vix=24.0, vxn=33.0, front=22.0)
    third = playbook.round_buys(2, m5, bud5, st5, pmon + timedelta(days=7), [], 9.0)[0]
    check("a third clip goes in on a 3% down day (or a new low), limited to the room left", [k for k, _, _ in third] == ["crisis", "crisis"] and abs(sum(d for _, _, d in third) - 5_000.0) < 1e-6, str(third))
    f5 = lambda q_last, q_new=False, s_new=False: {"QQQ": {"last": q_last, "close": 652.0, "low": 600.0, "newLow": q_new}, "SMH": {"last": 430.0, "close": 432.0, "low": 420.0, "newLow": s_new}}
    st5b = {**st5, "funds": f5(648.0)}
    check("no third clip on a small down day above the low", not playbook.round_buys(2, m5, bud5, st5b, pmon + timedelta(days=7), [], 9.0)[0])
    # A new low is the fund's own close under its lowest close of the selloff: QQQ's for the QQQ piece, SMH's for the SMH piece (60/40 toward SMH here).
    third_q = playbook.round_buys(2, m5, bud5, {**st5, "funds": f5(648.0, q_new=True)}, pmon + timedelta(days=7), [], 9.0)[0]
    check("a new closing low on QQQ alone buys the QQQ piece of the third clip, not the SMH piece", [(s, round(d)) for _, s, d in third_q] == [("QQQ", 2000)], str(third_q))
    third_s = playbook.round_buys(2, m5, bud5, {**st5, "funds": f5(648.0, s_new=True)}, pmon + timedelta(days=7), [], 9.0)[0]
    check("a new closing low on SMH alone buys the SMH piece only", [(s, round(d)) for _, s, d in third_s] == [("SMH", 3000)], str(third_s))
    check("a new low does not lift the 15% rule", not playbook.round_buys(2, {**m5, "jump": True}, bud5, {**st5, "funds": f5(630.0, q_new=True, s_new=True)}, pmon + timedelta(days=7), [], 9.0)[0])
    fc = lambda q, s, pq, ps: {"QQQ": {"price": q, "prevClose": pq}, "SMH": {"price": s, "prevClose": ps}}
    stt = {"stressLow": 660.0}
    playbook.track_funds(stt, fc(650.0, 440.0, 652.0, 441.0), "2026-12-01", 2)
    check("the lowest close starts from the first close seen (QQQ's from the low the last release kept, used once)",
          stt["funds"]["QQQ"]["low"] == 652.0 and stt["funds"]["QQQ"]["newLow"] and stt["funds"]["SMH"]["low"] == 441.0 and not stt["funds"]["SMH"]["newLow"] and "stressLow" not in stt, str(stt))
    playbook.track_funds(stt, fc(640.0, 445.0, 648.0, 443.0), "2026-12-02", 2)
    check("a close under the lowest close of the selloff is a new low, for that fund only",
          stt["funds"]["QQQ"]["newLow"] and stt["funds"]["QQQ"]["low"] == 648.0 and not stt["funds"]["SMH"]["newLow"] and stt["funds"]["SMH"]["low"] == 441.0, str(stt))
    playbook.track_funds(stt, fc(600.0, 400.0, 648.0, 443.0), "2026-12-02", 2)
    check("a price under the low during the day is not a new low: only a close counts",
          not stt["funds"]["SMH"]["newLow"] and stt["funds"]["SMH"]["low"] == 441.0 and stt["funds"]["SMH"]["last"] == 400.0, str(stt))
    playbook.track_funds(stt, fc(610.0, 405.0, None, None), "2026-12-03", 2)
    check("a feed without the previous close uses the last price seen the day before", stt["funds"]["SMH"]["close"] == 400.0 and stt["funds"]["SMH"]["newLow"] and stt["funds"]["QQQ"]["low"] == 600.0, str(stt))
    playbook.track_funds(stt, fc(660.0, 450.0, 612.0, 404.0), "2026-12-04", 0)
    check("a Calm reading ends the selloff: the lows are cleared", stt["funds"]["QQQ"]["low"] is None and not stt["funds"]["QQQ"]["newLow"] and stt["funds"]["SMH"]["low"] is None, str(stt))
    st5c = {**st5, "stressClips": 3}
    check("after the third clip, nothing more this quarter", not playbook.round_buys(2, m5, bud5, st5c, pmon + timedelta(days=7), [], 9.0)[0])
    c6 = sctx()
    c6["desk"]["chains"]["QQQ"]["puts"] = [row(56, 585, 6.6, 6.9), row(56, 520, 0.9, 1.2)]
    c6["desk"]["chains"]["SMH"]["puts"] = [row(56, 395, 9.0, 9.3), row(56, 350, 1.4, 1.7)]
    check("a day every crisis spread is over its skip line buys nothing and uses no clip", not hb(suggest.build(c6, "PB1", today=pmon, entries=True)) and not c6["pb"]["PB1"].get("stressClips"), str(c6["pb"]["PB1"]))
    cs = pctx()
    cs["desk"]["meta"]["asOf"] = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat(timespec="seconds")
    check("a chain five hours old prices nothing; the round waits for a fresh one", not suggest.build(cs, "PB1", today=pfri, entries=True) and "plan" not in cs["pb"]["PB1"])
    # The ladder on what the account holds: a QQQ spread at 2.2x its cost, and a long-dated SMH put that is not the playbook's.
    leg = lambda oid, side, strike, entry, mark, qty=4: {"id": oid, "kind": "put-spread", "symbol": "QQQ", "optionType": "put", "side": side, "qty": qty, "strike": strike, "expiration": ex(40), "entryPerShare": entry, "mark": mark, "delta": -0.3, "underlyingPrice": 620, "openedAt": "2026-11-20"}
    smh_long = {"id": "sl", "kind": "other", "symbol": "SMH", "optionType": "put", "side": "long", "qty": 3, "strike": 400, "expiration": ex(250), "entryPerShare": 20.0, "mark": 22.0, "delta": -0.2, "underlyingPrice": 440, "openedAt": "2026-10-01"}
    ch = pctx(opts=[leg("l1", "long", 645, 14.5, 30.0), leg("l2", "short", 605, 5.05, 9.21), smh_long])
    lots_h = playbook.book(ch["snapshot"]["data"]["PB1"], pfri)
    check("the hedge book holds the spread; the long-dated SMH put is its own layer", [(l["kind"], l["qty"], round(l["cost"]), round(l["value"])) for l in lots_h] == [("spread", 4, 3780, 8316)] and len(suggest.hedge_lots(ch["snapshot"]["data"]["PB1"], pfri)) == 1, str(lots_h))
    rh = [s for s in suggest.build(ch, "PB1", today=pfri, entries=False) if s["kind"] == "hedge-close"]
    check("a spread at 2.2x: sell half, at what it is worth", len(rh) == 1 and rh[0]["qty"] == 2 and rh[0]["price"] == 20.79 and rh[0]["shortStrike"] == 605 and rh[0]["key"].endswith("|x2") and rh[0].get("book") == "playbook", str(rh))

    print("exposure ceiling")
    cx = hctx(1_200_000)
    cx["vix"] = {"inputs": {"vix": 13.0, "vxn": 14.0}}
    rx = suggest.build(cx, "HED", today=date.today(), entries=True)
    # $900k of shares + 10 sold puts at 0.3 delta on a $100 strike = $930k, 77.5% of $1.2M; the ceiling at VXN 14 is 70%.
    check("VXN 14, real exposure 78%: over the 70% ceiling, so no new puts, and a note says why", not [s for s in rx if s["kind"] == "csp"] and any(s["key"] == "note|ceiling" and "70%" in s["detail"] for s in rx), str([(s["kind"], s["symbol"]) for s in rx]))
    cy = hctx(1_200_000)
    cy["vix"] = {"inputs": {"vix": 22.0, "vxn": 30.0}}
    ry = suggest.build(cy, "HED", today=date.today(), entries=True)
    check("VXN 30: no ceiling, the puts are sized as before", bool([s for s in ry if s["kind"] == "csp"]) and not any(s["key"] == "note|ceiling" for s in ry))
    check("ceiling by VXN zone: 70% / 80% / 95% / none, and none without a reading", [playbook.ceiling(v) for v in (14.9, 18.9, 24.9, 25.0, None)] == [0.70, 0.80, 0.95, 1.0, 1.0])

    print("paper account: call buy-back")
    cacct = {"cash": 10_000.0, "positions": [
        {"id": "st1", "type": "stock", "symbol": "AAPL", "qty": 200, "avgCost": 180, "openedAt": "2026-09-01"},
        {"id": "cc1", "type": "option", "symbol": "AAPL", "optionType": "call", "side": "short", "qty": 2, "strike": 205, "expiration": soon, "premium": 2.0,
         "openedAt": (date.today() - timedelta(days=10)).isoformat()}]}
    s_bb = {"kind": "cc-close", "key": f"cc-close|AAPL|205|{soon}", "symbol": "AAPL", "strike": 205, "expiration": soon, "qty": 2, "price": 0.3, "rule": "call buy-back at 80%"}
    s_new = {"kind": "cc", "key": "cc|AAPL|210|14", "symbol": "AAPL", "strike": 210, "qty": 2, "price": 2.4, "dte": 14, "rule": "covered call"}
    t_bb = paper.apply(data, cacct, [s_bb, s_new], date.today(), "2026-10-01T15:00:00+00:00", set())
    calls_on = [p for p in cacct["positions"] if p.get("optionType") == "call"]
    crec = [r for r in json.load(open(os.path.join(data, "manual", "covered-closed.json")))["closed"] if r["id"] == "manual:cc1"]
    check("paper: the spent call is bought back (+$340 to cash) and the new one sold in the same pass",
          [t["kind"] for t in t_bb] == ["cc-close", "cc"] and abs(t_bb[0]["amount"] - 340) < 0.01 and abs(cacct["cash"] - 10_340) < 0.01
          and len(calls_on) == 1 and calls_on[0]["strike"] == 210 and len(crec) == 1 and abs(crec[0]["realizedPnl"] - 340) < 0.01 and crec[0]["outcome"] == "closed_profit"
          and abs(crec[0]["costToClose"] - 60) < 0.01, f"{t_bb} {cacct['cash']} {crec}")
    check("paper: the same pair on a stale view books nothing more", not paper.apply(data, cacct, [s_bb, s_new], date.today(), "2026-10-01T15:15:00+00:00", set()) and len(cacct["positions"]) == 2)

    print("paper account: LEAPS")
    lexp = (date.today() + timedelta(days=445)).isoformat()
    bdata = os.path.join(work, "bdata")   # a data folder of its own: these round trips must not show up in the checks below
    os.makedirs(bdata)
    lacct = {"cash": 5_000.0, "positions": [{"id": "ls1", "type": "stock", "symbol": "AAPL", "qty": 300, "avgCost": 180, "openedAt": "2026-09-01"}]}
    s_lb = {"kind": "leaps", "key": f"leaps|AAPL|160|{lexp}", "symbol": "AAPL", "strike": 160, "expiration": lexp, "qty": 3, "price": 49.0, "rule": "LEAPS on shares"}
    t_lb = paper.apply(bdata, lacct, [s_lb], date.today(), "2026-10-01T15:00:00+00:00", set())
    lpos = [p for p in lacct["positions"] if p.get("type") == "option"]
    check("paper: the LEAPS is a long call row paid for from cash, which may go below zero (the margin allowance)",
          len(t_lb) == 1 and t_lb[0]["kind"] == "leaps" and t_lb[0]["amount"] == -14_700.0 and abs(lacct["cash"] - (5_000 - 14_700)) < 0.01
          and len(lpos) == 1 and lpos[0]["side"] == "long" and lpos[0]["optionType"] == "call" and lpos[0]["premium"] == 49.0 and lpos[0]["qty"] == 3, f"{t_lb} {lacct}")
    check("paper: a name with its call is not bought twice", not paper.apply(bdata, lacct, [s_lb], date.today(), "2026-10-01T15:15:00+00:00", set()) and len(lacct["positions"]) == 2)
    s_lc = {"kind": "leaps-close", "key": f"leaps-close|AAPL|160|{lexp}", "symbol": "AAPL", "strike": 160, "expiration": lexp, "qty": 3, "price": 50.0, "rule": "LEAPS on shares", "reason": "shares gone"}
    t_lc = paper.apply(bdata, lacct, [s_lc], date.today(), "2026-10-01T16:00:00+00:00", set())
    lclosed = json.load(open(os.path.join(bdata, "manual", "leaps-closed.json")))["closed"]
    check("paper: sold at 50.00: +$300 booked as a long call round trip, cash gets the proceeds",
          len(t_lc) == 1 and t_lc[0]["kind"] == "leaps-close" and abs(t_lc[0]["amount"] - 300) < 0.01 and abs(lacct["cash"] - (5_000 - 14_700 + 15_000)) < 0.01
          and len(lacct["positions"]) == 1 and len(lclosed) == 1 and lclosed[-1]["optionType"] == "call" and abs(lclosed[-1]["realizedPnl"] - 300) < 0.01, f"{t_lc} {lacct['cash']} {lclosed[-1:]}")

    json.dump({"version": 1, "accounts": [{"id": paper.PAPER_ID, "label": "Auto Trader", "cash": 1_000.0, "positions": [
        {"id": "bs1", "type": "stock", "symbol": "INTC", "qty": 400, "avgCost": 100, "openedAt": "2026-10-30"}]}]}, open(os.path.join(bdata, "manual_positions.json"), "w"))
    blines = paper.book_leaps(bdata, ["INTC:55:2028-01-21:4:17.35:2026-11-02", "NOPE:10:2028-01-21:1:2.5:2026-11-02", "bad"])
    bacct = next(a for a in json.load(open(os.path.join(bdata, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    bcall = [p for p in bacct["positions"] if p.get("type") == "option"]
    blog = json.load(open(os.path.join(bdata, "trader-paper.json")))
    check("leaps-book: a back-dated LEAPS lands on the book with its day, its price and a log line",
          len(bcall) == 1 and bcall[0]["symbol"] == "INTC" and bcall[0]["side"] == "long" and bcall[0]["optionType"] == "call" and bcall[0]["qty"] == 4 and bcall[0]["strike"] == 55.0
          and bcall[0]["premium"] == 17.35 and bcall[0]["openedAt"] == "2026-11-02" and bcall[0]["expiration"] == "2028-01-21" and abs(bacct["cash"] - (1_000 - 6_940)) < 0.01
          and len(blog["trades"]) == 1 and blog["trades"][0]["kind"] == "leaps" and blog["trades"][0]["backdated"] == "2026-11-02" and abs(blog["trades"][0]["amount"] + 6_940) < 0.01
          and "back-dated to 2026-11-02" in blog["trades"][0]["text"], f"{bacct} {blog}")
    check("leaps-book: a name with no shares and a malformed line are skipped, each with a reason",
          any(l.startswith("skip  NOPE (0 shares") for l in blines) and any(l.startswith("skip  bad (expected") for l in blines) and any(l.startswith("booked ") for l in blines), str(blines))
    bagain = paper.book_leaps(bdata, ["INTC:55:2028-01-21:4:17.35:2026-11-02"])
    bacct2 = next(a for a in json.load(open(os.path.join(bdata, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    check("leaps-book: the same line twice changes nothing", bagain == ["skip  INTC (already has a long call)"] and abs(bacct2["cash"] - (1_000 - 6_940)) < 0.01 and len(bacct2["positions"]) == 2, str(bagain))
    bundo = paper.undo(bdata, (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(timespec="seconds"))
    bacct3 = next(a for a in json.load(open(os.path.join(bdata, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    check("leaps-book: undo takes it back off", any(l.startswith("undid ") for l in bundo) and abs(bacct3["cash"] - 1_000) < 0.01 and len(bacct3["positions"]) == 1, f"{bundo} {bacct3}")

    print("paper account: playbook trades")
    pacct = next(a for a in json.load(open(os.path.join(data, "manual_positions.json")))["accounts"] if a["id"] == paper.PAPER_ID)
    pacct["positions"], pacct["cash"] = [], 100_000
    sexp = ex(49)
    s_buy = {"kind": "hedge", "book": "playbook", "key": f"hedge|QQQ|645-605|{sexp}", "symbol": "QQQ", "strike": 645, "shortStrike": 605, "expiration": sexp, "qty": 4, "price": 9.45, "longPrice": 14.5, "shortPrice": 5.05, "rule": "playbook: Uneasy"}
    done: set = set()
    t_buy = paper.apply(data, pacct, [s_buy], pday, "2026-10-01T15:00:00+00:00", done)
    legs_p = [p for p in pacct["positions"] if p.get("pair")]
    check("paper: a put spread is two rows sharing a pair id, paid for at its debit", len(legs_p) == 2 and len({p["pair"] for p in legs_p}) == 1 and {p["side"] for p in legs_p} == {"long", "short"} and abs(pacct["cash"] - (100_000 - 3_780)) < 0.01 and t_buy[0]["amount"] == -3780.0, f"{pacct['cash']} {legs_p}")
    check("paper: the sold leg is neither spendable credit nor collateral", paper.credits(pacct) == 0 and paper.capacity(pacct, None, 16.3)["putObligations"] == 0)
    check("paper: the same piece is not bought twice in a day", not paper.apply(data, pacct, [s_buy], pday, "2026-10-01T16:00:00+00:00", done) and len(pacct["positions"]) == 2)
    s_sell = {"kind": "hedge-close", "book": "playbook", "key": f"hedge-close|QQQ|645-605|{sexp}|x2", "symbol": "QQQ", "strike": 645, "shortStrike": 605, "expiration": sexp, "qty": 2, "price": 20.0, "rule": "playbook: cash-in ladder"}
    t_sell = paper.apply(data, pacct, [s_sell], pday, "2026-10-01T16:15:00+00:00", done)
    srec = json.load(open(os.path.join(data, "manual", "spreads-closed.json")))["closed"]
    check("paper: half sold at 20.00: +$2,110 booked as a bought spread, two contracts left on both legs", len(t_sell) == 1 and t_sell[0]["amount"] == 2110.0 and t_sell[0].get("partial") and [p["qty"] for p in pacct["positions"]] == [2, 2] and abs(pacct["cash"] - (96_220 + 4_000)) < 0.01
          and len(srec) == 1 and srec[0]["realizedPnl"] == 2110.0 and srec[0]["isCredit"] is False and srec[0]["contracts"] == 2 and srec[0]["accountId"] == paper.PAPER_ID, f"{t_sell} {pacct['cash']} {srec}")
    check("paper: the same ladder step is not sold twice", not paper.apply(data, pacct, [s_sell], pday, "2026-10-01T16:30:00+00:00", done))
    for p in pacct["positions"]:
        p["expiration"] = "2026-09-25"
    lg_id = next(p["id"] for p in pacct["positions"] if p["side"] == "long")
    cash_s = pacct["cash"]
    t_exp = paper.settle_expired(data, pacct, {"options": [{"id": f"{paper.PAPER_ID}:{lg_id}", "underlyingPrice": 600.0}], "equities": []}, pday, "2026-10-01T16:45:00+00:00")
    check("paper: at expiry the spread settles as one position (40 wide, fully in the money), no shares assigned", len(t_exp) == 1 and not pacct["positions"] and abs(pacct["cash"] - (cash_s + 8_000)) < 0.01, f"{t_exp} {pacct['positions']}")
    check("the trader keeps the playbook's memory beside its other state", os.path.exists(trader.PB_FILE))
    s_far = {"kind": "hedge", "book": "playbook", "key": f"hedge|QQQ|570|{ex(63)}", "symbol": "QQQ", "strike": 570, "shortStrike": None, "expiration": ex(63), "qty": 4, "price": 4.25, "longPrice": 4.25, "shortPrice": None}
    pacct["positions"], pacct["cash"] = [], 50_000
    paper.apply(data, pacct, [s_far], pday, "2026-10-01T15:00:00+00:00", set())
    t_add = paper.apply(data, pacct, [{**s_far, "qty": 2, "price": 5.25, "longPrice": 5.25}], pday + timedelta(days=5), "2026-10-06T15:00:00+00:00", set())
    check("paper: more of a contract already held goes into the same row at the average price", len(pacct["positions"]) == 1 and pacct["positions"][0]["qty"] == 6 and abs(pacct["positions"][0]["premium"] - 4.5833) < 1e-4
          and abs(pacct["cash"] - (50_000 - 1_700 - 1_050)) < 0.01 and t_add[0].get("added"), f"{pacct['positions']} {pacct['cash']} {t_add}")
    pacct["positions"], pacct["cash"] = [], 0
    paper.apply(data, pacct, [s_far], pday, "2026-10-01T15:00:00+00:00", set())
    check("paper: a playbook piece is bought on its budget, not on spare cash; cash dips and the next puts get less", len(pacct["positions"]) == 1 and abs(pacct["cash"] + 1_700) < 0.01, f"{pacct['positions']} {pacct['cash']}")
    cz = pctx()
    cz["snapshot"]["data"]["PB1"]["summary"].update(equityValue=1_000_000, cash=0)
    cz["snapshot"]["data"]["PB1"]["equities"] = [{"symbol": "NVDA", "qty": 5000, "avgCost": 150, "price": 200}]
    rz = suggest.build(cz, "PB1", today=pfri, entries=True)
    check("a fully invested account still gets its playbook pieces, and no false 'collateral exceeds cash' note", len([s for s in rz if s["kind"] == "hedge" and s.get("book") == "playbook"]) == 3 and not any(s["key"] == "note|cash" for s in rz), str([(s["kind"], s["title"]) for s in rz]))

    print("playbook: a roll")
    far_q = {"id": "fq", "kind": "other", "symbol": "QQQ", "optionType": "put", "side": "long", "qty": 4, "strike": 600, "expiration": ex(28), "entryPerShare": 5.0, "mark": 4.0, "delta": -0.2, "underlyingPrice": 650, "openedAt": "2026-10-20"}
    rr = suggest.build(pctx(opts=[far_q]), "PB1", today=pfri, entries=True)
    r_sell = [s for s in rr if s["kind"] == "hedge-close"]
    r_buy = {(s["symbol"], s["strike"]): s for s in rr if s["kind"] == "hedge"}
    # The put cost $2,000 and is rolled into 4 of the 570s; the same Friday's Uneasy half (budget $23,000 left) wants 8 of the same contract.
    check("a far put 28 days out: sold whole, replaced further out with the dollars it cost", len(r_sell) == 1 and r_sell[0]["qty"] == 4 and r_sell[0]["key"].endswith("|roll") and r_sell[0]["price"] == 4.0, str(r_sell))
    check("the roll's replacement and the day's round on the same contract are one order (4 + 8)", len(r_buy) == 3 and r_buy[("QQQ", 570)]["qty"] == 12 and r_buy[("QQQ", 570)]["amount"] == 5100.0 and r_buy[("QQQ", 570)]["title"].startswith("Buy 12 ×"),
          str([(s["title"], s["qty"], s["amount"]) for s in r_buy.values()]))

    print("notifications")
    check("ASCII header passes through", notify.header("Trading · Sell 2 x KLAC") == "Trading · Sell 2 x KLAC" or notify.header("Trading - Sell 2 x KLAC") == "Trading - Sell 2 x KLAC")
    check("a masked account label (bullets) is RFC 2047 encoded, not sent raw", notify.header("margin ••••9362 · Sell 1 × AMKR $46 put").startswith("=?UTF-8?B?") and notify.header("margin ••••9362").isascii())
    check("every header the push builds is ASCII", all(v.isascii() for v in {"Title": notify.header("margin ••••9362 · Close 2 × HOOD $90 put"), "Click": "http://pi:3000/trader"}.values()))

    print("clock (Eastern, no tz database needed)")
    utc = timezone.utc
    check("market_open false on a Sunday", not trader.market_open(datetime(2026, 10, 4, 15, 0, tzinfo=utc)))
    check("market_open true on a Thursday at 2pm ET", trader.market_open(datetime(2026, 10, 1, 18, 0, tzinfo=utc)))
    check("active: not at 10:30 ET (closes wait for the 11:00 run, like the backtest)", not trader.active(datetime(2026, 10, 1, 14, 30, tzinfo=utc)))
    check("active: 11:00 ET on", trader.active(datetime(2026, 10, 1, 15, 0, tzinfo=utc)) and trader.active(datetime(2026, 10, 1, 19, 45, tzinfo=utc)))
    check("active: not after the close", not trader.active(datetime(2026, 10, 1, 20, 5, tzinfo=utc)))
    check("an unforced pass at 10:30 ET is skipped", trader.run_once(when=datetime(2026, 10, 1, 14, 30, tzinfo=utc)).get("skipped", "").startswith("before 11:00"))
    tick = lambda *a: datetime.fromtimestamp(trader.next_pass_at(datetime(*a, tzinfo=utc).timestamp()), utc).strftime("%H:%M:%S")
    check("passes run on the clock: 15:12:30 UTC -> 15:15, 15:59:59 -> 16:00, 15:00:00 -> 15:15", tick(2026, 10, 1, 15, 12, 30) == "15:15:00" and tick(2026, 10, 1, 15, 59, 59) == "16:00:00" and tick(2026, 10, 1, 15, 0, 0) == "15:15:00")
    slot = lambda *a: (trader.current_slot(datetime(*a, tzinfo=utc)) or (None,))[0]
    check("slot: 11:30 EDT is the 11:00 slot", slot(2026, 10, 1, 15, 30) == "2026-10-01T11")
    check("slot: 10:30 EDT is none", slot(2026, 10, 1, 14, 30) is None)
    check("slot: 15:30 EDT is the 15:00 slot (the last)", slot(2026, 10, 1, 19, 30) == "2026-10-01T15" and trader.last_slot_of_day("2026-10-01T15") and not trader.last_slot_of_day("2026-10-01T11"))
    check("slot: 15:55 EDT is none (50 minutes per slot)", slot(2026, 10, 1, 19, 55) is None)
    check("slot: 16:30 EDT is none", slot(2026, 10, 1, 20, 30) is None)
    check("slot: 11:30 EST in December", slot(2026, 12, 3, 16, 30) == "2026-12-03T11")
    check("slot: none on Saturday", slot(2026, 10, 3, 15, 30) is None)
    start = trader.current_slot(datetime(2026, 10, 1, 15, 30, tzinfo=utc))[1]
    check("scan 25 min before the slot start is fresh", trader.scan_fresh({"meta": {"asOf": "2026-10-01T14:35:00+00:00"}}, start))
    check("scan 40 min before the slot start is stale", not trader.scan_fresh({"meta": {"asOf": "2026-10-01T14:20:00+00:00"}}, start))
    check("no scan is stale", not trader.scan_fresh(None, start))
    check("manual account capacity: cash is free cash, total is buying power", suggest.capacity({"summary": {"totalValue": 120_000, "equityValue": 20_000, "cash": 60_000}, "equities": [], "options": []}, 16.3, manual=True)["freeCash"] == 60_000)

    print("combined accounts")
    gdata = os.path.join(work, "gdata")
    os.makedirs(gdata)
    gfar = (date.today() + timedelta(days=35)).isoformat()
    gput = lambda strike, entry, mark: {"id": "p", "kind": "csp", "symbol": "HOOD", "optionType": "put", "side": "short", "qty": 1, "strike": strike, "expiration": gfar,
                                        "entryPerShare": entry, "mark": mark, "delta": -0.1, "theta": 0, "iv": 0.5, "breakeven": strike - entry}
    gsnap = {"accounts": [{"id": "M1", "mask": "1111", "type": "MARGIN"}, {"id": "ME", "nickname": "Mine", "mask": "9999", "type": "MARGIN"}, {"id": "M2", "mask": "2222", "type": "MARGIN"}],
             "data": {"M1": {"summary": {"totalValue": 100_000, "equityValue": 0, "cryptoValue": 0, "cash": 100_000}, "equities": [], "options": [gput(90, 2.0, 0.8)],
                             "valueHistory": [{"label": "2026-11-01", "value": 90_000}, {"label": "2026-11-02", "value": 100_000}]},
                      "ME": {"summary": {"totalValue": 300_000, "equityValue": 0, "cryptoValue": 0, "cash": 300_000}, "equities": [], "options": [], "valueHistory": []},
                      "M2": {"summary": {"totalValue": 50_000, "equityValue": 20_000, "cryptoValue": 0, "cash": 30_000}, "equities": [{"symbol": "AAPL", "qty": 100.0, "avgCost": 180, "price": 200}],
                             "options": [gput(80, 1.5, 0.4)], "valueHistory": [{"label": "2026-11-02", "value": 50_000}]}}}
    json.dump(gsnap, open(os.path.join(gdata, "snapshot.json"), "w"))
    json.dump({"inputs": {"vix": 16.3}}, open(os.path.join(gdata, "vix.json"), "w"))
    gfile = os.path.join(gdata, "trader-groups.json")
    ids_of = lambda c: [a["id"] for a in trader.accounts_in(c)]
    check("no groups file: every account runs on its own", ids_of(suggest.load_context(gdata)) == ["M1", "ME", "M2"], str(ids_of(suggest.load_context(gdata))))
    json.dump({"groups": [{"id": "group-x", "label": "Solo", "accounts": ["M1", "GONE"]}]}, open(gfile, "w"))
    check("a group with one of its accounts left on file is ignored", ids_of(suggest.load_context(gdata)) == ["M1", "ME", "M2"], str(ids_of(suggest.load_context(gdata))))
    json.dump({"groups": [{"id": "group-mom", "label": "Mom", "accounts": ["M1", "M2"]}]}, open(gfile, "w"))
    gctx = suggest.load_context(gdata)
    gd = gctx["snapshot"]["data"]
    gacct = gd.get("group-mom") or {}
    check("combined: one account under the group's name, where its first member was; the members no longer run alone",
          ids_of(gctx) == ["group-mom", "ME"] and suggest.account_label(trader.accounts_in(gctx)[0]) == "Mom", str(ids_of(gctx)))
    check("combined: dollars summed, positions side by side, a contract held in both keeps two rows",
          (gacct.get("summary") or {}).get("totalValue") == 150_000 and [o["id"] for o in gacct.get("options") or []] == ["p", "p#2"] and len(gacct.get("equities") or []) == 1, str(gacct.get("summary")))
    check("combined: value history summed per date, carrying an account over a date it has no point for",
          gacct.get("valueHistory") == [{"label": "2026-11-01", "value": 90_000.0}, {"label": "2026-11-02", "value": 150_000.0}], str(gacct.get("valueHistory")))
    gc1, gc2, gcap = suggest.capacity(gd["M1"], 16.3), suggest.capacity(gd["M2"], 16.3), suggest.account_capacity(gacct, "group-mom", 16.3)
    check("combined: free cash and buying power are the members' added up", abs(gcap["freeCash"] - gc1["freeCash"] - gc2["freeCash"]) < 1 and gcap["buyingPower"] == gc1["buyingPower"] + gc2["buyingPower"], f"{gcap} vs {gc1} + {gc2}")
    gsug = suggest.build(gctx, "group-mom", today=date.today(), entries=False)
    check("combined: each member's winning put gets its close", sorted(s["strike"] for s in gsug if s["kind"] == "close") == [80, 90], str([(s["kind"], s.get("strike")) for s in gsug]))
    # The page's account list follows the dashboard between passes; rows of an account no longer run are expired.
    grow = lambda key, kind, aid, status: {"key": key, "kind": kind, "symbol": "HOOD", "accountId": aid, "account": aid, "status": status, "title": "t", "detail": "d", "rule": "r",
                                           "firstSeen": "2026-01-01T00:00:00+00:00", "lastSeen": "2026-01-01T00:00:00+00:00"}
    gout = os.path.join(gdata, "trade-suggestions.json")
    json.dump({"meta": {"asOf": "x", "accounts": ["MARGIN 1111", "Mine", "MARGIN 2222"], "active": 2},
               "suggestions": [grow("M1|csp|KLAC|185|x", "csp", "M1", "new"), grow("M2|close|HOOD|80|x", "close", "M2", "good"), grow("ME|note|cash", "note", "ME", "new")]}, open(gout, "w"))
    keep_dir, trader.DATA_DIR = trader.DATA_DIR, gdata
    try:
        changed = trader.sync_accounts()
        gdoc = json.load(open(gout))
        gst = {r["key"].split("|")[0]: r["status"] for r in gdoc["suggestions"]}
        check("between passes: the account list is refreshed and the removed account's open row expires; verdicts and other accounts stand",
              changed and gdoc["meta"]["accounts"] == ["Mom", "Mine"] and gst == {"M1": "expired", "M2": "good", "ME": "new"} and gdoc["meta"]["active"] == 1 and gdoc["meta"]["asOf"] == "x", f"{changed} {gdoc['meta']} {gst}")
        check("between passes: nothing to do the second time", trader.sync_accounts() is False)
        gdoc["suggestions"][0]["status"] = "new"  # an open new put of an account that is now inside the group
        json.dump(gdoc, open(gout, "w"))
        gr = trader.run_once(force=True, now=time.time() + 900, entries=False, when=datetime(2026, 10, 1, 18, 0, tzinfo=timezone.utc))
        grows = json.load(open(gout))["suggestions"]
        gcl = [r for r in grows if r["key"].startswith("group-mom|close|HOOD|")]
        check("a pass runs the combined accounts as one: its closes carry the group's name and id",
              gr["accounts"] == 2 and len(gcl) == 2 and all(r["account"] == "Mom" and r["accountId"] == "group-mom" and r["status"] == "new" for r in gcl), f"{gr} {[r['key'] for r in grows]}")
        check("a closes-only pass still expires a new put left over from an account that is no longer run",
              next(r["status"] for r in grows if r["key"].startswith("M1|csp|")) == "expired" and next(r["status"] for r in grows if r["key"] == "ME|note|cash") == "new", str([(r["key"], r["status"]) for r in grows]))
    finally:
        trader.DATA_DIR = keep_dir


    print()
    if FAILED:
        print(f"{len(FAILED)} FAILED: " + "; ".join(FAILED))
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
