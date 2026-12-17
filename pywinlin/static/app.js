/* pyWinLin front end: a server file browser plus an upload/download queue.
 * Uploads go in CHUNK-sized PUTs and resume where the server's part file ends,
 * so a dropped connection or a closed tab loses at most one chunk. */
"use strict";

const $ = (id) => document.getElementById(id);
const S = {
  path: null, parent: null, entries: [], sel: new Set(), anchor: null,
  sort: { key: "name", desc: false }, history: [], chunk: 16 << 20, roots: [],
};

// ------------------------------------------------------------------ helpers
function esc(s) { return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
function fmtSize(n) {
  if (n == null) return "";
  if (n < 1024) return n + " B";
  const u = ["KB", "MB", "GB", "TB", "PB"]; let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
  return n.toFixed(n < 10 ? 2 : n < 100 ? 1 : 0) + " " + u[i];
}
function fmtTime(t) {
  if (!t) return "";
  const d = new Date(t * 1000), p = (x) => String(x).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function fmtDur(s) {
  if (!isFinite(s) || s < 0) return "";
  s = Math.round(s);
  if (s < 60) return s + " s";
  if (s < 3600) return Math.floor(s / 60) + " min " + (s % 60) + " s";
  return Math.floor(s / 3600) + " h " + Math.floor((s % 3600) / 60) + " min";
}
function joinPath(a, b) { return a.replace(/\/+$/, "") + "/" + b; }
function baseName(p) { return p.replace(/\/+$/, "").split("/").pop(); }

async function api(method, url, data) {
  const opt = { method, headers: {} };
  if (data !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(data); }
  const r = await fetch(url, opt);
  let j = null;
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
  if (!r.ok) { const e = new Error((j && j.error) || r.statusText || "HTTP " + r.status); e.status = r.status; e.data = j; throw e; }
  return j;
}
const qs = (o) => Object.entries(o).map(([k, v]) => encodeURIComponent(k) + "=" + encodeURIComponent(v)).join("&");

let toastTimer = null;
function toast(msg, bad) {
  const t = $("toast"); t.textContent = msg; t.className = "toast" + (bad ? " bad" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), bad ? 6000 : 3000);
}

function modal({ title, text = "", input = null, ok = "OK", danger = false }) {
  return new Promise((resolve) => {
    $("m-title").textContent = title; $("m-text").textContent = text;
    const inp = $("m-input"), okb = $("m-ok");
    inp.classList.toggle("hidden", input === null);
    if (input !== null) inp.value = input;
    okb.textContent = ok; okb.className = "btn " + (danger ? "danger" : "primary");
    $("modal").classList.remove("hidden");
    setTimeout(() => {
      if (input !== null) { inp.focus(); const dot = inp.value.lastIndexOf("."); inp.setSelectionRange(0, dot > 0 ? dot : inp.value.length); }
      else okb.focus();
    }, 0);
    const done = (v) => { $("modal").classList.add("hidden"); okb.onclick = $("m-cancel").onclick = inp.onkeydown = null; document.removeEventListener("keydown", key, true); resolve(v); };
    const key = (e) => {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); done(null); }
      else if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); done(input === null ? true : inp.value); }
    };
    document.addEventListener("keydown", key, true);
    okb.onclick = () => done(input === null ? true : inp.value);
    $("m-cancel").onclick = () => done(null);
  });
}

// ------------------------------------------------------------------ places, bookmarks, presence
const LS = { get: (k, d) => { try { return JSON.parse(localStorage.getItem("pywinlin." + k)) ?? d; } catch (e) { return d; } },
             set: (k, v) => localStorage.setItem("pywinlin." + k, JSON.stringify(v)) };

async function loadInfo() {
  try {
    const j = await api("GET", "/api/info");
    S.chunk = j.chunk; S.roots = j.roots;
    $("host").textContent = "· " + j.host;
    const ppl = j.people || [];
    $("people").textContent = "👥 On now (" + ppl.length + "): " + ppl.map((p) => p.user + (p.tabs > 1 ? ` ×${p.tabs}` : "")).join(", ");
    renderPlaces();
  } catch (e) { /* keep the old */ }
}

function placeItem(path, label, extra, removable) {
  const li = document.createElement("li");
  li.title = path;
  li.innerHTML = `<span class="p">&lrm;${esc(label)}&lrm;</span>` + (extra ? `<span class="free">${esc(extra)}</span>` : "") +
    (removable ? `<span class="x" title="Remove">✕</span>` : "");
  if (path === S.path) li.classList.add("cur");
  li.onclick = (e) => {
    if (e.target.classList.contains("x")) { removable(); return; }
    go(path);
  };
  return li;
}
function renderPlaces() {
  const r = $("roots"); r.innerHTML = "";
  for (const x of S.roots) r.appendChild(placeItem(x.path, x.path, x.free != null ? fmtSize(x.free) + " free" : ""));
  const b = $("bookmarks"); b.innerHTML = "";
  for (const p of LS.get("bookmarks", [])) b.appendChild(placeItem(p, p, "", () => { LS.set("bookmarks", LS.get("bookmarks", []).filter((q) => q !== p)); renderPlaces(); }));
  const rc = $("recent"); rc.innerHTML = "";
  for (const p of LS.get("recent", []).slice(0, 8)) rc.appendChild(placeItem(p, p, ""));
}
$("bm-add").onclick = () => {
  const bm = LS.get("bookmarks", []);
  if (S.path && !bm.includes(S.path)) { bm.push(S.path); LS.set("bookmarks", bm); renderPlaces(); toast("Bookmarked " + S.path); }
};

// ------------------------------------------------------------------ browsing
async function go(path, { push = true, keepSel = false } = {}) {
  let j;
  try { j = await api("GET", "/api/list?" + qs({ path })); }
  catch (e) { toast(e.message, true); return false; }
  if (push && S.path && S.path !== j.path) S.history.push(S.path);
  const same = S.path === j.path;
  S.path = j.path; S.parent = j.parent; S.entries = j.entries; S.free = j.free; S.writable = j.writable;
  if (!(keepSel && same)) { S.sel.clear(); S.anchor = null; }
  else { const names = new Set(j.entries.map((e) => e.name)); for (const n of [...S.sel]) if (!names.has(n)) S.sel.delete(n); }
  if (!same) { $("filter").value = ""; LS.set("recent", [j.path, ...LS.get("recent", []).filter((p) => p !== j.path)].slice(0, 12)); LS.set("last", j.path); }
  renderCrumbs(); renderPlaces(); renderRows();
  return true;
}
function refresh() { return S.path ? go(S.path, { push: false, keepSel: true }) : null; }

function renderCrumbs() {
  const c = $("crumbs"); c.innerHTML = "";
  const parts = S.path.split("/").filter(Boolean);
  let acc = "";
  const add = (label, path) => {
    const s = document.createElement("span"); s.className = "c"; s.textContent = label;
    s.onclick = (e) => { e.stopPropagation(); go(path); };
    c.appendChild(s);
  };
  add("/", "/");
  parts.forEach((p, i) => {
    acc += "/" + p;
    if (i) { const sp = document.createElement("span"); sp.className = "s"; sp.textContent = "/"; c.appendChild(sp); }
    add(p, acc);
  });
  $("up").disabled = !S.parent; $("back").disabled = !S.history.length;
}
$("crumbs").onclick = () => {
  const inp = $("pathinput"); $("crumbs").classList.add("hidden"); inp.classList.remove("hidden");
  inp.value = S.path; inp.focus(); inp.select();
};
$("pathinput").onkeydown = async (e) => {
  if (e.key === "Enter") { e.preventDefault(); if (await go($("pathinput").value.trim())) $("pathinput").blur(); }
  if (e.key === "Escape") $("pathinput").blur();
};
$("pathinput").onblur = () => { $("pathinput").classList.add("hidden"); $("crumbs").classList.remove("hidden"); };

function visible() {
  const f = $("filter").value.trim().toLowerCase(), hid = $("hidden").checked;
  const k = S.sort.key, d = S.sort.desc ? -1 : 1;
  return S.entries
    .filter((e) => (hid || !e.name.startsWith(".")) && (!f || e.name.toLowerCase().includes(f)))
    .sort((a, b) => {
      const da = a.type === "dir" ? 0 : 1, db = b.type === "dir" ? 0 : 1;
      if (da !== db) return da - db;
      let r = 0;
      if (k === "name") r = a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" });
      else r = (a[k] ?? -1) - (b[k] ?? -1);
      return r * d || a.name.localeCompare(b.name);
    });
}

function renderRows() {
  const rows = visible(), tb = $("rows");
  S.shown = rows;
  const out = [];
  for (const e of rows) {
    const ico = e.type === "dir" ? "📁" : e.type === "broken" ? "⚠️" : icon(e.name);
    const cls = [e.type === "dir" ? "dir" : "file", S.sel.has(e.name) ? "sel" : "", e.name.startsWith(".") ? "hiddenfile" : ""].join(" ");
    out.push(`<tr class="${cls}" data-name="${esc(e.name)}" draggable="true">` +
      `<td class="c-check"><input type="checkbox" tabindex="-1"${S.sel.has(e.name) ? " checked" : ""}></td>` +
      `<td class="c-name" title="${esc(e.name)}"><span class="ico">${ico}</span>${esc(e.name)}${e.link ? '<span class="lnk">↪ link</span>' : ""}</td>` +
      `<td class="c-size">${e.type === "dir" ? "" : fmtSize(e.size)}</td><td class="c-date">${fmtTime(e.mtime)}</td></tr>`);
  }
  tb.innerHTML = out.join("");
  $("empty").classList.toggle("hidden", rows.length > 0);
  document.querySelectorAll(".files th[data-sort]").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === S.sort.key); th.classList.toggle("desc", S.sort.desc);
  });
  updateButtons();
}
// Selection changes only repaint the rows (rebuilding them would break double-clicks).
function paintSel() {
  for (const tr of $("rows").children) {
    const on = S.sel.has(tr.dataset.name);
    tr.classList.toggle("sel", on);
    tr.firstChild.firstChild.checked = on;
  }
  updateButtons();
}
function icon(n) {
  const x = n.toLowerCase().split(".").pop();
  if (["png", "jpg", "jpeg", "gif", "tif", "tiff", "bmp", "svg", "webp"].includes(x)) return "🖼️";
  if (["zip", "gz", "tgz", "bz2", "xz", "7z", "tar", "rar"].includes(x)) return "🗜️";
  if (["py", "js", "sh", "c", "cpp", "h", "json", "yaml", "yml", "ipynb", "toml"].includes(x)) return "📜";
  if (["pdf"].includes(x)) return "📕";
  if (["h5", "hdf5", "nxs", "npy", "npz", "mat", "csv", "dat", "txt", "xlsx", "zarr"].includes(x)) return "📊";
  return "📄";
}
function selected() { return S.entries.filter((e) => S.sel.has(e.name)); }
function updateButtons() {
  const n = S.sel.size;
  $("download").disabled = $("move").disabled = $("delete").disabled = $("size").disabled = !n;
  $("download-to").disabled = !n;
  $("rename").disabled = n !== 1;
  const sel = selected(), bytes = sel.reduce((a, e) => a + (e.size || 0), 0);
  const shown = S.shown ? S.shown.length : 0;
  $("status").innerHTML = `<span>${shown} item${shown === 1 ? "" : "s"}</span>` +
    (n ? `<span>${n} selected${sel.some((e) => e.type === "dir") ? "" : " · " + fmtSize(bytes)}</span>` : "") +
    (S.free != null ? `<span>${fmtSize(S.free)} free here</span>` : "") + (S.writable === false ? "<span>read-only folder</span>" : "");
  $("all").checked = shown > 0 && n === shown;
}

// row interaction
$("rows").addEventListener("click", (ev) => {
  const tr = ev.target.closest("tr"); if (!tr) return;
  const name = tr.dataset.name, rows = S.shown.map((e) => e.name);
  if (ev.shiftKey && S.anchor != null) {
    const a = rows.indexOf(S.anchor), b = rows.indexOf(name);
    if (!(ev.ctrlKey || ev.metaKey)) S.sel.clear();
    for (let i = Math.min(a, b); i <= Math.max(a, b); i++) S.sel.add(rows[i]);
  } else if (ev.ctrlKey || ev.metaKey || ev.target.type === "checkbox") {
    S.sel.has(name) ? S.sel.delete(name) : S.sel.add(name); S.anchor = name;
  } else { S.sel.clear(); S.sel.add(name); S.anchor = name; }
  paintSel();
});
$("rows").addEventListener("dblclick", (ev) => {
  const tr = ev.target.closest("tr"); if (!tr) return;
  const e = S.entries.find((x) => x.name === tr.dataset.name); if (!e) return;
  if (e.type === "dir") go(joinPath(S.path, e.name));
  else downloadFile(joinPath(S.path, e.name));
});
$("listwrap").addEventListener("click", (ev) => { if (ev.target.id === "listwrap" || ev.target.id === "empty") { S.sel.clear(); paintSel(); } });
$("all").onclick = () => { if ($("all").checked) S.shown.forEach((e) => S.sel.add(e.name)); else S.sel.clear(); paintSel(); };
document.querySelectorAll(".files th[data-sort]").forEach((th) => th.onclick = () => {
  const k = th.dataset.sort; S.sort = { key: k, desc: S.sort.key === k ? !S.sort.desc : k !== "name" }; renderRows();
});
$("filter").oninput = renderRows;
$("hidden").onchange = () => { LS.set("hidden", $("hidden").checked); renderRows(); };
$("up").onclick = () => S.parent && go(S.parent);
$("back").onclick = () => { const p = S.history.pop(); if (p) go(p, { push: false }); };
$("refresh").onclick = refresh;

document.addEventListener("keydown", (e) => {
  if (!$("modal").classList.contains("hidden")) return;
  const t = e.target.tagName;
  if (t === "INPUT" || t === "SELECT" || t === "TEXTAREA") return;
  if (e.key === "Delete") { e.preventDefault(); doDelete(); }
  else if (e.key === "F2") { e.preventDefault(); doRename(); }
  else if (e.key === "F5") { e.preventDefault(); refresh(); }
  else if (e.key === "Backspace" || (e.altKey && e.key === "ArrowUp")) { e.preventDefault(); S.parent && go(S.parent); }
  else if (e.altKey && e.key === "ArrowLeft") { e.preventDefault(); $("back").click(); }
  else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") { e.preventDefault(); S.shown.forEach((x) => S.sel.add(x.name)); paintSel(); }
  else if (e.key === "Enter" && S.sel.size === 1) {
    const x = selected()[0]; if (x.type === "dir") go(joinPath(S.path, x.name)); else downloadFile(joinPath(S.path, x.name));
  }
});

// ------------------------------------------------------------------ file operations
async function doMkdir() {
  const name = await modal({ title: "New folder", text: "In " + S.path, input: "New folder", ok: "Create" });
  if (!name) return;
  try { await api("POST", "/api/mkdir", { parent: S.path, name }); await refresh(); S.sel = new Set([name]); renderRows(); }
  catch (e) { toast(e.message, true); }
}
async function doRename() {
  if (S.sel.size !== 1) return;
  const old = [...S.sel][0];
  const name = await modal({ title: "Rename", text: old, input: old, ok: "Rename" });
  if (!name || name === old) return;
  try { await api("POST", "/api/rename", { path: joinPath(S.path, old), name }); S.sel = new Set([name]); await refresh(); }
  catch (e) { toast(e.message, true); }
}
async function doMove() {
  if (!S.sel.size) return;
  const dest = await modal({ title: `Move ${S.sel.size} item${S.sel.size > 1 ? "s" : ""} to folder`, text: [...S.sel].slice(0, 12).join("\n") + (S.sel.size > 12 ? "\n…" : ""), input: S.path, ok: "Move" });
  if (!dest || dest === S.path) return;
  await moveTo([...S.sel].map((n) => joinPath(S.path, n)), dest);
}
async function moveTo(paths, dest) {
  try { const j = await api("POST", "/api/move", { paths, dest }); toast(`Moved ${j.moved.length} to ${dest}`); await refresh(); }
  catch (e) { toast(e.message, true); refresh(); }
}
async function doDelete() {
  if (!S.sel.size) return;
  const sel = selected(), dirs = sel.filter((e) => e.type === "dir").length;
  const ok = await modal({
    title: `Delete ${sel.length} item${sel.length > 1 ? "s" : ""}?`, danger: true, ok: "Delete",
    text: (dirs ? `${dirs} folder${dirs > 1 ? "s are" : " is"} deleted with everything inside.\n` : "") +
      "This cannot be undone.\n\n" + sel.slice(0, 15).map((e) => (e.type === "dir" ? "📁 " : "") + e.name).join("\n") + (sel.length > 15 ? "\n…" : ""),
  });
  if (!ok) return;
  try { const j = await api("POST", "/api/delete", { paths: sel.map((e) => joinPath(S.path, e.name)) }); toast(`Deleted ${j.deleted}`); S.sel.clear(); }
  catch (e) { toast(e.message, true); }
  refresh();
}
async function doSize() {
  const sel = selected(); if (!sel.length) return;
  toast("Counting…");
  let files = 0, bytes = 0, dirs = 0, complete = true;
  for (const e of sel) {
    if (e.type !== "dir") { files++; bytes += e.size || 0; continue; }
    try { const j = await api("GET", "/api/usage?" + qs({ path: joinPath(S.path, e.name) })); files += j.files; dirs += j.dirs + 1; bytes += j.bytes; complete = complete && j.complete; }
    catch (err) { toast(err.message, true); return; }
  }
  modal({ title: "Size of the selection", text: `${fmtSize(bytes)}  (${bytes.toLocaleString()} bytes)\n${files.toLocaleString()} files, ${dirs.toLocaleString()} folders` + (complete ? "" : "\n(stopped counting after 20 s: at least this much)"), ok: "Close" });
}
$("mkdir").onclick = doMkdir; $("rename").onclick = doRename; $("move").onclick = doMove;
$("delete").onclick = doDelete; $("size").onclick = doSize;

// ------------------------------------------------------------------ downloads
function downloadFile(path) {
  const a = document.createElement("a");
  a.href = "/api/download?" + qs({ path }); a.download = baseName(path);
  document.body.appendChild(a); a.click(); a.remove();
}
function downloadZip(paths, name) {
  const f = document.createElement("form");
  f.method = "POST"; f.action = "/api/zip"; f.target = "dl";
  for (const p of paths) { const i = document.createElement("input"); i.type = "hidden"; i.name = "path"; i.value = p; f.appendChild(i); }
  const n = document.createElement("input"); n.type = "hidden"; n.name = "name"; n.value = name; f.appendChild(n);
  document.body.appendChild(f); f.submit(); f.remove();
  toast("The zip is made while it downloads: watch the browser's download list.");
}
$("download").onclick = () => {
  const sel = selected(); if (!sel.length) return;
  if (sel.length === 1 && sel[0].type !== "dir") return downloadFile(joinPath(S.path, sel[0].name));
  const name = sel.length === 1 ? sel[0].name : baseName(S.path) || "files";
  downloadZip(sel.map((e) => joinPath(S.path, e.name)), name);
};

// Download into a local folder, tree kept (File System Access API: Chrome/Edge, secure origin only).
if (window.showDirectoryPicker) $("download-to").classList.remove("hidden");
$("download-to").onclick = async () => {
  const sel = selected(); if (!sel.length) return;
  let root;
  try { root = await window.showDirectoryPicker({ mode: "readwrite", id: "pywinlin" }); } catch (e) { return; }
  for (const e of sel) {
    let t;
    try { t = await api("GET", "/api/tree?" + qs({ path: joinPath(S.path, e.name) })); }
    catch (err) { toast(err.message, true); continue; }
    for (const d of t.dirs) await localDir(root, d.split("/"));
    for (const f of t.files) Q.add({ kind: "down", name: f.rel, size: f.size, mtime: f.mtime, remote: joinPath(t.base, f.rel), root, rel: f.rel });
  }
  Q.pump();
};
async function localDir(root, parts) {
  let d = root;
  for (const p of parts) if (p) d = await d.getDirectoryHandle(p, { create: true });
  return d;
}

// ------------------------------------------------------------------ transfer queue
const Q = {
  items: [], seq: 0, paused: false, active: 0, moved: 0, samples: [], dirty: true, touched: new Set(),
  add(it) {
    Object.assign(it, { id: ++this.seq, state: "queued", sent: 0, err: "", tries: 0 });
    this.items.push(it); this.dirty = true; return it;
  },
  pump() {
    const max = +$("parallel").value;
    while (!this.paused && this.active < max) {
      const it = this.items.find((x) => x.state === "queued");
      if (!it) break;
      it.state = "active"; this.active++; this.dirty = true;
      (it.kind === "up" ? runUpload(it) : runDownload(it))
        .catch((e) => { if (it.state === "active") { it.state = "error"; it.err = e.message; } })
        .finally(() => {
          this.active--; this.dirty = true;
          if (it.kind === "up" && it.folder) this.touched.add(it.folder);
          this.pump(); this.maybeRefresh();
        });
    }
  },
  maybeRefresh() {
    if (this.active || this.items.some((x) => x.state === "queued")) return;
    if (this.touched.size) { this.touched.clear(); refresh(); }
    const bad = this.items.filter((x) => x.state === "error").length;
    toast(bad ? `Transfers finished: ${bad} failed (see the list; "Retry failed")` : "All transfers finished", bad > 0);
  },
  // real = bytes that went over the wire (the speed); skipped or resumed bytes only move the bar.
  progress(it, sent, real = true) {
    const d = sent - it.sent; it.sent = sent;
    if (real && d > 0) { this.moved += d; this.samples.push([performance.now(), this.moved]); }
    this.dirty = true;
  },
};

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

function putChunk(it, url, blob) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest(); it.xhr = x;
    const base = it.sent;
    x.open("PUT", url);
    x.setRequestHeader("Content-Type", "application/octet-stream");
    x.upload.onprogress = (e) => Q.progress(it, base + e.loaded);
    x.onload = () => {
      let j = null; try { j = JSON.parse(x.responseText); } catch (e) { /* */ }
      if (x.status === 200) resolve(j);
      else if (x.status === 401) { location.href = "/login"; reject(new Error("signed out")); }
      else { const e = new Error((j && j.error) || "HTTP " + x.status); e.status = x.status; e.data = j; reject(e); }
    };
    x.onerror = () => reject(Object.assign(new Error("network error"), { net: true }));
    x.onabort = () => reject(Object.assign(new Error("cancelled"), { abort: true }));
    x.send(blob);
  });
}

async function runUpload(it) {
  if (it.isDir) { await api("POST", "/api/mkdir", { parent: it.folder, rel: it.rel }); it.state = "done"; it.note = "folder"; return; }
  if (it.path) {   // a retry: go on from what the server holds
    const s = await api("GET", "/api/upload/status?" + qs({ path: it.path, size: it.size }));
    if (s.have < 0) { it.path = null; Q.progress(it, 0, false); } else Q.progress(it, s.have, false);
  }
  if (!it.path) {
    const j = await api("POST", "/api/upload/init", { folder: it.folder, rel: it.rel, size: it.size, mtime: it.file.lastModified / 1000, policy: $("policy").value });
    if (j.action === "skip") { it.state = "skipped"; it.note = j.why === "identical" ? "identical, skipped" : "exists, skipped"; Q.progress(it, it.size, false); return; }
    it.path = j.path; Q.progress(it, j.offset, false);
    if (j.offset) it.note = "resumed at " + fmtSize(j.offset);
  }
  const chunk = S.chunk;
  while (it.sent < it.size) {
    if (it.state !== "active") return;
    while (Q.paused && it.state === "active") await sleep(300);
    const end = Math.min(it.size, it.sent + chunk);
    const url = "/api/upload/chunk?" + qs({ path: it.path, size: it.size, offset: it.sent });
    try {
      const j = await putChunk(it, url, it.file.slice(it.sent, end));
      Q.progress(it, j.have); it.tries = 0;
    } catch (e) {
      if (e.abort || it.state !== "active") return;
      if (e.status === 409 && e.data && e.data.have != null) { Q.progress(it, e.data.have, false); continue; }
      if (e.status && e.status !== 502 && e.status !== 503 && e.status !== 400) throw e;
      if (e.status === 400 && !/stopped sending/.test(e.message)) throw e;
      // Network trouble: wait, ask the server how much it has, go on from there.
      it.tries++;
      if (it.tries > 40) throw new Error("gave up after 40 retries: " + e.message);
      it.note = `connection lost, retry ${it.tries}…`; Q.dirty = true;
      await sleep(Math.min(30000, 1000 * 2 ** Math.min(it.tries, 5)));
      try {
        const s = await api("GET", "/api/upload/status?" + qs({ path: it.path, size: it.size }));
        if (s.have < 0) { it.path = null; Q.progress(it, 0, false); return runUpload(it); }
        Q.progress(it, s.have, false);
      } catch (e2) { /* still down; loop and retry */ }
    }
  }
  await api("POST", "/api/upload/finish", { path: it.path, size: it.size, mtime: it.file.lastModified / 1000 });
  it.state = "done"; if (!it.note || it.note.startsWith("connection")) it.note = "";
  if (baseName(it.path) !== baseName(it.rel)) it.note = "saved as " + baseName(it.path);
}

async function runDownload(it) {
  const parts = it.rel.split("/"), fname = parts.pop();
  const dir = await localDir(it.root, parts);
  const pol = $("policy").value;
  let name = fname;
  try {
    const old = await (await dir.getFileHandle(fname)).getFile();
    if (pol === "skip" || (pol === "skip_same" && old.size === it.size)) { it.state = "skipped"; it.note = "exists, skipped"; Q.progress(it, it.size, false); return; }
    if (pol === "rename") {
      const dot = fname.lastIndexOf("."), stem = dot > 0 ? fname.slice(0, dot) : fname, ext = dot > 0 ? fname.slice(dot) : "";
      for (let i = 1; ; i++) { name = `${stem} (${i})${ext}`; try { await dir.getFileHandle(name); } catch (e) { break; } }
    }
  } catch (e) { /* not there yet */ }
  const fh = await dir.getFileHandle(name, { create: true });
  const ctl = new AbortController(); it.abort = ctl;
  const r = await fetch("/api/download?" + qs({ path: it.remote }), { signal: ctl.signal });
  if (!r.ok) throw new Error("HTTP " + r.status);
  const w = await fh.createWritable();
  const rd = r.body.getReader();
  let n = 0;
  try {
    for (;;) {
      const { done, value } = await rd.read();
      if (done) break;
      await w.write(value); n += value.length; Q.progress(it, n);
    }
    await w.close();
  } catch (e) { try { await w.abort(); } catch (e2) { /* */ } throw e; }
  it.state = "done"; if (name !== fname) it.note = "saved as " + name;
}

function cancelItem(it) {
  if (it.state === "active" || it.state === "queued") {
    const was = it.state; it.state = "cancelled";
    if (it.xhr) it.xhr.abort();
    if (it.abort) it.abort.abort();
    if (was === "active" && it.kind === "up" && it.path) api("POST", "/api/upload/cancel", { path: it.path, size: it.size }).catch(() => {});
    Q.dirty = true;
  }
}
$("t-cancel").onclick = async () => {
  const live = Q.items.filter((x) => x.state === "active" || x.state === "queued");
  if (!live.length) return;
  if (!(await modal({ title: `Cancel ${live.length} transfer${live.length > 1 ? "s" : ""}?`, text: "Unfinished files are removed from the server.", ok: "Cancel them", danger: true }))) return;
  live.forEach(cancelItem);
};
$("t-pause").onclick = () => { Q.paused = !Q.paused; $("t-pause").textContent = Q.paused ? "Resume" : "Pause"; if (!Q.paused) Q.pump(); Q.dirty = true; };
$("t-retry").onclick = () => { Q.items.filter((x) => x.state === "error" || x.state === "cancelled").forEach((x) => { x.state = "queued"; x.err = ""; x.tries = 0; }); Q.pump(); };
$("t-clear").onclick = () => {
  Q.items = Q.items.filter((x) => x.state === "active" || x.state === "queued" || x.state === "error");
  Q.samples = []; Q.dirty = true;
};
$("t-toggle").onclick = () => { $("transfers").classList.toggle("collapsed"); $("t-toggle").textContent = $("transfers").classList.contains("collapsed") ? "▸" : "▾"; };
$("parallel").onchange = () => { LS.set("parallel", $("parallel").value); Q.pump(); };
$("policy").onchange = () => LS.set("policy", $("policy").value);
$("t-list").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-id]"); if (!b) return;
  const it = Q.items.find((x) => x.id === +b.dataset.id); if (!it) return;
  if (b.dataset.act === "cancel") cancelItem(it);
  else { it.state = "queued"; it.err = ""; it.tries = 0; Q.pump(); }
});

function renderQueue() {
  if (!Q.dirty) return; Q.dirty = false;
  const items = Q.items, cnt = { queued: 0, active: 0, done: 0, skipped: 0, error: 0, cancelled: 0 };
  let total = 0, sent = 0;
  for (const x of items) { cnt[x.state]++; if (x.state !== "cancelled") { total += x.size || 0; sent += Math.min(x.sent, x.size || 0); } }
  const now = performance.now();
  Q.samples = Q.samples.filter((s) => now - s[0] < 5000);
  let rate = 0;
  if (Q.samples.length > 1) { const a = Q.samples[0], b = Q.samples[Q.samples.length - 1]; if (b[0] > a[0]) rate = (b[1] - a[1]) / ((b[0] - a[0]) / 1000); }
  const live = cnt.active + cnt.queued;
  $("t-summary").textContent = items.length
    ? `${cnt.done + cnt.skipped}/${items.length - cnt.cancelled} files · ${fmtSize(sent)} of ${fmtSize(total)}` +
      (live && rate > 0 ? ` · ${fmtSize(rate)}/s · ${fmtDur((total - sent) / rate)} left` : "") +
      (cnt.error ? ` · ${cnt.error} failed` : "") + (Q.paused ? " · paused" : "")
    : "Nothing yet. Upload with the buttons above or drop files on the list.";
  $("t-bar").style.width = (total ? (100 * sent) / total : 0) + "%";
  // Show what matters: running, failed, the next few queued, the last few finished.
  const pick = [...items.filter((x) => x.state === "active"), ...items.filter((x) => x.state === "error"),
    ...items.filter((x) => x.state === "queued").slice(0, 25),
    ...items.filter((x) => ["done", "skipped", "cancelled"].includes(x.state)).slice(-40).reverse()];
  const label = { queued: "waiting", active: "", done: "done", skipped: "skipped", error: "failed", cancelled: "cancelled" };
  const html = pick.map((x) => {
    const pct = x.size ? (100 * Math.min(x.sent, x.size)) / x.size : (x.state === "done" ? 100 : 0);
    const st = x.state === "error" ? "failed: " + x.err : x.note || label[x.state] || (pct.toFixed(0) + " %");
    const btn = x.state === "active" || x.state === "queued" ? `<button class="btn small" data-act="cancel" data-id="${x.id}">✕</button>`
      : x.state === "error" || x.state === "cancelled" ? `<button class="btn small" data-act="retry" data-id="${x.id}">↻</button>` : "";
    const to = x.kind === "up" ? `→ ${x.folder}/${x.rel}` : `← ${x.remote}`;
    return `<div class="titem ${x.state}"><span>${x.kind === "up" ? "⬆" : "⬇"}</span><span class="n" title="${esc(to)}">&lrm;${esc(x.isDir ? x.rel + "/" : x.rel)}&lrm;</span>` +
      `<div class="bar"><div style="width:${pct}%"></div></div><span class="num">${x.isDir ? "" : fmtSize(x.size)}</span>` +
      `<span class="st" title="${esc(st)}">${esc(st)}</span><span>${btn}</span></div>`;
  });
  const hidden = items.length - pick.length;
  $("t-list").innerHTML = html.join("") + (hidden > 0 ? `<div class="tmore">… and ${hidden} more</div>` : "");
}
setInterval(renderQueue, 300);
setInterval(() => { Q.dirty = true; }, 1000);
window.addEventListener("beforeunload", (e) => {
  if (Q.items.some((x) => x.state === "active" || x.state === "queued")) { e.preventDefault(); e.returnValue = ""; }
});

// ------------------------------------------------------------------ uploads: pickers and drag & drop
function enqueueFiles(list, folder) {
  // list: [{file, rel}] or [{dir: rel}] (empty folders)
  let n = 0, bytes = 0;
  for (const x of list) {
    if (x.dir) Q.add({ kind: "up", isDir: true, folder, rel: x.dir, size: 0 });
    else { Q.add({ kind: "up", file: x.file, folder, rel: x.rel, size: x.file.size }); n++; bytes += x.file.size; }
  }
  if (n) toast(`Uploading ${n} file${n > 1 ? "s" : ""} (${fmtSize(bytes)}) to ${folder}`);
  Q.pump();
}
$("up-files").onclick = () => $("pick-files").click();
$("up-folder").onclick = () => $("pick-folder").click();
$("pick-files").onchange = (e) => { enqueueFiles([...e.target.files].map((f) => ({ file: f, rel: f.name })), S.path); e.target.value = ""; };
$("pick-folder").onchange = (e) => { enqueueFiles([...e.target.files].map((f) => ({ file: f, rel: f.webkitRelativePath || f.name })), S.path); e.target.value = ""; };

function readAll(reader) {
  return new Promise((resolve, reject) => {
    const out = [];
    const next = () => reader.readEntries((batch) => { if (!batch.length) resolve(out); else { out.push(...batch); next(); } }, reject);
    next();
  });
}
async function walkEntry(entry, prefix, out) {
  if (entry.isFile) {
    const file = await new Promise((res, rej) => entry.file(res, rej));
    out.push({ file, rel: prefix + entry.name });
  } else if (entry.isDirectory) {
    const kids = await readAll(entry.createReader());
    if (!kids.length) out.push({ dir: prefix + entry.name });
    for (const k of kids) await walkEntry(k, prefix + entry.name + "/", out);
  }
}

let dragDepth = 0, internalDrag = null;
const lw = $("listwrap");
const isFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
function dropTargetRow(e) {
  const tr = e.target.closest && e.target.closest("tr.dir");
  return tr && $("rows").contains(tr) ? tr : null;
}
function clearRowMark() { document.querySelectorAll("tr.droptarget").forEach((r) => r.classList.remove("droptarget")); }
lw.addEventListener("dragenter", (e) => { if (!isFiles(e) && !internalDrag) return; e.preventDefault(); dragDepth++; if (isFiles(e)) $("drop").classList.remove("hidden"); });
lw.addEventListener("dragleave", () => { if (--dragDepth <= 0) { dragDepth = 0; $("drop").classList.add("hidden"); clearRowMark(); } });
lw.addEventListener("dragover", (e) => {
  if (!isFiles(e) && !internalDrag) return;
  e.preventDefault();
  const tr = dropTargetRow(e);
  clearRowMark();
  if (tr && !(internalDrag && internalDrag.includes(tr.dataset.name))) tr.classList.add("droptarget");
  $("drop-to").textContent = tr ? joinPath(S.path, tr.dataset.name) : S.path;
  e.dataTransfer.dropEffect = internalDrag ? "move" : "copy";
});
lw.addEventListener("drop", async (e) => {
  e.preventDefault(); dragDepth = 0; $("drop").classList.add("hidden");
  const tr = dropTargetRow(e); clearRowMark();
  const folder = tr ? joinPath(S.path, tr.dataset.name) : S.path;
  if (internalDrag) {
    const names = internalDrag; internalDrag = null;
    if (tr && !names.includes(tr.dataset.name)) {
      if (await modal({ title: `Move ${names.length} item${names.length > 1 ? "s" : ""} into ${tr.dataset.name}?`, text: names.slice(0, 12).join("\n"), ok: "Move" }))
        moveTo(names.map((n) => joinPath(S.path, n)), folder);
    }
    return;
  }
  const items = [...(e.dataTransfer.items || [])].map((i) => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
  const out = [];
  if (items.length) { toast("Reading the dropped folders…"); for (const en of items) await walkEntry(en, "", out); }
  else for (const f of e.dataTransfer.files) out.push({ file: f, rel: f.name });
  enqueueFiles(out, folder);
});
$("rows").addEventListener("dragstart", (e) => {
  const tr = e.target.closest("tr"); if (!tr) return;
  if (!S.sel.has(tr.dataset.name)) { S.sel = new Set([tr.dataset.name]); paintSel(); }
  internalDrag = [...S.sel];
  e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", internalDrag.join("\n"));
});
$("rows").addEventListener("dragend", () => { internalDrag = null; clearRowMark(); });
// A file dropped outside the list must not make the browser open it.
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", (e) => e.preventDefault());

// ------------------------------------------------------------------ start
(async function start() {
  $("hidden").checked = LS.get("hidden", false);
  $("parallel").value = LS.get("parallel", "3");
  $("policy").value = LS.get("policy", "skip_same");
  await loadInfo();
  setInterval(loadInfo, 60000);
  const want = new URLSearchParams(location.search).get("path") || LS.get("last", null);
  if (!(want && (await go(want, { push: false })))) await go(S.roots[0] ? S.roots[0].path : "~", { push: false });
  renderQueue();
})();
