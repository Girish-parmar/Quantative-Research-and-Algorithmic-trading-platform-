import base64
from datetime import UTC, datetime

import pytest

from quantdesk.access.crypto import SecretBox, code_step, matching_step, new_code_secret, one_time_code
from quantdesk.access.errors import SecretUnreadableError

KEY = base64.b64encode(bytes(range(32))).decode()
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


def test_a_secret_comes_back_and_is_never_encrypted_the_same_way_twice() -> None:
    box = SecretBox(KEY)
    first, second = box.encrypt("my key", "broker:1"), box.encrypt("my key", "broker:1")
    assert first != second
    assert b"my key" not in first
    assert box.decrypt(first, "broker:1") == "my key"


def test_a_changed_moved_or_foreign_secret_is_refused() -> None:
    box = SecretBox(KEY)
    token = box.encrypt("my key", "broker:1")
    other = SecretBox(base64.b64encode(b"x" * 32).decode())
    cases = [
        (box, token[:-1] + bytes([token[-1] ^ 1]), "broker:1"),
        (box, token, "broker:2"),  # copied to another row
        (other, token, "broker:1"),
        (box, b"", "broker:1"),
        (box, b"\x09" + token[1:], "broker:1"),
    ]
    for used_box, data, purpose in cases:
        with pytest.raises(SecretUnreadableError):
            used_box.decrypt(data, purpose)


@pytest.mark.parametrize(
    ("seconds", "code"),
    [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")],
)
def test_codes_match_the_published_standard(seconds: int, code: str) -> None:
    """Values from RFC 6238, appendix B, shortened to six digits."""
    assert one_time_code(RFC_SECRET, datetime.fromtimestamp(seconds, UTC)) == code


def test_a_code_works_only_near_its_time_and_only_once() -> None:
    now = datetime.fromtimestamp(1_000_000_005, UTC)
    code, step = one_time_code(RFC_SECRET, now), code_step(now)
    assert matching_step(RFC_SECRET, code, now, last_step=0) == step
    assert matching_step(RFC_SECRET, code, now, last_step=step) is None
    late = datetime.fromtimestamp(now.timestamp() + 30, UTC)
    assert matching_step(RFC_SECRET, code, late, last_step=0) == step
    too_late = datetime.fromtimestamp(now.timestamp() + 60, UTC)
    assert matching_step(RFC_SECRET, code, too_late, last_step=0) is None
    for bad in ("", "12345", "abcdef", code + "0", "\u0661" * 6):
        assert matching_step(RFC_SECRET, bad, now, last_step=0) is None


def test_new_code_secrets_are_long_and_different() -> None:
    first, second = new_code_secret(), new_code_secret()
    assert first != second
    assert len(base64.b32decode(first)) == 20
