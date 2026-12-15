from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://parity:parity@localhost:5432/parity"

    betfair_username: str = ""
    betfair_password: str = ""
    betfair_app_key: str = ""
    betfair_certs_dir: str = "./certs"

    smarkets_api_key: str = ""

    matchbook_username: str = ""
    matchbook_password: str = ""

    betdaq_username: str = ""
    betdaq_password: str = ""

    alert_webhook_url: str = ""
    min_profit_pct: float = 0.5
