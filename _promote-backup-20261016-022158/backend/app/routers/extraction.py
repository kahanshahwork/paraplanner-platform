"""
Extraction endpoints: upload documents, run the comprehension call, fetch the
result (with in/out tokens). Kept in its own router module (modular).

DOCUMENT SELECTION — WHICH PREPARED DOCUMENTS ACTUALLY GO TO THE MODEL

Preparing a case shows the adviser what every upload became. Selection is what
lets them act on it: tick the documents this run should read, leave the rest.
The ticks live in doc_selection.json next to the render manifest, and BOTH
extract paths filter against that file after rendering — the gate is enforced
here, not in the UI. It has to be: extract-stream is a GET consumed by the
browser's EventSource, which cannot carry a body, so a client-side choice would
have no way to reach the server at all.

Three states, and the difference between the last two is the whole point:

  no file          a case prepared before selection existed. Send everything —
                   its behaviour is exactly what it was, untouched.
  file, ids listed send those documents.
  file, empty      the adviser unticked everything. REFUSE and say so. Reading
                   this as "send it all" would turn a deliberate exclusion into
                   the opposite instruction, which is the one failure this
                   feature exists to prevent.
"""
from typing import Optional
from fastapi import Depends, APIRouter, UploadFile, File, HTTPException, Form
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from pathlib import Path
import tempfile
import shutil

from app.routers.auth import current_user

def _team_of(user, requested: Optional[str] = None) -> str:
    """The team this request works in — from the SESSION, never the URL.

    A member always gets their own, whatever they ask for. That is what makes a
    crafted request unable to cross teams.

    An owner belongs to no team, so one is resolved for them: whatever they last
    chose in this session, or the firm's first team. It used to be an error
    unless they named one, which meant the person who owns the firm was locked
    out of every client and case the moment a second team existed — while
    advisors kept working, because that endpoint handles owners separately. A
    confusing half-broken app rather than a clear refusal.
    """
    from fastapi import HTTPException
    from app.services import auth as _auth
    if not user.is_owner:
        return user.team_id
    team = requested or _auth.resolve_team(user)
    if not team:
        raise HTTPException(400, "no teams exist yet — create one first")
    return team



from app.storage.repositories import ExtractionRepo, CaseRepo, CCMRepo
from app.storage import paths
from app.services.render_layer import render
from app.services.extraction import run_extraction
from app.core.config import DEFAULT_EXTRACTION_MODEL, DEFAULT_FIRM
from app.services import task_models as _tm
from app.services import telemetry
from app.services import cancel
import time as _time


def _kit_stamp(kit: str) -> dict:
    """Which kit produced this record. Goes onto every artefact.

    "WHICH KIT WROTE THIS ADVICE" IS THE FIRST QUESTION IN A COMPLIANCE REVIEW.
    Kits can now change without an app redeploy, so the version has to be
    written onto the record at the moment it is produced — inferring it later is
    guesswork, and ASIC will not accept a guess.

    NEVER RAISES. A stamp is metadata about a run, and failing to read it must
    not be able to discard the run itself. An unavailable version is recorded as
    unknown, which is honest and still tells a reviewer that the record predates
    a working stamp rather than implying a version it cannot vouch for.
    """
    try:
        from app.services import kit_client
        meta = kit_client.kit_meta(kit)
        return {"kit": kit,
                "kit_version": meta.get("version"),
                "kit_sha256": meta.get("sha256"),
                "kit_source": meta.get("source")}
    except Exception as exc:                        # noqa: BLE001
        return {"kit": kit, "kit_version": None, "kit_error": str(exc)[:200]}

extraction_router = APIRouter(prefix="/api", tags=["extraction"])

# erepo is built per request from the session's team — see _team_of.
# crepo is built per request from the session's team — see _team_of.

# One prepare per case at a time. Conversion is serialised on the COM thread
# anyway, but without this a second request would wipe the output directory out
# from under the first one mid-batch.
_PREPARING: set[tuple[str, str]] = set()
# ccmrepo is built per request from the session's team — see _team_of.

SELECTION_FILE = "doc_selection.json"
MANIFEST_FILE = "render_manifest.json"

NOTHING_SELECTED = (
    "No documents are selected for this case. Tick at least one prepared "
    "document before running extraction."
)


def _selection_path(team_id: str, client_id: str, case_id: str) -> Path:
    return paths.case_dir(DEFAULT_FIRM, team_id, client_id, case_id) / SELECTION_FILE


def _manifest_path(team_id: str, client_id: str, case_id: str) -> Path:
    return paths.case_dir(DEFAULT_FIRM, team_id, client_id, case_id) / MANIFEST_FILE


def _read_selection(team_id: str, client_id: str, case_id: str) -> list[str] | None:
    """The ticked ids, or None when this case has no selection at all.

    None is NOT the empty list. None means nothing was ever chosen (a legacy
    case) and everything ships; [] means everything was deliberately unticked
    and nothing ships.
    """
    from app.storage import disk
    data = disk.read_json(_selection_path(team_id, client_id, case_id))
    if not isinstance(data, dict) or not isinstance(data.get("selected"), list):
        return None
    return [str(i) for i in data["selected"]]


def _write_selection(team_id: str, client_id: str, case_id: str, selected: list[str]) -> None:
    from app.storage import disk
    from datetime import datetime, timezone
    disk.write_json(_selection_path(team_id, client_id, case_id), {
        "selected": selected,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })


def _selectable_ids(manifest: dict | None) -> list[str]:
    """Ids a manifest offers for selection, in manifest order. A row that was
    skipped (duplicate, unsupported) has nothing to send, so it is not one."""
    if not isinstance(manifest, dict):
        return []
    out = []
    for it in manifest.get("items", []):
        if it.get("ok") and it.get("id"):
            out.append(it["id"])
    return out


def _filter_rendered(rendered, selected: list[str]):
    """Keep only the rendered files the adviser ticked. Matching is by sel_id,
    the same id the manifest row carries, so a zip holding two files of the same
    name resolves correctly."""
    keep = set(selected)
    rendered.files = [f for f in rendered.files if f.sel_id in keep]
    return rendered


def _rendered_from_prepared(team_id: str, client_id: str, case_id: str, manifest: dict | None):
    """Rebuild a RenderResult from the files prepare already produced.

    Extraction used to render everything a second time, which meant the adviser
    approved one set of files and the model was handed another set produced
    moments later. Reading the prepared files closes that gap: what was
    previewed is what is sent.

    Returns None whenever the prepared set cannot be trusted — no directory (a
    case prepared before these were kept), or a manifest row whose file is
    missing. The caller then renders fresh, so a missing file degrades to the
    old behaviour instead of silently sending fewer documents than were ticked.
    """
    from app.services.render_layer import RenderResult, RenderedFile

    if not isinstance(manifest, dict):
        return None
    prepared = paths.case_prepared(DEFAULT_FIRM, team_id, client_id, case_id)
    if not prepared.is_dir():
        return None

    res = RenderResult(
        manifest=manifest.get("items", []),
        skipped=manifest.get("skipped", []),
        notes=manifest.get("notes", []),
        source_count=manifest.get("source_count", 0),
        archive_count=manifest.get("archive_count", 0),
    )
    for it in manifest.get("items", []):
        if not it.get("ok") or not it.get("rendered"):
            continue
        p = prepared / it["rendered"]
        if not p.exists():
            return None
        res.files.append(RenderedFile(
            name=it["rendered"], path=p, kind=it.get("kind", "text"),
            note=it.get("note", ""), origin=it.get("origin", ""),
            sel_id=it.get("id", ""),
        ))
    return res if res.files else None


def _prepared_file(team_id: str, client_id: str, case_id: str, item_id: str) -> tuple[Path, dict]:
    """Resolve a manifest id to the file on disk, or raise.

    The id is looked up IN THE MANIFEST and the filename is read from the row
    found there — the client's string never becomes part of a path. Anything
    else would let a crafted id walk out of the case folder and read arbitrary
    files off the server.
    """
    from app.storage import disk
    manifest = disk.read_json(_manifest_path(team_id, client_id, case_id))
    if not isinstance(manifest, dict):
        raise HTTPException(404, "nothing prepared for this case")
    row = next((it for it in manifest.get("items", [])
                if it.get("id") == item_id and it.get("ok") and it.get("rendered")), None)
    if row is None:
        raise HTTPException(404, "no prepared document with that id")

    prepared = paths.case_prepared(DEFAULT_FIRM, team_id, client_id, case_id).resolve()
    target = (prepared / Path(row["rendered"]).name).resolve()
    if target.parent != prepared or not target.is_file():
        raise HTTPException(404, "prepared file is no longer on disk — re-prepare the case")
    return target, row


@extraction_router.post("/clients/{client_id}/cases/{case_id}/upload")
async def upload_files(client_id: str, case_id: str, files: list[UploadFile] = File(...),
                       user=Depends(current_user), team: Optional[str] = None):
    """Save raw uploads to the case's uploads dir. Accepts multiple files / zips.

    MISSED BY THE TEAMS MIGRATION. This route referenced `team_id` while taking
    no session, so the name resolved to nothing at all and every upload raised
    NameError -> 500. It was also unauthenticated, which is the more serious
    half: without current_user there was no session to take a team from, so
    there was nothing stopping an unsigned request writing into a case path.
    Same one-line pattern as the rest of this file — resolve once, at the top.
    """
    team_id = _team_of(user, team)
    if not CaseRepo(team_id).get(client_id, case_id):
        raise HTTPException(404, "case not found")
    up = ExtractionRepo(team_id).uploads_dir(client_id, case_id)
    saved = []
    for f in files:
        dest = up / Path(f.filename).name
        with open(dest, "wb") as out:
            shutil.copyfileobj(f.file, out)
        saved.append(dest.name)
    return {"uploaded": saved}


@extraction_router.get("/clients/{client_id}/cases/{case_id}/uploads")
def list_uploads(client_id: str, case_id: str, user=Depends(current_user), team: Optional[str] = None):
    team_id = _team_of(user, team)
    up = paths.case_uploads(DEFAULT_FIRM, team_id, client_id, case_id)
    if not up.exists():
        return {"files": []}
    return {"files": sorted(p.name for p in up.iterdir() if p.is_file())}


@extraction_router.delete("/clients/{client_id}/cases/{case_id}/uploads/{filename}")
def delete_upload(client_id: str, case_id: str, filename: str, user=Depends(current_user), team: Optional[str] = None):
    """Remove one uploaded file. The stale render manifest is cleared so the
    advisor re-prepares against the new file set."""
    team_id = _team_of(user, team)
    if not CaseRepo(team_id).get(client_id, case_id):
        raise HTTPException(404, "case not found")
    up = paths.case_uploads(DEFAULT_FIRM, team_id, client_id, case_id)
    # guard against path traversal — only operate on a bare filename in this dir
    target = up / Path(filename).name
    if not target.exists() or not target.is_file():
        raise HTTPException(404, "file not found")
    target.unlink()
    _clear_manifest(team_id, client_id, case_id)
    return {"ok": True, "deleted": target.name}


@extraction_router.delete("/clients/{client_id}/cases/{case_id}/uploads")
def clear_uploads(client_id: str, case_id: str, user=Depends(current_user), team: Optional[str] = None):
    """Remove ALL uploaded files for the case and clear the render manifest.
    Lets the advisor start the document set over."""
    team_id = _team_of(user, team)
    if not CaseRepo(team_id).get(client_id, case_id):
        raise HTTPException(404, "case not found")
    up = paths.case_uploads(DEFAULT_FIRM, team_id, client_id, case_id)
    removed = 0
    if up.exists():
        for p in up.iterdir():
            if p.is_file():
                p.unlink()
                removed += 1
    _clear_manifest(team_id, client_id, case_id)
    return {"ok": True, "removed": removed}


def _clear_manifest(team_id: str, client_id: str, case_id: str) -> None:
    """The manifest, the selection and the prepared files go together. A tick
    points at an id in a manifest, and a manifest row points at a rendered file;
    once the uploads change all three describe a file set that no longer exists."""
    mpath = _manifest_path(team_id, client_id, case_id)
    if mpath.exists():
        mpath.unlink()
    spath = _selection_path(team_id, client_id, case_id)
    if spath.exists():
        spath.unlink()
    _safe_rmtree(str(paths.case_prepared(DEFAULT_FIRM, team_id, client_id, case_id)))


def _safe_rmtree(path: str) -> None:
    """Delete a temp tree without ever raising. On Windows a file handle may
    linger briefly after a reader closes (antivirus, indexer, or a slow release),
    so we retry a few times, then give up silently — a leftover temp folder is
    harmless (the OS clears %TEMP%), whereas raising here would 500 the request."""
    import shutil as _sh
    import time as _t
    import stat as _stat

    def _on_error(func, p, exc_info):
        try:
            os.chmod(p, _stat.S_IWRITE)
            func(p)
        except Exception:
            pass

    for _ in range(5):
        try:
            _sh.rmtree(path, onerror=_on_error)
            return
        except Exception:
            _t.sleep(0.3)
    # final best-effort, swallow anything left
    _sh.rmtree(path, ignore_errors=True)


@extraction_router.post("/clients/{client_id}/cases/{case_id}/prepare")
def prepare(client_id: str, case_id: str, user=Depends(current_user), team: Optional[str] = None):
    """Render the uploaded files (no model call) and KEEP the output, returning a
    manifest: how many source files the zip(s) held, what each converted to
    (PDF / markdown / passthrough), and what junk/dupes were dropped.

    The rendered files are kept rather than thrown away, which is what lets the
    adviser open one and see what the model will be handed — a manifest row can
    say "summary.txt → PDF", but only the file itself answers WHICH summary it
    is. Extraction then reads these same files, so what was previewed is exactly
    what is sent, and nothing is rendered twice.
    """
    team_id = _team_of(user, team)
    up, prepared = _prepare_dirs(team_id, client_id, case_id)
    return _finish_prepare(team_id, client_id, case_id, render(up, prepared))


def _prepare_dirs(team_id: str, client_id: str, case_id: str):
    """Validate the case, wipe the previous output, return (uploads, prepared).

    Wiping first is load-bearing: leftovers from an earlier prepare still occupy
    output names, so the render layer's collision suffixing would push this
    run's files to summary__2.pdf against files that no longer belong.
    """
    if not CaseRepo(team_id).get(client_id, case_id):
        raise HTTPException(404, "case not found")
    up = paths.case_uploads(DEFAULT_FIRM, team_id, client_id, case_id)
    if not up.exists() or not any(up.iterdir()):
        raise HTTPException(400, "no uploaded documents to prepare")
    prepared = paths.case_prepared(DEFAULT_FIRM, team_id, client_id, case_id)
    _safe_rmtree(str(prepared))
    prepared.mkdir(parents=True, exist_ok=True)
    return up, prepared


def _finish_prepare(team_id: str, client_id: str, case_id: str, rendered) -> dict:
    """Build, reconcile and persist the manifest. Shared by both prepare paths."""
    manifest = {
        "source_count": rendered.source_count,
        "archive_count": rendered.archive_count,
        "rendered_count": len(rendered.files),
        "items": rendered.manifest,
        "skipped": rendered.skipped,
        "notes": rendered.notes,
    }

    # This manifest carries ids, so the UI can offer selection against it.
    manifest["selection_supported"] = True

    # Ticks survive a re-prepare where the document survives it. Anything newly
    # found stays unticked — a document the adviser has never seen is never sent
    # on their behalf.
    previous = _read_selection(team_id, client_id, case_id)
    valid = set(_selectable_ids(manifest))
    kept = [i for i in (previous or []) if i in valid]
    _write_selection(team_id, client_id, case_id, kept)
    manifest["selected"] = kept

    # persist alongside the case so it survives reload
    from app.storage import disk
    disk.write_json(_manifest_path(team_id, client_id, case_id), manifest)
    return manifest


@extraction_router.get("/clients/{client_id}/cases/{case_id}/prepare/stream")
def prepare_stream(client_id: str, case_id: str, user=Depends(current_user), team: Optional[str] = None):
    """Prepare the documents, reporting each file as it is converted.

    A GET consumed by EventSource, and therefore a GET WITH SIDE EFFECTS — the
    request is the work. EventSource auto-reconnects when a response ends and
    re-issues the GET, which on this endpoint would silently start a second
    conversion of the whole pack. `retry` set to a day switches that off at the
    protocol level so it cannot happen however the client behaves, and the run
    is guarded per case so a reconnect that slips through attaches to nothing.

    Conversion happens on the COM worker thread; this generator only relays what
    that thread reports, so the queue drains at its own pace and the browser
    sees each document land.
    """
    team_id = _team_of(user, team)
    import json as _json
    import queue as _queue
    import threading as _threading

    up, prepared = _prepare_dirs(team_id, client_id, case_id)

    key = (client_id, case_id)
    if key in _PREPARING:
        def busy():
            yield "retry: 86400000\n\n"
            yield f"data: {_json.dumps({'type': 'error', 'error': 'This case is already being prepared.'})}\n\n"
            yield f"data: {_json.dumps({'type': 'end'})}\n\n"
        return StreamingResponse(busy(), media_type="text/event-stream")

    def gen():
        yield "retry: 86400000\n\n"
        _PREPARING.add(key)
        events: "_queue.Queue[dict | None]" = _queue.Queue()
        box = {}
        started = _time.time()
        _seen: dict = {}

        def work():
            try:
                box["result"] = render(up, prepared, on_event=events.put)
            except Exception as exc:              # noqa: BLE001
                box["error"] = str(exc)
            finally:
                events.put(None)                  # the only terminator

        worker = _threading.Thread(target=work, name="prepare", daemon=True)
        worker.start()
        try:
            while True:
                ev = events.get()
                if ev is None:
                    break
                yield f"data: {_json.dumps(ev)}\n\n"
            worker.join(timeout=30)
            if "error" in box:
                _seen.update(ok=False, error=box["error"])
                yield f"data: {_json.dumps({'type': 'error', 'error': box['error']})}\n\n"
            else:
                manifest = _finish_prepare(team_id, client_id, case_id, box["result"])
                _seen.update(ok=True)
                yield f"data: {_json.dumps({'type': 'complete', 'manifest': manifest})}\n\n"
        finally:
            _PREPARING.discard(key)
            # DOCUMENT CONVERSION IS THE MOST LIKELY THING TO FAIL ON A FIRM'S
            # MACHINE — it depends on their Office install, and the COM path has
            # never run outside a developer's Windows. It reported nothing, so a
            # firm whose PowerPoint conversion is broken looked identical to one
            # that never prepared a document. No tokens and no model here; what
            # matters is whether it worked and how long it took.
            telemetry.record(
                "prepare.run",
                team_id=team_id, user_id=user.user_id, role=user.role,
                ms=int((_time.time() - started) * 1000),
                ok=_seen.get("ok", False),
                error=_seen.get("error") if _seen else
                      "the stream ended before preparation finished",
            )
            yield f"data: {_json.dumps({'type': 'end'})}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })


@extraction_router.get("/clients/{client_id}/cases/{case_id}/prepare")
def get_prepared(client_id: str, case_id: str, user=Depends(current_user), team: Optional[str] = None):
    team_id = _team_of(user, team)
    from app.storage import disk
    m = disk.read_json(_manifest_path(team_id, client_id, case_id))
    if not m:
        return {"source_count": 0, "items": [], "selection_supported": False, "selected": []}
    # A manifest written before ids existed cannot be ticked against. Say so
    # plainly rather than rebuilding it — the case keeps working exactly as it
    # did, and re-preparing is the adviser's call, not ours.
    m["selection_supported"] = bool(_selectable_ids(m))
    m["selected"] = _read_selection(team_id, client_id, case_id) or []
    return m


class SelectionBody(BaseModel):
    selected: list[str]


@extraction_router.get("/clients/{client_id}/cases/{case_id}/preview")
def preview_prepared(client_id: str, case_id: str, id: str, user=Depends(current_user), team: Optional[str] = None):
    """Stream one prepared document — the rendered form, byte for byte what the
    model will be handed.

    This is what makes selection answerable. Two files named summary.txt from
    different folders in a zip are, by the render layer's own content hashing,
    guaranteed to differ (identical ones are collapsed into a single row). The
    manifest can say both were prepared; it cannot say which one holds 2024.
    Opening it can.
    """
    team_id = _team_of(user, team)
    from fastapi.responses import FileResponse
    import mimetypes

    if not CaseRepo(team_id).get(client_id, case_id):
        raise HTTPException(404, "case not found")
    target, row = _prepared_file(team_id, client_id, case_id, id)

    # Every prepared file is a PDF, so the preview is always a PDF — served
    # inline so the browser's own viewer renders it in the panel rather than
    # downloading it. The guess_type fallback stays for the one case it still
    # covers: a manifest written before the PDF-only render layer.
    media = "application/pdf" if target.suffix.lower() == ".pdf" else (
        mimetypes.guess_type(target.name)[0] or "application/octet-stream")

    return FileResponse(
        target, media_type=media,
        headers={"Content-Disposition": f'inline; filename="{target.name}"'},
    )


@extraction_router.put("/clients/{client_id}/cases/{case_id}/selection")
def save_selection(client_id: str, case_id: str, body: SelectionBody, user=Depends(current_user), team: Optional[str] = None):
    """Store which prepared documents this case will send. Ids are validated
    against the current manifest, so a stale tab cannot revive a document that
    a re-prepare has since dropped."""
    team_id = _team_of(user, team)
    if not CaseRepo(team_id).get(client_id, case_id):
        raise HTTPException(404, "case not found")
    from app.storage import disk
    manifest = disk.read_json(_manifest_path(team_id, client_id, case_id))
    valid = set(_selectable_ids(manifest))
    if not valid:
        raise HTTPException(400, "no prepared documents to select — prepare the case first")
    kept = [i for i in dict.fromkeys(body.selected) if i in valid]
    dropped = [i for i in body.selected if i not in valid]
    _write_selection(team_id, client_id, case_id, kept)
    return {"ok": True, "selected": kept, "count": len(kept),
            "available": len(valid), "ignored": dropped}


@extraction_router.get("/clients/{client_id}/cases/{case_id}/selection")
def get_selection(client_id: str, case_id: str, user=Depends(current_user), team: Optional[str] = None):
    team_id = _team_of(user, team)
    from app.storage import disk
    manifest = disk.read_json(_manifest_path(team_id, client_id, case_id))
    selected = _read_selection(team_id, client_id, case_id)
    available = _selectable_ids(manifest)
    return {
        "selected": selected or [],
        "available": available,
        # False for a case prepared before selection existed: it sends everything
        "selection_supported": bool(available),
        "sends_everything": selected is None,
    }


@extraction_router.post("/clients/{client_id}/cases/{case_id}/extract")
def extract(client_id: str, case_id: str, model_id: str = Form(None),
            reasoning_effort: str | None = Form(None),
            user=Depends(current_user), team: Optional[str] = None):
    """Render uploads, run the comprehension model, store draft CCM + token usage.

    Also missed by the teams migration: took no session, referenced `team_id`,
    and so raised NameError -> 500 on every call. See upload_files above.
    """
    team_id = _team_of(user, team)
    started = _time.time()
    case = CaseRepo(team_id).get(client_id, case_id)
    if not case:
        raise HTTPException(404, "case not found")

    up = paths.case_uploads(DEFAULT_FIRM, team_id, client_id, case_id)
    if not up.exists() or not any(up.iterdir()):
        raise HTTPException(400, "no uploaded documents to extract")

    selected = _read_selection(team_id, client_id, case_id)
    if selected is not None and not selected:
        raise HTTPException(400, NOTHING_SELECTED)

    CaseRepo(team_id).update(client_id, case_id, {"status": "extracting"})

    # Read what prepare produced. Falling back to a fresh render keeps a case
    # that predates the kept files working exactly as it did.
    from app.storage import disk
    rendered = _rendered_from_prepared(team_id, 
        client_id, case_id, disk.read_json(_manifest_path(team_id, client_id, case_id)))
    tmp = tempfile.mkdtemp() if rendered is None else None
    try:
        if rendered is None:
            rendered = render(up, Path(tmp))
        if selected is not None:
            rendered = _filter_rendered(rendered, selected)
            if not rendered.files:
                CaseRepo(team_id).update(client_id, case_id, {"status": "created"})
                raise HTTPException(
                    400, "the selected documents are no longer present — re-prepare the case")
        # ASSIGNED, NOT SUBMITTED. Whatever the browser sent is ignored: the
        # model and the reasoning effort are decided on the control panel. The
        # form fields are still accepted so an older cached page does not 422,
        # but their values go nowhere.
        model_id = _tm.model_for(_tm.EXTRACTION, DEFAULT_EXTRACTION_MODEL)
        reasoning_effort = _tm.effort_for(_tm.EXTRACTION)
        outcome = run_extraction(rendered, model_id=model_id,
                                 reasoning_effort=reasoning_effort)
    finally:
        if tmp:
            _safe_rmtree(tmp)

    stamp = _kit_stamp("comprehension")
    record = {
        "ok": outcome.ok,
        "model_id": outcome.model_id,
        "tokens_in": outcome.tokens_in,
        "tokens_out": outcome.tokens_out,
        "error": outcome.error,
        "render_notes": outcome.render_notes,
        "files_read": outcome.files_read,
        "draft_ccm": outcome.ccm,
        "raw_text": outcome.raw_text if not outcome.ok else "",
        # Which kit read these documents. The comprehension pass must never see
        # advice knowledge, so recording WHICH comprehension kit ran is also how
        # that separation stays auditable rather than merely intended.
        **stamp,
    }
    ExtractionRepo(team_id).save_result(client_id, case_id, record)

    # Usage goes to the control plane: counts and opaque ids, never a file name,
    # never document text. Extraction is one of the two most expensive
    # operations in the product and reported nothing until now, so every token
    # total on the dashboard was understated by roughly the cost of the work
    # that matters most.
    telemetry.record(
        "extraction.run",
        team_id=team_id, user_id=user.user_id, role=user.role,
        model=outcome.model_id,
        tokens_in=outcome.tokens_in, tokens_out=outcome.tokens_out,
        # REPORTED NOW. These were omitted, so extraction showed zero reasoning
        # and zero cached on every screen and every bill.
        reasoning_tokens=outcome.reasoning_tokens,
        cached_tokens=outcome.cached_tokens,
        ms=int((_time.time() - started) * 1000),
        ok=outcome.ok, error=outcome.error,
        kit_version=stamp.get("kit_version"),
    )

    if not outcome.ok:
        CaseRepo(team_id).update(client_id, case_id, {"status": "created"})

    return {
        "ok": outcome.ok,
        "model_id": outcome.model_id,
        "tokens_in": outcome.tokens_in,
        "tokens_out": outcome.tokens_out,
        "files_read": outcome.files_read,
        "render_notes": outcome.render_notes,
        "error": outcome.error,
        "has_draft": outcome.ccm is not None,
    }


@extraction_router.get("/clients/{client_id}/cases/{case_id}/extract-stream")
def extract_stream(client_id: str, case_id: str, model_id: str = None,
                   reasoning_effort: str | None = None, run_id: str | None = None,
                   user=Depends(current_user), team: Optional[str] = None):
    """Server-Sent Events stream of the extraction. Renders uploads, streams the
    model's output live to the browser, then persists the draft CCM + tokens.
    Uses GET so the browser's EventSource can consume it."""
    team_id = _team_of(user, team)
    from fastapi.responses import StreamingResponse
    from app.services.extraction import stream_extraction
    import json as _json

    case = CaseRepo(team_id).get(client_id, case_id)
    if not case:
        raise HTTPException(404, "case not found")
    up = paths.case_uploads(DEFAULT_FIRM, team_id, client_id, case_id)
    if not up.exists() or not any(up.iterdir()):
        raise HTTPException(400, "no uploaded documents to extract")

    # Checked before the stream opens so the browser gets a real 400 it can show,
    # rather than a connection that opens and immediately reports an error event.
    selected = _read_selection(team_id, client_id, case_id)
    if selected is not None and not selected:
        raise HTTPException(400, NOTHING_SELECTED)

    def event_gen():
        # Outcome collected as the stream runs and reported ONCE from the
        # finally below, mirroring the pattern in readiness.py. It matters here:
        # a browser that closes the tab mid-extraction still cost the firm every
        # token spent up to that point, and an unreported expensive run is
        # exactly the gap that made the dashboard's totals fiction.
        _seen: dict = {}
        started = _time.time()
        token = cancel.begin(run_id, user.user_id, "Extraction")
        stamp = _kit_stamp("comprehension")
        CaseRepo(team_id).update(client_id, case_id, {"status": "extracting"})
        yield _sse({"type": "status", "stage": "preparing", "message": "Preparing documents…"})

        import tempfile
        from app.storage import disk
        rendered = _rendered_from_prepared(team_id, 
            client_id, case_id, disk.read_json(_manifest_path(team_id, client_id, case_id)))
        tmp = tempfile.mkdtemp() if rendered is None else None
        try:
            if rendered is None:
                rendered = render(up, Path(tmp))
            if selected is not None:
                rendered = _filter_rendered(rendered, selected)
                if not rendered.files:
                    CaseRepo(team_id).update(client_id, case_id, {"status": "created"})
                    _seen.update(ok=False, error="selected documents missing")
                    yield _sse({"type": "error",
                                "error": "The selected documents are no longer present — "
                                         "re-prepare the case."})
                    return
            # ASSIGNED HERE TOO. The streaming route takes its model as a query
            # parameter, which is even easier to edit than a form field.
            model_id = _tm.model_for(_tm.EXTRACTION, DEFAULT_EXTRACTION_MODEL)
            reasoning_effort = _tm.effort_for(_tm.EXTRACTION)
            final = None
            for ev in stream_extraction(rendered, model_id=model_id,
                                        reasoning_effort=reasoning_effort):
                # Between chunks — the only point the loop is not blocked
                # inside the provider call. The case goes back to its previous
                # status so a stopped extraction does not leave it stuck
                # reading "extracting" forever.
                if token is not None and token.cancelled():
                    CaseRepo(team_id).update(client_id, case_id, {"status": "created"})
                    _seen.update(ok=False, error="cancelled",
                                 tokens_in=(final or {}).get("tokens_in", 0),
                                 tokens_out=(final or {}).get("tokens_out", 0))
                    yield _sse({"type": "cancelled"})
                    return
                if ev["type"] == "complete":
                    final = ev
                yield _sse(ev)

            # persist the outcome (same shape as the non-streaming path)
            if final and final.get("ok"):
                record = {"ok": True, "model_id": final["model_id"],
                          "tokens_in": final["tokens_in"], "tokens_out": final["tokens_out"],
                          "error": None, "render_notes": final.get("render_notes", []),
                          "files_read": final["files_read"], "draft_ccm": final["ccm"],
                          "raw_text": "", **stamp}
                ExtractionRepo(team_id).save_result(client_id, case_id, record)
                _seen.update(ok=True, model=final["model_id"],
                             tokens_in=final["tokens_in"], tokens_out=final["tokens_out"])
            else:
                err = (final or {}).get("error", "extraction failed")
                record = {"ok": False, "model_id": model_id, "tokens_in": (final or {}).get("tokens_in", 0),
                          "tokens_out": (final or {}).get("tokens_out", 0), "error": err,
                          "render_notes": [], "files_read": [f.name for f in rendered.files],
                          "draft_ccm": None, "raw_text": (final or {}).get("raw_text", ""),
                          **stamp}
                ExtractionRepo(team_id).save_result(client_id, case_id, record)
                CaseRepo(team_id).update(client_id, case_id, {"status": "created"})
                _seen.update(ok=False, error=err, model=model_id,
                             tokens_in=(final or {}).get("tokens_in", 0),
                             tokens_out=(final or {}).get("tokens_out", 0))
        finally:
            # Only a fallback render made a temp dir; the prepared files are
            # the case's own and must survive the request.
            if tmp:
                _safe_rmtree(tmp)
            cancel.end(run_id)
            # Exactly once per generator, on every exit path — completion,
            # error, or the client hanging up. record() never raises and never
            # blocks, so it is safe in a finally.
            telemetry.record(
                "extraction.run",
                team_id=team_id, user_id=user.user_id, role=user.role,
                model=_seen.get("model", model_id),
                tokens_in=_seen.get("tokens_in", 0),
                tokens_out=_seen.get("tokens_out", 0),
                ms=int((_time.time() - started) * 1000),
                ok=_seen.get("ok", False),
                # An empty _seen means the generator was closed before any
                # terminal branch ran, which is a disconnect rather than a
                # failure of the model. Worth telling apart on the dashboard.
                error=_seen.get("error") if _seen else
                      "the stream ended before the extraction finished",
                kit_version=stamp.get("kit_version"),
            )

    return StreamingResponse(event_gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _sse(obj) -> str:
    import json as _json
    return f"data: {_json.dumps(obj)}\n\n"


@extraction_router.get("/clients/{client_id}/cases/{case_id}/extraction")
def get_extraction(client_id: str, case_id: str, user=Depends(current_user), team: Optional[str] = None):
    team_id = _team_of(user, team)
    rec = ExtractionRepo(team_id).get_result(client_id, case_id)
    if not rec:
        return {"exists": False}
    return {"exists": True, **rec}


@extraction_router.get("/clients/{client_id}/cases/{case_id}/verify-source")
def verify_source(client_id: str, case_id: str, user=Depends(current_user), team: Optional[str] = None):
    """What the Verify UI loads: the current CCM if one exists (re-verify), else
    the draft CCM from the last extraction. Lets the advisor resume verification."""
    team_id = _team_of(user, team)
    current = CCMRepo(team_id).get_current(client_id, case_id)
    if current is not None:
        return {"source": "ccm", "version": CCMRepo(team_id).get_version(client_id, case_id), "ccm": current}
    rec = ExtractionRepo(team_id).get_result(client_id, case_id)
    if rec and rec.get("draft_ccm"):
        return {"source": "draft", "version": 0, "ccm": rec["draft_ccm"]}
    return {"source": "none", "version": 0, "ccm": None}
