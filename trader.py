"""
trader.py — stage 1: suggestions only.

Every TRADER_INTERVAL seconds during the session it rebuilds the suggestion list
from the bridge's files (suggest.py) for EVERY account the dashboard shows,
pushes anything new to your phone through ntfy (notify.py) with the account
named, and writes data/trade-suggestions.json for the dashboard's Trader page.
It never places an order; there is no broker client in here.

Timing (the backtest traded once a day at 11:00 ET; the user wants it hourly):
  * passes run on the clock, at whole multiples of TRADER_INTERVAL (900 s =
    :00, :15, :30, :45), not counted from start-up, so a slot is seen the
    moment it opens;
  * closes at 50% are checked on every pass, all session, every account;
  * new puts, covered calls and notes are built once per entry slot: the top of
    each hour in TRADER_ENTRY_HOURS (default 11,12,13,14,15 ET = 9:00 to 1:00
    Mountain), with TRADER_ENTRY_SLOT_MINUTES after the hour to get it done. At
    the first pass of a slot the trader asks the bridge for a fresh Quant scan
    (task_inbox/quant_scan) and waits for one no older than TRADER_SCAN_MAX_AGE
    seconds before the slot opened. While it waits it looks for that scan every
    POLL seconds and runs the pass as soon as it lands, not at the next tick.
    If a day ends with no slot served, a note says so.
  * the dashboard's "Run now" drops data/trader-run: a full pass, any time, any
    day, against whatever scan is on disk.
  * the hedges (the long-dated SMH puts and the playbook's book on top of them,
    playbook.py) follow the same clock: their sells are checked on every pass,
    their buys built in the entry slots. What the playbook has to remember
    between passes is kept in /state/playbook.json.

Accounts: every account in the merged snapshot (base data/, data/acct2/,
data/manual/ …) except the Auto Trader paper account, which paper.py runs on
the same slots. TRADER_ACCOUNTS=id1,id2 limits it. Accounts combined on the
Trader page (data/trader-groups.json) run as one book under the group's name.
The list is re-read on every pass, and between passes too (sync_accounts), so
an account that is added, removed or combined shows without a restart.

Dedupe: a suggestion is pushed once, and again only if it is still standing a
day later or its price has moved more than 15%. What was sent lives in
/state/sent.json so a restart doesn't re-push everything.

Pause: touch /state/paused to stop pushes (the file is still written).
"""
from __future__ import annotations

import json
import os
import socket
import time
from datetime import date, datetime, timedelta, timezone

try:  # /state/.env first: the modules below read their settings from the environment as they load
    from dotenv import load_dotenv as _load_env

    _load_env()
except ImportError:
    pass

import notify  # noqa: E402
import paper  # noqa: E402
import playbook  # noqa: E402
import suggest  # noqa: E402

DATA_DIR = os.environ.get("APP_DATA_DIR", "/app/data")
STATE_DIR = os.environ.get("TRADER_STATE_DIR", ".")
INBOX_DIR = os.environ.get("TRADER_INBOX_DIR", "/app/task_inbox")  # the bridge's task_inbox, if mounted
OUT_FILE = "trade-suggestions.json"
FEEDBACK_FILE = "trade-feedback.json"  # the app writes: {key: {"status": "good"|"bad"|"done"|"skip", "at": iso}}
RUN_FILE = "trader-run"  # the app writes it; a pass runs within POLL seconds and removes it
SENT_FILE = os.path.join(STATE_DIR, "sent.json")
DAY_FILE = os.path.join(STATE_DIR, "day.json")  # {"scanRequested": slot, "entriesBuilt": slot, "entriesDay": date}
PAUSE_FILE = os.path.join(STATE_DIR, "paused")
PASS_FILE = os.path.join(STATE_DIR, "passes.json")  # what each recent pass did, shown on the Trader page
PASS_KEEP = 16
INTERVAL = int(os.environ.get("TRADER_INTERVAL", "900"))
POLL = 5  # seconds between looks for the run marker
ENTRY_HOURS = [int(h) for h in (os.environ.get("TRADER_ENTRY_HOURS") or "11,12,13,14,15").split(",") if h.strip()]  # Eastern
SLOT_MINUTES = int(os.environ.get("TRADER_ENTRY_SLOT_MINUTES", "50"))  # how long after the hour a slot stays open
SCAN_MAX_AGE = int(os.environ.get("TRADER_SCAN_MAX_AGE", "1800"))  # a scan this much older than the slot start is stale
ACCOUNTS = [a.strip() for a in (os.environ.get("TRADER_ACCOUNTS") or "").split(",") if a.strip()]  # empty = every account
RESEND_AFTER_SEC = 24 * 3600
RESEND_MOVE_PCT = 15.0
KEEP = 300  # suggestions kept in the file
ENTRY_KINDS = ("csp", "cc", "cc-close", "hedge", "note")
HWM_FILE = os.path.join(STATE_DIR, "hwm.json")  # {account id: {"high": dollars, "at": iso}}: the hedge rule's high-water marks
PB_FILE = os.path.join(STATE_DIR, "playbook.json")  # per account: the hedge ladders' lot sizes and the playbook's pacing (which round, which half)

socket.setdefaulttimeout(30)


def _log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def _read(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def _write(path: str, payload) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)


# ---- Eastern time without a tz database (US rules since 2007) -----------------
def _nth_sunday(year: int, month: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def _et_offset(d: date) -> int:
    return -4 if _nth_sunday(d.year, 3, 2) <= d < _nth_sunday(d.year, 11, 1) else -5


def to_et(now: datetime | None = None) -> datetime:
    """Any datetime (naive = UTC) as an aware Eastern-time datetime."""
    now = now or datetime.now(timezone.utc)
    utc = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    off = _et_offset((utc + timedelta(hours=_et_offset(utc.date()))).date())
    return utc.astimezone(timezone(timedelta(hours=off)))


def market_open(now: datetime | None = None) -> bool:
    et = to_et(now)
    if et.weekday() >= 5:
        return False
    mins = et.hour * 60 + et.minute
    return 570 <= mins < 960


def active(now: datetime | None = None) -> bool:
    """When the rules run on their own: market hours, from the first entry hour on.
    The backtest managed its open puts in its 11:00 ET run, so closes wait for it too."""
    if not market_open(now):
        return False
    et = to_et(now)
    return not ENTRY_HOURS or et.hour >= min(ENTRY_HOURS)


def current_slot(now: datetime | None = None) -> tuple[str, datetime] | None:
    """The entry slot `now` falls in: (key "YYYY-MM-DDTHH", the slot's start), or None."""
    et = to_et(now)
    if et.weekday() >= 5 or et.hour not in ENTRY_HOURS or et.minute >= SLOT_MINUTES:
        return None
    start = et.replace(minute=0, second=0, microsecond=0)
    return start.strftime("%Y-%m-%dT%H"), start


def in_entry_window(now: datetime | None = None) -> bool:
    return current_slot(now) is not None


def last_slot_of_day(slot_key: str) -> bool:
    return slot_key.endswith(f"T{max(ENTRY_HOURS):02d}")


def scan_fresh(scan: dict | None, slot_start: datetime) -> bool:
    """True when the Quant scan was produced for this slot: no older than SCAN_MAX_AGE before it opened."""
    as_of = ((scan or {}).get("meta") or {}).get("asOf")
    if not as_of:
        return False
    try:
        t = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    except ValueError:
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t >= slot_start - timedelta(seconds=SCAN_MAX_AGE)


def next_pass_at(now: float) -> float:
    """The next pass time on the clock: the next whole multiple of INTERVAL (900 s = :00, :15, :30, :45)."""
    return (int(now) // INTERVAL + 1) * INTERVAL


def scan_landed(when: datetime | None = None) -> bool:
    """True when the open slot hasn't had its entries yet and a scan fresh enough for it is on disk."""
    when = when or datetime.now(timezone.utc)
    slot = current_slot(when)
    if not slot or not active(when) or (_read(DAY_FILE, {}) or {}).get("entriesBuilt") == slot[0]:
        return False
    return scan_fresh(_read(os.path.join(DATA_DIR, "quant-scan.json"), None), slot[1])


def request_scan(slot_key: str) -> bool:
    """Drop the bridge's task_inbox/quant_scan marker once per slot. False when the inbox isn't mounted."""
    day = _read(DAY_FILE, {}) or {}
    if day.get("scanRequested") == slot_key:
        return False
    if not os.path.isdir(INBOX_DIR):
        return False
    try:
        with open(os.path.join(INBOX_DIR, "quant_scan"), "w", encoding="utf-8") as f:
            f.write(datetime.now(timezone.utc).isoformat(timespec="seconds"))
    except OSError:
        return False
    _write(DAY_FILE, {**day, "scanRequested": slot_key})
    return True


def should_push(s: dict, sent: dict, now: float) -> bool:
    prev = sent.get(s["key"])
    if not prev:
        return True
    if now - prev.get("at", 0) >= RESEND_AFTER_SEC:
        return True
    p0, p1 = prev.get("price"), s.get("price")
    if p0 and p1 and abs(p1 - p0) / p0 * 100 >= RESEND_MOVE_PCT:
        return True
    return False


def accounts_in(ctx: dict) -> list[dict]:
    """The accounts the rules run for, in the dashboard's order; the paper account runs on its own."""
    snap = ctx.get("snapshot") or {}
    listed = [a for a in snap.get("accounts") or [] if isinstance(a, dict) and a.get("id")]
    if not listed:
        listed = [{"id": k} for k in (snap.get("data") or {})]
    return [a for a in listed if a["id"] != paper.PAPER_ID and (not ACCOUNTS or a["id"] in ACCOUNTS)]


def _migrate_keys(keys: list[str], account_ids: list[str], primary: str | None) -> dict[str, str]:
    """Keys written before accounts were named (kind-first) belong to the first account."""
    out: dict[str, str] = {}
    for k in keys:
        if primary and not any(k.startswith(a + "|") for a in account_ids) and k.split("|", 1)[0] in ("csp", "close", "cc", "note"):
            out[k] = f"{primary}|{k}"
    return out


def run_once(force: bool = False, now: float | None = None, entries: bool | None = None, when: datetime | None = None,
             requested: bool = False) -> dict:
    """One pass. `entries` forces the entry half on/off (None = follow the slots). Returns a summary for the log and the self-test."""
    now = now or time.time()
    when = when or datetime.fromtimestamp(now, timezone.utc)
    if not force and not active(when):
        return {"skipped": "market closed" if not market_open(when) else f"before {min(ENTRY_HOURS):02d}:00 ET"}
    ctx = suggest.load_context(DATA_DIR)
    ctx["hwm"] = _read(HWM_FILE, {}) or {}  # the hedge rule's high-water marks; written back after the pass
    ctx["pb"] = _read(PB_FILE, {}) or {}
    today = to_et(when).date().isoformat()
    day = _read(DAY_FILE, {}) or {}
    slot = current_slot(when)
    waiting = False
    if entries is None:
        entries = False
        if slot and day.get("entriesBuilt") != slot[0]:
            if request_scan(slot[0]):
                _log(f"entry slot {slot[0]} open — asked the bridge for a fresh Quant scan")
                day = _read(DAY_FILE, {}) or {}
            if scan_fresh(ctx.get("scan"), slot[1]):
                entries = True
            else:
                waiting = True

    accts = accounts_in(ctx)
    ids = [a["id"] for a in accts]
    fresh: list[dict] = []
    for a in accts:
        label = suggest.account_label(a)
        try:
            built = suggest.build(ctx, a["id"], today=to_et(when).date(), entries=entries)
        except Exception as exc:  # noqa: BLE001 — one account's bad data must not silence the others
            _log(f"{label}: ERROR - {exc}")
            continue
        for i, s in enumerate(built):
            s["key"] = f"{a['id']}|{s['key']}"
            s["account"] = label
            s["seq"] = i  # position in build(): for new puts, the ranked queue order the page sorts by
            fresh.append(s)
    if waiting and slot and last_slot_of_day(slot[0]) and not in_entry_window(when + timedelta(seconds=INTERVAL)) and day.get("entriesDay") != today:
        # the day's last slot is closing and no slot was served: say so instead of staying silent
        fresh.append({"key": f"note|scan|{today}", "kind": "note", "symbol": "—", "accountId": "",
                      "title": "No fresh Quant scan today",
                      "detail": "Every entry slot passed without a scan newer than its start, so no new puts were evaluated today. Check the bridge's quant scan.",
                      "amount": None, "rule": "entry slots"})
    if entries:
        day = {**day, "entriesBuilt": slot[0] if slot else f"{today}Trun", "entriesDay": today}
        _write(DAY_FILE, day)
    evaluated = set(ENTRY_KINDS) | {"close", "hedge-close"} if entries else {"close", "hedge-close"}

    # The Auto Trader paper account: same rules, booked as trades, on the same slots.
    paper_meta = None
    if paper.ENABLED:
        try:
            paper_meta = paper.run(ctx, DATA_DIR, entries=entries, today=to_et(when).date(),
                                   vix=((ctx.get("vix") or {}).get("inputs") or {}).get("vix"),
                                   market_open=active(when))  # a Run now at 3 a.m. (or 10 a.m.) suggests; it does not fill
        except Exception as exc:  # noqa: BLE001 — the paper book must never block the live suggestions
            _log(f"paper: ERROR - {exc}")
    _write(HWM_FILE, ctx.get("hwm") or {})
    _write(PB_FILE, ctx.get("pb") or {})

    out_path = os.path.join(DATA_DIR, OUT_FILE)
    existing = {s["key"]: s for s in (_read(out_path, {}) or {}).get("suggestions", [])}
    feedback = _read(os.path.join(DATA_DIR, FEEDBACK_FILE), {}) or {}
    sent = _read(SENT_FILE, {}) or {}
    # Rows and receipts from before accounts were named: keep them, under the first account.
    primary = ids[0] if ids else None
    for old, new in _migrate_keys(list(existing), ids, primary).items():
        row = existing.pop(old)
        existing[new] = {**row, "key": new}
    for old, new in _migrate_keys(list(sent), ids, primary).items():
        sent[new] = sent.pop(old)
    for old, new in _migrate_keys(list(feedback), ids, primary).items():
        feedback[new] = feedback.pop(old)
    paused = os.path.exists(PAUSE_FILE)
    cfg = notify.config()
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")

    pushed = 0
    merged: dict[str, dict] = {}
    for s in fresh:
        prior = existing.get(s["key"])
        row = {**s, "firstSeen": (prior or {}).get("firstSeen") or stamp, "lastSeen": stamp, "status": "new"}
        fb = feedback.get(s["key"])
        if fb and fb.get("status"):
            row["status"] = fb["status"]  # the app's verdict wins
        if row["status"] in ("new",) and not paused and should_push(s, sent, now):
            try:
                ok = notify.push(s, cfg)
            except Exception as exc:  # noqa: BLE001 — one bad notification must not sink the pass
                _log(f"push failed for {s.get('key')}: {exc}")
                ok = False
            if ok:
                pushed += 1
                sent[s["key"]] = {"at": now, "price": s.get("price")}
                row["pushedAt"] = stamp
        elif prior and prior.get("pushedAt"):
            row["pushedAt"] = prior["pushedAt"]
        merged[s["key"]] = row
    # Suggestions that stopped applying stay in the log, marked, so the page can show history.
    # Only kinds this pass evaluated can expire: between slots, the morning's puts stand.
    for key, prior in existing.items():
        if key in merged:
            continue
        gone = bool(prior.get("accountId")) and prior["accountId"] not in ids  # removed, or now part of combined accounts
        if prior.get("status") == "new" and (prior.get("kind") in evaluated or gone):
            prior = {**prior, "status": "expired", "expiredAt": prior.get("expiredAt") or stamp}
        merged[key] = prior

    rows = sorted(merged.values(), key=lambda r: r.get("lastSeen", ""), reverse=True)[:KEEP]
    _write(out_path, {
        "meta": {"asOf": stamp, "interval": INTERVAL, "paused": paused, "ntfy": bool(cfg["topic"]),
                 "window": f"{ENTRY_HOURS[0]:02d}:00–{ENTRY_HOURS[-1]:02d}:00 ET hourly" if ENTRY_HOURS else "off",
                 "slots": ENTRY_HOURS, "entriesBuilt": day.get("entriesBuilt"),
                 "accounts": [suggest.account_label(a) for a in accts],
                 "lastPass": "run now" if requested else ("entries" if entries else "closes"),
                 "paper": paper_meta, "build": (os.environ.get("BUILD_SHA") or "")[:7] or None,
                 "active": sum(1 for r in rows if r["status"] == "new"), "pushed": pushed},
        "suggestions": rows,
    })
    _write(SENT_FILE, sent)
    return {"active": sum(1 for r in rows if r["status"] == "new"), "pushed": pushed, "paused": paused,
            "entries": entries, "accounts": len(accts), **({"waiting": "scan"} if waiting else {})}


def note_pass(kind: str, result: dict) -> None:
    """Record what a pass did ("auto" or "run now") so the Trader page can show it.
    Repeats of the same skip (market closed, overnight) collapse into one line."""
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    passes = _read(PASS_FILE, []) or []
    row = {"at": stamp, "kind": kind, **{k: v for k, v in result.items() if k in ("skipped", "waiting", "entries", "pushed", "active", "paused", "error")}}
    last = passes[-1] if passes else None
    if last and row.get("skipped") and last.get("kind") == kind and last.get("skipped") == row["skipped"]:
        last["at"] = stamp
        last["count"] = int(last.get("count") or 1) + 1
    else:
        passes.append(row)
    passes = passes[-PASS_KEEP:]
    _write(PASS_FILE, passes)
    out_path = os.path.join(DATA_DIR, OUT_FILE)
    doc = _read(out_path, None)
    if isinstance(doc, dict) and isinstance(doc.get("meta"), dict):
        doc["meta"]["passes"] = passes
        _write(out_path, doc)


def sync_accounts() -> bool:
    """Between passes (nights, weekends) the Trader page's account list still follows the
    dashboard: an account added, removed or combined shows within one interval, and what was
    open for an account that is no longer run is marked expired. No rules run, nothing is pushed."""
    out_path = os.path.join(DATA_DIR, OUT_FILE)
    doc = _read(out_path, None)
    if not isinstance(doc, dict) or not isinstance(doc.get("meta"), dict):
        return False
    accts = accounts_in(suggest.load_context(DATA_DIR))
    if not accts:  # no snapshot readable right now: leave the page as it is
        return False
    labels, ids = [suggest.account_label(a) for a in accts], {a["id"] for a in accts}
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    changed = doc["meta"].get("accounts") != labels
    rows = [r for r in doc.get("suggestions") or [] if isinstance(r, dict)]
    for r in rows:
        if r.get("status") == "new" and r.get("accountId") and r["accountId"] not in ids:
            r["status"], r["expiredAt"] = "expired", stamp
            changed = True
    if not changed:
        return False
    doc["meta"]["accounts"] = labels
    doc["meta"]["active"] = sum(1 for r in rows if r.get("status") == "new")
    _write(out_path, doc)
    _log("accounts changed: now " + ", ".join(labels))
    return True


def _groups_stamp() -> float:
    try:
        return os.path.getmtime(os.path.join(DATA_DIR, suggest.GROUPS_FILE))
    except OSError:
        return 0.0


def run_requested() -> bool:
    """The app's "Run now": a full pass, whatever the clock says. Removes the marker first so a failing pass can't loop."""
    path = os.path.join(DATA_DIR, RUN_FILE)
    if not os.path.exists(path):
        return False
    try:
        os.remove(path)
    except OSError:
        pass
    r = run_once(force=True, entries=True, requested=True)
    _log(f"run now: {r}")
    note_pass("run now", r)
    return True


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    cfg = notify.config()
    hours = ", ".join(f"{h:02d}:00" for h in ENTRY_HOURS) or "none"
    _log(f"trader started — closes every {INTERVAL}s from {min(ENTRY_HOURS):02d}:00 ET to the close, entries at {hours} ET, every account; "
         + (f"hedge {suggest.H['sym']} {suggest.H['frac']:.0%} at highs, out at " + (f"{suggest.H['t1']:g}x/{suggest.H['t2']:g}x/{suggest.H['t3']:g}x; " if suggest.H["ladder"] else f"{suggest.H['tp']:g}x; ") if suggest.H["on"] else "hedge off; ")
         + ("playbook hedges on; " if playbook.ON else "playbook hedges off; ") + ("exposure ceiling on; " if playbook.CEILING_ON else "exposure ceiling off; ") + "ntfy "
         + (f"{cfg['url']}/{cfg['topic'][:4]}…" if cfg["topic"] else "OFF (set NTFY_TOPIC)")
         + ("" if os.path.isdir(INBOX_DIR) else "; bridge inbox not mounted, relying on its scheduled scan"))
    next_pass = 0.0  # a pass at start-up (the clock still decides what it does), then on the clock
    waiting = False
    groups_seen = _groups_stamp()
    while True:
        try:
            early = waiting and scan_landed()
            if time.time() >= next_pass or early:
                if early:
                    _log("fresh Quant scan landed — running the slot's pass now")
                next_pass = next_pass_at(time.time())
                r = run_once()  # never forced: the clock decides, Run now overrides
                _log(f"pass: {r}")
                note_pass("auto", r)
                waiting = r.get("waiting") == "scan"
                if r.get("skipped"):
                    sync_accounts()  # the market is closed, but accounts still come and go
            if _groups_stamp() != groups_seen:  # accounts were combined or split on the Trader page
                groups_seen = _groups_stamp()
                sync_accounts()
            run_requested()
        except Exception as exc:  # noqa: BLE001 — never let one bad pass stop the loop
            _log(f"ERROR - {exc}")
            try:
                note_pass("auto", {"error": str(exc)[:160]})
            except Exception:  # noqa: BLE001
                pass
        time.sleep(POLL)


if __name__ == "__main__":
    main()
