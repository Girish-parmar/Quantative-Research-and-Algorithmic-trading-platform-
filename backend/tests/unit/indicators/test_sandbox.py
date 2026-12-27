"""Real processes. Each attack would work without the sandbox."""

import os
import socket
import time
from pathlib import Path

import numpy as np
import pytest
from indicator_samples import bars_of, reference_bars

from quantdesk.indicators.errors import CustomCodeError, LookAheadError
from quantdesk.indicators.models import Bars, CustomKind, Values
from quantdesk.indicators.sandbox import Sandbox

SANDBOX = Sandbox(seconds=5)
SAMPLE = bars_of([float(n) for n in range(1, 31)])


async def run(text: str, bars: Bars = SAMPLE, kind: CustomKind = CustomKind.PYTHON) -> Values:
    (found,) = await SANDBOX.run(kind, text, ("value",), 1, [({}, bars)])
    return found


def inside(line: str) -> str:
    start = "import numpy as np\ndef compute(bars, parameters):\n"
    return f"{start}    {line}\n    return {{'value': bars.close}}\n"


async def test_honest_code_gives_its_values() -> None:
    text = """
import numpy as np

def compute(bars, parameters):
    result = np.full(len(bars.close), np.nan)
    result[1:] = np.diff(bars.close)
    print("this goes nowhere")
    return {"value": result}
"""
    found = await run(text)
    assert np.isnan(found["value"][0])
    assert (found["value"][1:] == 1).all()


async def test_numbers_arrive_and_return_exactly() -> None:
    bars = reference_bars()
    assert (await run(inside("pass"), bars))["value"].tolist() == bars.close.tolist()


async def test_files_cannot_be_read_or_written(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("planted-secret")
    for line in (
        f"open({str(secret)!r}).read()",
        f"open({str(tmp_path / 'new.txt')!r}, 'w')",
        f"np.load({str(secret)!r})",
        f"__import__('os').listdir({str(tmp_path)!r})",
        f"__import__('os').remove({str(secret)!r})",
        "__import__('os').stat('/etc/passwd')",
        "__import__('ctypes').CDLL(None).open(b'/etc/passwd', 0) == -1 and [][0]",
    ):
        with pytest.raises(CustomCodeError) as error:
            await run(inside(line))
        assert "planted-secret" not in str(error.value)
    assert secret.read_text() == "planted-secret"
    assert [path.name for path in tmp_path.iterdir()] == ["secret.txt"]


async def test_the_network_cannot_be_reached() -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(0.2)
        port = server.getsockname()[1]
        for line in (
            f"import socket; socket.create_connection(('127.0.0.1', {port}))",
            f"import _socket; _socket.socket().connect(('127.0.0.1', {port}))",
            "import urllib.request; urllib.request.urlopen('http://127.0.0.1')",
            "import ctypes; ctypes.CDLL(None).socket(2, 1, 0) == -1 and [][0]",
        ):
            with pytest.raises(CustomCodeError):
                await run(inside(line))
        with pytest.raises(TimeoutError):
            server.accept()


async def test_no_other_program_can_start_and_no_secret_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QUANTDESK__DATABASE__PASSWORD", "planted-secret")
    for line in (
        "__import__('os').system('true') and [][0]",
        "__import__('os').fork()",
        "__import__('os').execv('/bin/true', ['true'])",
        "__import__('os').kill(1, 0)",
        "import threading; threading.Thread(target=print).start()",
        "assert not [v for v in __import__('os').environ.values() if 'planted' in v], 'found'; [][0]",
    ):
        with pytest.raises(CustomCodeError) as error:
            await run(inside(line))
        assert "found" not in str(error.value)


async def test_endless_code_and_greedy_code_are_stopped() -> None:
    quick = Sandbox(seconds=2)
    for line in ("while True: pass", "x = [0] * 10**10", "__import__('time').sleep(60)"):
        began = time.monotonic()
        with pytest.raises(CustomCodeError):
            await quick.run(CustomKind.PYTHON, inside(line), ("value",), 1, [({}, SAMPLE)])
        assert time.monotonic() - began < 6
    flood = "__import__('os').write(1, b'x' * 10**8)"
    with pytest.raises(CustomCodeError, match="too much"):
        await quick.run(CustomKind.PYTHON, inside(flood), ("value",), 1, [({}, SAMPLE)])


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("def compute(bars, parameters)\n    pass", "line 1"),
        ("x = 1", "compute"),
        ("def compute(bars, parameters):\n    return {'other': bars.close}", "value"),
        ("def compute(bars, parameters):\n    return {'value': bars.close[:3]}", "30"),
        ("def compute(bars, parameters):\n    return {'value': ['a'] * 30}", "number"),
        ("def compute(bars, parameters):\n    return 1 / 0", "line 2"),
        ("import sys\ndef compute(bars, parameters):\n    sys.exit()", "SystemExit"),
    ],
)
async def test_a_mistake_is_explained(text: str, word: str) -> None:
    with pytest.raises(CustomCodeError, match=word):
        await run(text)


async def test_an_endless_number_becomes_no_value() -> None:
    found = await run("def compute(bars, parameters):\n    return {'value': bars.close * float('inf')}")
    assert np.isnan(found["value"]).all()


async def test_code_that_uses_the_future_is_caught() -> None:
    cheats = (
        "import numpy as np\ndef compute(b, p):\n    return {'value': np.append(b.close[1:], np.nan)}",
        "def compute(b, p):\n    return {'value': b.close / b.close.max()}",
        "seen = []\ndef compute(b, p):\n    seen.append(1)\n    return {'value': b.close + len(seen)}",
    )
    for text in cheats:
        with pytest.raises(LookAheadError):
            await SANDBOX.check(CustomKind.PYTHON, text, ("value",), 1, [{}], reference_bars())
    honest = "import numpy as np\ndef compute(b, p):\n    return {'value': np.maximum.accumulate(b.close)}"
    await SANDBOX.check(CustomKind.PYTHON, honest, ("value",), 1, [{}], reference_bars())


async def test_a_formula_runs_in_the_same_closed_process() -> None:
    found = await run("(close - previous_close) / previous_close", kind=CustomKind.FORMULA)
    assert np.isnan(found["value"][0])
    np.testing.assert_allclose(found["value"][1:], [1 / n for n in range(1, 30)])
    no_answer = await run("1 / (close - 5)", kind=CustomKind.FORMULA)
    assert np.flatnonzero(np.isnan(no_answer["value"])).tolist() == [4]
    condition = await run("close > 10 and close <= 12", kind=CustomKind.FORMULA)
    assert np.flatnonzero(condition["value"]).tolist() == [10, 11]
    with pytest.raises(CustomCodeError):
        await run("close +", kind=CustomKind.FORMULA)


async def test_without_a_working_barrier_nothing_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """On a computer that cannot close the process, custom code is refused."""
    mark = tmp_path / "ran"
    closed = Sandbox(seconds=5, machine="another-machine")
    with pytest.raises(CustomCodeError, match="not available"):
        await closed.run(CustomKind.PYTHON, f"open({str(mark)!r}, 'w')", ("value",), 1, [({}, SAMPLE)])
    assert not mark.exists()
    assert os.path.isdir(tmp_path)
