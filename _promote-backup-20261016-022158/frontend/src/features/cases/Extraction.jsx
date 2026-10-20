import { useEffect, useMemo, useRef, useState } from "react";
import { useParams, useNavigate, Link } from "react-router-dom";
import { api } from "../../api/client";
import Modal from "../../components/Modal";
import Working from "../../components/Working";
import "./extraction.css";

/* A checkbox that can also sit half-ticked. `indeterminate` is a DOM property,
   not an attribute, so React cannot set it declaratively — it needs the ref. */
function TriCheckbox({ checked, indeterminate, ...rest }) {
  const ref = useRef();
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = !checked && !!indeterminate;
  }, [checked, indeterminate]);
  return <input ref={ref} type="checkbox" checked={checked} {...rest} />;
}

const KIND_LABEL = { pdf: "PDF", image: "image", markdown: "markdown", text: "text" };

export default function Extraction() {
  const { clientId, caseId } = useParams();
  const [uploads, setUploads] = useState([]);
  const [manifest, setManifest] = useState(null);
  const [selected, setSelected] = useState(new Set());
  const [collapsed, setCollapsed] = useState(new Set());
  const [preparing, setPreparing] = useState(false);
  const [running, setRunning] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [preview, setPreview] = useState(null);   // the manifest row being viewed
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const fileRef = useRef();
  const nav = useNavigate();

  const load = async () => {
    const u = await api.listUploads(clientId, caseId);
    setUploads(u.files);
    const m = await api.getPrepared(clientId, caseId);
    if (m && m.source_count) {
      setManifest(m);
      setSelected(new Set(m.selected || []));
    }
    const ex = await api.getExtraction(clientId, caseId);
    if (ex.exists) setResult(ex);
  };

  useEffect(() => {
    load();
  }, [clientId, caseId]);

  const onFiles = async (e) => {
    const files = e.target.files;
    if (!files.length) return;
    setError("");
    try {
      await api.uploadFiles(clientId, caseId, files);
      await load();
      prepare(); // auto-prepare; it streams, so it is not awaited
    } catch (err) { setError(String(err.message || err)); }
    if (fileRef.current) fileRef.current.value = "";
  };

  // Converting a real client pack takes minutes — Office opens each document,
  // lays it out and exports it, and a thirty-sheet workbook is slow honest work.
  // So the queue is shown draining rather than hidden behind a spinner: the
  // file being worked on, and every one already done, as it happens.
  const [progress, setProgress] = useState(null);   // {done, total, current, rows[]}
  const esRef = useRef(null);

  // An EventSource left open does not stop when the screen goes: the browser
  // keeps it alive and re-issues the GET when the response ends. On this
  // endpoint the GET is the conversion, so that would silently re-convert the
  // whole pack. Closed on unmount, and closed on the server's terminator.
  useEffect(() => () => { esRef.current?.close(); esRef.current = null; }, []);

  const prepare = () => {
    setPreparing(true); setError("");
    setProgress({ done: 0, total: 0, current: "", rows: [] });

    esRef.current?.close();
    const es = new EventSource(api.prepareStreamUrl(clientId, caseId));
    esRef.current = es;
    const stop = () => {
      es.close();
      if (esRef.current === es) esRef.current = null;
      setPreparing(false);
    };

    es.onmessage = (e) => {
      let ev;
      try { ev = JSON.parse(e.data); }
      catch { setError("The prepare stream sent an unreadable frame."); stop(); return; }

      if (ev.type === "end") {
        stop();
      } else if (ev.type === "start") {
        setProgress((p) => ({ ...p, total: ev.total }));
        if (!ev.office && ev.office_detail) setError(ev.office_detail);
      } else if (ev.type === "file_start") {
        setProgress((p) => ({ ...p, current: ev.source, total: ev.total }));
      } else if (ev.type === "file_done") {
        setProgress((p) => ({
          ...p, current: "", done: (p?.done || 0) + 1,
          rows: [...(p?.rows || []), ev.item],
        }));
      } else if (ev.type === "complete") {
        setManifest(ev.manifest);
        setSelected(new Set(ev.manifest.selected || []));
        setProgress(null);
      } else if (ev.type === "error") {
        setError(ev.error || "Preparing the documents failed.");
      }
    };
    es.onerror = () => {
      const finished = es.readyState === EventSource.CLOSED;
      stop();
      if (!finished) setError("The prepare connection dropped.");
    };
  };

  // ---- selection ---------------------------------------------------------
  // Grouped by the zip each file came out of, loose uploads together. A group
  // is only a heading: what ships is the set of ticked file ids.
  const selectable = manifest?.selection_supported;

  const groups = useMemo(() => {
    if (!manifest?.items) return [];
    const by = new Map();
    for (const it of manifest.items) {
      const g = it.group || "Uploaded files";
      if (!by.has(g)) by.set(g, []);
      by.get(g).push(it);
    }
    return [...by.entries()].map(([name, items]) => ({
      name,
      items,
      ids: items.filter((i) => i.ok && i.id).map((i) => i.id),
    }));
  }, [manifest]);

  const allIds = useMemo(() => groups.flatMap((g) => g.ids), [groups]);

  const sendable = useMemo(
    () => (manifest?.items || []).filter(
      (it) => it.ok && (selectable ? selected.has(it.id) : true)),
    [manifest, selected, selectable]);

  // Persist immediately: the ticks are what extraction reads server-side, so a
  // choice that only lived in this tab would not survive a reload — nor reach
  // the streaming endpoint, which is a GET and carries no body.
  const persist = async (next) => {
    setSelected(next);
    try {
      await api.saveSelection(clientId, caseId, [...next]);
    } catch (err) { setError(`Could not save selection — ${err.message || err}`); }
  };

  const toggleFile = (id) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id); else next.add(id);
    persist(next);
  };

  const toggleGroup = (g) => {
    const next = new Set(selected);
    const allOn = g.ids.length > 0 && g.ids.every((id) => next.has(id));
    g.ids.forEach((id) => (allOn ? next.delete(id) : next.add(id)));
    persist(next);
  };

  const toggleCollapse = (name) => {
    const next = new Set(collapsed);
    if (next.has(name)) next.delete(name); else next.add(name);
    setCollapsed(next);
  };

  // ---- preview -----------------------------------------------------------
  // Shows the RENDERED file — what the model is handed, not the original. Two
  // same-named files out of one zip are guaranteed to differ (identical ones
  // are collapsed to a single row by content hash), so the only open question
  // is which is which, and only opening one answers it.
  const openPreview = (it) => setPreview(it);

  // ---- run ---------------------------------------------------------------
  const [stream, setStream] = useState(null);
  const [stopping, setStopping] = useState(false);
  const runIdRef = useRef(null);

  /* CLOSING THE EventSource IS NOT ENOUGH. It stops the browser listening; the
     model carries on and the tokens are still billed. Extraction averages 106
     seconds on real cases, so this is worth a real request. */
  const stopRun = async () => {
    if (!runIdRef.current) return;
    setStopping(true);
    try { await api.cancelRun(runIdRef.current); }
    catch { /* already finished — the stream will end on its own */ }
  };

  const run = () => {
    setConfirming(false);
    setRunning(true); setError("");
    setStream({ stage: "starting", message: "Starting…", text: "", think: "" });

    const base = import.meta.env.VITE_API_BASE || "http://localhost:8000";
    // Named before it starts, so Stop has something to point at.
    const rid = api.newRunId();
    runIdRef.current = rid;
    // NO MODEL OR EFFORT IN THE URL. The server ignores both now — they are
    // assigned per task on the control panel — and sending them would only
    // suggest to whoever reads the address bar that editing them does
    // something.
    const url = `${base}/api/clients/${clientId}/cases/${caseId}/extract-stream?run_id=${encodeURIComponent(rid)}`;
    const es = new EventSource(url);

    es.onmessage = (e) => {
      let ev;
      try { ev = JSON.parse(e.data); } catch { return; }
      if (ev.type === "cancelled") {
        // Stopped on purpose. Not an error banner — nothing went wrong, and
        // colouring a deliberate act red teaches people to distrust red.
        es.close();
        setRunning(false); setStopping(false);
        setStream((s0) => ({ ...(s0 || {}), stage: "cancelled",
                             message: "Stopped. Nothing was saved — run it again when ready." }));
        return;
      }
      if (ev.type === "status") {
        setStream((s) => ({ ...s, stage: ev.stage, message: ev.message }));
      } else if (ev.type === "delta") {
        setStream((s) => ({ ...s, stage: "reading", text: (s?.text || "") + ev.text }));
      } else if (ev.type === "reasoning") {
        // NEW CHANNEL. The backend never sent this and the browser had no
        // branch for it, so a reasoning model on a dozen documents thought in
        // total silence. Kept out of `text`, which has to parse as JSON.
        setStream((s) => ({ ...s, think: (s?.think || "") + ev.text }));
      } else if (ev.type === "error") {
        setError(ev.error);
        setStream((s) => ({ ...s, stage: "error", message: ev.error, done: true }));
        es.close(); setRunning(false);
      } else if (ev.type === "complete") {
        setStream((s) => ({
          ...s, stage: ev.ok ? "done" : "failed", done: true, ok: ev.ok,
          tokens_in: ev.tokens_in, tokens_out: ev.tokens_out,
          message: ev.ok ? "Draft client picture ready." : (ev.error || "Failed."),
        }));
        es.close(); setRunning(false);
        load(); // pull the saved extraction result
      }
    };
    es.onerror = () => {
      setError("Stream connection lost.");
      es.close(); setRunning(false);
      setStream((s) => (s ? { ...s, stage: "error", done: true } : null));
    };
  };

  const removeFile = async (filename) => {
    setError("");
    try {
      await api.deleteUpload(clientId, caseId, filename);
      setManifest(null);           // manifest is now stale
      setSelected(new Set());      // and so are the ticks that pointed into it
      await load();
      // re-prepare against the remaining files if any are left
      const u = await api.listUploads(clientId, caseId);
      if (u.files.length) await prepare();
    } catch (err) { setError(String(err.message || err)); }
  };

  const clearAll = async () => {
    if (!confirm("Remove all uploaded documents for this case?")) return;
    setError("");
    try {
      await api.clearUploads(clientId, caseId);
      setManifest(null);
      setSelected(new Set());
      setUploads([]);
    } catch (err) { setError(String(err.message || err)); }
  };

  const outcomeClass = (o) =>
    o?.startsWith("skipped") ? "mani-skip" : o?.includes("PDF") ? "mani-pdf" :
    o?.includes("Markdown") ? "mani-md" : "mani-pass";

  const tally = sendable.reduce((acc, it) => {
    const k = KIND_LABEL[it.kind] || it.kind || "file";
    acc[k] = (acc[k] || 0) + 1;
    return acc;
  }, {});

  const canRun = !running && !!manifest &&
    (selectable ? selected.size > 0 : manifest.rendered_count > 0);

  return (
    <>
      <div className="crumb">
        <Link to={`/clients/${clientId}/cases/${caseId}`}>← Case pipeline</Link>
      </div>

      <div className="page-head" style={{ margin: "0 0 20px" }}>
        <div>
          <h2 className="page-title">Extraction</h2>
          <p className="page-sub">Upload the client's documents, choose which of them to send, then read them with a model.</p>
        </div>
      </div>

      {error && <div className="ext-error">{error}</div>}

      <div className="ext-grid">
        {/* upload + manifest */}
        <div className="card ext-panel">
          <h3>1 · Documents</h3>
          <div className="ext-drop" onClick={() => fileRef.current.click()}>
            <input ref={fileRef} type="file" multiple hidden onChange={onFiles}
              accept=".pdf,.png,.jpg,.jpeg,.webp,.doc,.docx,.xls,.xlsx,.csv,.txt,.md,.zip" />
            <div className="ext-drop-icon">⬆</div>
            <div><strong>Click to upload</strong> — files or a .zip</div>
            <div className="muted" style={{ fontSize: 12 }}>PDF, images, Word, Excel, CSV, or a zip (nested zips ok)</div>
          </div>

          {uploads.length > 0 && (
            <div className="ext-uploadrow">
              <span className="muted" style={{ fontSize: 13 }}>Uploaded:</span>
              {uploads.map((f) => (
                <span key={f} className="ext-chip">
                  {f}
                  <button className="ext-chip-x" title="Remove" onClick={() => removeFile(f)}>✕</button>
                </span>
              ))}
              <button className="btn btn-sm" onClick={prepare} disabled={preparing}>
                {preparing ? "Preparing…" : "Re-prepare"}
              </button>
              <button className="btn btn-danger btn-sm" onClick={clearAll}>Clear all</button>
            </div>
          )}

          {/* live conversion progress: the queue draining, one file at a time */}
          {progress && (
            <div className="prep">
              <div className="prep-head">
                <strong>
                  Converting to PDF — {progress.done} of {progress.total || "…"}
                </strong>
                <div className="spacer" />
                {progress.current && (
                  <span className="muted prep-current">{progress.current}</span>
                )}
              </div>
              <div className="prep-bar">
                <div className="prep-fill" style={{
                  width: progress.total
                    ? `${Math.round((progress.done / progress.total) * 100)}%`
                    : "0%",
                }} />
              </div>
              {progress.rows.length > 0 && (
                <div className="prep-rows">
                  {progress.rows.slice().reverse().map((r, i) => (
                    <div key={i} className={"prep-row" + (r.ok ? "" : " prep-row-bad")}>
                      <span className="prep-tick">{r.ok ? "✓" : "✕"}</span>
                      <span className="prep-name">{r.source}</span>
                      <span className="muted prep-out">
                        {r.ok ? (r.check?.pages ? `${r.check.pages} page${r.check.pages > 1 ? "s" : ""}` : r.outcome)
                              : (r.error || r.outcome)}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* the render manifest — what the zip held, what each became, and
              which of them this run will actually send */}
          {manifest && (
            <div className="mani">
              <div className="mani-summary">
                {manifest.archive_count > 0 && <span className="mani-stat"><strong>{manifest.archive_count}</strong> archive{manifest.archive_count > 1 ? "s" : ""} expanded</span>}
                <span className="mani-stat"><strong>{manifest.source_count}</strong> file{manifest.source_count !== 1 ? "s" : ""} found</span>
                <span className="mani-stat"><strong>{manifest.rendered_count}</strong> prepared for reading</span>
              </div>

              {selectable ? (
                <div className="sel-bar">
                  <span className={`sel-count ${selected.size ? "" : "sel-count-none"}`}>
                    <strong>{selected.size}</strong> of {allIds.length} selected to send
                  </span>
                  <div className="spacer" />
                  <button className="btn btn-sm" onClick={() => persist(new Set(allIds))}
                    disabled={selected.size === allIds.length}>Select all</button>
                  <button className="btn btn-sm" onClick={() => persist(new Set())}
                    disabled={selected.size === 0}>Select none</button>
                </div>
              ) : (
                <div className="sel-legacy">
                  This case was prepared before document selection existed, so extraction will
                  send every prepared document. Re-prepare to choose individually.
                </div>
              )}

              {groups.map((g) => {
                const on = g.ids.filter((id) => selected.has(id)).length;
                const isOpen = !collapsed.has(g.name);
                return (
                  <div key={g.name} className="sel-group">
                    <div className="sel-group-head">
                      {selectable && (
                        <TriCheckbox
                          checked={g.ids.length > 0 && on === g.ids.length}
                          indeterminate={on > 0 && on < g.ids.length}
                          disabled={g.ids.length === 0}
                          onChange={() => toggleGroup(g)}
                        />
                      )}
                      <button className="sel-caret" onClick={() => toggleCollapse(g.name)}
                        aria-label={isOpen ? "Collapse" : "Expand"}>
                        {isOpen ? "▾" : "▸"}
                      </button>
                      <span className="sel-group-name">{g.name}</span>
                      <span className="muted sel-group-count">
                        {selectable ? `${on}/${g.ids.length} selected`
                          : `${g.ids.length} file${g.ids.length !== 1 ? "s" : ""}`}
                      </span>
                    </div>

                    {isOpen && (
                      <table className="mani-table sel-table">
                        <tbody>
                          {g.items.map((it, i) => (
                            <tr key={it.id || i} className={it.ok ? "" : "sel-row-off"}>
                              {selectable && (
                                <td className="sel-cell">
                                  <input type="checkbox"
                                    checked={!!(it.id && selected.has(it.id))}
                                    disabled={!it.ok || !it.id}
                                    onChange={() => toggleFile(it.id)} />
                                </td>
                              )}
                              <td>
                                {it.source}
                                {it.rel_path && it.rel_path !== it.source && (
                                  <div className="sel-path">{it.rel_path}</div>
                                )}
                              </td>
                              <td>
                                <span className={`mani-outcome ${outcomeClass(it.outcome)}`}>{it.outcome}</span>
                                {/* The conversion check, in the row. "Converted"
                                    on its own is not an answer to "did it convert
                                    properly" — a PDF that opens and is missing a
                                    column looks identical to one that isn't. */}
                                {it.check?.pages > 0 && (
                                  <span className="mani-check muted">
                                    {" · "}{it.check.pages}p
                                    {it.check.images > 0 && ` · ${it.check.images} img`}
                                    {typeof it.check.text_retained === "number" &&
                                      ` · ${Math.round(it.check.text_retained * 100)}% text`}
                                  </span>
                                )}
                                {it.error && <span className="mani-error"> · {it.error}</span>}
                                {it.note && <span className="mani-note"> · {it.note}</span>}
                              </td>
                              <td className="sel-preview-cell">
                                {it.ok && it.id && (
                                  <button className="sel-preview" onClick={() => openPreview(it)}
                                    title="See what the model will be sent">Preview</button>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>
                );
              })}

              {manifest.notes?.length > 0 && (
                <div className="ext-notes">{manifest.notes.map((n, i) => <div key={i}>⚠ {n}</div>)}</div>
              )}
            </div>
          )}
        </div>

        {/* model + run */}
        <div className="card ext-panel">
          <h3>2 · Read</h3>
          {/* No model choice here any more — see Review.jsx. The note that
              used to explain vision-capable filtering went with it: the
              supplier assigns a model that can read documents, and a firm has
              nothing to get wrong. */}
          <button className="btn btn-primary" style={{ marginTop: 16, width: "100%" }}
            disabled={!canRun} onClick={() => setConfirming(true)}>
            {running ? "Reading documents…"
              : selectable && selected.size
                ? `Review & send ${selected.size} document${selected.size !== 1 ? "s" : ""}`
                : "Run extraction"}
          </button>
          {!manifest && (
            <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>Upload and prepare at least one readable document first.</p>
          )}
          {manifest && selectable && selected.size === 0 && (
            <p className="muted" style={{ fontSize: 12, marginTop: 8 }}>
              Nothing is selected yet — tick the documents this run should read.
            </p>
          )}
        </div>
      </div>

      {/* preview: the rendered document, exactly as the model receives it */}
      {preview && (
        <div className="pv-backdrop" onClick={() => setPreview(null)}>
          <div className="pv" onClick={(e) => e.stopPropagation()}>
            <div className="pv-head">
              <div>
                <div className="pv-title">{preview.rendered || preview.source}</div>
                <div className="pv-sub">
                  {preview.rel_path}
                  {preview.rel_path !== preview.source && <> · from {preview.group}</>}
                </div>
              </div>
              <div className="spacer" />
              <a className="btn btn-sm" target="_blank" rel="noreferrer"
                href={api.previewUrl(clientId, caseId, preview.id)}>Open in new tab</a>
              <button className="btn btn-sm" onClick={() => setPreview(null)}>Close</button>
            </div>

            <div className="pv-body">
              {/* One viewer, because the render layer emits one format. What
                  is shown here is byte-for-byte the file that goes to the
                  model — not a re-render of it, and not the original. */}
              <iframe className="pv-frame" title="preview"
                src={api.previewUrl(clientId, caseId, preview.id)} />
            </div>

            <div className="pv-foot">
              <span className="muted">This is the rendered file the model will read.</span>
              <div className="spacer" />
              {selectable && (
                <button className={`btn btn-sm ${selected.has(preview.id) ? "" : "btn-primary"}`}
                  onClick={() => toggleFile(preview.id)}>
                  {selected.has(preview.id) ? "Remove from send list" : "Add to send list"}
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {/* confirm exactly what is about to be sent */}
      {confirming && (
        <Modal title="Send these documents?" onClose={() => setConfirming(false)}>
          <p className="muted" style={{ fontSize: 13, marginTop: -8 }}>
            {sendable.length} document{sendable.length !== 1 ? "s" : ""} will be read
            {Object.keys(tally).length > 0 && (
              <> — {Object.entries(tally).map(([k, n]) => `${n} ${k}`).join(", ")}</>
            )}.
          </p>
          <div className="confirm-list">
            {groups.map((g) => {
              const rows = g.items.filter(
                (it) => it.ok && (selectable ? selected.has(it.id) : true));
              if (!rows.length) return null;
              return (
                <div key={g.name} className="confirm-group">
                  <div className="confirm-group-name">{g.name}</div>
                  {rows.map((it, i) => (
                    <div key={it.id || i} className="confirm-row">
                      <span className="confirm-file">{it.source}</span>
                      <span className="muted">{it.outcome}</span>
                    </div>
                  ))}
                </div>
              );
            })}
          </div>
          {selectable && allIds.length > selected.size && (
            <p className="confirm-excluded">
              {allIds.length - selected.size} prepared document
              {allIds.length - selected.size !== 1 ? "s" : ""} will not be sent.
            </p>
          )}
          <div className="confirm-actions">
            <button className="btn" onClick={() => setConfirming(false)}>Cancel</button>
            <button className="btn btn-primary" onClick={run} disabled={sendable.length === 0}>
              Send to model
            </button>
          </div>
        </Modal>
      )}

      {/* live streaming view of the extraction */}
      {stream && (
        <div className="card stream-panel">
          <div className="stream-head">
            <div className="stream-stages">
              {["preparing", "reading", "parsing", "done"].map((st) => {
                const order = ["starting", "preparing", "reading", "parsing", "done"];
                const cur = order.indexOf(stream.stage === "failed" || stream.stage === "error" ? "reading" : stream.stage);
                const idx = order.indexOf(st);
                const state = stream.stage === "error" || stream.stage === "failed"
                  ? (idx <= cur ? "err" : "idle")
                  : (idx < cur || stream.done ? "done" : idx === cur ? "active" : "idle");
                const labels = { preparing: "Prepare", reading: "Read", parsing: "Parse", done: "Done" };
                return (
                  <div key={st} className={`stream-stage stream-${state}`}>
                    <span className="stream-dot" />{labels[st]}
                  </div>
                );
              })}
            </div>
            <div className="spacer" />
            {running && <span className="stream-spinner" />}
            {running && (
              <button className="btn btn-sm stream-stop" onClick={stopRun}
                      disabled={stopping}>
                {stopping ? "Stopping…" : "■ Stop"}
              </button>
            )}
          </div>

          <div className="stream-msg">{stream.message}</div>

          {/* NOTHING HAS ARRIVED YET, WHICH IS THE LONGEST PART. A dozen
              documents can take minutes before the first token, and an empty
              panel during that is what makes people click again or refresh and
              lose the run. Reasoning does NOT end the wait — it is the model
              thinking, not the model answering, so the message stays up until
              the first real output token. */}
          {running && !stream.text && <Working task="extraction" />}

          {stream.think && (
            <details className="stream-reasoning">
              <summary>Reasoning</summary>
              <pre className="stream-think">{stream.think.slice(-3000)}</pre>
            </details>
          )}

          {stream.text && (
            <pre className="stream-output">
              {stream.text.slice(-4000)}
              {running && <span className="stream-caret">▊</span>}
            </pre>
          )}

          {stream.done && stream.ok && (
            <div className="stream-footer">
              <span className="badge badge-green">✓ {stream.message}</span>
              <span className="muted" style={{ fontSize: 13 }}>
                in {stream.tokens_in?.toLocaleString?.() ?? stream.tokens_in} · out {stream.tokens_out?.toLocaleString?.() ?? stream.tokens_out} tokens
              </span>
              <div className="spacer" />
              <button className="btn btn-primary btn-sm"
                onClick={() => nav(`/clients/${clientId}/cases/${caseId}/review`)}>
                Continue to initial review →
              </button>
            </div>
          )}
        </div>
      )}

      {/* extraction result */}
      {result && (
        <div className="card ext-result">
          <div className="ext-result-head">
            <h3>Extraction result</h3>
            <span className={`badge badge-${result.ok ? "green" : "amber"}`}>
              {result.ok ? "Draft CCM ready" : "Failed"}
            </span>
          </div>
          {/* NO MODEL NAME. A firm buys an outcome, not a router.
              Every other surface already knows this — the usage page dropped a
              whole "by model" tab over it, the chat header shows Orin and
              nothing else, and the pickers were removed from here and from
              Review. This card printed openrouter:openai/gpt-5.6-luna-pro in
              bold: which service is behind the product, what it costs to run,
              and that it could be bought directly. The token counts stay,
              because those are the firm's own usage and their own bill. */}
          <div className="ext-tokens">
            <div className="ext-token"><span className="muted">Read by</span><strong>Orin</strong></div>
            <div className="ext-token"><span className="muted">In tokens</span><strong>{result.tokens_in?.toLocaleString?.() ?? result.tokens_in}</strong></div>
            <div className="ext-token"><span className="muted">Out tokens</span><strong>{result.tokens_out?.toLocaleString?.() ?? result.tokens_out}</strong></div>
            <div className="ext-token"><span className="muted">Files read</span><strong>{result.files_read?.length || 0}</strong></div>
          </div>
          {result.ok ? (
            <button className="btn btn-primary" style={{ marginTop: 16 }}
              onClick={() => nav(`/clients/${clientId}/cases/${caseId}/review`)}>
              Continue to initial review →
            </button>
          ) : (
            <div className="ext-raw">
              <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>Model output (for debugging):</div>
              <pre>{result.raw_text || result.error}</pre>
            </div>
          )}
        </div>
      )}
    </>
  );
}
