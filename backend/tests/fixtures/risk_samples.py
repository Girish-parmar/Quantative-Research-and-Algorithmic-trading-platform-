"""An account of 100,000 with room for everything, the owner's real limits, and made-up instruments."""

import tomllib
from datetime import UTC, date, datetime
from decimal import Decimal as D
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from quantdesk.core.config import OrderLimits, RiskLimits
from quantdesk.core.domain import Leg, Mode, OrderIntent, Side
from quantdesk.instruments.models import Instrument, Kind, OptionName, Right
from quantdesk.risk.models import Facts, RiskSnapshot, WorkingOrder
from quantdesk.risk.service import RiskEngine

NOW = datetime(2026, 3, 2, 15, tzinfo=UTC)
START = datetime(2020, 1, 1, tzinfo=UTC)
ACCOUNT, STRATEGY = uuid4(), uuid4()
FILE = Path(__file__).resolve().parents[3] / "config" / "risk_limits.toml"
BUY, SELL = Side.BUY, Side.SELL


def limits(**changes: Any) -> tuple[OrderLimits, RiskLimits]:
    """The owner's file. Options and futures are opened here, to test the rules behind that gate."""
    values = tomllib.loads(FILE.read_text(), parse_float=D)
    values["eligibility"] = {"options_confirmed": True, "futures_confirmed": True}
    for name, change in changes.items():
        values[name] |= change
    return OrderLimits.model_validate(values.pop("order")), RiskLimits.model_validate(values)


def engine(**changes: Any) -> RiskEngine:
    return RiskEngine(*limits(**changes))


def share(symbol: str = "ACME") -> Instrument:
    return Instrument(uuid4(), Kind.SHARE, symbol, "NYSE", "USD", D(1), D("0.01"), START)


def future() -> Instrument:
    return Instrument(
        uuid4(), Kind.FUTURE, "/DEMOM6", "CME", "USD", D(5), D("0.25"), START, expiry=date(2026, 6, 19)
    )


def option(right: Right, strike: int, under: Instrument, expiry: date = date(2026, 4, 17)) -> Instrument:
    name = OptionName("ACME", expiry, right, D(strike))
    return Instrument(
        uuid4(), Kind.OPTION, name.compact, "OPRA", "USD", D(100), D("0.01"), START,
        underlying_id=under.id, expiry=expiry, strike=D(strike), right=right,
    )  # fmt: skip


def facts(item: Instrument, price: str, **changes: Any) -> Facts:
    """A bid and ask one cent on each side of the price."""
    middle = D(price)
    values: dict[str, Any] = {
        "bid": middle - D("0.01"), "ask": middle + D("0.01"), "known_at": NOW, "daily_volume": D(10**9),
        "delta": None, "gamma": None, "margin": None,
    }  # fmt: skip
    return Facts(item, **(values | changes))


def snapshot(*known: Facts, **changes: Any) -> RiskSnapshot:
    values: dict[str, Any] = {
        "account_id": ACCOUNT, "as_of": NOW, "equity": D(100_000), "cash": D(100_000),
        "day_start_equity": D(100_000), "peak_equity": D(100_000), "positions": {}, "working": (),
        "facts": {item.instrument.id: item for item in known}, "orders_last_minute": 0, "entries_today": 0,
        "fees_per_unit": D(0), "blocked": (), "planned_loss": None,
        "restrictions": {item.instrument.id: frozenset() for item in known},
    }  # fmt: skip
    return RiskSnapshot(**(values | changes))


def leg(item: Instrument, side: Side, quantity: int, *, opens: bool = True) -> Leg:
    return Leg(item.id, side, D(quantity), opens)


def order(*legs: Leg, limit: str | None = "50", **changes: Any) -> OrderIntent:
    values: dict[str, Any] = {
        "intent_id": uuid4(), "account_id": ACCOUNT, "strategy_version_id": STRATEGY, "mode": Mode.PAPER,
        "legs": legs, "limit_price": None if limit is None else D(limit), "purpose": "entry",
        "created_at": NOW, "trace_id": "t",
    }  # fmt: skip
    return OrderIntent(**(values | changes))


def working(
    *legs: Leg,
    limit: str | None = "50",
    sent: bool = True,
    strategy: UUID | None = None,
    intent: UUID | None = None,
) -> WorkingOrder:
    return WorkingOrder(
        intent or uuid4(), strategy or uuid4(), legs, None if limit is None else D(limit), sent
    )
