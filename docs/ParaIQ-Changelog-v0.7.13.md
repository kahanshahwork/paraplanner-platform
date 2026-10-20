# ParaIQ — Changelog, build 0.7.13

What changed in build 0.7.13 and why. Read it with `ParaIQ-Global-Context.md`. The previous build is in `ParaIQ-Changelog-v0.7.12.md`.

**What is being built.** One strategy block in a real chat (1 turn in 43) came out as a single paragraph of pipes instead of a table. The cause is the Markdown parser's rule, not the model alone: a table is rejected when its header row and delimiter row (`|---|---|`) have different cell counts, or when no blank line precedes it, and the lines are then joined into one paragraph. This build makes sure that cannot show as a silent blob again, for tables and for charts and diagrams. **No knowledge-base or kit change.** Only the app changes.

---

## Status — read this first

Written and tested here only. Nothing is promoted to live. Version numbers in the code are not changed (release bump later).

| Item | Tested here | Confirmed in the demo app by the owner |
|---|---|---|
| Table repair | 76 Node checks incl. 3,000 randomised broken tables; mutation-checked | Not yet |
| On-screen fallback | Seeded browser walk-through; 5 Node checks | Not yet |
| Lenient chart JSON | In the 76 checks | Not yet |
| Server record and log | 20 + 37 backend checks | Not yet |

The real strategy block that failed was **not inspected** (its stored text was not seen). The repair covers every shape that produces that symptom; if the stored text turns out to be a different shape, send it and it becomes a test.

**What is and is not promised.** A model can write anything. The guarantee is: a malformed table or figure is repaired, or shown as written with a plain notice; it is never left as one silent paragraph. Valid text is never altered.

## 1. Repair before parsing (`frontend/src/features/rich/mdRepair.js`)

By structure only, never by meaning. Idempotent, fence-aware, valid text returned byte for byte, no cell ever dropped (a table is widened, not cut).

- delimiter row with too few or too many cells; header without outer pipes; no delimiter row at all (an empty header is added)
- no blank line before or after a table; a table indented four spaces (not inside a list)
- full-width and box-drawing bars, no-break and other odd spaces, CRLF
- a whole table run together on one line (rows are recovered using the delimiter's cell count)
- a `chart` or `mermaid` fence never closed, closed with a shorter fence, or swallowing the next heading
- while a reply is arriving, nothing at the end of the text is rewritten and fences are not closed

`lexDoc` (used by the screen and by the Word export and copy) runs the repair, and falls back to parsing as written if the repair ever faults.

## 2. Fallback on screen

A paragraph that is still table-shaped after repair is shown by `RichMessage.jsx` as the original lines, line breaks kept, in a monospace block with: "This looks like a table that could not be drawn. It is shown as written. Use Regenerate to ask for it again." The last paragraph of a streaming reply waits (it may be half a table). A chart that cannot be drawn already showed its source with a notice.

## 3. Lenient chart JSON (`chart.js`, `lenientJson`)

Trailing commas, `//` and block comments, curly quotes, single-quoted keys and values, a stray `json` fence and a BOM are read. Truly invalid JSON is still reported invalid and shown as written.

## 4. Server record (`services/render_lint.py`)

When a reply is stored, the lint counts what the screen would have to repair (`table_delimiter_mismatch`, `table_no_delimiter`, `table_run_together`, `table_no_blank_line`, `table_odd_pipes`, `figure_unclosed`) and saves it on the message as `render_issues`, with a warning in the log (`paraiq.render`). The stored text is never changed; a clean reply stores nothing. It never raises.

## 5. Tests and preflight

`preflight.py` has a new **frontend** group that runs `frontend/src/**/*.test.mjs` with Node (skipped with a message if Node or `node_modules` is missing; `--only frontend`). New: `mdRepair.test.mjs`, `richText.test.mjs`, `render_lint_test.py`; extended: `chat_artefacts_test.py`. Full preflight here: 52 of 52 suites, 1,613 checks (admin panel skipped, as it is not in this copy).

## 6. Not done / caveats

- The per-table "Send it anyway" override for tables over the 60,000-token budget is **not built** (waiting for a go-ahead).
- Real Word was not used for the export path; it reads the same repaired text.
- The fallback's look was checked in a browser, not by a kept browser suite.
- The notice and kit caveats from 0.7.12 stand.

## Files changed

Frontend: `mdRepair.js` (new), `mdRepair.test.mjs` (new), `richText.test.mjs` (new), `richText.js`, `chart.js`, `RichMessage.jsx`. Backend: `render_lint.py` (new), `render_lint_test.py` (new), `chat_store.py`, `routers/chat.py`, `chat_artefacts_test.py`. Root: `preflight.py`. Docs: this file, `ParaIQ-Global-Context.md`.
