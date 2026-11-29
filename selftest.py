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
    lot = lambda mark, exp, qty=4: {"id": "hl", "kind": "other", "symbol": "SMH", "optionType": "put", "side": "long", "qty": qty, "strike": 540, "expiration": exp, "entryPerShare": 20.0, "mark": mark, "delta": -0.2, "theta": 0, "iv": 0.2, "breakeven": 520, "underlyingPrice": 600}
    h4 = [s for s in suggest.build(hctx(2_000_000, opts=[lot(22.0, hx)]), "HED", today=date.today(), entries=True) if s["kind"].startswith("hedge")]
    check("4 contracts already on: top up to the half with 4 more, no exit yet", [(s["kind"], s["qty"]) for s in h4] == [("hedge", 4)], str(h4))
    h5 = [s for s in suggest.build(hctx(2_000_000, opts=[lot(52.0, hx)]), "HED", today=date.today(), entries=False) if s["kind"] == "hedge-close"]
    check("the hedge at 2.6x its cost: sell it (checked every pass)", len(h5) == 1 and h5[0]["qty"] == 4 and h5[0]["price"] == 52.0 and "2.6×" in h5[0]["detail"], str(h5))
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


    # ---- sensa_desk: the optional Sensa Market feed for the dashboard's Hedge Desk ----
    import sensa_desk

    check("sensa: third Friday of Dec 2026 is the 18th", sensa_desk.third_friday(2026, 12) == date(2026, 12, 18))
    check("sensa: VIX monthlies after Nov 29 2026 are Dec 16 and Jan 20",
          sensa_desk.vix_monthlies(date(2026, 11, 29))[:2] == [date(2026, 12, 16), date(2027, 1, 20)])
    check("sensa: a text-only tool answer is parsed", sensa_desk.tool_data({"content": [{"type": "text", "text": "{\"expirations\": {\"2027-01-15\": [600]}}"}]}) == {"expirations": {"2027-01-15": [600]}})
    check("sensa: a structured tool answer is unwrapped", sensa_desk.tool_data({"structuredContent": {"tool": "x", "data": {"quotes": {"quote": []}}}, "content": []}) == {"quotes": {"quote": []}})

    s_today = date(2026, 11, 29)
    s_spots = {"QQQ": 650.7, "SMH": 437.5}
    s_futures = {"2026-12-16": 25.3, "2027-01-20": 26.1}
    s_calls: list[tuple[str, dict]] = []

    def s_iso(days: int) -> str:
        return (s_today + timedelta(days=days)).isoformat()

    def fake_call(name: str, args: dict) -> dict:
        s_calls.append((name, args))
        if name == "get_live_quotes":
            return {"quotes": {"quote": [
                {"symbol": "VIX", "last": 23.81, "prevclose": 22.0}, {"symbol": "VXN", "last": 33.34, "prevclose": 33.34},
                {"symbol": "QQQ", "last": 650.7, "prevclose": 633.9}, {"symbol": "SMH", "last": 437.5, "prevclose": 422.4}]}}
        if name == "get_option_expirations":
            if args["underlying"] == "VIX":
                return {"expirations": {"2026-12-01": [20], "2026-12-16": [20], "2026-12-23": [20], "2027-01-20": [20], "2027-02-17": [20]}, "lookup": []}
            return {"expirations": {s_iso(d): [100] for d in (1, 10, 12, 19, 47, 54, 61, 75, 82, 110)}, "lookup": []}
        exp = args["expirations"][0]
        if args["underlying"] == "VIX":
            fut = s_futures[exp]
            rows = []
            for k in (20.0, 22.5, 25.0, 27.5, 30.0):
                c, p = max(fut - k, 0) + 1.0, max(k - fut, 0) + 1.0
                rows.append({"symbol": "VIXC", "strike": k, "bid": c - 0.05, "ask": c + 0.05, "option_type": "call"})
                rows.append({"symbol": "VIXP", "strike": k, "bid": p - 0.05, "ask": p + 0.05, "option_type": "put"})
            return {"options": {"option": rows}}
        spot = s_spots[args["underlying"]]
        rows = []
        for k in range(int(spot * 0.7), int(spot * 1.05)):
            rows.append({"symbol": f"P{k}", "strike": k, "bid": 1.0, "ask": 1.2, "option_type": "put"})
            rows.append({"symbol": f"C{k}", "strike": k, "bid": 1.0, "ask": 1.2, "option_type": "call"})
        rows.append({"symbol": "P-noask", "strike": int(spot * 0.9), "bid": 0, "ask": 0, "option_type": "put"})
        return {"options": {"option": rows}}

    s_out = sensa_desk.build(fake_call, today=s_today, pause=0)
    qqq = (s_out["chains"]["QQQ"] or {}).get("puts", [])
    near = [p for p in qqq if p["dte"] <= 17]
    far = [p for p in qqq if p["dte"] > 17]
    check("sensa: QQQ and SMH chains are built", bool(qqq) and bool((s_out["chains"]["SMH"] or {}).get("puts")) and s_out["chains"]["QQQ"]["price"] == 650.7)
    check("sensa: floor window keeps the 10- and 12-day expirations, $1 strikes 3-7% below", sorted({p["dte"] for p in near}) == [10, 12]
          and all(650.7 * 0.93 <= p["strike"] <= 650.7 * 0.99 for p in near) and any(p["strike"] % 5 for p in near))
    check("sensa: far window keeps expirations around 49, 56 and 76 days, $5 strikes down to 22% below", sorted({p["dte"] for p in far}) == [47, 54, 61, 75, 82]
          and all(p["strike"] % 5 == 0 and 650.7 * 0.78 <= p["strike"] <= 650.7 for p in far), str(sorted({p["dte"] for p in far})))
    check("sensa: only puts with an ask are kept", all(p["ask"] > 0 for p in qqq) and len({(p["exp"], p["strike"]) for p in qqq}) == len(qqq))
    check("sensa: VIX futures come out of put-call parity", s_out["vx"] is not None and s_out["vx"]["front"]["price"] == 25.3 and s_out["vx"]["next"]["price"] == 26.1
          and s_out["vx"]["front"]["exp"] == "2026-12-16", str(s_out["vx"]))
    check("sensa: the day's vol moves", s_out["vol"] == {"vixChgPct": round((23.81 / 22.0 - 1) * 100, 2), "vxnChgPct": 0.0} and s_out["levels"] == {"vix": 23.81, "vxn": 33.34}, str(s_out["vol"]))
    check("sensa: one chain call per expiration", all(len(a["expirations"]) == 1 for n, a in s_calls if n == "get_option_chain"))
    check("sensa: no parity answer without both sides", sensa_desk.implied_future([{"strike": 20, "bid": 1, "ask": 1.2, "option_type": "call"}]) is None)
    check("sensa: no sign-in means nothing is written", sensa_desk.write(data, work) is None and not os.path.exists(os.path.join(data, sensa_desk.OUT_FILE)))
    check("sensa: due with the market open, and off-hours only when the file is missing", sensa_desk.due(time.time(), True, os.path.join(data, "nope.json"))
          and sensa_desk.due(time.time(), False, os.path.join(data, "nope.json")) and not sensa_desk.due(time.time(), False, os.path.join(data, "snapshot.json")))
    os.makedirs(os.path.join(work, "sensa-mcp"))
    with open(sensa_desk.token_path(work), "w", encoding="utf-8") as f:
        f.write("{not json")
    check("sensa: a broken token file reads as no sign-in", sensa_desk.load_token(work) is None)
    with open(sensa_desk.token_path(work), "w", encoding="utf-8") as f:
        json.dump({"saved_at": 1, "expires_at": 0, "response": {"access_token": "abc", "token_type": "Bearer"}}, f)
    check("sensa: the token is read from the file the sign-in script writes", sensa_desk.load_token(work) == "abc")
    print()
    if FAILED:
        print(f"{len(FAILED)} FAILED: " + "; ".join(FAILED))
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
