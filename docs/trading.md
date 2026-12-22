# Bet placement (src/parity/trading)

Separate from scanning: the venue adapters stay read-only, and order code lives here.
Stages: **paper**, then **small live stakes with a yes per arb**. Live runs only on Matt's machine.

## Run it
1. `.env`: `TRADING_MODE=paper` (default `off` refuses to start). Any `TRADING_VENUES` missing
   from `VENUES` are added to the scan automatically.
2. `uv run python scripts/trade.py` (or `trade.py 20 sequential`).
3. Results: tables `executions`, `orders`, `skips` in `data/parity.db`.

Before going live: enable API trading on Smarkets, fill `SMARKETS_USERNAME/PASSWORD`, set
`TRADING_MODE=live`, then run `scripts/order_speed.py` once. It sends orders at odds 1000
that cannot match, which checks both venues' request formats and times their round trips.

## What happens to each arb
1. Re-price the same legs (`Scanner.recheck`). Gone: skip.
2. Size within `min(MAX_ARB_GBP, MAX_DAY_GBP - used today)`, the top-of-book size and the depth
   walk; round stakes down to pennies; recompute worst-case profit after commission.
3. Rails: mode, venue allowlist, caps, minimum profit %, not kicked off. All problems are logged.
4. Live: show the plan, ask y/N, then re-price and re-check again (prices move while you read).
5. Execute with the chosen strategy and log every order with its latency.

## Strategies (`TRADING_STRATEGY`)
- `together`: all legs at once, each fill-or-kill. No venue waits on another.
- `sequential`: the leg with the least size per £ of stake goes first; the second leg is sent
  only if the first filled, scaled to what matched.

Outcome per execution: `hedged` (legs matched in proportion), `exposed` (one leg short: the
log's `worst_case` shows the loss if it goes wrong), `missed` (nothing matched), `unknown`
(no answer from a venue, or a Matchbook cancel failed: **check the venue**).
Exposed positions are not chased or hedged automatically yet.

## Venue notes
- Smarkets: native `immediate_or_cancel`. Price in basis points with one tick of slack
  (the read adapter rounds odds to 2dp). Plans, the y/N prompt and the min-profit rail use
  that worst tick (`live.worst_odds`), so the profit shown is the floor. Quantity is payout
  in 1/10000 GBP.
- Matchbook: no native fill-or-kill used; the offer is submitted and its remainder cancelled
  at once, then the final state is read from the cancel response.
- Both request formats come from public clients, not a live test yet: `order_speed.py` is that test.

## Next
- Hedge on a miss: retry the missing leg at the new price if the loss is under a cap, else
  close the filled leg.
- Report: latency per venue and strategy (`TradeLog.latency`), hit rate, paper vs live.
