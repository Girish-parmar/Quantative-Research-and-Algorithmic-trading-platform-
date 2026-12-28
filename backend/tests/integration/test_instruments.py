from datetime import UTC, date, datetime, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest

from quantdesk.core.database import Database
from quantdesk.instruments.errors import InstrumentError, InstrumentNotFoundError
from quantdesk.instruments.models import Instrument, Kind, OptionName, Right, Source
from quantdesk.instruments.service import InstrumentService

START = datetime(2020, 1, 2, tzinfo=UTC)
NOW = datetime(2025, 1, 2, 15, tzinfo=UTC)
A, IB, OWN = Source.ALPACA, Source.IBKR, Source.OWN


def share(symbol: str, start: datetime = START) -> Instrument:
    return Instrument(uuid4(), Kind.SHARE, symbol, "NYSE", "USD", D(1), D("0.01"), start)


def option(underlying: Instrument, strike: str, root: str | None = None, **more: object) -> Instrument:
    expiry = date(2025, 6, 20)
    name = OptionName(root or underlying.symbol, expiry, Right.CALL, D(strike)).compact
    values = {"multiplier": D(100), "valid_from": START} | more
    return Instrument(
        id=uuid4(),
        kind=Kind.OPTION,
        symbol=name,
        exchange="OPRA",
        currency="USD",
        tick_size=D("0.01"),
        underlying_id=underlying.id,
        expiry=expiry,
        strike=D(strike),
        right=Right.CALL,
        **values,  # type: ignore[arg-type]
    )


@pytest.fixture
def service(database: Database) -> InstrumentService:
    return InstrumentService(database)


async def test_a_symbol_maps_to_each_broker_and_back_without_loss(service: InstrumentService) -> None:
    berkshire = share("BRK.B")
    aapl = share("AAPL")
    call = option(aapl, "190.5")
    future = Instrument(
        uuid4(), Kind.FUTURE, "/ESH25", "CME", "USD", D(50), D("0.25"), START, expiry=date(2025, 3, 21)
    )
    names = {
        berkshire: {A: "BRK.B", IB: "72063691"},
        aapl: {A: "AAPL", IB: "265598"},
        call: {A: call.symbol, IB: "700000001"},
        future: {IB: "495512563"},
    }
    for instrument, symbols in names.items():
        await service.add(instrument, symbols)
    for instrument, symbols in names.items():
        assert await service.get(instrument.id, NOW) == instrument
        for source, symbol in {**symbols, OWN: instrument.symbol}.items():
            assert await service.to_symbol(instrument.id, source, NOW) == symbol
            assert await service.from_symbol(source, symbol, NOW) == instrument


async def test_a_missing_name_is_an_error_never_a_guess(service: InstrumentService) -> None:
    spy = share("SPY")
    await service.add(spy, {A: "SPY"})
    with pytest.raises(InstrumentNotFoundError):
        await service.to_symbol(spy.id, IB, NOW)
    with pytest.raises(InstrumentNotFoundError):
        await service.from_symbol(A, "spy", NOW)
    with pytest.raises(InstrumentNotFoundError):
        await service.from_symbol(A, "SPY", START - timedelta(days=1))
    with pytest.raises(InstrumentNotFoundError):
        await service.get(uuid4(), NOW)


async def test_two_instruments_cannot_have_one_symbol_at_the_same_time(service: InstrumentService) -> None:
    await service.add(share("SPY"), {A: "SPY"})
    with pytest.raises(InstrumentError, match="already used"):
        await service.add(share("SPYX"), {A: "SPY"})
    with pytest.raises(InstrumentNotFoundError):
        await service.from_symbol(OWN, "SPYX", NOW)  # nothing was half saved


async def test_a_new_ticker_keeps_the_instrument_and_frees_the_old_one(service: InstrumentService) -> None:
    changed = datetime(2022, 6, 9, 13, 30, tzinfo=UTC)
    meta = share("FB")
    await service.add(meta, {A: "FB", IB: "107113386"})
    await service.rename(meta.id, "META", {A: "META"}, changed)
    assert (await service.from_symbol(A, "FB", changed - timedelta(seconds=1))).id == meta.id
    assert (await service.from_symbol(A, "META", changed)).id == meta.id
    assert (await service.get(meta.id, NOW)).symbol == "META"
    assert (await service.get(meta.id, START)).symbol == "FB"
    assert await service.to_symbol(meta.id, IB, NOW) == "107113386"
    other = share("FB", datetime(2024, 1, 2, tzinfo=UTC))
    await service.add(other, {A: "FB"})
    assert (await service.from_symbol(A, "FB", NOW)).id == other.id


async def test_an_adjusted_contract_replaces_the_old_one_and_leaves_the_chain(
    service: InstrumentService,
) -> None:
    split = datetime(2025, 1, 10, 14, 30, tzinfo=UTC)
    xyz = share("XYZ")
    old, untouched = option(xyz, "100"), option(xyz, "110")
    await service.add(xyz, {A: "XYZ"})
    for contract in (old, untouched):
        await service.add(contract, {A: contract.symbol})
    new = option(
        xyz, "66.67", root="XYZ1", multiplier=D(150), valid_from=split, adjusted=True, replaces_id=old.id
    )
    await service.adjust(old.id, new, {A: new.symbol})
    before, after = split - timedelta(seconds=1), split
    assert await service.from_symbol(A, old.symbol, before) == (await service.get(old.id, before))
    with pytest.raises(InstrumentNotFoundError):
        await service.from_symbol(A, old.symbol, after)
    assert (await service.from_symbol(A, new.symbol, after)).multiplier == D(150)
    assert [c.id for c in (await service.chain(xyz.id, before)).contracts] == [old.id, untouched.id]
    chain = await service.chain(xyz.id, after)
    assert [c.id for c in chain.contracts] == [untouched.id]
    assert chain.hidden_adjusted == 1


async def test_an_adjustment_must_fit_the_old_contract(service: InstrumentService) -> None:
    xyz, abc = share("XYZ"), share("ABC")
    old = option(xyz, "100")
    for item in (xyz, abc, old):
        await service.add(item, {})
    for wrong in (
        option(abc, "50", adjusted=True, replaces_id=old.id, valid_from=NOW),
        option(xyz, "50", adjusted=True, valid_from=NOW),
        option(xyz, "50", replaces_id=old.id, valid_from=NOW),
    ):
        with pytest.raises(InstrumentError):
            await service.adjust(old.id, wrong, {})
    assert (await service.get(old.id, NOW)).valid_to is None


async def test_an_expired_contract_can_still_be_looked_up(service: InstrumentService) -> None:
    aapl = share("AAPL")
    call = option(aapl, "190")
    await service.add(aapl, {})
    await service.add(call, {A: call.symbol})
    later = datetime(2026, 1, 2, tzinfo=UTC)
    found = await service.from_symbol(A, call.symbol, later)
    assert found == call
    assert found.is_expired(later)
    assert (await service.chain(aapl.id, later)).contracts == ()


async def test_many_at_once_are_the_same_as_one_by_one(service: InstrumentService) -> None:
    first, second = share("AAA"), share("BBB", datetime(2024, 1, 2, tzinfo=UTC))
    for item in (first, second):
        await service.add(item, {A: item.symbol})
    await service.rename(first.id, "AAX", {}, datetime(2023, 1, 3, tzinfo=UTC))
    ids = [first.id, second.id, uuid4()]
    assert await service.get_many(ids, NOW) == {i.id: await service.get(i.id, NOW) for i in (first, second)}
    early = datetime(2022, 1, 3, tzinfo=UTC)
    assert await service.get_many(ids, early) == {first.id: await service.get(first.id, early)}
    assert await service.get_many([], NOW) == {}
