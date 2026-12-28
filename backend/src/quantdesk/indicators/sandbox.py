"""Runs user code in a process that can only calculate.

The process first loads Python and numpy, and then asks the Linux kernel to refuse every system
call that is not needed for calculating. That cannot be undone. Only then does it load the user's
code. So files, the network, other programs and other processes are out of reach, whatever the code
tries. Where the kernel cannot do this, no user code runs.
"""

import asyncio
import ctypes
import io
import json
import math
import os
import platform
import resource
import struct
import sys
import types
from collections.abc import Mapping, Sequence
from decimal import Decimal
from importlib.abc import InspectLoader
from typing import Any

import numpy as np

from quantdesk.indicators.errors import CustomCodeError
from quantdesk.indicators.models import COLUMNS, Array, Bars, CustomKind, Values
from quantdesk.indicators.registry import cut_lengths, require_no_future
from quantdesk.parameters.errors import FormulaError
from quantdesk.parameters.expressions import Formula

type Job = tuple[Mapping[str, object], Bars]

_MEMORY = 1024**3
_LARGEST_ANSWER = 64 * 1024**2
_AT_ONCE = 2
_USER_CODE = "your code"

FORMULA_NAMES = frozenset(f"{prefix}{column}" for prefix in ("", "previous_") for column in COLUMNS[1:])
"""A formula sees its own bar and the one before."""

# Numbers of the allowed system calls, from the Linux headers unistd_64.h and asm-generic/unistd.h:
# read, write, close, fstat, lseek, mmap, mprotect, munmap, brk, rt_sigaction, rt_sigprocmask,
# rt_sigreturn, mremap, madvise, sched_yield, sigaltstack, exit, futex, clock_gettime,
# clock_nanosleep, exit_group, getrandom, restart_syscall
_INTEL_CALLS = tuple(
    map(
        int,
        [
            "0",
            "1",
            "3",
            "5",
            "8",
            "9",
            "10",
            "11",
            "12",
            "13",
            "14",
            "15",
            "25",
            "28",
            "24",
            "131",
            "60",
            "202",
            "228",
            "230",
            "231",
            "318",
            "219",
        ],
    )
)
_ARM_CALLS = tuple(
    map(
        int,
        [
            "63",
            "64",
            "57",
            "80",
            "62",
            "222",
            "226",
            "215",
            "214",
            "134",
            "135",
            "139",
            "216",
            "233",
            "124",
            "132",
            "93",
            "98",
            "113",
            "115",
            "94",
            "278",
            "128",
        ],
    )
)
_MACHINES = {
    "x86_64": (0xC000003E, _INTEL_CALLS),
    "aarch64": (0xC00000B7, _ARM_CALLS),
}


# ---- the closed process ----


class _Program(ctypes.Structure):
    _fields_ = (("length", ctypes.c_ushort), ("filter", ctypes.c_char_p))


def _close_the_door(machine: str) -> bool:
    """From now on, every other system call fails with "not permitted". False if that did not work."""
    if machine != platform.machine() or machine not in _MACHINES or sys.platform != "linux":
        return False
    architecture, allowed = _MACHINES[machine]
    load, equal, answer = 0x20, 0x15, 0x06
    kill, refuse, allow = 0x80000000, 0x00050001, 0x7FFF0000
    steps = [(load, 0, 0, 4), (equal, 1, 0, architecture), (answer, 0, 0, kill), (load, 0, 0, 0)]
    for number in allowed:
        steps += [(equal, 0, 1, number), (answer, 0, 0, allow)]
    steps.append((answer, 0, 0, refuse))
    code = b"".join(struct.pack("HBBI", *step) for step in steps)
    prctl = ctypes.CDLL(None).prctl
    prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
    no_new_rights, set_filter, filter_mode = 38, 22, 2
    program = _Program(len(steps), code)
    if prctl(no_new_rights, 1, None, 0, 0) or prctl(set_filter, filter_mode, ctypes.byref(program), 0, 0):
        return False
    try:
        os.stat("/")
    except PermissionError:
        return True
    return False


class _Text(InspectLoader):
    """Loads the user's text as a normal Python module."""

    def __init__(self, text: str) -> None:
        self._text = text

    def get_source(self, fullname: str) -> str:
        return self._text


def _load(text: str) -> Any:
    loader = _Text(text)
    module = types.ModuleType("custom")
    module.__file__ = _USER_CODE
    module.__spec__ = None
    loader.exec_module(module)
    if not callable(getattr(module, "compute", None)):
        raise TypeError("the code needs a function: def compute(bars, parameters)")
    return module.compute


def _number(value: object) -> object:
    """Parameters travel as text when they are not whole numbers."""
    return float(value["decimal"]) if isinstance(value, dict) else value


def _formula(text: str, parameters: Mapping[str, object]) -> Any:
    formula = Formula(text, FORMULA_NAMES | set(parameters))
    fixed = {name: Decimal(str(value)) for name, value in parameters.items()}

    def compute(bars: Bars, _: object) -> dict[str, list[float]]:
        rows = np.stack([getattr(bars, column) for column in COLUMNS[1:]], axis=1).tolist()
        values, result = dict(fixed), []
        for row in rows:
            before = {f"previous_{column}": values.get(column) for column in COLUMNS[1:]}
            values |= {column: Decimal(repr(value)) for column, value in zip(COLUMNS[1:], row, strict=True)}
            values |= {name: value for name, value in before.items() if value is not None}
            try:
                result.append(float(formula.evaluate(values)))
            except FormulaError:  # no answer for this bar, such as a division by zero
                result.append(math.nan)
        return {"value": result}

    return compute


def _checked(found: object, outputs: Sequence[str], length: int, warmup: int) -> dict[str, list[float]]:
    if not isinstance(found, dict) or set(found) != set(outputs):
        raise TypeError(f"the result must be a dict with exactly: {', '.join(outputs)}")
    result = {}
    for name in outputs:
        try:
            values = np.array(found[name], dtype=np.float64)
        except (TypeError, ValueError):
            raise TypeError(f"'{name}' must hold only numbers") from None
        if values.shape != (length,):
            raise ValueError(f"'{name}' must have {length} numbers, one for each bar")
        values[~np.isfinite(values)] = np.nan
        values[: warmup - 1] = np.nan
        result[name] = values.tolist()
    return result


def _calculate(order: Mapping[str, Any]) -> list[dict[str, list[float]]]:
    answers = []
    compute = _load(order["text"]) if order["kind"] == CustomKind.PYTHON else None
    for job in order["jobs"]:
        parameters = {name: _number(value) for name, value in job["parameters"].items()}
        run = compute or _formula(order["text"], parameters)
        whole = Bars(*(np.array(job["bars"][name], dtype=np.float64) for name in COLUMNS))
        for size in job["sizes"]:
            if size < order["warmup"]:
                answers.append({name: [math.nan] * size for name in order["outputs"]})
                continue
            with np.errstate(all="ignore"):
                found = run(whole.first(size), dict(parameters))
            answers.append(_checked(found, order["outputs"], size, order["warmup"]))
    return answers


def _explain(error: BaseException) -> str:
    line = getattr(error, "lineno", None) if isinstance(error, SyntaxError) else None
    step = error.__traceback__
    while step is not None:
        if step.tb_frame.f_globals.get("__file__") == _USER_CODE:
            line = step.tb_lineno
        step = step.tb_next
    place = f"line {line}: " if line else ""
    return f"{place}{type(error).__name__}: {error}"[:300]


def _inside() -> None:
    """The whole life of the closed process: read, close the door, calculate, answer."""
    order = json.loads(sys.stdin.buffer.read())
    seconds = order["seconds"]
    for limit, value in (
        (resource.RLIMIT_AS, _MEMORY),
        (resource.RLIMIT_CPU, seconds + 1),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_CORE, 0),
    ):
        resource.setrlimit(limit, (value, value))
    out, sys.stdout = sys.stdout, io.StringIO()
    if not _close_the_door(order["machine"]):
        answer: dict[str, object] = {"closed": False}
    else:
        try:
            answer = {"answers": _calculate(order)}
        except BaseException as error:  # noqa: BLE001 - it is the user's code, and the process ends here
            answer = {"problem": _explain(error)}
    out.write(json.dumps(answer))
    out.flush()
    os._exit(0)


# ---- the side of the application ----


def _plain(value: object) -> object:
    return {"decimal": str(value)} if isinstance(value, Decimal) else value


class Sandbox:
    def __init__(self, *, seconds: int = 10, machine: str = platform.machine()) -> None:
        self._seconds = seconds
        self._machine = machine
        self._places = asyncio.Semaphore(_AT_ONCE)

    async def run(
        self, kind: CustomKind, text: str, outputs: Sequence[str], warmup: int, jobs: Sequence[Job]
    ) -> list[Values]:
        """One result per job. Raise CustomCodeError if anything goes wrong."""
        return await self._run(kind, text, outputs, warmup, [(p, bars, [len(bars)]) for p, bars in jobs])

    async def check(
        self,
        kind: CustomKind,
        text: str,
        outputs: Sequence[str],
        warmup: int,
        tries: Sequence[Mapping[str, object]],
        bars: Bars,
    ) -> None:
        """Raise LookAheadError if a value depends on later bars, with any of these parameters.

        The short samples come first, so the code has not seen what follows.
        """
        sizes = [*cut_lengths(len(bars), min(warmup, len(bars))), len(bars)]
        found = await self._run(kind, text, outputs, warmup, [(values, bars, sizes) for values in tries])
        for start in range(0, len(found), len(sizes)):
            *cuts, full = found[start : start + len(sizes)]
            require_no_future(full, cuts)

    async def _run(
        self,
        kind: CustomKind,
        text: str,
        outputs: Sequence[str],
        warmup: int,
        jobs: Sequence[tuple[Mapping[str, object], Bars, list[int]]],
    ) -> list[Values]:
        order = {
            "kind": kind,
            "text": text,
            "outputs": list(outputs),
            "warmup": warmup,
            "seconds": self._seconds,
            "machine": self._machine,
            "jobs": [
                {
                    "parameters": {name: _plain(value) for name, value in parameters.items()},
                    "bars": {name: getattr(bars, name).tolist() for name in COLUMNS},
                    "sizes": sizes,
                }
                for parameters, bars, sizes in jobs
            ],
        }
        async with self._places:
            data = await self._start(json.dumps(order).encode())
        return [{name: _array(values) for name, values in item.items()} for item in _answers(data)]

    async def _start(self, order: bytes) -> bytes:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",  # it takes nothing from the folder or the variables of this process
            "-m",
            "quantdesk.indicators.sandbox",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={"OPENBLAS_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"},
            cwd="/",
            start_new_session=True,
        )
        try:
            # Starting Python gets a little extra time.
            async with asyncio.timeout(self._seconds + 2):
                sending = asyncio.create_task(_send(process, order))
                data = await _read(process)
                await sending
        except TimeoutError:
            raise CustomCodeError(f"The code was stopped after {self._seconds} seconds.") from None
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()
        return data


async def _send(process: asyncio.subprocess.Process, order: bytes) -> None:
    if process.stdin is None:
        return
    try:
        process.stdin.write(order)
        await process.stdin.drain()
        process.stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        return  # it ended early, and the missing answer says so


async def _read(process: asyncio.subprocess.Process) -> bytes:
    parts, size = [], 0
    while process.stdout is not None and (part := await process.stdout.read(1024**2)):
        size += len(part)
        if size > _LARGEST_ANSWER:
            raise CustomCodeError("The code sent back too much.")
        parts.append(part)
    return b"".join(parts)


def _answers(data: bytes) -> list[dict[str, list[float]]]:
    try:
        answer = json.loads(data)
        if "answers" in answer:
            return list(answer["answers"])
        problem = answer.get("problem")
    except (ValueError, AttributeError, TypeError):
        raise CustomCodeError("The code was stopped. It used too much time or memory, or broke.") from None
    if problem is None:
        raise CustomCodeError(
            "Custom code is not available on this computer, because it cannot be closed off."
        )
    raise CustomCodeError(f"The code has a problem. {problem}")


def _array(values: list[float]) -> Array:
    return np.array(values, dtype=np.float64)


if __name__ == "__main__":
    _inside()
