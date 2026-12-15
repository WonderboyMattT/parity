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
| Betfair Exchange | betfairlightweight | stub |
| Smarkets | httpx (REST v3) | stub |
| Matchbook | httpx | stub |
| Betdaq | betdaq wrapper / httpx | stub |
