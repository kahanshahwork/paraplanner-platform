"""
Application entry point. `uvicorn app.main:app --reload`.
"""
import warnings

# The extraction endpoint uses a `model_id` form field. Pydantic reserves the
# `model_` prefix for its own internals and warns about the (harmless) overlap.
# We use `model_id` deliberately (it's the user-selected model), so silence it.
warnings.filterwarnings(
    "ignore",
    message='Field "model_id" .* has conflict with protected namespace "model_".*',
)

import logging

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.core import settings as _settings
from app.core.settings import BASE_DIR

from app.routers.api import api
from app.routers.auth import auth_router
from app.routers.extraction import extraction_router
from app.routers.readiness import readiness_router
from app.routers.chat import chat_router
from app.routers.models import models_router
from app.routers.settings import settings_router
from app.routers.backup import backup_router
from app.routers.usage import usage_router
from app.routers.activation import activation_router

app = FastAPI(title="Paraplanner Platform API", version="0.3.0")

# CORS is for the DEV SERVER ONLY.
#
# In production the frontend is served by this same app (see the bottom of this
# file), so the browser's origin and the API's origin are identical and CORS
# never applies. It matters only when Vite runs on port 5173 against a backend
# on 8000.
#
# allow_origins=["*"] is gone and cannot come back: the session is a cookie
# now, and a wildcard origin with credentials is exactly the combination that
# lets any website a paraplanner visits issue authenticated requests to their
# workbench. Browsers refuse the pairing outright, so the wildcard would
# silently break login rather than merely being unsafe.
_dev_origins = [o.strip() for o in
                str(_settings.get("PP_DEV_ORIGINS",
                                  "http://localhost:5173,http://127.0.0.1:5173")).split(",")
                if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_dev_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(api)
app.include_router(extraction_router)
app.include_router(readiness_router)   # readiness review — comprehension pass B
app.include_router(chat_router)        # built-in chat area (SoA chat lives here)
app.include_router(models_router)      # model list, live catalog check, probe
app.include_router(settings_router)    # owner-only settings page (keys, licence)
app.include_router(backup_router)      # backups, and every delete (owner only)
app.include_router(usage_router)       # firm / team / member usage, named
app.include_router(activation_router)  # licence activation — works before signup


@app.on_event("startup")
def _init_control_db():
    """Create the accounts tables. Safe on every start, required on the first."""
    from app.storage import db
    from app.services import auth
    db.init_db()
    db.ensure_columns()
    # Expired rows are harmless but accumulate forever on a host that runs for
    # months; clearing them at boot keeps the sessions table honest.
    auth.purge_expired_sessions()


@app.on_event("startup")
def _start_telemetry():
    """Announce this install and begin reporting usage.

    On a background thread: a slow or unreachable control plane must not delay
    the app coming up, and a firm whose internet is down still needs to work.
    """
    from app.services import telemetry
    telemetry.start()

    # Same reasoning, same thread model: the lease check must never hold up
    # startup. An app that cannot reach its licence service still opens, and
    # stays open for the whole grace period.
    from app.services import lease
    lease.start()


@app.on_event("startup")
def _warn_if_data_left_behind():
    """Say loudly if cases are sitting in the old in-app data folder.

    The data root moved out of the application directory. Someone updating in
    place would otherwise start a server that reads an empty folder, see no
    clients, and reasonably conclude the app had eaten their work.
    """
    from app.core.settings import check_data_location
    msg = check_data_location()
    if msg:
        import logging
        for line in msg.splitlines():
            logging.getLogger("paraplanner").warning(line)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/config")
def get_config():
    """What is configured, and where each value came from. Secrets are masked.

    `data_root` is here because the single most useful thing to know when an
    install misbehaves is which folder it is actually reading.
    """
    from app.core import settings as st
    return {
        "data_root": str(st.DATA_ROOT),
        "settings_file": str(st.SETTINGS_FILE),
        "settings": st.all_settings(),
    }


@app.on_event("shutdown")
def _close_office():
    """Quit any Word or Excel this process started.

    THE ONE PLACE THAT ENDS AN OFFICE SESSION. Without it every stop leaked a
    Word process: the teardown lived in a daemon thread's `finally`, which does
    not run at process exit. Orphans accumulate, one eventually sits on a modal
    dialog, and the next conversion fails with "RPC server is unavailable" —
    on a machine where the same document converted fine an hour before.

    Registered with atexit as well as here, because a firm's machine gets shut
    down in ways FastAPI never hears about.
    """
    try:
        from app.services import office_bridge
        office_bridge.shutdown()
    except Exception as exc:                        # noqa: BLE001
        # Never let cleanup stop the app from exiting. A leaked Word is a
        # nuisance; a server that will not close is a support call.
        logging.getLogger("paraplanner.office").warning(
            "Office shutdown did not complete: %s", exc)


import atexit as _atexit
_atexit.register(_close_office)


@app.get("/health/telemetry")
def health_telemetry():
    """Is usage reporting working, and if not, WHICH link is broken?

    This used to answer only `enabled: true/false`. That was not enough to act
    on: reporting has five separate ways to produce an empty dashboard — no
    control URL, no licence key, nothing that reports having been run, a
    rejected key, a Worker with no database bound — and they all looked
    identical from here. `diagnose()` names each one and says which failed.

    Still reports what WOULD be sent, so the promise that no client data leaves
    the machine stays inspectable rather than something to be taken on trust.
    """
    from app.services import telemetry
    return telemetry.diagnose()


@app.get("/health/kits")
def health_kits():
    """Is the kit service reachable and is this licence accepted?

    Per-kit rather than one boolean: a service that is up but missing the SoA
    kit is a different problem from a revoked key, and the two need different
    phone calls. Returns versions too, which is what a support conversation
    actually needs to start from.
    """
    from app.services import kit_client
    return kit_client.service_health()


@app.get("/health/kits/verify")
def health_kits_verify():
    """Is the kit the API serves byte-identical to the files in app/kits/?

    Exists so "the kit changed when it moved to the API" is a question with an
    answer rather than a suspicion. Bypasses every cache and compares bytes.
    """
    from app.services import kit_client
    return kit_client.verify_against_local()


@app.get("/health/conversion")
def health_conversion():
    """Can this machine convert documents, and if not, why not?

    Its own endpoint because "conversion is broken" was previously only
    discoverable by uploading a file and reading a misleading note. Word, Excel
    and PowerPoint are each probed by name, so a machine missing only
    PowerPoint says so instead of failing every document.
    """
    from app.services import office_bridge
    return office_bridge.available()


# --------------------------------------------------------------------------- #
# The frontend, served by this same app
# --------------------------------------------------------------------------- #
#
# ONE PORT, ONE ORIGIN, AND THAT IS WHAT MAKES THE LAN WORK.
#
# The frontend used to be a separate dev server calling a hardcoded
# http://localhost:8000. That works on the machine running the server and
# nowhere else: another PC or a phone loads the page and then calls localhost
# on ITSELF, where nothing is listening. Serving the built files from here
# means the page always calls back to whatever address the browser used, with
# nothing to configure per device.
#
# MOUNTED LAST, DELIBERATELY. The catch-all below answers any path that no API
# route claimed. Registering it earlier would swallow /api/... and every
# endpoint would return the HTML shell instead of JSON.

_FRONTEND = BASE_DIR.parent / "frontend" / "dist"

if _FRONTEND.is_dir():
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles

    app.mount("/assets", StaticFiles(directory=_FRONTEND / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        """Serve the app shell for any non-API path.

        React Router owns the URL once the page is open, so a browser reloading
        on /clients/cli_123/cases/... asks THIS server for a path no route
        knows. Returning index.html lets the router take it from there — which
        is why a hard refresh deep in the app does not 404.
        """
        if full_path.startswith(("api/", "health", "config")):
            raise HTTPException(404, "not found")
        candidate = _FRONTEND / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(_FRONTEND / "index.html")
