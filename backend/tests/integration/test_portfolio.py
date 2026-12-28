"""The ledger in the real database: every change once, always balanced, never edited."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from typing import Any
from uuid import UUID, uuid4

import pytest
from integration_helpers import add_share, browser, sign_in
from option_samples import add_options, at, option
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import create_async_engine

from quantdesk.access.models import Role
from quantdesk.apps.api import create_app
from quantdesk.apps.wiring import Container
from quantdesk.core.clock import SimulatedClock
from quantdesk.core.config import Settings
from quantdesk.core.database import database_url
from quantdesk.core.domain import Fill, Mode, Quote, Side
from quantdesk.instruments.models import Right, Source
from quantdesk.livedata.models import Beat, PriceEvent
from quantdesk.portfolio.errors import LedgerMismatchError, PortfolioError
from quantdesk.portfolio.models import Book, Details, Holder, Kind, Lot

DAY = date(2026, 3, 2)
NOW = at(DAY, 11)
EXPIRY = date(2026, 3, 20)
OWNER = uuid4()


@pytest.fixture
def clock() -> SimulatedClock:
    return SimulatedClock(NOW)


@pytest.fixture
async def account(container: Container) -> UUID:
    found = await container.portfolio.open_account("Paper", Mode.PAPER, by=OWNER)
    await container.portfolio.deposit(found.id, D(10_000), details("start"))
    return found.id


def details(reference: str = "", strategy: UUID | None = None, **changes: Any) -> Details:
    return Details(changes.pop("at", NOW), reference, "trace", strategy, **changes)


async def change_as_owner(settings: Settings, change: str) -> None:
    owner = create_async_engine(database_url(settings.database, admin=True))
    async with owner.begin() as connection:
        await connection.execute(text(change))
    await owner.dispose()


def fill(item: UUID, quantity: int, price: str, number: str, fees: str | None = "0") -> Fill:
    side = Side.BUY if quantity > 0 else Side.SELL
    known = None if fees is None else D(fees)
    return Fill(number, f"order-{number}", item, side, D(abs(quantity)), D(price), known, NOW)


async def test_the_same_fill_is_counted_once(container: Container, account: UUID) -> None:
    share, book = await add_share(container), container.portfolio
    one = fill(share, 100, "20", "f1", "1.00")
    found = await asyncio.gather(*(book.record_fill(account, one, details()) for _ in range(6)))
    assert {item.id for item in found} == {found[0].id}
    assert await book.lots(account) == {Holder(share): Lot(D(100), D(2000))}
    assert (await book.value(account)).cash == 7999
    with pytest.raises(LedgerMismatchError, match="came again with other numbers"):
        await book.record_fill(account, replace(one, price=D(21)), details())
    assert len(await book.history(account)) == 2


async def test_a_ledger_that_does_not_agree_gives_a_critical_alert(
    container: Container, account: UUID, settings: Settings
) -> None:
    share, book = await add_share(container), container.portfolio
    owner = (await container.access.invite("Olive", Role.OWNER)).user_id
    await sign_in(container, owner)
    collector = container.operations.collector
    logging.getLogger().addHandler(collector)
    try:
        one = fill(share, 100, "20", "f1")
        await book.record_fill(account, one, details())
        with pytest.raises(LedgerMismatchError):
            await book.record_fill(account, replace(one, quantity=D(101)), details())
        await container.operations.save_errors()
        (alert,) = await container.notifications.inbox(owner)
        assert (alert.severity, alert.code) == ("critical", "LEDGER_MISMATCH")
        await change_as_owner(settings, "UPDATE positions SET quantity = 11")
        assert len(await book.check(account)) == 1
        await container.operations.save_errors()
        assert len(await container.notifications.inbox(owner)) == 2
    finally:
        logging.getLogger().removeHandler(collector)


async def test_many_fills_at_once_lose_nothing(container: Container, account: UUID) -> None:
    share, book = await add_share(container), container.portfolio
    fills = [fill(share, 1 if n % 3 else -1, "10", f"f{n}") for n in range(30)]
    await asyncio.gather(*(book.record_fill(account, item, details()) for item in fills))
    assert await book.lots(account) == {Holder(share): Lot(D(10), D(100))}
    history = await book.history(account)
    assert [item.number for item in history] == list(range(1, 32))
    assert await book.check(account) == []


async def test_fees_that_come_later(container: Container, account: UUID) -> None:
    share, book = await add_share(container), container.portfolio
    first = fill(share, 100, "10", "f1", None)
    await book.record_fill(account, first, details())
    await book.record_fill(account, fill(share, 1, "10", "f2", None), details())
    assert (await book.value(account)).fills_without_fees == 2
    known = replace(first, fees=D("0.35"))
    for _ in range(2):
        await book.record_fill(account, known, details())  # the broker sends the whole fill again
    value = await book.value(account)
    assert (value.fills_without_fees, value.fees) == (1, D("0.35"))
    with pytest.raises(PortfolioError, match="not known"):
        await book.record_fees(account, first, details())


async def test_one_emergency_sale_for_several_strategies(container: Container, account: UUID) -> None:
    share, book, one, two = await add_share(container), container.portfolio, UUID(int=1), UUID(int=2)
    await book.record_fill(account, fill(share, 10, "10", "a"), details(strategy=one))
    await book.record_fill(account, fill(share, 5, "10", "b"), details(strategy=two))
    sale = fill(share, -12, "9", "x", None)
    await asyncio.gather(*(book.record_shared_fill(account, sale, details()) for _ in range(4)))
    assert await book.lots(account) == {Holder(share, two): Lot(D(3), D(30))}
    assert (await book.value(account)).fills_without_fees == 1
    for _ in range(2):
        await book.record_shared_fill(account, replace(sale, fees=D("0.35")), details())
    value = await book.value(account)
    assert (value.fills_without_fees, value.fees) == (0, D("0.35"))
    parts = [item.change.details for item in await book.history(account)][-3:]
    assert [(part.reference, part.strategy_version_id) for part in parts] == [
        ("fill/x", one), ("fill/x/2", two), ("fee/fill/x", one),
    ]  # fmt: skip
    with pytest.raises(LedgerMismatchError):
        await book.record_shared_fill(account, replace(sale, price=D(8)), details())
    assert await book.check(account) == []


async def test_each_strategy_holds_its_own_part(container: Container, account: UUID) -> None:
    share, book, one, two = await add_share(container), container.portfolio, uuid4(), uuid4()
    await book.record_fill(account, fill(share, 10, "10", "a"), details(strategy=one))
    await book.record_fill(account, fill(share, -10, "12", "b"), details(strategy=two))
    assert await book.lots(account) == {
        Holder(share, one): Lot(D(10), D(100)),
        Holder(share, two): Lot(D(-10), D(-120)),
    }
    (_, first, _) = await book.history(account)
    assert first.change.details == details(
        "fill/a", one, order_id="order-a"
    )  # it can be traced back to the order


async def test_splits_and_assignment_through_the_database(
    container: Container, account: UUID, clock: SimulatedClock
) -> None:
    """Every number is worked out by hand."""
    share, book = await add_share(container), container.portfolio
    options = await add_options(container, share, [EXPIRY], [50])
    put = next(item for item in options if item.right is Right.PUT)
    call = next(item for item in options if item.right is Right.CALL)
    await book.record_fill(account, fill(put.id, -1, "2.00", "p"), details())
    await book.record_fill(account, fill(call.id, 1, "3.00", "c"), details())
    await book.settle_option(account, Kind.ASSIGNMENT, put.id, D(1), details("assigned"))
    assert await book.lots(account) == {
        Holder(share): Lot(D(100), D(5000)),
        Holder(call.id): Lot(D(1), D(300)),
    }
    await book.record_dividend(account, share, D("0.10"), details("dividend"))
    new = option(share, "ACME", EXPIRY, D(25), Right.CALL, adjusted=True, replaces_id=call.id, valid_from=NOW)
    await container.instruments.adjust(call.id, new, {Source.ALPACA: new.symbol})
    clock.advance(timedelta(minutes=1))
    after = details("split", at=clock.now())
    await book.record_split(account, share, share, D(2), after)
    await book.record_split(account, call.id, new.id, D(2), replace(after, reference="split-call"))
    assert await book.lots(account) == {
        Holder(share): Lot(D(200), D(5000)),
        Holder(new.id): Lot(D(2), D(300)),
    }
    clock.move_to(at(date(2026, 3, 21), 9))
    end = details("end", at=clock.now())
    await book.settle_option(account, Kind.EXPIRY, new.id, D(2), end)
    value = await book.value(account)
    assert value.cash == 10_000 + 200 - 300 - 5000 + 10
    assert (value.closed_profit, value.dividends) == (D(200 - 300), D(10))
    assert value.equity is None  # nobody has told a price for the share
    assert await book.check(account) == []
    for wrong in (Kind.FILL, Kind.SPLIT):
        with pytest.raises(PortfolioError):
            await book.settle_option(account, wrong, new.id, D(1), end)
    with pytest.raises(PortfolioError, match="not an option"):
        await book.settle_option(account, Kind.EXPIRY, share, D(1), replace(end, reference="x"))
    with pytest.raises(PortfolioError, match="does not replace"):
        await book.record_split(account, put.id, new.id, D(2), replace(end, reference="y"))


async def test_the_database_refuses_changes_and_a_ledger_that_does_not_balance(
    container: Container, account: UUID
) -> None:
    for change in (
        "DELETE FROM ledger_transactions",
        "UPDATE ledger_transactions SET quantity = 1",
        "DELETE FROM ledger_entries",
        "UPDATE ledger_entries SET amount = 1",
        "UPDATE portfolio_accounts SET mode = 'live'",
        "DELETE FROM account_values",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with container.database.transaction() as session:
                await session.execute(text(change))
    (saved,) = await container.portfolio.history(account)
    add = "INSERT INTO ledger_entries VALUES (:id, 9, 'cash', 1, 'USD', NULL, NULL, 0)"
    with pytest.raises(IntegrityError, match="not equal"):
        async with container.database.transaction() as session:
            await session.execute(text(add), {"id": saved.id})
    assert (await container.portfolio.value(account)).cash == 10_000


async def test_a_wrong_copy_of_the_positions_is_found_and_repaired(
    container: Container, account: UUID, settings: Settings
) -> None:
    share, book = await add_share(container), container.portfolio
    await book.record_fill(account, fill(share, 10, "10", "a"), details())
    await change_as_owner(settings, "UPDATE positions SET quantity = 11")
    (wrong,) = await book.check(account)
    assert (wrong.saved.quantity, wrong.ledger.quantity) == (D(11), D(10))
    assert len(await book.check(account, repair=True)) == 1
    assert await book.check(account) == []
    assert await book.lots(account) == {Holder(share): Lot(D(10), D(100))}


async def test_what_cannot_be_recorded(container: Container, account: UUID) -> None:
    share, book = await add_share(container), container.portfolio
    with pytest.raises(PortfolioError, match="live account"):
        await book.open_account("Real", Mode.LIVE, by=OWNER)
    with pytest.raises(PortfolioError, match="already an account"):
        await book.open_account("Paper", Mode.PAPER, by=OWNER)
    with pytest.raises(PortfolioError, match="no such account"):
        await book.deposit(uuid4(), D(1), details("x"))
    later = details("later", at=NOW + timedelta(seconds=1))
    with pytest.raises(PortfolioError, match="future"):
        await book.deposit(account, D(1), later)
    with pytest.raises(PortfolioError, match="future"):
        await book.deposit(account, D(1), details("no zone", at=datetime(2026, 1, 1)))  # noqa: DTZ001
    with pytest.raises(PortfolioError, match="not held"):
        await book.record_dividend(account, share, D(1), details("d"))
    assert len(await book.history(account)) == 1


async def test_corrections_and_interest_and_money_for_a_fraction(container: Container, account: UUID) -> None:
    share, book = await add_share(container), container.portfolio
    await book.record_fill(account, fill(share, 10, "10", "a"), details())
    await book.record_split(account, share, share, D("0.25"), details("s"))
    await book.record_cash_for_fraction(account, share, D("0.5"), D(21), details("c"))
    await book.record_interest(account, D("1.5"), details("i"))
    person = details("fix", recorded_by=OWNER, reason="the broker shows one share more")
    await book.correct(account, person, instrument_id=share, quantity=D(1))
    assert await book.lots(account) == {Holder(share): Lot(D(3), D(120))}
    value = await book.value(account)
    assert (value.cash, value.closed_profit, value.corrections) == (D("9922.5"), D(1), D(40))


class Given:
    name = "given"

    def __init__(self, *events: PriceEvent) -> None:
        self._events = events

    async def stream(self, _: object) -> AsyncGenerator[PriceEvent]:
        for event in self._events:
            yield event


async def test_the_newest_price_gives_the_value(container: Container, account: UUID) -> None:
    share, book = await add_share(container), container.portfolio
    await book.record_fill(account, fill(share, 100, "20", "a"), details())
    with pytest.raises(PortfolioError, match="price is missing"):
        await book.save_value(account)
    await container.livedata.watch(share)
    quote = Quote(share, D("21.00"), D("21.10"), D(5), D(5), NOW, NOW)
    await container.livedata.run_once(Given(Beat(), quote))
    value = await book.value(account)
    assert (value.equity, value.open_profit) == (D(8000) + D("2105"), D("105"))
    assert value.held[0].priced_at == NOW
    for _ in range(2):
        saved = await book.save_value(account)
    assert await book.values(account) == [saved]
    assert (saved.equity, saved.deposits) == (D("10105"), D(10_000))


async def test_the_routes(container: Container) -> None:
    share = await add_share(container)
    owner = (await container.access.invite("Olive", Role.OWNER)).user_id
    async with browser(create_app(container)) as client:
        client.cookies.set("__Host-session", await sign_in(container, owner))
        base = "/api/v1/portfolio"
        made = (await client.post(base, json={"name": "Test"})).json()
        assert (made["mode"], (await client.get(base)).json()) == ("paper", [made])
        assert (await client.post(base, json={"name": "B", "mode": "live"})).status_code == 422
        url = f"{base}/{made['id']}"
        money = {"amount": "500.25", "reference": "first"}
        for _ in range(2):
            assert (await client.post(f"{url}/deposits", json=money)).status_code == 200
        conflict = await client.post(f"{url}/deposits", json={**money, "amount": "1"})
        assert (conflict.status_code, conflict.json()["code"]) == (422, "INPUT_INVALID")
        fix = {"reference": "1", "reason": "seen at the broker", "instrument_id": str(share), "quantity": "2"}
        assert (await client.post(f"{url}/corrections", json=fix)).status_code == 200
        assert (await client.post(f"{url}/corrections", json={**fix, "reason": " "})).status_code == 422
        value = (await client.get(url)).json()
        assert D(value["cash"]) == D("500.25")
        assert (value["equity"], value["held"][0]["quantity"]) == (None, "2")
        lines = (await client.get(f"{url}/ledger")).json()
        assert [line["kind"] for line in lines] == ["deposit", "correction"]
        assert len((await client.get(f"{url}/ledger?newest=1")).json()) == 1
        assert (await client.get(f"{base}/{uuid4()}")).status_code == 404


async def test_the_proof_adds_up_every_line_again(
    container: Container, account: UUID, settings: Settings
) -> None:
    share, book = await add_share(container), container.portfolio
    await book.record_fill(account, fill(share, 100, "20", "a", "1.50"), details())
    await book.record_fill(account, fill(share, -40, "21", "b", "0.50"), details())
    value, proof = await book.value(account), await book.proof(account)
    assert proof.lines == 3
    assert proof.books[Book.CASH] == value.cash == D(10_000) - 2000 + 840 - 2
    assert (proof.books[Book.FEES], -proof.books[Book.TRADING_PROFIT]) == (value.fees, value.closed_profit)
    assert proof.books[Book.HOLDINGS] == sum(item.cost for item in value.held) == 1200
    assert sum(proof.books.values()) == 0
    assert not proof.differences
    await change_as_owner(settings, "UPDATE positions SET quantity = 61")
    async with browser(create_app(container)) as client:
        user = (await container.access.invite("Vera", Role.VIEWER)).user_id
        client.cookies.set("__Host-session", await sign_in(container, user))
        found = (await client.get(f"/api/v1/portfolio/{account}/proof")).json()
    assert (found["lines"], D(found["books"]["cash"])) == (3, D(8838))
    (wrong,) = found["differences"]
    assert (wrong["instrument_id"], D(wrong["saved"]), D(wrong["ledger"])) == (str(share), D(61), D(60))


async def test_the_value_of_many_holdings_needs_one_question_for_their_names(
    container: Container, account: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a question for each holding, 500 of them took a second. The screen asks again as prices move."""
    names = ("AAA", "BBB", "CCC")
    for place, name in enumerate(names):
        await container.portfolio.record_fill(
            account, fill(await add_share(container, name), 1, "20", f"many{place}"), details()
        )

    async def one_by_one(*_: object) -> None:
        raise AssertionError("asked for one instrument by itself")

    monkeypatch.setattr(container.instruments, "get", one_by_one)
    assert sorted(item.symbol for item in (await container.portfolio.value(account)).held) == sorted(names)
