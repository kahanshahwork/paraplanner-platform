#!/usr/bin/env python3
"""Any model assigned on the control panel must actually be used.

    python model_assignment_test.py

THE BUG THIS EXISTS TO PREVENT
_provider_conf() validated a model id against model_catalog._catalog_cache — a
cache it read directly and never filled. What filled it was the model picker
calling /api/models. That picker was removed so firms would never see model
names, and with it went the only thing warming the cache.

From then on the cache was permanently cold, so EVERY model assigned from the
control panel was rejected locally, before a request was ever made. Changing the
assignment changed nothing, because the assignment was never the problem — and
the visible symptom was a run going to some other model entirely.

EVERY TEST HERE CLEARS THE CACHE FIRST. A test that let the cache warm would
pass against the broken code, which is exactly how this shipped.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ["PP_DATA_ROOT"] = tempfile.mkdtemp(prefix="model-assign-")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services import model_catalog, task_models      # noqa: E402
from app.services.model_router import ModelRouter, _bare_id  # noqa: E402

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


r = ModelRouter()

print("\nany model resolves with a COLD catalogue cache")
for mid in ["anthropic/claude-haiku-4.5", "x-ai/grok-4", "z-ai/glm-5.2",
            "openai/gpt-5.6-terra", "moonshot/kimi-k2", "deepseek/deepseek-v3"]:
    model_catalog._catalog_cache.clear()
    try:
        conf = r._provider_conf(mid)
        check(f"{mid} resolves", conf["name"], "openrouter")
    except Exception as exc:                          # noqa: BLE001
        check(f"{mid} resolves", f"raised {exc}", "openrouter",
              "a cold cache must not reject an assigned model")

print("\nthe id sent upstream keeps OpenRouter's namespace")
model_catalog._catalog_cache.clear()
check("a bare id is sent whole",
      _bare_id("z-ai/glm-5.2"), "z-ai/glm-5.2",
      "splitting on the slash is what turned z-ai/glm-5.2 into glm-5.2 and 404'd")
check("only OUR qualifier is stripped",
      _bare_id("openrouter:anthropic/claude-haiku-4.5"),
      "anthropic/claude-haiku-4.5")

print("\nassignments are normalised to one form")
task_models.apply({
    "extraction": {"model": "anthropic/claude-haiku-4.5", "effort": "high"},
    "review":     {"model": "openrouter:z-ai/glm-5.2", "effort": "high"},
    "soa":        {"model": "z-ai/glm-5.2", "effort": "medium"},
    "chat":       {"model": "x-ai/grok-4", "effort": "auto"},
})
# Both forms must end up identical, or an assignment behaves differently from a
# default naming the very same model.
check("a bare id is qualified on arrival",
      task_models.model_for("extraction"), "openrouter:anthropic/claude-haiku-4.5")
check("an already-qualified id is left alone",
      task_models.model_for("review"), "openrouter:z-ai/glm-5.2")
check("the effort survives", task_models.effort_for("extraction"), "high")

print("\nwhat actually goes to the provider")
for task, expect in (("extraction", "anthropic/claude-haiku-4.5"),
                     ("review", "z-ai/glm-5.2"),
                     ("chat", "x-ai/grok-4")):
    model_catalog._catalog_cache.clear()
    mid = task_models.model_for(task)
    check(f"{task} sends {expect}", _bare_id(mid), expect)
    check(f"{task} routes to openrouter", r._provider_conf(mid)["name"], "openrouter")

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
