/* Disk Cleaner UI. Talks to the Rust side through window.pywebview.api (see bridge.js). */
"use strict";

// ================================================================ helpers
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const MB = 1024 ** 2, GB = 1024 ** 3;

function fmt(n) {
  if (n == null) return "?";
  n = +n;
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (Math.abs(n) >= 1024 && i < 4) { n /= 1024; i++; }
  if (i === 0) return `${Math.round(n)} B`;
  return `${n.toFixed(Math.abs(n) >= 100 ? 0 : 1)} ${u[i]}`;
}
function fmtParts(n) { const s = fmt(n).split(" "); return [s[0], s[1] || ""]; }
const num = (n) => (+n || 0).toLocaleString();

function ago(ts) {
  if (!ts) return "";
  const d = (Date.now() / 1000 - ts) / 86400;
  if (d < 1) return "today";
  if (d < 2) return "yesterday";
  if (d < 31) return `${Math.floor(d)} days ago`;
  if (d < 365) { const m = Math.floor(d / 30.4); return m <= 1 ? "1 month ago" : `${m} months ago`; }
  const y = Math.floor(d / 365.25);
  return y <= 1 ? "1 year ago" : `${y} years ago`;
}
const dateStr = (ts) => (ts ? new Date(ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "");

const LEVEL = { "Safe": "Safe", "Caution": "Caution", "Don't delete": "Dont", "Check first": "Unknown" };
const levelCls = (l) => LEVEL[l] || "Unknown";
const levelText = (l) => (l === "Check first" ? "Check first" : l || "Check first");
function pill(adv) {
  if (!adv || !adv.level || adv.label === "") return "";
  if (adv.container) return `<span class="pill Protected" title="${esc(adv.happens)}">Protected</span>`;
  const t = adv.label === "Link" ? "Link" : levelText(adv.level);
  return `<span class="pill ${levelCls(adv.level)}" title="${esc(adv.what)}">${esc(t)}</span>`;
}
const driveName = (p) => (p || "").replace(/\\$/, "");

let api = null;
const call = async (name, ...args) => {
  try {
    return await api[name](...args);
  } catch (e) {
    toast("bad", `Something went wrong: ${e && e.message ? e.message : e}`);
    throw e;
  }
};

async function copy(text, what = "Copied", tip = "") {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const t = document.createElement("textarea");
    t.value = text; document.body.appendChild(t); t.select();
    document.execCommand("copy"); t.remove();
  }
  toast("ok", `${what} to the clipboard.${tip ? " " + tip : ""}`);
}

// ================================================================ icons
const ICONS = {
  clean: "M12 2.5a9.5 9.5 0 1 0 0 19 9.5 9.5 0 0 0 0-19z M8 12.3l2.7 2.7L16 9.6",
  grid: "M3 3h8v10H3z M13 3h8v6h-8z M13 11h8v10h-8z M3 15h8v6H3z",
  files: "M15 2H8a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7z M15 2v5h5 M3 7v13a2 2 0 0 0 2 2h10",
  file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z M14 2v6h6",
  doc: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z M14 2v6h6 M8 13h8 M8 17h5",
  folder: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  cpu: "M6 6h12v12H6z M9 9h6v6H9z M9 2v4 M15 2v4 M9 18v4 M15 18v4 M2 9h4 M2 15h4 M18 9h4 M18 15h4",
  trash: "M3 6h18 M8 6V4h8v2 M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6 M10 11v6 M14 11v6",
  recycle: "M3 7v6h6 M3 13a9 9 0 1 0 3-7.7L3 8",
  open: "M15 3h6v6 M10 14L21 3 M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6",
  ask: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z M9.5 8.5a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .8-1 1.5 M12 15h.01",
  copy: "M9 9h11v11H9z M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1",
  check: "M20 6L9 17l-5-5",
  x: "M18 6L6 18 M6 6l12 12",
  refresh: "M21 12a9 9 0 1 1-2.6-6.4 M21 3v6h-6",
  play: "M6 4l14 8-14 8z",
  stop: "M6 6h12v12H6z",
  shield: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
  sun: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z M12 2v2 M12 20v2 M4.9 4.9l1.4 1.4 M17.7 17.7l1.4 1.4 M2 12h2 M20 12h2 M4.9 19.1l1.4-1.4 M17.7 6.3l1.4-1.4",
  moon: "M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z",
  chevron: "M9 6l6 6-6 6",
  up: "M12 19V5 M5 12l7-7 7 7",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14z M21 21l-4.3-4.3",
  alert: "M12 3l10 18H2z M12 10v4 M12 17.5v.5",
  info: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20z M12 16v-5 M12 8h.01",
  hdd: "M22 12H2 M5.5 5h13l3.5 7v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-6z M6 16h.01 M10 16h.01",
  code: "M16 18l6-6-6-6 M8 6l-6 6 6 6",
  globe: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20z M2 12h20 M12 2a15 15 0 0 1 0 20 M12 2a15 15 0 0 0 0 20",
  box: "M21 8l-9-5-9 5 9 5z M3 8v8l9 5 9-5V8 M12 13v8",
  video: "M3 5h13v14H3z M16 10l5-3v10l-5-3z",
  image: "M3 3h18v18H3z M8.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z M21 15l-5-5L5 21",
  music: "M9 18V5l12-2v13 M6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M18 19a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
  archive: "M3 3h18v5H3z M5 8v13h14V8 M10 12h4",
  download: "M12 3v12 M7 10l5 5 5-5 M5 21h14",
  disc: "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20z M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z",
  db: "M12 3c4.4 0 8 1.3 8 3s-3.6 3-8 3-8-1.3-8-3 3.6-3 8-3z M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6 M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  link: "M10 13a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1 M14 11a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1",
  bolt: "M13 2L3 14h9l-1 8 10-12h-9z",
  history: "M3 12a9 9 0 1 0 3-6.7L3 8 M3 3v5h5 M12 7v5l4 2",
  layers: "M12 2l10 5-10 5L2 7z M2 17l10 5 10-5 M2 12l10 5 10-5",
  gear: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z",
  temp: "M12 2v4 M12 18v4 M4.9 4.9l2.8 2.8 M16.3 16.3l2.8 2.8 M2 12h4 M18 12h4 M4.9 19.1l2.8-2.8 M16.3 7.7l2.8-2.8",
};
const icon = (n) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="${ICONS[n] || ICONS.file}"/></svg>`;
function hydrate(root = document) {
  $$("[data-icon]", root).forEach((el) => { if (!el.querySelector("svg")) el.insertAdjacentHTML("afterbegin", icon(el.dataset.icon)); });
}
const TYPE_ICON = { video: "video", audio: "music", image: "image", archive: "archive", installer: "download", diskimage: "disc", document: "doc", data: "db", other: "file" };
const TYPE_NAME = { video: "Video", audio: "Audio", image: "Image", archive: "Archive", installer: "Installer", diskimage: "Disk image", document: "Document", data: "Data / log", other: "Other" };
const check = (checked, act, data = "", disabled = false) =>
  `<label class="check"><input type="checkbox" data-act="${act}" ${data} ${checked ? "checked" : ""} ${disabled ? "disabled" : ""}><span></span></label>`;

// ================================================================ events from Python
const handlers = {};
const on = (ev, f) => (handlers[ev] = handlers[ev] || []).push(f);
window.dc = {
  emit(ev, data) {
    for (const f of handlers[ev] || []) {
      try { f(data); } catch (e) { reportError(e); }
    }
  },
};
function reportError(e) {
  console.error(e);
  try { api && api.log_error(String((e && e.stack) || e)); } catch { /* ignore */ }
}
window.addEventListener("error", (e) => reportError(e.error || e.message));
window.addEventListener("unhandledrejection", (e) => reportError(e.reason));

// ================================================================ state
const S = {
  info: null,
  page: "clean",
  drives: [],
  clean: { cats: [], checked: new Set(), touched: new Set(), measuring: false, cleaning: null, result: null, open: new Set() },
  scan: { running: false, target: null, progress: null, summary: null },
  map: { data: null, focus: null, checked: new Map(), sort: { key: "size", dir: -1 } },
  files: { tab: "big", minSize: 100 * MB, age: 0, types: new Set(), text: "", rows: null, checked: new Map(), sort: { key: "size", dir: -1 }, loading: false },
  dup: { groups: null, running: false, progress: null, checked: new Map() },
  dev: { rows: null, checked: new Map(), sort: { key: "size", dir: -1 } },
  sec: { started: false, defender: null, files: null, startup: null, startupError: null, scanning: null, scanResults: {}, showAll: false },
  sys: { fixes: null, loading: false, running: {}, results: {}, space: [], spaceDone: false, spaceStarted: false, open: new Set() },
};

// ================================================================ toast & modal
function toast(kind, text, ms = 4200) {
  const ic = kind === "ok" ? "check" : kind === "bad" ? "alert" : "info";
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = `${icon(ic)}<div class="grow">${esc(text)}</div>`;
  $("#toasts").appendChild(el);
  setTimeout(() => { el.style.transition = "opacity .3s"; el.style.opacity = "0"; setTimeout(() => el.remove(), 320); }, ms);
}

let modalResolve = null;
function modal({ icon: ic = "info", tone = "", title, text = "", body = "", buttons = [], foot = "", onRender }) {
  closeModal(null);
  const root = $("#modal-root");
  root.innerHTML = `<div class="modal-back"><div class="modal" role="dialog">
      <div class="modal-head"><div class="m-ico ${tone}">${icon(ic)}</div><div><h2>${esc(title)}</h2>${text ? `<p>${text}</p>` : ""}</div></div>
      ${body ? `<div class="modal-body">${body}</div>` : ""}
      <div class="modal-foot"><div class="grow">${foot}</div>${buttons.map((b, i) =>
        `<button class="btn ${b.cls || ""}" data-modal="${i}" ${b.disabled ? "disabled" : ""}>${b.icon ? icon(b.icon) : ""}${esc(b.label)}</button>`).join("")}</div>
    </div></div>`;
  const back = $(".modal-back", root);
  back.addEventListener("mousedown", (e) => { if (e.target === back) closeModal(null); });
  $$("[data-modal]", root).forEach((b) => b.addEventListener("click", () => closeModal(buttons[+b.dataset.modal].value)));
  if (onRender) onRender(root);
  const primary = $$("[data-modal]", root).pop();
  if (primary && !primary.disabled) primary.focus();
  return new Promise((res) => { modalResolve = res; });
}
function closeModal(value) {
  const root = $("#modal-root");
  if (!root.innerHTML) return;
  root.innerHTML = "";
  const r = modalResolve; modalResolve = null;
  if (r) r(value);
}
const modalOpen = () => !!$("#modal-root").innerHTML;

// ================================================================ navigation & shell
function showPage(p) {
  S.page = p;
  $$("#nav button").forEach((b) => b.classList.toggle("active", b.dataset.page === p));
  $$(".page").forEach((s) => s.classList.toggle("active", s.id === `page-${p}`));
  if (p === "clean") renderClean();
  if (p === "map") renderMap();
  if (p === "files") renderFiles();
  if (p === "system") enterSystem();
  if (p === "security") enterSecurity();
  renderSelbar();
}

function renderSide() {
  const sd = S.drives.find((d) => d.path === S.info.systemDrive) || S.drives[0];
  const el = $("#side-drive");
  if (sd) {
    const f = sd.used / sd.total;
    el.innerHTML = `<div class="row"><b>Drive ${esc(driveName(sd.path))}</b><span>${Math.round(f * 100)}% used</span></div>
      <div class="usage ${f > 0.9 ? "full" : f > 0.8 ? "warn" : ""}"><i style="width:${(f * 100).toFixed(1)}%"></i></div>
      <div class="row"><span>${fmt(sd.free)} free</span><span>of ${fmt(sd.total)}</span></div>`;
  }
  $("#side-admin").innerHTML = S.info.admin
    ? `<span class="badge admin" style="padding:5px 9px">${icon("shield")}Running as administrator</span>`
    : S.info.windows ? `<button class="btn sm" style="width:100%;justify-content:center" data-act="restart-admin">${icon("shield")}Restart as admin</button>` : "";
  $("#theme-btn").innerHTML = `${icon(document.documentElement.dataset.theme === "dark" ? "sun" : "moon")}${document.documentElement.dataset.theme === "dark" ? "Light theme" : "Dark theme"}`;
}

async function refreshDrives(list) {
  S.drives = list || (await call("drives"));
  renderSide();
}

// ================================================================ actions (event delegation)
const A = {};
document.addEventListener("click", (e) => {
  const t = e.target.closest("[data-act]");
  if (!t || t.tagName === "INPUT") return;
  // A click on a checkbox inside a clickable row: let the label tick its box (its change event does the work).
  const box = e.target.closest(".check");
  if (box && t.contains(box)) return;
  const f = A[t.dataset.act];
  if (f) { e.preventDefault(); f(t, e); }
});
document.addEventListener("change", (e) => {
  const t = e.target.closest("[data-act]");
  if (!t) return;
  const f = A[t.dataset.act];
  if (f) f(t, e);
});
document.addEventListener("dblclick", (e) => {
  const t = e.target.closest("[data-dbl]");
  if (!t) return;
  const f = A[t.dataset.dbl];
  if (f) f(t, e);
});

A["restart-admin"] = async () => {
  const ok = await call("restart_admin");
  if (!ok) toast("info", "Windows did not start the admin copy (the admin prompt was cancelled).");
};
A["open-path"] = (t) => call("open_path", t.dataset.path);
A["copy-path"] = (t) => copy(t.dataset.path, "Path copied");

// ---- "Ask AI" prompt: a ready-made question about one file or folder, to paste into any AI chat
function askPrompt(it, extra = []) {
  const isDir = it.kind === "dir" || it.isDir;
  const adv = it.advice || {};
  const facts = [
    `Name: ${it.name}`,
    `Full path: ${it.path}`,
    `Kind: ${isDir ? "folder" : "file"}${!isDir && it.type && it.type !== "other" && TYPE_NAME[it.type] ? ` (${TYPE_NAME[it.type]})` : ""}`,
    `Size: ${fmt(it.size)}`,
    ...(it.mtime ? [`Last modified: ${dateStr(it.mtime)}`] : []),
    ...extra,
    ...(adv.level ? [`My cleanup app rates it: ${adv.container ? "Protected" : levelText(adv.level)}${adv.what ? `. ${adv.what}` : ""}${adv.happens ? ` If deleted: ${adv.happens}` : ""}`] : []),
  ];
  return `I'm cleaning up disk space on my Windows PC and found this ${isDir ? "folder" : "file"}. I want to know whether I can delete it.

${facts.join("\n")}

Please answer in plain language:
1. What is this ${isDir ? "folder" : "file"}, and which program created it or uses it?
2. Is it safe to delete? Is there anything I should check or close first?
3. What will happen after I delete it? Will anything stop working, will it come back on its own, and can I get it back if I need it?
4. If I shouldn't delete it, is there a safer way to free this space (a setting, an uninstaller, or a built-in Windows tool)?`;
}
function askItem(t) {
  const src = t.dataset.src, i = +t.dataset.i;
  if (src === "big") return [S.files._shown[i]];
  if (src === "dev") { const r = S.dev._shown[i]; return [{ ...r, isDir: true, mtime: r.lastUsed }, [`Project folder: ${r.project}`]]; }
  if (src === "dup") { const g = S.dup._shown[i], f = g.files[+t.dataset.f]; return [{ size: g.size, ...f }, [`Copies: this file has ${g.files.length} identical copies on my PC (same content, checked by hash): ${g.files.map((x) => x.path).join("; ")}`]]; }
  if (src === "map") return [S.map.focus || S.map.data.node];
  if (src === "sec") {
    const f = S.sec.files[i];
    return [f, [...(f.downloaded ? [`Downloaded from: ${f.from || f.referrer || "the internet (Windows marked it as downloaded)"}`] : []),
      ...(sigText(f) ? [`Digital signature: ${sigText(f)}`] : []), `Found in: ${f.place}`], "file"];
  }
  if (src === "start") {
    const s = S.sec.startup[i];
    return [null, [`Name: ${s.name}`, `Starts with Windows through: ${s.where}${s.off ? " (currently turned off)" : ""}`, `Command: ${s.command}`,
      `Program: ${s.path}${s.exists ? "" : " (this file no longer exists)"}`, ...(sigText(s) ? [`Digital signature: ${sigText(s)}`] : []),
      ...(s.author ? [`Task author: ${s.author}`] : [])], "startup", s.flags];
  }
  return [];
}
// The security version: is this malware or phishing, and what should I do?
function securityPrompt(it, extra, kind, flags) {
  const facts = it ? [`Name: ${it.name}`, `Full path: ${it.path}`, ...(it.size != null ? [`Size: ${fmt(it.size)}`] : []),
    ...(it.mtime ? [`Last modified: ${dateStr(it.mtime)}`] : []), ...extra] : extra;
  const warn = (flags || []).map((f) => `- ${f.title}: ${f.detail}`);
  const what = kind === "startup" ? "program that starts with Windows" : "file";
  return `I ran a security check on my Windows PC and it flagged this ${what}. I want to know whether it's dangerous.

${facts.join("\n")}
${warn.length ? `\nWarning signs the check found:\n${warn.join("\n")}\n` : ""}
Please answer in plain language:
1. What is this ${kind === "startup" ? "program" : "file"}, and who makes it?
2. Do these warning signs mean it could be malware or a phishing file, or is there a normal explanation?
3. What should I do now${kind === "startup" ? " (keep it, turn it off, or uninstall the app)" : " (keep it, delete it, or scan it)"}? If I've already opened or run it, what should I check?
4. If I ${kind === "startup" ? "turn it off" : "delete it"}, what happens afterwards? Will anything stop working?`;
}
A["ask-ai"] = (t) => {
  const [it, extra, kind, flags] = askItem(t);
  const text = kind ? securityPrompt(it, extra, kind, flags || (it && it.flags)) : it ? askPrompt(it, extra) : "";
  if (text) copy(text, "Question copied", "Paste it into ChatGPT, Claude or any AI chat.");
};
const askBtn = (src, i, more = "") =>
  `<button class="btn icon sm ghost ask-act" data-act="ask-ai" data-src="${src}" data-i="${i}" ${more} title="Copy a ready-made question to ask an AI what this is and whether it's safe to delete">${icon("ask")}</button>`;
A["go"] = (t) => showPage(t.dataset.page);

// ================================================================ SMART CLEAN
const GROUPS = [
  ["system", "Windows & system", "temp"],
  ["browser", "Browsers", "globe"],
  ["apps", "Apps", "box"],
  ["dev", "Developer", "code"],
];
const CAT_ICON = { temp: "temp", wintemp: "temp", wu: "refresh", delivery: "download", dumps: "alert", thumbs: "image", shaders: "layers", recycle: "trash", appcache: "box", devcache: "box", devdeps: "code" };

async function startMeasure() {
  S.clean.measuring = true;
  const list = await call("smart_measure");
  // items measured before this call returned already arrived as events: keep those
  S.clean.cats = list.map((c) => S.clean.cats.find((x) => x.key === c.key && x.run === c.run && !x.measuring) || c);
  for (const c of S.clean.cats) if (c.measuring && !S.clean.touched.has(c.key)) S.clean.checked.delete(c.key);
  if (!S.clean.cats.some((c) => c.measuring)) S.clean.measuring = false;
  renderClean();
}
on("smart_item", (c) => {
  const i = S.clean.cats.findIndex((x) => x.key === c.key);
  if (i >= 0) S.clean.cats[i] = c; else S.clean.cats.push(c);
  if (!S.clean.touched.has(c.key)) {
    if (c.default && !c.locked && c.size > 0) S.clean.checked.add(c.key); else S.clean.checked.delete(c.key);
  }
  if (S.page === "clean") renderClean();
});
on("smart_done", () => { S.clean.measuring = false; if (S.page === "clean") renderClean(); });

const cleanable = (c) => !c.locked && !c.measuring && c.size > 0;
function cleanTotals() {
  let total = 0, selected = 0, n = 0;
  for (const c of S.clean.cats) {
    if (!cleanable(c)) continue;
    total += c.size;
    if (S.clean.checked.has(c.key)) { selected += c.size; n++; }
  }
  return { total, selected, n };
}

function renderClean() {
  const C = S.clean;
  const sd = S.drives.find((d) => d.path === S.info.systemDrive) || S.drives[0];
  const t = cleanTotals();
  const [bn, bu] = fmtParts(t.total);
  let mid, cta;
  if (C.cleaning) {
    const p = C.cleaning;
    mid = `<div class="hero-label">Cleaning</div><div class="hero-big" style="font-size:22px">${esc(p.title || "")}</div>
      <div class="hero-sub">Item ${(p.index || 0) + 1} of ${p.count || 1}</div>
      <div class="bar" style="margin-top:12px;max-width:320px"><i style="width:${(((p.index || 0) + 0.5) / (p.count || 1)) * 100}%"></i></div>`;
    cta = `<span class="spinner lg"></span>`;
  } else {
    const looking = C.measuring || !C.cats.length;
    mid = `<div class="hero-label">Can be cleaned safely</div>
      <div class="hero-big">${bn}<small>${bu}</small></div>
      <div class="hero-sub">${looking ? `<span class="row-flex"><span class="spinner"></span>Still looking, found so far</span>` : t.total ? `Selected <b class="num" style="color:var(--text)">${fmt(t.selected)}</b> in ${t.n} item${t.n === 1 ? "" : "s"}` : "Nothing to clean right now."}</div>`;
    cta = `<button class="btn primary lg" data-act="clean-now" ${t.selected ? "" : "disabled"}>Clean ${t.selected ? fmt(t.selected) : "selected"}</button>
      <span class="faint" style="font-size:12px">Files in use are skipped</span>`;
  }
  let cap = "";
  if (sd) {
    const pct = (v) => (sd.total ? (v / sd.total) * 100 : 0).toFixed(2);
    const junk = Math.min(t.selected, sd.used);
    cap = `<div class="capacity"><div class="cap-head"><span>Drive <b>${esc(driveName(sd.path))}</b></span>
      <span class="muted"><b style="color:var(--text)">${fmt(sd.free)}</b> free of ${fmt(sd.total)}</span></div>
      <div class="cap-bar"><i class="used" style="width:${pct(sd.used - junk)}%"></i><i class="junk" style="width:${pct(junk)}%"></i></div>
      <div class="cap-key"><span><i style="background:var(--steel)"></i>Used ${fmt(sd.used)}</span><span><i style="background:var(--safe)"></i>Selected to clean ${fmt(junk)}</span><span><i style="background:var(--hover);outline:1px solid var(--border-strong)"></i>Free</span></div></div>`;
  }
  $("#clean-hero").innerHTML = `<div>${mid}</div>${cap || "<div></div>"}<div class="hero-cta">${cta}</div>`;

  // admin banner
  const locked = C.cats.filter((c) => c.locked);
  $("#clean-banner").innerHTML = locked.length && !S.info.admin
    ? `<div class="banner">${icon("shield")}<div class="grow"><b>${locked.length} more item${locked.length > 1 ? "s need" : " needs"} admin rights:</b> ${esc(locked.map((c) => c.title).join(", "))}.</div><button class="btn sm" data-act="restart-admin">Restart as admin</button></div>`
    : "";

  // result
  const R = C.result;
  if (R) {
    const skipped = R.results.reduce((a, r) => a + (r.skipped || 0), 0);
    const lines = R.results.filter((r) => r.freed > 0 || r.error).map((r) =>
      `<span>${esc(r.title)}: <b>${fmt(r.freed)}</b>${r.error ? ` <span style="color:var(--dont)">(${esc(r.error)})</span>` : ""}</span>`).join("");
    $("#clean-result").innerHTML = `<div class="card result"><div class="big-check">${icon("check")}</div>
      <div class="grow"><h2>Freed ${fmt(R.freed)}</h2>
      <div class="hero-meta" style="margin-top:6px">${lines || "<span>Nothing was freed.</span>"}</div>
      ${skipped ? `<div class="muted" style="margin-top:8px;font-size:13px">${num(skipped)} file${skipped > 1 ? "s were" : " was"} in use and skipped. Close the apps using them and clean again to remove them too.</div>` : ""}
      </div><button class="btn ghost" data-act="dismiss-result">${icon("x")}</button></div>`;
  } else $("#clean-result").innerHTML = "";

  // groups
  let html = "";
  for (const [g, title, ic] of GROUPS) {
    const cats = C.cats.filter((c) => c.group === g && (c.measuring || c.size > 0 || c.found.length || c.key === "recycle" || c.key === "devdeps" || c.locked));
    if (!cats.length) continue;
    const gsum = cats.filter(cleanable).reduce((a, c) => a + c.size, 0);
    const sel = cats.filter((c) => cleanable(c) && C.checked.has(c.key));
    const all = cats.filter(cleanable);
    const st = all.length && sel.length === all.length ? "checked" : "";
    html += `<div class="card cat-group"><div class="cat-head">
        ${check(st, "clean-group", `data-group="${g}"`, !all.length)}
        <h3>${esc(title)}</h3><span class="sum num">${fmt(gsum)}</span></div>`;
    for (const c of cats) {
      const can = cleanable(c);
      const sizeHtml = c.measuring ? `<span class="skeleton"></span>`
        : c.locked && !c.size ? `<b class="faint" style="font-size:13px">Needs admin</b>`
          : c.size ? `<b class="num">${fmt(c.size)}</b><span>${num(c.count)} ${c.key === "devdeps" ? "folder" : c.key === "recycle" ? "item" : "file"}${c.count === 1 ? "" : "s"}</span>`
            : `<b class="faint" style="font-size:13px">Nothing to clean</b>`;
      const open = C.open.has(c.key);
      const paths = open ? `<div class="cat-paths">${c.status ? `<span>${esc(c.status)}</span>` : ""}${(c.found || []).map((p) => `<a data-act="open-path" data-path="${esc(p)}" title="Open in Explorer">${esc(p)}</a>`).join("") || (c.status ? "" : "<span>Nothing found.</span>")}</div>` : "";
      html += `<div class="cat-row ${c.locked ? "locked" : ""}">
        ${check(can && C.checked.has(c.key), "clean-cat", `data-key="${c.key}"`, !can)}
        <div class="cat-icon ${g}">${icon(CAT_ICON[c.key] || (g === "browser" ? "globe" : "box"))}</div>
        <div><div class="cat-title">${esc(c.title)}${c.locked ? `<span class="badge admin">${icon("shield")}Needs admin</span>` : ""}${!c.default && !c.locked ? `<span class="badge">Not ticked by default</span>` : ""}</div>
          <div class="cat-explain">${esc(c.explain)}${c.note ? ` <span class="faint">${esc(c.note)}</span>` : ""}</div></div>
        <div class="cat-size">${sizeHtml}</div>
        <button class="cat-more ${open ? "open" : ""}" data-act="clean-more" data-key="${c.key}" title="Show where">${icon("chevron")}</button>
        ${paths}
      </div>`;
    }
    html += `</div>`;
  }
  $("#clean-groups").innerHTML = html;
}

A["clean-cat"] = (t) => {
  const k = t.dataset.key;
  S.clean.touched.add(k);
  if (t.checked) S.clean.checked.add(k); else S.clean.checked.delete(k);
  renderClean();
};
A["clean-group"] = (t) => {
  for (const c of S.clean.cats.filter((c) => c.group === t.dataset.group && cleanable(c))) {
    S.clean.touched.add(c.key);
    if (t.checked) S.clean.checked.add(c.key); else S.clean.checked.delete(c.key);
  }
  renderClean();
};
A["clean-more"] = (t) => {
  const k = t.dataset.key;
  if (S.clean.open.has(k)) S.clean.open.delete(k); else S.clean.open.add(k);
  renderClean();
};
A["dismiss-result"] = () => { S.clean.result = null; renderClean(); };

A["clean-now"] = async () => {
  const cats = S.clean.cats.filter((c) => cleanable(c) && S.clean.checked.has(c.key));
  if (!cats.length) return;
  const total = cats.reduce((a, c) => a + c.size, 0);
  const recycle = cats.some((c) => c.key === "recycle");
  const deps = cats.find((c) => c.key === "devdeps");
  const body = `<div class="m-list">${cats.map((c) => `<div class="m-item"><div class="p">${esc(c.title)}</div><b class="num">${fmt(c.size)}</b></div>`).join("")}</div>
    ${recycle ? `<div class="m-check">${icon("alert")}<div>The Recycle Bin will be emptied. You can't restore those items afterwards.</div></div>` : ""}
    ${deps ? `<div class="m-check" style="background:var(--caution-soft)">${icon("alert")}<div>${deps.count} project dependency folder${deps.count > 1 ? "s are" : " is"} deleted. Run npm install, composer install or similar in a project when you go back to it.</div></div>` : ""}`;
  const ok = await modal({
    icon: "clean", title: `Clean ${fmt(total)}?`,
    text: "These files are deleted permanently. They don't go to the Recycle Bin, because they are junk apps recreate when needed. Files that are in use are skipped.",
    body, buttons: [{ label: "Cancel", value: false }, { label: `Clean ${fmt(total)}`, cls: "primary", icon: "clean", value: true }],
  });
  if (!ok) return;
  S.clean.cleaning = { title: "Starting…", index: 0, count: cats.length };
  S.clean.result = null;
  renderClean();
  await call("smart_clean", cats.map((c) => c.key));
};
on("delete_progress", (p) => {
  const el = $("#del-prog");
  if (el) el.textContent = `${p.done + 1} of ${p.total}: ${p.path}`;
});
on("clean_progress", (p) => { S.clean.cleaning = p; if (S.page === "clean") renderClean(); });
on("clean_done", async (r) => {
  S.clean.cleaning = null;
  S.clean.result = r;
  toast("ok", `Freed ${fmt(r.freed)}.`);
  await refreshDrives(r.drives);
  if (r.results.some((x) => x.key === "devdeps")) { invalidateScanViews(); if (S.scan.summary) reloadMapNode(); }
  renderClean();
  startMeasure();
});

// ================================================================ DISK MAP: scanning
function renderScanbar() {
  const SC = S.scan;
  const target = SC.target || S.info.systemDrive;
  const drives = S.drives.map((d) => {
    const f = d.used / d.total;
    return `<button class="drive ${target === d.path ? "on" : ""}" data-act="pick-drive" data-path="${esc(d.path)}" ${SC.running ? "disabled" : ""}>
      <div class="top">${icon("hdd")}Drive ${esc(driveName(d.path))}</div>
      <div class="usage ${f > 0.9 ? "full" : f > 0.8 ? "warn" : ""}"><i style="width:${(f * 100).toFixed(1)}%"></i></div>
      <div class="sub">${fmt(d.free)} free of ${fmt(d.total)}</div></button>`;
  }).join("");
  const isFolder = target && !S.drives.some((d) => d.path === target);
  let progress = "";
  if (SC.running) {
    const p = SC.progress || {};
    progress = `<div class="scan-progress"><div class="bar indeterminate"><i></i></div>
      <div class="stats"><span><b class="num" id="sp-bytes">${fmt(p.bytes || 0)}</b> found</span><span><b class="num" id="sp-files">${num(p.files)}</b> files</span><span><b class="num" id="sp-folders">${num(p.folders)}</b> folders</span><span><b class="num" id="sp-time">${Math.round(p.elapsed || 0)}s</b></span></div>
      <div class="cur ellipsis" id="sp-cur">${esc(p.current || "")}</div></div>`;
  }
  $("#scanbar").innerHTML = `<div class="drives">${drives}
      <button class="drive ${isFolder ? "on" : ""}" data-act="pick-folder" ${SC.running ? "disabled" : ""}>
        <div class="top">${icon("folder")}${isFolder ? "Folder" : "Choose a folder…"}</div>
        <div class="sub ellipsis" style="max-width:200px;margin-top:8px">${isFolder ? esc(target) : "Scan just one folder"}</div></button>
    </div>
    <div class="scan-row"><div class="scan-path muted ellipsis">${SC.running ? "Scanning " : "Ready to scan "}<b style="color:var(--text)">${esc(target)}</b></div>
      ${SC.running ? `<button class="btn" data-act="stop-scan">${icon("stop")}Stop</button>`
        : `<button class="btn primary" data-act="start-scan">${icon("play")}${SC.summary ? "Scan again" : "Scan"}</button>`}</div>
    ${progress}`;
}

A["pick-drive"] = (t) => { S.scan.target = t.dataset.path; renderScanbar(); };
A["pick-folder"] = async () => {
  const p = await call("pick_folder");
  if (p) { S.scan.target = p; renderScanbar(); }
};
A["start-scan"] = () => startScan(S.scan.target || S.info.systemDrive);
A["stop-scan"] = () => call("cancel_scan");

async function startScan(path) {
  S.scan.target = path;
  S.map.data = null;
  S.map.focus = null;
  invalidateScanViews();
  const r = await call("start_scan", path);
  if (r && r.error) { toast("bad", r.error); return; }
  S.scan.running = true;
  S.scan.progress = null;
  if (S.page !== "map") showPage("map"); else renderMap();
}
on("scan_progress", (p) => {
  S.scan.progress = p;
  if (S.page !== "map" || !$("#sp-bytes")) return;
  $("#sp-bytes").textContent = fmt(p.bytes);
  $("#sp-files").textContent = num(p.files);
  $("#sp-folders").textContent = num(p.folders);
  $("#sp-time").textContent = `${Math.round(p.elapsed)}s`;
  $("#sp-cur").textContent = p.current;
});
on("scan_done", async (s) => {
  S.scan.running = false;
  S.scan.summary = s;
  invalidateScanViews();
  toast("ok", `${s.cancelled ? "Stopped" : "Scan done"}: ${fmt(s.size)} in ${num(s.files)} files (${Math.round(s.elapsed)}s).`);
  await openNode(null);
  if (S.clean.cats.length && !S.clean.cleaning) startMeasure();
});
on("scan_error", (m) => { S.scan.running = false; toast("bad", `Scan failed: ${m}`); renderMap(); });

function invalidateScanViews() {
  S.files.rows = null; S.files.checked.clear();
  S.dup.groups = null; S.dup.checked.clear();
  S.dev.rows = null; S.dev.checked.clear();
  S.map.checked.clear();
}

// ================================================================ DISK MAP: view
async function openNode(id) {
  const d = await call("children", id || null, 2);
  S.map.data = d;
  S.map.focus = null;
  if (d) S.scan.summary = d.summary;
  if (S.page === "map") renderMap();
}
const reloadMapNode = () => openNode(S.map.data ? S.map.data.node.id : null);

function renderMap() {
  renderScanbar();
  const body = $("#map-body");
  const d = S.map.data;
  if (!d) {
    body.innerHTML = S.scan.running ? "" : `<div class="card empty" style="margin-top:14px"><div class="em-ico">${icon("grid")}</div>
      <h3>See what's using your disk</h3><p>Pick a drive above and press Scan. A whole drive usually takes under a minute. Then click any block to look inside it.</p>
      <button class="btn primary" data-act="start-scan">${icon("play")}Scan drive ${esc(driveName(S.scan.target || S.info.systemDrive))}</button></div>`;
    renderSelbar();
    return;
  }
  const s = d.summary;
  const hidden = s.isDriveRoot && s.hidden > GB
    ? `<span>${icon("info").replace("<svg", '<svg style="width:14px;height:14px;vertical-align:-2px;margin-right:4px"')}<b>${fmt(s.hidden)}</b> not visible to the scan (restore points, system files${S.info.admin ? "" : ", folders that need admin"}). <button class="link" data-act="go" data-page="system">See System Space</button></span>` : "";
  body.innerHTML = `
    <div class="map-summary"><span>Found <b>${fmt(s.size)}</b> in <b>${num(s.files)}</b> files and <b>${num(s.folders)}</b> folders</span>
      ${s.errors ? `<span><b style="color:var(--dont)">${num(s.errors)}</b> folders could not be read${S.info.admin ? "" : " (restart as admin to include them)"}</span>` : ""}
      ${s.cloud ? `<span>${fmt(s.cloud)} of OneDrive online-only files not counted</span>` : ""}${hidden}</div>
    <div class="map-layout">
      <div class="map-main">
        <div class="card">
          <div class="map-toolbar">
            <button class="btn icon sm" data-act="map-up" title="Up one folder" ${d.crumbs.length > 1 ? "" : "disabled"}>${icon("up")}</button>
            <div class="crumbs">${d.crumbs.map((c, i) => `${i ? icon("chevron") : ""}<button data-act="map-open" data-id="${c.id}" title="${esc(c.name)}">${esc(c.name)}</button>`).join("")}</div>
            <div class="grow"></div>
            <div class="legend"><span><i style="background:var(--tile-safe)"></i>Safe</span><span><i style="background:var(--tile-caution)"></i>Caution</span><span><i style="background:var(--tile-dont)"></i>Don't delete</span><span><i style="background:var(--tile-unknown)"></i>Check first</span><span><i style="background:var(--tile-protected)"></i>Protected</span></div>
          </div>
          <div class="treemap-wrap"><div class="treemap" id="treemap"></div></div>
        </div>
        <div class="card"><div class="table-wrap" id="map-table"></div></div>
      </div>
      <div class="card details" id="details"></div>
    </div>`;
  drawTreemap();
  renderMapTable();
  renderDetails();
  renderSelbar();
}

A["map-open"] = (t) => openNode(+t.dataset.id);
A["map-up"] = () => { const c = S.map.data.crumbs; if (c.length > 1) openNode(c[c.length - 2].id); };

// ---- treemap
function squarify(items, x, y, w, h) {
  const total = items.reduce((a, b) => a + b.size, 0);
  if (!total || w <= 1 || h <= 1) return [];
  const scale = (w * h) / total;
  const nodes = items.map((it) => ({ it, a: it.size * scale }));
  const out = [];
  let rx = x, ry = y, rw = w, rh = h, row = [];
  const worst = (r, len) => {
    let s = 0, mx = 0, mn = Infinity;
    for (const n of r) { s += n.a; mx = Math.max(mx, n.a); mn = Math.min(mn, n.a); }
    const s2 = s * s, l2 = len * len;
    return Math.max((l2 * mx) / s2, s2 / (l2 * mn));
  };
  const lay = (r) => {
    const s = r.reduce((a, b) => a + b.a, 0);
    if (rw >= rh) {
      const cw = s / rh; let cy = ry;
      for (const n of r) { const ch = n.a / cw; out.push({ it: n.it, x: rx, y: cy, w: cw, h: ch }); cy += ch; }
      rx += cw; rw -= cw;
    } else {
      const ch = s / rw; let cx = rx;
      for (const n of r) { const cw = n.a / ch; out.push({ it: n.it, x: cx, y: ry, w: cw, h: ch }); cx += cw; }
      ry += ch; rh -= ch;
    }
  };
  let i = 0;
  while (i < nodes.length) {
    const len = Math.min(rw, rh);
    if (!row.length || worst([...row, nodes[i]], len) <= worst(row, len)) { row.push(nodes[i]); i++; }
    else { lay(row); row = []; }
  }
  if (row.length) lay(row);
  return out;
}
const TILE = { Safe: "var(--tile-safe)", Caution: "var(--tile-caution)", Dont: "var(--tile-dont)", Unknown: "var(--tile-unknown)" };
const tileColor = (it) => (it.kind === "other" ? "var(--tile-other)" : it.advice && it.advice.container ? "var(--tile-protected)"
  : TILE[levelCls(it.advice && it.advice.level)] || "var(--tile-unknown)");

let treemapItems = [];
function drawTreemap() {
  const el = $("#treemap");
  if (!el || !S.map.data) return;
  const W = el.clientWidth, H = el.clientHeight;
  const items = S.map.data.items.filter((i) => i.size > 0).slice(0, 80);
  treemapItems = [];
  let html = "";
  const add = (it, r, cls, color, depth) => {
    const idx = treemapItems.push(it) - 1;
    const big = r.w > 64 && r.h > 34;
    const sel = S.map.focus && S.map.focus.path === it.path && depth === 0 ? " sel" : "";
    const label = big ? `<div class="lbl">${esc(it.name)}<small>${fmt(it.size)}</small></div>` : r.w > 44 && r.h > 18 ? `<div class="lbl">${esc(it.name)}</div>` : "";
    html += `<div class="tile ${cls}${sel}" data-ti="${idx}" style="left:${r.x.toFixed(1)}px;top:${r.y.toFixed(1)}px;width:${Math.max(0, r.w).toFixed(1)}px;height:${Math.max(0, r.h).toFixed(1)}px;background:${color}">${label}</div>`;
  };
  for (const r of squarify(items, 0, 0, W, H)) {
    const it = r.it, color = tileColor(it);
    const kids = (it.kids || []).filter((k) => k.size > 0);
    if (kids.length && r.w > 90 && r.h > 70) {
      add(it, r, "group", color, 0);
      const inner = squarify(kids, r.x + 3, r.y + 34, r.w - 6, r.h - 37);
      for (const k of inner) {
        k.it._parent = it;
        add(k.it, k, "kid", `color-mix(in srgb, ${color} 78%, ${k.it.kind === "file" ? "#000" : "#fff"} 22%)`, 1);
      }
    } else add(it, r, it.kind === "other" ? "other" : "", color, 0);
  }
  el.innerHTML = html || `<div class="empty" style="padding:40px">This folder is empty.</div>`;
}

const tip = () => $("#tooltip");
document.addEventListener("mousemove", (e) => {
  const t = e.target.closest && e.target.closest(".tile");
  if (!t) { tip().classList.add("hidden"); return; }
  const it = treemapItems[+t.dataset.ti];
  if (!it) return;
  const p = it._parent;
  tip().innerHTML = `<b>${esc(it.name)}</b><div class="num">${fmt(it.size)}${it.kind === "dir" ? ` · ${num(it.files)} files` : ""}</div>
    ${it.advice && it.advice.label ? `<div style="margin-top:6px">${pill(it.advice)}</div><div class="muted" style="margin-top:4px">${esc(it.advice.what)}</div>` : p ? `<div class="muted" style="margin-top:4px">In ${esc(p.name)}</div>` : ""}
    <div class="faint" style="margin-top:6px">${it.kind === "dir" || (p && it.kind !== "other") ? "Click to open" : it.kind === "file" ? "Click for details" : ""}</div>`;
  const tt = tip();
  tt.classList.remove("hidden");
  const x = Math.min(e.clientX + 16, innerWidth - tt.offsetWidth - 12);
  const y = Math.min(e.clientY + 16, innerHeight - tt.offsetHeight - 12);
  tt.style.left = `${x}px`; tt.style.top = `${y}px`;
});
document.addEventListener("click", (e) => {
  const t = e.target.closest(".tile");
  if (!t) return;
  const it = treemapItems[+t.dataset.ti];
  if (!it) return;
  if ((it.kind === "dir") && it.id) openNode(it.id);
  else if (it._parent && it._parent.id) openNode(it._parent.id);
  else { S.map.focus = it; drawTreemap(); renderMapTable(); renderDetails(); }
});
new ResizeObserver(() => { if (S.page === "map") drawTreemap(); }).observe(document.body);

// ---- table
function sortRows(rows, sort, keyFn) {
  const k = sort.key, d = sort.dir;
  return [...rows].sort((a, b) => {
    const va = keyFn ? keyFn(a, k) : a[k], vb = keyFn ? keyFn(b, k) : b[k];
    if (typeof va === "string") return d * va.localeCompare(vb);
    return d * ((va || 0) - (vb || 0));
  });
}
const th = (label, key, sort, act, cls = "") =>
  `<th class="${cls} sortable ${sort.key === key ? "sorted" : ""}" data-act="${act}" data-key="${key}">${label}${sort.key === key ? (sort.dir < 0 ? " ↓" : " ↑") : ""}</th>`;
function toggleSort(sort, key) {
  if (sort.key === key) sort.dir = -sort.dir; else { sort.key = key; sort.dir = key === "name" ? 1 : -1; }
}

function renderMapTable() {
  const el = $("#map-table");
  if (!el) return;
  const d = S.map.data, M = S.map;
  const rows = sortRows(d.items, M.sort, (r, k) => (k === "name" ? r.name.toLowerCase() : k === "items" ? r.files || 0 : r[k]));
  const sel = rows.filter((r) => r.kind !== "other");
  const allOn = sel.length && sel.every((r) => M.checked.has(r.path));
  const someOn = sel.some((r) => M.checked.has(r.path));
  const max = Math.max(1, ...d.items.map((r) => r.size));
  el.innerHTML = `<table class="table"><thead><tr>
      <th class="c-check">${check(allOn, "map-check-all", someOn && !allOn ? 'data-ind="1"' : "")}</th>
      ${th("Name", "name", M.sort, "map-sort")}${th("Size", "size", M.sort, "map-sort", "c-size")}
      <th class="c-pct">Share</th><th class="c-safe">Safe to delete?</th>${th("Files", "items", M.sort, "map-sort", "c-items")}${th("Modified", "mtime", M.sort, "map-sort", "c-date")}</tr></thead>
    <tbody>${rows.map((r, i) => {
      const isDir = r.kind === "dir";
      const ic = isDir ? "folder" : r.kind === "link" ? "link" : r.kind === "other" ? "files" : TYPE_ICON[r.type] || "file";
      const focus = M.focus && M.focus.path === r.path && M.focus.kind === r.kind;
      return `<tr class="${focus ? "focus" : ""} ${M.checked.has(r.path) ? "checked" : ""}" data-act="map-focus" data-i="${d.items.indexOf(r)}">
        <td>${r.kind === "other" ? "" : check(M.checked.has(r.path), "map-check", `data-i="${d.items.indexOf(r)}"`)}</td>
        <td><div class="name-cell"><div class="ico ${isDir ? "dir" : r.type || ""}">${icon(ic)}</div><div class="txt">
          <div class="nm ${isDir ? "navigable" : ""}" ${isDir ? `data-act="map-open" data-id="${r.id}"` : ""}>${esc(r.name)}</div>
          ${r.denied ? `<div class="denied">No access${S.info.admin ? "" : ": restart as admin"}</div>` : r.kind === "link" ? `<div class="sub">Link to another folder (not counted)</div>` : ""}</div></div></td>
        <td><div class="size-cell"><b class="num">${fmt(r.size)}</b><div class="mini"><i style="width:${((r.size / max) * 100).toFixed(1)}%"></i></div></div></td>
        <td class="c-pct num muted">${(r.pct * 100).toFixed(1)}%</td>
        <td>${pill(r.advice)}</td>
        <td class="c-items num muted">${isDir ? num(r.files) : ""}</td>
        <td class="muted" title="${esc(dateStr(r.mtime))}">${isDir ? ago(r.mtime) : ""}</td></tr>`;
    }).join("")}</tbody></table>`;
  const ind = $("[data-ind]", el);
  if (ind) ind.indeterminate = true;
}
A["map-sort"] = (t) => { toggleSort(S.map.sort, t.dataset.key); renderMapTable(); };
let lastRowClick = { path: null, t: 0 };
A["map-focus"] = (t, e) => {
  if (e.target.closest("[data-act='map-open']") || e.target.closest(".check")) return;
  const r = S.map.data.items[+t.dataset.i];
  const now = Date.now();
  if (lastRowClick.path === r.path && now - lastRowClick.t < 450 && r.kind === "dir" && r.id) {
    lastRowClick = { path: null, t: 0 };
    openNode(r.id);
    return;
  }
  lastRowClick = { path: r.path, t: now };
  if (S.map.focus && S.map.focus.path === r.path && S.map.focus.kind === r.kind) return;
  S.map.focus = r;
  drawTreemap(); renderMapTable(); renderDetails();
};
A["map-check"] = (t) => {
  const r = S.map.data.items[+t.dataset.i];
  if (t.checked) S.map.checked.set(r.path, r.size); else S.map.checked.delete(r.path);
  renderMapTable(); renderSelbar();
};
A["map-check-all"] = (t) => {
  for (const r of S.map.data.items) {
    if (r.kind === "other") continue;
    if (t.checked) S.map.checked.set(r.path, r.size); else S.map.checked.delete(r.path);
  }
  renderMapTable(); renderSelbar();
};

function renderDetails() {
  const el = $("#details");
  if (!el) return;
  const d = S.map.data;
  const f = S.map.focus;
  const it = f || d.node;
  const isRoot = !f && d.crumbs.length === 1;
  const isDir = it.kind === "dir" || (!f);
  const ic = isDir ? "folder" : it.kind === "other" ? "files" : it.kind === "link" ? "link" : TYPE_ICON[it.type] || "file";
  const adv = it.advice || {};
  const canDelete = f && f.kind !== "other";
  el.innerHTML = `
    <div class="row-flex" style="gap:12px"><div class="d-ico name-cell"><div class="ico ${isDir ? "dir" : it.type || ""}" style="width:46px;height:46px;border-radius:12px">${icon(ic)}</div></div>
      <div style="min-width:0"><h3>${esc(it.name)}</h3>${pill(adv)}</div></div>
    <div class="d-path">${esc(it.path)}</div>
    <div class="d-size num">${fmt(it.size)}</div>
    ${isDir && it.kind !== "other" ? `<div class="stats"><div><b class="num">${num(it.files)}</b><span>files</span></div><div><b class="num">${num(it.folders)}</b><span>folders</span></div></div>` : ""}
    ${adv.what ? `<div><div class="d-k">What it is</div><div class="d-v">${esc(adv.what)}</div></div>` : ""}
    ${adv.happens ? `<div><div class="d-k">${isRoot ? "Tip" : "If you delete it"}</div><div class="d-v">${esc(adv.happens)}</div></div>` : ""}
    <div class="d-actions">
      <button class="btn sm" data-act="open-path" data-path="${esc(it.path)}">${icon("open")}Open</button>
      <button class="btn sm" data-act="copy-path" data-path="${esc(it.path)}">${icon("copy")}Copy path</button>
      ${it.kind !== "other" && !isRoot ? (S.sec.scanning === it.path ? `<button class="btn sm full" data-act="def-stop"><span class="spinner"></span>Defender is scanning… Stop</button>`
        : `<button class="btn sm full" data-act="def-scan" data-path="${esc(it.path)}" ${S.sec.scanning ? "disabled" : ""}>${icon("shield")}Scan with Defender</button>`) : ""}
      ${it.kind !== "other" && !isRoot ? `<button class="btn sm full" data-act="ask-ai" data-src="map" data-i="0" title="Copy a ready-made question to ask an AI what this is and whether it's safe to delete">${icon("ask")}Copy question for AI</button>` : ""}
      ${f && f.kind === "dir" && f.id ? `<button class="btn sm full" data-act="map-open" data-id="${f.id}">${icon("grid")}Look inside</button>` : ""}
      ${canDelete ? `<button class="btn sm" data-act="del-focus">${icon("recycle")}Recycle</button>
      <button class="btn sm danger" data-act="del-focus" data-perm="1">${icon("trash")}Delete</button>` : ""}
    </div>
    ${!f ? `<div class="faint" style="font-size:12.5px">Click a block or a row to see what it is and whether it's safe to delete.</div>` : ""}`;
}
A["del-focus"] = (t) => {
  const f = S.map.focus;
  if (f) deleteItems([{ path: f.path, size: f.size }], !!t.dataset.perm);
};

// ================================================================ selection bar & deleting
function currentSel() {
  if (S.page === "map") return S.map.checked;
  if (S.page === "files") return S.files.tab === "big" ? S.files.checked : S.files.tab === "dup" ? S.dup.checked : S.dev.checked;
  return null;
}
function renderSelbar() {
  const sel = currentSel();
  const bar = $("#selbar");
  if (!sel || !sel.size) { bar.classList.remove("show"); return; }
  let total = 0;
  for (const v of sel.values()) total += v;
  bar.innerHTML = `<div class="what">${num(sel.size)} selected <span>· ${fmt(total)}</span></div>
    <button class="btn" data-act="sel-recycle">${icon("recycle")}Move to Recycle Bin</button>
    <button class="btn danger-solid" data-act="sel-delete">${icon("trash")}Delete permanently</button>
    <button class="btn ghost icon" data-act="sel-clear" title="Clear selection">${icon("x")}</button>`;
  bar.classList.add("show");
}
A["sel-clear"] = () => { const s = currentSel(); if (s) s.clear(); rerenderCurrent(); };
A["sel-recycle"] = () => deleteSelection(false);
A["sel-delete"] = () => deleteSelection(true);

function deleteSelection(permanent) {
  const sel = currentSel();
  if (!sel || !sel.size) return;
  if (S.page === "files" && S.files.tab === "dup") {
    for (const g of S.dup.groups || []) {
      if (g.files.every((f) => sel.has(f.path))) {
        modal({ icon: "alert", tone: "warn", title: "Keep at least one copy", text: `Every copy of <b>${esc(g.files[0].name)}</b> is selected. Untick one so you keep a copy.`, buttons: [{ label: "OK", cls: "primary", value: true }] });
        return;
      }
    }
  }
  deleteItems([...sel].map(([path, size]) => ({ path, size })), permanent);
}

async function deleteItems(items, permanent) {
  if (!items.length) return;
  const preview = await call("preview_delete", items.map((i) => i.path));
  const sizes = new Map(items.map((i) => [i.path, i.size]));
  const blocked = preview.filter((p) => p.blocked);
  const allowed = preview.filter((p) => !p.blocked);
  const dont = allowed.filter((p) => p.advice.level === "Don't delete");
  const warn = allowed.filter((p) => p.warn || p.advice.level === "Caution" || p.advice.level === "Check first");
  const total = allowed.reduce((a, p) => a + (sizes.get(p.path) || 0), 0);
  if (!allowed.length) {
    modal({ icon: "shield", tone: "danger", title: "These are protected", text: "Disk Cleaner never deletes these, so Windows and your programs keep working.",
      body: `<div class="m-list">${blocked.map((p) => `<div class="m-item blocked"><div class="p">${esc(p.path)}</div><div class="h">${esc(p.reason)}</div></div>`).join("")}</div>`,
      buttons: [{ label: "OK", cls: "primary", value: true }] });
    return;
  }
  const list = [...allowed, ...blocked].slice(0, 60).map((p) => `<div class="m-item ${p.blocked ? "blocked" : ""}">
      <div class="p">${esc(p.path)}</div><div class="row-flex">${p.blocked ? `<span class="pill Dont">Protected</span>` : pill(p.advice)}<b class="num">${fmt(sizes.get(p.path))}</b></div>
      <div class="h">${p.blocked ? `Won't be deleted: ${esc(p.reason)}.` : esc(p.advice.happens)}</div></div>`).join("");
  const more = preview.length > 60 ? `<div class="faint" style="margin-top:6px">…and ${preview.length - 60} more</div>` : "";
  const needAck = dont.length > 0 || (permanent && total > 10 * GB);
  const ack = needAck ? `<label class="m-check"><span class="check"><input type="checkbox" id="m-ack"><span></span></span><span>${dont.length
    ? `I understand that ${dont.length} item${dont.length > 1 ? "s are" : " is"} marked <b>Don't delete</b> and something may stop working.`
    : `I understand that ${fmt(total)} is deleted permanently and can't be restored.`}</span></label>` : "";
  const tone = permanent || dont.length ? "danger" : warn.length ? "warn" : "";
  const ok = await modal({
    icon: permanent ? "trash" : "recycle", tone,
    title: permanent ? `Delete ${fmt(total)} permanently?` : `Move ${fmt(total)} to the Recycle Bin?`,
    text: permanent ? "This can't be undone. The items do not go to the Recycle Bin."
      : "You can restore them from the Recycle Bin. The space is freed when you empty it.",
    body: `<div class="m-list">${list}</div>${more}${ack}`,
    foot: warn.length && !dont.length ? `${warn.length} item${warn.length > 1 ? "s need" : " needs"} a look: check the notes above.` : "",
    buttons: [{ label: "Cancel", value: false },
      { label: permanent ? "Delete permanently" : "Move to Recycle Bin", cls: permanent || dont.length ? "danger-solid" : "primary", icon: permanent ? "trash" : "recycle", value: true, disabled: needAck }],
    onRender: (root) => {
      const a = $("#m-ack", root);
      if (a) a.addEventListener("change", () => { $$("[data-modal]", root).pop().disabled = !a.checked; });
    },
  });
  if (!ok) return;
  modal({ icon: permanent ? "trash" : "recycle", title: permanent ? "Deleting…" : "Moving to the Recycle Bin…", text: `<span id="del-prog">Starting…</span>`, body: `<div class="bar indeterminate"><i></i></div>` });
  let r;
  try {
    r = await call("delete", allowed.map((p) => ({ path: p.path, size: sizes.get(p.path) || 0 })), permanent);
  } finally { closeModal(null); }
  if (r.error) { toast("bad", r.error); return; }
  for (const m of [S.map.checked, S.files.checked, S.dup.checked, S.dev.checked]) for (const p of r.deleted) m.delete(p);
  if (r.deleted.length) {
    toast("ok", permanent ? `Freed ${fmt(r.freed)}.` : `Moved ${fmt(r.freed)} to the Recycle Bin. Empty it in Smart Clean to free the space.`, 6000);
  }
  if (r.failed.length) {
    modal({ icon: "alert", tone: "warn", title: `${r.failed.length} item${r.failed.length > 1 ? "s" : ""} could not be deleted`,
      text: "They may be open in another app, or need admin rights.",
      body: `<div class="m-list">${r.failed.map((f) => `<div class="m-item"><div class="p">${esc(f.path)}</div><div class="h">${esc(f.message)}${f.detail ? `<br>${esc(f.detail)}` : ""}</div></div>`).join("")}</div>`,
      buttons: [{ label: "OK", cls: "primary", value: true }] });
  }
  await afterDelete(new Set(r.deleted));
}

async function afterDelete(deleted) {
  refreshDrives();
  const gone = (p) => [...deleted].some((d) => p === d || p.toLowerCase().startsWith(d.toLowerCase().replace(/\\$/, "") + "\\"));
  if (S.dup.groups) {
    S.dup.groups = S.dup.groups.map((g) => ({ ...g, files: g.files.filter((f) => !gone(f.path)) })).filter((g) => g.files.length > 1);
    S.dup.groups.forEach((g) => { g.wasted = g.size * (g.files.length - 1); });
  }
  if (S.files.rows) S.files.rows = S.files.rows.filter((f) => !gone(f.path));
  if (S.dev.rows) S.dev.rows = S.dev.rows.filter((f) => !gone(f.path));
  if (S.sec.files) { S.sec.files = S.sec.files.filter((f) => !gone(f.path)); if (S.page === "security") renderSecurity(); }
  if (S.map.focus && gone(S.map.focus.path)) S.map.focus = null;
  if (S.map.data) {
    const d = await call("children", S.map.data.node.id, 2);
    S.map.data = d; if (d) S.scan.summary = d.summary;
  }
  rerenderCurrent();
  if (S.clean.cats.some((c) => c.key === "recycle")) startMeasure();
}

function rerenderCurrent() {
  if (S.page === "map") renderMap();
  else if (S.page === "files") renderFiles();
  renderSelbar();
}

// ================================================================ FILES
const TYPE_CHIPS = ["video", "archive", "installer", "diskimage", "document", "image", "audio", "data", "other"];
const SIZES = [[10 * MB, "10 MB"], [50 * MB, "50 MB"], [100 * MB, "100 MB"], [500 * MB, "500 MB"], [GB, "1 GB"]];
const AGES = [[0, "Any time"], [90, "3 months"], [180, "6 months"], [365, "1 year"], [730, "2 years"]];

function needScan(what) {
  return `<div class="card empty"><div class="em-ico">${icon("grid")}</div><h3>Scan a drive first</h3>
    <p>${what} come from a Disk Map scan. It usually takes under a minute.</p>
    <button class="btn primary" data-act="start-scan">${icon("play")}Scan drive ${esc(driveName(S.scan.target || S.info.systemDrive))}</button></div>`;
}

function renderFiles() {
  $$("#files-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === S.files.tab));
  const body = $("#files-body");
  if (S.scan.running) {
    body.innerHTML = `<div class="card empty"><div class="spinner lg" style="margin:0 auto 16px"></div><h3>Scanning…</h3><p>Results appear here when the scan is done.</p><button class="btn" data-act="go" data-page="map">Watch progress</button></div>`;
    return;
  }
  if (!S.scan.summary) {
    body.innerHTML = needScan(S.files.tab === "big" ? "Big and old files" : S.files.tab === "dup" ? "Duplicates" : "Project folders");
    renderSelbar();
    return;
  }
  if (S.files.tab === "big") renderBig();
  else if (S.files.tab === "dup") renderDup();
  else renderDev();
  renderSelbar();
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("#files-tabs button");
  if (!b) return;
  S.files.tab = b.dataset.tab;
  renderFiles();
});

// ---- big & old
let queryTimer = null;
async function queryFiles() {
  S.files.loading = true;
  const F = S.files;
  const rows = await call("query_files", F.minSize, F.age, [...F.types], F.text);
  F.rows = rows || [];
  F.loading = false;
  if (S.page === "files" && F.tab === "big") renderBigList();
}
function renderBig() {
  const F = S.files;
  $("#files-body").innerHTML = `<div class="card filters">
      <div class="line"><label class="lbl">Bigger than</label><div class="seg">${SIZES.map(([v, l]) => `<button class="${F.minSize === v ? "on" : ""}" data-act="f-size" data-v="${v}">${l}</button>`).join("")}</div>
        <div class="grow"></div><div class="search">${icon("search")}<input class="input" id="f-text" placeholder="Search name or folder" value="${esc(F.text)}"></div></div>
      <div class="line"><label class="lbl">Not changed in</label><div class="seg">${AGES.map(([v, l]) => `<button class="${F.age === v ? "on" : ""}" data-act="f-age" data-v="${v}">${l}</button>`).join("")}</div></div>
      <div class="line"><label class="lbl">Type</label><div class="chips">${TYPE_CHIPS.map((t) => `<button class="chip ${F.types.has(t) ? "on" : ""}" data-act="f-type" data-v="${t}">${icon(TYPE_ICON[t]).replace("<svg", '<svg style="width:13px;height:13px"')}${TYPE_NAME[t]}</button>`).join("")}
        ${F.types.size ? `<button class="link" data-act="f-type-clear" style="margin-left:6px">Clear</button>` : ""}</div></div>
    </div><div id="big-list"></div>`;
  $("#f-text").addEventListener("input", (e) => {
    F.text = e.target.value;
    clearTimeout(queryTimer);
    queryTimer = setTimeout(queryFiles, 250);
  });
  if (F.rows == null) { $("#big-list").innerHTML = `<div class="empty"><div class="spinner lg" style="margin:auto"></div></div>`; queryFiles(); }
  else renderBigList();
}
A["f-size"] = (t) => { S.files.minSize = +t.dataset.v; renderBig(); queryFiles(); };
A["f-age"] = (t) => { S.files.age = +t.dataset.v; renderBig(); queryFiles(); };
A["f-type"] = (t) => { const s = S.files.types; s.has(t.dataset.v) ? s.delete(t.dataset.v) : s.add(t.dataset.v); renderBig(); queryFiles(); };
A["f-type-clear"] = () => { S.files.types.clear(); renderBig(); queryFiles(); };

function renderBigList() {
  const el = $("#big-list");
  if (!el) return;
  const F = S.files;
  const rows = sortRows(F.rows, F.sort, (r, k) => (k === "name" ? r.name.toLowerCase() : r[k]));
  const total = rows.reduce((a, r) => a + r.size, 0);
  if (!rows.length) {
    el.innerHTML = `<div class="card empty" style="margin-top:14px"><div class="em-ico">${icon("search")}</div><h3>No files match</h3><p>Try a smaller size or a shorter time.</p></div>`;
    return;
  }
  const allOn = rows.every((r) => F.checked.has(r.path));
  const shown = rows.slice(0, 500);
  el.innerHTML = `<div class="list-head"><span class="total">${num(rows.length)} file${rows.length > 1 ? "s" : ""} · ${fmt(total)}</span>
      <span class="faint">${rows.length > 500 ? "Showing the 500 largest." : "System and program files are left out."}</span></div>
    <div class="card"><div class="table-wrap"><table class="table"><thead><tr>
      <th class="c-check">${check(allOn, "big-check-all")}</th>${th("Name", "name", F.sort, "big-sort")}
      <th class="c-type">Type</th>${th("Size", "size", F.sort, "big-sort", "c-size")}${th("Modified", "mtime", F.sort, "big-sort", "c-date")}
      <th class="c-safe">Safe to delete?</th><th class="c-act"></th></tr></thead><tbody>
      ${shown.map((r, i) => `<tr class="${F.checked.has(r.path) ? "checked" : ""}" data-act="big-row" data-i="${i}">
        <td>${check(F.checked.has(r.path), "big-check", `data-i="${i}"`)}</td>
        <td><div class="name-cell"><div class="ico ${r.type}">${icon(TYPE_ICON[r.type])}</div><div class="txt"><div class="nm" title="${esc(r.path)}">${esc(r.name)}</div><div class="sub" title="${esc(r.folder)}">${esc(r.folder)}</div></div></div></td>
        <td class="muted">${TYPE_NAME[r.type]}</td>
        <td><b class="num">${fmt(r.size)}</b></td>
        <td class="muted" title="${esc(dateStr(r.mtime))}">${ago(r.mtime)}</td>
        <td>${pill(r.advice)}</td>
        <td class="c-act">${askBtn("big", i)}<button class="btn icon sm ghost row-act" data-act="open-path" data-path="${esc(r.path)}" title="Show in Explorer">${icon("open")}</button></td></tr>`).join("")}
    </tbody></table></div></div>`;
  F._shown = shown;
}
A["big-sort"] = (t) => { toggleSort(S.files.sort, t.dataset.key); renderBigList(); };
A["big-check"] = (t) => { const r = S.files._shown[+t.dataset.i]; t.checked ? S.files.checked.set(r.path, r.size) : S.files.checked.delete(r.path); renderBigList(); renderSelbar(); };
A["big-row"] = (t, e) => {
  if (e.target.closest(".check") || e.target.closest("button")) return;
  const r = S.files._shown[+t.dataset.i];
  S.files.checked.has(r.path) ? S.files.checked.delete(r.path) : S.files.checked.set(r.path, r.size);
  renderBigList(); renderSelbar();
};
A["big-check-all"] = (t) => { for (const r of S.files._shown) t.checked ? S.files.checked.set(r.path, r.size) : S.files.checked.delete(r.path); renderBigList(); renderSelbar(); };

// ---- duplicates
function renderDup() {
  const D = S.dup;
  const body = $("#files-body");
  if (D.running) {
    const p = D.progress || { done: 0, total: 0 };
    body.innerHTML = `<div class="card card-pad"><div class="row-flex" style="margin-bottom:12px"><span class="spinner"></span><b>Comparing files…</b>
      <span class="muted num" id="dup-prog">${num(p.done)} of ${num(p.total)} candidates</span><div class="grow"></div><button class="btn sm" data-act="dup-cancel">Stop</button></div>
      <div class="bar"><i id="dup-bar" style="width:${p.total ? (p.done / p.total) * 100 : 3}%"></i></div></div>`;
    return;
  }
  if (!D.groups) {
    body.innerHTML = `<div class="card empty"><div class="em-ico">${icon("copy")}</div><h3>Find duplicate files</h3>
      <p>Finds your videos, photos, music, documents, archives, installers and disk images that are exact copies of each other (same content, not just the same name). App, program and project folders are left out, because their copies are needed.</p>
      <button class="btn primary" data-act="dup-start">${icon("search")}Find duplicates</button></div>`;
    return;
  }
  if (!D.groups.length) {
    body.innerHTML = `<div class="card empty"><div class="em-ico">${icon("check")}</div><h3>No duplicates found</h3><p>None of your own files of 1 MB or more are exact copies of each other.</p>
      <button class="btn" data-act="dup-start">${icon("refresh")}Look again</button></div>`;
    return;
  }
  const wasted = D.groups.reduce((a, g) => a + g.wasted, 0);
  const shown = D.groups.slice(0, 300);
  body.innerHTML = `<div class="list-head"><span class="total">${num(D.groups.length)} sets of duplicates · ${fmt(wasted)} in extra copies</span><div class="grow"></div>
      <button class="btn sm" data-act="dup-auto">${icon("check")}Select extra copies (keep the oldest)</button>
      <button class="btn sm ghost" data-act="dup-start">${icon("refresh")}Look again</button></div>
    ${shown.map((g, gi) => `<div class="card dup-group"><div class="dup-head"><div class="name-cell grow"><div class="ico ${g.files[0].type}">${icon(TYPE_ICON[g.files[0].type])}</div><div class="nm">${esc(g.files[0].name)}</div></div>
        <span class="muted">${g.files.length} copies · ${fmt(g.size)} each</span><b class="num">${fmt(g.wasted)} extra</b></div>
      ${g.files.map((f, fi) => `<div class="dup-row">${check(D.checked.has(f.path), "dup-check", `data-g="${gi}" data-f="${fi}"`)}
        <div class="p" title="${esc(f.path)}"><bdi>${esc(f.path)}</bdi></div><span class="muted" title="${esc(dateStr(f.mtime))}">${ago(f.mtime)}</span>
        <span>${fi === 0 ? `<span class="badge accent">Oldest</span>` : ""}</span>
        <span class="row-flex" style="gap:2px">${askBtn("dup", gi, `data-f="${fi}"`)}<button class="btn icon sm ghost" data-act="open-path" data-path="${esc(f.path)}" title="Show in Explorer">${icon("open")}</button></span></div>`).join("")}</div>`).join("")}
    ${D.groups.length > 300 ? `<div class="faint">Showing the 300 sets that waste the most space.</div>` : ""}`;
  D._shown = shown;
}
A["dup-start"] = async () => { S.dup.running = true; S.dup.progress = null; S.dup.checked.clear(); renderDup(); renderSelbar(); await call("find_duplicates"); };
A["dup-cancel"] = () => { call("cancel_duplicates"); S.dup.running = false; renderDup(); };
on("dup_progress", (p) => {
  S.dup.progress = p;
  const t = $("#dup-prog"), b = $("#dup-bar");
  if (t) t.textContent = `${num(p.done)} of ${num(p.total)} candidates`;
  if (b) b.style.width = `${p.total ? (p.done / p.total) * 100 : 0}%`;
});
on("dup_done", (groups) => { S.dup.running = false; S.dup.groups = groups; if (S.page === "files" && S.files.tab === "dup") renderDup(); });
A["dup-check"] = (t) => {
  const f = S.dup._shown[+t.dataset.g].files[+t.dataset.f];
  const g = S.dup._shown[+t.dataset.g];
  t.checked ? S.dup.checked.set(f.path, g.size) : S.dup.checked.delete(f.path);
  renderSelbar();
};
A["dup-auto"] = () => {
  S.dup.checked.clear();
  for (const g of S.dup.groups) g.files.slice(1).forEach((f) => S.dup.checked.set(f.path, g.size));
  renderDup(); renderSelbar();
};

// ---- project folders
async function renderDev() {
  const V = S.dev;
  const body = $("#files-body");
  if (V.rows == null) {
    body.innerHTML = `<div class="empty"><div class="spinner lg" style="margin:auto"></div></div>`;
    V.rows = (await call("dev_folders")) || [];
    if (!(S.page === "files" && S.files.tab === "dev")) return;
  }
  if (!V.rows.length) {
    body.innerHTML = `<div class="card empty"><div class="em-ico">${icon("code")}</div><h3>No project folders found</h3><p>No node_modules, vendor, build or cache folders over 1 MB were found in the scanned drive.</p></div>`;
    return;
  }
  const rows = sortRows(V.rows, V.sort, (r, k) => (k === "name" ? r.project.toLowerCase() : r[k]));
  const total = rows.reduce((a, r) => a + r.size, 0);
  const cutoff = Date.now() / 1000 - 90 * 86400;
  const unused = rows.filter((r) => r.lastUsed < cutoff);
  const allOn = rows.every((r) => V.checked.has(r.path));
  body.innerHTML = `<div class="banner info" style="margin:0 0 14px">${icon("info")}<div class="grow">These folders hold downloaded packages and build output. Deleting one doesn't touch your code: run <b>npm install</b>, <b>composer install</b> or a build again to get it back.</div></div>
    <div class="list-head"><span class="total">${num(rows.length)} folders · ${fmt(total)}</span>
      <span class="faint">${unused.length} in projects untouched for 3+ months (${fmt(unused.reduce((a, r) => a + r.size, 0))})</span><div class="grow"></div>
      <button class="btn sm" data-act="dev-unused" ${unused.length ? "" : "disabled"}>${icon("check")}Select unused for 3+ months</button></div>
    <div class="card"><div class="table-wrap"><table class="table"><thead><tr>
      <th class="c-check">${check(allOn, "dev-check-all")}</th>${th("Project", "name", V.sort, "dev-sort")}
      ${th("Size", "size", V.sort, "dev-sort", "c-size")}${th("Last worked on", "lastUsed", V.sort, "dev-sort", "c-date")}<th class="c-safe">Safe to delete?</th><th class="c-act"></th></tr></thead><tbody>
      ${rows.map((r, i) => `<tr class="${V.checked.has(r.path) ? "checked" : ""}" data-act="dev-row" data-i="${i}">
        <td>${check(V.checked.has(r.path), "dev-check", `data-i="${i}"`)}</td>
        <td><div class="name-cell"><div class="ico dir">${icon("code")}</div><div class="txt"><div class="nm">${esc(r.name)} <span class="faint" style="font-weight:400">in ${esc(r.project.split("\\").pop())}</span></div><div class="sub" title="${esc(r.path)}">${esc(r.project)}</div></div></div></td>
        <td><b class="num">${fmt(r.size)}</b></td>
        <td class="muted" title="${esc(dateStr(r.lastUsed))}">${ago(r.lastUsed)}</td>
        <td>${pill(r.advice)}</td>
        <td class="c-act">${askBtn("dev", i)}<button class="btn icon sm ghost row-act" data-act="open-path" data-path="${esc(r.path)}" title="Open in Explorer">${icon("open")}</button></td></tr>`).join("")}
    </tbody></table></div></div>`;
  V._shown = rows;
}
A["dev-sort"] = (t) => { toggleSort(S.dev.sort, t.dataset.key); renderDev(); };
A["dev-check"] = (t) => { const r = S.dev._shown[+t.dataset.i]; t.checked ? S.dev.checked.set(r.path, r.size) : S.dev.checked.delete(r.path); renderDev(); renderSelbar(); };
A["dev-row"] = (t, e) => {
  if (e.target.closest(".check") || e.target.closest("button")) return;
  const r = S.dev._shown[+t.dataset.i];
  S.dev.checked.has(r.path) ? S.dev.checked.delete(r.path) : S.dev.checked.set(r.path, r.size);
  renderDev(); renderSelbar();
};
A["dev-check-all"] = (t) => { for (const r of S.dev._shown) t.checked ? S.dev.checked.set(r.path, r.size) : S.dev.checked.delete(r.path); renderDev(); renderSelbar(); };
A["dev-unused"] = () => {
  const cutoff = Date.now() / 1000 - 90 * 86400;
  S.dev.checked.clear();
  for (const r of S.dev.rows) if (r.lastUsed < cutoff) S.dev.checked.set(r.path, r.size);
  renderDev(); renderSelbar();
};

// ================================================================ SYSTEM
const FIX_ICON = { hibernate: "bolt", restore: "history", components: "refresh", winold: "hdd", vhdx: "layers", pagefile: "cpu", storagesense: "gear" };

async function enterSystem() {
  renderSystem();
  if (!S.sys.fixes && !S.sys.loading) {
    S.sys.loading = true;
    renderSystem();
    S.sys.fixes = await call("fixes", false);
    S.sys.loading = false;
    renderSystem();
  }
  if (!S.sys.spaceStarted) { S.sys.spaceStarted = true; call("space_report"); }
}

function renderSystem() {
  $("#sys-admin").innerHTML = S.info.admin ? "" :
    `<div class="banner info" style="margin:0 0 16px">${icon("shield")}<div class="grow">Buttons with a shield ask Windows for admin rights when you click them. Restart as admin to also see the size of restore points and protected folders.</div><button class="btn sm" data-act="restart-admin">Restart as admin</button></div>`;
  const grid = $("#fix-grid");
  if (!S.sys.fixes) {
    grid.innerHTML = [1, 2, 3, 4].map(() => `<div class="card fix"><div class="fix-top"><div class="cat-icon"></div><div class="grow"><span class="skeleton" style="width:160px;height:14px"></span><br><span class="skeleton" style="width:240px;margin-top:8px"></span></div></div><span class="skeleton" style="width:100%"></span><span class="skeleton" style="width:80%"></span></div>`).join("");
  } else {
    grid.innerHTML = S.sys.fixes.map((f) => {
      const running = S.sys.running[f.key];
      const res = S.sys.results[f.key];
      const sizeTxt = f.size ? fmt(f.size) : f.sizeLabel || "—";
      return `<div class="card fix"><div class="fix-top"><div class="cat-icon">${icon(FIX_ICON[f.key] || "gear")}</div>
          <div><h3>${esc(f.title)}</h3>${pill({ level: f.level, label: f.level, what: "" })}${f.state ? ` <span class="badge">${esc(f.state)}</span>` : ""}</div>
          <div class="fix-size"><b class="num">${esc(sizeTxt)}</b>${f.size ? `<span class="faint" style="font-size:12px">${f.key === "pagefile" ? "in use" : "on disk"}</span>` : ""}</div></div>
        <p>${esc(f.explain)}</p>
        ${running ? `<div class="running"><span class="spinner"></span>${esc(running)}… ${f.actions.find((a) => a.label === running && a.long) ? "This can take several minutes." : ""}</div>` : ""}
        ${res ? `<div class="outcome ${res.ok ? "ok" : "bad"}">${icon(res.ok ? "check" : "alert")}${esc(res.action)}: ${res.ok ? "done" : "didn't finish"}</div>
          ${res.output ? `<details ${res.ok ? "" : "open"}><summary>Show details</summary><pre>${esc(res.output)}</pre></details>` : ""}` : ""}
        <div class="acts">${f.actions.map((a) => `<button class="btn sm ${a.primary ? "primary" : ""} ${a.danger && !a.primary ? "danger" : ""}" data-act="run-fix" data-fix="${f.key}" data-a="${a.key}" ${running ? "disabled" : ""}>
          ${a.admin && !S.info.admin ? `<span class="shield">${icon("shield")}</span>` : ""}${esc(a.label)}</button>`).join("")}</div></div>`;
    }).join("");
  }
  renderSpace();
}
A["run-fix"] = async (t) => {
  const f = S.sys.fixes.find((x) => x.key === t.dataset.fix);
  const a = f && f.actions.find((x) => x.key === t.dataset.a);
  if (!a) return;
  if (a.confirm) {
    const ok = await modal({
      icon: a.danger ? "alert" : FIX_ICON[f.key] || "gear", tone: a.danger ? "danger" : "warn", title: a.label,
      text: esc(a.confirm), foot: a.admin && !S.info.admin ? "Windows will ask for admin rights." : "",
      buttons: [{ label: "Cancel", value: false }, { label: a.label, cls: a.danger ? "danger-solid" : "primary", value: true }],
    });
    if (!ok) return;
  }
  S.sys.running[f.key] = a.label;
  delete S.sys.results[f.key];
  renderSystem();
  await call("run_fix", f.key, a.key);
};
on("fix_done", (r) => {
  const f = S.sys.fixes && S.sys.fixes.find((x) => x.key === r.fix);
  const label = S.sys.running[r.fix] || (f && f.actions.find((a) => a.key === r.action) || {}).label || "Action";
  delete S.sys.running[r.fix];
  S.sys.results[r.fix] = { ok: r.ok, output: r.output, action: label };
  S.sys.fixes = r.fixes;
  refreshDrives(r.drives);
  toast(r.ok ? "ok" : "bad", `${label}: ${r.ok ? "done" : "didn't finish. See the details on the card."}`);
  if (S.page === "system") renderSystem();
});

on("space_item", (it) => {
  S.sys.space = S.sys.space.filter((x) => x.key !== it.key).concat([it]);
  if (S.page === "system") renderSpace();
});
on("space_done", () => { S.sys.spaceDone = true; if (S.page === "system") renderSpace(); });

function renderSpace() {
  const el = $("#space-list");
  const items = [...S.sys.space].filter((x) => x.note !== "not found").sort((a, b) => (b.size || 0) - (a.size || 0));
  $("#space-count").textContent = S.sys.spaceDone ? `${items.length} places checked` : "checking…";
  if (!items.length) { el.innerHTML = `<div class="empty" style="padding:30px"><span class="spinner"></span></div>`; return; }
  const max = Math.max(1, ...items.map((x) => x.size || 0));
  el.innerHTML = `<table class="table"><thead><tr><th style="width:40px"></th><th>What</th><th class="c-size">Size</th><th class="c-safe">Safe to delete?</th><th style="width:34%">Details</th></tr></thead><tbody>
    ${items.map((x) => {
      const open = S.sys.open.has(x.key);
      return `<tr class="space-row" data-act="space-toggle" data-key="${x.key}"><td><span class="cat-more ${open ? "open" : ""}">${icon("chevron")}</span></td>
        <td><b style="font-weight:600">${esc(x.title)}</b></td>
        <td><div class="size-cell"><b class="num">${x.size == null ? "?" : fmt(x.size)}</b><div class="mini"><i style="width:${(((x.size || 0) / max) * 100).toFixed(1)}%"></i></div></div></td>
        <td>${pill(x.advice)}</td><td class="muted ellipsis" title="${esc(x.note)}">${esc(x.note)}</td></tr>
        ${open ? `<tr class="space-detail"><td colspan="5"><div class="grid2"><div><div class="k">What it is</div>${esc(x.explain)}</div><div><div class="k">If you delete it</div>${esc(x.advice.happens)}</div></div>
          ${x.paths.length ? `<div style="margin-top:12px"><div class="k">Found at</div>${x.paths.map((p) => `<div><button class="link" data-act="open-path" data-path="${esc(p)}">${esc(p)}</button></div>`).join("")}</div>` : ""}
          ${x.command ? `<div style="margin-top:12px"><div class="k">The safe way to reclaim it</div><pre>${esc(x.command)}</pre></div>` : ""}
          <div class="acts">${x.command ? `<button class="btn sm" data-act="copy-cmd" data-key="${x.key}">${icon("copy")}Copy command</button>` : ""}
            ${x.paths.length && x.canOpen ? `<button class="btn sm" data-act="open-path" data-path="${esc(x.paths[0])}">${icon("open")}Open folder</button>` : ""}
            ${x.paths.length && x.canOpen && S.scan.summary ? `<button class="btn sm" data-act="space-map" data-path="${esc(x.paths[0])}">${icon("grid")}Show in Disk Map</button>` : ""}</div></td></tr>` : ""}`;
    }).join("")}</tbody></table>`;
}
A["space-toggle"] = (t, e) => {
  if (e.target.closest("button") && !e.target.closest(".cat-more")) return;
  const k = t.dataset.key;
  S.sys.open.has(k) ? S.sys.open.delete(k) : S.sys.open.add(k);
  renderSpace();
};
A["copy-cmd"] = (t) => { const x = S.sys.space.find((i) => i.key === t.dataset.key); if (x) copy(x.command, "Command copied"); };
A["space-map"] = async (t) => {
  let p = t.dataset.path;
  if (/\.(vhdx?|vmdk|vdi|img)$/i.test(p)) p = p.replace(/\\[^\\]+$/, "");
  const id = await call("locate", p);
  if (!id) { toast("info", "That folder is not inside the last scan."); return; }
  showPage("map");
  openNode(id);
};

// ================================================================ keyboard
// ================================================================ SECURITY CHECK
// Warning signs, not an antivirus: Microsoft Defender does the malware detection.
const THREAT_STATUS = { 0: "Unknown", 1: "Detected", 2: "Cleaned", 3: "Quarantined", 4: "Removed", 5: "Allowed", 6: "Blocked",
  102: "Quarantine failed", 103: "Removal failed", 104: "Allow failed", 105: "Abandoned", 107: "Block failed" };
const SEVERITY = { 1: "Low", 2: "Moderate", 4: "High", 5: "Severe" };
const SEC_LEVEL = { high: ["Dont", "Warning"], medium: ["Caution", "Check"], low: ["Unknown", "Note"], ok: ["Safe", "Looks fine"] };
const secPill = (lvl) => { const [c, t] = SEC_LEVEL[lvl] || SEC_LEVEL.low; return `<span class="pill ${c}">${t}</span>`; };
const sigText = (r) => ({ Valid: r.signer ? `Signed by ${r.signer}` : "Signed", NotSigned: "Not signed", HashMismatch: "Signature broken",
  NotTrusted: "Signature not trusted", UnknownError: "Signature not trusted" })[r.sigStatus] || "";
const hostOf = (u) => { try { return new URL(u).host; } catch { return u || ""; } };
const cleanRes = (r) => String(r).replace(/^[a-z]+:_/i, "");

function startSecurity() {
  Object.assign(S.sec, { defender: null, files: null, startup: null, startupError: null, started: true });
  renderSecurity();
  call("security_check");
}
function enterSecurity() {
  if (!S.sec.started) startSecurity(); else renderSecurity();
}
on("sec_defender", (d) => { S.sec.defender = d; if (S.page === "security") renderSecurity(); });
on("sec_files", (r) => { S.sec.files = r.items || []; if (S.page === "security") renderSecurity(); });
on("sec_startup", (r) => { S.sec.startup = r.items || []; S.sec.startupError = r.error || null; if (S.page === "security") renderSecurity(); });

async function defenderScan(path) {
  if (S.sec.scanning) { toast("info", "Defender is already scanning. Wait for it to finish, or stop it on the Security Check page."); return; }
  const ok = await call("defender_scan", path || null);
  if (!ok) { toast("info", "Defender is already scanning."); return; }
  S.sec.scanning = path || "quick";
  rerenderSecurityBits();
  toast("info", path ? `Defender is scanning ${path.split("\\").pop()}…` : "Defender quick scan started. This usually takes a few minutes.");
}
function rerenderSecurityBits() {
  if (S.page === "security") renderSecurity();
  if (S.page === "map" && S.map.data) renderDetails();
}
on("defender_scan_done", (r) => {
  const key = r.path || "quick";
  S.sec.scanning = null;
  if (!r.cancelled) S.sec.scanResults[key] = r;
  const what = r.path ? esc(r.path.split("\\").pop()) : "the quick scan";
  if (r.cancelled) toast("info", "Defender scan stopped.");
  else if (r.threats.length) {
    modal({ icon: "alert", tone: "danger", title: `Defender found ${r.threats.length} threat${r.threats.length > 1 ? "s" : ""}`,
      text: `In ${what}. Defender deals with threats the way its settings say, usually by quarantining them. Windows Security shows what it did.`,
      body: `<div class="m-list">${r.threats.map((t) => `<div class="m-item"><div class="p">${esc(t)}</div></div>`).join("")}</div>`,
      buttons: [{ label: "Close", value: false }, { label: "Open Windows Security", cls: "primary", icon: "shield", value: true }] })
      .then((v) => { if (v) call("open_uri", "windowsdefender://threat/"); });
  } else if (!r.ok) {
    modal({ icon: "alert", tone: "warn", title: "Defender couldn't finish the scan",
      text: S.sec.defender && S.sec.defender.status && !S.sec.defender.status.antivirus
        ? "Microsoft Defender isn't the active antivirus on this PC. Scan with the antivirus you use instead." : `Defender stopped with code ${r.code}.`,
      body: r.output ? `<pre class="m-pre">${esc(r.output)}</pre>` : "", buttons: [{ label: "OK", cls: "primary", value: true }] });
  } else toast("ok", r.path ? `Defender found no threats in ${what}.` : "Defender's quick scan found no threats.", 6000);
  rerenderSecurityBits();
});
A["def-scan"] = (t) => defenderScan(t.dataset.path || null);
A["def-stop"] = () => call("cancel_defender_scan");
A["sec-refresh"] = () => startSecurity();
A["sec-open"] = (t) => call("open_uri", t.dataset.uri);
A["sec-recycle"] = (t) => { const r = S.sec.files[+t.dataset.i]; deleteItems([{ path: r.path, size: r.size }], false); };
A["sec-more"] = () => { S.sec.showAll = !S.sec.showAll; renderSecurity(); };

function scanBtn(path, label = "Scan") {
  const busy = S.sec.scanning === path;
  return busy ? `<button class="btn sm" data-act="def-stop" title="Stop the scan"><span class="spinner"></span>Scanning…</button>`
    : `<button class="btn sm" data-act="def-scan" data-path="${esc(path)}" ${S.sec.scanning ? "disabled" : ""} title="Ask Microsoft Defender to scan this">${icon("shield")}${label}</button>`;
}
function scanNote(path) {
  const r = S.sec.scanResults[path];
  if (!r) return "";
  return r.threats.length ? `<span class="badge bad">${icon("alert")}Defender found ${esc(r.threats.join(", "))}</span>`
    : r.ok ? `<span class="badge good">${icon("check")}Defender: no threats</span>` : `<span class="badge">Scan didn't finish</span>`;
}
const flagList = (flags) => flags.map((f) => `<div class="sec-flag ${f.level}"><b>${esc(f.title)}.</b> ${esc(f.detail)}</div>`).join("");

function defenderCell() {
  const d = S.sec.defender;
  if (!d) return `<div class="sec-status"><div class="hero-label">Microsoft Defender</div><span class="skeleton" style="width:180px;height:20px"></span><br><span class="skeleton" style="width:240px;margin-top:10px"></span></div>`;
  const st = d.status;
  const other = (d.av || []).filter((a) => !a.defender && a.on);
  let tone, title, sub = [];
  if (!st) { tone = "warn"; title = other.length ? `${esc(other[0].name)} protects this PC` : "Defender's status isn't available"; if (!other.length && d.statusError) sub.push(esc(d.statusError)); }
  else if (!st.antivirus || !st.service) { tone = other.length ? "ok" : "bad"; title = other.length ? `${esc(other[0].name)} protects this PC` : "Microsoft Defender is off"; if (other.length) sub.push("Microsoft Defender is switched off because another antivirus is in charge."); }
  else if (!st.realtime) { tone = "bad"; title = "Real-time protection is off"; sub.push("Defender won't catch threats as they arrive. Turn it on in Windows Security."); }
  else { tone = "ok"; title = "Microsoft Defender is on"; }
  if (st && st.antivirus) {
    if (st.sigUpdated) sub.push(`Virus definitions updated ${ago(st.sigUpdated)}`);
    const last = Math.max(st.quickScan || 0, st.fullScan || 0);
    sub.push(last ? `last scan ${ago(last)}` : "never scanned");
  }
  return `<div class="sec-status ${tone}"><div class="hero-label">Microsoft Defender</div>
    <div class="sec-title">${icon(tone === "ok" ? "shield" : "alert")}${title}</div><div class="hero-sub">${sub.join(" · ")}</div></div>`;
}

function renderSecurity() {
  const el = $("#sec-body");
  if (!el) return;
  const X = S.sec, d = X.defender;
  const files = X.files, start = X.startup;
  const toCheck = start ? start.filter((s) => s.level !== "ok") : [];
  const fileWarn = files ? files.filter((f) => f.level === "high").length : 0;
  const count = (v, sk) => v == null ? `<span class="skeleton" style="width:${sk}px;height:28px"></span>` : v;
  const canScan = d && d.scanner && d.status && d.status.antivirus;
  const quick = X.scanning === "quick"
    ? `<div class="running"><span class="spinner"></span>Defender quick scan running…</div><button class="btn" data-act="def-stop">${icon("stop")}Stop scan</button>`
    : `<button class="btn primary" data-act="def-scan" ${canScan && !X.scanning ? "" : "disabled"}>${icon("shield")}Quick scan with Defender</button>`;
  let html = `<div class="card hero sec-hero">${defenderCell()}
      <div><div class="hero-label">Files to look at</div><div class="hero-big">${count(files && files.length, 40)}</div>
        <div class="hero-sub">${files == null ? "Checking…" : fileWarn ? `<b style="color:var(--dont)">${fileWarn} with strong warning signs</b>` : files.length ? "No strong warning signs" : "Nothing suspicious found"}</div></div>
      <div><div class="hero-label">Starts with Windows</div><div class="hero-big">${count(start && start.length, 40)}</div>
        <div class="hero-sub">${start == null ? "Checking…" : toCheck.length ? `${toCheck.length} to check` : "All look fine"}</div></div>
      <div class="hero-cta">${quick}<button class="link" data-act="sec-open" data-uri="windowsdefender:">Open Windows Security</button></div></div>
    <p class="faint sec-note">${icon("info")}This looks for warning signs. It isn't an antivirus: Microsoft Defender does the malware scanning. A clean result doesn't prove a file is safe.</p>`;
  if (X.scanResults.quick && !X.scanning) html += `<div class="sec-quick">${scanNote("quick")}</div>`;

  // ---- threats Defender found
  const threats = d && d.threats;
  html += `<div class="section-title">Threats Defender found <span class="count">${threats ? threats.length : ""}</span></div>`;
  if (!d) html += `<div class="card card-pad"><span class="skeleton" style="width:60%"></span></div>`;
  else if (d.threatsError) html += `<div class="card card-pad muted">${/denied|access|privileg|0x80070005/i.test(d.threatsError) && !S.info.admin
      ? `Defender only shows its history to administrators. <button class="link" data-act="restart-admin">Restart as admin</button> to see it.` : `Couldn't read Defender's history: ${esc(d.threatsError)}`}</div>`;
  else if (!threats.length) html += `<div class="card card-pad sec-empty">${icon("check")}Defender hasn't found any threats on this PC.</div>`;
  else html += `<div class="card">${threats.slice().sort((a, b) => (b.time || 0) - (a.time || 0)).map((t) => {
      const status = THREAT_STATUS[t.status] || "Unknown";
      const handled = [2, 3, 4, 6].includes(t.status);
      const res = (t.resources || []).map(cleanRes);
      return `<div class="sec-row"><div>${handled ? `<span class="pill Safe">${esc(status)}</span>` : `<span class="pill Dont">${esc(status)}</span>`}</div>
        <div class="sec-main"><div class="nm">${esc(t.name)}</div>
          ${res.length ? `<div class="sub mono" title="${esc(res.join("\n"))}">${esc(res[0])}${res.length > 1 ? ` and ${res.length - 1} more` : ""}</div>` : ""}
          ${!handled ? `<div class="sec-flag ${t.status === 5 ? "medium" : "high"}">${t.status === 5 ? "<b>You allowed this.</b> Defender won't block it. Remove it from the allowed list in Windows Security if you aren't sure." : "<b>Defender couldn't deal with this.</b> Open Windows Security to finish removing it."}</div>` : ""}</div>
        <div class="sec-meta">${SEVERITY[t.severity] ? `${SEVERITY[t.severity]} severity<br>` : ""}${t.time ? `<span title="${esc(dateStr(t.time))}">${ago(t.time)}</span>` : ""}</div>
        <div class="sec-acts"><button class="btn sm" data-act="sec-open" data-uri="windowsdefender://threat/">${icon("open")}Details</button></div></div>`;
    }).join("")}</div>`;

  // ---- files with red flags
  html += `<div class="section-title">Files that need a closer look <span class="count">${files ? files.length : ""}</span></div>`;
  if (files == null) html += `<div class="card card-pad"><div class="row-flex"><span class="spinner"></span>Checking Downloads, Desktop, Documents and email attachments…</div></div>`;
  else if (!files.length) html += `<div class="card card-pad sec-empty">${icon("check")}No warning signs in your Downloads, Desktop, Documents or email attachments.</div>`;
  else html += `<div class="card">${files.map((f, i) => `<div class="sec-row">
      <div>${secPill(f.level)}</div>
      <div class="sec-main"><div class="nm" title="${esc(f.path)}">${esc(f.name)}</div><div class="sub" title="${esc(f.folder)}">${esc(f.place)} · ${esc(f.folder)}</div>
        ${flagList(f.flags)}${scanNote(f.path)}</div>
      <div class="sec-meta">${f.downloaded ? `From <b title="${esc(f.from || f.referrer)}">${esc(hostOf(f.from || f.referrer) || "the internet")}</b><br>` : ""}${sigText(f) ? `${esc(sigText(f))}<br>` : ""}${fmt(f.size)} · ${ago(f.mtime)}</div>
      <div class="sec-acts">${scanBtn(f.path)}${askBtn("sec", i)}
        <button class="btn icon sm ghost" data-act="open-path" data-path="${esc(f.path)}" title="Show in Explorer">${icon("open")}</button>
        <button class="btn icon sm ghost" data-act="sec-recycle" data-i="${i}" title="Move to the Recycle Bin">${icon("recycle")}</button></div></div>`).join("")}</div>`;

  // ---- startup programs
  html += `<div class="section-title">Starts with Windows <span class="count">${start ? start.length : ""}</span><div class="grow"></div>
    <button class="link" data-act="sec-open" data-uri="ms-settings:startupapps">Startup apps</button><button class="link" data-act="sec-open" data-uri="taskschd.msc">Task Scheduler</button></div>`;
  if (start == null) html += `<div class="card card-pad"><div class="row-flex"><span class="spinner"></span>Reading startup programs and scheduled tasks…</div></div>`;
  else if (X.startupError) html += `<div class="card card-pad muted">Couldn't read the startup list: ${esc(X.startupError)}</div>`;
  else {
    const shown = X.showAll ? start : toCheck;
    const rest = start.length - toCheck.length;
    html += `<div class="card">${shown.map((s) => { const i = start.indexOf(s); return `<div class="sec-row ${s.off ? "off" : ""}">
        <div>${secPill(s.level)}</div>
        <div class="sec-main"><div class="nm">${esc(s.name)}${s.off ? ` <span class="badge">Turned off</span>` : ""}</div>
          <div class="sub mono" title="${esc(s.command)}">${esc(s.command)}</div>${flagList(s.flags)}${scanNote(s.path)}</div>
        <div class="sec-meta">${esc(s.where)}${sigText(s) ? `<br>${esc(sigText(s))}` : ""}</div>
        <div class="sec-acts">${s.exists ? scanBtn(s.path) : ""}${askBtn("start", i)}
          ${s.exists ? `<button class="btn icon sm ghost" data-act="open-path" data-path="${esc(s.path)}" title="Show in Explorer">${icon("open")}</button>` : ""}</div></div>`; }).join("")}
      ${!shown.length ? `<div class="card-pad sec-empty">${icon("check")}Everything that starts with Windows is signed and runs from a normal place.</div>` : ""}
      ${rest ? `<div class="sec-more"><button class="link" data-act="sec-more">${X.showAll ? "Show only items to check" : `Show ${rest} more that look fine`}</button></div>` : ""}</div>
      <p class="faint" style="margin:8px 2px 0;font-size:12.5px">To stop something starting with Windows, turn it off in <b>Startup apps</b> or, for scheduled tasks, in <b>Task Scheduler</b>.</p>`;
  }
  el.innerHTML = html;
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (modalOpen()) { closeModal(null); return; }
    const s = currentSel(); if (s && s.size) { s.clear(); rerenderCurrent(); }
    return;
  }
  if (modalOpen() || ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName) && document.activeElement.type !== "checkbox") return;
  if (e.key === "Delete") {
    const s = currentSel();
    if (s && s.size) { e.preventDefault(); deleteSelection(e.shiftKey); }
    else if (S.page === "map" && S.map.focus && S.map.focus.kind !== "other") deleteItems([{ path: S.map.focus.path, size: S.map.focus.size }], e.shiftKey);
  }
  if (e.key === "Backspace" && S.page === "map" && S.map.data) A["map-up"]();
});

// ================================================================ boot
let booted = false;
async function boot() {
  if (booted) return;
  booted = true;
  api = window.pywebview.api;
  hydrate();
  S.info = await call("init");
  S.drives = S.info.drives;
  S.scan.target = S.info.systemDrive;
  if (S.info.scanned) S.scan.summary = S.info.scanned;
  $("#version").textContent = `Version ${S.info.version}`;
  renderSide();
  $$("#nav button").forEach((b) => b.addEventListener("click", () => showPage(b.dataset.page)));
  $$("[data-go]").forEach((b) => b.addEventListener("click", () => showPage(b.dataset.go)));
  $("#clean-rescan").addEventListener("click", () => { S.clean.result = null; startMeasure(); });
  $("#sys-refresh").addEventListener("click", async () => {
    S.sys.fixes = null; renderSystem();
    S.sys.fixes = await call("fixes", true);
    S.sys.space = []; S.sys.spaceDone = false; call("space_report");
    renderSystem();
  });
  $("#theme-btn").addEventListener("click", () => {
    const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = t;
    localStorage.setItem("dc-theme", t);
    renderSide();
    if (S.page === "map") drawTreemap();
  });
  showPage("clean");
  startMeasure();
}
window.addEventListener("pywebviewready", boot);
if (window.pywebview && window.pywebview.api && window.pywebview.api.init) boot();
