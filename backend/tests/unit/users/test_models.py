import pytest

from quantdesk.access.models import Role
from quantdesk.users.errors import ProfileError
from quantdesk.users.models import INVITABLE, Relation, check_display_name


def test_only_traders_and_viewers_can_be_invited() -> None:
    assert {Role.TRADER, Role.VIEWER} == INVITABLE


def test_people_are_the_owner_or_close_family() -> None:
    assert set(Relation) == {Relation.SELF, Relation.FAMILY}


@pytest.mark.parametrize("bad", ["", "   ", "x" * 51, "a\nb", "a\u202eb", "\x00"])
def test_a_confusing_name_is_refused(bad: str) -> None:
    with pytest.raises(ProfileError):
        check_display_name(bad)


def test_names_in_any_language_are_accepted_and_trimmed() -> None:
    assert check_display_name("  Žofia O'Neil-आशा ") == "Žofia O'Neil-आशा"
