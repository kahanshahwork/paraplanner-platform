"""
The comprehension call. Assembles the message in the load-bearing order:

  system  = comprehension kit (whole, in order) — the stable cached prefix
  user    = the rendered documents (PDFs/images as multimodal parts, text inline)

Then calls the model seam (user-selected model), parses the returned JSON draft
CCM, and records in/out tokens. Nothing variable precedes the kit, so the kit
prefix caches across calls.
"""
from pathlib import Path
from dataclasses import dataclass, field
import base64
import json
import mimetypes

from app.services.comprehension_kit import comprehension_system_prompt
from app.services.render_layer import RenderResult
from app.services.model_router import router, ModelResult


@dataclass
class ExtractionOutcome:
    ok: bool
    ccm: dict | None = None
    raw_text: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    # Carried so extraction can be priced like every other task. Reasoning is
    # charged at output rates and cached input at a discount; reporting zero for
    # both made extraction look cheaper than it was.
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    model_id: str = ""
    error: str | None = None
    render_notes: list[str] = field(default_factory=list)
    files_read: list[str] = field(default_factory=list)



# ---------------------------------------------------------------------------
# The one instruction that accompanies the rendered documents.
#
# It states the PRINCIPLE and enumerates nothing. An earlier version listed the
# things to capture — "lifestyle assets: contents, cars, boat, caravan, cash",
# "residency, HECS, private cover, will, executors", named time-horizons — which
# is a list of what one fact-find template happened to contain. A list teaches by
# its boundaries as much as its contents: naming caravans while omitting trusts,
# company structures, crypto, overseas property, foreign pension transfers or a
# lapsing binding nomination tells the model which kinds of thing count. G10
# already says capture everything stated, and adds that significance ORDERS but
# never FILTERS — an enumeration filters.
#
# ONE constant, used by both the blocking and streaming paths. They previously
# carried separately-worded copies that had already drifted: the streaming path
# had dropped the parentheticals and compressed the omission-vs-invention line,
# so the same case got materially different instructions depending on which entry
# point ran it — and the UI uses the streaming one.
# ---------------------------------------------------------------------------
COMPREHENSION_INSTRUCTION = (
    "Below are all rendered documents for ONE client case. Read them and produce "
    "the single JSON client picture per the output spec.\n\n"
    "COMPLETENESS IS MANDATORY (Guard G10): transcribe every value every document "
    "states, whatever kind of value it is and whether or not it seems significant — "
    "significance orders what you record, it never filters it. Create ONE narrative "
    "for every distinct goal, reason or scope block, wherever it appears and however "
    "it is grouped; do not merge or skip any. Work through each document section by "
    "section. A stated fact with no matching parameter is a failure as serious as "
    "inventing one. Return ONLY the JSON object."
)


def _provider_of(model_id: str) -> str:
    """Provider for a model_id.

    Splitting the raw id on "/" was wrong for catalog-discovered models:
    "openrouter:openai/gpt-5.6-terra" became provider "openrouter:openai", which
    matches nothing, so every PDF silently took the fallback branch regardless of
    what the endpoint could actually accept. The qualifier before the colon is
    the provider; the rest is the upstream model name.
    """
    from app.core.config import MODEL_REGISTRY
    cfg = MODEL_REGISTRY.get(model_id)
    if cfg:
        return cfg["provider"]
    if ":" in model_id:
        return model_id.split(":", 1)[0]
    return model_id.split("/", 1)[0] if "/" in model_id else "openai"


def _file_to_parts(rf, provider: str) -> list[dict]:
    """Turn one prepared file into OpenAI-style content part(s).

    There is one branch, because the render layer now emits one format: every
    prepared file is a PDF, whatever it started as. Word, Excel, PowerPoint and
    images are all converted before they reach this function, so the shipment is
    uniform and there is no per-type behaviour left to get wrong.

    PDFs ARE NEVER RASTERISED. They carry a text layer and table structure, and
    turning those pages back into flat pictures throws both away — degrading
    exactly the material that must be read most carefully. An earlier version
    did that for every provider except one, and when the renderer was missing it
    substituted a placeholder line, so eight documents reached the model as
    eight sentences saying nothing could be rendered.

    The file part below is the OpenAI-compatible shape, which is what OpenRouter
    speaks, so there is no provider question to answer. The parameter is kept
    only because callers pass it.
    """
    data = rf.path.read_bytes()
    b64 = base64.b64encode(data).decode("ascii")
    return [{
        "type": "file",
        "file": {
            "filename": rf.name,
            "file_data": f"data:application/pdf;base64,{b64}",
        },
    }]


def run_extraction(
    rendered: RenderResult,
    model_id: str,
    max_tokens: int | None = None,
    reasoning_effort: str | None = None,
) -> ExtractionOutcome:
    if not rendered.files:
        return ExtractionOutcome(
            ok=False, error="No readable documents after rendering.",
            render_notes=rendered.notes,
        )

    # A KIT FAILURE IS AN OUTCOME, NOT AN EXCEPTION. This installation has no
    # local kits, so a lapsed licence or a brief network fault makes this fetch
    # raise KitUnavailable — which propagated out of the route as a 500 with a
    # stack trace, saved no record and reported no usage. Returned as a normal
    # failure instead: the case status is restored, the reason is stored where
    # the adviser can read it, and the attempt shows on the dashboard rather
    # than vanishing.
    try:
        system = comprehension_system_prompt()
    except Exception as exc:                        # noqa: BLE001
        return ExtractionOutcome(
            ok=False, error=f"The comprehension kit is unavailable: {exc}",
            render_notes=rendered.notes,
        )
    provider = _provider_of(model_id)

    content: list[dict] = [{"type": "text", "text": COMPREHENSION_INSTRUCTION}]
    for rf in rendered.files:
        content.extend(_file_to_parts(rf, provider))

    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": content},
    ]

    res: ModelResult = router.complete(
        model_id=model_id, reasoning_effort=reasoning_effort,
        messages=messages,
        max_tokens=max_tokens,
        temperature=0.0,
        response_json=True,
    )

    outcome = ExtractionOutcome(
        ok=False,
        raw_text=res.text,
        tokens_in=res.tokens_in,
        tokens_out=res.tokens_out,
        reasoning_tokens=res.reasoning_tokens,
        cached_tokens=res.cached_tokens,
        model_id=res.model_id,
        render_notes=rendered.notes,
        files_read=[f.name for f in rendered.files],
    )

    if res.error:
        outcome.error = res.error
        return outcome

    ccm = _parse_json(res.text)
    if ccm is None:
        outcome.error = "Model did not return valid JSON."
        return outcome

    outcome.ok = True
    outcome.ccm = ccm
    return outcome


def _parse_json(text: str) -> dict | None:
    text = text.strip()
    # tolerate accidental ```json fences
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[4:]
    try:
        return json.loads(text)
    except Exception:
        # last resort: grab the outermost {...}
        try:
            start = text.index("{")
            end = text.rindex("}") + 1
            return json.loads(text[start:end])
        except Exception:
            return None


def stream_extraction(rendered, model_id: str, max_tokens: int | None = None,
                      reasoning_effort: str | None = None):
    """Streaming variant of run_extraction. A generator yielding status/delta
    events for the UI, then a final 'complete' event carrying the parsed CCM +
    tokens. The caller (SSE endpoint) persists the result."""
    if not rendered.files:
        yield {"type": "error", "error": "No readable documents after rendering."}
        return

    yield {"type": "status", "stage": "reading",
           "message": f"Sending {len(rendered.files)} document(s) to the model…",
           "files": [f.name for f in rendered.files]}

    # Same as the blocking path: an unavailable kit is reported as a failure
    # event, not raised. Raised, it escaped mid-stream — the browser saw a
    # connection that simply stopped, with no message and no saved record.
    try:
        system = comprehension_system_prompt()
    except Exception as exc:                        # noqa: BLE001
        yield {"type": "error",
               "error": f"The comprehension kit is unavailable: {exc}"}
        return
    provider = _provider_of(model_id)
    content = [{"type": "text", "text": COMPREHENSION_INSTRUCTION}]
    for rf in rendered.files:
        content.extend(_file_to_parts(rf, provider))
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": content},
    ]

    full_text = ""
    tokens_in = tokens_out = 0
    for ev in router.stream(model_id=model_id, reasoning_effort=reasoning_effort, messages=messages,
                            max_tokens=max_tokens, temperature=0.0, response_json=True):
        if ev["type"] == "delta":
            full_text += ev["text"]
            yield {"type": "delta", "text": ev["text"]}
        elif ev["type"] == "reasoning":
            # FORWARDED, NOT DROPPED. This branch did not exist, so a reasoning
            # model on a dozen documents thought for minutes with nothing on the
            # wire and the panel sat empty — the state people refresh out of and
            # lose the run. It is never mixed into full_text: the extraction
            # output must parse as JSON and thinking is not part of it.
            yield {"type": "reasoning", "text": ev["text"]}
        elif ev["type"] == "error":
            yield {"type": "error", "error": ev["error"]}
            return
        elif ev["type"] == "done":
            full_text = ev["text"] or full_text
            tokens_in = ev["tokens_in"]
            tokens_out = ev["tokens_out"]

    yield {"type": "status", "stage": "parsing", "message": "Parsing the client picture…"}
    ccm = _parse_json(full_text)
    if ccm is None:
        yield {"type": "complete", "ok": False,
               "error": "Model did not return valid JSON.",
               "raw_text": full_text, "tokens_in": tokens_in, "tokens_out": tokens_out,
               "model_id": model_id, "files_read": [f.name for f in rendered.files]}
        return

    yield {"type": "complete", "ok": True, "ccm": ccm,
           "tokens_in": tokens_in, "tokens_out": tokens_out, "model_id": model_id,
           "files_read": [f.name for f in rendered.files],
           "render_notes": rendered.notes}
