# Parity

Detects sports betting arbitrage across UK exchanges (Betfair, Smarkets, Matchbook, Betdaq).
Detection, plus order placement in `src/parity/trading/` (paper first; live only from Matt's machine, y/N per arb). Don't place real bets from a session, and don't widen live trading without Matt's sign-off.

## Commands
- `uv sync` install deps
- `uv run pytest` tests
- `uv run ruff check . && uv run ruff format .` lint/format
- `uv run mypy` type check
- `docker compose up -d db` local Postgres + TimescaleDB (schema in `db/schema.sql`)

## Layout
- `src/parity/core/models.py` venue-neutral Event / VenueMarket / Quote
- `src/parity/core/arb.py` arb maths (back-back, back-lay), commission-aware
- `src/parity/core/matching.py` cross-venue event matching (+ team ALIASES)
- `src/parity/core/scanner.py` pairs same game + line across venues, ranks arbs
- `src/parity/core/ai_match.py` + `names.py` Claude fallback for unmatched names; learned pairs in `data/names.json` (hand-editable)
- `config/competitions.txt`: which Betfair competitions to scan (see scripts/competitions.py)
- `src/parity/runner.py` one scan cycle (cached market lists, fresh prices); `store.py` SQLite log
- `src/parity/venues/` one read-only adapter per venue, all implement `VenueAdapter`
- `src/parity/trading/` bet placement: plan, rails, paper/live venues, executor, log; `scripts/trade.py`. See [docs/trading.md](docs/trading.md)

## Rules
- Binary markets only for now: over/under goals lines. No 1X2 / match odds.
- Odds are decimal, money is `Decimal`, never float.
- Always apply venue commission before declaring an arb.
- Secrets live in `.env` (see `.env.example`); never commit them or log them.
- Every arb calculation change needs a test.

## Working agreement (keep sessions cheap)
- Repo is small (~23 files). Read the specific file you need; don't scan the tree.
- Plan before editing anything that touches `core/arb.py` or `core/matching.py`; show the plan, then implement.
- Test first for arb maths (superpowers TDD). Run only the relevant test file while iterating, full `uv run pytest` before finishing.
- Venue adapters are stubs: implement one venue per session, behind `VenueAdapter`, read-only.
- Verify before claiming done: `uv run ruff check . && uv run mypy && uv run pytest`, and show the output.
- Don't paste API responses or logs wholesale; save fixtures to `tests/fixtures/` and reference them.
- Keep this file short. Put long reference material in `docs/` and link it, not inline.
