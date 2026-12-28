from datetime import UTC, datetime
from decimal import Decimal as D
from uuid import UUID

import pytest

from quantdesk.market_events.errors import FeedError
from quantdesk.market_events.models import EventKind
from quantdesk.market_events.providers.us import UsCalendar, parse_halts, short_sale_restriction

STOCK = UUID(int=1)
FRIDAY = datetime(2026, 7, 2, 15, 0, tzinfo=UTC)

FEED = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:ndaq="http://www.nasdaqtrader.com/"><channel><title>Sample</title>
<item><title>AAA</title><ndaq:HaltDate>07/01/2026</ndaq:HaltDate><ndaq:HaltTime>09:45:10.500</ndaq:HaltTime>
<ndaq:IssueSymbol>AAA</ndaq:IssueSymbol><ndaq:ReasonCode>LUDP</ndaq:ReasonCode>
<ndaq:ResumptionDate>07/01/2026</ndaq:ResumptionDate><ndaq:ResumptionQuoteTime>09:45:10</ndaq:ResumptionQuoteTime>
<ndaq:ResumptionTradeTime>09:50:10</ndaq:ResumptionTradeTime></item>
<item><title>BBB</title><ndaq:HaltDate>12/24/2026</ndaq:HaltDate><ndaq:HaltTime>16:50:00.000</ndaq:HaltTime>
<ndaq:IssueSymbol>BBB</ndaq:IssueSymbol><ndaq:ReasonCode>T12</ndaq:ReasonCode>
<ndaq:ResumptionDate /><ndaq:ResumptionQuoteTime /><ndaq:ResumptionTradeTime /></item>
</channel></rss>"""


def test_a_fall_of_ten_percent_limits_short_sales_until_the_end_of_the_next_trading_day() -> None:
    """2 July 2026 is a Thursday. Friday is a holiday, so the rule lasts until Monday's close."""
    event = short_sale_restriction(STOCK, D("50.00"), D("45.00"), FRIDAY, UsCalendar())
    assert event is not None
    assert event.kind is EventKind.SHORT_SALE
    assert (event.starts_at, event.available_at) == (FRIDAY, FRIDAY)
    assert event.ends_at == datetime(2026, 7, 6, 20, 0, tzinfo=UTC)


def test_a_smaller_fall_does_not() -> None:
    assert short_sale_restriction(STOCK, D("50.00"), D("45.01"), FRIDAY, UsCalendar()) is None


def test_the_rule_only_starts_in_regular_hours() -> None:
    evening = FRIDAY.replace(hour=22)
    assert short_sale_restriction(STOCK, D("50.00"), D("40.00"), evening, UsCalendar()) is None


def test_halts_are_read_with_new_york_times() -> None:
    first, second = parse_halts(FEED)
    assert (first.symbol, first.reason) == ("AAA", "LUDP")
    assert first.halted_at == datetime(2026, 7, 1, 13, 45, 10, 500000, tzinfo=UTC)
    assert first.resumes_at == datetime(2026, 7, 1, 13, 50, 10, tzinfo=UTC)
    assert second.halted_at == datetime(2026, 12, 24, 21, 50, tzinfo=UTC)
    assert second.resumes_at is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "<html>Service unavailable</html>",
        FEED[:600],
        FEED.replace("07/01/2026</ndaq:HaltDate>", "tomorrow</ndaq:HaltDate>"),
        FEED.replace("<ndaq:IssueSymbol>BBB</ndaq:IssueSymbol>", ""),
        FEED.replace("<?xml version=\"1.0\" encoding=\"utf-8\"?>", '<!DOCTYPE a [<!ENTITY b "c">]>'),
    ],
)  # fmt: skip
def test_a_broken_feed_is_an_error_and_never_no_halts(text: str) -> None:
    with pytest.raises(FeedError):
        parse_halts(text)
