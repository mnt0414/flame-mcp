"""The guard of flame_mcp_bridge.impl against the reference to None that Flame drops too many."""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from flame_mcp_bridge import impl

FLAME_PYTHONS = sorted(Path("/opt/Autodesk/python").glob("*/bin/python3.11"))
PYTHON311 = (
    sys.executable
    if sys.version_info[:2] == (3, 11)
    else shutil.which("python3.11") or (str(FLAME_PYTHONS[-1]) if FLAME_PYTHONS else None)
)
START = 50_000


class Counter:
    """Stands in for the reference count of None."""

    def __init__(self, works: bool = True) -> None:
        self.count = START
        self.works = works
        self.added: list[int] = []

    def read(self) -> int:
        return self.count

    def add(self, count: int) -> None:
        self.added.append(count)
        if self.works:
            self.count += count


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    if hasattr(sys, impl.NONE_STATE_ATTR):
        delattr(sys, impl.NONE_STATE_ATTR)
    yield
    if hasattr(sys, impl.NONE_STATE_ATTR):
        delattr(sys, impl.NONE_STATE_ATTR)


def guard(counter: Counter, python: tuple[int, ...] = (3, 11, 5)) -> impl._NoneGuard:
    return impl._NoneGuard(logging.getLogger("none_guard"), counter.read, counter.add, python)


def test_the_headroom_is_added_once_also_after_a_reload() -> None:
    counter = Counter()
    guard(counter).start()
    guard(counter).start()
    assert counter.added == [impl.NONE_HEADROOM]


def test_nothing_is_added_while_the_count_is_near_its_highest() -> None:
    counter = Counter()
    watched = guard(counter)
    watched.start()
    counter.count -= impl.NONE_REFILL_BELOW - 1
    watched.check()
    assert counter.added == [impl.NONE_HEADROOM]


def test_what_was_lost_is_put_back(caplog: pytest.LogCaptureFixture) -> None:
    counter = Counter()
    watched = guard(counter)
    watched.start()
    top = counter.count
    counter.count -= impl.NONE_REFILL_BELOW
    watched.check()
    assert counter.count == top
    assert "were lost, put back (1 of" in caplog.text


def test_a_loss_is_measured_from_the_highest_count_seen() -> None:
    counter = Counter()
    watched = guard(counter)
    watched.start()
    counter.count += 500_000
    watched.check()
    counter.count -= impl.NONE_REFILL_BELOW
    watched.check()
    assert counter.added[1:] == [impl.NONE_REFILL_BELOW]


def test_it_stops_after_the_last_refill_and_says_so_once(caplog: pytest.LogCaptureFixture) -> None:
    counter = Counter()
    watched = guard(counter)
    watched.start()
    for _ in range(impl.NONE_MAX_REFILLS + 3):
        counter.count -= impl.NONE_REFILL_BELOW
        watched.check()
    assert len(counter.added) == impl.NONE_MAX_REFILLS + 1
    assert caplog.text.count("restart Flame soon") == 1


def test_python_3_12_needs_no_guard() -> None:
    counter = Counter()
    watched = guard(counter, (3, 12, 0))
    watched.start()
    watched.check()
    assert counter.added == []


def test_an_add_that_adds_nothing_is_an_error_and_not_a_guard(
    caplog: pytest.LogCaptureFixture,
) -> None:
    counter = Counter(works=False)
    watched = guard(counter)
    watched.start()
    watched.check()
    assert not hasattr(sys, impl.NONE_STATE_ATTR)
    assert "0 were added" in caplog.text


REAL = """
import ctypes, importlib.util, logging, sys
spec = importlib.util.spec_from_file_location("impl", sys.argv[1])
impl = importlib.util.module_from_spec(spec)
sys.modules["impl"] = impl
spec.loader.exec_module(impl)
guard = impl._NoneGuard(logging.getLogger("x"))
guard.start()
lose = ctypes.pythonapi.Py_DecRef
lose.argtypes = [ctypes.py_object]
lose.restype = None
for _ in range(30):
    for _ in range(100_000):
        lose(None)
    guard.check()
print("alive")
"""


def test_a_real_loss_of_three_million_is_survived() -> None:
    if PYTHON311 is None:
        pytest.skip("no Python 3.11 here")
    command = [PYTHON311, "-c", REAL, str(Path(impl.__file__))]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout) == (0, "alive\n"), done.stderr


def test_a_refill_that_adds_nothing_is_the_last_one(caplog: pytest.LogCaptureFixture) -> None:
    counter = Counter()
    watched = guard(counter)
    watched.start()
    counter.works = False
    counter.count -= impl.NONE_REFILL_BELOW
    watched.check()
    watched.check()
    assert len(counter.added) == 2
    assert caplog.text.count("restart Flame soon") == 1
