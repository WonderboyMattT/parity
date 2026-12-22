# Parity

Sports betting arbitrage detection across UK betting exchanges.

## Quick start (WSL / Linux / macOS)
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
uv sync
cp .env.example .env   # fill in venue credentials
docker compose up -d db
uv run pytest
```

## Venues
| Venue | Client | Status |
|---|---|---|
| Betfair Exchange | betfairlightweight | read-only adapter (over/under), fixture-tested |
| Smarkets | httpx (REST v3) | read-only adapter (over/under), tested on real captured data |
| Matchbook | httpx (REST) | read-only adapter (over/under), tested on real captured data |
| Betdaq | betdaq wrapper / httpx | stub |

Working with Claude Code on this repo: see [docs/USAGE.md](docs/USAGE.md).

## Scan for arbs (over/under goals, Betfair + Smarkets)
```bash
uv run python scripts/scan.py      # one scan, detailed output
uv run python scripts/watch.py     # every 2 min, logs to data/parity.db (Ctrl+C to stop)
uv run python scripts/live.py      # price board: each venue prices nonstop, checks every 2 s
uv run python scripts/report.py    # summary of what watch.py has logged
uv run python scripts/competitions.py # list Betfair competitions and which ones we scan
uv run python scripts/test_alert.py # send a sample phone alert (needs ALERT_WEBHOOK_URL)
```
