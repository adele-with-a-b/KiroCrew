"""Whole-machine CPU time, read three ways, each body driven through a fake.

``platform_compat_cputimes`` reads Mach ``host_statistics`` on macOS, ``/proc/stat``
on Linux and ``GetSystemTimes`` on Windows, and only one of them runs on a given
host. Each body is driven here through a stand-in for what it calls: a fake
``ctypes.CDLL`` for macOS, a fake ``windll.kernel32`` for Windows and a fake
``open`` for Linux. No test calls a real platform API, so every test passes, and
counts, on every host.
"""

from __future__ import annotations

import ctypes
import io
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew import platform_compat_cputimes as cputimes

_FLAGS = ("IS_MACOS", "IS_LINUX", "IS_WINDOWS")
_BODIES = ("_macos_cpu_times", "_linux_cpu_times", "_windows_cpu_times")

# Mach port names a fake library hands out: any two distinct values do.
_HOST_PORT = 0x1103
_TASK_PORT = 0x203
#: ``KERN_FAILURE``: a ``host_statistics`` that did not fill the buffer.
_KERN_FAILURE = 5
_HIGH = 1 << 32


class _Fn:
    """A foreign function stand-in: records each call and takes ``restype``/``argtypes``."""

    def __init__(self, body: Callable[..., Any]) -> None:
        self.body = body
        self.calls: list[tuple[Any, ...]] = []

    def __call__(self, *args: Any) -> Any:
        self.calls.append(args)
        return self.body(*args)


def _ctypes_with(monkeypatch: pytest.MonkeyPatch, **names: Any) -> None:
    """Bind the family's ``ctypes`` to the real one with *names* replaced.

    ``byref`` hands the object itself to the fake, so a fake fills the caller's
    structure the way the real call writes through the pointer. More than one member
    of the ``platform_compat`` family binds ``ctypes``, so it is patched through the
    facade, which sets every holder and undoes them all; the ``ctypes`` module itself
    is untouched.
    """
    fake = SimpleNamespace(**{**vars(ctypes), "byref": lambda obj: obj, **names})
    monkeypatch.setattr(platform_compat, "ctypes", fake)


def _mach(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ticks: tuple[int, int, int, int] = (100, 50, 800, 10),
    kern_return: int = 0,
    count: int = 4,
    dealloc: Callable[[int, int], int] | None = None,
) -> tuple[SimpleNamespace, list[tuple[str, bool]]]:
    """A fake ``libSystem`` whose ``host_statistics`` answers *ticks* (user, system, idle, nice)."""

    def host_statistics(_host: int, _flavor: int, info: Any, out_count: Any) -> int:
        info.ticks[:] = ticks
        out_count.value = count
        return kern_return

    lib = SimpleNamespace(
        mach_host_self=_Fn(lambda: _HOST_PORT),
        mach_task_self=_Fn(lambda: _TASK_PORT),
        mach_port_deallocate=_Fn(dealloc or (lambda _task, _port: 0)),
        host_statistics=_Fn(host_statistics),
    )
    loads: list[tuple[str, bool]] = []

    def cdll(path: str, use_errno: bool = False) -> SimpleNamespace:
        loads.append((path, use_errno))
        return lib

    _ctypes_with(monkeypatch, CDLL=cdll)
    return lib, loads


# ── macOS: Mach host_statistics ──


def test_macos_sums_busy_and_total_from_the_host_ticks(monkeypatch: pytest.MonkeyPatch):
    lib, loads = _mach(monkeypatch, ticks=(100, 50, 800, 10))
    # busy = user + system + nice; total adds idle.
    assert cputimes._macos_cpu_times() == (160.0, 960.0)
    assert loads == [("/usr/lib/libSystem.dylib", True)]
    ((host, flavor, _info, _count),) = lib.host_statistics.calls
    assert (host, flavor) == (_HOST_PORT, cputimes._HOST_CPU_LOAD_INFO)
    assert lib.mach_port_deallocate.calls == [(_TASK_PORT, _HOST_PORT)]


def test_macos_a_failed_host_call_is_no_reading_and_still_frees_the_port(
    monkeypatch: pytest.MonkeyPatch,
):
    lib, _ = _mach(monkeypatch, kern_return=_KERN_FAILURE)
    assert cputimes._macos_cpu_times() is None
    assert lib.mach_port_deallocate.calls == [(_TASK_PORT, _HOST_PORT)]


def test_macos_a_count_under_four_is_no_reading(monkeypatch: pytest.MonkeyPatch):
    _mach(monkeypatch, count=3)
    assert cputimes._macos_cpu_times() is None


def test_macos_a_library_that_does_not_load_is_no_reading(monkeypatch: pytest.MonkeyPatch):
    def cdll(path: str, use_errno: bool = False) -> Any:
        raise OSError(f"cannot load {path}")

    _ctypes_with(monkeypatch, CDLL=cdll)
    assert cputimes._macos_cpu_times() is None


@pytest.mark.parametrize("error", [OSError, AttributeError, ValueError])
def test_macos_a_port_free_that_raises_keeps_the_reading(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
):
    def dealloc(_task: int, _port: int) -> int:
        raise error("mach_port_deallocate")

    lib, _ = _mach(monkeypatch, dealloc=dealloc)
    assert cputimes._macos_cpu_times() == (160.0, 960.0)
    assert lib.mach_port_deallocate.calls == [(_TASK_PORT, _HOST_PORT)]


# ── Windows: GetSystemTimes ──


def _set_filetime(filetime: Any, ticks: int) -> None:
    filetime.dwHighDateTime, filetime.dwLowDateTime = divmod(ticks, _HIGH)


def _kernel32(monkeypatch: pytest.MonkeyPatch, get_system_times: Callable[..., Any]) -> _Fn:
    call = _Fn(get_system_times)
    _ctypes_with(monkeypatch, windll=SimpleNamespace(kernel32=SimpleNamespace(GetSystemTimes=call)))
    return call


def test_windows_counts_idle_inside_kernel_time_once(monkeypatch: pytest.MonkeyPatch):
    # A high word in every count, so the 64-bit join is read too.
    idle, kernel, user = 5 * _HIGH + 600, 5 * _HIGH + 900, 2 * _HIGH + 300

    def times(idle_ft: Any, kernel_ft: Any, user_ft: Any) -> int:
        _set_filetime(idle_ft, idle)
        _set_filetime(kernel_ft, kernel)
        _set_filetime(user_ft, user)
        return 1

    call = _kernel32(monkeypatch, times)
    # Kernel time already includes idle: total is kernel + user, busy takes idle out.
    assert cputimes._windows_cpu_times() == (float(kernel + user - idle), float(kernel + user))
    assert len(call.calls) == 1


def test_windows_a_false_answer_is_no_reading(monkeypatch: pytest.MonkeyPatch):
    _kernel32(monkeypatch, lambda *_filetimes: 0)
    assert cputimes._windows_cpu_times() is None


def test_windows_a_call_that_raises_is_no_reading(monkeypatch: pytest.MonkeyPatch):
    def times(*_filetimes: Any) -> int:
        raise OSError("GetSystemTimes")

    _kernel32(monkeypatch, times)
    assert cputimes._windows_cpu_times() is None


# ── Linux: /proc/stat ──


def _proc_stat(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(cputimes, "open", lambda *a, **k: io.StringIO(text), raising=False)


@pytest.mark.parametrize(
    "first_line",
    [
        "intr 1 2 3 4 5 6 7 8\n",  # not the cpu totals line
        "cpu 1 2 3\n",  # too few fields
        "cpu user nice system idle iowait\n",  # fields that are not numbers
    ],
)
def test_linux_a_first_line_that_is_not_the_cpu_totals_is_no_reading(
    monkeypatch: pytest.MonkeyPatch, first_line: str
):
    _proc_stat(monkeypatch, first_line + "cpu0 1 2 3 4\n")
    assert cputimes._linux_cpu_times() is None


def test_linux_an_empty_file_is_no_reading(monkeypatch: pytest.MonkeyPatch):
    # No line at all: the first read answers "".
    _proc_stat(monkeypatch, "")
    assert cputimes._linux_cpu_times() is None


def test_linux_without_an_iowait_field_counts_idle_alone(monkeypatch: pytest.MonkeyPatch):
    _proc_stat(monkeypatch, "cpu  100 10 50 700\n")
    assert cputimes._linux_cpu_times() == (160.0, 860.0)


def test_linux_a_read_error_is_no_reading(monkeypatch: pytest.MonkeyPatch):
    def refuse(*_a: Any, **_k: Any) -> Any:
        raise PermissionError("/proc/stat")

    monkeypatch.setattr(cputimes, "open", refuse, raising=False)
    assert cputimes._linux_cpu_times() is None


# ── system_cpu_times: the platform flag picks the body ──


def _pin_platform(monkeypatch: pytest.MonkeyPatch, flag: str | None) -> None:
    # The flags are shared by the family, so they are pinned through the facade.
    for name in _FLAGS:
        monkeypatch.setattr(platform_compat, name, name == flag)


@pytest.mark.parametrize("flag, body", list(zip(_FLAGS, _BODIES)))
def test_system_cpu_times_reads_the_body_its_platform_flag_names(
    monkeypatch: pytest.MonkeyPatch, flag: str, body: str
):
    _pin_platform(monkeypatch, flag)
    readings = {name: (float(i), float(i + 10)) for i, name in enumerate(_BODIES)}
    for name, reading in readings.items():
        monkeypatch.setattr(cputimes, name, lambda reading=reading: reading)
    assert cputimes.system_cpu_times() is readings[body]


def test_system_cpu_times_on_no_known_platform_is_no_reading(monkeypatch: pytest.MonkeyPatch):
    def never() -> Any:
        raise AssertionError("no platform flag is set, so no body is read")

    _pin_platform(monkeypatch, None)
    for name in _BODIES:
        monkeypatch.setattr(cputimes, name, never)
    assert cputimes.system_cpu_times() is None
