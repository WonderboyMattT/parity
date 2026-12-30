from decimal import Decimal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Comma-separated venues to scan, e.g. "betfair,smarkets" (home) or "betfair" (AWS)
    venues: str = "betfair,smarkets"
    # Comma-separated sports: football, basketball, ice_hockey, american_football
    sports: str = "football,basketball,ice_hockey,american_football"

    database_url: str = "postgresql://parity:parity@localhost:5432/parity"

    betfair_username: str = ""
    betfair_password: str = ""
    betfair_app_key: str = ""
    betfair_certs_dir: str = "./certs"

    smarkets_api_key: str = ""

    smarkets_pause: float = 0.3  # seconds between Smarkets requests
    smarkets_batch: int = 50  # markets per Smarkets request

    # Normally unset: parity.commission switches 6% -> 2% on 1 Jan 2027 (UK time).
    # Setting BETFAIR_COMMISSION in .env overrides that schedule.
    betfair_commission: Decimal | None = None

    matchbook_username: str = ""
    matchbook_password: str = ""
    # 0.02 = 2%. Set MATCHBOOK_COMMISSION=0 in .env while Matchbook Zero applies to you.
    matchbook_commission: Decimal = Decimal("0.02")

    betdaq_username: str = ""
    betdaq_password: str = ""

    anthropic_api_key: str = ""  # or sign in with `ant auth login`
    match_model: str = "claude-opus-5-5"

    alert_webhook_url: str = ""
    min_profit_pct: float = 0.5

    # Scope: Betfair competitions listed in this file, and markets with at least this much
    # already traded on Betfair (GBP). Set MIN_MATCHED=0 to switch the liquidity floor off.
    competitions_file: str = "config/competitions.txt"
    min_matched: Decimal = Decimal("5000")
    # Money available for arbs, for report.py's what-if (0 = unlimited)
    bankroll: Decimal = Decimal("0")

    # Bet placement (src/parity/trading). off / paper / live. Live runs only on Matt's machine.
    trading_mode: str = "off"
    trading_strategy: str = "together"  # together / sequential
    trading_venues: str = "smarkets,matchbook"
    max_arb_gbp: Decimal = Decimal("5")  # outlay per arb
    max_day_gbp: Decimal = Decimal("20")  # outlay per UTC day
    min_stake_gbp: Decimal = Decimal("1")  # smallest leg worth sending
    trade_min_profit_pct: Decimal = Decimal("0.5")
    # Smarkets login for orders (prices need none). Enable API trading on the account first.
    smarkets_username: str = ""
    smarkets_password: str = ""

    def trading_venue_set(self) -> frozenset[str]:
        return frozenset(x.strip() for x in self.trading_venues.split(",") if x.strip())

    def sport_list(self) -> tuple[str, ...]:
        """SPORTS from .env as a tuple, e.g. ("football", "basketball")."""
        return tuple(x.strip() for x in self.sports.split(",") if x.strip())
