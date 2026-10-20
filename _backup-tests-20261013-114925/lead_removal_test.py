#!/usr/bin/env python3
"""'lead' is gone, and no existing record breaks because of it.

    python lead_removal_test.py

WHY THIS MATTERS MORE THAN IT LOOKS
Tightening a Literal is not a cosmetic change. Pydantic refuses any stored value
no longer in the list, and the symptom is not a helpful message — it is a screen
that will not load at all. That would land on an UPGRADED install holding a
firm's real clients, which is the machine least available to debug and the one
where a broken client list does the most damage.

"lead" was also the DEFAULT, so on any install predating this change most
clients are stored with it. This is not a rare edge case; it is the common one.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ["PP_DATA_ROOT"] = tempfile.mkdtemp(prefix="lead-test-")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.models.domain import Client, ClientCreate      # noqa: E402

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


print("\nold records still load")
c = Client(client_id="c1", advisor_id="a1", display_name="Existing Client",
           status="lead")
check("a stored 'lead' loads instead of raising", c.status, "active",
      "rejecting it would break the client list on every upgraded install")

check("'active' is untouched",
      Client(client_id="c2", advisor_id="a1", display_name="X",
             status="active").status, "active")
check("'inactive' is untouched",
      Client(client_id="c3", advisor_id="a1", display_name="X",
             status="inactive").status, "inactive")

print("\nnew records never become leads")
check("a new client defaults to active",
      Client(client_id="c4", advisor_id="a1", display_name="X").status, "active")
check("the create model defaults to active",
      ClientCreate(advisor_id="a1", display_name="X").status, "active")
check("and 'lead' cannot be chosen on purpose either",
      ClientCreate(advisor_id="a1", display_name="X", status="lead").status,
      "active")

print("\ngenuine rubbish is still refused")
try:
    Client(client_id="c5", advisor_id="a1", display_name="X", status="banana")
    check("an unknown status is rejected", False, True,
          "the shim must forgive ONE retired value, not disable validation")
except Exception:
    check("an unknown status is rejected", True)

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
