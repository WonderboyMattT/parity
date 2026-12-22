"""Push a notification when an arb appears (read-only: alerts never place bets).

ALERT_WEBHOOK_URL in .env picks the service:
  - ntfy (e.g. https://ntfy.sh/<your-secret-topic>): plain-text POST, shows on the ntfy phone app
  - Discord webhook (discord.com/api/webhooks/...): JSON {"content": ...}
The same arb (same game, line, legs and odds) is sent at most once per REPEAT_AFTER.
"""

from datetime import datetime, timedelta
from decimal import Decimal

import httpx

from parity.core.labels import market_label, selection_label
from parity.core.scanner import Opportunity

REPEAT_AFTER = timedelta(minutes=30)

ArbKey = tuple[object, ...]


def pick(o: Opportunity, selection: str) -> str:
    return selection_label(selection, o.market_type, o.line, o.event.home, o.event.away)


def format_alert(o: Opportunity) -> str:
    legs = "\n".join(
        f"{leg.side} {pick(o, leg.selection)} @ {leg.odds} on {leg.venue}"
        f" (£{leg.size or 0:.0f} avail)"
        for leg in o.legs
    )
    worth = ""
    if o.depth is not None and o.depth.outlay > 0:
        worth = f"\nworth £{o.depth.profit:.2f} profit on £{o.depth.outlay:.0f} staked"
    # TODO: drop this once the live Betfair key is in use
    if any(leg.venue == "betfair" for leg in o.legs):
        worth += "\n(Betfair price is from the delayed key: check it before trusting this)"
    return (
        f"{o.profit_pct:+.2f}%  {o.event.home} v {o.event.away}"
        f" {market_label(o.market_type, o.line)}\n"
        f"kick-off {o.event.starts_at:%a %d %b %H:%M} UTC\n{legs}{worth}"
    )


def _key(o: Opportunity) -> ArbKey:
    legs = tuple((leg.venue, leg.selection, leg.side, leg.odds) for leg in o.legs)
    return (o.event.home, o.event.away, o.event.starts_at, o.market_type, o.line, o.kind, legs)


class Alerter:
    def __init__(self, url: str, min_profit_pct: Decimal) -> None:
        self.url = url.strip()
        self.min_profit_pct = min_profit_pct
        self._last_sent: dict[ArbKey, datetime] = {}

    def select(self, opportunities: list[Opportunity], now: datetime) -> list[Opportunity]:
        """Arbs worth a notification: above the threshold and not sent recently."""
        if not self.url:
            return []
        picked = []
        for o in opportunities:
            if o.profit_pct < self.min_profit_pct or o.stale:
                continue
            key = _key(o)
            last = self._last_sent.get(key)
            if last is not None and now - last < REPEAT_AFTER:
                continue
            self._last_sent[key] = now
            picked.append(o)
        return picked

    async def send(self, opportunities: list[Opportunity], http: httpx.AsyncClient) -> int:
        """Send one notification per arb; returns how many failed (never raises)."""
        failures = 0
        for o in opportunities:
            text = format_alert(o)
            try:
                if "discord.com/api/webhooks" in self.url:
                    response = await http.post(self.url, json={"content": text})
                else:
                    response = await http.post(
                        self.url,
                        content=text.encode(),
                        headers={"Title": f"Parity arb {o.profit_pct:+.2f}%", "Priority": "high"},
                    )
                response.raise_for_status()
            except httpx.HTTPError:
                failures += 1
        return failures
