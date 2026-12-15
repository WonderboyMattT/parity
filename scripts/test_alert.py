"""Send one sample alert to ALERT_WEBHOOK_URL so you can check your phone receives it.

Run: uv run python scripts/test_alert.py
"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import httpx

from parity.alerts import Alerter
from parity.config import Settings
from parity.core.models import Event
from parity.core.scanner import Leg, Opportunity

SAMPLE = Opportunity(
    event=Event(sport="football", home="TEST Home", away="TEST Away", starts_at=datetime.now(UTC)),
    line=Decimal("2.5"),
    kind="back_lay",
    legs=(
        Leg("matchbook", "test", "over", "back", Decimal("2.10"), Decimal("50")),
        Leg("smarkets", "test", "over", "lay", Decimal("2.00"), Decimal("50")),
    ),
    profit_pct=Decimal("1.23"),
)


async def main() -> None:
    url = Settings().alert_webhook_url
    if not url:
        raise SystemExit("ALERT_WEBHOOK_URL is empty in .env")
    async with httpx.AsyncClient(timeout=10) as http:
        failed = await Alerter(url, Decimal("0")).send([SAMPLE], http)
    print("sent: check your phone" if not failed else "failed: check the URL in .env")


if __name__ == "__main__":
    asyncio.run(main())
