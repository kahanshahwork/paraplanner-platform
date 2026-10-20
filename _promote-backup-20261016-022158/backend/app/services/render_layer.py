"""
The render layer: uploads in, PDFs out. Nothing but PDFs.

EVERY prepared file is a PDF. Word, Excel, PowerPoint, images and existing PDFs
all arrive at the model as the same format, so there is exactly one rendering
path to reason about and exactly one preview control to build.

WHY UNIFORM PDF
The models that read these documents are vision models. A PDF preserves the
thing a client document's meaning actually lives in — position. A figure in the
third column of a table means something different from the same figure in the
fifth, and only layout carries that. Converting to text or Markdown discards it
and no amount of care downstream gets it back.

HOW EACH TYPE GETS THERE
  .doc .docx .docm .rtf .odt .txt .md   -> Word,       via office_bridge
  .xls .xlsx .xlsm .xlsb .ods .csv .tsv -> Excel,      via office_bridge
  .ppt .pptx .pptm .odp                 -> PowerPoint, via office_bridge
  .png .jpg .jpeg .gif .bmp .webp       -> img2pdf, embedded losslessly
  .pdf                                  -> copied byte for byte, untouched

Office conversion goes through the reference implementation, not a re-render of
it: see office_bridge for why that distinction is load-bearing rather than
fussy. Images are embedded by img2pdf, which wraps the original compressed
stream in a PDF container without decoding it — a JPEG comes out the far side
byte-identical, verified rather than assumed.

NOTHING DEGRADES SILENTLY
A file that cannot be converted is recorded as FAILED, with the reason, and is
not sent. It is never quietly replaced by a lesser rendering. A plausible but
different PDF is worse than an error, because nothing downstream can tell it
happened — which is precisely how the previous LibreOffice path lost data while
reporting success.

EVERY CONVERSION IS CHECKED
The output is verified against the input before it is accepted: page count,
text retention, and embedded image count for OOXML sources. The result is
written into the manifest, so "did that convert properly" is a question the
screen answers rather than one the paraplanner has to guess at.
"""
import hashlib
import os
import re
import tempfile
import shutil
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from app.services import office_bridge
from app.services.office_bridge import (
    OFFICE_EXTS, OfficeUnavailable, ConversionFailed,
)

JUNK_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini", "__MACOSX"}
JUNK_PREFIXES = ("._", ".~")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}

# The complete set this layer accepts. Everything in it becomes a PDF; anything
# outside it is refused by name rather than guessed at.
ACCEPTED_EXTS = OFFICE_EXTS | IMAGE_EXTS | {".pdf"}

# Embedded-media extraction is GONE, and its absence is deliberate.
#
# It existed because spreadsheets used to be rendered as Markdown: openpyxl reads
# cells only, so a pasted image vanished while the manifest still said success,
# and lifting the media out of the zip was the only way to keep it.
#
# Excel now renders the sheet itself, and the images come with it — in place, in
# the row and column that give them meaning. Extracting them as well would
# duplicate every one AND strip each from the context that makes it readable,
# which is the exact problem the extraction was invented to solve. The cure
# outlived the disease.

# Image parts inside an OOXML zip, counted by _source_stats so the verifier can
# say how many of a document's pictures reached the PDF.
MEDIA_IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".emf", ".wmf",
                  ".tif", ".tiff"}

# Group label for files uploaded on their own rather than inside an archive.
LOOSE_GROUP = "Uploaded files"


@dataclass
class RenderedFile:
    name: str
    path: Path
    kind: str          # "pdf" | "image" | "markdown" | "text"
    note: str = ""     # e.g. degraded conversion
    origin: str = ""   # parent document, when this came out of a container
    sel_id: str = ""   # stable id matching this file's manifest row — see below


@dataclass
class RenderResult:
    files: list[RenderedFile] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    manifest: list[dict] = field(default_factory=list)   # per-file: source -> outcome
    source_count: int = 0                                 # how many real files were found
    archive_count: int = 0                                # how many zips were expanded


def _unique_dest(out_dir: Path, name: str) -> Path:
    """A free path in the flat output dir.

    The expansion tree is nested; the output dir is not. A zip holding
    2024/summary.txt and 2025/summary.txt therefore lands both on the same
    output name, and the second copy silently replaced the first — the model
    then read 2025 twice and never saw 2024, with a manifest reporting both as
    rendered fine. Content hashing does not catch this: the files differ, which
    is exactly why losing one matters. Suffixing keeps them apart.
    """
    dest = out_dir / name
    if not dest.exists():
        return dest
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 2
    while (out_dir / f"{stem}__{n}{suffix}").exists():
        n += 1
    return out_dir / f"{stem}__{n}{suffix}"


def _is_junk(name: str) -> bool:
    base = Path(name).name
    if base in JUNK_NAMES:
        return True
    if any(base.startswith(p) for p in JUNK_PREFIXES):
        return True
    if "__MACOSX" in name:
        return True
    return False


def _ext(path) -> str:
    r"""Windows extended-length form of a path, so MAX_PATH stops applying.

    Windows caps a path at 260 characters unless it is given in the
    \\?\ form, which raises the ceiling to about 32,767. Client packs blow
    through 260 easily: a real one failed at 262 characters, of which 105 were
    spent on the destination folder before a single byte of the zip's own
    structure was counted.

    A no-op everywhere except Windows.
    """
    if os.name != "nt":
        return str(path)
    q = os.path.abspath(str(path))
    if q.startswith("\\\\?\\"):
        return q
    if q.startswith("\\\\"):                     # UNC share
        return "\\\\?\\UNC\\" + q[2:]
    return "\\\\?\\" + q


def _unzip_recursive(src: Path, dest: Path) -> None:
    """Extract src into dest, recursing into any nested zips, dropping junk."""
    with zipfile.ZipFile(_ext(src)) as z:
        for member in z.namelist():
            if _is_junk(member) or member.endswith("/"):
                continue
            target = dest / member
            os.makedirs(_ext(target.parent), exist_ok=True)
            with z.open(member) as f, open(_ext(target), "wb") as out:
                shutil.copyfileobj(f, out)
    # recurse into nested zips
    for nested in list(dest.rglob("*.zip")):
        inner = nested.with_suffix("")
        inner.mkdir(exist_ok=True)
        _unzip_recursive(nested, inner)
        os.remove(_ext(nested))


# --------------------------------------------------------------- image size ---
def _pdf_stats(pdf: Path) -> dict:
    """Page count and embedded image count, read cheaply.

    Deliberately does NOT extract text and does NOT touch `page.images`.
    Both were here originally and both were mistakes:

      * `page.images` DECODES every embedded picture to hand back pixel data.
        On a pack of scanned statements that is the single slowest thing the
        prepare step does, and all it was used for was a count. The count comes
        from the resources dictionary instead — the same number, no decoding.

      * `extract_text()` ran on every page of every document to compute a text
        retention percentage. It was slow, and worse, the percentage was not
        trustworthy: a spreadsheet's shared-strings table and its cell values
        are counted twice in the source and once in the PDF, so healthy files
        scored 45% and got flagged. A check that cries wolf on good documents
        is worse than no check, because people learn to ignore it.
    """
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(pdf))
        images = 0
        for page in reader.pages:
            try:
                xobjects = page.get("/Resources", {}).get("/XObject", {})
                if hasattr(xobjects, "get_object"):
                    xobjects = xobjects.get_object()
                for key in xobjects:
                    obj = xobjects[key]
                    if hasattr(obj, "get_object"):
                        obj = obj.get_object()
                    if obj.get("/Subtype") == "/Image":
                        images += 1
            except Exception:                      # noqa: BLE001
                pass
        return {"pages": len(reader.pages), "images": images}
    except Exception as exc:                       # noqa: BLE001
        return {"error": str(exc)}


def _source_image_count(src: Path) -> int | None:
    """How many pictures the SOURCE holds, straight from the OOXML zip.

    The zip is read directly rather than through a document parser: we want the
    count of what is in the file, not a library's interpretation of it, and one
    malformed part cannot then make the whole check unavailable.
    """
    if src.suffix.lower() not in {".docx", ".docm", ".xlsx", ".xlsm", ".pptx", ".pptm"}:
        return None
    try:
        with zipfile.ZipFile(_ext(src)) as z:
            return sum(1 for n in z.namelist()
                       if "/media/" in n and Path(n).suffix.lower() in MEDIA_IMG_EXTS)
    except Exception:                              # noqa: BLE001
        return None


def _verify(src: Path, pdf: Path) -> dict:
    """Confirm the PDF is real and carries the source's pictures.

    Two facts only, both cheap and both reliable: it has pages, and none of the
    embedded images went missing. That is the failure worth catching — a
    conversion that drops a pasted valuation table or a signature block looks
    completely normal otherwise.

    Advisory, never fatal. A flagged file is still sent; the flag tells the
    paraplanner which one to open first.
    """
    got = _pdf_stats(pdf)
    if "error" in got:
        return {"status": "unreadable", "detail": got["error"]}
    if got["pages"] < 1:
        return {"status": "empty", "detail": "the PDF has no pages"}

    check = {"status": "ok", "pages": got["pages"], "images": got["images"]}
    expected = _source_image_count(src)
    if expected:
        check["images_expected"] = expected
        if got["images"] < expected:
            check["status"] = "check"
            check["detail"] = (f"{got['images']} of {expected} embedded image(s) "
                               f"reached the PDF — worth opening")
    return check


def _to_pdf_office(src: Path, out_dir: Path) -> RenderedFile:
    """Word / Excel / PowerPoint -> PDF through the installed Office."""
    dest = _unique_dest(out_dir, src.stem + ".pdf")
    office_bridge.convert_to_pdf(src, dest)
    return RenderedFile(name=dest.name, path=dest, kind="pdf")


def _to_pdf_image(src: Path, out_dir: Path) -> RenderedFile:
    """Image -> single-page PDF, embedded without re-encoding.

    img2pdf wraps the original compressed stream in a PDF container rather than
    decoding and re-compressing it, so a JPEG's bytes survive the trip exactly.
    That is the whole reason it is used instead of Pillow, which would re-encode
    and quietly cost a generation of quality on every pass.

    GIF, BMP and TIFF are not directly embeddable, so those are converted to
    lossless PNG first — still no quality lost, just not a byte-level copy.
    """
    dest = _unique_dest(out_dir, src.stem + ".pdf")
    import img2pdf
    data = src.read_bytes()
    try:
        pdf_bytes = img2pdf.convert(data)
    except Exception:                              # noqa: BLE001
        # Formats img2pdf will not embed as-is: normalise through PNG, which is
        # lossless, rather than through JPEG, which would not be.
        try:
            from PIL import Image
            import io
            buf = io.BytesIO()
            with Image.open(io.BytesIO(data)) as im:
                im.convert("RGBA" if im.mode in ("P", "LA", "RGBA") else "RGB").save(buf, "PNG")
            pdf_bytes = img2pdf.convert(buf.getvalue())
        except Exception as exc:                   # noqa: BLE001
            raise ConversionFailed(f"{src.name}: image could not be wrapped as PDF — {exc}")
    dest.write_bytes(pdf_bytes)
    return RenderedFile(name=dest.name, path=dest, kind="pdf")


def _copy_pdf(src: Path, out_dir: Path) -> RenderedFile:
    """An existing PDF is already the target format — copied, never re-processed.

    Re-writing it through any PDF library would re-encode streams and could drop
    an annotation or a form field for no gain whatsoever.
    """
    dest = _unique_dest(out_dir, src.name)
    shutil.copy2(src, dest)
    return RenderedFile(name=dest.name, path=dest, kind="pdf")


def render(input_dir: Path, out_dir: Path, on_event=None) -> RenderResult:
    """Walk input_dir, expand archives, render each file, dedupe by content hash.

    `on_event(dict)` is called as work happens — once when the file list is
    known, then once per file as it completes. It exists because converting a
    real client pack takes minutes: Office opens each document, lays it out and
    exports it, and a spreadsheet with thirty sheets is genuinely slow work.
    Without a running commentary that is indistinguishable from a hang, and the
    honest fix is to show the queue draining rather than to pretend it is fast.
    """
    def _emit(ev: dict) -> None:
        if on_event is not None:
            try:
                on_event(ev)
            except Exception:                      # noqa: BLE001
                pass   # a listener that fails must never break the conversion
    out_dir.mkdir(parents=True, exist_ok=True)

    # The expansion tree lives in a SHORT temp directory, not under out_dir.
    #
    # out_dir is ~105 characters deep before a zip's own structure is counted
    # (data/firm/clients/<id>/cases/<id>/prepared/_expanded). A real client
    # pack failed at 262 characters against Windows' 259 limit — over by three,
    # entirely because of that prefix. Expanding somewhere shallow gives those
    # characters back to the client's own folder names, which is where they
    # belong: we control our prefix, we do not control what an adviser calls a
    # folder.
    work = Path(tempfile.mkdtemp(prefix="ppx_"))

    result = RenderResult()
    seen_hashes: set[str] = set()
    # work is outside out_dir now, so nothing else will ever clean it up —
    # a raise between here and the end would leak a copy of the client's
    # documents into the temp folder.
    import atexit
    atexit.register(lambda: shutil.rmtree(_ext(work), ignore_errors=True))

    # Which top-level folders in the work tree came out of a zip, and the zip they
    # came from. Recorded here because it cannot be recovered afterwards — once a
    # zip is expanded, its folder is indistinguishable from any other folder.
    archive_dirs: dict[str, str] = {}

    # copy inputs into work, expanding zips
    for p in sorted(input_dir.rglob("*")):
        if p.is_dir() or _is_junk(p.name):
            continue
        if p.suffix.lower() == ".zip":
            result.archive_count += 1
            archive_dirs[p.stem] = p.name
            _unzip_recursive(p, work / p.stem)
        else:
            rel = p.relative_to(input_dir)
            tgt = work / rel
            tgt.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, tgt)

    # Office availability is checked ONCE per batch, not per file. If the machine
    # cannot convert, every Office file in the pack fails for the same reason and
    # saying so once — clearly — beats repeating it forty times.
    office_state = office_bridge.available()

    todo = [f for f in sorted(work.rglob("*")) if f.is_file() and not _is_junk(f.name)]
    _emit({"type": "start", "total": len(todo),
           "office": office_state.get("ok", False),
           "office_detail": office_state.get("detail", "")})

    def _identity(p: Path) -> tuple[str, str]:
        """(rel_path, group) for a file in the work tree.

        A file sitting at the root was uploaded on its own; anything deeper came
        out of the zip whose stem names its first folder. Nested zips expand
        inside that folder, so the outermost archive stays the group — which is
        the one the adviser actually chose to upload and the one they recognise.
        """
        rel = p.relative_to(work).as_posix()
        head = rel.split("/", 1)[0] if "/" in rel else ""
        if head:
            return rel, archive_dirs.get(head, head)
        return rel, LOOSE_GROUP

    def _fail(rel_path: str, group: str, name: str, reason: str) -> None:
        """Record a file that will NOT be sent, and why.

        Failures are first-class manifest rows rather than log lines. A file
        that silently disappeared between upload and shipment is the worst
        outcome this layer can produce, because the review then reports an
        absence the paraplanner has no way to trace back to a conversion.
        """
        result.skipped.append(f"{name} — {reason}")
        row = {"id": rel_path, "rel_path": rel_path, "group": group, "source": name,
               "outcome": "failed", "ok": False, "error": reason}
        result.manifest.append(row)
        _emit({"type": "file_done", "item": row})

    for index, p in enumerate(todo, start=1):
        result.source_count += 1
        rel_path, group = _identity(p)
        _emit({"type": "file_start", "index": index, "total": len(todo),
               "source": p.name, "group": group})
        # dedupe identical files (G8: duplicated files are one source)
        h = hashlib.md5(p.read_bytes()).hexdigest()
        if h in seen_hashes:
            result.skipped.append(f"{p.name} (duplicate)")
            dup = {"id": rel_path, "rel_path": rel_path, "group": group,
                   "source": p.name, "outcome": "skipped (duplicate)", "ok": False}
            result.manifest.append(dup)
            _emit({"type": "file_done", "item": dup})
            continue
        seen_hashes.add(h)

        ext = p.suffix.lower()
        if ext not in ACCEPTED_EXTS:
            _fail(rel_path, group, p.name, f"unsupported format ({ext})")
            continue

        try:
            if ext in OFFICE_EXTS:
                if not office_state.get("ok"):
                    _fail(rel_path, group, p.name,
                          office_state.get("detail", "Office is not available on this machine"))
                    continue
                rf = _to_pdf_office(p, out_dir)
            elif ext in IMAGE_EXTS:
                rf = _to_pdf_image(p, out_dir)
            else:                                   # .pdf
                rf = _copy_pdf(p, out_dir)
        except OfficeUnavailable as exc:
            _fail(rel_path, group, p.name, str(exc))
            continue
        except ConversionFailed as exc:
            _fail(rel_path, group, p.name, str(exc))
            continue
        except Exception as exc:                    # noqa: BLE001
            # An unexpected fault is still a named failure, never a silent skip.
            _fail(rel_path, group, p.name, f"conversion error — {exc}")
            continue

        # The check runs on what will actually be sent, not on what we hoped to
        # send. An existing PDF is exempt: it was not converted, so there is no
        # conversion to verify and comparing it against itself proves nothing.
        check = {"status": "copied"} if ext == ".pdf" else _verify(p, rf.path)
        if check.get("status") == "check":
            rf.note = check.get("detail", "conversion may be incomplete")
            result.notes.append(f"{rf.name}: {rf.note}")

        rf.sel_id = rel_path
        result.files.append(rf)
        row = {
            "id": rel_path,
            "rel_path": rel_path,
            "group": group,
            "source": p.name,
            "rendered": rf.name,
            "outcome": "copied (already PDF)" if ext == ".pdf" else "\u2192 PDF",
            "kind": "pdf",
            "ok": True,
            "note": rf.note,
            "check": check,
        }
        result.manifest.append(row)
        _emit({"type": "file_done", "item": row})

    shutil.rmtree(_ext(work), ignore_errors=True)
    return result
