from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import UUID

import pytest
from integration_helpers import add_share
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from quantdesk.apps.wiring import Container
from quantdesk.core.domain import Mode, Side
from quantdesk.instruments.models import Kind
from quantdesk.slippage.calibration import MIN_FILLS, Observation
from quantdesk.slippage.errors import IlliquidError, SlippageError
from quantdesk.slippage.models import Market, SquareRootImpact

MARKET = Market(D("99.90"), D("100.10"), D(10_000), D("0.02"))
DAY = datetime(2024, 12, 2, 15, tzinfo=UTC)
LATER = DAY + timedelta(days=30)


async def record(container: Container, share: UUID, k: str, mode: Mode, name: str = "fill") -> None:
    middle = D(100)
    price = middle * (1 + SquareRootImpact(D(k)).share(D(50), MARKET))
    for number in range(MIN_FILLS):
        filled_at = DAY + timedelta(minutes=number)
        seen = Observation(Side.BUY, D(50), price, MARKET)
        await container.slippage.record_fill(f"{name}-{number}", share, seen, mode, filled_at)


async def test_the_expected_price_uses_the_owners_limits(container: Container) -> None:
    share = await add_share(container)
    item = await container.instruments.get(share, LATER)
    found = await container.slippage.expect(item, Side.BUY, D(100), MARKET, Mode.PAPER, as_of=LATER)
    assert (found.price, found.k, found.fitted_on) == (D("100.30"), D(1), 0)
    with pytest.raises(IlliquidError):
        await container.slippage.expect(item, Side.BUY, D(101), MARKET, Mode.PAPER, as_of=LATER)
    closing = await container.slippage.expect(
        item, Side.SELL, D(1000), replace(MARKET), Mode.PAPER, as_of=LATER, closing=True
    )
    assert closing.price < D("99.70")


async def test_a_way_out_always_gets_a_price_while_someone_trades(container: Container) -> None:
    item = await container.instruments.get(await add_share(container), LATER)
    expect = container.slippage.expect
    silent = replace(MARKET, daily_volume=None, daily_volatility=None)
    found = await expect(item, Side.SELL, D(100), silent, Mode.PAPER, as_of=LATER, closing=True)
    assert (found.price, found.size_counted) == (D("99.90"), False)  # and it says what is left out
    worthless = Market(None, D("0.05"), None, None)
    back = await expect(item, Side.BUY, D(1), worthless, Mode.PAPER, as_of=LATER, closing=True)
    assert back.price == D("0.05")
    normal = await expect(item, Side.BUY, D(1), MARKET, Mode.PAPER, as_of=LATER)
    assert normal.size_counted


async def test_a_fill_without_its_market_is_refused(container: Container) -> None:
    share = await add_share(container)
    for change in ({"bid": None}, {"daily_volume": None}, {"ask": D(1)}):
        seen = Observation(Side.BUY, D(1), D(100), replace(MARKET, **change))
        with pytest.raises(SlippageError):
            await container.slippage.record_fill("one", share, seen, Mode.PAPER, DAY)


async def test_a_fitted_strength_is_used_only_after_enough_fills_and_never_from_the_future(
    container: Container,
) -> None:
    share = await add_share(container)
    await record(container, share, "2", Mode.PAPER)
    model = container.slippage.strength
    assert (await model(Kind.SHARE, Mode.PAPER, as_of=LATER)).k == pytest.approx(D(2), abs=D("1e-9"))
    early = await model(Kind.SHARE, Mode.PAPER, as_of=DAY + timedelta(minutes=50))
    assert (early.k, early.fills) == (D(1), 0)
    assert (await model(Kind.OPTION, Mode.PAPER, as_of=LATER)).k == 1  # other instruments are other markets
    assert (await model(Kind.SHARE, Mode.BACKTEST, as_of=LATER)).k == 1


async def test_paper_fills_never_make_costs_look_smaller(container: Container) -> None:
    """A paper fill moves no market."""
    share = await add_share(container)
    await record(container, share, "0.2", Mode.PAPER)
    found = await container.slippage.strength(Kind.SHARE, Mode.PAPER, as_of=LATER)
    assert (found.k, found.fills) == (D(1), MIN_FILLS)


async def test_the_same_fill_counts_once_and_never_changes(container: Container) -> None:
    share = await add_share(container)
    await record(container, share, "2", Mode.PAPER)
    await record(container, share, "2", Mode.PAPER)
    assert (await container.slippage.strength(Kind.SHARE, Mode.PAPER, as_of=LATER)).fills == MIN_FILLS
    for command in ("update slippage_fills set price = 1", "delete from slippage_fills"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with container.database.transaction() as session:
                await session.execute(text(command))
