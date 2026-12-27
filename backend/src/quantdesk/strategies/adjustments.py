"""Repair once and repair continuous: may this rule act again?"""

from datetime import datetime, timedelta

from quantdesk.strategies.models import Fired
from quantdesk.strategies.schema import Adjustment


def may_fire(rule: Adjustment, fired: Fired | None, now: datetime) -> bool:
    """`fired` is what the same rule did for the same position before, also before a restart."""
    if fired is None:
        return True
    if rule.mode == "once" or rule.max_times is None or rule.minutes_between is None:
        return False
    enough_time = now - fired.last_at >= timedelta(minutes=rule.minutes_between)
    return fired.count < rule.max_times and enough_time
