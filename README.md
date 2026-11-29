# Portfolio Trader

Companion to the [Portfolio dashboard](https://github.com/justintimefordinner-lang/Trading_Dashboard_App). Stage 1: it turns the
dashboard's quant rules into trade **suggestions** and pushes them to your phone with [ntfy](https://ntfy.sh). It places no orders and
holds no broker credentials.

What it suggests:

- short puts to close once 50% of the credit is captured — checked on the clock every 15 minutes (:00, :15, :30, :45) from 11:00 ET (the backtest managed its open puts in its 11:00 run) to the close;
- at the top of each entry hour (11:00 to 15:00 ET, i.e. 9:00 to 1:00 Mountain): new cash-secured puts for every name the Quant
  scan qualifies, sized to the account; covered calls on 100+ share lots with no call on; notes when a name is over its cap or
  collateral exceeds cash. When a slot opens the trader asks the bridge for a fresh scan and picks it up within seconds of it landing.
- the portfolio hedge (backtested 2026-10-14): SMH puts ~10% below spot, 6–12 months out, notional half of committed capital,
  bought when the account is at (within 5% of) its high — the best of the value history the bridge keeps — with the VIX under 20 and at least a quarter invested; held; sold when
  the lot is worth 2.5× its cost or inside 60 days of expiry; nothing rebought until the next new high. Over 2022–2026 it lifted
  the return from 46.9% to 47.6% a year, cut the worst drawdown from 35.8% to 31.1% and took the 2022 loss from 9.4% to 2.7%, for about 1.3% of
  account value a year net (SMH fits a chip-heavy book; `HEDGE_SYM=QQQ` for a broader one). `TRADER_HEDGE=0` turns it off; `HEDGE_*` tunes it.

Every account the dashboard shows gets its own run — each Schwab login, imported or hand-entered accounts — and each notification
names the account it is for.

The dashboard's Trader page has a **Run now** button for a full pass any time, any day, against the scan on disk.

**Auto Trader (paper).** The same rules are also traded, without asking, in a manual account named Auto Trader funded with
`PAPER_CASH` (default $400,000). New puts and calls are booked as positions, closes at 50% and expiries (assignment, called away,
expired) are settled with the bridge's prices, and each round-trip lands in the account's realized P&L, so the dashboard shows the
strategy's paper record under that account. Entries follow the same hourly slots (one new put per name per day) or Run now.
`TRADER_PAPER=0` turns it off.

Each suggestion is pushed once (again after a day, or if the price moves 15%), and logged to `data/trade-suggestions.json`, which the
dashboard's Trader page shows so you can mark each one good, bad or done.

## Install (alongside the dashboard stack)

The image is published to GHCR on every push, for amd64 and arm64, so the stack pulls it like the dashboard and bridge. In the
stack folder on the host, once:

```bash
cd ~/portfolio-manager && curl -fsSL https://raw.githubusercontent.com/justintimefordinner-lang/Portfolio_Trader/main/docker-compose.trader.yml -o docker-compose.trader.yml && mkdir -p trader-state bridge-state/task_inbox && { [ -f trader-state/.env ] || curl -fsSL https://raw.githubusercontent.com/justintimefordinner-lang/Portfolio_Trader/main/.env.example -o trader-state/.env; } && { grep -q "^COMPOSE_FILE=" .env || echo "COMPOSE_FILE=docker-compose.yml:docker-compose.trader.yml" >> .env; }
```

Edit `trader-state/.env`: set `NTFY_TOPIC` to a long random name and `APP_URL` to how you reach the dashboard. Then start:

```bash
cd ~/portfolio-manager && docker compose pull trader && docker compose up -d trader && docker compose logs --tail 5 trader
```

Updates: Settings → Update now in the dashboard pulls the newest trader image along with the others.

On your phone, install the ntfy app and subscribe to the same topic. Pause pushes any time with `touch trader-state/paused`.

## Sensa Market data from the Pi (optional)

`tools/sensa_mcp.sh` signs a machine with no browser in to the Sensa Market MCP server and calls its tools with plain
`curl`: no model and no desktop app. The server signs clients in through a browser; the script prints a link to open on
any other device, then takes the address the browser lands on, pasted back, and trades it for a token kept in
`trader-state/sensa-mcp/` (readable by your user only).

```bash
curl -fsSL https://raw.githubusercontent.com/justintimefordinner-lang/Portfolio_Trader/main/tools/sensa_mcp.sh -o ~/sensa_mcp.sh && chmod +x ~/sensa_mcp.sh
```

Then `~/sensa_mcp.sh login`, and `~/sensa_mcp.sh tools` to list what the server offers. `probe` samples the quote and chain tools
into `~/sensa-probe.txt`, trimmed.

Once a sign-in is there, the trader fetches from Sensa about once an hour while the market is open (`sensa_desk.py`) and writes
`data/hedge-desk-sensa.json` for the dashboard's Hedge Desk: the QQQ and SMH put chains its hedge shapes use, the VIX futures
curve (worked out from VIX options by put-call parity, since Sensa has no futures feed) and the day's move in VIX and VXN. No
model is involved. `SENSA_INTERVAL=0` in `trader-state/.env` turns it off; deleting the sign-in (`sensa_mcp.sh logout`) does too. `status` shows when the token
expires; `logout` revokes and deletes it.
