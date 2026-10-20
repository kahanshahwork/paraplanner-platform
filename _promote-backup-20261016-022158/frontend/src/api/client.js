// Single API client. Every call to the backend goes through here so the base
// URL, credentials, error handling, and JSON parsing live in one place.

// EMPTY BY DEFAULT — the page calls back to whatever host it was loaded from.
//
// This used to be "http://localhost:8000". That worked on the machine running
// the server and NOWHERE else: open the app from another PC or a phone and the
// browser dutifully calls localhost on ITS OWN machine, where nothing is
// listening, so every request fails. A relative base means the address is
// whatever the user typed — localhost here, 192.168.1.20 from the office, the
// hostname from a bookmark — with nothing to configure.
//
// VITE_API_BASE stays as an escape hatch for running the Vite dev server on a
// different port from the backend.
const BASE = import.meta.env.VITE_API_BASE || "";
export const API_BASE = BASE;

// Anything that wants to know a session just ended — the app shell subscribes
// so it can show the login screen instead of a page full of errors.
let onUnauthorized = null;
export function setUnauthorizedHandler(fn) { onUnauthorized = fn; }

// SEPARATE FROM onUnauthorized ON PURPOSE. Both end the session, but an expired
// session should offer the login box and a withdrawn licence must not — signing
// in again cannot possibly work, and offering it makes a billing problem look
// like a forgotten password.
let onLocked = null;
export function setLockedHandler(fn) { onLocked = fn; }

async function req(method, path, body) {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    // The session is an http-only cookie, which fetch does NOT send by default
    // on some setups. Without this every request is anonymous and the app looks
    // permanently logged out.
    credentials: "include",
  });
  if (res.status === 401) {
    // One place handles an expired session. Otherwise every screen invents its
    // own way of reporting "401: not signed in", and the user sees an error
    // where they should simply see the login box.
    if (onUnauthorized) onUnauthorized();
    throw new Error("Your session has ended. Please sign in again.");
  }
  if (!res.ok) {
    const text = await res.text();
    let detail = text;
    try { detail = JSON.parse(text).detail ?? text; } catch { /* not JSON */ }

    // THE LICENCE LOCK. Recognised by the header rather than the wording, so
    // the message can be rewritten without breaking this. It ends the session
    // the same way an expired one does — a locked installation that still
    // looked signed in would let someone click around a dead app wondering
    // which part had broken.
    if (res.status === 403 && res.headers.get("X-ParaIQ-Locked") === "1") {
      if (onLocked) onLocked(typeof detail === "string" ? detail : "");
      else if (onUnauthorized) onUnauthorized();
    }

    throw new Error(typeof detail === "string" ? detail : `${res.status}`);
  }
  if (res.status === 204) return null;
  return res.json();
}

export const api = {
  // auth
  authState: () => req("GET", "/api/auth/state"),
  // Licence activation. Reachable with no session, because it is what comes
  // before the first account exists.
  activate: (d) => req("POST", "/api/activation", d),
  activationState: () => req("GET", "/api/activation/state"),
  signup: (d) => req("POST", "/api/auth/signup", d),
  login: (d) => req("POST", "/api/auth/login", d),
  logout: () => req("POST", "/api/auth/logout"),
  me: () => req("GET", "/api/auth/me"),
  setActiveTeam: (teamId) => req("POST", "/api/auth/active-team", { team_id: teamId }),
  listTeams: () => req("GET", "/api/auth/teams"),
  // The whole tree in one call: firm, teams, who is in each, what each spent.
  // The screen that shows it is a tree, so it asks for one.
  structure: (days = 30) => req("GET", `/api/auth/structure?days=${days}`),
  createTeam: (name) => req("POST", "/api/auth/teams", { name }),
  listUsers: () => req("GET", "/api/auth/users"),
  createUser: (d) => req("POST", "/api/auth/users", d),
  setUserStatus: (id, status) =>
    req("POST", `/api/auth/users/${id}/status?status=${status}`),
  setPassword: (id, password) =>
    req("POST", `/api/auth/users/${id}/password`, { password }),

  // settings (owner only). Secrets are never returned by getSettings — the
  // server sends a fingerprint, so there is nothing here to leak into the page.
  getSettings: () => req("GET", "/api/settings"),
  saveSettings: (d) => req("POST", "/api/settings", d),
  // refresh=true forces live provider calls instead of using the cached answer.
  settingsStatus: (refresh) =>
    req("GET", `/api/settings/status${refresh ? "?refresh=true" : ""}`),
  testReporting: () => req("POST", "/api/settings/test-reporting"),
  // Pull the task models, provider pins and rates from the control plane now,
  // rather than waiting for the next heartbeat.
  refreshSettings: () => req("POST", "/api/settings/refresh"),
  installInfo: () => req("GET", "/api/settings/install"),

  // backups. Anyone may take one for their own team; only the owner may
  // restore or remove one. The team segment comes from the session server-side,
  // so nothing here needs to pass it.
  // usage. Scope is decided server-side from the session: a member always gets
  // their own team whatever is passed here.
  getUsage: (days, teamId) =>
    req("GET", `/api/usage?days=${days || 30}${teamId ? `&team=${encodeURIComponent(teamId)}` : ""}`),

  listBackups: () => req("GET", "/api/backups"),
  backupCase: (clientId, caseId) =>
    req("POST", `/api/backups/case/${clientId}/${caseId}`),
  backupClient: (clientId) => req("POST", `/api/backups/client/${clientId}`),
  backupTeam: () => req("POST", "/api/backups/team"),
  restoreBackup: (id) => req("POST", `/api/backups/${id}/restore`),
  deleteBackup: (id) => req("DELETE", `/api/backups/${id}`),
  // A plain link, not fetch: the browser handles the download and the session
  // cookie rides along with it.
  backupDownloadUrl: (id) => `/api/backups/${id}/download`,

  // deletes. `confirm` is the typed name — the server refuses without an exact
  // match, so it is a required argument here rather than an optional extra.
  deleteClient: (id, confirm) =>
    req("DELETE", `/api/clients/${id}?confirm=${encodeURIComponent(confirm)}`),
  deleteCase: (clientId, caseId, confirm) =>
    req("DELETE", `/api/clients/${clientId}/cases/${caseId}` +
                  `?confirm=${encodeURIComponent(confirm)}`),
  deleteTeam: (teamId, confirm) =>
    req("DELETE", `/api/teams/${teamId}?confirm=${encodeURIComponent(confirm)}`),
  deleteUser: (userId, confirm) =>
    req("DELETE", `/api/users/${userId}?confirm=${encodeURIComponent(confirm)}`),

  // advisors
  listAdvisors: () => req("GET", "/api/advisors"),
  createAdvisor: (d) => req("POST", "/api/advisors", d),
  deleteAdvisor: (id) => req("DELETE", `/api/advisors/${id}`),

  // clients
  // allTeams is honoured for an OWNER only — the server decides that, not this
  // call. Built with URLSearchParams because an advisor id with a & in it once
  // truncated the query and silently listed every client.
  listClients: (advisorId, allTeams) => {
    const q = new URLSearchParams();
    if (advisorId) q.set("advisor_id", advisorId);
    if (allTeams) q.set("all_teams", "true");
    const qs = q.toString();
    return req("GET", `/api/clients${qs ? `?${qs}` : ""}`);
  },
  getClient: (id) => req("GET", `/api/clients/${id}`),
  createClient: (d) => req("POST", "/api/clients", d),
  updateClient: (id, d) => req("PATCH", `/api/clients/${id}`, d),
  // deleteClient is defined above, with the confirmation argument.

  // cases
  listCases: (clientId) => req("GET", `/api/clients/${clientId}/cases`),
  getCase: (clientId, caseId) =>
    req("GET", `/api/clients/${clientId}/cases/${caseId}`),
  createCase: (clientId, d) =>
    req("POST", `/api/clients/${clientId}/cases`, d),
  // deleteCase is defined above, with the confirmation argument. Two keys
  // with the same name is silent in an object literal — the last one wins,
  // so leaving these here would have sent every delete WITHOUT a
  // confirmation and the server would have refused all of them.

  // ccm
  getCCM: (clientId, caseId) =>
    req("GET", `/api/clients/${clientId}/cases/${caseId}/ccm`),
  saveCCM: (clientId, caseId, ccm) =>
    req("PUT", `/api/clients/${clientId}/cases/${caseId}/ccm`, { ccm }),

  // readiness review (comprehension pass B). The run itself is reviewStreamUrl
  // below — there is no second, blocking way to start one.
  getReview: (clientId, caseId) =>
    req("GET", `/api/clients/${clientId}/cases/${caseId}/review`),
  patchFinding: (clientId, caseId, findingId, patch) =>
    req("PATCH", `/api/clients/${clientId}/cases/${caseId}/review/findings/${findingId}`, patch),
  addFinding: (clientId, caseId, d) =>
    req("POST", `/api/clients/${clientId}/cases/${caseId}/review/findings`, d),

  // chat area
  listChats: () => req("GET", "/api/chat/sessions"),
  createChat: (d) => req("POST", "/api/chat/sessions", d),
  getChat: (chatId) => req("GET", `/api/chat/sessions/${chatId}`),
  patchChat: (chatId, d) => req("PATCH", `/api/chat/sessions/${chatId}`, d),
  deleteChat: (chatId) => req("DELETE", `/api/chat/sessions/${chatId}`),
  listChatCases: () => req("GET", "/api/chat/cases"),
  chatContext: (chatId) => req("GET", `/api/chat/sessions/${chatId}/context`),
  truncateChat: (chatId, keep) =>
    req("POST", `/api/chat/sessions/${chatId}/truncate`, { keep }),
  diagnoseChat: (chatId) => req("POST", `/api/chat/sessions/${chatId}/diagnose`),
  // streaming send — returns the fetch Response; caller reads the SSE body
  sendChat: (chatId, message, modelId) =>
    fetch(`${BASE}/api/chat/sessions/${chatId}/send`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message, model_id: modelId || null }),
    }),

  // extraction
  listUploads: (clientId, caseId) =>
    req("GET", `/api/clients/${clientId}/cases/${caseId}/uploads`),
  uploadFiles: async (clientId, caseId, fileList) => {
    const fd = new FormData();
    for (const f of fileList) fd.append("files", f);
    const res = await fetch(`${BASE}/api/clients/${clientId}/cases/${caseId}/upload`, {
      method: "POST", body: fd,
    });
    if (!res.ok) throw new Error(await res.text());
    return res.json();
  },
  runExtraction: async (clientId, caseId, modelId) => {
    const fd = new FormData();
    fd.append("model_id", modelId);
    const res = await fetch(`${BASE}/api/clients/${clientId}/cases/${caseId}/extract`, {
      method: "POST", body: fd,
    });
    if (!res.ok) throw new Error(await res.text());
    return res.json();
  },
  getExtraction: (clientId, caseId) =>
    req("GET", `/api/clients/${clientId}/cases/${caseId}/extraction`),


  getVerifySource: (clientId, caseId) =>
    req("GET", `/api/clients/${clientId}/cases/${caseId}/verify-source`),

  deleteUpload: (clientId, caseId, filename) =>
    req("DELETE", `/api/clients/${clientId}/cases/${caseId}/uploads/${encodeURIComponent(filename)}`),
  clearUploads: (clientId, caseId) =>
    req("DELETE", `/api/clients/${clientId}/cases/${caseId}/uploads`),
  prepareDocs: (clientId, caseId) =>
    req("POST", `/api/clients/${clientId}/cases/${caseId}/prepare`),
  // Streaming prepare — the GET IS the conversion, so it is opened exactly
  // once per press and closed on the terminator. See Extraction.jsx.
  prepareStreamUrl: (clientId, caseId) =>
    `${BASE}/api/clients/${clientId}/cases/${caseId}/prepare/stream`,
  getPrepared: (clientId, caseId) =>
    req("GET", `/api/clients/${clientId}/cases/${caseId}/prepare`),

  // which prepared documents this case will send to the model. The server is
  // the authority — extraction filters against what is stored here, not against
  // anything the browser holds.
  // A run id names the job so it can actually be stopped. Aborting a fetch or
  // closing an EventSource only stops the browser listening — the server keeps
  // generating and the firm keeps paying. crypto.randomUUID is available in
  // every browser this app supports.
  newRunId: () => (crypto.randomUUID ? crypto.randomUUID()
                                     : String(Date.now()) + Math.random()),
  cancelRun: (runId) => req("POST", `/api/chat/runs/${runId}/cancel`),

  reviewStreamUrl: (clientId, caseId, modelId, effort, runId) => {
    const q = new URLSearchParams({ model_id: modelId || "" });
    if (effort) q.set("reasoning_effort", effort);
    if (runId) q.set("run_id", runId);
    return `${BASE}/api/clients/${clientId}/cases/${caseId}/review/stream?${q}`;
  },

  getSelection: (clientId, caseId) =>
    req("GET", `/api/clients/${clientId}/cases/${caseId}/selection`),
  saveSelection: (clientId, caseId, selected) =>
    req("PUT", `/api/clients/${clientId}/cases/${caseId}/selection`, { selected }),

  // URL of one prepared document, in the rendered form the model receives.
  // A plain URL rather than a fetch: the browser streams it straight into an
  // <iframe>/<img>, so a large PDF never passes through JS memory.
  previewUrl: (clientId, caseId, id) =>
    `${BASE}/api/clients/${clientId}/cases/${caseId}/preview?id=${encodeURIComponent(id)}`,

  // models — availability is verified against each provider's live catalog
  listModels: (visionOnly, includeUnavailable, refresh) => {
    const q = new URLSearchParams();
    if (visionOnly) q.set("vision_only", "true");
    if (includeUnavailable) q.set("include_unavailable", "true");
    if (refresh) q.set("refresh", "true");
    const qs = q.toString();
    return req("GET", `/api/models${qs ? `?${qs}` : ""}`);
  },
};
