"""The cross-process file lock works with fcntl and, where fcntl is missing, with msvcrt."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

from shunkan import _lock
from shunkan.data import fo_store, nse_www

SRC = Path(__file__).resolve().parents[1] / "src"

WITHOUT_FCNTL = textwrap.dedent("""
    import sys, threading, types
    try:
        import msvcrt
    except ImportError:
        import fcntl as real
        msvcrt = types.ModuleType("msvcrt")
        msvcrt.LK_UNLCK, msvcrt.LK_LOCK, msvcrt.LK_NBLCK = 0, 1, 2
        def locking(fd, mode, nbytes):
            assert nbytes == 1
            real.flock(fd, real.LOCK_UN if mode == msvcrt.LK_UNLCK else real.LOCK_EX | real.LOCK_NB)
        msvcrt.locking = locking
    sys.modules["fcntl"] = None
    real_msvcrt = sys.modules.get("msvcrt")
    sys.modules["msvcrt"] = msvcrt
    from shunkan import _lock
    if real_msvcrt is None:
        del sys.modules["msvcrt"]

    from pathlib import Path
    from shunkan import cli
    from shunkan.analytics import facts
    from shunkan.data import events_calendar, flows, fo_bhav, fo_iv, fo_store, nse, nse_www
    assert _lock.fcntl is None

    base = Path(sys.argv[1])
    with fo_store._lock(base) as first:
        with fo_store._lock(base) as second:
            pass
    with fo_store._lock(base) as again:
        pass
    print("store", first, second, again)

    entered = threading.Event()
    def wait_in():
        with nse_www.Client(state_dir=base / "www")._locked():
            entered.set()
    with nse_www.Client(state_dir=base / "www")._locked():
        with _lock.exclusive(base / "www" / "lock", wait=False) as other:
            pass
        t = threading.Thread(target=wait_in)
        t.start()
        waited = not entered.wait(0.3)
    print("www", other, waited, entered.wait(5))
""")


def test_modules_import_and_lock_without_fcntl(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(SRC), "SHUNKAN_HOME": str(tmp_path / ".shunkan")}
    out = subprocess.run([sys.executable, "-c", WITHOUT_FCNTL, str(tmp_path)], env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split("\n")[:2] == ["store True False True", "www False True True"]


def test_a_second_holder_is_shut_out(tmp_path):
    path = tmp_path / "lock"
    with _lock.exclusive(path) as held:
        with _lock.exclusive(path, wait=False) as other:
            assert (held, other) == (True, False)
    with _lock.exclusive(path, wait=False) as later:
        assert later


def test_a_waiting_holder_gets_in_once_the_first_lets_go(tmp_path):
    path = tmp_path / "lock"
    entered = threading.Event()

    def wait_in():
        with _lock.exclusive(path):
            entered.set()

    with _lock.exclusive(path):
        t = threading.Thread(target=wait_in)
        t.start()
        assert not entered.wait(0.3)
    assert entered.wait(5)
    t.join(5)


def test_nse_www_and_fo_store_take_the_shared_lock(tmp_path):
    client = nse_www.Client(state_dir=tmp_path / "www")
    with client._locked():
        with _lock.exclusive(tmp_path / "www" / "lock", wait=False) as other:
            assert not other
    with fo_store._lock(tmp_path / "store"):
        with _lock.exclusive(tmp_path / "store" / ".lock", wait=False) as other:
            assert not other

