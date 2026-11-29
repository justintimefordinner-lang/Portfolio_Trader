"""
sensa_desk.py — Sensa Market data for the dashboard's Hedge Desk page.

Optional. It runs only when a Sensa Market sign-in exists in the trader's state
folder (tools/sensa_mcp.sh login puts it there). With one, the trader calls the
Sensa Market MCP server about once an hour and writes
APP_DATA_DIR/hedge-desk-sensa.json:

  * chains — the put side of QQQ and SMH, thinned to the expirations and strikes
             the hedge playbook's shapes use;
  * vx     — this month's and next month's VIX futures. Sensa has no futures
             feed, but a VIX option is an option on the VIX future of its own
             expiration, so the future's price falls out of put-call parity:
             strike + call − put, at the strike where the two cost the same;
  * vol    — today's percent move in VIX and VXN;
  * levels — VIX and VXN themselves.

No model is involved: these are plain HTTPS calls with the saved token. The
dashboard prefers the Schwab bridge's own hedge-desk.json where it has one and
fills the gaps from this file.

The server issues no refresh token. When it starts refusing the saved one, this
logs it once and waits for a new `sensa_mcp.sh login`.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

OUT_FILE = "hedge-desk-sensa.json"
ENDPOINT = os.environ.get("SENSA_MCP_URL", "https://mcp.sensamarket.com/mcp")
INTERVAL = int(os.environ.get("SENSA_INTERVAL", "3600"))  # seconds between runs; 0 turns it off
STALE_AFTER = 18 * 3600  # outside market hours, refresh only a file older than this
PAUSE_SEC = 1.0
PROTOCOL = "2025-06-18"

FUNDS = ("QQQ", "SMH")
# (first day out, last day out, lowest strike kept as a share of spot, highest,
#  days out the playbook's shapes sit at, keep $5 strikes only on a fund over $200)
WINDOWS = (
    (4, 17, 0.93, 0.99, (10,), False),            # the Crisis floor put
    (38, 98, 0.78, 1.00, (49, 56, 76), True),     # put spreads, crisis spreads, far puts
)
EXPIRIES_PER_TARGET = 2
COARSE_ABOVE = 200.0
VX_MIN_DAYS = 7  # a future this close to settlement is no longer "this month's"

OCC = re.compile(r"^([A-Z.]+)(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")


class TokenRefused(Exception):
    """The server answered 401: the saved sign-in is expired or revoked."""


# ---------------------------------------------------------------------------
# Pure helpers (exercised by selftest.py with canned answers)
# ---------------------------------------------------------------------------
def third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(4 - first.weekday()) % 7 + 14)


def vix_monthlies(today: date, n: int = 6) -> list[date]:
    """Standard monthly VIX settlement dates from `today` on: the Wednesday 30
    days before the third Friday of the following month."""
    out: list[date] = []
    year, month = today.year, today.month
    while len(out) < n:
        ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
        settles = third_friday(ny, nm) - timedelta(days=30)
        if settles >= today:
            out.append(settles)
        year, month = ny, nm
    return out


def pick_expirations(listed: list[str], today: date, first: int, last: int, targets: tuple) -> list[str]:
    """The listed expirations inside a window that sit nearest each target."""
    inside: list[tuple[int, str]] = []
    for exp in listed:
        try:
            dte = (date.fromisoformat(exp[:10]) - today).days
        except ValueError:
            continue
        if first <= dte <= last:
            inside.append((dte, exp[:10]))
    keep: set[str] = set()
    for target in targets:
        for _, exp in sorted(inside, key=lambda p: abs(p[0] - target))[:EXPIRIES_PER_TARGET]:
            keep.add(exp)
    return sorted(keep)


def option_rows(data: dict) -> list[dict]:
    """The contracts in a get_option_chain answer, whatever it wraps them in."""
    options = (data or {}).get("options")
    rows = options.get("option") if isinstance(options, dict) else options
    if isinstance(rows, dict):
        rows = [rows]
    return [r for r in (rows or []) if isinstance(r, dict)]


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None  # drops NaN


def thin_puts(rows: list[dict], exp: str, spot: float, lo: float, hi: float, coarse: bool, today: date) -> list[dict]:
    """Puts with an ask, inside the strike band, as the dashboard reads them."""
    out: list[dict] = []
    dte = (date.fromisoformat(exp) - today).days
    for r in rows:
        if str(r.get("option_type", "")).lower() != "put":
            continue
        strike, ask = _num(r.get("strike")), _num(r.get("ask"))
        bid = _num(r.get("bid")) or 0.0
        if strike is None or ask is None or ask <= 0:
            continue
        if not (lo * spot <= strike <= hi * spot):
            continue
        if coarse and abs(strike / 5.0 - round(strike / 5.0)) > 1e-6:
            continue
        out.append({"exp": exp, "dte": dte, "strike": round(strike, 2), "bid": round(bid, 2), "ask": round(ask, 2)})
    out.sort(key=lambda p: p["strike"])
    return out


def implied_future(rows: list[dict]) -> float | None:
    """The VIX future behind one expiration's options, from put-call parity at
    the strike where the call and the put are closest in price."""
    calls: dict[float, float] = {}
    puts: dict[float, float] = {}
    for r in rows:
        strike, bid, ask = _num(r.get("strike")), _num(r.get("bid")), _num(r.get("ask"))
        if strike is None or bid is None or ask is None or ask <= 0 or bid <= 0:
            continue
        side = calls if str(r.get("option_type", "")).lower() == "call" else puts
        side[strike] = (bid + ask) / 2.0
    both = [k for k in calls if k in puts]
    if not both:
        return None
    k = min(both, key=lambda s: abs(calls[s] - puts[s]))
    future = k + calls[k] - puts[k]
    return round(future, 2) if 5.0 < future < 150.0 else None


def quote_map(data: dict) -> dict[str, dict]:
    quotes = (data or {}).get("quotes")
    rows = quotes.get("quote") if isinstance(quotes, dict) else quotes
    if isinstance(rows, dict):
        rows = [rows]
    return {str(r.get("symbol", "")).upper(): r for r in (rows or []) if isinstance(r, dict)}


def last_price(q: dict | None) -> float | None:
    v = _num((q or {}).get("last"))
    return v if v and v > 0 else None


def pct_move(q: dict | None) -> float | None:
    """Today's move in percent, from last against the previous close."""
    last, prev = last_price(q), _num((q or {}).get("prevclose"))
    if last is None or not prev or prev <= 0:
        return None
    return round((last / prev - 1.0) * 100.0, 2)


def tool_data(result: dict) -> dict:
    """The payload of one tools/call result: structuredContent.data when the
    server sends it, otherwise the JSON carried as text."""
    structured = (result or {}).get("structuredContent")
    if isinstance(structured, dict):
        data = structured.get("data", structured)
        if isinstance(data, dict):
            return data
    for part in (result or {}).get("content") or []:
        if isinstance(part, dict) and part.get("type") == "text":
            try:
                parsed = json.loads(part.get("text") or "")
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, dict):
                return parsed
    return {}


def build(call, today: date | None = None, pause: float = PAUSE_SEC) -> dict:
    """The whole payload. `call(name, arguments)` returns one tool's data dict."""
    today = today or date.today()
    quotes = quote_map(call("get_live_quotes", {"symbols": ["VIX", "VXN", *FUNDS]}))

    chains: dict[str, dict | None] = {}
    for sym in FUNDS:
        spot = last_price(quotes.get(sym))
        puts: list[dict] = []
        if spot:
            time.sleep(pause)
            listed = list(((call("get_option_expirations", {"underlying": sym, "withSettlementTime": False}) or {}).get("expirations") or {}).keys())
            for first, last, lo, hi, targets, coarse_ok in WINDOWS:
                for exp in pick_expirations(listed, today, first, last, targets):
                    time.sleep(pause)
                    rows = option_rows(call("get_option_chain", {"underlying": sym, "expirations": [exp]}))
                    puts.extend(thin_puts(rows, exp, spot, lo, hi, coarse_ok and spot >= COARSE_ABOVE, today))
        puts.sort(key=lambda p: (p["dte"], p["strike"]))
        chains[sym] = {"sym": sym, "price": round(spot, 2), "puts": puts} if spot and puts else None

    vx = None
    time.sleep(pause)
    listed_vix = set(k[:10] for k in ((call("get_option_expirations", {"underlying": "VIX", "withSettlementTime": False}) or {}).get("expirations") or {}).keys())
    months = [d for d in vix_monthlies(today) if (d - today).days > VX_MIN_DAYS and d.isoformat() in listed_vix][:2]
    if len(months) == 2:
        legs = []
        for d in months:
            time.sleep(pause)
            price = implied_future(option_rows(call("get_option_chain", {"underlying": "VIX", "expirations": [d.isoformat()]})))
            if price is None:
                break
            legs.append({"sym": f"VIX options {d.isoformat()}", "price": price, "exp": d.isoformat()})
        if len(legs) == 2:
            vx = {"front": legs[0], "next": legs[1], "method": "put-call parity on VIX options"}

    vol = {k: v for k, v in (("vixChgPct", pct_move(quotes.get("VIX"))), ("vxnChgPct", pct_move(quotes.get("VXN")))) if v is not None}
    return {
        "meta": {"asOf": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": "sensa-market"},
        "chains": chains,
        "vx": vx,
        "vol": vol or None,
        "levels": {"vix": last_price(quotes.get("VIX")), "vxn": last_price(quotes.get("VXN"))},
    }


# ---------------------------------------------------------------------------
# The MCP connection
# ---------------------------------------------------------------------------
def token_path(state_dir: str) -> str:
    return os.path.join(state_dir, "sensa-mcp", "token.json")


def load_token(state_dir: str) -> str | None:
    try:
        with open(token_path(state_dir), encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return None
    token = ((saved or {}).get("response") or {}).get("access_token")
    return token if isinstance(token, str) and token else None


class Mcp:
    """Just enough of the MCP streamable-HTTP transport to call tools."""

    def __init__(self, token: str, endpoint: str = ENDPOINT):
        import requests

        self.http = requests.Session()
        self.endpoint = endpoint
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
        }
        self.next_id = 1
        opened = self._post("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "portfolio-trader", "version": "1"}})
        if "result" not in opened:
            raise RuntimeError(f"the server did not open a session: {str(opened)[:160]}")
        self._post("notifications/initialized", None, notify=True)

    def _post(self, method: str, params, notify: bool = False) -> dict:
        body: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            body["id"] = self.next_id
            self.next_id += 1
        resp = self.http.post(self.endpoint, headers=self.headers, json=body, timeout=90)
        if resp.status_code == 401:
            raise TokenRefused()
        resp.raise_for_status()
        session = resp.headers.get("Mcp-Session-Id")
        if session:
            self.headers["Mcp-Session-Id"] = session
        if notify:
            return {}
        text = resp.text or ""
        if "text/event-stream" in (resp.headers.get("Content-Type") or ""):
            # The answer is the last data: line that carries this request's id.
            answer: dict = {}
            for line in text.splitlines():
                if not line.startswith("data:"):
                    continue
                try:
                    msg = json.loads(line[5:].strip())
                except ValueError:
                    continue
                if isinstance(msg, dict) and ("result" in msg or "error" in msg):
                    answer = msg
            return answer
        try:
            parsed = json.loads(text)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def call(self, name: str, arguments: dict) -> dict:
        msg = self._post("tools/call", {"name": name, "arguments": arguments})
        if "error" in msg:
            raise RuntimeError(f"{name}: {str(msg['error'])[:160]}")
        result = msg.get("result") or {}
        if result.get("isError"):
            raise RuntimeError(f"{name}: {str(result.get('content'))[:160]}")
        return tool_data(result)


def write(data_dir: str, state_dir: str) -> dict | None:
    """One run: fetch, build, write. None when there is no sign-in."""
    token = load_token(state_dir)
    if not token:
        return None
    payload = build(Mcp(token).call)
    out_path = os.path.join(data_dir, OUT_FILE)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    os.replace(tmp, out_path)
    return payload


# ---------------------------------------------------------------------------
# Called from the trader's loop every few seconds; decides for itself when to run
# ---------------------------------------------------------------------------
_next_run = 0.0
_running = False
_refused_logged = False


def due(now: float, market_is_open: bool, out_path: str) -> bool:
    if INTERVAL <= 0 or now < _next_run:
        return False
    if market_is_open:
        return True
    try:
        return now - os.path.getmtime(out_path) > STALE_AFTER
    except OSError:
        return True  # no file yet: fetch once so the page has something


def tick(data_dir: str, state_dir: str, market_is_open: bool, log=print) -> None:
    """Start a run when one is due. The run itself (a dozen calls, a few megabytes)
    goes on a thread of its own so the trader's passes are never held up by it."""
    global _next_run, _running
    now = time.time()
    if _running or not os.path.exists(token_path(state_dir)):
        return
    if not due(now, market_is_open, os.path.join(data_dir, OUT_FILE)):
        return
    _next_run = now + max(300, INTERVAL)
    _running = True
    import threading

    threading.Thread(target=_run, args=(data_dir, state_dir, log), name="sensa-desk", daemon=True).start()


def _run(data_dir: str, state_dir: str, log) -> None:
    global _refused_logged, _running
    try:
        _run_once(data_dir, state_dir, log)
    finally:
        _running = False


def _run_once(data_dir: str, state_dir: str, log) -> None:
    global _refused_logged
    try:
        payload = write(data_dir, state_dir)
    except TokenRefused:
        if not _refused_logged:
            log("sensa: the server refused the saved sign-in — run sensa_mcp.sh login again")
            _refused_logged = True
        return
    except Exception as exc:  # noqa: BLE001 — Sensa being down must never touch the trader
        log(f"sensa: {str(exc)[:160]}")
        return
    _refused_logged = False
    if payload:
        counts = ", ".join(f"{s} {len((payload['chains'].get(s) or {}).get('puts', []))} puts" for s in FUNDS)
        vx = payload.get("vx")
        curve = f"VIX futures {vx['front']['price']} / {vx['next']['price']}" if vx else "no VIX curve"
        log(f"sensa: hedge desk data written ({counts}; {curve})")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    result = write(os.environ.get("APP_DATA_DIR", "/app/data"), os.environ.get("TRADER_STATE_DIR", "."))
    print("no Sensa sign-in found" if result is None else json.dumps({k: result[k] for k in ("meta", "vx", "vol", "levels")}, indent=2))
