#!/usr/bin/env python3
"""A running installation must notice a model or rate change without a restart.

    python config_refresh_test.py

WHY. hello() is the only call that fetches the task models and the supplier's
rates, and it ran exactly once, at startup. So changing a model on the control
panel reached a running installation never — it kept using whatever assignment
existed when it was last started. On a host machine the whole office works
through, "restart the app" means "not today".
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["PP_DATA_ROOT"] = tempfile.mkdtemp(prefix="refresh-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services import telemetry as t              # noqa: E402

PASS = FAIL = 0


def check(name, got, want=True, note=""):
    global PASS, FAIL
    if got == want:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}\n         got  {got!r}\n         want {want!r}"
              + (f"\n         {note}" if note else ""))


print("\nthe heartbeat repeats instead of running once")
calls = []
t.hello = lambda: calls.append(time.time())
t.send_roster = lambda: None
t.enabled = lambda: True
# Compress the hour so the loop can be observed.
t.time = type("T", (), {"sleep": staticmethod(lambda s: time.sleep(0.02)),
                        "time": time.time})()
t.start()
time.sleep(0.3)

check("hello() is called more than once", len(calls) > 1, True,
      f"called {len(calls)} times — once means a model change never arrives")
check("it runs on a daemon thread",
      any(x.name == "telemetry-hello" and x.daemon for x in threading.enumerate()),
      True, "a non-daemon loop would stop the app exiting")

print("\na failed refresh keeps the current settings")
boom = []


def _explode():
    boom.append(1)
    raise RuntimeError("control plane unreachable")


t.hello = _explode
time.sleep(0.2)
check("the loop survives a failing refresh", len(boom) > 1, True,
      "a firm with a flaky connection must keep working on its current "
      "assignment rather than losing the loop to one bad call")

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
