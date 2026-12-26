from enum import StrEnum

import pytest

from quantdesk.core.state_machine import ForbiddenTransitionError, StateMachine


class Light(StrEnum):
    RED = "red"
    GREEN = "green"
    OFF = "off"


MACHINE = StateMachine(
    "light", {Light.RED: {Light.GREEN, Light.RED}, Light.GREEN: {Light.OFF}, Light.OFF: set()}
)


def test_every_pair_is_either_allowed_or_raises() -> None:
    allowed = {(Light.RED, Light.GREEN), (Light.RED, Light.RED), (Light.GREEN, Light.OFF)}
    for start in Light:
        for end in Light:
            if (start, end) in allowed:
                assert MACHINE.move(start, end) is end
            else:
                with pytest.raises(ForbiddenTransitionError, match=f"light: {start} -> {end}"):
                    MACHINE.move(start, end)


def test_final_states() -> None:
    assert MACHINE.is_final(Light.OFF)
    assert not MACHINE.is_final(Light.RED)


def test_a_table_that_forgets_a_state_is_refused() -> None:
    with pytest.raises(ValueError, match="green"):
        StateMachine("light", {Light.RED: {Light.OFF}, Light.OFF: set()})


def test_changing_the_source_table_later_has_no_effect() -> None:
    table = {Light.RED: {Light.GREEN}, Light.GREEN: {Light.OFF}, Light.OFF: set[Light]()}
    machine = StateMachine("light", table)
    table[Light.OFF].add(Light.RED)
    with pytest.raises(ForbiddenTransitionError):
        machine.move(Light.OFF, Light.RED)
