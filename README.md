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
  bought when the account is at (within 5% of) its high — the best of the value history the bridge keeps — with the VIX under 20 and at least a quarter invested; held; the whole
  lot sold when it is worth 2.5× its cost, or inside 60 days of expiry; nothing rebought until the next new high. Through November 2026 the
  hedge took the strategy from 28.3% a year with a 56.0% worst drop to 30.0% and 46.3% (SMH fits a chip-heavy book; `HEDGE_SYM=QQQ` for a
  broader one). Selling it in three pieces (30% at 2×, 30% at 2.5×, the rest at 3×) did better for the hedge alone (31.8%) but worse with the
  playbook on top (30.3% against 31.5%), so it is off; `HEDGE_LADDER=1` turns it on. `TRADER_HEDGE=0` turns the hedge off; `HEDGE_*` tunes it.
- covered calls are picked from every strike the bridge prices 7–21 days out (`callChain` on each 100-share holding): the furthest one at or
  above cost still paying 0.5% of cost a week, as the backtest picked it. Without that list (an older bridge) the four 0.30-delta rows are used.
- LEAPS on assigned shares: the bridge lists the long-dated calls for each 100-share holding (`leapsChain`). The paper account buys one
  call per 100 shares on a name with no long call: the strike nearest 0.75 delta in the expiration nearest 450 days out (420–480 only), at
  the ask, before the new puts are sized, with free cash, which includes the VIX margin allowance (so its cash can go below zero by that
  much). It is sold when the shares are gone or it gets within 90 days. No expiration in the window, or no cash: nothing is bought and it
  is tried again each entry pass. For every other account this stays a note, since a long call there may be a position of your own.
  `docker compose exec trader python /opt/trader/paper.py leaps-book SYMBOL:STRIKE:EXPIRATION:QTY:PRICE:DATE ...` books purchases dated
  in the past (the trader has no option prices for past days); `paper.py undo` reverses them.
- a covered call that has given up 80% of its credit is bought back and replaced, but only when that same pick finds another call to sell
  (backtest 165: 34.1% a year against 31.9% for never closing, same drawdown; buying back at 90% made no difference). With nothing to
  replace it, the call stays on to expiry. Checked with the entries, not on the 15-minute close checks.
- on top of that hedge, the client hedge playbook (`playbook.py`, the rules the dashboard's Hedge Desk reads): a dial with four settings (Calm,
  Uneasy, Stressed, Crisis) set from VXN, VIX, the VIX curve and the drawdown; a quarterly budget by setting (1.75%, 2.5%, 0.75%, 0.25% of the
  account) under a 5% yearly cap counted as net cost and a 3% limit on premium at risk; QQQ and SMH puts, put spreads and crisis spreads bought
  in pieces (a third on each of three Fridays in Calm, more any week VIX is under 15; two halves three days apart in Uneasy; two halves two days apart on any day in Stressed, green days included, with a third clip only on a 3% down day or a new low, which means QQQ, or SMH for the SMH piece, closing below its lowest close since the selloff began (since the dial last read Calm), not a 52-week low and not the account value; never, in any setting, on a day VIX or VIX's tech twin VXN is up 15%; one
  floor put in Crisis), each with a skip line, priced from the chains in `data/hedge-desk.json` or `data/hedge-desk-sensa.json`; and a cash-in
  ladder checked on every pass (a far put: 30% at 2×, 30% at 4×, the rest at VIX 40 or rolled 30 days out; a spread: half at 2×, all at 80% of
  its width or VIX 40, rolled 10 days out while it is paying). A put bought five months out or more is the long-dated hedge above, not the
  playbook's, and stays outside its budget. VIX call spreads are sized and described but not priced (there is no VIX option chain in the data
  folder), so they arrive as a note. `TRADER_PLAYBOOK=0` turns the playbook off.
- the playbook's exposure ceiling: no new short puts while the account already acts like more stock than the VXN zone allows (shares, sold puts
  and long calls at their delta, less covered calls: 70% of the account under VXN 15, 80% under 19, 95% under 25, none above). A note says so
  when it stops a put. `TRADER_CEILING=0` turns it off.

The last two are the best run of the November 2026 study (run 148): the long-dated SMH hedge, the playbook on top and the exposure ceiling made
31.5% a year with a 39.7% worst drop, against 30.0% and 46.3% for the SMH hedge alone. The playbook in place of the SMH hedge did worse than
either. That run sold the SMH hedge whole at 2.5×; the three-piece exit was tested on the SMH hedge alone, not together with the playbook.

Every account the dashboard shows gets its own run — each Schwab login, imported or hand-entered accounts — and each notification
names the account it is for. The list is re-read on every pass and between passes, so an account that is added or removed shows on the
Trader page without a restart. **Combine accounts** on the Trader page runs two or more accounts as one book under a name you give
them (free cash, per-name caps, hedges and the exposure ceiling are worked out on the accounts together), and they stop showing on
their own; the choice is kept in `data/trader-groups.json`.

The dashboard's Trader page has a **Run now** button for a full pass any time, any day, against the scan on disk.

**Auto Trader (paper).** The same rules are also traded, without asking, in a manual account named Auto Trader funded with
`PAPER_CASH` (default $400,000). New puts and calls are booked as positions, closes at 50% and expiries (assignment, called away,
expired) are settled with the bridge's prices, and each round-trip lands in the account's realized P&L, so the dashboard shows the
strategy's paper record under that account. Entries follow the same hourly slots (one new put per name per day) or Run now.
The hedges are traded too: long puts are paid for from cash, a playbook put spread is booked as two rows at its debit and sold or
settled as one position, and each sale lands in the account's closed LEAPS or closed spreads. `TRADER_PAPER=0` turns it off.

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

## Sensa Market from the command line (optional)

The dashboard has its own Sensa Market connection now (Settings → Sensa Market connection), which signs in and fetches
the Hedge Desk's data with no commands. This script is the same sign-in for a terminal, useful for looking at what the
server returns.

`tools/sensa_mcp.sh` signs a machine with no browser in to the Sensa Market MCP server and calls its tools with plain
`curl`: no model and no desktop app. The server signs clients in through a browser; the script prints a link to open on
any other device, then takes the address the browser lands on, pasted back, and trades it for a token kept in
`trader-state/sensa-mcp/` (readable by your user only).

```bash
curl -fsSL https://raw.githubusercontent.com/justintimefordinner-lang/Portfolio_Trader/main/tools/sensa_mcp.sh -o ~/sensa_mcp.sh && chmod +x ~/sensa_mcp.sh
```

Then `~/sensa_mcp.sh login`, and `~/sensa_mcp.sh tools` to list what the server offers. `probe` samples the quote and chain tools
into `~/sensa-probe.txt`, trimmed. `status` shows when the token
expires; `logout` revokes and deletes it.

## Spread Desk (optional, paper only)

Sells same-day SPX credit spreads on two $50,000 **paper** accounts. It can read Schwab's market data and nothing else; there is no order call in it.

| Account | Who decides |
|---|---|
| Rules only | A fixed list of tested setups (`desk_setups.json`) and fixed risk limits |
| Rules + agents | The same trades, but a market agent can shrink or block each one |

**Every hour from 10 AM to 3 PM Eastern** three watchers measure trend, volatility and the day so far. If a tested setup fits, the desk picks a $10-wide spread near 15 delta. A trade can lose 2% of the account at most, all open trades together 10%. No new trades after a 4% loss in a day, and an account stops 10% below its high until you resume it.

**The market agent** reads the watchers, headlines, economic calendar and its notes, then approves, shrinks or blocks, with a reason. **The review agent** studies the results after the close, keeps the notes, and can suggest rule changes. Suggestions go to your phone and change nothing. Neither agent can add or enlarge a trade, or touch a limit.

They think with an [Ollama](https://ollama.com) model on another computer. If it is off, the agent account skips the trade.

**Turn it on**
1. `DESK_MODEL_URL=http://<your-pc>:11434` in `trader-state/.env`.
2. Put `docker-compose.desk.yml` in the stack folder, add it to `COMPOSE_FILE` in `.env`, and run `docker compose up -d`.

It has its own page at `http://<your-pi>:3005` (`DESK_PORT` in the stack's `.env`): both accounts, every decision with the agent's reason, and a Pause button. Like the dashboard it has no password, so keep it on your own network.

It runs in its own container and fetches its own prices. The bridge and dashboard run none of it. The one thing it borrows is the bridge's current Schwab sign-in, read-only, so the bridge has to be running and connected.

```
docker compose exec desk python /opt/trader/desk_run.py check     # are Schwab's prices getting through?
docker compose exec desk python /opt/trader/desk_run.py status    # results so far
docker compose exec desk python /opt/trader/desk_run.py pause     # no new trades
docker compose exec desk python /opt/trader/desk_run.py resume
```

`desk_selftest.py` checks all of it offline.
