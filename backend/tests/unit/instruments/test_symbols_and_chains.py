from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal as D
from typing import Any
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quantdesk.instruments.chains import OptionChain
from quantdesk.instruments.errors import InstrumentError
from quantdesk.instruments.models import Instrument, Kind, OptionName, Right

START = datetime(2024, 1, 2, tzinfo=UTC)
NOW = datetime(2025, 1, 2, 15, 0, tzinfo=UTC)
SHARE = Instrument(uuid4(), Kind.SHARE, "AAPL", "NASDAQ", "USD", D(1), D("0.01"), START)


def option(
    expiry: date = date(2025, 1, 17), strike: str = "190", right: Right = Right.CALL, **more: Any
) -> Instrument:
    root = more.pop("root", "AAPL")
    return Instrument(
        id=uuid4(),
        kind=Kind.OPTION,
        symbol=OptionName(root, expiry, right, D(strike)).compact,
        exchange="OPRA",
        currency="USD",
        multiplier=more.pop("multiplier", D(100)),
        tick_size=D("0.01"),
        valid_from=START,
        underlying_id=SHARE.id,
        expiry=expiry,
        strike=D(strike),
        right=right,
        **more,
    )


def test_a_known_option_symbol() -> None:
    name = OptionName("AAPL", date(2025, 1, 17), Right.CALL, D("190"))
    assert name.compact == "AAPL250117C00190000"
    assert name.padded == "AAPL  250117C00190000"
    assert OptionName.parse("AAPL  250117C00190000") == OptionName.parse("AAPL250117C00190000") == name


def test_an_adjusted_root_ending_in_a_digit_is_not_confused_with_the_date() -> None:
    assert OptionName.parse("AAPL1250117P00066670") == OptionName(
        "AAPL1", date(2025, 1, 17), Right.PUT, D("66.67")
    )


@given(
    root=st.from_regex(r"[A-Z]{1,5}[0-9]?", fullmatch=True),
    expiry=st.dates(date(2000, 1, 1), date(2099, 12, 31)),
    right=st.sampled_from(Right),
    strike=st.decimals(min_value=D("0.001"), max_value=D("99999.999"), places=3),
)
def test_every_option_name_survives_both_formats(root: str, expiry: date, right: Right, strike: D) -> None:
    name = OptionName(root, expiry, right, strike)
    assert OptionName.parse(name.compact) == name
    assert OptionName.parse(name.padded) == name
    assert len(name.padded) == 21


@pytest.mark.parametrize(
    "text",
    [
        "",
        "AAPL",
        "aapl250117C00190000",
        "AAPL251317C00190000",
        "AAPL250117X00190000",
        "AAPL250117C00000000",
        "TOOLONG250117C00190000",
        "250117C00190000",
        "AAPL250117C0019000\u0660",
    ],
)
def test_a_bad_option_symbol_is_refused(text: str) -> None:
    with pytest.raises(InstrumentError):
        OptionName.parse(text)


@pytest.mark.parametrize("strike", ["190.0001", "100000", "0", "-5"])
def test_a_strike_that_would_lose_digits_is_refused(strike: str) -> None:
    with pytest.raises(InstrumentError):
        OptionName("AAPL", date(2025, 1, 17), Right.CALL, D(strike))


@pytest.mark.parametrize(
    "change",
    [
        {"expiry": None},
        {"strike": None},
        {"right": None},
        {"underlying_id": None},
        {"strike": D(191)},
        {"expiry": date(2025, 1, 24)},
        {"multiplier": D(0)},
        {"tick_size": D("-0.01")},
        {"valid_to": START},
    ],
)
def test_an_incomplete_or_contradicting_option_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(InstrumentError):
        replace(option(), **change)


def test_shares_have_no_expiry_and_futures_names_never_clash_with_shares() -> None:
    with pytest.raises(InstrumentError):
        replace(SHARE, expiry=date(2025, 1, 17))
    future = replace(SHARE, kind=Kind.FUTURE, symbol="/ESH25", multiplier=D(50), expiry=date(2025, 3, 21))
    assert future.symbol == "/ESH25"
    with pytest.raises(InstrumentError):
        replace(future, symbol="ES")  # also the ticker of a share
    with pytest.raises(InstrumentError):
        replace(SHARE, symbol="/AAPL")


def test_a_contract_expires_after_its_last_day_in_new_york() -> None:
    contract = option(date(2025, 1, 17))
    assert not contract.is_expired(datetime(2025, 1, 18, 4, 59, tzinfo=UTC))  # still 17 January there
    assert contract.is_expired(datetime(2025, 1, 18, 5, 0, tzinfo=UTC))
    assert not SHARE.is_expired(NOW)


def test_a_chain_hides_expired_ended_and_adjusted_contracts() -> None:
    good = option()
    expired = option(date(2024, 12, 20))
    ended = option(strike="200", valid_to=NOW)
    future = option(strike="210")
    future = replace(future, valid_from=datetime(2025, 2, 1, tzinfo=UTC))
    adjusted = option(strike="66.67", root="AAPL1", multiplier=D(150), adjusted=True)
    contracts = [good, expired, ended, future, adjusted]
    chain = OptionChain.build(SHARE.id, NOW, contracts)
    assert chain.contracts == (good,)
    assert chain.hidden_adjusted == 1
    assert OptionChain.build(SHARE.id, NOW, contracts, include_adjusted=True).contracts == (adjusted, good)
    past = OptionChain.build(SHARE.id, datetime(2024, 12, 20, 15, tzinfo=UTC), contracts)
    assert expired in past.contracts


def test_chain_questions() -> None:
    near, far = date(2025, 1, 17), date(2025, 3, 21)
    contracts = [
        option(e, s, r) for e in (far, near) for s in ("200", "180", "190") for r in (Right.PUT, Right.CALL)
    ]
    chain = OptionChain.build(SHARE.id, NOW, contracts)
    assert chain.expiries() == (near, far)
    assert chain.expiries(min_days=30, max_days=90) == (far,)
    assert chain.strikes(near) == (D(180), D(190), D(200))
    assert chain.nearest_strike(near, D("186")) == D(190)
    assert chain.nearest_strike(near, D("185")) == D(180)  # a tie takes the lower strike
    assert chain.nearest_strike(date(2025, 1, 24), D(1)) is None
    found = chain.contract(near, D(190), Right.PUT)
    assert found is not None
    assert (found.strike, found.right) == (D(190), Right.PUT)
    assert chain.contract(near, D(191), Right.PUT) is None
