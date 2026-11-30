/* SQLCheck Web — Mobile-First PWA Frontend (Vercel Ready) */

const state = {
  tab: "classes",
  settings: null,
  classes: [],
  exams: [],
  activeClassId: null,
  activeExamId: null,
  activeExam: null,
  activeSet: "A",
  questions: [],
  submissions: [],
  activeSubmissionId: null,
  activeSubmission: null,
  scannerSetMode: "AUTO",
  summarySetFilter: "ALL",
  summary: null,
  // Queued booklet pages: [{ file, previewUrl, rotation, name, isPdf }]
  queuedPages: [],
  draftStudentName: "",
  draftStudentId: "",
  lastExtractionNote: "",
};

// ------------------------------------------------------------------
// Utilities
// ------------------------------------------------------------------
function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function fmtQ(qnum) {
  const s = String(qnum || "").trim();
  if (!s) return "Q?";
  return /^\d/.test(s) ? `Q${s}` : s;
}

function fmtNum(v) {
  const n = Number(v || 0);
  return Number.isInteger(n) ? String(n) : n.toFixed(1).replace(/\.0$/, "");
}

function setBusy(msg) {
  const el = document.getElementById("busy-overlay");
  const txt = document.getElementById("busy-text");
  if (msg) {
    txt.textContent = msg;
    el.classList.remove("hidden");
  } else {
    el.classList.add("hidden");
  }
}

let _toastTimer = null;
function toast(msg, type = "info") {
  const el = document.getElementById("toast");
  const bg =
    type === "success"
      ? "bg-emerald-700"
      : type === "error"
      ? "bg-red-700"
      : "bg-slate-900";
  el.className = `fixed bottom-20 left-1/2 -translate-x-1/2 z-50 max-w-[92vw] sm:max-w-md px-4 py-2.5 rounded-xl shadow-lg text-xs font-semibold text-white toast-enter ${bg}`;
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.add("hidden"), 4200);
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const contentType = res.headers.get("content-type") || "";
  const data = contentType.includes("application/json") ? await res.json() : null;
  if (!res.ok) {
    throw new Error((data && (data.detail || data.message)) || `Request failed (${res.status})`);
  }
  return data;
}

// Client-side canvas compression so multi-page phone camera photos stay crisp AND well under Vercel's 4.5MB limit!
async function compressImageIfNeeded(file, maxDim = 1600, quality = 0.86) {
  if (!file.type || !file.type.startsWith("image/")) {
    return file;
  }
  return new Promise((resolve) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      URL.revokeObjectURL(url);
      let { width, height } = img;
      if (Math.max(width, height) > maxDim) {
        const scale = maxDim / Math.max(width, height);
        width = Math.round(width * scale);
        height = Math.round(height * scale);
      }
      const canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0, width, height);
      canvas.toBlob(
        (blob) => {
          if (!blob || blob.size === 0) return resolve(file);
          const baseName = (file.name || "page").replace(/\.[^.]+$/, "");
          resolve(new File([blob], `${baseName}.jpg`, { type: "image/jpeg" }));
        },
        "image/jpeg",
        quality
      );
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(file);
    };
    img.src = url;
  });
}

// ------------------------------------------------------------------
// Modal Helper
// ------------------------------------------------------------------
function openModal(title, bodyHtml, footerHtml) {
  const root = document.getElementById("modal-root");
  const box = document.getElementById("modal-box");
  box.innerHTML = `
    <div class="px-4 py-3.5 border-b border-slate-200 flex items-center justify-between gap-2 shrink-0">
      <h3 class="font-bold text-slate-900 text-base">${title}</h3>
      <button id="modal-close-x" class="p-1.5 rounded-lg text-slate-500 hover:bg-slate-100">
        <svg class="w-5 h-5" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path d="M18 6 6 18M6 6l12 12"/></svg>
      </button>
    </div>
    <div class="p-4 overflow-y-auto space-y-3 flex-1">${bodyHtml}</div>
    ${footerHtml ? `<div class="px-4 py-3 border-t border-slate-200 bg-slate-50 flex items-center justify-end gap-2 shrink-0">${footerHtml}</div>` : ""}
  `;
  root.classList.remove("hidden");
  document.getElementById("modal-close-x").onclick = closeModal;
  root.onclick = (e) => {
    if (e.target === root) closeModal();
  };
}

function closeModal() {
  document.getElementById("modal-root").classList.add("hidden");
}

// ------------------------------------------------------------------
// Data Synchronization
// ------------------------------------------------------------------
async function refreshSettings() {
  state.settings = await api("/api/settings");
  const badge = document.getElementById("engine-badge");
  if (state.settings.has_gemini_key) {
    badge.className = "inline-flex items-center gap-1 text-[11px] font-semibold px-2.5 py-1 rounded-full bg-emerald-100 text-emerald-800";
    badge.innerHTML = "✦ Gemini Vision";
  } else {
    badge.className = "inline-flex items-center gap-1 text-[11px] font-semibold px-2.5 py-1 rounded-full bg-amber-100 text-amber-800";
    badge.innerHTML = "Offline Mode";
  }
  const warn = document.getElementById("storage-warning");
  if (state.settings.storage && !state.settings.storage.persistent) {
    warn.classList.remove("hidden");
  } else {
    warn.classList.add("hidden");
  }
}

async function refreshClasses() {
  const data = await api("/api/classes");
  state.classes = data.classes || [];
  if (!state.classes.some((c) => c.id === state.activeClassId)) {
    state.activeClassId = state.classes.length ? state.classes[0].id : null;
  }
}

async function refreshExams() {
  if (!state.activeClassId) {
    state.exams = [];
    state.activeExamId = null;
    state.activeExam = null;
    state.questions = [];
    return;
  }
  const data = await api(`/api/classes/${state.activeClassId}/exams`);
  state.exams = data.exams || [];
  if (!state.exams.some((e) => e.id === state.activeExamId)) {
    state.activeExamId = state.exams.length ? state.exams[0].id : null;
    state.activeSet = "A";
    state.activeSubmissionId = null;
    state.activeSubmission = null;
  }
  if (state.activeExamId) {
    const detail = await api(`/api/exams/${state.activeExamId}?set_label=${encodeURIComponent(state.activeSet)}`);
    state.activeExam = detail.exam;
    if (!state.activeExam.available_sets.includes(state.activeSet)) {
      state.activeSet = state.activeExam.available_sets[0];
      const detail2 = await api(`/api/exams/${state.activeExamId}?set_label=${encodeURIComponent(state.activeSet)}`);
      state.activeExam = detail2.exam;
      state.questions = detail2.questions || [];
    } else {
      state.questions = detail.questions || [];
    }
  } else {
    state.activeExam = null;
    state.questions = [];
  }
}

async function refreshSubmissions() {
  if (!state.activeExamId) {
    state.submissions = [];
    state.activeSubmission = null;
    return;
  }
  const data = await api(`/api/exams/${state.activeExamId}/submissions`);
  state.submissions = data.submissions || [];
  if (state.activeSubmissionId && state.submissions.some((s) => s.id === state.activeSubmissionId)) {
    const det = await api(`/api/submissions/${state.activeSubmissionId}`);
    state.activeSubmission = det.submission;
  } else {
    state.activeSubmission = null;
    state.activeSubmissionId = null;
  }
}

async function refreshSummary() {
  if (!state.activeExamId) {
    state.summary = null;
    return;
  }
  const data = await api(`/api/exams/${state.activeExamId}/summary?set_filter=${encodeURIComponent(state.summarySetFilter)}`);
  state.summary = data.summary;
}

async function switchTab(tab) {
  state.tab = tab;
  updateNavHighlight();
  await loadAndRenderCurrentTab();
}

function updateNavHighlight() {
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    const active = btn.dataset.tab === state.tab;
    btn.className = `nav-btn flex flex-col items-center py-1 rounded-xl text-xs font-semibold transition ${
      active ? "text-[#1E3A8A] bg-blue-50" : "text-slate-500 hover:text-slate-800"
    }`;
  });
}

async function loadAndRenderCurrentTab() {
  try {
    await refreshClasses();
    if (state.tab === "exam") {
      await refreshExams();
    } else if (state.tab === "scan") {
      await refreshExams();
      await refreshSubmissions();
    } else if (state.tab === "summary") {
      await refreshExams();
      await refreshSummary();
    }
    render();
  } catch (err) {
    toast(err.message, "error");
  }
}

// ------------------------------------------------------------------
// Render Router
// ------------------------------------------------------------------
function render() {
  const root = document.getElementById("app-root");
  if (state.tab === "classes") root.innerHTML = renderClassesView();
  else if (state.tab === "exam") root.innerHTML = renderExamView();
  else if (state.tab === "scan") root.innerHTML = renderScanView();
  else root.innerHTML = renderSummaryView();
  bindCurrentTabEvents();
}

// ------------------------------------------------------------------
// TAB 1: CLASSES
// ------------------------------------------------------------------
function renderClassesView() {
  const totalExams = state.classes.reduce((s, c) => s + (c.exam_count || 0), 0);
  const totalSubs = state.classes.reduce((s, c) => s + (c.submission_count || 0), 0);

  let html = `
    <div class="rounded-2xl p-4 text-white bg-gradient-to-br from-[#1E3A8A] to-[#2563EB] shadow-sm space-y-3">
      <div>
        <h1 class="text-lg font-extrabold tracking-tight">MySQL Lab Exam Checker</h1>
        <p class="text-xs text-blue-100 mt-0.5">Upload exam sets (A, B, ...), generate SQL answer keys, and scan multi-page handwritten booklets from your phone.</p>
      </div>
      <div class="flex flex-wrap gap-1.5 text-[11px] font-semibold">
        <span class="px-2.5 py-1 rounded-full bg-white/15">${state.classes.length} Classes</span>
        <span class="px-2.5 py-1 rounded-full bg-white/15">${totalExams} Exams</span>
        <span class="px-2.5 py-1 rounded-full bg-white/15">${totalSubs} Graded</span>
      </div>
      <div class="flex gap-2">
        <button id="btn-new-class" class="flex-1 bg-white text-[#1E3A8A] font-bold text-xs py-2.5 px-3 rounded-xl shadow-xs hover:bg-blue-50 active:scale-[0.99] transition">+ New Class</button>
        <button id="btn-load-demo" class="bg-blue-700/70 border border-blue-300/40 text-white font-semibold text-xs py-2.5 px-3.5 rounded-xl hover:bg-blue-700 transition">Load Demo</button>
      </div>
    </div>

    <div class="flex items-center justify-between pt-1">
      <div>
        <h2 class="text-sm font-bold text-slate-900">Your Classes</h2>
        <p class="text-xs text-slate-500">Select a class to manage exams or scan booklets</p>
      </div>
    </div>
  `;

  if (!state.classes.length) {
    html += `
      <div class="bg-white border border-slate-200 rounded-2xl p-6 text-center space-y-2.5">
        <div class="text-3xl">🎓</div>
        <div class="font-bold text-slate-900 text-sm">No Classes Yet</div>
        <p class="text-xs text-slate-500">Create your first MySQL class or tap <strong>Load Demo</strong> to try a complete sample exam with multi-page student booklets.</p>
      </div>
    `;
    return html;
  }

  for (const c of state.classes) {
    const active = c.id === state.activeClassId;
    const sub = [c.section, c.term, c.instructor].filter(Boolean).join(" • ") || "No section specified";
    html += `
      <div class="bg-white border ${active ? "border-blue-500 ring-1 ring-blue-100" : "border-slate-200"} rounded-2xl p-3.5 space-y-2.5 shadow-2xs">
        <div class="flex items-start justify-between gap-2">
          <div class="min-w-0">
            <div class="font-bold text-slate-900 text-sm">${esc(c.name)}</div>
            <div class="text-xs text-slate-500">${esc(sub)}</div>
          </div>
          <button data-del-class="${c.id}" class="p-1.5 text-red-600 hover:bg-red-50 rounded-lg shrink-0" title="Remove Class">
            <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path d="M3 6h18M8 6V4h8v2m-1 0v14a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2V6h10z"/></svg>
          </button>
        </div>
        ${c.description ? `<p class="text-xs text-slate-500">${esc(c.description)}</p>` : ""}
        <div class="flex flex-wrap gap-1.5 text-[11px] font-semibold">
          <span class="px-2 py-0.5 rounded-full bg-blue-50 text-blue-700">${c.exam_count} Exam(s)</span>
          <span class="px-2 py-0.5 rounded-full bg-violet-50 text-violet-700">${c.submission_count} Scanned</span>
          ${c.avg_percentage !== null ? `<span class="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700">Avg ${c.avg_percentage}%</span>` : ""}
        </div>
        <div class="grid grid-cols-3 gap-2 pt-1">
          <button data-open-class="${c.id}" data-go="exam" class="bg-blue-50 text-[#1E3A8A] font-semibold text-xs py-2 rounded-xl hover:bg-blue-100">Exam &amp; Key</button>
          <button data-open-class="${c.id}" data-go="scan" class="border border-slate-200 text-slate-700 font-semibold text-xs py-2 rounded-xl hover:bg-slate-50">Scan</button>
          <button data-open-class="${c.id}" data-go="summary" class="border border-slate-200 text-slate-700 font-semibold text-xs py-2 rounded-xl hover:bg-slate-50">Summary</button>
        </div>
      </div>
    `;
  }
  return html;
}

// ------------------------------------------------------------------
// TAB 2: EXAM & ANSWER KEY (MULTI-SET + DRAG-AND-DROP)
// ------------------------------------------------------------------
function renderExamView() {
  if (!state.classes.length) {
    return `
      <div class="bg-white border border-slate-200 rounded-2xl p-6 text-center space-y-3">
        <div class="font-bold text-slate-900">Create a Class First</div>
        <p class="text-xs text-slate-500">Add a class on the Classes tab before uploading exam problems.</p>
        <button onclick="switchTab('classes')" class="bg-[#1E3A8A] text-white text-xs font-semibold px-4 py-2 rounded-xl">Go to Classes</button>
      </div>
    `;
  }

  const classOpts = state.classes
    .map((c) => `<option value="${c.id}" ${c.id === state.activeClassId ? "selected" : ""}>${esc(c.name)}${c.section ? ` (${esc(c.section)})` : ""}</option>`)
    .join("");

  const examOpts = state.exams
    .map((e) => `<option value="${e.id}" ${e.id === state.activeExamId ? "selected" : ""}>${esc(e.title)} (${e.set_count} Set${e.set_count > 1 ? "s" : ""})</option>`)
    .join("");

  let html = `
    <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2.5 shadow-2xs">
      <div>
        <label class="block text-[11px] font-semibold text-slate-500 mb-1">Active Class</label>
        <select id="sel-exam-class" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">${classOpts}</select>
      </div>
      <div class="flex items-end gap-2">
        <div class="flex-1 min-w-0">
          <label class="block text-[11px] font-semibold text-slate-500 mb-1">Active Exam</label>
          ${state.exams.length
            ? `<select id="sel-exam-id" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">${examOpts}</select>`
            : `<div class="text-xs text-slate-500 py-2">No exam yet — create one below.</div>`}
        </div>
        <button id="btn-new-exam" class="bg-[#1E3A8A] text-white text-xs font-bold px-3 py-2.5 rounded-xl shrink-0">+ Exam</button>
        ${state.activeExam ? `<button id="btn-del-exam" title="Delete Exam" class="p-2.5 text-red-600 border border-red-200 rounded-xl hover:bg-red-50 shrink-0">🗑</button>` : ""}
      </div>
    </div>
  `;

  if (!state.activeExam) {
    html += `
      <div class="bg-white border border-slate-200 rounded-2xl p-4 space-y-3 shadow-2xs">
        <div>
          <div class="font-bold text-slate-900 text-sm">Create Exam &amp; Upload Problem</div>
          <p class="text-xs text-slate-500">Enter how many sets (e.g., 2 for Set A &amp; B) and upload Image, PDF, or DOC/DOCX.</p>
        </div>
        <div class="flex gap-2">
          <input id="quick-exam-title" placeholder="Exam title (optional)" class="flex-1 border border-slate-300 rounded-xl px-3 py-2 text-sm" />
          <input id="quick-exam-sets" type="number" min="1" max="10" value="2" title="Number of sets" class="w-20 border border-slate-300 rounded-xl px-2.5 py-2 text-sm text-center" />
        </div>
        <div class="flex gap-2">
          <label class="flex-1 text-center cursor-pointer bg-[#1E3A8A] text-white text-xs font-bold py-2.5 px-3 rounded-xl hover:bg-blue-900">
            Upload Set A Problem
            <input id="input-prob-new" type="file" multiple accept="image/*,.pdf,.doc,.docx" class="hidden" />
          </label>
          <button id="btn-paste-prob" class="border border-slate-300 text-slate-700 text-xs font-semibold px-3.5 py-2.5 rounded-xl">Paste Text</button>
        </div>
      </div>
    `;
    return html;
  }

  const ex = state.activeExam;
  const stats = ex.set_stats || {};
  const setPts = state.questions.reduce((s, q) => s + Number(q.points || 0), 0);
  const setKeyed = state.questions.some((q) => (q.answer_sql || "").trim());
  const setFiles = (ex.set_problem_files && ex.set_problem_files[state.activeSet]) || [];

  const setPills = ex.available_sets
    .map((lbl) => {
      const st = stats[lbl] || { count: 0, keyed: 0 };
      const sel = lbl === state.activeSet;
      return `<button data-pick-set="${lbl}" class="px-3 py-1.5 rounded-xl text-xs font-bold border transition ${
        sel
          ? "bg-[#1E3A8A] text-white border-[#1E3A8A]"
          : "bg-white text-slate-700 border-slate-300 hover:bg-slate-50"
      }">Set ${lbl} (${st.count || 0} Qs${st.keyed > 0 ? " ✓" : ""})</button>`;
    })
    .join("");

  html += `
    <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-3 shadow-2xs">
      <div class="flex items-center justify-between gap-2 flex-wrap">
        <div class="font-bold text-slate-900 text-sm">${esc(ex.title)}</div>
        <div class="flex items-center gap-1.5 text-xs">
          <span class="font-semibold text-slate-600">Sets:</span>
          <button id="btn-sets-dec" class="w-7 h-7 rounded-lg border border-slate-300 font-bold text-slate-700 hover:bg-slate-50" ${ex.set_count <= 1 ? "disabled" : ""}>−</button>
          <input id="input-set-count" type="number" min="1" max="10" value="${ex.set_count}" class="w-12 h-7 border border-slate-300 rounded-lg text-center font-bold text-xs" />
          <button id="btn-sets-inc" class="w-7 h-7 rounded-lg border border-slate-300 font-bold text-slate-700 hover:bg-slate-50" ${ex.set_count >= 10 ? "disabled" : ""}>+</button>
        </div>
      </div>

      <div class="flex flex-wrap gap-1.5">${setPills}</div>

      <div class="flex flex-wrap gap-1.5 text-[11px] font-semibold">
        <span class="px-2.5 py-0.5 rounded-full bg-[#1E3A8A] text-white">Active: Set ${state.activeSet}</span>
        <span class="px-2.5 py-0.5 rounded-full bg-blue-50 text-blue-700">${state.questions.length} Questions</span>
        <span class="px-2.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700">${fmtNum(setPts)} pts</span>
        <span class="px-2.5 py-0.5 rounded-full ${setKeyed ? "bg-emerald-50 text-emerald-700" : "bg-amber-50 text-amber-800"}">${setKeyed ? "Key Ready" : "Key Needed"}</span>
      </div>

      ${setFiles.length ? `<div class="flex flex-wrap gap-1">${setFiles.map((f) => `<span class="text-[11px] bg-slate-100 text-slate-600 px-2 py-0.5 rounded-md">📎 ${esc(f)}</span>`).join("")}</div>` : ""}

      <div class="flex gap-2">
        <label class="flex-1 text-center cursor-pointer bg-[#1E3A8A] text-white text-xs font-bold py-2.5 px-3 rounded-xl hover:bg-blue-900">
          Upload Set ${state.activeSet} Problem (Img/PDF/DOC)
          <input id="input-prob-set" type="file" multiple accept="image/*,.pdf,.doc,.docx" class="hidden" />
        </label>
        <button id="btn-paste-prob" class="border border-slate-300 text-slate-700 text-xs font-semibold px-3 py-2.5 rounded-xl">Paste</button>
      </div>

      ${state.lastExtractionNote ? `<div class="bg-blue-50 text-blue-800 text-[11px] rounded-xl px-3 py-2">${esc(state.lastExtractionNote)}</div>` : ""}
    </div>

    <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2.5 shadow-2xs">
      <div class="flex items-center justify-between">
        <div class="font-bold text-slate-900 text-xs">Database Schema &amp; Answer Key</div>
        <button id="btn-edit-schema" class="text-xs font-semibold text-blue-700 hover:underline">Edit Schema</button>
      </div>
      <p class="text-[11px] text-slate-500 line-clamp-2">${esc(ex.schema_description || ex.schema_sql || "No schema yet — tap Generate Key to auto-infer tables & MySQL answers.")}</p>
      <div class="flex gap-2">
        <button id="btn-gen-key-set" class="flex-1 bg-violet-700 text-white text-xs font-bold py-2.5 px-3 rounded-xl hover:bg-violet-800">✦ Generate Key (Set ${state.activeSet})</button>
        ${ex.set_count > 1
          ? `<button id="btn-gen-key-all" class="bg-violet-50 text-violet-800 font-bold text-xs py-2.5 px-3.5 rounded-xl hover:bg-violet-100">All Sets</button>`
          : `<button onclick="switchTab('scan')" class="bg-blue-50 text-[#1E3A8A] font-bold text-xs py-2.5 px-3.5 rounded-xl">Scan →</button>`}
      </div>
    </div>

    <div class="flex items-center justify-between pt-1">
      <div>
        <h2 class="text-sm font-bold text-slate-900">Set ${state.activeSet} Questions &amp; Answer Key</h2>
        <p class="text-[11px] text-slate-500">Drag the <strong>⋮⋮</strong> handle to reorder questions</p>
      </div>
      <button id="btn-add-q" class="bg-blue-50 text-[#1E3A8A] font-bold text-xs px-3 py-2 rounded-xl hover:bg-blue-100">+ Add Q</button>
    </div>
  `;

  if (!state.questions.length) {
    html += `
      <div class="bg-white border border-slate-200 rounded-2xl p-6 text-center space-y-1.5">
        <div class="font-bold text-slate-900 text-sm">No Questions in Set ${state.activeSet} Yet</div>
        <p class="text-xs text-slate-500">Upload Set ${state.activeSet}'s problem image/PDF/DOCX above or tap <strong>+ Add Q</strong>.</p>
      </div>
    `;
    return html;
  }

  html += `<div id="questions-sortable" class="space-y-2.5">`;
  state.questions.forEach((q, idx) => {
    html += `
      <div data-qid="${q.id}" class="q-card bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2 shadow-2xs">
        <div class="flex items-center justify-between gap-1.5">
          <div class="flex items-center flex-wrap gap-1.5 min-w-0">
            <span class="drag-handle px-1.5 py-1 text-slate-400 hover:text-slate-700 select-none text-base leading-none" title="Drag to reorder">⋮⋮</span>
            <span class="text-[11px] font-bold text-slate-500 bg-slate-100 px-2 py-0.5 rounded-full">#${idx + 1}</span>
            <span class="text-[11px] font-bold text-white bg-[#1E3A8A] px-2 py-0.5 rounded-full">${esc(fmtQ(q.question_number))}</span>
            <span class="text-[11px] font-semibold text-emerald-700 bg-emerald-50 px-2 py-0.5 rounded-full">${fmtNum(q.points)} pts</span>
            <span class="text-[11px] font-semibold text-violet-700 bg-violet-50 px-2 py-0.5 rounded-full">${esc(q.question_type)}</span>
          </div>
          <div class="flex items-center shrink-0">
            <button data-edit-q="${q.id}" class="p-1.5 text-slate-500 hover:text-blue-700 rounded-lg" title="Edit">✏️</button>
            <button data-del-q="${q.id}" class="p-1.5 text-red-500 hover:bg-red-50 rounded-lg" title="Delete">🗑</button>
          </div>
        </div>
        <p class="text-xs text-slate-800 leading-relaxed">${esc(q.prompt_text)}</p>
        ${
          (q.answer_sql || "").trim()
            ? `<div class="code-box"><div class="text-[10px] font-bold text-sky-400 mb-1">SET ${state.activeSet} MYSQL ANSWER KEY</div>${esc(q.answer_sql)}</div>`
            : `<div class="bg-amber-50 text-amber-800 text-[11px] px-3 py-2 rounded-xl">No answer key yet — tap <strong>Generate Key (Set ${state.activeSet})</strong> above.</div>`
        }
        ${q.explanation ? `<p class="text-[11px] text-slate-500 italic">${esc(q.explanation)}</p>` : ""}
      </div>
    `;
  });
  html += `</div>`;
  return html;
}

// ------------------------------------------------------------------
// TAB 3: MULTI-PAGE BOOKLET SCANNER
// ------------------------------------------------------------------
function renderScanView() {
  if (!state.classes.length || !state.activeExam) {
    return `
      <div class="bg-white border border-slate-200 rounded-2xl p-6 text-center space-y-3">
        <div class="font-bold text-slate-900">Set Up a Class &amp; Exam First</div>
        <p class="text-xs text-slate-500">Upload an exam problem and generate the answer key before scanning student booklets.</p>
        <button onclick="switchTab('exam')" class="bg-[#1E3A8A] text-white text-xs font-semibold px-4 py-2 rounded-xl">Go to Exam &amp; Key</button>
      </div>
    `;
  }

  const ex = state.activeExam;
  const classOpts = state.classes
    .map((c) => `<option value="${c.id}" ${c.id === state.activeClassId ? "selected" : ""}>${esc(c.name)}</option>`)
    .join("");
  const examOpts = state.exams
    .map((e) => `<option value="${e.id}" ${e.id === state.activeExamId ? "selected" : ""}>${esc(e.title)} (${e.set_count} Set${e.set_count > 1 ? "s" : ""})</option>`)
    .join("");

  const setOpts =
    `<option value="AUTO" ${state.scannerSetMode === "AUTO" ? "selected" : ""}>Auto-Detect Set (${ex.available_sets.map((s) => `Set ${s}`).join(", ")})</option>` +
    ex.available_sets
      .map((s) => `<option value="${s}" ${state.scannerSetMode === s ? "selected" : ""}>Force Set ${s}</option>`)
      .join("");

  let html = `
    <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2.5 shadow-2xs">
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
        <div>
          <label class="block text-[11px] font-semibold text-slate-500 mb-1">Class</label>
          <select id="scan-sel-class" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">${classOpts}</select>
        </div>
        <div>
          <label class="block text-[11px] font-semibold text-slate-500 mb-1">Exam</label>
          <select id="scan-sel-exam" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">${examOpts}</select>
        </div>
      </div>
    </div>

    <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-3 shadow-2xs">
      <div>
        <div class="font-bold text-slate-900 text-sm">Multi-Page Booklet Scanner</div>
        <p class="text-[11px] text-slate-500">Add unlimited pages (Page 1, 2, 3...) — auto-detects Set A/B &amp; stitches split SQL queries across pages.</p>
      </div>

      <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
        <input id="scan-stu-name" value="${esc(state.draftStudentName)}" placeholder="Student Name (auto-detected if blank)" class="border border-slate-300 rounded-xl px-3 py-2 text-sm" />
        <input id="scan-stu-id" value="${esc(state.draftStudentId)}" placeholder="Student ID (optional)" class="border border-slate-300 rounded-xl px-3 py-2 text-sm" />
      </div>

      ${ex.set_count > 1 ? `
        <div>
          <label class="block text-[11px] font-semibold text-slate-500 mb-1">Exam Set Detection</label>
          <select id="scan-set-mode" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">${setOpts}</select>
        </div>
      ` : ""}

      <div class="grid grid-cols-3 gap-2">
        <label class="cursor-pointer bg-blue-50 text-[#1E3A8A] font-bold text-xs py-2.5 px-2 rounded-xl text-center hover:bg-blue-100">
          📷 Camera
          <input id="input-booklet-camera" type="file" accept="image/*" capture="environment" class="hidden" />
        </label>
        <label class="cursor-pointer bg-blue-50 text-[#1E3A8A] font-bold text-xs py-2.5 px-2 rounded-xl text-center hover:bg-blue-100">
          🖼 Gallery / PDF
          <input id="input-booklet-files" type="file" accept="image/*,.pdf" multiple class="hidden" />
        </label>
        <button id="btn-manual-sql" class="border border-slate-300 text-slate-700 font-semibold text-xs py-2.5 px-2 rounded-xl hover:bg-slate-50">⌨ Manual</button>
      </div>

      <div class="flex items-center justify-between text-xs">
        <span class="px-2.5 py-1 rounded-full font-semibold ${state.queuedPages.length ? "bg-blue-50 text-[#1E3A8A]" : "bg-slate-100 text-slate-500"}">
          ${state.queuedPages.length} Page(s) Queued (No Page Limit)
        </span>
        ${state.queuedPages.length ? `<button id="btn-clear-queue" class="text-xs font-semibold text-red-600 hover:underline">Clear All</button>` : ""}
      </div>

      ${state.queuedPages.length ? `
        <div class="space-y-2">
          ${state.queuedPages.map((pg, i) => `
            <div class="flex items-center gap-2.5 p-2 rounded-xl bg-slate-50 border border-slate-200">
              ${pg.isPdf
                ? `<div class="w-12 h-16 rounded-lg bg-red-50 text-red-700 flex items-center justify-center font-bold text-xs shrink-0">PDF</div>`
                : `<img src="${pg.previewUrl}" data-zoom-queue="${i}" style="transform: rotate(${pg.rotation}deg)" class="w-12 h-16 object-cover rounded-lg border border-slate-200 cursor-pointer shrink-0" />`}
              <div class="flex-1 min-w-0">
                <div class="flex items-center gap-1.5">
                  <span class="text-[11px] font-bold bg-[#1E3A8A] text-white px-2 py-0.5 rounded-full">Page ${i + 1}</span>
                  ${pg.rotation ? `<span class="text-[10px] font-semibold bg-blue-100 text-blue-700 px-1.5 py-0.5 rounded">${pg.rotation}°</span>` : ""}
                </div>
                <div class="text-xs text-slate-600 truncate mt-0.5">${esc(pg.name)}</div>
                <div class="flex items-center gap-1 mt-1">
                  <button data-pg-up="${i}" class="px-2 py-0.5 text-xs bg-white border border-slate-200 rounded-md" ${i === 0 ? "disabled" : ""}>↑</button>
                  <button data-pg-dn="${i}" class="px-2 py-0.5 text-xs bg-white border border-slate-200 rounded-md" ${i === state.queuedPages.length - 1 ? "disabled" : ""}>↓</button>
                  ${!pg.isPdf ? `<button data-pg-rot="${i}" class="px-2 py-0.5 text-xs bg-white border border-slate-200 rounded-md">↻ 90°</button>` : ""}
                  <button data-pg-del="${i}" class="px-2 py-0.5 text-xs bg-white border border-red-200 text-red-600 rounded-md">✕</button>
                </div>
              </div>
            </div>
          `).join("")}
        </div>
      ` : ""}

      <button id="btn-scan-grade" ${!state.queuedPages.length ? "disabled" : ""} class="w-full py-3 rounded-xl font-bold text-sm transition ${
        state.queuedPages.length
          ? "bg-[#1E3A8A] text-white hover:bg-blue-900 shadow-xs"
          : "bg-slate-200 text-slate-400 cursor-not-allowed"
      }">
        ${state.queuedPages.length ? `Scan & Grade Booklet (${state.queuedPages.length} Page${state.queuedPages.length > 1 ? "s" : ""})` : "Add Booklet Pages Above to Scan"}
      </button>
    </div>
  `;

  // Active Graded Booklet Review
  if (state.activeSubmission) {
    const sub = state.activeSubmission;
    const passCls = sub.passed ? "bg-emerald-50 text-emerald-700" : "bg-red-50 text-red-700";
    const fellBack = (sub.notes || "").toLowerCase().includes("fell back") || (sub.grading_engine || "").includes("Offline");
    html += `
      <div class="pt-1">
        <h2 class="text-sm font-bold text-slate-900">Graded Booklet Breakdown</h2>
        <p class="text-[11px] text-slate-500">Tap Edit on any item to correct OCR SQL or override points</p>
      </div>

      <div class="bg-white border-2 border-blue-500 rounded-2xl p-4 space-y-3 shadow-xs">
        <div class="flex items-start justify-between gap-2">
          <div class="min-w-0">
            <div class="flex items-center gap-1.5">
              <div class="font-extrabold text-slate-900 text-base truncate">${esc(sub.student_name)}</div>
              <button id="btn-edit-student" title="Edit Student Name & ID" class="px-1.5 py-0.5 text-[11px] font-semibold text-blue-700 bg-blue-50 hover:bg-blue-100 rounded-lg shrink-0">✏️ Edit</button>
            </div>
            <div class="text-[11px] text-slate-500">ID: ${esc(sub.student_id || "N/A")} • ${sub.page_count} page(s) • ${esc(sub.scanned_at)}</div>
          </div>
          <span class="px-2.5 py-1 rounded-full text-xs font-bold shrink-0 ${passCls}">${sub.passed ? "✓ PASSED" : "✕ FAILED"}</span>
        </div>

        ${ex.set_count > 1 ? `
          <div class="flex flex-wrap items-center gap-1.5">
            <span class="px-2.5 py-0.5 rounded-full text-xs font-bold bg-[#1E3A8A] text-white">SET ${esc(sub.exam_set)}</span>
            ${sub.set_auto_detected ? `<span class="px-2.5 py-0.5 rounded-full text-xs font-semibold bg-violet-100 text-violet-800">✦ Auto-Detected</span>` : ""}
          </div>
          ${sub.set_detection_note ? `<div class="text-[11px] text-violet-700 italic">${esc(sub.set_detection_note)}</div>` : ""}
        ` : ""}

        <div class="flex flex-wrap items-center gap-2">
          <span class="text-2xl font-extrabold text-[#1E3A8A]">${fmtNum(sub.total_score)} / ${fmtNum(sub.max_score)} pts</span>
          <span class="px-2.5 py-0.5 rounded-full text-xs font-bold ${passCls}">${Number(sub.percentage).toFixed(1)}%</span>
          <span class="px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-violet-50 text-violet-700">${esc(sub.grading_engine)}</span>
        </div>

        ${sub.notes ? `
          <div class="text-[11px] px-3 py-2 rounded-xl ${fellBack ? "bg-amber-50 text-amber-900" : "bg-blue-50 text-blue-800"}">
            ${esc(sub.notes)}
          </div>
        ` : ""}

        ${ex.set_count > 1 ? `
          <div class="flex items-center gap-2">
            <label class="text-xs font-semibold text-slate-600 shrink-0">Re-grade Set:</label>
            <select id="sel-switch-set" class="flex-1 border border-slate-300 rounded-xl px-2.5 py-1.5 text-xs bg-white">
              ${ex.available_sets.map((s) => `<option value="${s}" ${s === sub.exam_set ? "selected" : ""}>Set ${s}</option>`).join("")}
            </select>
          </div>
        ` : ""}

        <div class="flex flex-wrap gap-2">
          <button id="btn-view-pages" class="flex-1 bg-blue-50 text-[#1E3A8A] font-bold text-xs py-2 px-2 rounded-xl hover:bg-blue-100">🖼 Pages (${sub.page_count})</button>
          <button id="btn-regrade-sub" class="flex-1 bg-emerald-50 text-emerald-800 font-bold text-xs py-2 px-2 rounded-xl hover:bg-emerald-100">↻ Re-Grade</button>
          ${sub.page_count > 0 ? `<button id="btn-rescan-sub" class="flex-1 bg-violet-50 text-violet-800 font-bold text-xs py-2 px-2 rounded-xl hover:bg-violet-100">✦ Re-Scan</button>` : ""}
          <button id="btn-del-sub" class="px-3 text-red-600 border border-red-200 rounded-xl text-xs font-bold hover:bg-red-50">🗑</button>
        </div>
      </div>

      <div class="space-y-2.5">
        ${sub.answers.map((ans) => {
          const stMap = {
            exact: ["Exact Match", "bg-emerald-50 text-emerald-700"],
            verified: ["Verified", "bg-emerald-50 text-emerald-700"],
            partial: ["Partial Credit", "bg-amber-50 text-amber-800"],
            incorrect: ["Incorrect", "bg-red-50 text-red-700"],
            blank: ["Unanswered", "bg-slate-100 text-slate-500"],
          };
          const [stLbl, stCls] = stMap[ans.status] || ["Pending", "bg-blue-50 text-blue-700"];
          return `
            <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2 shadow-2xs">
              <div class="flex items-start justify-between gap-2">
                <div class="flex flex-wrap gap-1.5">
                  <span class="text-[11px] font-bold bg-[#1E3A8A] text-white px-2 py-0.5 rounded-full">${esc(fmtQ(ans.question_number))}</span>
                  <span class="text-[11px] font-bold px-2 py-0.5 rounded-full ${stCls}">${fmtNum(ans.score)} / ${fmtNum(ans.max_points)} pts</span>
                  <span class="text-[11px] font-semibold px-2 py-0.5 rounded-full ${stCls}">${stLbl}</span>
                  ${ans.source_pages ? `<span class="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-blue-50 text-blue-700">📄 ${esc(ans.source_pages)}</span>` : ""}
                  ${ans.execution_match === true ? `<span class="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700">▶ Sandbox OK</span>` : ""}
                  ${ans.manual_override ? `<span class="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-violet-100 text-violet-800">Override</span>` : ""}
                </div>
                <div class="flex items-center gap-1 shrink-0">
                  <label title="Scan this item with Camera" class="cursor-pointer inline-flex items-center gap-1 ${!ans.extracted_sql ? "px-2 py-1 text-[11px] font-bold bg-blue-50 text-[#1E3A8A] border border-blue-200 hover:bg-blue-100" : "p-1.5 text-slate-500 hover:text-[#1E3A8A] hover:bg-blue-50"} rounded-lg transition">
                    <span>📷${!ans.extracted_sql ? " Scan" : ""}</span>
                    <input type="file" accept="image/*" capture="environment" data-scan-item-cam="${ans.id}" class="hidden" />
                  </label>
                  <button data-edit-ans="${ans.id}" class="p-1.5 text-slate-500 hover:text-blue-700 rounded-lg shrink-0" title="Edit / Override / Photo Extract">✏️</button>
                </div>
              </div>
              <div class="code-box"><div class="text-[10px] font-bold text-amber-400 mb-1">STUDENT BOOKLET MYSQL</div>${esc(ans.extracted_sql || "(empty)")}</div>
              ${ans.expected_sql ? `<div class="code-box"><div class="text-[10px] font-bold text-emerald-400 mb-1">EXPECTED ANSWER KEY</div>${esc(ans.expected_sql)}</div>` : ""}
              ${ans.feedback ? `<p class="text-xs text-slate-600">${esc(ans.feedback)}</p>` : ""}
            </div>
          `;
        }).join("")}
      </div>
    `;
  }

  // Recent Scanned Booklets
  html += `
    <div class="pt-1">
      <h2 class="text-sm font-bold text-slate-900">Scanned Booklets (${state.submissions.length})</h2>
      <p class="text-[11px] text-slate-500">Tap a student to review their multi-page answers</p>
    </div>
  `;
  if (!state.submissions.length) {
    html += `<div class="bg-white border border-slate-200 rounded-2xl p-5 text-center text-xs text-slate-500">No booklets scanned for this exam yet.</div>`;
  } else {
    html += state.submissions.map((s) => {
      const sel = s.id === state.activeSubmissionId;
      const pCls = s.passed ? "bg-emerald-50 text-emerald-700" : "bg-red-50 text-red-700";
      return `
        <button data-pick-sub="${s.id}" class="w-full text-left bg-white border ${sel ? "border-blue-500 ring-1 ring-blue-100" : "border-slate-200"} rounded-2xl p-3.5 flex items-center justify-between gap-2 shadow-2xs hover:bg-slate-50">
          <div class="min-w-0">
            <div class="flex items-center gap-1.5">
              <span class="font-bold text-sm text-slate-900 truncate">${esc(s.student_name)}</span>
              ${ex.set_count > 1 ? `<span class="text-[10px] font-bold bg-blue-50 text-blue-700 px-2 py-0.5 rounded-full">Set ${esc(s.exam_set)}</span>` : ""}
            </div>
            <div class="text-[11px] text-slate-500">ID: ${esc(s.student_id || "-")} • ${s.page_count} page(s)</div>
          </div>
          <div class="text-right shrink-0">
            <div class="font-bold text-sm text-[#1E3A8A]">${fmtNum(s.total_score)} / ${fmtNum(s.max_score)}</div>
            <span class="text-[11px] font-bold px-2 py-0.5 rounded-full ${pCls}">${Number(s.percentage).toFixed(1)}%</span>
          </div>
        </button>
      `;
    }).join("");
  }

  return html;
}

// ------------------------------------------------------------------
// TAB 4: SUMMARY & EXPORTS
// ------------------------------------------------------------------
function renderSummaryView() {
  if (!state.classes.length || !state.activeExam || !state.summary) {
    return `
      <div class="bg-white border border-slate-200 rounded-2xl p-6 text-center space-y-3">
        <div class="font-bold text-slate-900">No Exam Summary Yet</div>
        <p class="text-xs text-slate-500">Create a class, upload an exam, and scan booklets to view analytics and export reports.</p>
        <button onclick="switchTab('classes')" class="bg-[#1E3A8A] text-white text-xs font-semibold px-4 py-2 rounded-xl">Go to Classes</button>
      </div>
    `;
  }

  const s = state.summary;
  const classOpts = state.classes
    .map((c) => `<option value="${c.id}" ${c.id === state.activeClassId ? "selected" : ""}>${esc(c.name)}</option>`)
    .join("");
  const examOpts = state.exams
    .map((e) => `<option value="${e.id}" ${e.id === state.activeExamId ? "selected" : ""}>${esc(e.title)}</option>`)
    .join("");

  let html = `
    <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2.5 shadow-2xs">
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
        <select id="sum-sel-class" class="border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">${classOpts}</select>
        <select id="sum-sel-exam" class="border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">${examOpts}</select>
      </div>
      ${s.set_count > 1 ? `
        <select id="sum-sel-set" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">
          <option value="ALL" ${state.summarySetFilter === "ALL" ? "selected" : ""}>All Sets (${Object.values(s.set_counts || {}).reduce((a, b) => a + b, 0)} students)</option>
          ${Object.keys(s.set_counts || {}).sort().map((k) => `<option value="${k}" ${state.summarySetFilter === k ? "selected" : ""}>Set ${k} (${s.set_counts[k]} students)</option>`).join("")}
        </select>
      ` : ""}
    </div>
  `;

  if (s.total_students === 0) {
    html += `
      <div class="bg-white border border-slate-200 rounded-2xl p-6 text-center space-y-3">
        <div class="font-bold text-slate-900 text-sm">No Scanned Exams Yet</div>
        <p class="text-xs text-slate-500">Scan one or more student booklets in the Scan Booklet tab to generate the class results summary.</p>
        <button onclick="switchTab('scan')" class="bg-[#1E3A8A] text-white text-xs font-bold px-4 py-2.5 rounded-xl">Scan First Booklet</button>
      </div>
    `;
    return html;
  }

  const baseExport = `/api/exams/${s.exam_id}/export`;
  const qs = `?set_filter=${encodeURIComponent(state.summarySetFilter)}`;

  html += `
    <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2 shadow-2xs">
      <div class="font-bold text-slate-900 text-xs">Export Summary Report</div>
      <div class="grid grid-cols-3 gap-2">
        <a href="${baseExport}/xlsx${qs}" class="text-center bg-emerald-700 text-white font-bold text-xs py-2.5 rounded-xl hover:bg-emerald-800">📊 Excel</a>
        <a href="${baseExport}/csv${qs}" class="text-center bg-blue-50 text-[#1E3A8A] font-bold text-xs py-2.5 rounded-xl hover:bg-blue-100">📄 CSV</a>
        <a href="${baseExport}/html${qs}" target="_blank" class="text-center border border-slate-300 text-slate-700 font-bold text-xs py-2.5 rounded-xl hover:bg-slate-50">🖨 Report</a>
      </div>
    </div>

    <div class="grid grid-cols-2 gap-2.5">
      <div class="bg-blue-50 rounded-2xl p-3">
        <div class="text-[10px] font-bold text-slate-500">STUDENTS SCANNED</div>
        <div class="text-xl font-extrabold text-[#1E3A8A]">${s.total_students}</div>
        <div class="text-[11px] text-slate-500">${s.total_pages_scanned} total pages</div>
      </div>
      <div class="bg-sky-50 rounded-2xl p-3">
        <div class="text-[10px] font-bold text-slate-500">CLASS AVERAGE</div>
        <div class="text-xl font-extrabold text-blue-700">${Number(s.average_percentage).toFixed(1)}%</div>
        <div class="text-[11px] text-slate-500">${fmtNum(s.average_score)} / ${fmtNum(s.max_points)} pts</div>
      </div>
      <div class="${s.pass_rate >= 60 ? "bg-emerald-50" : "bg-red-50"} rounded-2xl p-3">
        <div class="text-[10px] font-bold text-slate-500">PASS RATE</div>
        <div class="text-xl font-extrabold ${s.pass_rate >= 60 ? "text-emerald-700" : "text-red-700"}">${Number(s.pass_rate).toFixed(1)}%</div>
        <div class="text-[11px] text-slate-500">${s.pass_count} Pass • ${s.fail_count} Fail (≥${fmtNum(s.passing_threshold)}%)</div>
      </div>
      <div class="bg-violet-50 rounded-2xl p-3">
        <div class="text-[10px] font-bold text-slate-500">HIGH / LOW</div>
        <div class="text-xl font-extrabold text-violet-700">${fmtNum(s.highest_score)} / ${fmtNum(s.lowest_score)}</div>
        <div class="text-[11px] text-slate-500">Median: ${fmtNum(s.median_score)} pts</div>
      </div>
    </div>

    <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2 shadow-2xs">
      <div class="font-bold text-slate-900 text-xs">Score Distribution</div>
      ${Object.entries(s.score_brackets || {}).map(([b, cnt]) => {
        const pct = s.total_students ? Math.round((cnt / s.total_students) * 100) : 0;
        const barCol = b === "90-100%" ? "bg-emerald-600" : b === "80-89%" ? "bg-teal-600" : b === "70-79%" ? "bg-blue-600" : b === "60-69%" ? "bg-amber-500" : "bg-red-600";
        return `
          <div class="flex items-center gap-2 text-xs">
            <span class="w-16 font-semibold text-slate-700">${b}</span>
            <div class="flex-1 h-2.5 bg-slate-100 rounded-full overflow-hidden">
              <div class="${barCol} h-full rounded-full" style="width:${pct}%"></div>
            </div>
            <span class="w-6 text-right font-bold text-slate-800">${cnt}</span>
          </div>
        `;
      }).join("")}
    </div>

    <div class="pt-1">
      <h2 class="text-sm font-bold text-slate-900">Student Results (${s.total_students})</h2>
      <p class="text-[11px] text-slate-500">Tap any student to inspect their graded booklet</p>
    </div>

    <div class="space-y-2.5">
      ${s.submissions.map((sub, idx) => {
        const passed = sub.percentage >= s.passing_threshold;
        return `
          <div data-inspect-sub="${sub.id}" class="cursor-pointer bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2 shadow-2xs hover:bg-slate-50">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-2.5 min-w-0">
                <span class="w-7 h-7 rounded-full ${idx < 3 ? "bg-[#1E3A8A]" : "bg-slate-400"} text-white text-xs font-bold flex items-center justify-center shrink-0">#${idx + 1}</span>
                <div class="min-w-0">
                  <div class="flex items-center gap-1.5">
                    <span class="font-bold text-sm text-slate-900 truncate">${esc(sub.student_name)}</span>
                    <button data-edit-sub-student="${sub.id}" title="Edit Student Name & ID" class="px-1.5 py-0.5 text-[10px] font-semibold text-blue-700 bg-blue-50 hover:bg-blue-100 rounded-md shrink-0">✏️</button>
                    ${s.set_count > 1 ? `<span class="text-[10px] font-bold bg-blue-50 text-blue-700 px-2 py-0.5 rounded-full">Set ${esc(sub.exam_set)}</span>` : ""}
                  </div>
                  <div class="text-[11px] text-slate-500">ID: ${esc(sub.student_id || "-")} • ${sub.page_count} page(s)</div>
                </div>
              </div>
              <div class="text-right shrink-0">
                <div class="font-bold text-sm text-[#1E3A8A]">${fmtNum(sub.total_score)} / ${fmtNum(sub.max_score)}</div>
                <span class="text-[10px] font-bold px-2 py-0.5 rounded-full ${passed ? "bg-emerald-50 text-emerald-700" : "bg-red-50 text-red-700"}">${Number(sub.percentage).toFixed(1)}% • ${passed ? "PASS" : "FAIL"}</span>
              </div>
            </div>
            <div class="flex flex-wrap gap-1">
              ${(sub.answers || []).map((a) => {
                const cls = a.score >= a.max_points ? "bg-emerald-50 text-emerald-700" : a.score > 0 ? "bg-amber-50 text-amber-800" : "bg-red-50 text-red-700";
                return `<span class="text-[10px] font-semibold px-2 py-0.5 rounded-full ${cls}">${esc(fmtQ(a.question_number))}: ${fmtNum(a.score)}/${fmtNum(a.max_points)}</span>`;
              }).join("")}
            </div>
          </div>
        `;
      }).join("")}
    </div>

    <div class="pt-1">
      <h2 class="text-sm font-bold text-slate-900">Question Item Analysis</h2>
      <p class="text-[11px] text-slate-500">Per-question mastery and common MySQL mistakes</p>
    </div>

    <div class="space-y-2.5">
      ${s.question_analytics.map((qa) => {
        const barCol = qa.avg_percentage >= 75 ? "bg-emerald-600" : qa.avg_percentage >= 50 ? "bg-amber-500" : "bg-red-600";
        const badgeCls = qa.avg_percentage >= 75 ? "bg-emerald-50 text-emerald-700" : qa.avg_percentage >= 50 ? "bg-amber-50 text-amber-800" : "bg-red-50 text-red-700";
        return `
          <div class="bg-white border border-slate-200 rounded-2xl p-3.5 space-y-2 shadow-2xs">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-1.5">
                ${s.set_count > 1 ? `<span class="text-[10px] font-bold bg-blue-50 text-blue-700 px-2 py-0.5 rounded-full">Set ${esc(qa.set_label)}</span>` : ""}
                <span class="text-[11px] font-bold bg-[#1E3A8A] text-white px-2 py-0.5 rounded-full">${esc(fmtQ(qa.question_number))}</span>
                <span class="text-xs font-bold text-slate-800">Avg ${fmtNum(qa.avg_score)} / ${fmtNum(qa.max_points)}</span>
              </div>
              <span class="text-[11px] font-bold px-2 py-0.5 rounded-full ${badgeCls}">${Number(qa.avg_percentage).toFixed(1)}%</span>
            </div>
            <p class="text-xs text-slate-600 line-clamp-2">${esc(qa.prompt_text)}</p>
            <div class="h-2 bg-slate-100 rounded-full overflow-hidden">
              <div class="${barCol} h-full rounded-full" style="width:${Math.min(100, Math.max(0, qa.avg_percentage))}%"></div>
            </div>
            <div class="flex flex-wrap gap-1.5 text-[10px] font-semibold">
              <span class="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700">Full: ${qa.full_credit_count}</span>
              <span class="px-2 py-0.5 rounded-full bg-amber-50 text-amber-800">Partial: ${qa.partial_credit_count}</span>
              <span class="px-2 py-0.5 rounded-full bg-red-50 text-red-700">Zero: ${qa.zero_credit_count}</span>
            </div>
            <div class="text-[11px] text-slate-500 italic">Common note: ${esc(qa.common_issue)}</div>
          </div>
        `;
      }).join("")}
    </div>
  `;
  return html;
}

// ------------------------------------------------------------------
// Event Binding per Tab
// ------------------------------------------------------------------
function bindCurrentTabEvents() {
  if (state.tab === "classes") bindClassesEvents();
  else if (state.tab === "exam") bindExamEvents();
  else if (state.tab === "scan") bindScanEvents();
  else bindSummaryEvents();
}

function bindClassesEvents() {
  const btnNew = document.getElementById("btn-new-class");
  if (btnNew) btnNew.onclick = openCreateClassModal;

  const btnDemo = document.getElementById("btn-load-demo");
  if (btnDemo) {
    btnDemo.onclick = async () => {
      setBusy("Loading demo MySQL class, exam & 3 multi-page booklets...");
      try {
        const res = await api("/api/demo", { method: "POST" });
        state.activeClassId = res.class.id;
        state.activeExamId = res.exam.id;
        toast(res.message, "success");
        await switchTab("summary");
      } catch (e) {
        toast(e.message, "error");
      } finally {
        setBusy(null);
      }
    };
  }

  document.querySelectorAll("[data-open-class]").forEach((btn) => {
    btn.onclick = async () => {
      state.activeClassId = Number(btn.dataset.openClass);
      state.activeExamId = null;
      state.activeSubmissionId = null;
      await switchTab(btn.dataset.go || "exam");
    };
  });

  document.querySelectorAll("[data-del-class]").forEach((btn) => {
    btn.onclick = () => {
      const cid = Number(btn.dataset.delClass);
      const cls = state.classes.find((c) => c.id === cid);
      if (!cls) return;
      openModal(
        "Remove Class?",
        `<p class="text-sm text-slate-700">Permanently remove <strong>${esc(cls.name)}</strong>?</p>
         <div class="bg-red-50 text-red-700 text-xs rounded-xl p-3">This also deletes ${cls.exam_count} exam(s) and ${cls.submission_count} scanned booklet(s).</div>`,
        `<button onclick="closeModal()" class="px-3.5 py-2 text-xs font-semibold text-slate-600 rounded-xl">Cancel</button>
         <button id="confirm-del-cls" class="px-4 py-2 text-xs font-bold bg-red-600 text-white rounded-xl">Remove Class</button>`
      );
      document.getElementById("confirm-del-cls").onclick = async () => {
        closeModal();
        await api(`/api/classes/${cid}`, { method: "DELETE" });
        if (state.activeClassId === cid) {
          state.activeClassId = null;
          state.activeExamId = null;
        }
        toast(`Removed class '${cls.name}'.`);
        await loadAndRenderCurrentTab();
      };
    };
  });
}

function openCreateClassModal() {
  openModal(
    "Create New Class",
    `
      <div class="space-y-2.5">
        <input id="cls-name" placeholder="Class Name * (e.g. CCE104/L - Information Management)" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
        <input id="cls-section" placeholder="Section / Schedule (e.g. BSIT 2A)" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
        <input id="cls-term" placeholder="Academic Term (e.g. 1st Sem 2026-2027)" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
        <input id="cls-inst" placeholder="Instructor Name" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
        <textarea id="cls-desc" rows="2" placeholder="Description (optional)" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm"></textarea>
      </div>
    `,
    `<button onclick="closeModal()" class="px-3.5 py-2 text-xs font-semibold text-slate-600 rounded-xl">Cancel</button>
     <button id="save-new-cls" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Create Class</button>`
  );
  document.getElementById("save-new-cls").onclick = async () => {
    const name = document.getElementById("cls-name").value.trim();
    if (!name) return toast("Please enter a class name.", "error");
    try {
      const res = await api("/api/classes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name,
          section: document.getElementById("cls-section").value.trim(),
          term: document.getElementById("cls-term").value.trim(),
          instructor: document.getElementById("cls-inst").value.trim(),
          description: document.getElementById("cls-desc").value.trim(),
        }),
      });
      state.activeClassId = res.class.id;
      state.activeExamId = null;
      closeModal();
      toast(`Created class '${res.class.name}'.`, "success");
      await loadAndRenderCurrentTab();
    } catch (e) {
      toast(e.message, "error");
    }
  };
}

function bindExamEvents() {
  const selCls = document.getElementById("sel-exam-class");
  if (selCls) {
    selCls.onchange = async () => {
      state.activeClassId = Number(selCls.value);
      state.activeExamId = null;
      state.activeSet = "A";
      await loadAndRenderCurrentTab();
    };
  }
  const selEx = document.getElementById("sel-exam-id");
  if (selEx) {
    selEx.onchange = async () => {
      state.activeExamId = Number(selEx.value);
      state.activeSet = "A";
      await loadAndRenderCurrentTab();
    };
  }

  const btnNewEx = document.getElementById("btn-new-exam");
  if (btnNewEx) {
    btnNewEx.onclick = () => {
      openModal(
        "Create Laboratory Exam",
        `<div class="space-y-2.5">
          <input id="new-ex-title" placeholder="Exam Title * (e.g. 1st Practical Exam)" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
          <div>
            <label class="block text-xs font-semibold text-slate-600 mb-1">Number of Sets (e.g. 2 for Set A &amp; Set B)</label>
            <input id="new-ex-sets" type="number" min="1" max="10" value="2" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
          </div>
        </div>`,
        `<button onclick="closeModal()" class="px-3.5 py-2 text-xs font-semibold text-slate-600">Cancel</button>
         <button id="confirm-new-ex" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Create Exam</button>`
      );
      document.getElementById("confirm-new-ex").onclick = async () => {
        const title = document.getElementById("new-ex-title").value.trim();
        const set_count = Math.max(1, Math.min(10, Number(document.getElementById("new-ex-sets").value || 1)));
        if (!title) return toast("Enter an exam title.", "error");
        const res = await api(`/api/classes/${state.activeClassId}/exams`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title, set_count }),
        });
        state.activeExamId = res.exam.id;
        state.activeSet = "A";
        closeModal();
        toast(`Created '${title}' (${set_count} set${set_count > 1 ? "s" : ""}).`, "success");
        await loadAndRenderCurrentTab();
      };
    };
  }

  const btnDelEx = document.getElementById("btn-del-exam");
  if (btnDelEx) {
    btnDelEx.onclick = async () => {
      if (!confirm(`Delete exam '${state.activeExam.title}' and all scanned booklets?`)) return;
      await api(`/api/exams/${state.activeExamId}`, { method: "DELETE" });
      state.activeExamId = null;
      toast("Exam deleted.");
      await loadAndRenderCurrentTab();
    };
  }

  async function updateSetsCount(newVal) {
    const sc = Math.max(1, Math.min(10, Number(newVal || 1)));
    await api(`/api/exams/${state.activeExamId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ set_count: sc }),
    });
    toast(`Exam set to ${sc} set(s).`, "success");
    await loadAndRenderCurrentTab();
  }
  const dec = document.getElementById("btn-sets-dec");
  const inc = document.getElementById("btn-sets-inc");
  const inpSc = document.getElementById("input-set-count");
  if (dec) dec.onclick = () => updateSetsCount(state.activeExam.set_count - 1);
  if (inc) inc.onclick = () => updateSetsCount(state.activeExam.set_count + 1);
  if (inpSc) inpSc.onchange = () => updateSetsCount(inpSc.value);

  document.querySelectorAll("[data-pick-set]").forEach((btn) => {
    btn.onclick = async () => {
      state.activeSet = btn.dataset.pickSet;
      await loadAndRenderCurrentTab();
    };
  });

  async function uploadProblemFiles(fileList, isNewExam) {
    if (!fileList || !fileList.length) return;
    const targetSet = isNewExam ? "A" : state.activeSet;
    setBusy(`Extracting Set ${targetSet} questions & points...`);
    try {
      const fd = new FormData();
      fd.append("class_id", String(state.activeClassId));
      fd.append("set_label", targetSet);
      if (isNewExam) {
        fd.append("exam_title", (document.getElementById("quick-exam-title")?.value || "").trim());
        fd.append("set_count", String(document.getElementById("quick-exam-sets")?.value || 2));
      } else {
        fd.append("exam_id", String(state.activeExamId));
      }
      for (const f of fileList) {
        const compressed = await compressImageIfNeeded(f, 1600, 0.85);
        fd.append("files", compressed, compressed.name);
      }
      const res = await api("/api/exams/upload-problem", { method: "POST", body: fd });
      state.activeExamId = res.exam.id;
      state.activeSet = targetSet;
      state.lastExtractionNote = res.message;
      toast(res.message, "success");
      await loadAndRenderCurrentTab();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      setBusy(null);
    }
  }

  const inpNew = document.getElementById("input-prob-new");
  if (inpNew) inpNew.onchange = (e) => uploadProblemFiles(e.target.files, true);
  const inpSet = document.getElementById("input-prob-set");
  if (inpSet) inpSet.onchange = (e) => uploadProblemFiles(e.target.files, false);

  const btnPaste = document.getElementById("btn-paste-prob");
  if (btnPaste) {
    btnPaste.onclick = () => {
      openModal(
        `Paste Problem Text (Set ${state.activeSet})`,
        `<div class="space-y-2.5">
          <input id="paste-title" value="${esc(state.activeExam ? state.activeExam.title : "MySQL Lab Exam")}" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
          <textarea id="paste-raw" rows="7" placeholder="Paste questions with points, e.g.&#10;1. Select all BSIT students... (5 pts)" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs font-mono"></textarea>
        </div>`,
        `<button onclick="closeModal()" class="px-3.5 py-2 text-xs font-semibold text-slate-600">Cancel</button>
         <button id="confirm-paste" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Extract Questions</button>`
      );
      document.getElementById("confirm-paste").onclick = async () => {
        const raw_text = document.getElementById("paste-raw").value.trim();
        if (!raw_text) return;
        closeModal();
        setBusy("Parsing questions & points...");
        try {
          const res = await api("/api/exams/extract-text", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              class_id: state.activeClassId,
              exam_id: state.activeExamId,
              exam_title: document.getElementById("paste-title").value.trim(),
              set_label: state.activeSet,
              set_count: state.activeExam ? state.activeExam.set_count : Number(document.getElementById("quick-exam-sets")?.value || 1),
              raw_text,
            }),
          });
          state.activeExamId = res.exam.id;
          state.lastExtractionNote = res.message;
          toast(res.message, "success");
          await loadAndRenderCurrentTab();
        } catch (e) {
          toast(e.message, "error");
        } finally {
          setBusy(null);
        }
      };
    };
  }

  const btnSchema = document.getElementById("btn-edit-schema");
  if (btnSchema) {
    btnSchema.onclick = () => {
      const ex = state.activeExam;
      openModal(
        "Database Schema & Sandbox DDL",
        `<div class="space-y-2.5">
          <div><label class="text-xs font-semibold text-slate-600">Schema Description</label>
          <textarea id="sch-desc" rows="3" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs">${esc(ex.schema_description)}</textarea></div>
          <div><label class="text-xs font-semibold text-slate-600">CREATE TABLE SQL (Sandbox)</label>
          <textarea id="sch-ddl" rows="5" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs font-mono">${esc(ex.schema_sql)}</textarea></div>
          <div><label class="text-xs font-semibold text-slate-600">Sample INSERT Data (Sandbox)</label>
          <textarea id="sch-seed" rows="4" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs font-mono">${esc(ex.seed_sql)}</textarea></div>
        </div>`,
        `<button onclick="closeModal()" class="px-3.5 py-2 text-xs font-semibold text-slate-600">Cancel</button>
         <button id="save-schema" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Save Schema</button>`
      );
      document.getElementById("save-schema").onclick = async () => {
        await api(`/api/exams/${state.activeExamId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            schema_description: document.getElementById("sch-desc").value,
            schema_sql: document.getElementById("sch-ddl").value,
            seed_sql: document.getElementById("sch-seed").value,
          }),
        });
        closeModal();
        toast("Schema saved.", "success");
        await loadAndRenderCurrentTab();
      };
    };
  }

  async function genKey(setLbl) {
    setBusy(`Generating MySQL answer keys (${setLbl === "ALL" ? "All Sets" : "Set " + setLbl})...`);
    try {
      const res = await api(`/api/exams/${state.activeExamId}/generate-key`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ set_label: setLbl }),
      });
      toast(res.message, "success");
      await loadAndRenderCurrentTab();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      setBusy(null);
    }
  }
  const btnGenOne = document.getElementById("btn-gen-key-set");
  const btnGenAll = document.getElementById("btn-gen-key-all");
  if (btnGenOne) btnGenOne.onclick = () => genKey(state.activeSet);
  if (btnGenAll) btnGenAll.onclick = () => genKey("ALL");

  const btnAddQ = document.getElementById("btn-add-q");
  if (btnAddQ) btnAddQ.onclick = () => openQuestionModal(null);

  document.querySelectorAll("[data-edit-q]").forEach((btn) => {
    btn.onclick = () => {
      const q = state.questions.find((x) => x.id === Number(btn.dataset.editQ));
      if (q) openQuestionModal(q);
    };
  });

  document.querySelectorAll("[data-del-q]").forEach((btn) => {
    btn.onclick = async () => {
      const qid = Number(btn.dataset.delQ);
      await api(`/api/questions/${qid}?exam_id=${state.activeExamId}`, { method: "DELETE" });
      toast("Question deleted.");
      await loadAndRenderCurrentTab();
    };
  });

  // SortableJS Drag-and-Drop Reorder
  const listEl = document.getElementById("questions-sortable");
  if (listEl && window.Sortable) {
    new Sortable(listEl, {
      handle: ".drag-handle",
      animation: 180,
      ghostClass: "sortable-ghost",
      chosenClass: "sortable-chosen",
      onEnd: async () => {
        const ids = Array.from(listEl.querySelectorAll("[data-qid]")).map((el) => Number(el.dataset.qid));
        try {
          const res = await api(`/api/exams/${state.activeExamId}/questions/reorder`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ set_label: state.activeSet, ordered_question_ids: ids }),
          });
          state.questions = res.questions || [];
          render();
          toast("Question order saved.", "success");
        } catch (e) {
          toast(e.message, "error");
        }
      },
    });
  }
}

function openQuestionModal(q) {
  const isNew = !q;
  const types = ["SELECT", "JOIN", "AGGREGATE", "SUBQUERY", "DML/INSERT", "DML/UPDATE", "DML/DELETE", "DDL/CREATE", "DDL/ALTER", "DDL/DROP", "VIEW"];
  openModal(
    isNew ? `Add Question (Set ${state.activeSet})` : `Edit Set ${state.activeSet} • ${fmtQ(q.question_number)}`,
    `<div class="space-y-2.5">
      <div class="grid grid-cols-3 gap-2">
        <div><label class="text-[11px] font-semibold text-slate-500">Q#</label>
        <input id="qm-num" value="${esc(q ? q.question_number : String(state.questions.length + 1))}" class="w-full border border-slate-300 rounded-xl px-2.5 py-2 text-sm" /></div>
        <div><label class="text-[11px] font-semibold text-slate-500">Points</label>
        <input id="qm-pts" type="number" step="0.5" value="${q ? q.points : 3}" class="w-full border border-slate-300 rounded-xl px-2.5 py-2 text-sm" /></div>
        ${isNew
          ? `<div><label class="text-[11px] font-semibold text-slate-500">Pos (1-${state.questions.length + 1})</label>
             <input id="qm-pos" type="number" min="1" max="${state.questions.length + 1}" value="${state.questions.length + 1}" class="w-full border border-slate-300 rounded-xl px-2.5 py-2 text-sm" /></div>`
          : `<div><label class="text-[11px] font-semibold text-slate-500">Type</label>
             <select id="qm-type" class="w-full border border-slate-300 rounded-xl px-2 py-2 text-xs bg-white">${types.map((t) => `<option ${q.question_type === t ? "selected" : ""}>${t}</option>`).join("")}</select></div>`}
      </div>
      ${isNew ? `<div><label class="text-[11px] font-semibold text-slate-500">SQL Type</label>
        <select id="qm-type" class="w-full border border-slate-300 rounded-xl px-2.5 py-2 text-sm bg-white">${types.map((t) => `<option>${t}</option>`).join("")}</select></div>` : ""}
      <div><label class="text-[11px] font-semibold text-slate-500">Question Prompt</label>
      <textarea id="qm-prompt" rows="3" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs">${esc(q ? q.prompt_text : "")}</textarea></div>
      <div><label class="text-[11px] font-semibold text-slate-500">Canonical MySQL Answer Key</label>
      <textarea id="qm-sql" rows="3" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs font-mono">${esc(q ? q.answer_sql : "")}</textarea></div>
      <div><label class="text-[11px] font-semibold text-slate-500">Alternative Valid SQL (one per line)</label>
      <textarea id="qm-alts" rows="2" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs font-mono">${esc(q ? (q.alt_answers || []).join("\n") : "")}</textarea></div>
      <div><label class="text-[11px] font-semibold text-slate-500">Explanation / Note</label>
      <input id="qm-exp" value="${esc(q ? q.explanation : "")}" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs" /></div>
    </div>`,
    `<button onclick="closeModal()" class="px-3.5 py-2 text-xs font-semibold text-slate-600">Cancel</button>
     <button id="save-qm" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Save Question</button>`
  );
  document.getElementById("save-qm").onclick = async () => {
    const prompt_text = document.getElementById("qm-prompt").value.trim();
    if (!prompt_text) return toast("Prompt cannot be empty.", "error");
    const payload = {
      exam_id: state.activeExamId,
      set_label: state.activeSet,
      question_number: document.getElementById("qm-num").value.trim(),
      prompt_text,
      points: Number(document.getElementById("qm-pts").value || 3),
      question_type: document.getElementById("qm-type").value,
      answer_sql: document.getElementById("qm-sql").value.trim(),
      alt_answers: document.getElementById("qm-alts").value.split("\n").map((x) => x.trim()).filter(Boolean),
      explanation: document.getElementById("qm-exp").value.trim(),
    };
    if (isNew) {
      const pos = Number(document.getElementById("qm-pos").value || state.questions.length + 1);
      payload.insert_at = Math.max(0, Math.min(state.questions.length, pos - 1));
      await api(`/api/exams/${state.activeExamId}/questions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast("Question added.", "success");
    } else {
      await api(`/api/questions/${q.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast("Question updated.", "success");
    }
    closeModal();
    await loadAndRenderCurrentTab();
  };
}

function bindScanEvents() {
  const sc = document.getElementById("scan-sel-class");
  if (sc) sc.onchange = async () => { state.activeClassId = Number(sc.value); state.activeExamId = null; await loadAndRenderCurrentTab(); };
  const se = document.getElementById("scan-sel-exam");
  if (se) se.onchange = async () => { state.activeExamId = Number(se.value); state.activeSubmissionId = null; await loadAndRenderCurrentTab(); };

  const nm = document.getElementById("scan-stu-name");
  if (nm) nm.oninput = () => (state.draftStudentName = nm.value);
  const sid = document.getElementById("scan-stu-id");
  if (sid) sid.oninput = () => (state.draftStudentId = sid.value);
  const sm = document.getElementById("scan-set-mode");
  if (sm) sm.onchange = () => (state.scannerSetMode = sm.value);

  async function addBookletFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    setBusy("Preparing page preview(s)...");
    try {
      for (const f of files) {
        const isPdf = (f.name || "").toLowerCase().endsWith(".pdf") || f.type === "application/pdf";
        const prepared = isPdf ? f : await compressImageIfNeeded(f, 1600, 0.86);
        const previewUrl = isPdf ? "" : URL.createObjectURL(prepared);
        state.queuedPages.push({
          file: prepared,
          previewUrl,
          rotation: 0,
          name: prepared.name || f.name || "page.jpg",
          isPdf,
        });
      }
      toast(`Added ${files.length} page(s). Queue: ${state.queuedPages.length} page(s).`, "success");
      render();
    } finally {
      setBusy(null);
    }
  }

  const cam = document.getElementById("input-booklet-camera");
  if (cam) cam.onchange = (e) => { const fs = Array.from(e.target.files || []); e.target.value = ""; addBookletFiles(fs); };
  const gal = document.getElementById("input-booklet-files");
  if (gal) gal.onchange = (e) => { const fs = Array.from(e.target.files || []); e.target.value = ""; addBookletFiles(fs); };

  const clr = document.getElementById("btn-clear-queue");
  if (clr) {
    clr.onclick = () => {
      state.queuedPages.forEach((p) => p.previewUrl && URL.revokeObjectURL(p.previewUrl));
      state.queuedPages = [];
      state.draftStudentName = "";
      state.draftStudentId = "";
      render();
    };
  }

  document.querySelectorAll("[data-pg-up]").forEach((b) => {
    b.onclick = () => {
      const i = Number(b.dataset.pgUp);
      if (i > 0) [state.queuedPages[i - 1], state.queuedPages[i]] = [state.queuedPages[i], state.queuedPages[i - 1]];
      render();
    };
  });
  document.querySelectorAll("[data-pg-dn]").forEach((b) => {
    b.onclick = () => {
      const i = Number(b.dataset.pgDn);
      if (i < state.queuedPages.length - 1) [state.queuedPages[i + 1], state.queuedPages[i]] = [state.queuedPages[i], state.queuedPages[i + 1]];
      render();
    };
  });
  document.querySelectorAll("[data-pg-rot]").forEach((b) => {
    b.onclick = () => {
      const i = Number(b.dataset.pgRot);
      state.queuedPages[i].rotation = (state.queuedPages[i].rotation + 90) % 360;
      render();
    };
  });
  document.querySelectorAll("[data-pg-del]").forEach((b) => {
    b.onclick = () => {
      const i = Number(b.dataset.pgDel);
      if (state.queuedPages[i]?.previewUrl) URL.revokeObjectURL(state.queuedPages[i].previewUrl);
      state.queuedPages.splice(i, 1);
      render();
    };
  });
  document.querySelectorAll("[data-zoom-queue]").forEach((img) => {
    img.onclick = () => {
      const pg = state.queuedPages[Number(img.dataset.zoomQueue)];
      openModal(`Queued Page`, `<img src="${pg.previewUrl}" style="transform:rotate(${pg.rotation}deg)" class="w-full rounded-xl" />`, "");
    };
  });

  const btnScan = document.getElementById("btn-scan-grade");
  if (btnScan) {
    btnScan.onclick = async () => {
      if (!state.queuedPages.length) return;
      setBusy(`Scanning ${state.queuedPages.length} page(s) & grading MySQL...`);
      try {
        const fd = new FormData();
        fd.append("student_name", state.draftStudentName.trim());
        fd.append("student_id", state.draftStudentId.trim());
        fd.append("selected_set", state.activeExam.set_count > 1 ? state.scannerSetMode : "A");
        fd.append("rotations_json", JSON.stringify(state.queuedPages.map((p) => p.rotation)));
        for (const pg of state.queuedPages) {
          fd.append("files", pg.file, pg.name);
        }
        const res = await api(`/api/exams/${state.activeExamId}/scan`, { method: "POST", body: fd });
        state.queuedPages.forEach((p) => p.previewUrl && URL.revokeObjectURL(p.previewUrl));
        state.queuedPages = [];
        state.draftStudentName = "";
        state.draftStudentId = "";
        state.activeSubmissionId = res.submission.id;
        state.activeSubmission = res.submission;
        toast(res.message, "success");
        await refreshSubmissions();
        render();
      } catch (e) {
        toast(e.message, "error");
      } finally {
        setBusy(null);
      }
    };
  }

  const btnMan = document.getElementById("btn-manual-sql");
  if (btnMan) {
    btnMan.onclick = () => {
      const qs = state.questions;
      openModal(
        "Manual SQL Booklet Entry",
        `<div class="space-y-2.5">
          <input id="man-name" value="${esc(state.draftStudentName)}" placeholder="Student Name *" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
          <input id="man-id" value="${esc(state.draftStudentId)}" placeholder="Student ID" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
          ${qs.map((q) => `
            <div>
              <label class="text-[11px] font-bold text-slate-600">${esc(fmtQ(q.question_number))} (${fmtNum(q.points)} pts)</label>
              <textarea data-man-q="${esc(q.question_number)}" rows="2" class="w-full border border-slate-300 rounded-xl px-2.5 py-1.5 text-xs font-mono" placeholder="Student MySQL statement..."></textarea>
            </div>
          `).join("")}
        </div>`,
        `<button onclick="closeModal()" class="px-3.5 py-2 text-xs font-semibold text-slate-600">Cancel</button>
         <button id="submit-manual" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Grade Booklet</button>`
      );
      document.getElementById("submit-manual").onclick = async () => {
        const sql_by_qnum = {};
        document.querySelectorAll("[data-man-q]").forEach((ta) => (sql_by_qnum[ta.dataset.manQ] = ta.value.trim()));
        closeModal();
        setBusy("Grading MySQL statements...");
        try {
          const res = await api(`/api/exams/${state.activeExamId}/manual-grade`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              student_name: document.getElementById("man-name").value.trim() || "Unnamed Student",
              student_id: document.getElementById("man-id").value.trim(),
              selected_set: state.activeExam.set_count > 1 ? state.scannerSetMode : "A",
              sql_by_qnum,
            }),
          });
          state.activeSubmissionId = res.submission.id;
          state.activeSubmission = res.submission;
          toast(res.message, "success");
          await refreshSubmissions();
          render();
        } catch (e) {
          toast(e.message, "error");
        } finally {
          setBusy(null);
        }
      };
    };
  }

  document.querySelectorAll("[data-pick-sub]").forEach((btn) => {
    btn.onclick = async () => {
      state.activeSubmissionId = Number(btn.dataset.pickSub);
      await refreshSubmissions();
      render();
      window.scrollTo({ top: 480, behavior: "smooth" });
    };
  });

  const btnPages = document.getElementById("btn-view-pages");
  if (btnPages && state.activeSubmission) {
    btnPages.onclick = () => {
      const sub = state.activeSubmission;
      const body = (sub.pages || []).map((p) => `
        <div class="space-y-1.5">
          <div class="text-xs font-bold text-[#1E3A8A]">Booklet Page ${p.page_number} of ${sub.pages.length}</div>
          ${p.thumb_data ? `<img src="${p.thumb_data}" class="w-full rounded-xl border border-slate-200" />` : `<div class="text-xs text-slate-500 p-3 bg-slate-50 rounded-xl">PDF / No preview available</div>`}
        </div>
      `).join("") || `<div class="text-xs text-slate-500">No attached pages.</div>`;
      openModal(`${esc(sub.student_name)} — Booklet Pages`, body, `<button onclick="closeModal()" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Close</button>`);
    };
  }

  const btnEditStu = document.getElementById("btn-edit-student");
  if (btnEditStu && state.activeSubmission) {
    btnEditStu.onclick = () => openEditStudentModal(state.activeSubmission, async (updated) => {
      state.activeSubmission = updated;
      await refreshSubmissions();
      render();
    });
  }

  const btnRegrade = document.getElementById("btn-regrade-sub");
  if (btnRegrade && state.activeSubmission) {
    btnRegrade.onclick = async () => {
      setBusy("Re-grading extracted SQL answers...");
      try {
        const res = await api(`/api/submissions/${state.activeSubmission.id}/regrade`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        state.activeSubmission = res.submission;
        toast(res.message, "success");
        await refreshSubmissions();
        render();
      } catch (e) {
        toast(e.message, "error");
      } finally {
        setBusy(null);
      }
    };
  }

  const btnRescan = document.getElementById("btn-rescan-sub");
  if (btnRescan && state.activeSubmission) {
    btnRescan.onclick = async () => {
      setBusy("Re-scanning saved booklet pages with Gemini Vision...");
      try {
        const res = await api(`/api/submissions/${state.activeSubmission.id}/rescan`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ selected_set: state.activeExam.set_count > 1 ? state.scannerSetMode : "A" }),
        });
        state.activeSubmissionId = res.submission.id;
        state.activeSubmission = res.submission;
        toast(res.message, "success");
        await refreshSubmissions();
        render();
      } catch (e) {
        toast(e.message, "error");
      } finally {
        setBusy(null);
      }
    };
  }

  const selSwitch = document.getElementById("sel-switch-set");
  if (selSwitch && state.activeSubmission) {
    selSwitch.onchange = async () => {
      setBusy(`Re-grading against Set ${selSwitch.value}...`);
      try {
        const res = await api(`/api/submissions/${state.activeSubmission.id}/switch-set`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ new_set: selSwitch.value }),
        });
        state.activeSubmission = res.submission;
        toast(res.message, "success");
        await refreshSubmissions();
        render();
      } catch (e) {
        toast(e.message, "error");
      } finally {
        setBusy(null);
      }
    };
  }

  const btnDelSub = document.getElementById("btn-del-sub");
  if (btnDelSub && state.activeSubmission) {
    btnDelSub.onclick = async () => {
      if (!confirm(`Delete ${state.activeSubmission.student_name}'s graded booklet?`)) return;
      await api(`/api/submissions/${state.activeSubmission.id}`, { method: "DELETE" });
      state.activeSubmission = null;
      state.activeSubmissionId = null;
      toast("Submission deleted.");
      await refreshSubmissions();
      render();
    };
  }

  async function scanSingleItemPhoto(subId, ans, file, onUpdated) {
    if (!file) return;
    setBusy(`Extracting & grading ${fmtQ(ans.question_number)}...`);
    try {
      const isPdf = (file.name || "").toLowerCase().endsWith(".pdf") || file.type === "application/pdf";
      const prepared = isPdf ? file : await compressImageIfNeeded(file, 1600, 0.88);
      const fd = new FormData();
      fd.append("file", prepared, prepared.name || file.name || "item.jpg");
      const res = await api(`/api/submissions/${subId}/answers/${ans.id}/scan-item`, {
        method: "POST",
        body: fd,
      });
      state.activeSubmission = res.submission;
      toast(res.message, res.extracted_sql ? "success" : "error");
      await refreshSubmissions();
      if (onUpdated) {
        const refreshedAns = (res.submission.answers || []).find((a) => a.id === ans.id);
        onUpdated(res.submission, refreshedAns);
      } else {
        render();
      }
    } catch (e) {
      toast(e.message, "error");
    } finally {
      setBusy(null);
    }
  }

  document.querySelectorAll("[data-scan-item-cam]").forEach((inp) => {
    inp.onchange = (e) => {
      const f = e.target.files && e.target.files[0];
      e.target.value = "";
      if (!f || !state.activeSubmission) return;
      const ans = state.activeSubmission.answers.find((a) => a.id === Number(inp.dataset.scanItemCam));
      if (!ans) return;
      scanSingleItemPhoto(state.activeSubmission.id, ans, f);
    };
  });

  document.querySelectorAll("[data-edit-ans]").forEach((btn) => {
    btn.onclick = () => {
      const sub = state.activeSubmission;
      const ans = sub.answers.find((a) => a.id === Number(btn.dataset.editAns));
      if (!ans) return;
      openModal(
        `Edit / Scan ${fmtQ(ans.question_number)}`,
        `<div class="space-y-2.5">
          <div class="bg-blue-50/70 border border-blue-200 rounded-xl p-2.5 space-y-1.5">
            <div class="text-[11px] font-bold text-[#1E3A8A]">Extract Answer from Photo (if skipped or misread)</div>
            <div class="grid grid-cols-2 gap-2">
              <label class="cursor-pointer flex items-center justify-center gap-1.5 bg-[#1E3A8A] text-white font-bold text-xs py-2 rounded-xl hover:bg-blue-900">
                <span>📷 Camera Extract</span>
                <input id="ov-cam-file" type="file" accept="image/*" capture="environment" class="hidden" />
              </label>
              <label class="cursor-pointer flex items-center justify-center gap-1.5 bg-white text-[#1E3A8A] border border-blue-300 font-bold text-xs py-2 rounded-xl hover:bg-blue-50">
                <span>🖼 Gallery Photo</span>
                <input id="ov-gal-file" type="file" accept="image/*,.pdf" class="hidden" />
              </label>
            </div>
          </div>
          <div><label class="text-xs font-semibold text-slate-600">Student Transcribed MySQL</label>
          <textarea id="ov-sql" rows="4" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs font-mono">${esc(ans.extracted_sql)}</textarea></div>
          <div><label class="text-xs font-semibold text-slate-600">Score (max ${fmtNum(ans.max_points)} pts)</label>
          <input id="ov-score" type="number" step="0.5" min="0" max="${ans.max_points}" value="${ans.score}" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" /></div>
          <div><label class="text-xs font-semibold text-slate-600">Feedback</label>
          <textarea id="ov-fb" rows="2" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-xs">${esc(ans.feedback)}</textarea></div>
        </div>`,
        `<button onclick="closeModal()" class="px-3 py-2 text-xs font-semibold text-slate-600">Close</button>
         <button id="ov-regrade" class="px-3 py-2 text-xs font-bold border border-blue-600 text-blue-700 rounded-xl">Re-Grade SQL</button>
         <button id="ov-save" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Save Score</button>`
      );

      const handleModalPhoto = (e) => {
        const f = e.target.files && e.target.files[0];
        e.target.value = "";
        if (!f) return;
        scanSingleItemPhoto(sub.id, ans, f, (_updatedSub, updatedAns) => {
          if (updatedAns) {
            const sqlEl = document.getElementById("ov-sql");
            const scEl = document.getElementById("ov-score");
            const fbEl = document.getElementById("ov-fb");
            if (sqlEl) sqlEl.value = updatedAns.extracted_sql || "";
            if (scEl) scEl.value = updatedAns.score ?? 0;
            if (fbEl) fbEl.value = updatedAns.feedback || "";
          }
          render();
        });
      };
      const ovCam = document.getElementById("ov-cam-file");
      const ovGal = document.getElementById("ov-gal-file");
      if (ovCam) ovCam.onchange = handleModalPhoto;
      if (ovGal) ovGal.onchange = handleModalPhoto;
      document.getElementById("ov-save").onclick = async () => {
        const res = await api(`/api/submissions/${sub.id}/answers/${ans.id}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            score: Number(document.getElementById("ov-score").value || 0),
            max_points: ans.max_points,
            extracted_sql: document.getElementById("ov-sql").value.trim(),
            feedback: document.getElementById("ov-fb").value.trim(),
          }),
        });
        state.activeSubmission = res.submission;
        closeModal();
        toast("Score saved.", "success");
        await refreshSubmissions();
        render();
      };
      document.getElementById("ov-regrade").onclick = async () => {
        const edited = document.getElementById("ov-sql").value.trim();
        closeModal();
        setBusy("Re-grading updated SQL...");
        try {
          const res = await api(`/api/submissions/${sub.id}/regrade`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ edited_sql_by_qid: { [ans.question_id]: edited } }),
          });
          state.activeSubmission = res.submission;
          toast(res.message, "success");
          await refreshSubmissions();
          render();
        } catch (e) {
          toast(e.message, "error");
        } finally {
          setBusy(null);
        }
      };
    };
  });
}

function openEditStudentModal(sub, onSaved) {
  openModal(
    "Edit Student Info",
    `<div class="space-y-3">
      <div>
        <label class="block text-xs font-semibold text-slate-600 mb-1">Student Name *</label>
        <input id="edit-stu-name" type="text" value="${esc(sub.student_name === "Unnamed Student" ? "" : (sub.student_name || ""))}" placeholder="e.g., Juan Dela Cruz" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
      </div>
      <div>
        <label class="block text-xs font-semibold text-slate-600 mb-1">Student ID (optional)</label>
        <input id="edit-stu-id" type="text" value="${esc(sub.student_id || "")}" placeholder="e.g., 2024-10123" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
      </div>
    </div>`,
    `<button onclick="closeModal()" class="px-3.5 py-2 text-xs font-semibold text-slate-600">Cancel</button>
     <button id="btn-save-stu-info" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Save Student</button>`
  );
  const nameInp = document.getElementById("edit-stu-name");
  const idInp = document.getElementById("edit-stu-id");
  const saveFn = async () => {
    const newName = nameInp.value.trim();
    if (!newName) return toast("Please enter a student name.", "error");
    try {
      const res = await api(`/api/submissions/${sub.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ student_name: newName, student_id: idInp.value.trim() }),
      });
      closeModal();
      toast(`Updated student to ${res.submission.student_name}.`, "success");
      if (onSaved) await onSaved(res.submission);
    } catch (e) {
      toast(e.message, "error");
    }
  };
  document.getElementById("btn-save-stu-info").onclick = saveFn;
  nameInp.onkeydown = (e) => { if (e.key === "Enter") saveFn(); };
  idInp.onkeydown = (e) => { if (e.key === "Enter") saveFn(); };
  setTimeout(() => nameInp.focus(), 50);
}

function bindSummaryEvents() {
  const sc = document.getElementById("sum-sel-class");
  if (sc) sc.onchange = async () => { state.activeClassId = Number(sc.value); state.activeExamId = null; await loadAndRenderCurrentTab(); };
  const se = document.getElementById("sum-sel-exam");
  if (se) se.onchange = async () => { state.activeExamId = Number(se.value); state.summarySetFilter = "ALL"; await loadAndRenderCurrentTab(); };
  const ss = document.getElementById("sum-sel-set");
  if (ss) ss.onchange = async () => { state.summarySetFilter = ss.value; await loadAndRenderCurrentTab(); };

  document.querySelectorAll("[data-edit-sub-student]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      const sid = Number(btn.dataset.editSubStudent);
      const sub = (state.summary && state.summary.submissions || []).find((x) => x.id === sid);
      if (!sub) return;
      openEditStudentModal(sub, async (updated) => {
        if (state.activeSubmissionId === sid) state.activeSubmission = updated;
        await refreshSummary();
        render();
      });
    };
  });

  document.querySelectorAll("[data-inspect-sub]").forEach((card) => {
    card.onclick = async () => {
      state.activeSubmissionId = Number(card.dataset.inspectSub);
      await switchTab("scan");
    };
  });
}

// ------------------------------------------------------------------
// Settings Modal
// ------------------------------------------------------------------
async function openSettingsModal() {
  await refreshSettings();
  const s = state.settings;
  openModal(
    "Settings & Grading Engine",
    `<div class="space-y-3">
      <div class="text-xs px-3 py-2 rounded-xl ${s.storage.persistent ? "bg-emerald-50 text-emerald-800" : "bg-amber-50 text-amber-900"}">
        <strong>Storage:</strong> ${esc(s.storage.label)}
      </div>

      <div>
        <label class="block text-xs font-bold text-violet-700 mb-1">Gemini API Key (Handwriting OCR &amp; Vision)</label>
        <input id="set-apikey" type="password" placeholder="${s.has_gemini_key ? `Saved (${esc(s.gemini_key_masked)}) — leave blank to keep` : "Paste AIza... key (free at aistudio.google.com/apikey)"}" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
      </div>

      <div>
        <label class="block text-xs font-semibold text-slate-600 mb-1">Gemini Model (Fastest: gemini-3.1-flash-lite)</label>
        <select id="set-model" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">
          ${s.available_models.map((m) => `<option value="${m}" ${m === s.gemini_model ? "selected" : ""}>${m}</option>`).join("")}
        </select>
      </div>

      <div class="flex items-center gap-2">
        <button id="btn-test-gemini" class="px-3 py-2 text-xs font-bold border border-violet-300 text-violet-800 rounded-xl hover:bg-violet-50 shrink-0">Test Gemini Key</button>
        <span id="gemini-test-out" class="text-[11px] text-slate-600"></span>
      </div>

      <hr class="border-slate-200" />

      <div>
        <label class="block text-xs font-semibold text-slate-600 mb-1">Grading Engine Mode</label>
        <select id="set-mode" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm bg-white">
          <option value="hybrid" ${s.grading_mode === "hybrid" ? "selected" : ""}>Hybrid (Gemini + SQL Parser + Sandbox)</option>
          <option value="offline" ${s.grading_mode === "offline" ? "selected" : ""}>Offline Only (SQL Parser + Sandbox)</option>
          <option value="ai_only" ${s.grading_mode === "ai_only" ? "selected" : ""}>AI Semantic Grading Only</option>
        </select>
      </div>

      <div class="grid grid-cols-2 gap-2 items-center">
        <div>
          <label class="block text-xs font-semibold text-slate-600 mb-1">Passing %</label>
          <input id="set-pass" type="number" min="1" max="100" value="${s.passing_percentage}" class="w-full border border-slate-300 rounded-xl px-3 py-2 text-sm" />
        </div>
        <label class="flex items-center gap-2 text-xs font-semibold text-slate-700 pt-4">
          <input id="set-sqlite" type="checkbox" ${s.use_sqlite_sandbox ? "checked" : ""} class="w-4 h-4 accent-[#1E3A8A]" />
          SQLite Sandbox Check
        </label>
      </div>

      <label class="flex items-start gap-2.5 text-xs bg-slate-50 border border-slate-200 rounded-xl px-3 py-2.5 cursor-pointer">
        <input id="set-ignore-tables" type="checkbox" ${s.ignore_table_names !== false ? "checked" : ""} class="w-4 h-4 mt-0.5 accent-[#1E3A8A] shrink-0" />
        <span>
          <strong class="text-slate-800 block">Ignore Table Name Differences</strong>
          <span class="text-[11px] text-slate-500">Award full credit regardless of table name (e.g. <code>tblemployees</code> vs <code>employees</code>) when SQL logic and syntax match the answer key.</span>
        </span>
      </label>
    </div>`,
    `<button onclick="closeModal()" class="px-3.5 py-2 text-xs font-semibold text-slate-600">Cancel</button>
     <button id="btn-save-settings" class="px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Save Settings</button>`
  );

  document.getElementById("btn-test-gemini").onclick = async () => {
    const out = document.getElementById("gemini-test-out");
    out.textContent = "Testing...";
    out.className = "text-[11px] text-slate-500";
    try {
      const res = await api("/api/settings/test-gemini", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          gemini_api_key: document.getElementById("set-apikey").value.trim(),
          gemini_model: document.getElementById("set-model").value,
        }),
      });
      out.textContent = res.message;
      out.className = `text-[11px] font-semibold ${res.ok ? "text-emerald-700" : "text-red-700"}`;
    } catch (e) {
      out.textContent = e.message;
      out.className = "text-[11px] font-semibold text-red-700";
    }
  };

  document.getElementById("btn-save-settings").onclick = async () => {
    const keyVal = document.getElementById("set-apikey").value.trim();
    const payload = {
      gemini_model: document.getElementById("set-model").value,
      grading_mode: document.getElementById("set-mode").value,
      use_sqlite_sandbox: document.getElementById("set-sqlite").checked,
      ignore_table_names: document.getElementById("set-ignore-tables").checked,
      passing_percentage: Number(document.getElementById("set-pass").value || 60),
    };
    if (keyVal) payload.gemini_api_key = keyVal;
    await api("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    await refreshSettings();
    closeModal();
    toast("Settings saved.", "success");
  };
}

// ------------------------------------------------------------------
// Boot
// ------------------------------------------------------------------
document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.onclick = () => switchTab(btn.dataset.tab);
});
document.getElementById("btn-settings").onclick = openSettingsModal;

(async function init() {
  updateNavHighlight();
  try {
    await refreshSettings();
    await loadAndRenderCurrentTab();
  } catch (err) {
    const main = document.getElementById("app-root");
    if (main) {
      main.innerHTML = `
        <div class="bg-red-50 border border-red-200 rounded-2xl p-5 text-center space-y-2">
          <div class="text-sm font-bold text-red-800">Could not reach SQLCheck API</div>
          <div class="text-xs text-red-700">${esc(err.message || "Network or server error")}</div>
          <button onclick="location.reload()" class="mt-2 px-4 py-2 text-xs font-bold bg-[#1E3A8A] text-white rounded-xl">Retry</button>
        </div>`;
    }
    toast(err.message || "Failed to connect to API", "error");
  }
})();
