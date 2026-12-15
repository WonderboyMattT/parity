# Parity

Detects sports betting arbitrage across UK exchanges (Betfair, Smarkets, Matchbook, Betdaq).
**Detection only: no order placement.** Do not add code that places bets without Matt's explicit sign-off.

## Commands
- `uv sync` install deps
- `uv run pytest` tests
- `uv run ruff check . && uv run ruff format .` lint/format
- `uv run mypy` type check
- `docker compose up -d db` local Postgres + TimescaleDB (schema in `db/schema.sql`)

## Layout
- `src/parity/core/models.py` venue-neutral Event / VenueMarket / Quote
- `src/parity/core/arb.py` arb maths (back-back, back-lay), commission-aware
- `src/parity/core/matching.py` cross-venue event matching
- `src/parity/venues/` one read-only adapter per venue, all implement `VenueAdapter`

## Rules
- Odds are decimal, money is `Decimal`, never float.
- Always apply venue commission before declaring an arb.
- Secrets live in `.env` (see `.env.example`); never commit them or log them.
- Every arb calculation change needs a test.
