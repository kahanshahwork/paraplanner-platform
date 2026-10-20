import { useEffect, useState } from "react";
import { useParams, useNavigate, Link } from "react-router-dom";
import { api } from "../../../api/client";
import { useCCMEditor } from "./useCCMEditor";
import AreaView from "./AreaView";
import { SubjectsPanel, NarrativesPanel, ObservationsPanel, DocumentsPanel } from "./Panels";
import FindingsRail from "./FindingsRail";
import "./verify.css";

export default function Verify() {
  const { clientId, caseId } = useParams();
  const [loaded, setLoaded] = useState(null);   // {source, version, ccm}
  const [error, setError] = useState("");
  const nav = useNavigate();

  useEffect(() => {
    api.getVerifySource(clientId, caseId).then(setLoaded).catch((e) => setError(String(e.message || e)));
  }, [clientId, caseId]);

  if (error) return <div className="empty">{error}</div>;
  if (!loaded) return <div className="empty">Loading client picture…</div>;
  if (loaded.source === "none")
    return (
      <div className="empty">
        No draft to verify yet. <Link to={`/clients/${clientId}/cases/${caseId}/extract`}>Run extraction first →</Link>
      </div>
    );

  return <VerifyInner clientId={clientId} caseId={caseId} loaded={loaded} nav={nav} />;
}

function VerifyInner({ clientId, caseId, loaded, nav }) {
  const editor = useCCMEditor(loaded.ccm);
  const [active, setActive] = useState(loaded.ccm.areas?.[0]?.area_id || "subjects");
  const [addingArea, setAddingArea] = useState(false);
  const [newArea, setNewArea] = useState("");
  const [saving, setSaving] = useState(false);

  const { ccm, stats } = editor;

  const fixed = [
    { key: "subjects", label: "Subjects", count: ccm.subjects.length },
    { key: "narratives", label: "Goals & narratives", count: ccm.narratives.length },
    { key: "observations", label: "Observations", count: ccm.observations.length },
    { key: "documents", label: "Documents", count: ccm.documents.length },
  ];

  const [savedVersion, setSavedVersion] = useState(loaded?.version || 0);

  const save = async () => {
    setSaving(true);
    try {
      const res = await api.saveCCM(clientId, caseId, ccm);
      editor.markSaved();
      setSavedVersion(res.version);   // stay on the page; show the new version
    } catch (e) {
      alert("Save failed: " + (e.message || e));
    } finally { setSaving(false); }
  };

  const approve = async () => {
    setSaving(true);
    try {
      const res = await api.saveCCM(clientId, caseId, ccm);
      editor.markSaved();
      nav(`/clients/${clientId}/cases/${caseId}`, { state: { savedVersion: res.version, approved: true } });
    } catch (e) {
      alert("Save failed: " + (e.message || e));
    } finally { setSaving(false); }
  };

  const activeArea = ccm.areas.find((a) => a.area_id === active);

  return (
    <>
      <div className="crumb">
        <button className="btn btn-ghost btn-sm" onClick={() => nav(`/clients/${clientId}/cases/${caseId}`)}>← Back to case pipeline</button>
      </div>

      <div className="page-head" style={{ margin: "0 0 20px" }}>
        <div>
          <h2 className="page-title">Verify client picture</h2>
          <p className="page-sub">
            {loaded.source === "draft" ? "Reviewing the extracted draft" : "Editing saved CCM"} ·
            Review every value, resolve conflicts, acknowledge blanks, then approve.
          </p>
        </div>
        <div className="spacer" />
        <div className="verify-versionchip">
          {savedVersion > 0
            ? <>Saved · <strong>v{savedVersion}</strong>{editor.dirty && <span className="verify-unsaved"> · unsaved changes</span>}</>
            : <span className="muted">Not yet saved</span>}
        </div>
        <button className="btn" onClick={editor.acknowledgeAllBlanks}>Acknowledge all blanks</button>
        <button className="btn" disabled={saving || !editor.dirty} onClick={save}>
          {saving ? "Saving…" : "Save"}
        </button>
        <button className="btn btn-primary" disabled={saving} onClick={approve}>
          {saving ? "Working…" : "Approve"}
        </button>
      </div>

      {/* summary cards */}
      <div className="grid-cards" style={{ marginBottom: 20 }}>
        <div className="card stat"><span className="stat-label">PARAMETERS</span><span className="stat-value tone-blue">{stats.total}</span><span className="stat-hint">Across all modules</span></div>
        <div className="card stat"><span className="stat-label">OPEN CONFLICTS</span><span className={`stat-value tone-${stats.conflicts ? "red" : "green"}`}>{stats.conflicts}</span><span className="stat-hint">Need resolution</span></div>
        <div className="card stat"><span className="stat-label">UNACK. BLANKS</span><span className={`stat-value tone-${stats.unackBlanks ? "amber" : "green"}`}>{stats.unackBlanks}</span><span className="stat-hint">Not-held / unknown</span></div>
        <div className="card stat"><span className="stat-label">MODULES</span><span className="stat-value tone-blue">{ccm.areas.length}</span><span className="stat-hint">Model + advisor</span></div>
      </div>

      {/* comprehension on the left, phase 1B beside it — one screen, per the
          pipeline: the queries are answered against the very fields they concern */}
      <FindingsRail clientId={clientId} caseId={caseId} />

      {(stats.conflicts > 0 || stats.unackBlanks > 0) && (
        <div className="verify-warn">
          {stats.conflicts > 0 && <span>{stats.conflicts} unresolved conflict(s). </span>}
          {stats.unackBlanks > 0 && <span>{stats.unackBlanks} blank(s) not yet acknowledged. </span>}
          You can still approve, but resolving these first gives a cleaner CCM.
        </div>
      )}

      <div className="verify-body">
        {/* left rail */}
        <aside className="verify-rail card">
          <div className="verify-rail-group">
            <div className="verify-rail-head">Modules</div>
            {ccm.areas.map((a) => (
              <button key={a.area_id} className={`verify-rail-item ${active === a.area_id ? "active" : ""}`}
                onClick={() => setActive(a.area_id)}>
                <span>{a.label}</span><span className="verify-rail-count">{a.parameters.length}</span>
              </button>
            ))}
            {addingArea ? (
              <div className="hstack" style={{ padding: 8 }}>
                <input className="input" placeholder="Module name" autoFocus value={newArea}
                  onChange={(e) => setNewArea(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter" && newArea.trim()) { const id = editor.addArea(newArea.trim()); setActive(id); setNewArea(""); setAddingArea(false); } }} />
              </div>
            ) : (
              <button className="verify-rail-add" onClick={() => setAddingArea(true)}>+ Add module</button>
            )}
          </div>

          <div className="verify-rail-group">
            <div className="verify-rail-head">Sections</div>
            {fixed.map((f) => (
              <button key={f.key} className={`verify-rail-item ${active === f.key ? "active" : ""}`}
                onClick={() => setActive(f.key)}>
                <span>{f.label}</span><span className="verify-rail-count">{f.count}</span>
              </button>
            ))}
          </div>
        </aside>

        {/* active view */}
        <section className="verify-content">
          {activeArea && <AreaView area={activeArea} subjects={ccm.subjects} editor={editor} />}
          {active === "subjects" && <SubjectsPanel subjects={ccm.subjects} editor={editor} />}
          {active === "narratives" && <NarrativesPanel narratives={ccm.narratives} subjects={ccm.subjects} editor={editor} />}
          {active === "observations" && <ObservationsPanel observations={ccm.observations} editor={editor} />}
          {active === "documents" && <DocumentsPanel documents={ccm.documents} />}
        </section>
      </div>
    </>
  );
}
