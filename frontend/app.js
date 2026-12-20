const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const app = $("#app");
let me = null;
let adminTab = "sops";
let session = null; // current assessment session id
let currentCourse = null; // active course object for the 2-column reader
let lessonIdx = 0;
let pollTimer = null;
const retries = {}; // job id -> function that submits the same upload again
const seenDone = new Set();

// Client-side list caches + search/filter state (instant filtering without losing input focus)
let empSopsCache = [];
let empFilter = { q: "", status: "all", category: "all", sort: "priority" };
let adminSopsCache = [];
let adminSopFilter = { q: "", category: "all", sort: "newest" };
let adminEmpsCache = [];
let adminEmpFilter = { q: "", status: "all", sop: "all", sort: "name" };
let profileCache = null;
let profileFilter = { q: "", status: "all", category: "all" };
let profileOpen = new Set(); // expanded sop_ids in employee profile view

const DEFAULT_CATEGORIES = ["General", "Finance", "Security", "HR", "Operations", "Safety", "Compliance"];

const SEARCH_ICON = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>`;
const ICON_BOOK = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>`;
const ICON_USERS = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>`;
const ICON_SPARK = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.9 5.8L20 11l-6.1 2.2L12 19l-1.9-5.8L4 11l6.1-2.2z"/></svg>`;
const SPEAKER_ICON = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>`;
const MIC_ICON = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" x2="12" y1="19" y2="22"/></svg>`;

const audioCache = {}; // "sopId:version:conceptKey" -> blob URL
let liveSession = null; // active Gemini 4 Live voice tutor state

// ---------- errors ----------
// Technical detail only ever goes to the console. Users see a message, a hint and a reference id.
class ApiError extends Error {
  constructor(info = {}, status = 0) {
    super(info.message || "Something went wrong.");
    this.hint = info.hint; this.code = info.code; this.retryable = info.retryable; this.errorId = info.error_id; this.status = status;
  }
}

const GENERIC = { message: "Something went wrong in the page.", hint: "Reload the page and try again." };

function alertHtml(e, dismissable = true) {
  return `<div class="alert" role="alert"><div class="alert-icon">!</div><div class="alert-body">
    <strong>${esc(e.message)}</strong>${e.hint ? `<div class="hint">${esc(e.hint)}</div>` : ""}
    ${e.errorId ? `<small>Reference: ${esc(e.errorId)}</small>` : ""}</div>
    ${dismissable ? `<button class="ghost small" data-action="dismiss-alert" aria-label="Dismiss">✕</button>` : ""}</div>`;
}

// Show an error inside the element with id `targetId` (e.g. under a form), or as a banner at the top.
function showError(e, targetId) {
  console.error(e);
  if (e && e.handled) return; // already shown (e.g. the session-expired notice on the login page)
  const err = e instanceof ApiError ? e : new ApiError(GENERIC);
  const host = (targetId && document.getElementById(targetId)) || $("#alerts");
  host.innerHTML = alertHtml(err);
}
const clearError = (id) => { const h = document.getElementById(id); if (h) h.innerHTML = ""; };

window.addEventListener("error", (ev) => showError(ev.error || new Error(ev.message)));
window.addEventListener("unhandledrejection", (ev) => showError(ev.reason));

// ---------- helpers ----------
const getToken = () => { try { return localStorage.getItem("token"); } catch { return null; } };
const setToken = (t) => { try { t ? localStorage.setItem("token", t) : localStorage.removeItem("token"); } catch {} };

async function api(path, method = "GET", body) {
  const headers = getToken() ? { Authorization: "Bearer " + getToken() } : {};
  if (body && !(body instanceof FormData)) { headers["Content-Type"] = "application/json"; body = JSON.stringify(body); }
  let res;
  try {
    res = await fetch("/api" + path, { method, headers, body });
  } catch {
    throw new ApiError({ message: "Can't reach the server.", hint: "Check your connection and try again." });
  }
  const data = await res.json().catch(() => null);
  if (res.status === 401 && me) {
    const expired = new ApiError({ message: "Your session has expired.", hint: "Please log in again." }, 401);
    logout(expired);
    expired.handled = true;
    throw expired;
  }
  if (!res.ok) {
    throw new ApiError(data?.error ?? { message: "The server sent an unexpected response.", hint: "Please try again." }, res.status);
  }
  return data;
}

function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.className = ""; t.hidden = false;
  clearTimeout(toast.timer); toast.timer = setTimeout(() => (t.hidden = true), 4000);
}

// Blocking overlay for operations that take longer than 250ms (prevents 1-frame loading flashes).
async function run(msg, fn, errTarget) {
  let shown = false;
  const timer = setTimeout(() => {
    shown = true;
    $("#busy-msg").textContent = msg; $("#busy-steps").innerHTML = ""; $("#busy").hidden = false;
  }, 250);
  try { return await fn(); } catch (e) { showError(e, errTarget); } finally {
    clearTimeout(timer);
    if (shown) $("#busy").hidden = true;
  }
}

// Blocking overlay for one background job, showing the stage it is on right now (used for the employee's course).
async function runJob(title, start, errTarget) {
  const msg = $("#busy-msg"), steps = $("#busy-steps");
  msg.textContent = title + "…"; steps.innerHTML = ""; $("#busy").hidden = false;
  try {
    const { job_id } = await start();
    for (;;) {
      const job = await api("/jobs/" + job_id);
      const done = job.stages.slice(0, -1), current = job.stages[job.stages.length - 1];
      steps.innerHTML = done.map((st) => `<li>${esc(st.text)}</li>`).join("");
      if (job.status === "queued") msg.textContent = "Waiting for a free slot…";
      else if (current) msg.textContent = `${current.text}… (${Math.round(job.elapsed - current.at)}s)`;
      if (job.status === "done") { api("/jobs/" + job_id, "DELETE").catch(() => {}); return job.result; }
      if (job.status === "error") { api("/jobs/" + job_id, "DELETE").catch(() => {}); throw new ApiError(job.error); }
      await new Promise((r) => setTimeout(r, 1000));
    }
  } catch (e) { showError(e, errTarget); } finally { $("#busy").hidden = true; steps.innerHTML = ""; }
}

const val = (id) => document.getElementById(id).value;
const bar = (p) => {
  const pct = p.total ? Math.round((p.mastered / p.total) * 100) : 0;
  return `<div class="bar-wrap"><div class="bar"><i class="m" style="width:${p.total ? (p.mastered / p.total) * 100 : 0}%"></i><i class="f" style="width:${p.total ? (p.failed / p.total) * 100 : 0}%"></i></div><span class="bar-pct">${pct}%</span></div>`;
};
const badge = (s, label) => `<span class="badge ${esc(s)}">${esc(label ?? s)}</span>`;

function catBadge(category) {
  const c = category || "General";
  const k = c.toLowerCase();
  const cls = k.includes("sale") ? "cat-sales"
    : k.includes("market") ? "cat-marketing"
    : k.includes("eng") || k.includes("dev") || k.includes("tech") ? "cat-engineering"
    : k.includes("fin") ? "cat-finance"
    : k.includes("sec") || k.includes("safe") || k.includes("comp") ? "cat-security"
    : k.includes("hr") || k.includes("people") ? "cat-hr"
    : "cat-general";
  return badge(cls, c);
}

function greeting(name) {
  const h = new Date().getHours();
  const part = h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  const first = String(name || "").trim().split(/\s+/)[0] || "there";
  return `${part}, ${first}`;
}

function formatLesson(text) {
  const lines = String(text ?? "").trim().split("\n");
  const last = lines[lines.length - 1] || "";
  if (/^remember:/i.test(last.trim())) {
    const body = lines.slice(0, -1).join("\n").trim();
    return `<div class="lesson-text">${esc(body)}</div><div class="takeaway"><strong>${esc(last.trim().slice(0, 9))}</strong>${esc(last.trim().slice(9))}</div>`;
  }
  return `<div class="lesson-text">${esc(text)}</div>`;
}

function buildForm(files, text, title, category) {
  const fd = new FormData();
  files.forEach((f) => fd.append("files", f));
  fd.append("text", text || "");
  if (title !== undefined) fd.append("title", title);
  if (category !== undefined) fd.append("category", category);
  return fd;
}

// ---------- shell ----------
function initials(name) {
  return String(name || "?").trim().split(/\s+/).slice(0, 2).map((w) => w[0]?.toUpperCase() || "").join("") || "?";
}

function shell() {
  const shellEl = $("#shell");
  if (shellEl) shellEl.classList.toggle("is-login", !me);
  $("#topbar").hidden = !me;
  if (!me) return;
  const orgEl = $("#brand-org");
  if (orgEl) orgEl.textContent = me.org_id;
  $("#who").innerHTML = `<span class="avatar">${esc(initials(me.name))}</span>
    <div class="user-meta"><div class="user-name">${esc(me.name)}</div><div class="user-role">${esc(me.role)}</div></div>`;
  $("#nav").innerHTML = me.role === "admin"
    ? `<div class="side-nav-label">Workspace</div>`
      + [["sops", "SOP Library", ICON_BOOK], ["employees", "Employees", ICON_USERS]].map(([t, lbl, ic]) =>
          `<button data-action="tab" data-tab="${t}" class="${adminTab === t ? "active" : ""}">${ic}<span>${lbl}</span></button>`).join("")
    : `<div class="side-nav-label">Learning</div><button data-action="home" class="active">${ICON_SPARK}<span>My Learning</span></button>`;
}

function logout(notice) {
  stopLiveTutor();
  setToken(null); me = null; currentCourse = null; clearTimeout(pollTimer); shell(); renderLogin();
  if (notice instanceof ApiError) showError(notice, "login-error");
}

function renderLogin() {
  app.innerHTML = `<div class="login-split">
    <section class="login-aside">
      <div class="row">
        <span class="brand-mark" aria-hidden="true">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round">
            <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/>
            <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>
            <path d="M9 7h6M9 11h4"/>
          </svg>
        </span>
        <strong style="font-size:15px">SOP Learning</strong>
      </div>
      <div>
        <h1>SOP training that respects your time.</h1>
        <p>Every employee gets a course tailored to what changed in the SOP and what they actually need to learn or refresh.</p>
        <ul class="login-points">
          <li>New employees learn the SOP first, then verify with an assessment</li>
          <li>When an SOP changes, retention checks catch gaps before the update course</li>
          <li>Missed concepts generate a focused review path — no repeating what you know</li>
        </ul>
      </div>
      <div class="muted" style="color:#64748b">Single-organization workspace</div>
    </section>
    <section class="login-main">
      <form class="login-box stack" id="login-form">
        <div><h2>Sign in</h2><p class="page-sub">Enter your organization ID and account credentials.</p></div>
        <div><label>Organization ID</label><input id="org" placeholder="e.g. acme" required></div>
        <div><label>Email</label><input id="email" type="email" autocomplete="username" placeholder="you@company.com" required></div>
        <div><label>Password</label><input id="password" type="password" autocomplete="current-password" required></div>
        <div id="login-error"></div>
        <button class="full">Sign in</button>
      </form>
    </section>
  </div>`;
}

async function start() {
  if (getToken()) {
    try { me = await api("/auth/me"); } catch { setToken(null); }
  }
  shell();
  if (!me) return renderLogin();
  home();
}

const home = () => { stopLiveTutor(); return me.role === "admin" ? renderAdmin() : renderEmployee(); };

// ---------- admin: SOPs and background uploads ----------
function renderAdmin() {
  shell();
  clearTimeout(pollTimer);
  return run("Loading…", () => (adminTab === "sops" ? renderAdminSops() : renderAdminEmployees()));
}

function openModal(title, bodyHtml, wide = false) {
  const root = $("#modal-root");
  if (!root) return;
  root.innerHTML = `<div class="modal-card ${wide ? "wide" : ""}" role="dialog" aria-modal="true">
    <div class="modal-head">
      <h2>${esc(title)}</h2>
      <button type="button" class="ghost small" data-action="close-modal" aria-label="Close">✕</button>
    </div>
    ${bodyHtml}
  </div>`;
  root.hidden = false;
  const first = root.querySelector("input:not([type='file']), textarea");
  if (first) first.focus();
}

function closeModal() {
  const root = $("#modal-root");
  if (!root) return;
  root.hidden = true;
  root.innerHTML = "";
}

let sopInputMode = "file"; // "file" | "text" for Add SOP modal

function openSopModal(mode = "file") {
  sopInputMode = mode;
  const isFile = mode === "file";
  openModal("Add SOP", `<div class="stack">
    <div class="pill-group" style="align-self:flex-start">
      <button type="button" class="filter-pill ${isFile ? "active" : ""}" data-action="sop-mode" data-mode="file">Upload document</button>
      <button type="button" class="filter-pill ${!isFile ? "active" : ""}" data-action="sop-mode" data-mode="text">Paste text</button>
    </div>
    ${isFile
      ? `<div><label>Documents (.txt, .md, .pdf, .docx)</label>
          <input type="file" id="new-file" multiple accept=".txt,.md,.markdown,.pdf,.docx"></div>
         <div><label>Title (optional for 1 file)</label>
          <input id="new-title" placeholder="e.g. Expense Reimbursement"></div>`
      : `<div><label>Title</label>
          <input id="new-title" placeholder="e.g. Expense Reimbursement" required></div>
         <div><label>SOP text</label><textarea id="new-text" placeholder="Paste full SOP content here…"></textarea></div>`}
    <div><label>Category</label>
      <input id="new-category" list="category-suggestions" placeholder="e.g. Finance, Security, HR" value="General"></div>
    <div id="sop-form-error"></div>
    <div class="row" style="justify-content:flex-end;margin-top:6px">
      <button type="button" class="ghost" data-action="close-modal">Cancel</button>
      <button data-action="create-sop">${isFile ? "Upload &amp; publish" : "Publish SOP"}</button>
    </div>
  </div>`);
}

function openEmpModal() {
  openModal("Add employee", `<div class="stack">
    <div><label>Full name</label><input id="emp-name" placeholder="Jane Doe"></div>
    <div><label>Email</label><input id="emp-email" type="email" placeholder="jane@company.com"></div>
    <div><label>Password (min 6 characters)</label><input id="emp-pass" type="password" placeholder="••••••"></div>
    <div id="emp-form-error"></div>
    <div class="row" style="justify-content:flex-end;margin-top:6px">
      <button type="button" class="ghost" data-action="close-modal">Cancel</button>
      <button data-action="create-employee">Create account</button>
    </div>
  </div>`);
}

async function renderAdminSops() {
  app.innerHTML = `
    <div class="page-head">
      <div><h1>SOP Library</h1><p class="page-sub">Publish SOPs, organize them by category, and upload revised versions.</p></div>
      <button data-action="open-sop-modal">+ Add SOP</button>
    </div>
    <div id="jobs-panel"></div>
    <div id="admin-sop-toolbar"></div>
    <div id="sop-list"></div>
    <datalist id="category-suggestions"></datalist>`;
  await refreshSopList();
  pollJobs();
}

function allCategories(sops) {
  const set = new Set(DEFAULT_CATEGORIES);
  sops.forEach((s) => set.add(s.category || "General"));
  return [...set].sort((a, b) => a.localeCompare(b));
}

function renderAdminSopToolbar() {
  const dl = $("#category-suggestions");
  if (dl) dl.innerHTML = allCategories(adminSopsCache).map((c) => `<option value="${esc(c)}"></option>`).join("");
  const host = $("#admin-sop-toolbar");
  if (!host) return;
  if (!adminSopsCache.length) { host.innerHTML = ""; return; }
  const counts = {};
  adminSopsCache.forEach((s) => { const c = s.category || "General"; counts[c] = (counts[c] || 0) + 1; });
  const cats = Object.keys(counts).sort((a, b) => a.localeCompare(b));
  if (adminSopFilter.category !== "all" && !counts[adminSopFilter.category]) adminSopFilter.category = "all";
  const pills = [["all", "All", adminSopsCache.length], ...cats.map((c) => [c, c, counts[c]])];
  host.innerHTML = `<div class="toolbar">
    <div class="search-wrap">${SEARCH_ICON}<input id="admin-sop-search" placeholder="Search SOPs or categories…" value="${esc(adminSopFilter.q)}"></div>
    <div class="toolbar-controls">
      <div class="pill-group">${pills.map(([k, lbl, cnt]) => `<button type="button" class="filter-pill ${adminSopFilter.category === k ? "active" : ""}" data-action="filter-admin-sops" data-val="${esc(k)}">${esc(lbl)}<span class="pill-count">${cnt}</span></button>`).join("")}</div>
      <select class="toolbar-select" id="admin-sop-sort">
        <option value="newest" ${adminSopFilter.sort === "newest" ? "selected" : ""}>Newest first</option>
        <option value="title" ${adminSopFilter.sort === "title" ? "selected" : ""}>Title A–Z</option>
        <option value="concepts" ${adminSopFilter.sort === "concepts" ? "selected" : ""}>Most concepts</option>
        <option value="version" ${adminSopFilter.sort === "version" ? "selected" : ""}>Highest version</option>
      </select>
    </div>
  </div>`;
}

function paintAdminSopList() {
  const host = $("#sop-list");
  if (!host) return;
  if (!adminSopsCache.length) {
    host.innerHTML = `<div class="empty-state">No SOPs published yet. Upload your first SOP on the right.</div>`;
    return;
  }
  const q = adminSopFilter.q.trim().toLowerCase();
  let list = adminSopsCache.filter((s) => {
    const cat = s.category || "General";
    if (q && !s.title.toLowerCase().includes(q) && !cat.toLowerCase().includes(q)) return false;
    if (adminSopFilter.category !== "all" && cat !== adminSopFilter.category) return false;
    return true;
  });
  if (adminSopFilter.sort === "title") list.sort((a, b) => a.title.localeCompare(b.title));
  else if (adminSopFilter.sort === "concepts") list.sort((a, b) => b.concept_count - a.concept_count);
  else if (adminSopFilter.sort === "version") list.sort((a, b) => b.latest_version - a.latest_version);
  else list.sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)));

  host.innerHTML = list.length ? list.map((s) => `
    <div class="card sop-card" id="sop-${s.id}">
      <div class="row between">
        <div>
          <div class="row" style="gap:8px;margin-bottom:2px"><h2 style="margin:0">${esc(s.title)}</h2>${catBadge(s.category)}</div>
          <span class="muted">Version ${s.latest_version} · ${s.concept_count} concept${s.concept_count === 1 ? "" : "s"}</span>
        </div>
        <div class="row">
          <button class="ghost small" data-action="edit-category-form" data-id="${s.id}" data-cat="${esc(s.category || "General")}">Category</button>
          <button class="ghost small" data-action="view-sop" data-id="${s.id}">Concepts</button>
          <button class="ghost small" data-action="new-version-form" data-id="${s.id}">New version</button>
          <button class="danger small" data-action="delete-sop" data-id="${s.id}">Delete</button>
        </div>
      </div>
      <div class="detail"></div>
    </div>`).join("") : `<div class="empty-state">No SOPs match your search or category filter. <div style="margin-top:10px"><button class="ghost small" data-action="reset-admin-sops">Clear filters</button></div></div>`;
}

function closeSopDetail(id) {
  const detail = document.querySelector(`#sop-${id} .detail`);
  if (!detail) return;
  detail.innerHTML = "";
  detail.dataset.panel = "";
}

function editCategoryForm(id, current) {
  const detail = document.querySelector(`#sop-${id} .detail`);
  if (!detail) return;
  if (detail.dataset.panel === "category") return closeSopDetail(id);
  detail.dataset.panel = "category";
  detail.innerHTML = `<div class="row" style="margin-top:12px">
    <input id="cat-${id}-input" list="category-suggestions" value="${esc(current)}" placeholder="Category name" style="max-width:240px">
    <button class="small" data-action="save-category" data-id="${id}">Save category</button>
    <button class="ghost small" data-action="close-detail" data-id="${id}">Close</button>
  </div>`;
}

async function refreshSopList() {
  if (!$("#sop-list")) return;
  adminSopsCache = await api("/admin/sops");
  renderAdminSopToolbar();
  paintAdminSopList();
}

async function submitSops(files, title, text, category) {
  const r = await api("/admin/sops", "POST", buildForm(files, text, title, category));
  r.jobs.forEach((j, i) => {
    retries[j.job_id] = () => submitSops(files.length ? [files[i]] : [], j.label, text, category);
  });
}

async function submitVersion(sopId, files, text) {
  const r = await api(`/admin/sops/${sopId}/versions`, "POST", buildForm(files, text));
  r.jobs.forEach((j) => { retries[j.job_id] = () => submitVersion(sopId, files, text); });
}

function jobHtml(j) {
  const current = j.stages[j.stages.length - 1];
  const finished = j.stages.slice(0, -1).map((s) => `<div>${esc(s.text)}</div>`).join("");
  if (j.status === "queued") {
    return `<div class="job"><div class="spinner"></div><div class="job-main"><strong>${esc(j.label)}</strong><div class="muted">Waiting for a free slot…</div></div></div>`;
  }
  if (j.status === "running") {
    const secs = Math.round(j.elapsed - (current ? current.at : 0));
    return `<div class="job"><div class="spinner"></div><div class="job-main"><strong>${esc(j.label)}</strong>
      <div>${esc(current ? current.text : "Starting")}… <span class="muted">(${secs}s)</span></div><div class="job-steps">${finished}</div></div></div>`;
  }
  if (j.status === "done") {
    return `<div class="job done"><span class="tick">✓</span><div class="job-main"><strong>${esc(j.label)}</strong>
      <div class="muted">Published: version ${j.result.version}, ${j.result.concepts} concepts</div></div></div>`;
  }
  return `<div class="job"><div class="job-main"><strong>${esc(j.label)} couldn't be processed</strong>${alertHtml(new ApiError(j.error), false)}
    <div class="row" style="margin-top:8px">${j.error?.retryable !== false ? `<button class="small" data-action="retry-job" data-id="${j.id}">Try again</button>` : ""}
    <button class="ghost small" data-action="dismiss-job" data-id="${j.id}">Dismiss</button></div></div></div>`;
}

async function pollJobs() {
  clearTimeout(pollTimer);
  const host = $("#jobs-panel");
  if (!me || me.role !== "admin" || adminTab !== "sops" || !host) return;
  let list;
  try {
    list = await api("/jobs?kind=publish");
  } catch (e) {
    if (e.status === 401) return;
    host.innerHTML = `<p class="muted">Lost connection, retrying…</p>`;
    pollTimer = setTimeout(pollJobs, 4000);
    return;
  }
  host.innerHTML = list.length ? `<div class="card"><h2>Uploads</h2>${list.map(jobHtml).join("")}</div>` : "";
  let refresh = false;
  list.filter((j) => j.status === "done" && !seenDone.has(j.id)).forEach((j) => {
    seenDone.add(j.id); refresh = true;
    setTimeout(() => dismissJob(j.id), 6000);
  });
  if (refresh) refreshSopList().catch((e) => showError(e));
  if (list.some((j) => j.status === "queued" || j.status === "running")) {
    pollTimer = setTimeout(pollJobs, 1500);
  } else if (list.some((j) => j.status === "done")) {
    pollTimer = setTimeout(pollJobs, 2000); // keep going until the finished cards are auto-dismissed
  }
}

async function dismissJob(id) {
  delete retries[id];
  try { await api("/jobs/" + id, "DELETE"); } catch { /* already gone */ }
  pollJobs();
}

async function viewSop(id, forceReload = false) {
  const detail = document.querySelector(`#sop-${id} .detail`);
  if (!detail) return;
  if (!forceReload && detail.dataset.panel === "concepts") return closeSopDetail(id);
  const s = await api("/admin/sops/" + id);
  detail.dataset.panel = "concepts";
  detail.innerHTML = `<div class="row between" style="margin-top:14px;margin-bottom:6px">
      <span class="muted"><strong>${s.concepts.length} concept${s.concepts.length === 1 ? "" : "s"}</strong> in version ${s.latest_version}</span>
      <button class="ghost small" data-action="close-detail" data-id="${id}">Collapse</button>
    </div>
    <table><tr><th>Concept</th><th>Status in v${s.latest_version}</th><th>Detail</th><th style="width:130px">Visual</th></tr>
    ${s.concepts.map((c) => `<tr>
      <td>${esc(c.title)}</td>
      <td>${badge(c.status)}</td>
      <td class="muted">${esc(c.change_note || c.summary)}</td>
      <td><button class="ghost small" data-action="open-visual-studio" data-id="${id}" data-key="${esc(c.key)}" data-title="${esc(c.title)}">${c.has_visual ? "✦ Edit visual" : "+ Add visual"}</button></td>
    </tr>`).join("")}
    ${s.removed.map((k) => `<tr><td>${esc(k)}</td><td>${badge("removed")}</td><td class="muted">Dropped from this version</td><td></td></tr>`).join("")}</table>`;
}

let visualStudioState = null;

function paintVisualStudio() {
  if (!visualStudioState) return;
  const { sopId, conceptKey, conceptTitle, visual, busy } = visualStudioState;
  const hasVis = Boolean(visual && visual.html);
  openModal(`Visual · ${conceptTitle}`, `<div class="stack visual-studio">
    <div id="visual-studio-error"></div>
    ${hasVis
      ? `<div class="visual-stage">
          <iframe id="visual-studio-frame" class="visual-frame tall" sandbox="allow-scripts" title="Concept visual preview"></iframe>
        </div>`
      : `<div class="visual-placeholder">
          <div style="font-weight:600;margin-bottom:4px">No visual generated yet</div>
          <div class="muted">Generate a grounded HTML/SVG diagram for this concept. You can refine it with plain-English feedback before employees see it.</div>
        </div>`}
    <div class="stack" style="gap:8px">
      <label class="field-label" for="visual-feedback">${hasVis ? "Request changes (plain English)" : "Optional design direction"}</label>
      <textarea id="visual-feedback" rows="2" placeholder="${hasVis
        ? "e.g. Turn this into a 3-step flowchart, highlight the $25 receipt rule, or fix a label…"
        : "e.g. Use a clean timeline or before/after comparison card (leave blank for automatic choice)…"}" ${busy ? "disabled" : ""}></textarea>
    </div>
    <div class="row between" style="flex-wrap:wrap;gap:8px">
      <div class="row" style="gap:8px">
        <button data-action="save-visual" data-id="${sopId}" data-key="${esc(conceptKey)}" ${busy ? "disabled" : ""}>
          ${busy ? "Generating…" : hasVis ? "Apply changes" : "Generate visual"}
        </button>
        ${hasVis ? `<button class="ghost small" data-action="regen-visual" data-id="${sopId}" data-key="${esc(conceptKey)}" ${busy ? "disabled" : ""}>Regenerate from scratch</button>` : ""}
      </div>
      <div class="row" style="gap:8px">
        ${hasVis ? `<button class="danger small" data-action="delete-visual" data-id="${sopId}" data-key="${esc(conceptKey)}" ${busy ? "disabled" : ""}>Remove visual</button>` : ""}
        <button class="ghost small" data-action="close-modal">Close</button>
      </div>
    </div>
  </div>`, true);
  if (hasVis) {
    const frame = $("#visual-studio-frame");
    if (frame) frame.srcdoc = visual.html;
  }
}

async function openVisualStudio(sopId, conceptKey, conceptTitle) {
  visualStudioState = { sopId, conceptKey, conceptTitle, visual: null, busy: false };
  const r = await api(`/admin/sops/${sopId}/concepts/${encodeURIComponent(conceptKey)}/visual`);
  visualStudioState.visual = r.visual || null;
  paintVisualStudio();
}

function newVersionForm(id, mode = "file", forceOpen = false) {
  const detail = document.querySelector(`#sop-${id} .detail`);
  if (!detail) return;
  if (!forceOpen && detail.dataset.panel === "version") return closeSopDetail(id);
  detail.dataset.panel = "version";
  detail.dataset.mode = mode;
  const isFile = mode === "file";
  detail.innerHTML = `<div class="stack" style="margin-top:12px">
    <div class="note">Employees keep credit for unchanged concepts and are only re-assessed on what changed.</div>
    <div class="pill-group" style="align-self:flex-start">
      <button type="button" class="filter-pill ${isFile ? "active" : ""}" data-action="ver-mode" data-id="${id}" data-mode="file">Upload document</button>
      <button type="button" class="filter-pill ${!isFile ? "active" : ""}" data-action="ver-mode" data-id="${id}" data-mode="text">Paste text</button>
    </div>
    ${isFile
      ? `<input type="file" id="ver-${id}-file" accept=".txt,.md,.markdown,.pdf,.docx">`
      : `<textarea id="ver-${id}-text" placeholder="Paste the full updated SOP text…"></textarea>`}
    <div id="ver-${id}-error"></div>
    <div class="row">
      <button data-action="add-version" data-id="${id}">Publish new version</button>
      <button class="ghost small" data-action="close-detail" data-id="${id}">Close</button>
    </div></div>`;
}

// ---------- admin: employees ----------
function empCompletion(emp, sopId = "all") {
  const list = sopId === "all" ? emp.progress : emp.progress.filter((p) => p.sop_id === sopId);
  const total = list.reduce((a, p) => a + p.total, 0);
  const mastered = list.reduce((a, p) => a + p.mastered, 0);
  const failed = list.reduce((a, p) => a + p.failed, 0);
  const pending = list.reduce((a, p) => a + p.pending, 0);
  return { list, total, mastered, failed, pending, ratio: total ? mastered / total : 1 };
}

function renderAdminEmpToolbar() {
  const host = $("#admin-emp-toolbar");
  if (!host) return;
  if (!adminEmpsCache.length) { host.innerHTML = ""; return; }
  const sopOpts = adminEmpsCache[0]?.progress || [];
  const stats = adminEmpsCache.map((e) => empCompletion(e, adminEmpFilter.sop));
  const needsCount = stats.filter((s) => s.failed > 0 || s.pending > 0).length;
  const failedCount = stats.filter((s) => s.failed > 0).length;
  const doneCount = stats.filter((s) => s.failed === 0 && s.pending === 0).length;
  const pills = [
    ["all", "All", adminEmpsCache.length],
    ["attention", "Needs attention", needsCount],
    ["failed", "Has failed", failedCount],
    ["done", "Up to date", doneCount],
  ];
  host.innerHTML = `<div class="toolbar">
    <div class="search-wrap">${SEARCH_ICON}<input id="admin-emp-search" placeholder="Search name or email…" value="${esc(adminEmpFilter.q)}"></div>
    <div class="toolbar-controls">
      <div class="pill-group">${pills.map(([k, lbl, cnt]) => `<button type="button" class="filter-pill ${adminEmpFilter.status === k ? "active" : ""}" data-action="filter-admin-emps" data-val="${k}">${lbl}<span class="pill-count">${cnt}</span></button>`).join("")}</div>
      ${sopOpts.length > 1 ? `<select class="toolbar-select" id="admin-emp-sop">
        <option value="all" ${adminEmpFilter.sop === "all" ? "selected" : ""}>All SOPs</option>
        ${sopOpts.map((p) => `<option value="${esc(p.sop_id)}" ${adminEmpFilter.sop === p.sop_id ? "selected" : ""}>${esc(p.title)}</option>`).join("")}
      </select>` : ""}
      <select class="toolbar-select" id="admin-emp-sort">
        <option value="name" ${adminEmpFilter.sort === "name" ? "selected" : ""}>Name A–Z</option>
        <option value="low" ${adminEmpFilter.sort === "low" ? "selected" : ""}>Lowest completion</option>
        <option value="high" ${adminEmpFilter.sort === "high" ? "selected" : ""}>Highest completion</option>
      </select>
    </div>
  </div>`;
}

function paintAdminEmpTable() {
  const tbody = $("#emp-table-body");
  if (!tbody) return;
  if (!adminEmpsCache.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted" style="text-align:center;padding:32px">No employees yet.</td></tr>`;
    return;
  }
  const q = adminEmpFilter.q.trim().toLowerCase();
  let rows = adminEmpsCache.map((e) => ({ e, c: empCompletion(e, adminEmpFilter.sop) })).filter(({ e, c }) => {
    if (q && !e.name.toLowerCase().includes(q) && !e.email.toLowerCase().includes(q)) return false;
    if (adminEmpFilter.status === "attention" && !(c.failed > 0 || c.pending > 0)) return false;
    if (adminEmpFilter.status === "failed" && !(c.failed > 0)) return false;
    if (adminEmpFilter.status === "done" && (c.failed > 0 || c.pending > 0)) return false;
    return true;
  });
  if (adminEmpFilter.sort === "low") rows.sort((a, b) => a.c.ratio - b.c.ratio);
  else if (adminEmpFilter.sort === "high") rows.sort((a, b) => b.c.ratio - a.c.ratio);
  else rows.sort((a, b) => a.e.name.localeCompare(b.e.name));

  tbody.innerHTML = rows.length ? rows.map(({ e, c }) => {
    const sopsDone = c.list.filter((p) => p.failed === 0 && p.pending === 0).length;
    const statusKey = c.failed > 0 ? "failed" : c.pending > 0 ? "pending" : "mastered";
    const statusLabel = c.failed > 0 ? `${c.failed} to review` : c.pending > 0 ? `${c.pending} pending` : "Up to date";
    return `<tr class="clickable-row" data-action="profile" data-id="${e.id}" title="Click to view employee profile">
      <td><strong>${esc(e.name)}</strong><br><span class="muted">${esc(e.email)}</span></td>
      <td style="min-width:150px"><div class="muted">${c.mastered}/${c.total} concepts</div>${bar({ total: c.total, mastered: c.mastered, failed: c.failed })}</td>
      <td class="muted" style="white-space:nowrap">${sopsDone}/${c.list.length} up to date</td>
      <td>${badge(statusKey, statusLabel)}</td>
      <td><button class="danger small" data-action="delete-employee" data-id="${e.id}" data-name="${esc(e.name)}">Delete</button></td>
    </tr>`;
  }).join("") : `<tr><td colspan="5" class="muted" style="text-align:center;padding:32px">No employees match your filter. <button class="ghost small" style="margin-left:8px" data-action="reset-admin-emps">Clear filters</button></td></tr>`;
}

async function renderAdminEmployees() {
  adminEmpsCache = await api("/admin/employees");
  app.innerHTML = `
    <div class="page-head">
      <div><h1>Employees</h1><p class="page-sub">Click any employee row to inspect their SOP breakdown and assessment history.</p></div>
      <button data-action="open-emp-modal">+ Add employee</button>
    </div>
    <div id="admin-emp-toolbar"></div>
    <div class="card" style="padding:0;overflow:hidden">
      <table>
        <thead><tr><th>Employee</th><th>Mastery</th><th>SOPs</th><th>Status</th><th></th></tr></thead>
        <tbody id="emp-table-body"></tbody>
      </table>
    </div>`;
  renderAdminEmpToolbar();
  paintAdminEmpTable();
}

function profileSopState(s) {
  if (s.failed > 0) return "failed";
  if (s.pending > 0) return "pending";
  return "mastered";
}

function renderProfileToolbar() {
  const host = $("#profile-toolbar");
  if (!host || !profileCache) return;
  const sops = profileCache.sops;
  if (!sops.length) { host.innerHTML = ""; return; }
  const counts = { all: sops.length, failed: 0, pending: 0, mastered: 0 };
  sops.forEach((s) => counts[profileSopState(s)]++);
  const cats = [...new Set(sops.map((s) => s.category || "General"))].sort((a, b) => a.localeCompare(b));
  if (profileFilter.category !== "all" && !cats.includes(profileFilter.category)) profileFilter.category = "all";
  const pills = [
    ["all", "All", counts.all],
    ["failed", "Needs review", counts.failed],
    ["pending", "Pending", counts.pending],
    ["mastered", "Up to date", counts.mastered],
  ];
  const allOpen = sops.length > 0 && sops.every((s) => profileOpen.has(s.sop_id));
  host.innerHTML = `<div class="toolbar">
    <div class="search-wrap">${SEARCH_ICON}<input id="profile-search" placeholder="Search SOPs or concepts…" value="${esc(profileFilter.q)}"></div>
    <div class="toolbar-controls">
      <div class="pill-group">${pills.map(([k, lbl, cnt]) => `<button type="button" class="filter-pill ${profileFilter.status === k ? "active" : ""}" data-action="filter-profile" data-val="${k}">${lbl}<span class="pill-count">${cnt}</span></button>`).join("")}</div>
      ${cats.length > 1 ? `<select class="toolbar-select" id="profile-cat">
        <option value="all" ${profileFilter.category === "all" ? "selected" : ""}>All categories</option>
        ${cats.map((c) => `<option value="${esc(c)}" ${profileFilter.category === c ? "selected" : ""}>${esc(c)}</option>`).join("")}
      </select>` : ""}
      <button type="button" class="ghost small" data-action="toggle-profile-all">${allOpen ? "Collapse all" : "Expand all"}</button>
    </div>
  </div>`;
}

function paintProfileSops() {
  const host = $("#profile-sops");
  if (!host || !profileCache) return;
  const sops = profileCache.sops;
  if (!sops.length) {
    host.innerHTML = `<div class="empty-state">No SOPs published yet.</div>`;
    return;
  }
  const q = profileFilter.q.trim().toLowerCase();
  const filtered = sops.filter((s) => {
    const cat = s.category || "General";
    const st = profileSopState(s);
    if (profileFilter.status !== "all" && st !== profileFilter.status) return false;
    if (profileFilter.category !== "all" && cat !== profileFilter.category) return false;
    if (q) {
      const hitSop = s.title.toLowerCase().includes(q) || cat.toLowerCase().includes(q);
      const hitConcept = s.concepts.some((c) => c.title.toLowerCase().includes(q));
      if (!hitSop && !hitConcept) return false;
    }
    return true;
  });

  if (!filtered.length) {
    host.innerHTML = `<div class="empty-state">No SOPs match your filter. <div style="margin-top:10px"><button class="ghost small" data-action="reset-profile">Clear filters</button></div></div>`;
    return;
  }

  host.innerHTML = filtered.map((s) => {
    const st = profileSopState(s);
    const label = st === "failed" ? `${s.failed} failed` : st === "pending" ? `${s.pending} pending` : "Up to date";
    const isOpen = profileOpen.has(s.sop_id) || Boolean(q && s.concepts.some((c) => c.title.toLowerCase().includes(q)));
    const concepts = q && !s.title.toLowerCase().includes(q)
      ? s.concepts.filter((c) => c.title.toLowerCase().includes(q))
      : s.concepts;
    return `<div class="acc-item ${isOpen ? "open" : ""}">
      <button type="button" class="acc-head" data-action="toggle-profile-sop" data-id="${s.sop_id}">
        <div class="acc-left">
          <span class="acc-caret">▸</span>
          <div style="min-width:0">
            <div class="row" style="gap:7px"><span class="acc-title">${esc(s.title)}</span>${catBadge(s.category)}<span class="muted">v${s.version}</span></div>
          </div>
        </div>
        <div class="acc-right">
          <span class="muted" style="font-size:12.5px">${s.mastered}/${s.total}</span>
          <div class="acc-bar"><div class="bar"><i class="m" style="width:${s.total ? (s.mastered / s.total) * 100 : 0}%"></i><i class="f" style="width:${s.total ? (s.failed / s.total) * 100 : 0}%"></i></div></div>
          ${badge(st, label)}
        </div>
      </button>
      ${isOpen ? `<div class="acc-body">
        <table>
          <thead><tr><th>Concept</th><th style="width:110px">Status</th></tr></thead>
          <tbody>${concepts.map((c) => `<tr><td>${esc(c.title)}</td><td>${badge(c.state)}</td></tr>`).join("")}</tbody>
        </table>
      </div>` : ""}
    </div>`;
  }).join("");
}

async function renderProfile(id) {
  profileCache = await api("/admin/employees/" + id);
  profileFilter = { q: "", status: "all", category: "all" };
  profileOpen = new Set();
  const p = profileCache;
  const totalConcepts = p.sops.reduce((a, s) => a + s.total, 0);
  const masteredConcepts = p.sops.reduce((a, s) => a + s.mastered, 0);
  const doneSops = p.sops.filter((s) => s.failed === 0 && s.pending === 0).length;
  app.innerHTML = `
    <div class="page-head">
      <div>
        <button class="ghost small" data-action="tab" data-tab="employees" style="margin-bottom:10px">← Employees</button>
        <div class="row" style="gap:12px">
          <span class="avatar" style="width:40px;height:40px;font-size:14px">${esc(initials(p.user.name))}</span>
          <div>
            <h1 style="margin:0">${esc(p.user.name)}</h1>
            <p class="page-sub">${esc(p.user.email)}</p>
          </div>
        </div>
      </div>
      <div class="row">
        <span class="badge mastered">${masteredConcepts}/${totalConcepts} concepts mastered</span>
        <span class="badge">${doneSops}/${p.sops.length} SOPs up to date</span>
      </div>
    </div>
    <div class="split-layout">
      <div>
        <div id="profile-toolbar"></div>
        <div id="profile-sops"></div>
      </div>
      <aside class="card sticky-panel">
        <div class="row between" style="margin-bottom:8px">
          <h2 style="margin:0">Recent assessments</h2>
          <span class="muted">${p.attempts.length}</span>
        </div>
        ${p.attempts.length ? p.attempts.map((a) => `<div class="attempt-item">
          <div style="min-width:0">
            <div style="font-weight:600;font-size:13.5px">${esc(a.sop_title)} <span class="muted">v${a.version}</span></div>
            <div class="muted" style="font-size:12px">${esc(new Date(a.created_at).toLocaleString())}</div>
          </div>
          ${badge(a.passed === a.total ? "passed" : "failed", `${a.passed}/${a.total}`)}
        </div>`).join("") : `<p class="muted" style="margin:8px 0 0">No assessment attempts yet.</p>`}
      </aside>
    </div>`;
  renderProfileToolbar();
  paintProfileSops();
}

// ---------- employee ----------
function sopMeta(s) {
  const isNew = !s.has_history && s.pending > 0;
  const needsPre = Boolean(s.needs_preassessment);
  const isUpdateCourse = s.has_history && s.pending > 0 && !needsPre;
  const toLearn = s.pending + s.failed;
  const status = needsPre ? "pending" : s.failed && !s.pending ? "failed" : isNew ? "added" : toLearn ? "pending" : "mastered";
  const label = needsPre
    ? "Update · pre-assessment"
    : isNew
      ? `New · ${s.pending} concept${s.pending === 1 ? "" : "s"}`
      : isUpdateCourse
        ? `${toLearn} to learn`
        : s.failed
          ? `${s.failed} to review`
          : "Up to date";
  const guidance = needsPre
    ? `SOP updated (${s.pending} new/changed). Take a quick pre-assessment on ${s.stale_mastered} existing concept${s.stale_mastered === 1 ? "" : "s"} to check for any gaps before your update course.`
    : isNew
      ? "Start by learning the SOP concepts, then verify with the assessment."
      : isUpdateCourse
        ? `Your update course covers ${s.pending} new/changed concept${s.pending === 1 ? "" : "s"}${s.failed ? ` plus ${s.failed} existing concept${s.failed === 1 ? "" : "s"} to refresh` : ""}.`
        : s.failed
          ? "Review the concepts you missed in your course, then retake the assessment."
          : "You've mastered all concepts on the current version.";
  const actionsHtml = needsPre
    ? `<button data-action="pre-assess" data-id="${s.sop_id}">Take pre-assessment</button>`
    : isNew
      ? `<button data-action="course" data-id="${s.sop_id}">Start course</button>`
      : isUpdateCourse
        ? `<button data-action="course" data-id="${s.sop_id}">Start update course (${toLearn})</button>
           <button class="ghost" data-action="assess" data-id="${s.sop_id}">Take assessment</button>`
        : s.failed
          ? `<button data-action="course" data-id="${s.sop_id}">Review my course (${s.failed})</button>
             <button class="ghost" data-action="assess" data-id="${s.sop_id}">Retake assessment</button>`
          : "";
  const steps = needsPre
    ? [["Pre-assessment", "current"], ["Update course", ""], ["Assessment", ""]]
    : isUpdateCourse
      ? [["Pre-assessment", "done"], ["Update course", "current"], ["Assessment", ""]]
      : isNew
        ? [["Learn SOP", "current"], ["Assessment", ""], ["Up to date", ""]]
        : s.failed
          ? [["Review missed", "current"], ["Retake assessment", ""], ["Up to date", ""]]
          : [["Learn SOP", "done"], ["Assessment", "done"], ["Up to date", "done"]];
  return { status, label, guidance, actionsHtml, steps, needsAction: Boolean(actionsHtml) };
}

function progressRing(s) {
  const pct = s.total ? Math.round((s.mastered / s.total) * 100) : 0;
  const r = 46, c = 2 * Math.PI * r;
  const offset = c * (1 - pct / 100);
  return `<div class="ring-box">
    <div class="ring-wrap">
      <svg class="ring-svg" viewBox="0 0 112 112" aria-hidden="true">
        <circle class="ring-track" cx="56" cy="56" r="${r}"></circle>
        <circle class="ring-fill" cx="56" cy="56" r="${r}" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${offset.toFixed(1)}"></circle>
      </svg>
      <div class="ring-center"><div class="ring-pct">${pct}%</div><div class="ring-sub">${s.mastered}/${s.total}</div></div>
    </div>
    <div class="muted" style="font-size:12px">Mastered</div>
  </div>`;
}

function renderEmpToolbar() {
  const host = $("#emp-toolbar");
  if (!host) return;
  if (!empSopsCache.length) { host.innerHTML = ""; return; }
  const items = empSopsCache.map((s) => ({ s, m: sopMeta(s) }));
  const actionCount = items.filter((x) => x.m.needsAction).length;
  const doneCount = items.filter((x) => !x.m.needsAction).length;
  const cats = [...new Set(empSopsCache.map((s) => s.category || "General"))].sort((a, b) => a.localeCompare(b));
  if (empFilter.category !== "all" && !cats.includes(empFilter.category)) empFilter.category = "all";
  const pills = [
    ["all", "All", items.length],
    ["action", "Action needed", actionCount],
    ["done", "Up to date", doneCount],
  ];
  host.innerHTML = `<div class="toolbar">
    <div class="search-wrap">${SEARCH_ICON}<input id="emp-search" placeholder="Search SOPs or categories…" value="${esc(empFilter.q)}"></div>
    <div class="toolbar-controls">
      <div class="pill-group">${pills.map(([k, lbl, cnt]) => `<button type="button" class="filter-pill ${empFilter.status === k ? "active" : ""}" data-action="filter-emp-sops" data-val="${k}">${lbl}<span class="pill-count">${cnt}</span></button>`).join("")}</div>
      ${cats.length > 1 ? `<select class="toolbar-select" id="emp-cat">
        <option value="all" ${empFilter.category === "all" ? "selected" : ""}>All categories</option>
        ${cats.map((c) => `<option value="${esc(c)}" ${empFilter.category === c ? "selected" : ""}>${esc(c)}</option>`).join("")}
      </select>` : ""}
      <select class="toolbar-select" id="emp-sort">
        <option value="priority" ${empFilter.sort === "priority" ? "selected" : ""}>Needs attention first</option>
        <option value="title" ${empFilter.sort === "title" ? "selected" : ""}>Title A–Z</option>
        <option value="low" ${empFilter.sort === "low" ? "selected" : ""}>Progress: low → high</option>
        <option value="high" ${empFilter.sort === "high" ? "selected" : ""}>Progress: high → low</option>
      </select>
    </div>
  </div>`;
}

function paintEmpSops() {
  const host = $("#emp-sops-content");
  if (!host) return;
  if (!empSopsCache.length) {
    host.innerHTML = `<div class="empty-state">No SOPs have been published yet.</div>`;
    return;
  }
  const q = empFilter.q.trim().toLowerCase();
  const filtering = Boolean(q || empFilter.status !== "all" || empFilter.category !== "all" || empFilter.sort !== "priority");
  let items = empSopsCache.map((s) => ({ s, m: sopMeta(s), pct: s.total ? s.mastered / s.total : 1 })).filter(({ s, m }) => {
    const cat = s.category || "General";
    if (q && !s.title.toLowerCase().includes(q) && !cat.toLowerCase().includes(q)) return false;
    if (empFilter.status === "action" && !m.needsAction) return false;
    if (empFilter.status === "done" && m.needsAction) return false;
    if (empFilter.category !== "all" && cat !== empFilter.category) return false;
    return true;
  });

  if (empFilter.sort === "title") items.sort((a, b) => a.s.title.localeCompare(b.s.title));
  else if (empFilter.sort === "low") items.sort((a, b) => a.pct - b.pct);
  else if (empFilter.sort === "high") items.sort((a, b) => b.pct - a.pct);
  else items.sort((a, b) => Number(b.m.needsAction) - Number(a.m.needsAction) || a.pct - b.pct);

  if (!items.length) {
    host.innerHTML = `<div class="empty-state">No SOPs match your search or filter. <div style="margin-top:10px"><button class="ghost small" data-action="reset-emp-sops">Clear filters</button></div></div>`;
    return;
  }

  const focus = !filtering ? items.find((x) => x.m.needsAction) : null;
  const rest = focus ? items.filter((x) => x !== focus) : items;

  const heroHtml = focus ? `<div class="hero-card">
    <div>
      <div class="row" style="gap:8px;margin-bottom:6px"><span class="hero-eyebrow" style="margin:0">Next up · Version ${focus.s.version}</span>${catBadge(focus.s.category)}</div>
      <h2 class="hero-title">${esc(focus.s.title)}</h2>
      <div class="stepper">${focus.m.steps.map(([name, st], idx) => `${idx ? `<span class="step-sep">→</span>` : ""}<span class="step-pill ${st}">${esc(name)}</span>`).join("")}</div>
      <p class="hero-desc">${esc(focus.m.guidance)}</p>
      <div class="row">${focus.m.actionsHtml}</div>
    </div>
    ${progressRing(focus.s)}
  </div>` : "";

  const gridHtml = rest.length ? `
    ${focus ? `<div class="section-label">All other SOPs</div>` : ""}
    <div class="sop-grid">${rest.map(({ s, m }) => `
      <div class="sop-tile">
        <div>
          <div class="row between" style="align-items:flex-start">
            <div>
              <div class="row" style="gap:7px;margin-bottom:3px"><h2 style="margin:0">${esc(s.title)}</h2>${catBadge(s.category)}</div>
              <div class="sop-tile-meta">Version ${s.version} · ${s.mastered}/${s.total} mastered</div>
            </div>
            ${badge(m.status, m.label)}
          </div>
          ${bar(s)}
          <p class="sop-tile-guidance">${esc(m.guidance)}</p>
        </div>
        ${m.actionsHtml ? `<div class="row">${m.actionsHtml}</div>` : ""}
      </div>`).join("")}</div>` : "";

  host.innerHTML = `${heroHtml}${gridHtml}`;
}

async function renderEmployee() {
  shell();
  await run("Loading…", async () => {
    empSopsCache = await api("/employee/sops");
    app.innerHTML = `<div class="page-head"><div><h1>${esc(greeting(me.name))}</h1><p class="page-sub">Focus only on what you still need to learn or refresh.</p></div></div>
      <div id="emp-toolbar"></div>
      <div id="emp-sops-content"></div>`;
    renderEmpToolbar();
    paintEmpSops();
  });
}

async function renderAssessment(id, kind = "assess") {
  const a = await api(`/employee/sops/${id}/assessment${kind === "pre" ? "?kind=pre" : ""}`);
  session = a.session_id;
  if (!a.questions.length) { toast("Nothing left to assess on this SOP"); return renderEmployee(); }
  const total = a.questions.length;
  const isPre = a.kind === "pre";
  const heading = isPre ? `${a.title} · Pre-assessment` : `${a.title} · Assessment`;
  const subtitle = isPre
    ? "Checking what you still remember from previous training so your update course covers any gaps alongside the new changes."
    : "Only concepts you haven't mastered on the current version are included.";
  const letters = ["A", "B", "C", "D", "E", "F"];
  app.innerHTML = `
    <div class="page-head">
      <div>
        <button class="ghost small" data-action="home" style="margin-bottom:10px">← Back to my learning</button>
        <h1>${esc(heading)}</h1>
        <p class="page-sub">${esc(subtitle)}</p>
      </div>
    </div>
    <div class="quiz-layout" id="quiz" data-id="${id}" data-total="${total}">
      <aside class="qnav-card">
        <div class="row between"><h3>Questions</h3><span class="muted" id="quiz-progress">0 / ${total}</span></div>
        <div class="bar-wrap" style="margin:6px 0 4px"><div class="bar"><i class="p" id="quiz-bar" style="width:0%"></i></div></div>
        <div class="qnav-grid">
          ${a.questions.map((q, idx) => `<button type="button" class="qnav-dot" data-action="jump-q" data-idx="${idx}" data-q="${q.id}">${idx + 1}</button>`).join("")}
        </div>
        <div id="quiz-error"></div>
        <button class="full" data-action="submit-quiz">Submit answers</button>
      </aside>
      <div>
        ${a.questions.map((q, idx) => `<div class="q-card" id="q-card-${idx}">
          <div class="q-meta"><span class="q-num">Question ${idx + 1}</span><span>${esc(q.concept_title)}</span></div>
          <strong class="q-prompt">${esc(q.question)}</strong>
          ${q.options.map((o, i) => `<label class="opt"><input type="radio" name="${q.id}" value="${i}"><span class="opt-letter">${letters[i] || i + 1}</span><span>${esc(o)}</span></label>`).join("")}
        </div>`).join("")}
      </div>
    </div>`;
}

function renderResults(r) {
  const failed = r.results.filter((x) => !x.passed);
  const passedCount = r.results.length - failed.length;
  const isPre = r.kind === "pre";
  const toLearn = r.progress.pending + r.progress.failed;
  const summary = isPre
    ? `Pre-assessment complete: retained ${passedCount} of ${r.results.length} existing concept${r.results.length === 1 ? "" : "s"}.${failed.length ? ` ${failed.length} forgotten concept${failed.length === 1 ? "" : "s"} added to your update course.` : ""}`
    : `Passed ${passedCount} of ${r.results.length} concept${r.results.length === 1 ? "" : "s"} tested.`;
  const nextCta = isPre && toLearn
    ? `<button data-action="course" data-id="${r.sop_id}">Start update course (${toLearn} concept${toLearn === 1 ? "" : "s"})</button>`
    : failed.length
      ? `<button data-action="course" data-id="${r.sop_id}">Review my course (${failed.length} concept${failed.length > 1 ? "s" : ""})</button>`
      : `<span class="badge mastered" style="padding:6px 12px;font-size:13px">All tested concepts mastered</span>`;
  app.innerHTML = `<div class="page-head"><div><h1>${isPre ? "Pre-assessment results" : "Assessment results"}</h1><p class="page-sub">${esc(summary)}</p></div></div>
    <div class="card" style="max-width:760px">${r.results.map((x) => `<div style="padding:14px 0;border-bottom:1px solid var(--line)">
      <div class="row between"><strong>${esc(x.concept_title)}</strong>${badge(x.passed ? "passed" : "failed")}</div>
      ${x.missed.map((m) => `<div class="missed"><strong>${esc(m.question)}</strong><br>Your answer: ${esc(m.your_answer ?? "(none)")}<div class="muted" style="margin-top:4px">Review this concept in your course to learn the correct rule.</div></div>`).join("")}</div>`).join("")}</div>
    <div class="row">${nextCta}
    <button class="ghost" data-action="home">Back to my learning</button></div>`;
}

// ---------- lesson audio (gemini-3.8-flash-tts) & live voice tutor (gemini-4-live) ----------
async function playLessonAudio(sopId, conceptKey, version) {
  const key = `${sopId}:${version}:${conceptKey}`;
  const host = $("#lesson-audio-bar");
  if (!host) return;
  if (audioCache[key]) {
    host.innerHTML = `<audio controls autoplay src="${audioCache[key]}"></audio>`;
    return;
  }
  host.innerHTML = `<div class="spinner" style="width:16px;height:16px;border-width:2px"></div><span class="muted">Generating audio narration…</span>`;
  try {
    const res = await fetch(`/api/employee/sops/${sopId}/lessons/${encodeURIComponent(conceptKey)}/audio`, {
      headers: getToken() ? { Authorization: "Bearer " + getToken() } : {},
    });
    if (!res.ok) {
      const data = await res.json().catch(() => null);
      throw new ApiError(data?.error ?? { message: "Couldn't generate lesson audio." }, res.status);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    audioCache[key] = url;
    if ($("#lesson-audio-bar")) {
      $("#lesson-audio-bar").innerHTML = `<audio controls autoplay src="${url}"></audio>`;
    }
  } catch (e) {
    if ($("#lesson-audio-bar")) {
      $("#lesson-audio-bar").innerHTML = `<button class="ghost small" data-action="play-audio" data-id="${sopId}" data-key="${esc(conceptKey)}" data-ver="${version}">${SPEAKER_ICON} Listen to lesson</button><span class="muted">Audio unavailable right now</span>`;
    }
    showError(e);
  }
}

function downsampleTo16kPcm(float32, inputRate) {
  const ratio = inputRate / 16000;
  const outLen = Math.max(1, Math.floor(float32.length / ratio));
  const pcm = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const idx = Math.min(float32.length - 1, Math.floor(i * ratio));
    const s = Math.max(-1, Math.min(1, float32[idx]));
    pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return pcm.buffer;
}

function stopLiveTutor() {
  if (!liveSession) return;
  const s = liveSession;
  liveSession = null;
  if (s.rafId) cancelAnimationFrame(s.rafId);
  try { s.processor?.disconnect(); } catch {}
  try { s.source?.disconnect(); } catch {}
  try { s.stream?.getTracks().forEach((t) => t.stop()); } catch {}
  try { s.sources?.forEach((n) => { try { n.stop(); } catch {} }); } catch {}
  try { s.inCtx?.close(); } catch {}
  try { s.outCtx?.close(); } catch {}
  try { if (s.ws && s.ws.readyState < 2) s.ws.close(); } catch {}
  const card = $("#tutor-card");
  if (card) {
    card.classList.remove("active");
    const st = $("#tutor-status");
    if (st) st.innerHTML = `<span class="pulse-dot"></span>Ask questions about this concept out loud`;
    const btn = $("#tutor-toggle");
    if (btn) { btn.textContent = "Start voice tutor"; btn.className = "small"; }
    const controls = $("#tutor-live-controls");
    if (controls) controls.hidden = true;
  }
}

function appendTutorMsg(role, text) {
  const log = $("#tutor-log");
  if (!log || !text) return;
  const last = log.lastElementChild;
  if (last && last.dataset.role === role && last.dataset.open === "1") {
    last.textContent += text;
  } else {
    const div = document.createElement("div");
    div.className = `tutor-msg ${role}`;
    div.dataset.role = role;
    div.dataset.open = "1";
    div.textContent = text;
    log.appendChild(div);
  }
  log.scrollTop = log.scrollHeight;
}

function closeTutorTurn() {
  const log = $("#tutor-log");
  if (!log) return;
  log.querySelectorAll("[data-open='1']").forEach((el) => (el.dataset.open = "0"));
}

async function startLiveTutor(sopId, conceptKey) {
  if (liveSession) { stopLiveTutor(); return; }
  const card = $("#tutor-card");
  const st = $("#tutor-status");
  const btn = $("#tutor-toggle");
  const controls = $("#tutor-live-controls");
  const log = $("#tutor-log");
  if (log) log.innerHTML = "";
  if (card) card.classList.add("active");
  if (st) st.innerHTML = `<span class="pulse-dot"></span>Connecting to voice tutor…`;
  if (btn) { btn.textContent = "End session"; btn.className = "danger small"; }

  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${proto}//${location.host}/api/auth/live/${encodeURIComponent(sopId)}/${encodeURIComponent(conceptKey)}?token=${encodeURIComponent(getToken() || "")}`;
  const ws = new WebSocket(wsUrl);
  ws.binaryType = "arraybuffer";

  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  const outCtx = new AudioCtx({ sampleRate: 24000 });
  const outAnalyser = outCtx.createAnalyser();
  outAnalyser.fftSize = 256;
  outAnalyser.connect(outCtx.destination);
  const outBins = new Uint8Array(outAnalyser.frequencyBinCount);

  const state = {
    ws, outCtx, outAnalyser, inCtx: null, stream: null, source: null, processor: null,
    nextTime: 0, sources: [], muted: false, micLevel: 0, orbLevel: 0, mode: "connecting", rafId: 0,
  };
  liveSession = state;

  function setOrbMode(mode, caption) {
    state.mode = mode;
    const orb = $("#voice-orb");
    const cap = $("#orb-caption");
    if (orb) {
      orb.classList.toggle("speaking", mode === "speaking");
      orb.classList.toggle("muted", state.muted && mode !== "speaking");
    }
    if (cap && caption) cap.textContent = caption;
  }

  function animateOrb() {
    if (liveSession !== state) return;
    let target = 0.08;
    if (state.sources.length > 0) {
      outAnalyser.getByteTimeDomainData(outBins);
      let sum = 0;
      for (let i = 0; i < outBins.length; i++) {
        const v = (outBins[i] - 128) / 128;
        sum += v * v;
      }
      target = Math.min(1, Math.sqrt(sum / outBins.length) * 3.8);
      if (state.mode !== "speaking") setOrbMode("speaking", "Tutor is speaking…");
    } else if (!state.muted && state.mode === "listening") {
      target = Math.min(1, state.micLevel * 3.2);
    } else if (state.mode === "connecting") {
      target = 0.14 + 0.08 * Math.sin(performance.now() / 420);
    }
    state.orbLevel += (target - state.orbLevel) * 0.22;
    const orb = $("#voice-orb");
    if (orb) {
      orb.style.setProperty("--orb-scale", (1 + state.orbLevel * 0.22).toFixed(3));
      orb.style.setProperty("--orb-glow", state.orbLevel.toFixed(3));
    }
    state.rafId = requestAnimationFrame(animateOrb);
  }
  if (controls) controls.hidden = false;
  setOrbMode("connecting", "Connecting…");
  state.rafId = requestAnimationFrame(animateOrb);

  function clearPlayback() {
    state.sources.forEach((n) => { try { n.stop(); } catch {} });
    state.sources = [];
    state.nextTime = outCtx.currentTime;
  }

  function playPcm24k(buf) {
    if (liveSession !== state) return;
    if (outCtx.state === "suspended") outCtx.resume();
    const int16 = new Int16Array(buf);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768;
    const ab = outCtx.createBuffer(1, float32.length, 24000);
    ab.copyToChannel(float32, 0);
    const node = outCtx.createBufferSource();
    node.buffer = ab;
    node.connect(outAnalyser);
    const startAt = Math.max(outCtx.currentTime, state.nextTime);
    node.start(startAt);
    state.nextTime = startAt + ab.duration;
    state.sources.push(node);
    node.onended = () => {
      state.sources = state.sources.filter((n) => n !== node);
      if (state.sources.length === 0 && liveSession === state) {
        setOrbMode("listening", state.muted ? "Mic muted — type a question" : "Listening…");
      }
    };
  }

  ws.onmessage = async (ev) => {
    if (liveSession !== state) return;
    if (ev.data instanceof ArrayBuffer) {
      if (st) st.innerHTML = `<span class="pulse-dot speaking"></span>Tutor speaking…`;
      setOrbMode("speaking", "Tutor is speaking…");
      playPcm24k(ev.data);
      return;
    }
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.type === "ready") {
      if (controls) controls.hidden = false;
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
        if (liveSession !== state) { stream.getTracks().forEach((t) => t.stop()); return; }
        const inCtx = new AudioCtx();
        const source = inCtx.createMediaStreamSource(stream);
        const processor = inCtx.createScriptProcessor(4096, 1, 1);
        processor.onaudioprocess = (pe) => {
          if (liveSession !== state || state.muted || ws.readyState !== 1) { state.micLevel = 0; return; }
          const ch = pe.inputBuffer.getChannelData(0);
          let sum = 0;
          for (let i = 0; i < ch.length; i += 4) sum += ch[i] * ch[i];
          state.micLevel = Math.sqrt(sum / (ch.length / 4));
          ws.send(downsampleTo16kPcm(ch, inCtx.sampleRate));
        };
        source.connect(processor);
        processor.connect(inCtx.destination);
        state.stream = stream; state.inCtx = inCtx; state.source = source; state.processor = processor;
        if (st) st.innerHTML = `<span class="pulse-dot live"></span>Listening — ask a question out loud or type below`;
        setOrbMode("listening", "Listening — speak anytime");
      } catch {
        if (st) st.innerHTML = `<span class="pulse-dot live"></span>Connected (mic unavailable — type a question below)`;
        setOrbMode("listening", "Connected — type a question below");
      }
    } else if (msg.type === "input_transcript") {
      appendTutorMsg("user", msg.text);
    } else if (msg.type === "output_transcript") {
      appendTutorMsg("bot", msg.text);
    } else if (msg.type === "interrupted") {
      clearPlayback();
      closeTutorTurn();
      if (st) st.innerHTML = `<span class="pulse-dot live"></span>Listening…`;
      setOrbMode("listening", "Listening…");
    } else if (msg.type === "turn_complete") {
      closeTutorTurn();
      if (st) st.innerHTML = `<span class="pulse-dot live"></span>Listening — ask a follow-up`;
      if (state.sources.length === 0) setOrbMode("listening", state.muted ? "Mic muted" : "Listening — ask a follow-up");
    } else if (msg.type === "error") {
      showError(new ApiError({ message: msg.message, hint: msg.hint, error_id: msg.error_id }));
      stopLiveTutor();
    }
  };

  ws.onerror = () => {
    if (liveSession === state) {
      showError(new ApiError({ message: "Couldn't connect to the live voice tutor.", hint: "Check your connection and try again." }));
      stopLiveTutor();
    }
  };
  ws.onclose = () => { if (liveSession === state) stopLiveTutor(); };
}

function renderCourse(c, activeIdx = 0) {
  stopLiveTutor();
  currentCourse = c;
  lessonIdx = Math.max(0, Math.min(activeIdx, Math.max(0, c.lessons.length - 1)));
  const id = c.sop_id;
  const isLearn = c.mode === "learn";
  const isUpdate = c.mode === "update";
  const titleSuffix = isLearn ? "Course" : isUpdate ? "Update course" : "Review course";
  const intro = isLearn
    ? "Step through each concept below, then take the assessment to verify your understanding."
    : isUpdate
      ? "Covers what changed in the updated SOP plus any existing concepts to refresh."
      : "Only the concepts you got wrong. Concepts you already know are skipped.";
  const cta = isLearn || isUpdate ? "Take assessment" : "Retake assessment";

  if (!c.lessons.length) {
    app.innerHTML = `<button class="ghost small" data-action="home" style="margin-bottom:12px">← Back to my learning</button>
      <div class="empty-state">Nothing to review. You're up to date.</div>`;
    return;
  }

  const l = c.lessons[lessonIdx];
  const isFirst = lessonIdx === 0;
  const isLast = lessonIdx === c.lessons.length - 1;
  const audioKey = `${id}:${c.version}:${l.concept_key}`;
  const audioHtml = audioCache[audioKey]
    ? `<audio controls src="${audioCache[audioKey]}"></audio>`
    : `<button class="ghost small" data-action="play-audio" data-id="${id}" data-key="${esc(l.concept_key)}" data-ver="${c.version}">${SPEAKER_ICON} Listen to lesson</button><span class="muted">Audio narration</span>`;

  app.innerHTML = `
    <div class="page-head">
      <div>
        <button class="ghost small" data-action="home" style="margin-bottom:10px">← Back to my learning</button>
        <h1>${esc(c.title)} · ${titleSuffix}</h1>
        <p class="page-sub">${esc(intro)}</p>
      </div>
    </div>
    <div class="reader-layout">
      <aside class="outline-card">
        <div class="row between"><h3>Lessons</h3><span class="muted">${lessonIdx + 1} / ${c.lessons.length}</span></div>
        <div class="outline-list">
          ${c.lessons.map((item, i) => `<button type="button" class="outline-item ${i === lessonIdx ? "active" : ""}" data-action="select-lesson" data-idx="${i}">
            <span class="outline-num">${i + 1}</span>
            <span class="outline-title">${esc(item.title)}</span>
          </button>`).join("")}
        </div>
        <button class="full" data-action="assess" data-id="${id}">${cta}</button>
      </aside>
      <article class="lesson-pane">
        <div class="row between" style="margin-bottom:4px">
          <span class="lesson-kicker">Lesson ${lessonIdx + 1} of ${c.lessons.length}</span>
          ${isLearn ? "" : badge(l.status)}
        </div>
        <h2>${esc(l.title)}</h2>
        <div class="audio-bar" id="lesson-audio-bar">${audioHtml}</div>
        ${l.change_note ? `<div class="note"><strong>What changed:</strong> ${esc(l.change_note)}</div>` : ""}
        ${(l.missed && l.missed.length) ? l.missed.map((m) => `<div class="missed" style="margin-bottom:14px"><strong>Missed question:</strong> ${esc(m.question)}<br>Your answer: ${esc(m.your_answer ?? "(none)")}</div>`).join("") : ""}
        <div id="lesson-visual-wrap">
          ${l.visual_html
            ? `<section class="visual-card">
                <div class="visual-card-head">
                  <span class="visual-kicker">✦ Concept Visual</span>
                  <button type="button" class="ghost small" data-action="expand-visual">Expand</button>
                </div>
                <iframe id="lesson-visual-frame" class="visual-frame" sandbox="allow-scripts" title="Concept visual diagram"></iframe>
              </section>`
            : `<section class="visual-card">
                <div class="visual-card-head">
                  <span class="visual-kicker">✦ Concept Visual</span>
                  <span class="muted" style="font-size:12px">Generating diagram…</span>
                </div>
                <div class="visual-loading">
                  <div class="spinner"></div>
                  <span class="muted">Creating a visual diagram for this concept…</span>
                </div>
              </section>`}
        </div>
        ${formatLesson(l.text)}
        <section class="tutor-card" id="tutor-card">
          <div class="tutor-head">
            <div>
              <div class="row" style="gap:8px">${MIC_ICON}<strong>Live Voice Tutor</strong></div>
              <div class="tutor-status" id="tutor-status"><span class="pulse-dot"></span>Ask questions about this concept out loud</div>
            </div>
            <button id="tutor-toggle" class="small" data-action="toggle-tutor" data-id="${id}" data-key="${esc(l.concept_key)}">Start voice tutor</button>
          </div>
          <div id="tutor-live-controls" hidden>
            <div class="orb-stage">
              <div class="voice-orb" id="voice-orb" aria-hidden="true"></div>
              <div class="orb-caption" id="orb-caption">Connecting…</div>
            </div>
            <div class="tutor-log" id="tutor-log"></div>
            <div class="tutor-input-row">
              <button type="button" class="ghost small" id="tutor-mute" data-action="mute-tutor">Mute mic</button>
              <input id="tutor-text" placeholder="Or type a question for the tutor…">
              <button type="button" class="small" data-action="send-tutor-text">Send</button>
            </div>
          </div>
        </section>
        <div class="lesson-footer">
          <button class="ghost" data-action="select-lesson" data-idx="${lessonIdx - 1}" ${isFirst ? "disabled" : ""}>← Previous</button>
          ${isLast
            ? `<button data-action="assess" data-id="${id}">${cta} →</button>`
            : `<button data-action="select-lesson" data-idx="${lessonIdx + 1}">Next lesson →</button>`}
        </div>
      </article>
    </div>`;
  if (l.visual_html) {
    const frame = $("#lesson-visual-frame");
    if (frame) frame.srcdoc = l.visual_html;
  } else {
    loadLessonVisual(id, l.concept_key, lessonIdx);
  }
}

async function loadLessonVisual(sopId, conceptKey, idx) {
  try {
    const r = await api(`/employee/sops/${sopId}/lessons/${encodeURIComponent(conceptKey)}/visual`, "POST");
    const html = r.visual?.html;
    if (!html) return;
    if (currentCourse?.sop_id === sopId && currentCourse.lessons?.[idx]?.concept_key === conceptKey) {
      currentCourse.lessons[idx].visual_html = html;
      if (lessonIdx === idx) {
        const wrap = $("#lesson-visual-wrap");
        if (wrap) {
          wrap.innerHTML = `<section class="visual-card">
            <div class="visual-card-head">
              <span class="visual-kicker">✦ Concept Visual</span>
              <button type="button" class="ghost small" data-action="expand-visual">Expand</button>
            </div>
            <iframe id="lesson-visual-frame" class="visual-frame" sandbox="allow-scripts" title="Concept visual diagram"></iframe>
          </section>`;
          const frame = $("#lesson-visual-frame");
          if (frame) frame.srcdoc = html;
        }
      }
    }
  } catch {
    if (currentCourse?.sop_id === sopId && lessonIdx === idx) {
      const wrap = $("#lesson-visual-wrap");
      if (wrap) {
        wrap.innerHTML = `<div class="visual-empty-bar">
          <span class="muted">Couldn't load visual diagram automatically</span>
          <button type="button" class="ghost small" data-action="emp-gen-visual" data-id="${sopId}" data-key="${esc(conceptKey)}">✦ Retry visual</button>
        </div>`;
      }
    }
  }
}

// ---------- events ----------
const actions = {
  logout: () => logout(),
  home,
  "dismiss-alert": (el) => el.closest(".alert").remove(),
  tab: (el) => { adminTab = el.dataset.tab; renderAdmin(); },

  "open-sop-modal": () => openSopModal("file"),
  "sop-mode": (el) => openSopModal(el.dataset.mode),
  "ver-mode": (el) => newVersionForm(el.dataset.id, el.dataset.mode, true),
  "open-emp-modal": () => openEmpModal(),
  "close-modal": () => closeModal(),

  "create-sop": async (el) => {
    clearError("sop-form-error");
    const files = sopInputMode === "file" ? [...($("#new-file")?.files || [])] : [];
    const text = sopInputMode === "text" ? ($("#new-text")?.value || "") : "";
    const title = val("new-title"), category = val("new-category");
    el.disabled = true;
    try {
      await submitSops(files, title, text, category);
      closeModal();
      pollJobs();
    } catch (e) { showError(e, "sop-form-error"); } finally { el.disabled = false; }
  },
  "edit-category-form": (el) => editCategoryForm(el.dataset.id, el.dataset.cat),
  "save-category": (el) => run("Saving…", async () => {
    const id = el.dataset.id;
    await api(`/admin/sops/${id}`, "PATCH", { category: val(`cat-${id}-input`) });
    toast("Category updated");
    await refreshSopList();
  }),
  "retry-job": async (el) => {
    const again = retries[el.dataset.id];
    if (!again) return showError(new ApiError({ message: "This upload can't be retried after the page was reloaded.", hint: "Upload the file again." }));
    el.disabled = true;
    try { await again(); await dismissJob(el.dataset.id); pollJobs(); } catch (e) { showError(e); el.disabled = false; }
  },
  "dismiss-job": (el) => dismissJob(el.dataset.id),
  "view-sop": (el) => {
    const detail = document.querySelector(`#sop-${el.dataset.id} .detail`);
    if (detail && detail.dataset.panel === "concepts") return closeSopDetail(el.dataset.id);
    return run("Loading…", () => viewSop(el.dataset.id));
  },
  "open-visual-studio": (el) => run("Loading visual…", () => openVisualStudio(el.dataset.id, el.dataset.key, el.dataset.title)),
  "save-visual": async (el) => {
    if (!visualStudioState) return;
    const feedback = ($("#visual-feedback")?.value || "").trim();
    if (visualStudioState.visual && !feedback) {
      showError(new ApiError({ message: "Describe the changes you want made to this visual." }), "visual-studio-error");
      return;
    }
    visualStudioState.busy = true;
    paintVisualStudio();
    try {
      const r = await api(`/admin/sops/${el.dataset.id}/concepts/${encodeURIComponent(el.dataset.key)}/visual`, "POST", { feedback, reset: false });
      visualStudioState.visual = r.visual;
      visualStudioState.busy = false;
      paintVisualStudio();
      toast("Visual updated");
      viewSop(el.dataset.id, true).catch(() => {});
    } catch (e) {
      visualStudioState.busy = false;
      paintVisualStudio();
      showError(e, "visual-studio-error");
    }
  },
  "regen-visual": async (el) => {
    if (!visualStudioState) return;
    const feedback = ($("#visual-feedback")?.value || "").trim();
    visualStudioState.busy = true;
    paintVisualStudio();
    try {
      const r = await api(`/admin/sops/${el.dataset.id}/concepts/${encodeURIComponent(el.dataset.key)}/visual`, "POST", { feedback, reset: true });
      visualStudioState.visual = r.visual;
      visualStudioState.busy = false;
      paintVisualStudio();
      toast("Visual regenerated");
      viewSop(el.dataset.id, true).catch(() => {});
    } catch (e) {
      visualStudioState.busy = false;
      paintVisualStudio();
      showError(e, "visual-studio-error");
    }
  },
  "delete-visual": async (el) => {
    if (!visualStudioState) return;
    visualStudioState.busy = true;
    paintVisualStudio();
    try {
      await api(`/admin/sops/${el.dataset.id}/concepts/${encodeURIComponent(el.dataset.key)}/visual`, "DELETE");
      visualStudioState.visual = null;
      visualStudioState.busy = false;
      paintVisualStudio();
      toast("Visual removed");
      viewSop(el.dataset.id, true).catch(() => {});
    } catch (e) {
      visualStudioState.busy = false;
      paintVisualStudio();
      showError(e, "visual-studio-error");
    }
  },
  "expand-visual": () => {
    const l = currentCourse?.lessons?.[lessonIdx];
    if (!l?.visual_html) return;
    openModal(`Visual · ${l.title}`, `<div class="visual-stage"><iframe id="visual-expand-frame" class="visual-frame tall" sandbox="allow-scripts" title="Concept visual fullscreen"></iframe></div>`, true);
    const frame = $("#visual-expand-frame");
    if (frame) frame.srcdoc = l.visual_html;
  },
  "emp-gen-visual": async (el) => {
    const wrap = $("#lesson-visual-wrap");
    if (wrap) wrap.innerHTML = `<div class="visual-empty-bar"><span class="muted">Generating visual diagram…</span></div>`;
    try {
      const r = await api(`/employee/sops/${el.dataset.id}/lessons/${encodeURIComponent(el.dataset.key)}/visual`, "POST");
      const html = r.visual?.html;
      if (html && currentCourse?.lessons?.[lessonIdx]?.concept_key === el.dataset.key) {
        currentCourse.lessons[lessonIdx].visual_html = html;
        renderCourse(currentCourse, lessonIdx);
      }
    } catch (e) {
      if (wrap) {
        wrap.innerHTML = `<div class="visual-empty-bar"><span class="muted">Visual diagram available on demand</span><button type="button" class="ghost small" data-action="emp-gen-visual" data-id="${el.dataset.id}" data-key="${esc(el.dataset.key)}">✦ Generate visual</button></div>`;
      }
      showError(e);
    }
  },
  "close-detail": (el) => closeSopDetail(el.dataset.id),
  "new-version-form": (el) => newVersionForm(el.dataset.id),
  "add-version": async (el) => {
    const id = el.dataset.id;
    clearError(`ver-${id}-error`);
    const detail = document.querySelector(`#sop-${id} .detail`);
    const mode = detail?.dataset.mode || "file";
    const files = mode === "file" ? [...(document.getElementById(`ver-${id}-file`)?.files || [])] : [];
    const text = mode === "text" ? (document.getElementById(`ver-${id}-text`)?.value || "") : "";
    el.disabled = true;
    try {
      await submitVersion(id, files, text);
      detail.innerHTML = `<p class="muted" style="margin-top:12px">Uploading… follow its progress under Uploads above.</p>`;
      detail.dataset.panel = "";
      pollJobs();
    } catch (e) { showError(e, `ver-${id}-error`); el.disabled = false; }
  },
  "delete-sop": (el) => confirm("Delete this SOP and all employee progress on it?") && run("Deleting…", async () => {
    await api("/admin/sops/" + el.dataset.id, "DELETE"); await refreshSopList();
  }),

  "create-employee": (el) => {
    clearError("emp-form-error");
    return run("Creating…", async () => {
      await api("/admin/employees", "POST", { name: val("emp-name"), email: val("emp-email"), password: val("emp-pass") });
      closeModal();
      toast("Account created"); await renderAdminEmployees();
    }, "emp-form-error");
  },
  profile: (el) => run("Loading…", () => renderProfile(el.dataset.id)),
  "delete-employee": (el) => confirm(`Delete ${el.dataset.name}'s account and progress?`) && run("Deleting…", async () => {
    await api("/admin/employees/" + el.dataset.id, "DELETE"); await renderAdminEmployees();
  }),

  "pre-assess": (el) => { stopLiveTutor(); return run("Loading…", () => renderAssessment(el.dataset.id, "pre")); },
  assess: (el) => { stopLiveTutor(); return run("Loading…", () => renderAssessment(el.dataset.id, "assess")); },
  "play-audio": (el) => playLessonAudio(el.dataset.id, el.dataset.key, el.dataset.ver),
  "toggle-tutor": (el) => startLiveTutor(el.dataset.id, el.dataset.key),
  "mute-tutor": (el) => {
    if (!liveSession) return;
    liveSession.muted = !liveSession.muted;
    el.textContent = liveSession.muted ? "Unmute mic" : "Mute mic";
    const orb = $("#voice-orb");
    if (orb) orb.classList.toggle("muted", liveSession.muted);
    const cap = $("#orb-caption");
    if (cap && liveSession.sources.length === 0) cap.textContent = liveSession.muted ? "Mic muted" : "Listening — speak anytime";
    if (liveSession.muted && liveSession.ws.readyState === 1) {
      liveSession.ws.send(JSON.stringify({ type: "audio_end" }));
    }
  },
  "send-tutor-text": () => {
    const inp = $("#tutor-text");
    if (!liveSession || !inp || !inp.value.trim() || liveSession.ws.readyState !== 1) return;
    const text = inp.value.trim();
    inp.value = "";
    appendTutorMsg("user", text);
    closeTutorTurn();
    liveSession.ws.send(JSON.stringify({ type: "text", text }));
  },
  "submit-quiz": () => {
    clearError("quiz-error");
    const quiz = $("#quiz");
    const total = Number(quiz.dataset.total || 0);
    const answers = {};
    quiz.querySelectorAll("input:checked").forEach((i) => (answers[i.name] = Number(i.value)));
    const missing = total - Object.keys(answers).length;
    if (missing > 0) {
      showError(new ApiError({
        message: `Please answer all questions before submitting (${missing} remaining).`,
        hint: "Select an option for each question, then try again.",
      }), "quiz-error");
      return;
    }
    return run("Grading…", async () => {
      renderResults(await api(`/employee/sops/${quiz.dataset.id}/assessment`, "POST", { session_id: session, answers }));
    }, "quiz-error");
  },
  course: async (el) => {
    const r = await api(`/employee/sops/${el.dataset.id}/course`, "POST");
    const c = r.course || await runJob("Preparing your course", () => Promise.resolve(r));
    if (c) renderCourse(c, 0);
  },
  "select-lesson": (el) => {
    if (!currentCourse) return;
    renderCourse(currentCourse, Number(el.dataset.idx));
    window.scrollTo({ top: 0, behavior: "smooth" });
  },
  "jump-q": (el) => {
    const card = document.getElementById(`q-card-${el.dataset.idx}`);
    if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
  },
  "filter-emp-sops": (el) => { empFilter.status = el.dataset.val; renderEmpToolbar(); paintEmpSops(); },
  "reset-emp-sops": () => { empFilter = { q: "", status: "all", category: "all", sort: "priority" }; renderEmpToolbar(); paintEmpSops(); },
  "filter-admin-sops": (el) => { adminSopFilter.category = el.dataset.val; renderAdminSopToolbar(); paintAdminSopList(); },
  "reset-admin-sops": () => { adminSopFilter = { q: "", category: "all", sort: "newest" }; renderAdminSopToolbar(); paintAdminSopList(); },
  "filter-admin-emps": (el) => { adminEmpFilter.status = el.dataset.val; renderAdminEmpToolbar(); paintAdminEmpTable(); },
  "reset-admin-emps": () => { adminEmpFilter = { q: "", status: "all", sop: "all", sort: "name" }; renderAdminEmpToolbar(); paintAdminEmpTable(); },
  "filter-profile": (el) => { profileFilter.status = el.dataset.val; renderProfileToolbar(); paintProfileSops(); },
  "reset-profile": () => { profileFilter = { q: "", status: "all", category: "all" }; renderProfileToolbar(); paintProfileSops(); },
  "toggle-profile-sop": (el) => {
    const id = el.dataset.id;
    profileOpen.has(id) ? profileOpen.delete(id) : profileOpen.add(id);
    renderProfileToolbar();
    paintProfileSops();
  },
  "toggle-profile-all": () => {
    if (!profileCache) return;
    const allOpen = profileCache.sops.every((s) => profileOpen.has(s.sop_id));
    profileOpen = allOpen ? new Set() : new Set(profileCache.sops.map((s) => s.sop_id));
    renderProfileToolbar();
    paintProfileSops();
  },
};

document.addEventListener("input", (e) => {
  if (e.target.id === "emp-search") { empFilter.q = e.target.value; paintEmpSops(); }
  else if (e.target.id === "admin-sop-search") { adminSopFilter.q = e.target.value; paintAdminSopList(); }
  else if (e.target.id === "admin-emp-search") { adminEmpFilter.q = e.target.value; paintAdminEmpTable(); }
  else if (e.target.id === "profile-search") { profileFilter.q = e.target.value; paintProfileSops(); }
});

document.addEventListener("change", (e) => {
  if (e.target.id === "emp-sort") { empFilter.sort = e.target.value; paintEmpSops(); return; }
  if (e.target.id === "emp-cat") { empFilter.category = e.target.value; paintEmpSops(); return; }
  if (e.target.id === "admin-sop-sort") { adminSopFilter.sort = e.target.value; paintAdminSopList(); return; }
  if (e.target.id === "admin-emp-sort") { adminEmpFilter.sort = e.target.value; paintAdminEmpTable(); return; }
  if (e.target.id === "admin-emp-sop") { adminEmpFilter.sop = e.target.value; renderAdminEmpToolbar(); paintAdminEmpTable(); return; }
  if (e.target.id === "profile-cat") { profileFilter.category = e.target.value; paintProfileSops(); return; }
  const quiz = e.target.closest("#quiz");
  if (!quiz) return;
  const checked = quiz.querySelectorAll("input:checked");
  const answered = checked.length;
  const total = Number(quiz.dataset.total || 0);
  const counter = $("#quiz-progress");
  if (counter) counter.textContent = `${answered} / ${total}`;
  const prog = $("#quiz-bar");
  if (prog) prog.style.width = `${total ? (answered / total) * 100 : 0}%`;
  const dot = quiz.querySelector(`.qnav-dot[data-q="${e.target.name}"]`);
  if (dot) dot.classList.add("answered");
});

document.addEventListener("click", (e) => {
  if (e.target.id === "modal-root") { closeModal(); return; }
  const el = e.target.closest("[data-action]");
  if (!el || !actions[el.dataset.action]) return;
  Promise.resolve(actions[el.dataset.action](el)).catch((err) => showError(err));
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("#modal-root")?.hidden) { closeModal(); return; }
  if (e.key === "Enter" && e.target.id === "tutor-text") {
    e.preventDefault();
    actions["send-tutor-text"]();
  }
});

document.addEventListener("submit", (e) => {
  if (e.target.id !== "login-form") return;
  e.preventDefault();
  clearError("login-error");
  run("Logging in…", async () => {
    const r = await api("/auth/login", "POST", { org_id: val("org"), email: val("email"), password: val("password") });
    setToken(r.token); me = r.user; shell(); home();
  }, "login-error");
});

start();
