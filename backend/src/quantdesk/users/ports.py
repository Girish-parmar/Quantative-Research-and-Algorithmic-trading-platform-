"""What other modules may use."""

from typing import Protocol

from quantdesk.users.models import Person


class PeopleReader(Protocol):
    async def people(self) -> list[Person]: ...
