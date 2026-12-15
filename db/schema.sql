CREATE EXTENSION IF NOT EXISTS timescaledb;

-- Canonical sporting event, matched across venues.
CREATE TABLE IF NOT EXISTS events (
    id            BIGSERIAL PRIMARY KEY,
    sport         TEXT NOT NULL,
    competition   TEXT,
    home          TEXT NOT NULL,
    away          TEXT NOT NULL,
    starts_at     TIMESTAMPTZ NOT NULL,
    UNIQUE (sport, home, away, starts_at)
);

-- A venue's own market, linked to a canonical event.
CREATE TABLE IF NOT EXISTS venue_markets (
    id                BIGSERIAL PRIMARY KEY,
    venue             TEXT NOT NULL,
    venue_market_id   TEXT NOT NULL,
    event_id          BIGINT REFERENCES events(id),
    market_type       TEXT NOT NULL,
    UNIQUE (venue, venue_market_id)
);

-- Price history (hypertable).
CREATE TABLE IF NOT EXISTS quotes (
    ts               TIMESTAMPTZ NOT NULL,
    venue_market_id  BIGINT NOT NULL REFERENCES venue_markets(id),
    selection        TEXT NOT NULL,
    back_price       NUMERIC,
    back_size        NUMERIC,
    lay_price        NUMERIC,
    lay_size         NUMERIC
);
SELECT create_hypertable('quotes', 'ts', if_not_exists => TRUE);

-- Opportunities found by the detector.
CREATE TABLE IF NOT EXISTS arbs (
    id           BIGSERIAL PRIMARY KEY,
    found_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    event_id     BIGINT REFERENCES events(id),
    kind         TEXT NOT NULL,          -- 'back_back' or 'back_lay'
    profit_pct   NUMERIC NOT NULL,
    legs         JSONB NOT NULL
);
