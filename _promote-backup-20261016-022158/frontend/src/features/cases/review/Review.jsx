import Working from "../../../components/Working";
import { useEffect, useMemo, useRef, useState } from "react";
import { useParams, Link, useNavigate } from "react-router-dom";
import { api } from "../../../api/client";
import "./review.css";

const GROUPS = [
  { key: "blocking", label: "Blocking", hint: "The SoA cannot be written truthfully until these are answered", tone: "red" },
  { key: "conflicts", label: "Conflicts", hint: "Two things that cannot both be true — both sides shown, neither chosen", tone: "amber" },
  { key: "unclear", label: "Unclear", hint: "Held but not usable without a human answer", tone: "blue" },
];

export default function Review() {
  const { clientId, caseId } = useParams();
  const [review, setReview] = useState(null);
  const [loaded, setLoaded] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [models, setModels] = useState([]);
  const [live, setLive] = useState(null);   // {stage, message, think, out, tokens_in, ...}
  const [showDismissed, setShowDismissed] = useState(false);
  const nav = useNavigate();
  const esRef = useRef(null);
  const runIdRef = useRef(null);
  const [stopping, setStopping] = useState(false);

  // Close the stream when this screen goes away.
  //
  // An EventSource left open on unmount does NOT stop: the browser keeps it
  // alive, and when the server's response ends it AUTO-RECONNECTS — re-issuing
  // the GET. That GET is the run. So navigating away mid-review silently starts
  // a second full review, which finishes minutes later and overwrites the first
  // one on disk, with nobody having touched the button. The reconnect is the
  // default behaviour of EventSource, not a failure, which is why it leaves no
  // error anywhere to notice.
  useEffect(() => () => { esRef.current?.close(); esRef.current = null; }, []);
  const [adding, setAdding] = useState(false);

  useEffect(() => {
    api.getReview(clientId, caseId)
      .then((r) => setReview(r.review))
      .catch(() => {})
      .finally(() => setLoaded(true));
    api.listModels().then((m) => {
      setModels(m);
      if (m.length) setModelId(m[0].id);
    }).catch(() => {});
  }, [clientId, caseId]);

  /* The Initial Review averages 577 seconds on this install's own numbers and
     sends ~76k tokens of kit. Closing the EventSource only stops the browser
     listening — the model keeps thinking and the firm keeps paying. */
  const stopRun = async () => {
    if (!runIdRef.current) return;
    setStopping(true);
    try { await api.cancelRun(runIdRef.current); }
    catch { /* already finished; the stream will close itself */ }
  };

  const run = () => {
    setRunning(true); setError("");
    setLive({ stage: "starting", message: "Opening the stream…", think: "", out: "",
              tokens_in: 0, tokens_out: 0, reasoning_tokens: 0 });

    // EventSource, not fetch: this pass sends ~76k tokens of kit and can think
    // for minutes before its first visible token. A blocking request looked
    // identical to a hang, and the provider answers 504 when a prompt this
    // large is queued — the router's retry for that lives only on the stream.
    // One stream at a time: starting a second while one is open would leave the
    // first running server-side, and both would race to save.
    esRef.current?.close();
    const rid = api.newRunId();
    runIdRef.current = rid;
    // Model and effort are assigned by the supplier, so nothing is passed.
    const es = new EventSource(api.reviewStreamUrl(clientId, caseId, null, null, rid));
    esRef.current = es;

    // One place that ends the run, used by every exit below. Closing is what
    // stops the browser re-issuing the GET, and the GET is the run.
    const stop = () => { es.close(); if (esRef.current === es) esRef.current = null; setRunning(false); };

    es.onmessage = (e) => {
      let ev;
      try {
        ev = JSON.parse(e.data);
      } catch {
        // A frame we cannot read used to be dropped silently. The stream then
        // ended with the UI still saying "Reviewing…", and nothing said why.
        setError("The stream sent a frame that could not be read. The review was stopped.");
        setLive((l) => (l ? { ...l, stage: "error", done: true } : null));
        stop();
        return;
      }
      if (ev.type === "cancelled") {
        // A deliberate stop, not a failure. Nothing is saved, and nothing is
        // coloured red — a stop the person asked for is not an error.
        stop();
        setStopping(false);
        setLive(null);
        setError("");
        return;
      }
      if (ev.type === "end") {
        stop();
      } else if (ev.type === "status") {
        setLive((l) => ({ ...l, stage: ev.stage, message: ev.message, shipment: ev.shipment }));
      } else if (ev.type === "reasoning") {
        setLive((l) => ({ ...l, stage: "thinking", think: (l?.think || "") + ev.text }));
      } else if (ev.type === "delta") {
        setLive((l) => ({ ...l, stage: "writing", out: (l?.out || "") + ev.text }));
      } else if (ev.type === "error") {
        let msg = ev.error || "The review failed.";
        if (ev.reason === "bad_json" && ev.raw_head)
          msg += `\n\nThe model replied with: ${ev.raw_head.slice(0, 240)}…`;
        if (ev.reason === "truncated" && ev.raw_tail)
          msg += `\n\nIt stopped here: …${ev.raw_tail.slice(-200)}`;
        setError(msg);
        setLive((l) => ({ ...l, stage: "error", done: true, message: msg }));
        stop();
      } else if (ev.type === "complete") {
        setReview(ev.review);
        setLive((l) => ({ ...l, stage: "done", done: true, message: "Review complete.",
                          tokens_in: ev.tokens_in, tokens_out: ev.tokens_out,
                          reasoning_tokens: ev.reasoning_tokens }));
        stop();
      }
    };
    es.onerror = () => {
      // Fires on a genuine drop AND once as a normal consequence of the server
      // closing a finished stream. Only the first is a fault worth reporting.
      const finished = es.readyState === EventSource.CLOSED;
      stop();
      if (!finished) {
        setError("The stream connection dropped.");
        setLive((l) => (l ? { ...l, stage: "error", done: true } : null));
      }
    };
  };

  const patch = async (findingId, p) => {
    const r = await api.patchFinding(clientId, caseId, findingId, p);
    setReview(r);
  };

  const grouped = useMemo(() => {
    const g = { blocking: [], conflicts: [], unclear: [] };
    for (const f of review?.findings || []) {
      if (f.status === "dismissed" && !showDismissed) continue;
      (g[f.group] || g.unclear).push(f);
    }
    return g;
  }, [review, showDismissed]);

  const counts = review?.summary?.counts || {};
  const openConfirmations = (review?.confirmations || [])
    .filter((c) => showDismissed || c.status === "open");

  return (
    <>
      <div className="crumb no-print">
        <Link to={`/clients/${clientId}/cases/${caseId}`}>← Back to case</Link>
      </div>

      <div className="page-head no-print">
        <div>
          <h2 className="page-title">Initial review</h2>
          <p className="page-sub">
            Every gap, conflict and confirmation the advice work will need — checked
            against the requirement index, drafted as adviser queries, in one pass.
          </p>
        </div>
        <div className="spacer" />
        {/* THE PICKER IS GONE. Which model runs a review, and how hard it
            thinks, is set by the supplier and arrives with the licence. A
            dropdown here let anyone point a run at the most expensive model in
            the catalogue, on an account the firm does not pay for, and named
            the router while doing it. */}
        <button className="btn btn-primary" onClick={run} disabled={running}>
          {running ? "Reviewing…" : review ? "Re-run review" : "Run review"}
        </button>
        {/* Beside Run, not hidden in the live panel: a review runs for minutes
            and the person who wants to stop it is looking at this row. */}
        {running && (
          <button className="btn stream-stop" onClick={stopRun} disabled={stopping}>
            {stopping ? "Stopping…" : "■ Stop"}
          </button>
        )}
        {review && (
          <button className="btn" onClick={() => window.print()}>Export PDF</button>
        )}
        {review && (
          <button className="btn btn-primary"
            onClick={() => nav(`/clients/${clientId}/cases/${caseId}/verify`)}>
            Continue to verify →
          </button>
        )}
      </div>

      {error && <div className="rv-error no-print">{error}</div>}

      {live && (
        <div className="rs no-print">
          {/* THE COUNTS WERE THE MESSY PART. Three running totals crammed into
              the header competed with the message for the same line and wrapped
              on a narrow window. They are a footer now: still there for anyone
              watching cost, no longer the loudest thing on a screen whose job
              is to say what is happening. */}
          <div className="rs-head">
            <strong>{live.message}</strong>
            <div className="spacer" />
            {!live.done && <span className="rs-caret">▊</span>}
          </div>

          {/* THE WAITING MESSAGE STAYS UP WHILE THE MODEL THINKS. It used to
              be hidden by live.think, so it disappeared the moment reasoning
              started — which is the moment the wait really begins. Reasoning is
              not the review; the first OUTPUT token ends the wait. */}
          {running && !live.out && <Working task="review" />}

          {live.think && (
            <details className="rs-reasoning">
              <summary>Reasoning<small>{(live.reasoning_tokens || 0).toLocaleString()} tokens</small></summary>
              <pre className="rs-think">{live.think.slice(-3000)}</pre>
            </details>
          )}

          {live.out && (
            <div className="rs-body">
              <pre className="rs-out">{live.out.slice(-1500)}</pre>
            </div>
          )}

          <div className="rs-foot muted">
            <span>in {(live.tokens_in || live.shipment?.prompt_tokens_est || 0).toLocaleString()}
              {live.tokens_in ? "" : " est"}</span>
            <span>reasoning {(live.reasoning_tokens || 0).toLocaleString()}</span>
            <span>out {(live.tokens_out || 0).toLocaleString()}</span>
          </div>
        </div>
      )}

      {!review && loaded && !running && (
        <div className="card rv-empty no-print">
          <p>No review has been run for this case yet.</p>
          <p className="muted">
            The review reads the current draft CCM — including the adviser's
            instructions — and checks it against what every nominated strategy,
            universal obligation and calculation declares it requires. It sees no
            documents, so it can only ask, never invent.
          </p>
        </div>
      )}

      {review && (
        <div className="rv-pack">
          {/* print-only header for the exported query pack */}
          <div className="rv-printhead print-only">
            <h1>Adviser query pack</h1>
            <p>
              Case review of CCM v{review.ccm_version} · generated{" "}
              {new Date(review.generated_at).toLocaleString()} · please return
              answers against each numbered item.
            </p>
          </div>

          {/* summary strip */}
          <div className="rv-summary no-print">
            <div className="card stat"><span className="stat-label">BLOCKING</span><span className="stat-value tone-red">{counts.blocking ?? 0}</span></div>
            <div className="card stat"><span className="stat-label">CONFLICTS</span><span className="stat-value tone-amber">{counts.conflict ?? 0}</span></div>
            <div className="card stat"><span className="stat-label">UNCLEAR</span><span className="stat-value tone-blue">{counts.unclear ?? 0}</span></div>
            <div className="card stat"><span className="stat-label">CONFIRMATIONS</span><span className="stat-value">{counts.confirmation ?? 0}</span></div>
            <div className="card stat"><span className="stat-label">CANDIDATES</span><span className="stat-value">{counts.candidate ?? 0}</span></div>
          </div>

          {review.summary?.headline && (
            <div className="rv-headline">{review.summary.headline}</div>
          )}

          {/* nominated strategies audit */}
          {review.nominated_strategies?.length > 0 && (
            <div className="card rv-section">
              <div className="rv-sectionhead">
                <h3>Nominated strategies</h3>
                <span className="muted">bound from the adviser's instructions</span>
              </div>
              {review.nominated_strategies.map((s) => (
                <div key={s.strategy_id} className="rv-nominated">
                  <div>
                    <strong>{s.strategy_id}</strong> — {s.strategy_name}
                  </div>
                  <div className="rv-nominated-stats">
                    <span className={`badge ${s.eligible === "yes" ? "badge-green"
                      : s.eligible === "no" ? "badge-red" : "badge-amber"}`}>
                      eligible: {s.eligible || "—"}
                    </span>
                    <span className={`badge ${s.information === "held" ? "badge-green"
                      : s.information === "absent" ? "badge-red" : "badge-amber"}`}>
                      information: {s.information || "—"}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* finding groups */}
          {GROUPS.map((g) => (
            grouped[g.key].length > 0 && (
              <div key={g.key} className="card rv-section">
                <div className="rv-sectionhead">
                  <h3><span className={`rv-dot rv-dot-${g.tone}`} />{g.label}
                    <span className="rv-count">{grouped[g.key].length}</span></h3>
                  <span className="muted">{g.hint}</span>
                </div>
                {grouped[g.key].map((f, idx) => (
                  <FindingRow key={f.finding_id} f={f} n={idx + 1} onPatch={patch} />
                ))}
              </div>
            )
          ))}

          {/* confirmations */}
          {openConfirmations.length > 0 && (
            <div className="card rv-section">
              <div className="rv-sectionhead">
                <h3><span className="rv-dot rv-dot-purple" />Confirmations
                  <span className="rv-count">{openConfirmations.length}</span></h3>
                <span className="muted">yes/no judgement calls only the adviser can make</span>
              </div>
              {openConfirmations.map((c, idx) => (
                <div key={c.confirmation_id}
                  className={"rv-finding" + (c.status !== "open" ? " rv-dismissed" : "")}>
                  <div className="rv-finding-main">
                    <div className="rv-finding-title">
                      <span className="rv-num">C{idx + 1}</span>{c.asked_as}
                    </div>
                    <div className="rv-finding-detail muted">{c.means}</div>
                  </div>
                  <div className="rv-finding-side no-print">
                    <span className="badge badge-gray">{c.tag}</span>
                    <button className="btn btn-sm"
                      onClick={() => patch(c.confirmation_id,
                        { status: c.status === "open" ? "resolved" : "open" })}>
                      {c.status === "open" ? "Mark answered" : "Reopen"}
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* candidates */}
          {review.candidates?.length > 0 && (
            <div className="card rv-section no-print">
              <div className="rv-sectionhead">
                <h3><span className="rv-dot rv-dot-gray" />Candidate strategies</h3>
                <span className="muted">
                  triggered by the picture's own facts — data observations only, never
                  recommendations; excluded from the exported pack
                </span>
              </div>
              {review.candidates.map((x) => (
                <div key={x.candidate_id} className="rv-candidate">
                  <div>
                    <strong>{x.strategy_id}</strong>{x.strategy_name ? ` — ${x.strategy_name}` : ""}
                    {x.unheld_items?.length > 0 && (
                      <div className="muted rv-candidate-items">
                        Not held: {x.unheld_items.join(" · ")}
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* footer controls */}
          <div className="rv-footer no-print">
            <label className="rv-toggle">
              <input type="checkbox" checked={showDismissed}
                onChange={(e) => setShowDismissed(e.target.checked)} />
              Show dismissed
            </label>
            <div className="spacer" />
            <button className="btn" onClick={() => setAdding(true)}>+ Add your own query</button>
          </div>

          {adding && (
            <AddQuery
              onCancel={() => setAdding(false)}
              onSave={async (d) => {
                const r = await api.addFinding(clientId, caseId, d);
                setReview(r);
                setAdding(false);
              }}
            />
          )}

          <div className="card rv-next no-print">
            <div>
              <strong>Once the adviser has answered</strong>
              <div className="muted">
                Apply their answers to the picture at Verify, then approve it — that
                writes the CCM version the SoA is written from.
              </div>
            </div>
            <div className="spacer" />
            <Link className="btn btn-primary"
              to={`/clients/${clientId}/cases/${caseId}/verify`}>
              Go to Verify &rarr;
            </Link>
          </div>
        </div>
      )}
    </>
  );
}

function FindingRow({ f, n, onPatch }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(f.query || "");
  const dismissed = f.status === "dismissed";

  const save = () => { onPatch(f.finding_id, { query: draft }); setEditing(false); };

  return (
    <div className={"rv-finding" + (dismissed ? " rv-dismissed" : "")}>
      <div className="rv-finding-main">
        <div className="rv-finding-title">
          <span className="rv-num">{n}</span>{f.title}
          {f.authored_by === "paraplanner" && <span className="rv-pptag">yours</span>}
        </div>
        {f.holds?.length > 0 && (
          <div className="rv-holds">
            <span className="rv-list-label">The picture holds</span>
            <ul>{f.holds.map((h, i) => <li key={i}>{h}</li>)}</ul>
          </div>
        )}
        {f.missing_items?.length > 0 && (
          <div className="rv-missing">
            <span className="rv-list-label">
              Not held ({f.missing_items.length})
            </span>
            <ul>{f.missing_items.map((m, i) => <li key={i}>{m}</li>)}</ul>
          </div>
        )}
        {f.detail && <div className="rv-finding-detail">{f.detail}</div>}

        {editing ? (
          <div className="rv-queryedit no-print">
            <textarea className="input" rows={2} value={draft} autoFocus
              onChange={(e) => setDraft(e.target.value)} />
            <div className="rv-queryedit-btns">
              <button className="btn btn-primary btn-sm" onClick={save}>Save</button>
              <button className="btn btn-sm" onClick={() => setEditing(false)}>Cancel</button>
            </div>
          </div>
        ) : (
          f.query && (
            <div className="rv-query" title="Click to edit this query"
              onClick={() => { setDraft(f.query); setEditing(true); }}>
              <span className="rv-query-label">Query</span>{f.query}
              <span className="rv-editicon no-print">✎</span>
            </div>
          )
        )}

        {(f.about?.id || f.requirement_source?.id) && (
          <div className="rv-source">
            {f.about?.type || f.requirement_source?.type}
            {": "}{f.about?.id || f.requirement_source?.id}
            {f.about?.name ? ` · ${f.about.name}` : ""}
          </div>
        )}
      </div>

      <div className="rv-finding-side no-print">
        <span className={`badge ${f.severity === "blocking" ? "badge-red" : "badge-amber"}`}>
          {f.severity}
        </span>
        <span className="badge badge-gray">{f.kind.replace(/_/g, " ")}</span>
        <button className="btn btn-sm"
          onClick={() => onPatch(f.finding_id, { status: dismissed ? "open" : "dismissed" })}>
          {dismissed ? "Restore" : "Dismiss"}
        </button>
      </div>
    </div>
  );
}

function AddQuery({ onSave, onCancel }) {
  const [title, setTitle] = useState("");
  const [query, setQuery] = useState("");
  const [severity, setSeverity] = useState("attention");
  return (
    <div className="card rv-add no-print">
      <h3>Add your own query</h3>
      <input className="input" placeholder="Title — what the item is"
        value={title} onChange={(e) => setTitle(e.target.value)} />
      <textarea className="input" rows={3}
        placeholder="The question to the adviser — person, item, what's currently held, what would resolve it"
        value={query} onChange={(e) => setQuery(e.target.value)} />
      <div className="rv-add-row">
        <select className="input rv-add-sev" value={severity}
          onChange={(e) => setSeverity(e.target.value)}>
          <option value="attention">Attention</option>
          <option value="blocking">Blocking</option>
        </select>
        <div className="spacer" />
        <button className="btn" onClick={onCancel}>Cancel</button>
        <button className="btn btn-primary" disabled={!title.trim()}
          onClick={() => onSave({
            title: title.trim(), query: query.trim(), severity,
            group: severity === "blocking" ? "blocking" : "unclear",
          })}>
          Add query
        </button>
      </div>
    </div>
  );
}
