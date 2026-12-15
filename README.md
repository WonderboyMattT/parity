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
| Betfair Exchange | betfairlightweight | read-only adapter, fixture-tested |
| Smarkets | httpx (REST v3) | read-only adapter, tested on real captured data |
| Matchbook | httpx | stub |
| Betdaq | betdaq wrapper / httpx | stub |

Working with Claude Code on this repo: see [docs/USAGE.md](docs/USAGE.md).
